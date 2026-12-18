# Experiments and metrics

Set your local controller URL and the admin key in a shell. On macOS/Linux:

```sh
export VERIFY_URL=http://localhost:8000
read -r -s VERIFY_ADMIN_KEY
export VERIFY_ADMIN_KEY
```

## Concurrent user load

The script creates separate normal user accounts, each with its own API key and 24-hour expiry. Users submit jobs concurrently. It measures API submission latency and verification turnaround. The accounts are revoked afterward and their job history is retained.

Start with one user, then increase concurrency:

```sh
python3 scripts/load_test.py --users 1 --jobs-per-user 2 --output results/users-1.json
python3 scripts/load_test.py --users 5 --jobs-per-user 2 --output results/users-5.json
python3 scripts/load_test.py --users 10 --jobs-per-user 2 --output results/users-10.json
python3 scripts/load_test.py --users 20 --jobs-per-user 2 --output results/users-20.json
```

Keep CPU, RAM and timeouts identical across the user-count experiments. Compare one-user versus several-user workloads and repeat each configuration at least three times if time permits.

The JSON contains a `summary` with throughput and p95 latency. Each entry in `batches` contains the user ID, batch ID, timings and returned runs or an error. Each run includes its attempts and resource measurements. The `before` and `after` snapshots cover the platform and can include other jobs.

## Memory exhaustion and retry

On each runner participating in the experiment:

```sh
docker build -t verification/memory-experiment:dev ./verifiers/memory-experiment
```

Wait for runner inventory refresh (about one minute). Ensure `MAX_MEMORY_ATTEMPTS` is at least 2 and the runner has at least 512 MiB of free configured memory. Then:

```sh
python3 scripts/memory_experiment.py --output results/memory-retry.json
```

## Overall resource usage

The Metrics page shows configured CPU/RAM reservations separately from latest sampled verifier CPU/RAM. It also displays batch/run counts, submitting accounts, queue time percentiles, turnaround, total attempt runtime, OOM retries, and measured CPU time. Each run has an attempt table and available time samples. JSON can be downloaded from the Metrics page, or fetched through `/api/v1/metrics?hours=24` and `/api/v1/jobs/{batch_id}/report`.

To collect controller, PostgreSQL, runner and verifier resource usage from the Docker engine, start this in a second terminal before starting a load test:

```sh
python3 scripts/collect_metrics.py --duration 120 --interval 3 --output results/resources-load-5.json
```
