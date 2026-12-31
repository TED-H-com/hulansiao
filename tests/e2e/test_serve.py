"""`hulansiao serve` as a real subprocess on a real socket: upload, SSE, WebSocket, guards,
and a prompt, clean stop on SIGTERM, and on Ctrl+C while an audit waits for its LLM."""

from __future__ import annotations

import json
import signal
import time
from pathlib import Path

import httpx
import pytest
from websockets.sync.client import connect
from websockets.typing import Origin

from hulansiao import __version__
from hulansiao.core.models import AuditReport
from hulansiao_testkit.decks import build_deck, numbered
from hulansiao_testkit.llm_server import LoopbackProvider
from hulansiao_testkit.server import running_server

pytestmark = pytest.mark.sockets
CSRF = {"X-Hulansiao": "1"}


def test_serve_audits_an_upload_and_stops_on_sigterm(tmp_path: Path) -> None:
    deck = build_deck(numbered(20, skip=range(16, 20)), title="Fixture bakery deck")
    with (
        running_server(tmp_path) as server,
        httpx.Client(base_url=server.base_url, trust_env=False, timeout=60) as http,
    ):
        health = http.get("/api/health")
        assert health.json()["version"] == __version__
        assert health.headers["content-security-policy"].startswith("default-src 'self'")
        refused = http.get("/api/health", headers={"host": "attacker.example"})
        assert refused.status_code == 403

        created = http.post(
            "/api/audits",
            files={"file": ("bakery deck.pptx", deck, "application/octet-stream")},
            headers=CSRF,
        )
        assert created.status_code == 202, created.text
        job = created.json()
        with http.stream("GET", job["links"]["events"]) as stream:
            kinds = [
                line.removeprefix("event: ")
                for line in stream.iter_lines()
                if line.startswith("event: ")
            ]
        assert kinds[0] == "queued"
        assert kinds[-1] == "done"

        ws_url = f"ws://127.0.0.1:{server.port}{job['links']['ws']}"
        with connect(ws_url, origin=Origin(server.base_url), open_timeout=10) as socket:
            replayed = [json.loads(message) for message in socket]
        assert [m["type"] for m in replayed][-1] == "done"
        assert [m["seq"] for m in replayed] == list(range(len(replayed)))

        report = AuditReport.model_validate_json(http.get(job["links"]["json"]).text)
        assert [f.detector for f in report.findings] == ["pptx.pagination"]
        assert report.target.display_name == "bakery_deck.pptx"

        server.process.send_signal(signal.SIGTERM)
        tick = time.monotonic()
        code = server.process.wait(30)
        assert time.monotonic() - tick < 15
        assert code in (0, -signal.SIGTERM)
    log = server.log_path.read_text(errors="replace")
    assert f"http://127.0.0.1:{server.port}/" in log
    assert "Shutting down" in log
    assert "Traceback" not in log


@pytest.mark.usefixtures("terminal_sigint")
def test_ctrl_c_ends_an_audit_that_waits_for_its_llm(tmp_path: Path) -> None:
    deck = build_deck(numbered(20, skip=range(16, 20)), title="Fixture bakery deck")
    own_llm = {"X-Hulansiao-LLM": "ollama", "X-Hulansiao-LLM-Model": "fictional-thinker-1"}
    with (
        LoopbackProvider() as provider,
        running_server(tmp_path, env={"HULANSIAO_OLLAMA_BASE_URL": provider.url}) as server,
        httpx.Client(base_url=server.base_url, trust_env=False, timeout=60) as http,
    ):
        created = http.post(
            "/api/audits",
            files={"file": ("bakery deck.pptx", deck, "application/octet-stream")},
            headers={**CSRF, **own_llm},
        )
        assert created.status_code == 202, created.text
        assert provider.requested.wait(60), "the audit never reached its LLM stage"
        server.process.send_signal(signal.SIGINT)
        tick = time.monotonic()
        assert provider.hung_up.wait(5), "the LLM request outlived Ctrl+C"
        code = server.process.wait(30)
        assert time.monotonic() - tick < 15
        assert code in (0, 130, -signal.SIGINT)
    log = server.log_path.read_text(errors="replace")
    assert "Shutting down" in log
    assert "Traceback" not in log
    assert "client has been closed" not in log
    assert "not saved" not in log
