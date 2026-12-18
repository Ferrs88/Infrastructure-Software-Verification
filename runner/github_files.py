import re
from pathlib import Path, PurePosixPath
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download_files(source, destination):
    repo = source["repository"].rstrip("/").removesuffix(".git")
    if not re.fullmatch(
        r"https://github.com/[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", repo
    ):
        raise ValueError("Invalid GitHub repository")
    revision = source["commit"]
    if repo.rsplit("/", 1)[1] in (".", "..") or not re.fullmatch(
        "[0-9a-fA-F]{40}", revision
    ):
        raise ValueError("Use a repository and full commit hash")
    if not 1 <= len(source["paths"]) <= 50:
        raise ValueError("Select 1 to 50 files")
    url = (
        "https://raw.githubusercontent.com/"
        + repo.split("github.com/")[1]
        + "/"
        + revision
        + "/"
    )
    remaining = 1048576
    opener = build_opener(NoRedirect)
    for name in source["paths"]:
        path = PurePosixPath(name)
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in name
            or str(path) != name
        ):
            raise ValueError("Invalid GitHub file path")
        if path.suffix not in (".tla", ".cfg", ".qnt", ".json"):
            raise ValueError("Unsupported GitHub file")
        with opener.open(url + quote(name), timeout=15) as response:
            body = response.read(remaining + 1)
        remaining -= len(body)
        if remaining < 0:
            raise ValueError("Selected GitHub files exceed 1 MB")
        body.decode("utf-8")
        target = Path(destination) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as file:
            file.write(body)
