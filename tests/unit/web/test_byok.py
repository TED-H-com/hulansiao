"""Bring your own key over the web app: the user's key drives one audit's LLM stage and shows
up nowhere else (logs, job JSON, reports, error responses, the history database)."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hulansiao.core.errors import ConfigError
from hulansiao.engines.adversarial import STAGE
from hulansiao.mock_upstream.server import create_app as create_mock_upstream
from hulansiao.service.adapters import MOCK_UPSTREAM_KEY, usable_provider
from hulansiao.service.config import load_settings
from hulansiao.web.app import WebConfig, create_app
from hulansiao_testkit.decks import SlideSpec, build_deck
from hulansiao_testkit.upstream import asgi_handler

BASE = "http://127.0.0.1:8790"
CSRF = {"X-Hulansiao": "1"}
KEY = "byok-web-key-fictional-8152"
MODEL = "fictional-model-9"
OWN = {"X-Hulansiao-LLM": "openai", "X-Hulansiao-LLM-Key": KEY, "X-Hulansiao-LLM-Model": MODEL}
MOCK_HOST = "mock.test"
SLIDES = (
    SlideSpec("Lumen Pastry Robotics", body="Robotic lamination for small bakeries", printed="1"),
    SlideSpec(
        "Traction",
        body="Monthly orders grew 400% in 2026\nWe are the fastest-growing bakery robot maker",
        printed="2",
    ),
    SlideSpec("Team", body="Founded in 2025 by two pastry engineers", printed="5"),
)
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


@pytest.fixture(scope="module")
def deck() -> bytes:
    return build_deck(SLIDES, title="Lumen Pastry Robotics seed deck")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "data-home"


@pytest.fixture
def upstream() -> Iterator[respx.MockRouter]:
    """Every request to the mock host is answered by the Local Mock Upstream app in process;
    any other outgoing request fails the test."""
    with respx.mock(assert_all_called=False) as router:
        router.route(host=MOCK_HOST).mock(side_effect=asgi_handler(create_mock_upstream()))
        yield router


def app_for(home: Path, **env: str) -> FastAPI:
    return create_app(WebConfig(settings=load_settings(env={"HULANSIAO_HOME": str(home), **env})))


def client(home: Path, **env: str) -> TestClient:
    return TestClient(app_for(home, **env), base_url=BASE)


def upload(web: TestClient, deck: bytes, headers: dict[str, str]) -> tuple[int, str]:
    """Start an audit of the deck; the response's status and body."""
    files = {"file": ("lumen-deck.pptx", deck, PPTX)}
    response = web.post("/api/audits", files=files, headers={**CSRF, **headers})
    return response.status_code, response.text


def started(web: TestClient, deck: bytes, headers: dict[str, str]) -> str:
    status, body = upload(web, deck, headers)
    assert status == 202, body
    job_id: str = json.loads(body)["id"]
    return job_id


def finished(web: TestClient, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 60
    while True:
        job: dict[str, Any] = web.get(f"/api/audits/{job_id}").json()
        if job["status"] in ("done", "failed", "cancelled"):
            return job
        assert time.monotonic() < deadline, "the audit never finished"
        time.sleep(0.05)


def stage(report: dict[str, Any]) -> dict[str, Any]:
    records: list[dict[str, Any]] = [r for r in report["stages"] if r["name"] == STAGE]
    (record,) = records
    return record


def stored_bytes(home: Path) -> bytes:
    """Everything the server wrote to its data home: the SQLite store with its WAL files."""
    return b"".join(path.read_bytes() for path in sorted(home.rglob("*")) if path.is_file())


def test_own_key_runs_the_llm_stage_and_is_kept_nowhere(
    deck: bytes, home: Path, upstream: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    seen: list[str] = []
    app = app_for(home, HULANSIAO_MOCK_UPSTREAM=f"http://{MOCK_HOST}")
    with TestClient(app, base_url=BASE) as web:
        status, created = upload(web, deck, OWN)
        assert status == 202, created
        job_id = json.loads(created)["id"]
        job = finished(web, job_id)
        assert job["status"] == "done", job
        report = web.get(f"/api/audits/{job_id}/report.json").json()
        record = stage(report)
        assert record["status"] == "RAN"
        assert record["detail"].startswith(f"openai {MODEL} as vc_due_diligence:")
        assert any(f["basis"] == "PROBABILISTIC" for f in report["findings"])
        assert app.state.jobs.get(job_id).llm is None, "the one-off client was released"
        seen.append(created)
        seen.extend(
            web.get(path).text
            for path in (
                f"/api/audits/{job_id}",
                "/api/audits",
                f"/api/audits/{job_id}/events",
                f"/api/audits/{job_id}/view",
                f"/api/audits/{job_id}/report.md",
                f"/api/audits/{job_id}/report.html",
                f"/api/history/{report['id']}/report.json",
                "/api/history",
            )
        )
    calls = [call.request for call in upstream.calls]
    assert calls, "the LLM stage reached the mock upstream"
    for request in calls:
        assert request.url.path == "/openai/v1/chat/completions"
        assert request.headers["authorization"] == f"Bearer {MOCK_UPSTREAM_KEY}"
        assert json.loads(request.content)["model"] == MODEL
    for text in (*seen, caplog.text):
        assert KEY not in text
    assert KEY.encode() not in stored_bytes(home)


def test_without_own_key_the_server_settings_decide(deck: bytes, home: Path) -> None:
    with respx.mock(assert_all_called=False), client(home) as web:
        job_id = started(web, deck, {})
        assert finished(web, job_id)["status"] == "done"
        record = stage(web.get(f"/api/audits/{job_id}/report.json").json())
    assert (record["status"], record["detail"]) == ("SKIPPED", "no LLM provider configured")


def test_a_provider_echoing_the_key_is_scrubbed_everywhere(
    deck: bytes, home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    echo = httpx.Response(
        401, json={"error": {"code": "invalid_api_key", "message": f"Incorrect key {KEY}"}}
    )
    with (
        respx.mock(assert_all_called=False) as router,
        client(home, HULANSIAO_OPENAI_BASE_URL="https://llm.example.org/openai") as web,
    ):
        route = router.route(host="llm.example.org").mock(return_value=echo)
        job_id = started(web, deck, OWN)
        assert finished(web, job_id)["status"] == "done"
        report_text = web.get(f"/api/audits/{job_id}/report.json").text
        view_text = web.get(f"/api/audits/{job_id}/view").text
    assert route.calls.last.request.headers["authorization"] == f"Bearer {KEY}"
    report = json.loads(report_text)
    assert stage(report)["status"] == "FAILED"
    assert any("answered HTTP 401" in notice for notice in report["notices"])
    for text in (report_text, view_text, caplog.text):
        assert KEY not in text
    assert KEY.encode() not in stored_bytes(home)


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        ({"X-Hulansiao-LLM": "nonsense-provider"}, "unknown LLM provider"),
        ({**OWN, "X-Hulansiao-LLM-Model": "two words"}, "the model name is not usable"),
        ({**OWN, "X-Hulansiao-LLM-Model": f"gpt/{KEY}"}, "the model field holds the API key"),
        ({**OWN, "X-Hulansiao-LLM-Key": "x" * 600}, "the API key is not usable"),
        ({"X-Hulansiao-LLM": "anthropic"}, "the anthropic provider needs an API key"),
        ({"X-Hulansiao-LLM-Key": KEY}, "an LLM key or model was sent without its provider"),
    ],
)
def test_unusable_own_key_settings_are_refused_without_echo(
    deck: bytes, home: Path, headers: dict[str, str], message: str
) -> None:
    with respx.mock(assert_all_called=False), client(home) as web:
        status, body = upload(web, deck, headers)
        listed = web.get("/api/audits").json()["audits"]
    assert status == 400
    error = json.loads(body)["error"]
    assert (error["code"], error["message"]) == ("input_error", message)
    for value in headers.values():
        if value not in ("openai", "anthropic"):
            assert value not in body
    assert listed == [], "no audit was started"


def test_offline_refuses_a_remote_provider_with_the_command_line_message(
    deck: bytes, home: Path
) -> None:
    with pytest.raises(ConfigError) as cli:
        usable_provider(
            load_settings(
                env={
                    "HULANSIAO_HOME": str(home),
                    "HULANSIAO_LLM": "openai",
                    "HULANSIAO_OFFLINE": "1",
                    "OPENAI_API_KEY": "server-key-openai-0002",
                }
            )
        )
    with respx.mock(assert_all_called=False), client(home, HULANSIAO_OFFLINE="1") as web:
        status, body = upload(web, deck, OWN)
    assert status == 409
    error = json.loads(body)["error"]
    assert error == {
        "code": "llm_not_allowed",
        "message": cli.value.message,
        "hint": cli.value.hint,
    }
    assert KEY not in body


def test_config_tells_the_dialog_which_providers_need_a_key(home: Path) -> None:
    with client(home) as web:
        providers = {p["name"]: p for p in web.get("/api/config").json()["providers"]}
    assert providers["ollama"]["needs_key"] is False
    assert providers["openai"]["needs_key"] is True
    assert providers["openai"]["model"] == "gpt-6-luna"
