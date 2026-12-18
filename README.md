# Verification platform

A small FastAPI platform for running formal verification jobs with TLC, Apalache, TLAPS and Quint. A controller stores jobs and results in PostgreSQL

## Report experiment

Start Docker Desktop and run the following command from the project folder.

```sh
python3 scripts/report.py --repeat 3 --output results/report.json
```

See [Running the experiment](docs/REPORT.md) for the cases and results.

## Setup

Follow [Setup](docs/SETUP.md) for environment files, image builds, registering verifiers and starting the controller and runner.

For an existing one-machine installation, preserve the real environment files and PostgreSQL volume, then rebuild:

```sh
docker compose up -d --build
```

Open http://localhost:8000. The API documentation is at http://localhost:8000/docs.

## Run tests

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q -W error
node --check controller/static/app.js
```
