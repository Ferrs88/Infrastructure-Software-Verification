# Setup

## Requirements

- Docker
- Python 3.12 or newer
- Git

## One machine

Use `docker-compose.yml` when the controller and runner share one Docker engine. From the repository root, copy the environment templates on a new installation:

```sh
cp env/db.env.example env/db.env
cp env/controller.env.example env/controller.env
cp env/runner.env.example env/runner.env
```

On Windows, use `Copy-Item` in PowerShell instead of `cp`, or use a WSL shell.

Edit these files before starting:

- `env/db.env`: set a random database password.
- `env/controller.env`: set the matching password in `DATABASE_URL`, a random `ADMIN_API_KEY`, `FLASK_SECRET_KEY` and `RUNNER_KEY`.
- `env/runner.env`: copy the same `RUNNER_KEY`. Keep `CONTROLLER_URL=http://controller:8000` and `RUNNER_URL=http://runner:8001`. Choose `RUNNER_CPU` and `RUNNER_MEMORY_MB` based on the resources available to Docker. Set `RUNNER_HOST_OS` to `macos`, `windows` or `linux`.

You can generate random secrets with `python3 -c 'import secrets; print(secrets.token_hex(32))'`.

Build and start:

```sh
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 controller runner
```

Open http://localhost:8000 and log in with the configured admin API key.
The API reference is http://localhost:8000/docs.

## Install verifier images

Build on each verification runner's Docker engine:

```sh
docker build -t verification/tlc:dev ./verifiers/tlc
docker build --platform linux/amd64 -t verification/apalache:0.58.3 ./verifiers/apalache
docker build --platform linux/amd64 -t verification/tlaps:1.6.0-pre ./verifiers/tlaps
docker build -t verification/quint:0.32.0 ./verifiers/quint
```

In the website, go to Verifiers as admin and register each image using its name, version, image tag, supported host platforms and resource limits. For example:

| Name     | Version   | Image                        |
| -------- | --------- | ---------------------------- |
| tlc      | dev       | verification/tlc:dev         |
| apalache | 0.58.3    | verification/apalache:0.58.3 |
| tlaps    | 1.6.0-pre | verification/tlaps:1.6.0-pre |
| quint    | 0.32.0    | verification/quint:0.32.0    |

Under **Supported runner architectures**, select ARM64 (linux/arm64) for a local Apple Silicon runner or x86-64 (linux/amd64) for an Intel or AMD runner. Match the platform shown under **Runners**. Choose both only if the image runs on both kinds of runner.

For a terminal setup, set `VERIFY_URL` and `VERIFY_ADMIN_KEY` in your shell, then use the registration script:

```sh
python3 scripts/register_verifiers.py
```

The script registers the four entries and their default limits.

## Verifier updates

After registering a tool, an admin can select **Verifiers** and choose **Pin a version** or automatic updates.
See [Verifier versions](VERIFIER-VERSIONS.md) for setup, testing and rollback. The updated Compose files mount the local verifier sources read-only. The controller creates a new settings table and adds the runner update status on startup.

## Separate machines

See [MULTI-HOST.md](../MULTI-HOST.md) for the full configuration. The controller machine uses `compose.controller.yml`, and verification runner machines use `compose.runner.yml`.

```sh
docker compose -f compose.controller.yml up -d --build
```

On each runner, copy `env/runner.remote.env.example` to `env/runner.env`, choose a unique `RUNNER_NAME`, set both network URLs to reachable addresses and use the same runner key. Build the images locally, then run:

```sh
docker compose -f compose.runner.yml up -d --build
```

The controller and runner need network access to each other. On remote machines, use a private network or VPN and authenticated HTTPS where applicable.

## Upgrade an existing installation

Keep the original Compose project name, `.env`, environment files, PostgreSQL data and custom verifier sources. Back up the database first:

```sh
docker compose exec -T db pg_dump -U verification -d verification > database-backup.sql
```

Adjust the database credentials if yours differ. Copy the new project files, rebuild the controller and runner, and rebuild TLC to include the previous simulation-result fix if it is not already installed:

```sh
docker build -t verification/tlc:dev ./verifiers/tlc
docker compose up -d --build controller runner
```

Stop or finish active jobs before replacing the services.

## Running tests

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q -W error
node --check controller/static/app.js
```

On PowerShell, activate with `.venv\Scripts\Activate.ps1`. The JavaScript syntax check requires Node.js.
For real integration tests, start the platform and follow [EXPERIMENTS.md](EXPERIMENTS.md).
