# Controller and runners on Linux, macOS, and Windows

## One controller host

Copy environment examples from `env/` into `env/controller.env` and `env/db.env`, choose **long random secrets**, and make sure the controller `DATABASE_URL` points to `db:5432`. Reserve the Pi's LAN address (for example `192.168.1.10`). Start on that host:

```sh
docker compose -f compose.controller.yml up -d --build
```

The controller listens on `0.0.0.0:8000` for this compose file.

## Each runner host

On a Linux PC, Mac with Docker Desktop, or Windows with Docker Desktop Linux containers:

1. Copy `env/runner.remote.env.example` to `env/runner.env` and edit `CONTROLLER_URL`, `RUNNER_URL`, `RUNNER_NAME`, `RUNNER_HOST_OS`, CPU/memory and `RUNNER_KEY`. Use each machine's own reachable LAN or VPN address for `RUNNER_URL`.
2. Build verifier images on the runner's Docker Engine (not on the Pi). The image tags must match registry entries in PostgreSQL. TLAPS and Apalache builds currently use `--platform linux/amd64` on ARM64 Docker hosts.
3. Start the runner:

```sh
docker compose -f compose.runner.yml up -d --build
```

The **controller calls each runner's API on port 8001**, and runners call the controller's API on port 8000. Check firewall rules in both directions.

On macOS and Windows, Docker Desktop must be running. Prevent the computer from sleeping while it has jobs.
On Linux, the runner uses the host Docker socket mounted from `/var/run/docker.sock`.

## API and CI

Set VERIFY_URL to the reachable controller address. Store VERIFY_API_KEY as a CI secret. Use a normal user account for CI jobs.

```sh
python3 scripts/verify.py examples/epoch-counter-batch.json
```

See [CI and API](docs/CI.md) for the GitHub and Gitea workflows. For GitLab, copy [the example](examples/ci/gitlab-ci.yml) to .gitlab-ci.yml. The CI worker needs network access to the controller.
