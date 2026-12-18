import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError


class Client:
    def __init__(self, url, key):
        self.url = url.rstrip("/")
        self.key = key

    def request(self, path, data=None, method=None):
        headers = {"X-API-Key": self.key, "Accept": "application/json"}
        body = None
        if data is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data).encode()
        request = Request(self.url + path, data=body, headers=headers, method=method)
        try:
            with urlopen(request, timeout=30) as response:
                content = response.read()
                return json.loads(content) if content else None
        except HTTPError as error:
            raise RuntimeError(
                f"{method or request.get_method()} {path}: HTTP {error.code}: {error.read().decode()[:500]}"
            ) from error

    def submit(self, payload):
        return self.request("/api/v1/jobs", payload)

    def wait(self, batch_id, timeout=600, interval=2):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            report = self.request(f"/api/v1/jobs/{batch_id}/report")
            if report["conclusion"] != "pending":
                return report
            time.sleep(interval)
        raise TimeoutError("Batch still pending: " + batch_id)


def client_from_env(admin=False):
    key_name = "VERIFY_ADMIN_KEY" if admin else "VERIFY_API_KEY"
    key = os.environ.get(key_name)
    if not key:
        raise RuntimeError("Set " + key_name)
    return Client(os.environ.get("VERIFY_URL", "http://localhost:8000"), key)


def result_file(name, output=None):
    if output:
        path = Path(output)
        if not path.suffix:
            path = path.with_suffix(".json")
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        path = Path("results") / f"{name}-{stamp}.json"
    if path.suffix.lower() != ".json" or path.exists():
        raise ValueError(
            f"Choose a new JSON file for the results. Requested path: {path}"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    print("Results:", path, flush=True)
    return path


def save_results(path, results):
    temp = path.with_suffix(".json.tmp")
    data = json.dumps(results, indent=2) + "\n"
    with temp.open("x", encoding="utf-8") as file:
        file.write(data)
    temp.replace(path)
