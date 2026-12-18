import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "controller"))
from summaries import job_label, source_description, summarize_runs


def test_group_counts():
    runs = [
        SimpleNamespace(status=status)
        for status in ["SUCCEEDED", "VIOLATED", "RUNNING", "QUEUED", "FAILED"]
    ]
    result = summarize_runs(runs)
    assert result["total"] == 5
    assert result["completed"] == 3
    assert result["percent"] == 60
    assert result["violated"] == 1
    assert result["failed"] == 1


def test_batch_name_and_github_source():
    job = SimpleNamespace(
        verification={"name": "BEEFY - epochs 1 to 10"},
        source={"type": "github"},
        verifier_name="tlc",
    )
    assert job_label(job) == "BEEFY - epochs 1 to 10"
    assert (
        source_description(
            {
                "type": "github",
                "repository": "https://github.com/example/repo.git",
                "commit": "a" * 40,
            }
        )
        == "repo @ aaaaaaaa"
    )


def test_no_custom_name_needed():
    job = SimpleNamespace(
        verification={"entrypoint": "models/MultipleActiveRounds.tla"},
        source={"type": "github"},
        verifier_name="tlc",
    )
    assert job_label(job) == "MultipleActiveRounds.tla"
