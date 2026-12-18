# Verifier versions

Use **Verifiers** to set a default for each tool. Use **New batch** to override it for one batch.

## Existing Mac or single-host installation

1. Finish active runs. Back up PostgreSQL and keep your current project directory, environment files and database volume.
2. Copy the updated project or extract the patch into the project root, alongside `docker-compose.yml`. Review local edits before replacing files. Keep the `verifiers` directory with the project.
3. Rebuild the two services from that directory.

```sh
docker compose up -d --build controller runner
docker compose ps
docker compose exec -T runner docker buildx version
```

The controller creates the settings table and adds a runner status field on startup. Existing verifier registrations, run history and images remain in place. For a new installation, follow [Setup](SETUP.md) first. Register at least one version of each tool you want to manage.

## API and CI

The public API reference is at [localhost:8000/docs](http://localhost:8000/docs). The following admin calls use `VERIFY_ADMIN_KEY` from your shell.

```sh
curl -fsS -X PUT "$VERIFY_URL/api/v1/admin/verifier-updates/tlc" \
  -H "X-API-Key: $VERIFY_ADMIN_KEY" -H "Content-Type: application/json" \
  -d '{"mode":"latest"}'

curl -fsS "$VERIFY_URL/api/v1/admin/verifier-updates" \
  -H "X-API-Key: $VERIFY_ADMIN_KEY"
```

## Runner settings and troubleshooting

- Set `VERIFIER_UPDATE_INTERVAL_SECONDS` in `env/controller.env` to change the check interval. The default is 86400 and the minimum is 900.
- Set `RUNNER_ALLOW_VERIFIER_UPDATES=false` in `env/runner.env` to keep a runner under manual management. Apply environment changes with Docker Compose. The controller can still schedule already installed versions there.
- On multiple hosts, upgrade each runner using the updated `compose.runner.yml`. The read-only mount `./verifiers:/opt/verifiers:ro` supplies the build files.
- Check `docker compose logs --tail=150 runner controller` after a failed check.
