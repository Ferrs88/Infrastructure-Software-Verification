import json
from pathlib import Path
from fastapi.openapi.utils import get_openapi

BUILTIN_JOB = {
    "source": {"type": "builtin", "name": "counter-safe"},
    "verifier": {"name": "tlc", "version": "dev"},
    "verification": {
        "name": "Counter example",
        "language": "tla",
        "entrypoint": "Counter.tla",
        "configs": ["Counter.cfg"],
    },
    "resources": {
        "cpu_min": 1,
        "cpu_max": 2,
        "memory_min_mb": 512,
        "memory_max_mb": 4096,
        "timeout_seconds": 120,
    },
}

SWEEP_JOB = {
    "source": {"type": "builtin", "name": "multi-parameter-counter"},
    "verifier": {"name": "tlc", "version": "dev"},
    "verification": {
        "name": "Two parameters",
        "language": "tla",
        "entrypoint": "MultiParameterCounter.tla",
        "configs": ["MultiParameterCounter.cfg"],
        "parameter_sets": [
            {"MCTBlocks": 2, "MaxEpoch": 1},
            {"MCTBlocks": 5, "MaxEpoch": 2},
        ],
    },
    "resources": {
        "cpu_min": 1,
        "cpu_max": 2,
        "memory_min_mb": 512,
        "memory_max_mb": 4096,
        "timeout_seconds": 120,
    },
}

EPOCH_JOB = {
    "source": {"type": "builtin", "name": "epoch-counter"},
    "verifier": {"name": "tlc", "version": "dev"},
    "verification": {
        "name": "Epoch sweep 1-10",
        "language": "tla",
        "entrypoint": "EpochCounter.tla",
        "configs": ["EpochCounter.cfg"],
        "sweeps": {"MaxEpoch": {"start": 1, "stop": 10, "step": 1}},
    },
    "resources": {
        "cpu_min": 1,
        "cpu_max": 2,
        "memory_min_mb": 512,
        "memory_max_mb": 4096,
        "timeout_seconds": 120,
    },
}

GITHUB_JOB = {
    "source": {
        "type": "github",
        "repository": "https://github.com/relab/formal-modeling-beefy-artifacts",
        "commit": "REPLACE_WITH_FULL_40_CHARACTER_COMMIT_SHA",
    },
    "verifier": {"name": "tlc", "version": "dev"},
    "verification": {
        "name": "GitHub models",
        "language": "tla",
        "cases": [
            {
                "entrypoint": "PATH/TO/Model.tla",
                "configs": ["PATH/TO/First.cfg", "PATH/TO/Second.cfg"],
            }
        ],
        "sweeps": {"MaxEpoch": {"start": 1, "stop": 3, "step": 1}},
    },
    "resources": {
        "cpu_min": 1,
        "cpu_max": 2,
        "memory_min_mb": 1024,
        "memory_max_mb": 8192,
        "timeout_seconds": 600,
    },
}


APALACHE_JOB = {
    "source": {"type": "builtin", "name": "counter-safe"},
    "verifier": {"name": "apalache", "version": "0.58.3"},
    "verification": {
        "name": "Apalache bounded counter",
        "language": "tla",
        "entrypoint": "ApalacheCounter.tla",
        "configs": ["ApalacheCounter.cfg"],
        "apalache": {
            "mode": "bounded",
            "length": 10,
            "run_safety": True,
            "invariant": "WithinBound",
        },
    },
    "resources": {
        "cpu_min": 1,
        "cpu_max": 2,
        "memory_min_mb": 4096,
        "memory_max_mb": 8192,
        "timeout_seconds": 300,
    },
}

QUINT_JOB = {
    "source": {"type": "builtin", "name": "counter-safe"},
    "verifier": {"name": "quint", "version": "0.32.0"},
    "verification": {
        "name": "Quint counter simulation",
        "language": "quint",
        "entrypoint": "Counter.qnt",
        "quint": {"mode": "run", "backend": "tlc"},
        "custom_args": ["--invariant=safe", "--max-steps=10", "--max-samples=100"],
    },
    "resources": {
        "cpu_min": 1,
        "cpu_max": 2,
        "memory_min_mb": 512,
        "memory_max_mb": 4096,
        "timeout_seconds": 120,
    },
}

TLAPS_JOB = {
    "source": {"type": "builtin", "name": "proof-counter"},
    "verifier": {"name": "tlaps", "version": "1.6.0-pre"},
    "verification": {
        "name": "TLAPS counter proof",
        "language": "tla",
        "entrypoint": "CounterProof.tla",
    },
    "resources": {
        "cpu_min": 1,
        "cpu_max": 2,
        "memory_min_mb": 512,
        "memory_max_mb": 4096,
        "timeout_seconds": 120,
    },
}

INLINE_JOB = {
    "source": {
        "type": "inline",
        "files": {
            "Counter.tla": "---------------- MODULE Counter ----------------\nEXTENDS Naturals\nVARIABLE x\nInit == x = 0\nNext == /\\ x < 2\n        /\\ x' = x + 1\nSpec == Init /\\ [][Next]_x\nSafe == x <= 2\n=================================================",
            "Counter.cfg": "SPECIFICATION Spec\nINVARIANT Safe\nCHECK_DEADLOCK FALSE\n",
        },
    },
    "verifier": {"name": "tlc", "version": "dev"},
    "verification": {
        "name": "Inline counter",
        "language": "tla",
        "entrypoint": "Counter.tla",
        "configs": ["Counter.cfg"],
    },
    "resources": {
        "cpu_min": 1,
        "cpu_max": 2,
        "memory_min_mb": 512,
        "memory_max_mb": 4096,
        "timeout_seconds": 120,
    },
}

JOB_SCHEMA = {
    "type": "object",
    "required": ["source", "verifier", "verification", "resources"],
    "properties": {
        "source": {
            "type": "object",
            "description": "Use builtin, github, or inline source.",
            "properties": {
                "type": {"type": "string", "enum": ["builtin", "github", "inline"]},
                "name": {"type": "string", "description": "Built-in test folder"},
                "repository": {
                    "type": "string",
                    "description": "Public HTTPS github.com repository",
                },
                "commit": {
                    "type": "string",
                    "description": "Full 40-character commit SHA",
                },
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 50,
                    "minItems": 1,
                    "description": "Optional public GitHub paths including model, config and dependencies. Up to 1 MB total. Omit for a full checkout.",
                },
                "files": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Map of relative paths to UTF-8 source text",
                },
            },
            "required": ["type"],
        },
        "verifier": {
            "type": "object",
            "required": ["name"],
            "properties": {
                "name": {"type": "string"},
                "version": {
                    "type": "string",
                    "default": "default",
                    "description": "An exact registration, default to follow the admin setting, or latest for the highest registered stable number.",
                },
                "expected_version": {
                    "type": "string",
                    "description": "Reject the job if the selected version changed since preview.",
                },
            },
        },
        "verification": {
            "type": "object",
            "description": "Each config/model/parameter combination becomes a child run. At most 100 runs per batch.",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Optional batch display name",
                },
                "language": {"type": "string", "example": "tla"},
                "entrypoint": {"type": "string"},
                "config": {"type": ["string", "null"]},
                "configs": {"type": "array", "items": {"type": ["string", "null"]}},
                "cases": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "entrypoint": {"type": "string"},
                            "configs": {
                                "type": "array",
                                "items": {"type": ["string", "null"]},
                            },
                        },
                    },
                },
                "parameter_sets": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": {
                            "oneOf": [{"type": "integer"}, {"type": "string"}]
                        },
                    },
                    "description": "Exact combinations; values in the same object stay paired",
                },
                "sweeps": {
                    "type": "object",
                    "description": "Independent parameters; cross product of ranges/lists",
                    "additionalProperties": {
                        "oneOf": [
                            {
                                "type": "array",
                                "items": {
                                    "oneOf": [{"type": "integer"}, {"type": "string"}]
                                },
                            },
                            {
                                "type": "object",
                                "properties": {
                                    "start": {"type": "integer"},
                                    "stop": {"type": "integer"},
                                    "step": {"type": "integer"},
                                },
                            },
                            {
                                "type": "object",
                                "properties": {
                                    "values": {
                                        "type": "array",
                                        "items": {
                                            "oneOf": [
                                                {"type": "integer"},
                                                {"type": "string"},
                                            ]
                                        },
                                    }
                                },
                            },
                        ]
                    },
                },
                "parameter_file": {
                    "type": "string",
                    "description": "TLA file containing rewritten definitions",
                },
                "fault_scenarios": {
                    "type": "array",
                    "description": "Named fault scenarios. The model must explicitly define these fault operators; no Docker faults are injected.",
                    "items": {
                        "type": "object",
                        "required": ["name", "parameters"],
                        "properties": {
                            "name": {"type": "string"},
                            "parameters": {
                                "type": "object",
                                "additionalProperties": {
                                    "oneOf": [{"type": "integer"}, {"type": "string"}]
                                },
                            },
                        },
                    },
                },
                "tlc": {
                    "type": "object",
                    "description": "Dedicated TLC mode, action coverage, and random simulation configuration.",
                    "properties": {
                        "mode": {"type": "string", "enum": ["modelcheck", "simulate"]},
                        "coverage_interval": {
                            "type": "integer",
                            "minimum": 0,
                            "maximum": 120,
                        },
                        "simulation_depth": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100000,
                        },
                        "simulation_runs": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 10000,
                        },
                        "seed": {"type": "integer", "minimum": 0},
                    },
                },
                "apalache": {
                    "type": "object",
                    "description": "Mode: bounded/simulate/inductive, length (max steps), max_run, invariant, property (inductive), temporal, run_safety and run_temporal (safety first, temporal second).",
                },
                "quint": {
                    "type": "object",
                    "description": "Quint command mode and backend",
                },
                "custom_args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Only allowlisted verifier flags",
                },
            },
        },
        "resources": {
            "type": "object",
            "properties": {
                "cpu_min": {"type": "integer", "minimum": 1},
                "cpu_max": {"type": "integer", "minimum": 1},
                "memory_min_mb": {"type": "integer", "minimum": 256},
                "memory_max_mb": {"type": "integer", "minimum": 256},
                "timeout_seconds": {"type": "integer", "minimum": 1},
            },
        },
    },
}

VERIFIER_SCHEMA = {
    "type": "object",
    "required": ["name", "version", "image"],
    "properties": {
        "name": {"type": "string"},
        "version": {"type": "string"},
        "image": {"type": "string"},
        "platforms": {"type": "array", "items": {"type": "string"}},
        "max_cpu": {"type": "integer"},
        "max_memory_mb": {"type": "integer"},
        "max_timeout_seconds": {"type": "integer"},
        "enabled": {"type": "boolean"},
    },
}

USER_SCHEMA = {
    "type": "object",
    "required": ["name"],
    "properties": {
        "name": {"type": "string"},
        "role": {"type": "string", "enum": ["user", "operator", "admin"]},
        "duration_hours": {"type": "integer", "minimum": 1, "maximum": 87600},
        "expires_at": {
            "type": ["string", "null"],
            "description": "UTC ISO-8601 timestamp or null; do not combine with duration_hours",
        },
    },
}


API = {
    ("get", "/api/v1/admin/verifier-updates"): (
        "Administration",
        "View verifier updates",
        "Lists saved settings, active versions, check times and runner errors. No automatic checks run until an administrator enables them.",
    ),
    ("put", "/api/v1/admin/verifier-updates/{name}"): (
        "Administration",
        "Set a verifier default",
        "Pin a version or schedule automatic release checks. New builds run on the verification runners. The current default stays active while the update is tested. Saving again requests a fresh check.",
    ),
    ("get", "/api/v1/metrics"): (
        "Runners",
        "Resource and performance metrics",
        "Recent run statistics and sampled resource use. Pass hours=24 (1 to 168). Admins and operators see all jobs; users see their own.",
    ),
    ("get", "/api/v1/verifier-options"): (
        "Verifiers",
        "Documented and approved CLI flags",
        "Descriptions are independent of version. When a verifier is selected, available flags are checked against that installed image and an allowlist. If version is omitted, the registered version is selected automatically.",
    ),
    ("post", "/api/v1/config/inspect"): (
        "Batches",
        "Preview model and review configuration",
        "Statically inspect a TLC or Apalache .cfg file (GitHub revision, inline files or installed test), list named safety/temporal checks and warnings. This does not prove configuration validity or execute the verifier.",
    ),
    ("get", "/api/v1/admin/verifiers/{verifier_id}/latest-release"): (
        "Administration",
        "Check latest official release",
        "Admin only. Fetches cached release information from the known upstream repository. This does not install or activate any executable.",
    ),
    ("post", "/api/v1/admin/verifiers/{verifier_id}/upgrade"): (
        "Administration",
        "Register a locally installed newer version",
        "Admin only. Requires new image tag already installed on a compatible runner. Creates a new registration so historical job versions remain unchanged.",
    ),
    ("get", "/api/v1/verifiers"): (
        "Verifiers",
        "List registered verifiers",
        "Returns enabled verifiers, the is_default marker and automatically discovered built-in tests.",
    ),
    ("post", "/api/v1/admin/verifiers"): (
        "Administration",
        "Register or update a verifier",
        "Admin only. Register locally installed `verification/` images. This manual registration endpoint does not build images.",
    ),
    ("post", "/api/v1/admin/users"): (
        "Administration",
        "Create a user API key",
        "Admin only. The new API key is returned only when the user is created.",
    ),
    ("get", "/api/v1/me"): (
        "Access",
        "Inspect active identity",
        "Current account, role and access expiration.",
    ),
    ("get", "/api/v1/admin/users"): (
        "Access",
        "List accounts",
        "Admin only. Lists roles, active status and expiry, never API keys.",
    ),
    ("patch", "/api/v1/admin/users/{user_id}"): (
        "Access",
        "Update role and expiration",
        "Admin only. Update active, role, expiration or duration_hours; bootstrap admin protected.",
    ),
    ("post", "/api/v1/admin/users/{user_id}/revoke"): (
        "Access",
        "Revoke account and invalidate key",
        "Admin only. Existing sessions stop working at next request; completed runs remain.",
    ),
    ("post", "/api/v1/admin/users/{user_id}/rotate-key"): (
        "Access",
        "Rotate account key",
        "Admin only. New key returned once; existing key invalidated.",
    ),
    ("get", "/api/v1/jobs/{job_id}/report"): (
        "Batches",
        "CI batch report",
        "Poll for conclusion: pending, success, violation, error, cancelled. Contains the resolved verifier version, batch and child run IDs, source_links, traces, failures, metrics and retry_events with runner IDs, capacities, memory limits and outcomes.",
    ),
    ("post", "/api/v1/admin/verifiers/{verifier_id}/refresh-flags"): (
        "Verifiers",
        "Refresh approved CLI flags",
        "Admin only. Inspects installed verifier CLI via runner; persists safe intersection in database.",
    ),
    ("get", "/api/v1/jobs"): (
        "Batches",
        "List verification batches",
        "Returns the latest 100 batches. Regular users see only their own.",
    ),
    ("post", "/api/v1/jobs"): (
        "Batches",
        "Create a verification batch",
        "One submission creates a parent batch with child runs for each model/configuration/parameter combination. Maximum 100 runs.",
    ),
    ("get", "/api/v1/jobs/{job_id}"): (
        "Batches",
        "View one batch",
        "Shows the parent status, summary and all child runs.",
    ),
    ("get", "/api/v1/jobs/{job_id}/runs/{run_id}"): (
        "Batches",
        "View a run and its result",
        "Includes progress, stage timings, bounded-versus-inductive method, step metrics, trace, and retry attempts when available.",
    ),
    ("post", "/api/v1/jobs/{job_id}/cancel"): (
        "Batches",
        "Cancel unfinished runs",
        "Cancels queued runs and requests cancellation of running ones.",
    ),
    ("get", "/api/v1/runners"): (
        "Runners",
        "List runner capacity",
        "Runner availability, platforms, allocated CPU and memory without internal URLs.",
    ),
    ("get", "/api/v1/admin/stats"): (
        "Administration",
        "Get platform statistics",
        "Operator or admin only.",
    ),
    ("get", "/api/v1/admin/runners"): (
        "Administration",
        "List internal runner information",
        "Operator or admin only. Includes private runner URLs.",
    ),
    ("get", "/api/v1/admin/runners/{runner_id}"): (
        "Administration",
        "Runner details",
        "Operator or admin only. Includes historical statistics and active runs.",
    ),
    ("get", "/api/v1/admin/runners/{runner_id}/stats"): (
        "Administration",
        "Runner statistics",
        "Operator or admin only. Same detailed information as runner detail.",
    ),
    ("post", "/api/v1/admin/runners/{runner_id}/{action}"): (
        "Administration",
        "Control a runner",
        "Operator: drain, resume, ping, cancel-all. Admin additionally: reset. This path accepts only those actions.",
    ),
    ("delete", "/api/v1/admin/runners/{runner_id}"): (
        "Administration",
        "Remove an unused runner",
        "Admin only. Rejected if runner has job history.",
    ),
}


def example(name, data, description):
    return {"summary": name, "description": description, "value": data}


REQUESTS = {
    ("put", "/api/v1/admin/verifier-updates/{name}"): {
        "schema": {
            "type": "object",
            "required": ["mode"],
            "additionalProperties": False,
            "properties": {
                "mode": {"type": "string", "enum": ["pinned", "latest", "rolling"]},
                "version": {
                    "type": "string",
                    "description": "Required only in pinned mode",
                },
                "install": {
                    "type": "boolean",
                    "description": "Build a numbered pin on missing runners even when it is already registered.",
                },
            },
        },
        "examples": {
            "latest": example(
                "Follow stable releases",
                {"mode": "latest"},
                "For TLC, Apalache or Quint",
            ),
            "pin": example(
                "Pin Apalache",
                {"mode": "pinned", "version": "0.58.3"},
                "Install this release if missing",
            ),
            "rolling": example(
                "Follow TLAPS builds", {"mode": "rolling"}, "For TLAPS only"
            ),
        },
    },
    ("post", "/api/v1/jobs"): {
        "schema": JOB_SCHEMA,
        "examples": {
            "builtin": example("Built-in test", BUILTIN_JOB, "Submit one TLC check"),
            "simulation": example(
                "TLC random simulation with coverage",
                {
                    **BUILTIN_JOB,
                    "verification": {
                        **BUILTIN_JOB["verification"],
                        "name": "Simulation and coverage",
                        "tlc": {
                            "mode": "simulate",
                            "coverage_interval": 1,
                            "simulation_depth": 20,
                            "simulation_runs": 100,
                            "seed": 42,
                        },
                    },
                },
                "Simulation samples behaviors; results do not prove global safety",
            ),
            "faults": example(
                "Two fault scenarios",
                {
                    **BUILTIN_JOB,
                    "source": {"type": "builtin", "name": "fault-scenario-counter"},
                    "verification": {
                        "name": "Fault enabled vs disabled",
                        "entrypoint": "FaultCounter.tla",
                        "configs": ["FaultCounter.cfg"],
                        "fault_scenarios": [
                            {"name": "Normal", "parameters": {"FaultsEnabled": 0}},
                            {
                                "name": "Fault enabled",
                                "parameters": {"FaultsEnabled": 1},
                            },
                        ],
                        "tlc": {"mode": "modelcheck", "coverage_interval": 1},
                    },
                },
                "Runs two model-defined scenarios, not real operating-system faults",
            ),
            "paired": example(
                "Exact parameter combinations",
                SWEEP_JOB,
                "Exactly two runs with paired values",
            ),
            "sweep": example(
                "Integer range", EPOCH_JOB, "Ten runs for MaxEpoch 1 through 10"
            ),
            "transaction_commit": example(
                "Two-phase commit from GitHub",
                json.loads(
                    (Path(__file__).parent / "static/two-phase.json").read_text()
                ),
                "TLC 1.7.4 with three files at a pinned revision",
            ),
            "github": example(
                "GitHub + multiple configs",
                GITHUB_JOB,
                "Replace the SHA and paths with real values before trying",
            ),
            "inline": example(
                "Inline files", INLINE_JOB, "Upload source contents directly as JSON"
            ),
            "apalache": example(
                "Apalache bounded check",
                APALACHE_JOB,
                "Requires the registered Apalache verifier image",
            ),
            "quint": example(
                "Quint simulation", QUINT_JOB, "Requires the registered Quint verifier"
            ),
            "tlaps": example(
                "TLAPS proof checking",
                TLAPS_JOB,
                "Requires the registered TLAPS verifier",
            ),
        },
    },
    ("post", "/api/v1/config/inspect"): {
        "schema": {
            "type": "object",
            "required": ["source", "verifier", "verification"],
            "properties": {
                "source": JOB_SCHEMA["properties"]["source"],
                "verifier": JOB_SCHEMA["properties"]["verifier"],
                "verification": {
                    "type": "object",
                    "properties": {
                        "entrypoint": {"type": "string"},
                        "config": {"type": ["string", "null"]},
                    },
                },
            },
        },
        "examples": {
            "inline": example(
                "Check uploaded files",
                {
                    "source": {
                        "type": "inline",
                        "files": {
                            "Counter.tla": "---- MODULE Counter ----\nVARIABLE x\nInit == x = 0\nNext == x' = x\nSafe == x = 0\nSpec == Init /\\ [][Next]_<<x>>\n====",
                            "Counter.cfg": "SPECIFICATION Spec\nINVARIANT Safe\n",
                        },
                    },
                    "verifier": {"name": "tlc", "version": "dev"},
                    "verification": {
                        "entrypoint": "Counter.tla",
                        "config": "Counter.cfg",
                    },
                },
                "Static review only",
            )
        },
    },
    ("post", "/api/v1/admin/verifiers/{verifier_id}/upgrade"): {
        "schema": {
            "type": "object",
            "required": ["version", "image"],
            "properties": {"version": {"type": "string"}, "image": {"type": "string"}},
        },
        "examples": {
            "new_version": example(
                "Register installed new image",
                {"version": "0.59.0", "image": "verification/apalache:0.59.0"},
                "Build and install the image on an online runner first",
            )
        },
    },
    ("post", "/api/v1/admin/verifiers"): {
        "schema": VERIFIER_SCHEMA,
        "examples": {
            "tlc": example(
                "Register TLC",
                {
                    "name": "tlc",
                    "version": "dev",
                    "image": "verification/tlc:dev",
                    "platforms": ["linux/amd64", "linux/arm64"],
                    "max_cpu": 8,
                    "max_memory_mb": 16384,
                    "max_timeout_seconds": 3600,
                },
                "Requires admin role",
            )
        },
    },
    ("post", "/api/v1/admin/users"): {
        "schema": USER_SCHEMA,
        "examples": {
            "standard": example(
                "Create regular user",
                {"name": "student-1", "role": "user"},
                "Requires admin role",
            ),
            "ci": example(
                "30-day CI account",
                {"name": "gitlab-ci", "role": "user", "duration_hours": 720},
                "Store the returned key in CI secrets",
            ),
        },
    },
    ("patch", "/api/v1/admin/users/{user_id}"): {
        "schema": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "enum": ["user", "operator", "admin"]},
                "active": {"type": "boolean"},
                "duration_hours": {"type": "integer"},
                "expires_at": {"type": ["string", "null"]},
            },
        },
        "examples": {
            "renew": example(
                "Extend for 7 days",
                {"duration_hours": 168},
                "Access duration from update time",
            ),
            "disable": example(
                "Disable access",
                {"active": False},
                "Does not invalidate key hash; use revoke to invalidate irreversibly",
            ),
        },
    },
}


def setup_docs(app):
    def make_openapi():
        if app.openapi_schema:
            return app.openapi_schema

        public_routes = [
            route
            for route in app.routes
            if getattr(route, "path", "").startswith("/api/v1/")
        ]
        schema = get_openapi(
            title="Verification Platform API",
            version="1.0.0",
            description=(
                "Submit TLA+, TLAPS, Apalache and Quint verification batches, view grouped runs, "
                "and inspect runner capacity. Use **Authorize** with `X-API-Key`. "
                "These endpoints can also be called from the website with a browser session. "
                "Internal runner endpoints are deliberately excluded from public API documentation."
            ),
            routes=public_routes,
            tags=[
                {"name": tag}
                for tag in (
                    "Verifiers",
                    "Batches",
                    "Runners",
                    "Access",
                    "Administration",
                )
            ],
        )
        schema.setdefault("components", {}).setdefault("securitySchemes", {})[
            "ApiKeyAuth"
        ] = {
            "type": "apiKey",
            "in": "header",
            "name": "X-API-Key",
            "description": "Your API key. Do not put it in URLs or share screenshots containing it.",
        }
        for (method, path), (tag, summary, description) in API.items():
            operation = schema.get("paths", {}).get(path, {}).get(method)
            if operation is None:
                continue
            operation["tags"] = [tag]
            operation["summary"] = summary
            operation["description"] = description
            operation["security"] = [{"ApiKeyAuth": []}]
            if (method, path) == ("get", "/api/v1/verifier-options"):
                operation["parameters"] = [
                    {
                        "in": "query",
                        "name": "name",
                        "required": False,
                        "schema": {"type": "string"},
                        "description": "Verifier name; selects installed CLI verification",
                    },
                    {
                        "in": "query",
                        "name": "version",
                        "required": False,
                        "schema": {"type": "string"},
                        "description": "Registered verifier version to inspect",
                    },
                ]
            if (method, path) in REQUESTS:
                definition = REQUESTS[(method, path)]
                operation["requestBody"] = {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": definition["schema"],
                            "examples": definition["examples"],
                        }
                    },
                }
            responses = operation.setdefault("responses", {})
            responses.setdefault("401", {"description": "API key missing or invalid"})
            responses.setdefault("403", {"description": "Insufficient permissions"})
        app.openapi_schema = schema
        return schema

    app.openapi = make_openapi
