import json
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import requests

SOURCES = json.loads((Path(__file__).parent / "flag_sources.json").read_text())
TRUSTED = {
    "apalache-mc.org",
    "raw.githubusercontent.com",
    "github.com",
    "proofs.tlapl.us",
    "docs.quint-lang.org",
}


class TextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "nav"):
            self.hidden += 1
        if tag in ("p", "li", "div", "h1", "h2", "h3", "h4", "pre", "br"):
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav") and self.hidden:
            self.hidden -= 1
        if tag in ("p", "li", "div", "h1", "h2", "h3", "h4", "pre"):
            self.text.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)


def check_source(url):
    if not isinstance(url, str) or len(url) > 500:
        raise ValueError("Documentation URL is invalid")
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.hostname not in TRUSTED
        or parts.username
        or parts.password
        or parts.port
        or parts.fragment
    ):
        raise ValueError(
            "Use an HTTPS documentation URL on an approved public documentation host"
        )
    if parts.hostname == "github.com" and not re.fullmatch(
        r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(blob|raw)/[A-Za-z0-9_.\-/]+", parts.path
    ):
        raise ValueError("GitHub documentation must be a repository file")
    if parts.hostname == "raw.githubusercontent.com" and not re.fullmatch(
        r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_.\-/]+", parts.path
    ):
        raise ValueError("GitHub raw documentation must be a repository file")
    return url


def fetch_text(url):
    check_source(url)
    response = requests.get(
        url,
        timeout=5,
        allow_redirects=False,
        stream=True,
        headers={"User-Agent": "VerificationPlatform/1.0"},
    )
    try:
        if response.status_code != 200:
            raise ValueError("Documentation returned HTTP " + str(response.status_code))
        if not any(
            kind in response.headers.get("Content-Type", "text/plain").lower()
            for kind in ("text/", "application/octet-stream")
        ):
            raise ValueError("Documentation must be HTML or text")
        content = bytearray()
        for part in response.iter_content(16384):
            content.extend(part)
            if len(content) > 350000:
                raise ValueError("Documentation is too large")
        return content.decode("utf-8", "replace")
    finally:
        response.close()


def parse_descriptions(content, flag_names):
    if re.search(r"<html|<!doctype", content[:400], re.I):
        parser = TextParser()
        parser.feed(content)
        content = "".join(parser.text)
    result = {}
    lines = [re.sub(r"\s+", " ", line).strip(" `*\t") for line in content.splitlines()]
    for name in flag_names:
        pattern = re.compile(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])")
        best = ""
        for idx, line in enumerate(lines):
            if not pattern.search(line):
                continue
            if len(line) > 380:
                continue
            explanation = re.sub(
                r"^[-*\s`]*" + re.escape(name) + r"\b[^a-zA-Z]{0,10}", "", line
            ).strip()
            if len(explanation) < 20 or explanation.startswith("="):
                explanation = next(
                    (
                        s
                        for s in lines[idx + 1 : idx + 4]
                        if 22 <= len(s) <= 280 and not s.startswith(("$", "--"))
                    ),
                    "",
                )
            if len(explanation) >= 20 and not explanation.startswith(
                ("$", "apalache-mc", "java ")
            ):
                best = explanation[:260]
                break
        if best:
            result[name] = best
    return result


def documentation(name, url, flags):
    raw = fetch_text(url)
    return parse_descriptions(raw, [flag["name"] for flag in flags])
