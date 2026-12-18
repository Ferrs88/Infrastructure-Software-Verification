# GitHub and Gitea Actions

The CI runner and the verification runner are different processes. The CI runner runs the workflow and calls the API. The verification runner executes TLC, Apalache, TLAPS and Quint inside Docker.

The workflows use the Node 24 releases of checkout, setup-python and upload-artifact. Use a current GitHub Actions runner with Node 24 support. For Gitea, provide Node.js 24, Python 3.12 and Git in the job environment for both labels.

## GitHub

The repository includes two workflows in `.github/workflows/`:

- `tests.yml`: runs unit tests and checks JavaScript syntax on pushes and pull requests using a GitHub-hosted Linux runner.
- `verification.yml`: manually submits a batch to your running controller and saves the report JSON as a workflow artifact.

For the verification workflow:

1. In your repository's Settings, open Secrets and variables, then Actions. Create the secret `VERIFY_API_KEY` and the variable `VERIFY_URL`.
2. Register a trusted self-hosted GitHub Actions runner with the label `verification-ci` following the official runner setup. It needs Python 3 and network access to the controller.
3. If the Actions runner runs directly on the same Mac as the controller, `VERIFY_URL` can be `http://localhost:8000`. If it runs in another container or machine, localhost refers to that container or machine. Use a reachable private address and configure the controller accordingly.
4. Go to Actions, select Verification, then Run workflow. It submits `examples/epoch-counter-batch.json` by default. The selected TLC version needs the built-in epoch counter test.

Self-hosted CI runners should not run untrusted pull-request code.

Official documentation: https://docs.github.com/en/actions/hosting-your-own-runners/managing-self-hosted-runners/adding-self-hosted-runners and https://docs.github.com/en/actions/how-tos/write-workflows/choose-where-workflows-run/choose-the-runner-for-a-job.

## Gitea

The repository contains `.gitea/workflows/tests.yml` and `.gitea/workflows/verification.yml`. Enable Actions for the repository and register a Gitea Actions runner (act_runner or Gitea Runner depending on the version) using the registration token from Gitea. Configure a Linux job environment for `ubuntu-latest` with Python 3, venv, Node.js and Git, and an environment labeled `verification-ci` with Python 3 and network access to the controller. Labels must match the workflow.

Set `VERIFY_API_KEY` as an Actions secret and `VERIFY_URL` as an Actions variable in Gitea. Use a separate CI account, not the admin key. Run the Verification workflow manually if your Gitea version supports workflow dispatch; otherwise configure an explicit trusted-branch trigger. The test workflow runs on pushes to main and can also be manually triggered.

See https://docs.gitea.com/usage/actions/quickstart/ and https://docs.gitea.com/usage/actions/artifacts/.

## Select a version

The GitHub and Gitea verification workflows use the controller default. To make results repeatable, set the repository variable `VERIFY_VERSION` to an installed version such as `1.7.4` or `dev`. Use `default` to follow the default settings.

## API

All public endpoints are documented at `/docs`. Common calls:

| Method | Endpoint                                | Purpose                          |
| ------ | --------------------------------------- | -------------------------------- |
| POST   | `/api/v1/jobs`                          | Submit batch                     |
| GET    | `/api/v1/jobs/{batch_id}`               | Batch and child run IDs          |
| GET    | `/api/v1/jobs/{batch_id}/report`        | Results and performance metrics  |
| GET    | `/api/v1/jobs/{batch_id}/runs/{run_id}` | Individual run                   |
| GET    | `/api/v1/metrics?hours=24`              | Resource and performance summary |
| GET    | `/api/v1/runners`                       | Runner capacity and availability |

```sh
curl -fsS "$VERIFY_URL/api/v1/jobs/$BATCH_ID/report" -H "X-API-Key: $VERIFY_API_KEY"
curl -fsS "$VERIFY_URL/api/v1/metrics?hours=24" -H "X-API-Key: $VERIFY_API_KEY"
```

Normal accounts only see their own run history and metrics; administrators/operators see platform history.
