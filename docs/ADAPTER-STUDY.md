# Adding runners and verifiers

## Adding another runner

On a new host, use [the remote setup](../MULTI-HOST.md). Set a unique RUNNER_NAME, reachable CONTROLLER_URL and RUNNER_URL, the shared RUNNER_KEY and realistic CPU and memory budgets in env/runner.env. Build a registered image locally and start the runner.

```sh
docker build --build-arg VERIFIER_VERSION=1.7.4 -t verification/tlc:1.7.4 ./verifiers/tlc
docker compose -f compose.runner.yml up -d --build
```

## Adding a verifier

For a new release of a supported tool, use [Verifier versions](VERIFIER-VERSIONS.md). For a new tool, start with the adapter in verifiers/tlc or verifiers/tlaps.

1. Package the tool, its dependencies and its entry point in a Linux image. Include /workspace and /job. A job runs without a network connection.
2. Read the files in /workspace and the source, verification and memory_mb fields in /job/job.json. For built-in examples, supply the files in the image. Validate supported options and pass arguments directly to the tool.
3. Optionally publish /job/progress.json. Write /job/result.json with a status such as succeeded, violated, invalid_input or tool_error. Include the method, relevant metrics and any diagnostic or counterexample. A tool crash should never count as a property violation.
4. Build the image on a compatible runner. Register it through **Verifiers** or the admin API. The following example assumes you have created verifiers/lab-check for a TLA+ tool on AMD64 and set VERIFY_URL and VERIFY_ADMIN_KEY in the shell.

```sh
docker build -t verification/lab-check:1.0 ./verifiers/lab-check
curl -fsS -X POST "$VERIFY_URL/api/v1/admin/verifiers" \
  -H "X-API-Key: $VERIFY_ADMIN_KEY" -H "Content-Type: application/json" \
  -d '{"name":"lab-check","version":"1.0","image":"verification/lab-check:1.0","platforms":["linux/amd64"]}'
```

5. Submit a known passing example and a known violation or invalid input. Inspect the same run in the dashboard and the API.

## Testing the four adapters

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements-dev.txt
(
set -e
mkdir -p tools
curl -fLsS https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar -o tools/tla2tools.jar
curl -fLsS https://github.com/apalache-mc/apalache/releases/download/v0.58.3/apalache.tgz -o tools/apalache.tgz
curl -fLsS https://github.com/tlaplus/tlapm/releases/download/1.6.0-pre/tlapm-1.6.0-pre-x86_64-linux-gnu.tar.gz -o tools/tlapm.tgz
sha256sum -c <<'HASHES'
936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88  tools/tla2tools.jar
e147456ae41bb993c9b6356a9e5614163bafcf27a18e6ab6de39cd07213b884a  tools/apalache.tgz
a4805d30cfee8bd3230f1a76bfcf2458233dadb2817bf2a0afa0ce993388d4e1  tools/tlapm.tgz
HASHES
tar -xzf tools/apalache.tgz -C tools
tar -xzf tools/tlapm.tgz -C tools
npm install --prefix tools --ignore-scripts --no-audit --no-fund --save-exact @informalsystems/quint@0.32.0
python3 scripts/adapter_study.py --tools tools
)
```

## Updating an existing deployment

```sh
docker build --platform linux/amd64 --build-arg VERIFIER_VERSION=0.58.3 -t verification/apalache:0.58.3-lab1 ./verifiers/apalache
```
