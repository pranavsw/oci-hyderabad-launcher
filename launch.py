import os
import re
import uuid
import traceback
from datetime import datetime, timezone

import oci

REGION = "ap-hyderabad-1"
SHAPE = "VM.Standard.A1.Flex"
OCPUS = 2
MEMORY_GB = 12
BOOT_VOLUME_GB = 150
INSTANCE_NAME = "project-server"
LAUNCHER_TAG = "github-always-free-launcher-v1"

NO_RETRY = oci.retry.NoneRetryStrategy()


def log(message):
    timestamp = datetime.now(timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )
    print(f"[{timestamp}] {message}", flush=True)


def get_all(function, **kwargs):
    return oci.pagination.list_call_get_all_results(
        function,
        **kwargs
    ).data


def main():
    log("OCI Launcher v4 starting")

    env = os.environ

    dry_run = env.get("DRY_RUN", "false").lower() == "true"

    required = [
        "OCI_USER",
        "OCI_TENANCY",
        "OCI_FINGERPRINT",
        "OCI_PRIVATE_KEY",
        "OCI_SUBNET",
        "SSH_PUBLIC_KEY"
    ]

    for name in required:
        if not env.get(name, "").strip():
            raise RuntimeError(f"Missing secret: {name}")

    config = {
        "user": env["OCI_USER"].strip(),
        "tenancy": env["OCI_TENANCY"].strip(),
        "fingerprint": env["OCI_FINGERPRINT"].strip(),
        "key_content": env["OCI_PRIVATE_KEY"].replace(
            "\\n", "\n"
        ).strip(),
        "region": REGION
    }

    root = config["tenancy"]

    compartment = (
        env.get("OCI_COMPARTMENT", "").strip()
        or root
    )

    log("Validating OCI configuration")
    oci.config.validate_config(config)

    identity = oci.identity.IdentityClient(config)
    compute = oci.core.ComputeClient(config)
    network = oci.core.VirtualNetworkClient(config)
    storage = oci.core.BlockstorageClient(config)

    log("Checking home region")

    regions = identity.list_region_subscriptions(
        tenancy_id=root
    ).data

    if not any(
        region.is_home_region
        and region.region_name == REGION
        for region in regions
    ):
        raise RuntimeError(
            "Hyderabad is not your home region"
        )

    log("Home region verified")

    log("Checking existing instances")

    instances = get_all(
        compute.list_instances,
        compartment_id=compartment
    )

    for instance in instances:
        tags = instance.freeform_tags or {}

        if (
            tags.get("launcher") == LAUNCHER_TAG
            or instance.display_name == INSTANCE_NAME
        ):
            state = instance.lifecycle_state

            if state in ("TERMINATED", "TERMINATING"):
                continue

            log(f"Existing instance found: {state}")

            if state == "RUNNING":
                return "done"

            if state in ("STOPPED", "STOPPING"):
                raise RuntimeError(
                    "Existing instance stopped. "
                    "Check Oracle Console."
                )

            return "pending"

    log("Discovering compartments")

    compartments = [root, compartment]

    children = get_all(
        identity.list_compartments,
        compartment_id=root,
        compartment_id_in_subtree=True,
        access_level="ANY",
        lifecycle_state="ACTIVE"
    )

    compartments.extend(
        child.id for child in children
    )

    compartments = list(set(compartments))

    log("Discovering availability domains")

    domains = identity.list_availability_domains(
        compartment_id=root
    ).data

    availability_domains = [
        domain.name for domain in domains
    ]

    if not availability_domains:
        raise RuntimeError(
            "No availability domains found"
        )

    log(
        f"Found {len(availability_domains)} "
        "availability domain(s)"
    )

    log("Checking existing compute and storage usage")

    for cid in compartments:

        existing_instances = get_all(
            compute.list_instances,
            compartment_id=cid
        )

        for instance in existing_instances:
            if (
                instance.shape == SHAPE
                and instance.lifecycle_state != "TERMINATED"
            ):
                raise RuntimeError(
                    "Existing ARM instance detected. "
                    "Check Always Free allowance."
                )

        volumes = get_all(
            storage.list_volumes,
            compartment_id=cid
        )

        for volume in volumes:
            if volume.lifecycle_state != "TERMINATED":
                raise RuntimeError(
                    "Existing block volume detected. "
                    "200 GB allocation may exceed free limits."
                )

        for domain in availability_domains:

            boot_volumes = get_all(
                storage.list_boot_volumes,
                availability_domain=domain,
                compartment_id=cid
            )

            for volume in boot_volumes:
                if volume.lifecycle_state != "TERMINATED":
                    raise RuntimeError(
                        "Existing boot volume detected. "
                        "200 GB allocation may exceed free limits."
                    )

    log("Compute and storage checks passed")

    log("Validating public subnet")

    subnet = network.get_subnet(
        subnet_id=env["OCI_SUBNET"].strip()
    ).data

    if subnet.prohibit_public_ip_on_vnic:
        raise RuntimeError(
            "Selected subnet does not allow public IPs"
        )

    if subnet.availability_domain:
        availability_domains = [
            domain
            for domain in availability_domains
            if domain == subnet.availability_domain
        ]

    if not availability_domains:
        raise RuntimeError(
            "No availability domain matches subnet"
        )

    log("Discovering Ubuntu ARM64 images")

    images = get_all(
        compute.list_images,
        compartment_id=compartment,
        shape=SHAPE,
        operating_system="Canonical Ubuntu",
        operating_system_version="24.04",
        lifecycle_state="AVAILABLE"
    )

    images = [
        image
        for image in images
        if re.match(
            r"^Canonical-Ubuntu-24\.04-aarch64-",
            image.display_name
        )
    ]

    if not images:
        raise RuntimeError(
            "No compatible Ubuntu 24.04 ARM64 image found"
        )

    image = max(
        images,
        key=lambda item: item.time_created
    )

    log(f"Selected image: {image.display_name}")

    ssh_key = env["SSH_PUBLIC_KEY"].strip()

    if not ssh_key.startswith(
        ("ssh-ed25519 ", "ssh-rsa ")
    ):
        raise RuntimeError("Invalid SSH public key")

    log("Configuration validated")
    log(f"Shape: {SHAPE}")
    log(f"OCPUs: {OCPUS}")
    log(f"Memory: {MEMORY_GB} GB")
    log(f"Boot volume: {BOOT_VOLUME_GB} GB")

    if dry_run:
        log("DRY RUN: No instance created")
        log("Validation successful")
        return "validated"

    if env.get("CONFIRM_FREE_LIMITS", "").strip() != "YES":
        raise RuntimeError(
            "Set repository variable "
            "CONFIRM_FREE_LIMITS to YES first"
        )

    models = oci.core.models

    for index, domain in enumerate(
        availability_domains,
        start=1
    ):

        log(
            f"Attempting launch in availability "
            f"domain {index}/{len(availability_domains)}"
        )

        details = models.LaunchInstanceDetails(
            compartment_id=compartment,
            availability_domain=domain,
            display_name=INSTANCE_NAME,
            shape=SHAPE,

            shape_config=(
                models.LaunchInstanceShapeConfigDetails(
                    ocpus=OCPUS,
                    memory_in_gbs=MEMORY_GB
                )
            ),

            source_details=(
                models.InstanceSourceViaImageDetails(
                    image_id=image.id,
                    boot_volume_size_in_gbs=BOOT_VOLUME_GB,
                    boot_volume_vpus_per_gb=10
                )
            ),

            create_vnic_details=models.CreateVnicDetails(
                subnet_id=subnet.id,
                assign_public_ip=True
            ),

            metadata={
                "ssh_authorized_keys": ssh_key
            },

            freeform_tags={
                "launcher": LAUNCHER_TAG
            }
        )

        token = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                root
                + domain
                + LAUNCHER_TAG
                + datetime.now(timezone.utc)
                .date().isoformat()
            )
        )

        try:
            response = compute.launch_instance(
                launch_instance_details=details,
                opc_retry_token=token,
                retry_strategy=NO_RETRY
            )

            log("SUCCESS: Instance launch accepted")
            log(
                f"Instance status: "
                f"{response.data.lifecycle_state}"
            )

            return "pending"

        except oci.exceptions.ServiceError as error:

            message = (error.message or "").lower()

            if error.status == 429:
                log("Rate limited. Retry next schedule.")
                return "retry"

            if (
                "out of host capacity" in message
                or "out of capacity" in message
                or "insufficient host capacity" in message
            ):
                log("No host capacity available")
                continue

            raise

    log("No capacity. Retrying on next scheduled run.")

    return "retry"


if __name__ == "__main__":

    result = "fatal"

    try:
        result = main()

    except oci.exceptions.ServiceError as error:

        log(f"OCI HTTP status: {error.status}")
        log(f"OCI error code: {error.code}")
        log("Unexpected OCI API error")

    except Exception as error:

        log(f"Stopped: {type(error).__name__}")

        if isinstance(error, RuntimeError):
            log(str(error))

        if isinstance(error, TypeError):
            message = str(error)

            for name in (
                "OCI_USER",
                "OCI_TENANCY",
                "OCI_FINGERPRINT",
                "OCI_PRIVATE_KEY",
                "OCI_SUBNET",
                "SSH_PUBLIC_KEY",
                "OCI_COMPARTMENT"
            ):
                secret = os.environ.get(name)
                if secret:
                    message = message.replace(
                        secret, "[REDACTED]"
                    )

            log(f"TypeError details: {message}")

        for frame in traceback.extract_tb(
            error.__traceback__
        ):
            log(
                f"Error location: "
                f"{os.path.basename(frame.filename)}:"
                f"{frame.lineno} in {frame.name}"
            )

    output_file = os.environ.get("GITHUB_OUTPUT")

    if output_file:
        with open(output_file, "a") as file:
            file.write(f"result={result}\n")

    log(f"Final result: {result}")
