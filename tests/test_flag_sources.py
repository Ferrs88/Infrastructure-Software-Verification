import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controller"))

from commands import flag_catalog, match_available_flags, validate_custom_args
from flag_sources import check_source, parse_descriptions, SOURCES, documentation


def test_official_source_urls_and_rejection():
    for url in SOURCES.values():
        assert check_source(url) == url
    for url in (
        "http://localhost/foo",
        "https://127.0.0.1/foo",
        "https://github.com.evil.example/a/b/blob/main/X.md",
        "https://user:secret@github.com/a/b/blob/main/X.md",
        "https://github.com:8443/a/b/blob/main/X.md",
    ):
        with pytest.raises(ValueError):
            check_source(url)


def test_descriptions_from_tlc_markdown():
    raw = """### Command-Line Options
`-workers` num or `auto` Specifies the number of TLC worker threads.
`-depth` num Specifies the depth of random simulation.
`-deadlock` This tells TLC not to check for deadlock.
"""
    result = parse_descriptions(raw, ["-workers", "-depth", "-simulate"])
    assert "worker threads" in result["-workers"]
    assert "random simulation" in result["-depth"]
    assert "-simulate" not in result


def test_descriptions_from_apalache_html():
    raw = """<!doctype html><html><body><ul><li><code>--timeout-smt</code> sets the time limit for a single SMT query, in seconds.</li><li><code>--algo</code> lets you choose a search algorithm: incremental or offline.</li></ul></body></html>"""
    result = parse_descriptions(raw, ["--timeout-smt", "--algo"])
    assert "SMT query" in result["--timeout-smt"]
    assert "search algorithm" in result["--algo"]


def test_fetched_docs_have_descriptions(monkeypatch):
    import flag_sources

    class FakeResponse:
        status_code = 200
        headers = {"Content-Type": "text/plain"}

        def iter_content(self, size):
            yield b"`-workers` num Specifies number of worker threads running TLC."

        def close(self):
            pass

    monkeypatch.setattr(
        flag_sources.requests, "get", lambda *args, **kwargs: FakeResponse()
    )
    result = documentation("tlc", SOURCES["tlc"], flag_catalog()["tlc"]["flags"])
    assert "worker threads" in result["-workers"]


def test_tlc_flags_validated_and_subcommands_detected():
    assert validate_custom_args(
        "tlc", ["-workers=2", "-coverage=1", "-simulate", "-depth=20"]
    ) == ["-workers=2", "-coverage=1", "-simulate", "-depth=20"]
    for args in (
        ["-workers=0"],
        ["-workers=100"],
        ["-depth=10"],
        ["-config=/tmp/foo"],
        ["-workers=2", "-workers=3"],
    ):
        with pytest.raises(ValueError):
            validate_custom_args("tlc", args)
    found = match_available_flags(
        "tlc", {"modelcheck": ["-workers", "-coverage", "-help"]}
    )
    assert {x["name"] for x in found} == {"-workers", "-coverage"}
