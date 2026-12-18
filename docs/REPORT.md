# Running the experiment

Run these commands from the project folder with Python 3.12 and Docker Compose. On a Mac, start Docker Desktop first. The experiment fetches the model from GitHub and builds the images it needs.

```sh
python3 scripts/report.py --repeat 3 --output results/report.json
```

For a quick check, use `python3 scripts/report.py`. This runs the tests and one set of eight cases.

## Reading the results

The script updates one JSON file as cases finish. Choose a new filename for each experiment or leave out `--output` to use the current time in the filename.

- `summary` gives the expected total, passed and failed counts. If `complete` is false, the experiment did not finish.
- `source` records the repository, revision, files and checksums. `runners` describes the starting capacity.
- `runs` contains one entry for each case and repetition. Each entry has a batch ID, run ID, status, metrics, timings, attempts and any retry events or counterexample.

A pass means the observed outcome matched the expected outcome. For example, the faulty model should violate Agreement. A complete three-repeat experiment should have 24 passes.

If you have jq, these commands show the totals and the memory retries.

```sh
jq '.summary' results/report.json
jq '.runs[] | select(.case == "retry") | {repeat, run_id, attempts, retry_events}' results/report.json
```

## Demonstrate a memory retry

Open **Memory retry experiment**, then **Details**. The two attempts share a run ID. Click **Copy retry event** for a JSON record. A useful screenshot includes that run ID and both runner names, capacities, attempt limits and statuses.

| Attempt | Runner       | Advertised capacity | Attempt limit | Expected outcome   |
| ------- | ------------ | ------------------: | ------------: | ------------------ |
| 1       | runner-small |             256 MiB |       256 MiB | RESOURCE_EXHAUSTED |
| 2       | runner-large |           2,048 MiB |       512 MiB | SUCCEEDED          |

Only the report controller enables `SCHEDULER_PLACEMENT=best_fit`. It first chooses the smallest available memory budget that can admit the request. A second 512 MiB attempt cannot fit on the small runner. The large runner starts the workload again. It allocates and touches 320 MiB of application data. For comparison, the **Memory control** job starts directly at 512 MiB.

In the JSON, look for a `memory_retry` event in the retry run. It should have `runner_changed=true`, `docker_oom_killed=true` and `outcome=SUCCEEDED`. A limit increase without a runner change fails this experiment. The real TLC checks and the memory workload are separate jobs. The experiment does not require a physical machine to exhaust all its memory.

## Other experiments

The Linux process experiment uses a Python address-space limit for the memory case. Keep those results separate from Docker measurements. Run on Linux with OpenJDK 21 and Python 3.12.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements-dev.txt
python3 scripts/process_study.py --repeat 3 --output results/process.json
```

See [the adapter study](ADAPTER-STUDY.md) for TLC, TLAPS, Apalache and Quint, or [the load tests](EXPERIMENTS.md) for concurrent users and resource sampling.

Stop the Docker experiment when you finish. This keeps the JSON file and the database.

```sh
python3 scripts/report.py --stop
```
