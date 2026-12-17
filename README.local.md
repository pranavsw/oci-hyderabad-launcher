# Oracle Cloud Local Auto Launcher

Automatically attempts to provision an Oracle Cloud
Always Free instance in Hyderabad.

## Instance Configuration

| Resource       | Configuration       |
| -------------- | ------------------- |
| Region         | ap-hyderabad-1      |
| Shape          | VM.Standard.A1.Flex |
| OCPUs          | 2                   |
| RAM            | 12 GB               |
| Boot Volume    | 150 GB              |
| Performance    | Balanced            |
| OS             | Ubuntu 24.04 ARM64  |
| Public IPv4    | Enabled             |
| Retry Interval | 300 seconds         |
| Target Cost    | Free                |

## Requirements

- Python 3.12
- Oracle Cloud account
- Oracle API signing key
- SSH public key
- Internet connection
- Laptop or computer running continuously

## Windows Installation

    py install 3.12
    py -3.12 -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt

## Configuration

Copy .env.example to .env.

    Copy-Item .env.example .env

Create the keys directory.

    New-Item -ItemType Directory -Force keys

Place your Oracle API private key at:

    keys/oci_api_key.pem

Place your SSH public key at:

    keys/id_ed25519.pub

Fill in the required values in .env.

Disable the GitHub Actions workflow before running locally.

## Validation

    .\.venv\Scripts\python.exe local_launcher.py

Validation does not create an instance.

## Start Launcher

Verify your free resource limits and set:

    CONFIRM_FREE_LIMITS=YES

Then run:

    .\.venv\Scripts\python.exe local_launcher.py --live

## Retry Configuration

Edit config.json to configure:

- retry_seconds
- max_backoff_seconds
- pending_check_seconds

Normal capacity errors use the configured retry interval.
Rate limiting triggers exponential backoff.

## Logs

Logs are saved to:

    logs/launcher.log

## Stop Launcher

Press Ctrl+C.

If the launcher was interrupted during an API request,
check Oracle Console before restarting.

If a stale .launcher.lock remains after a crash,
verify that no launcher process is running and that
no instance creation is pending before removing it.

## Overnight Execution

Keep the laptop connected to power and the internet.

Disable sleep while plugged in.

The display may turn off without affecting execution.

## Security

Never commit .env or private keys.

Keep your SSH private key outside the repository.

Run only one launcher at a time.

## Billing

The launcher targets Always Free resources.

Verify your account's current free allowances before
enabling live mode. Free usage is not guaranteed by
the script.

## Limitations

Oracle capacity is not guaranteed.

The launcher stops on unexpected errors.

The local wrapper depends on launch.py for resource
validation and instance creation.

Live account testing is required.
