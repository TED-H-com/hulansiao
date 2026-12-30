"""Smoke-test a running hulansiao web app: health, one real audit over REST, then its reports.

    python scripts/smoke.py http://127.0.0.1:8790 deck.pptx [--expect-band HYPE]

Exits 0 when the audit finishes and the JSON, HTML and PNG reports come back intact, 1
otherwise. Standard library only, so it runs against a container or a systemd service from
any Python 3.12. Proxies from the environment are ignored: the target is a local server.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
FINISHED = {"done", "failed", "cancelled"}


def request(url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None) -> bytes:
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with OPENER.open(req, timeout=30) as response:
        body: bytes = response.read()
        return body


def get_json(url: str) -> Any:
    return json.loads(request(url))


def multipart(path: Path) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    return head + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode(), boundary


def smoke(base: str, path: Path, expect_band: str | None, timeout_s: float) -> list[str]:
    """Run the checks and return the problems found (empty when everything passed)."""
    health = get_json(f"{base}/api/health")
    print(f"health: {health['status']} (hulansiao {health['version']})")
    if health["status"] != "ok":
        return [f"health status is {health['status']!r}"]

    body, boundary = multipart(path)
    headers = {"X-Hulansiao": "1", "Content-Type": f"multipart/form-data; boundary={boundary}"}
    job = json.loads(request(f"{base}/api/audits", data=body, headers=headers))
    started = time.monotonic()
    while job["status"] not in FINISHED:
        if time.monotonic() - started > timeout_s:
            return [f"audit {job['id']} still {job['status']} after {timeout_s:.0f} s"]
        time.sleep(0.25)
        job = get_json(f"{base}{job['links']['self']}")
    elapsed = time.monotonic() - started
    if job["status"] != "done":
        return [f"audit {job['id']} ended {job['status']}: {job.get('error')}"]

    links = job["links"]
    report = get_json(f"{base}{links['json']}")
    print(
        f"audit {job['id']}: {report['title']!r} scored {report['score']['value']:.1f} "
        f"({report['score']['band']}), {len(report['findings'])} finding(s) in {elapsed:.2f} s"
    )
    problems = []
    if expect_band and report["score"]["band"] != expect_band:
        problems.append(f"band {report['score']['band']} != expected {expect_band}")
    if any(not finding["evidence"] for finding in report["findings"]):
        problems.append("a finding has no evidence anchor")
    if b"<!doctype html>" not in request(f"{base}{links['html']}")[:200].lower():
        problems.append("report.html is not an HTML document")
    if not request(f"{base}{links['png']}").startswith(b"\x89PNG\r\n\x1a\n"):
        problems.append("card.png is not a PNG")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("base_url", help="e.g. http://127.0.0.1:8790")
    parser.add_argument("file", type=Path, help="file to upload and audit")
    parser.add_argument("--expect-band", help="fail unless the score band matches, e.g. HYPE")
    parser.add_argument("--timeout", type=float, default=120.0, help="seconds to wait")
    args = parser.parse_args()
    try:
        problems = smoke(args.base_url.rstrip("/"), args.file, args.expect_band, args.timeout)
    except (urllib.error.URLError, OSError, KeyError, ValueError) as exc:
        problems = [f"{type(exc).__name__}: {exc}"]
    for problem in problems:
        print(f"FAIL: {problem}", file=sys.stderr)
    if not problems:
        print("smoke test passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
