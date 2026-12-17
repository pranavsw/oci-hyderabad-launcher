import argparse
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "logs"
LOG_FILE = LOG_DIR / "launcher.log"
LOCK_FILE = BASE_DIR / ".launcher.lock"
CONFIG_FILE = BASE_DIR / "config.json"
ENV_FILE = BASE_DIR / ".env"

LOG_DIR.mkdir(exist_ok=True)


def log(message):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] {message}"

    print(line, flush=True)

    with LOG_FILE.open("a", encoding="utf-8") as file:
        file.write(line + "\n")


def load_config():
    with CONFIG_FILE.open("r", encoding="utf-8") as file:
        config = json.load(file)

    retry = int(config.get("retry_seconds", 300))
    maximum = int(config.get("max_backoff_seconds", 1800))
    pending = int(config.get("pending_check_seconds", 60))

    if retry < 60:
        raise ValueError("Retry interval must be at least 60 seconds")

    if maximum < retry:
        raise ValueError("Maximum backoff must be >= retry interval")

    if pending < 60:
        raise ValueError("Pending check must be at least 60 seconds")

    return retry, maximum, pending


def prepare_environment(live):
    if not ENV_FILE.exists():
        raise RuntimeError(".env file not found")

    load_dotenv(ENV_FILE, override=True)

    env = os.environ.copy()

    required = [
        "OCI_USER",
        "OCI_TENANCY",
        "OCI_FINGERPRINT",
        "OCI_SUBNET",
        "OCI_PRIVATE_KEY_FILE",
        "SSH_PUBLIC_KEY_FILE"
    ]

    for name in required:
        if not env.get(name, "").strip():
            raise RuntimeError(f"Missing configuration: {name}")

    private_key_path = BASE_DIR / env["OCI_PRIVATE_KEY_FILE"]
    public_key_path = BASE_DIR / env["SSH_PUBLIC_KEY_FILE"]

    env["OCI_PRIVATE_KEY"] = private_key_path.read_text(
        encoding="utf-8"
    ).strip()

    env["SSH_PUBLIC_KEY"] = public_key_path.read_text(
        encoding="utf-8"
    ).strip()

    env["DRY_RUN"] = "false" if live else "true"
    env["PYTHONUNBUFFERED"] = "1"

    if live and env.get("CONFIRM_FREE_LIMITS") != "YES":
        raise RuntimeError(
            "Set CONFIRM_FREE_LIMITS=YES in .env "
            "after verifying your free-tier allowance"
        )

    return env


def run_attempt(env):
    output_lines = []

    with tempfile.TemporaryDirectory() as temp_dir:

        output_file = Path(temp_dir) / "github_output.txt"
        output_file.touch()

        child_env = env.copy()
        child_env["GITHUB_OUTPUT"] = str(output_file)

        process = subprocess.Popen(
            [
                sys.executable,
                "-u",
                str(BASE_DIR / "launch.py")
            ],
            cwd=BASE_DIR,
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1
        )

        try:
            for line in process.stdout:
                line = line.rstrip()
                output_lines.append(line)
                log(line)

            return_code = process.wait()

        except KeyboardInterrupt:
            process.terminate()
            process.wait()
            raise

        if return_code != 0:
            return "fatal", False

        result = "fatal"

        for line in output_file.read_text(
            encoding="utf-8"
        ).splitlines():
            if line.startswith("result="):
                result = line.split("=", 1)[1].strip()

        output = "\n".join(output_lines).lower()

        rate_limited = any(
            phrase in output
            for phrase in [
                "rate limited",
                "too many requests",
                "toomanyrequests",
                "http status: 429"
            ]
        )

        return result, rate_limited


def wait_for_next_attempt(seconds):
    end_time = time.monotonic() + seconds

    while True:
        remaining = max(
            0,
            int(end_time - time.monotonic())
        )

        if remaining == 0:
            break

        minutes, seconds_left = divmod(remaining, 60)

        print(
            f"\rNext attempt in "
            f"{minutes:02d}:{seconds_left:02d}    ",
            end="",
            flush=True
        )

        time.sleep(1)

    print()


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--live",
        action="store_true",
        help="Enable actual instance creation"
    )

    args = parser.parse_args()

    lock_acquired = False

    try:
        try:
            with LOCK_FILE.open("x") as file:
                file.write(str(os.getpid()))

            lock_acquired = True

        except FileExistsError:
            log("Another launcher may already be running.")
            log("Check existing Python processes and lock file.")
            return 1

        retry_interval, max_backoff, pending_interval = (
            load_config()
        )

        env = prepare_environment(args.live)

        attempt = 0
        backoff = retry_interval
        monitoring_only = False

        log("=" * 55)
        log("ORACLE CLOUD LOCAL LAUNCHER")
        log("Region: Hyderabad")
        log("Target: 2 OCPUs / 12 GB RAM / 150 GB")
        log(f"Retry interval: {retry_interval} seconds")
        log(f"Mode: {'LIVE' if args.live else 'VALIDATION'}")
        log("=" * 55)

        while True:
            attempt += 1

            log("")
            log(f"Starting attempt #{attempt}")

            attempt_env = env.copy()

            # Once a launch is accepted, prevent further creation.
            if monitoring_only:
                attempt_env["DRY_RUN"] = "true"

            result, rate_limited = run_attempt(attempt_env)

            log(f"Attempt #{attempt} result: {result}")

            if result == "done":
                log("SUCCESS! Your Oracle instance is running.")
                log("Open Oracle Console to find its public IP.")
                return 0

            if result == "validated":
                if monitoring_only:
                    log("Previously accepted instance not found.")
                    log("Stopping to avoid a duplicate launch.")
                    return 1

                log("Validation completed successfully.")
                log("Run with --live to enable creation.")
                return 0

            if rate_limited:
                backoff = min(
                    max_backoff,
                    max(retry_interval, backoff * 2)
                )

                delay = backoff + random.randint(0, 15)

                log("Oracle rate limit detected.")
                log(f"Backing off for {delay} seconds.")

            elif result == "retry":
                backoff = retry_interval

                delay = (
                    retry_interval + random.randint(0, 10)
                )

                log("Capacity unavailable. Retrying automatically.")

            elif result == "pending":
                monitoring_only = True
                backoff = retry_interval
                delay = pending_interval

                log("Instance provisioning.")
                log("Monitoring without creating another instance.")

            else:
                log("Unexpected or fatal error.")
                log("Stopping for safety. Check the logs.")
                return 1

            log(f"Next check in {delay} seconds.")
            wait_for_next_attempt(delay)

    except KeyboardInterrupt:
        log("Launcher stopped by user.")
        log("Check Oracle Console before restarting.")
        return 0

    except Exception as error:
        log(f"Stopped: {type(error).__name__}")
        log("Check configuration and local file paths.")
        return 1

    finally:
        if lock_acquired:
            LOCK_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
