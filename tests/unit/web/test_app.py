"""Web app over ASGI: guards, REST lifecycle, SSE, WebSocket, uploads, reports and shutdown."""

from __future__ import annotations

import json
import tempfile
import threading
import time
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from starlette.datastructures import Headers
from starlette.websockets import WebSocketDisconnect

from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.models import AuditReport
from hulansiao.core.ports import FixedClock, ProgressEvent
from hulansiao.service.audit import AuditService
from hulansiao.service.config import load_settings
from hulansiao.web import app as web_app
from hulansiao.web.app import (
    REPORT_CSP,
    UI_CSP,
    SecurityMiddleware,
    WebConfig,
    create_app,
    host_of,
    safe_filename,
)
from hulansiao.web.jobs import Job, JobProgress, JobStatus, Runner
from hulansiao_testkit.decks import build_deck, numbered
from hulansiao_testkit.pdfs import citation_fixture_paper, pitch_deck_pdf

AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
BASE = "http://127.0.0.1:8790"
#: TestClient.websocket_connect ignores base_url, so sockets get absolute URLs.
WS_BASE = "ws://127.0.0.1:8790"
CSRF = {"X-Hulansiao": "1"}
POST_TEXT = "A fictional guru says one AI agent replaced forty engineers overnight."


@pytest.fixture(scope="module")
def deck_bytes() -> bytes:
    return build_deck(numbered(20, skip=range(16, 20)), title="Fixture bakery deck")


@pytest.fixture(scope="module")
def report(tmp_path_factory: pytest.TempPathFactory, deck_bytes: bytes) -> AuditReport:
    path = tmp_path_factory.mktemp("deck") / "deck.pptx"
    path.write_bytes(deck_bytes)
    return AuditService(clock=FixedClock(AT)).audit(str(path))


@pytest.fixture
def uploads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Send upload directories to a private temp root so leftovers can be counted."""
    root = tmp_path / "tmp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def upload_dirs(root: Path) -> list[Path]:
    return sorted(root.glob("hulansiao-upload-*"))


#: The data home (audit store) of the current test; set by the autouse fixture below.
_DATA_HOME: dict[str, Path] = {}


@pytest.fixture(autouse=True)
def data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Apps built by client_for keep their audit store in this test's temp directory."""
    home = tmp_path / "data-home"
    monkeypatch.setitem(_DATA_HOME, "path", home)
    return home


def client_for(
    runner: Runner | None = None, *, limits: Limits = DEFAULT_LIMITS, history: bool = True
) -> TestClient:
    settings = load_settings(env={"HULANSIAO_HOME": str(_DATA_HOME["path"])})
    config = WebConfig(settings=settings, limits=limits, history=history)
    return TestClient(create_app(config, runner=runner), base_url=BASE)


def quick(report: AuditReport) -> Runner:
    def run(job: Job) -> AuditReport:
        JobProgress(job).emit(ProgressEvent(stage="engine", message="checking", fraction=0.5))
        return report

    return run


def blocking(started: threading.Event) -> Runner:
    def run(job: Job) -> AuditReport:
        started.set()
        job.cancel._event.wait(10)
        job.cancel.raise_if_cancelled()
        raise AssertionError("blocking runner was never cancelled")

    return run


def read_sse(client: TestClient, url: str, **headers: str) -> list[tuple[int, str, Any]]:
    with client.stream("GET", url, headers=headers) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())
    assert body.startswith("retry: 3000\n\n")
    events = []
    for block in body.split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if not line.startswith(":")
        )
        if "event" in fields:
            events.append((int(fields["id"]), fields["event"], json.loads(fields["data"])))
    return events


def submit_text(client: TestClient, text: str = POST_TEXT) -> dict[str, Any]:
    response = client.post("/api/audits", data={"target": text}, headers=CSRF)
    assert response.status_code == 202, response.text
    body: dict[str, Any] = response.json()
    return body


def wait_status(client: TestClient, job_id: str, status: str) -> None:
    deadline = time.monotonic() + 10
    while client.get(f"/api/audits/{job_id}").json()["status"] != status:
        assert time.monotonic() < deadline, f"audit never reached {status}"
        time.sleep(0.02)


# ------------------------------------------------------------------------------ shell


def test_health_config_and_ui_shell() -> None:
    with client_for() as client:
        health = client.get("/api/health").json()
        assert health["status"] == "ok"
        assert health["jobs"] == {"running": 0, "queued": 0}
        config = client.get("/api/config").json()
        assert [p["name"] for p in config["providers"]] == [
            "gemini",
            "anthropic",
            "openai",
            "openrouter",
            "ollama",
        ]
        assert all(isinstance(p["server_key"], bool) for p in config["providers"])
        assert not any(p["server_key"] for p in config["providers"] if p["name"] != "ollama")
        assert config["max_upload_mb"] == 200
        page = client.get("/")
        assert page.status_code == 200
        assert '<script src="/static/app.js"></script>' in page.text
        assert page.headers["content-security-policy"] == UI_CSP
        assert page.headers["x-content-type-options"] == "nosniff"
        assert page.headers["referrer-policy"] == "no-referrer"
        script = client.get("/static/app.js")
        assert script.status_code == 200
        assert "javascript" in script.headers["content-type"]
        for sink in (".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            assert sink not in script.text, sink
        assert client.get("/static/styles.css").status_code == 200
        assert client.get("/api/openapi.json").json()["info"]["title"] == "hulansiao"


def test_prefix_route_opens_the_ui_for_urls_only() -> None:
    with client_for() as client:
        for path in ("/https://example.com/post?id=7", "/http:/example.com/a", "/HTTPS://x.io"):
            response = client.get(path)
            assert response.status_code == 200, path
            assert "<title>hulansiao" in response.text
        for path in ("/etc/passwd", "/api/unknown", "/favicon.ico"):
            response = client.get(path)
            assert response.status_code == 404, path
            assert response.json()["error"]["code"] == "not_found"


# ------------------------------------------------------------------------------ guards


def test_host_origin_and_csrf_guards() -> None:
    with client_for() as client:
        assert client.get("/api/health", headers={"host": "[::1]:8790"}).status_code == 200
        assert client.get("/api/health", headers={"host": "localhost"}).status_code == 200
        rebinding = client.get("/api/health", headers={"host": "attacker.example:8790"})
        assert rebinding.status_code == 403
        assert rebinding.json()["error"]["message"] == "invalid Host header"
        no_header = client.post("/api/audits", data={"target": POST_TEXT})
        assert no_header.status_code == 403
        assert "x-hulansiao" in no_header.json()["error"]["message"]
        for origin in ("http://attacker.example", "null", "http://127.0.0.1:9999"):
            crossed = client.post(
                "/api/audits", data={"target": POST_TEXT}, headers={**CSRF, "origin": origin}
            )
            assert crossed.status_code == 403, origin
        same = client.post("/api/audits", headers={**CSRF, "origin": BASE})
        assert same.status_code == 400
        assert same.json()["error"]["message"] == "nothing to audit"
        assert client.delete("/api/audits/job_x").status_code == 403
        with (
            pytest.raises(WebSocketDisconnect) as refused,
            client.websocket_connect(
                f"{WS_BASE}/api/audits/job_x/ws", headers={"origin": "http://attacker.example"}
            ),
        ):
            pass
        assert refused.value.code == 1008


def test_host_of_and_body_size_rules() -> None:
    assert host_of("127.0.0.1:8790") == "127.0.0.1"
    assert host_of("[::1]:8790") == "::1"
    assert host_of("[::1]") == "::1"
    assert host_of("LocalHost") == "localhost"

    async def app(scope: Any, receive: Any, send: Any) -> None:
        raise AssertionError("not reached")

    guard = SecurityMiddleware(app, allowed_hosts=["127.0.0.1"], max_body=100)
    scope = {"type": "http", "method": "POST"}

    def status(**headers: str) -> int | None:
        refusal = guard.refusal(scope, Headers(headers={"host": "127.0.0.1", **headers}))
        return None if refusal is None else refusal.status_code

    assert status(**{"x-hulansiao": "1", "content-length": "100"}) is None
    assert status(**{"x-hulansiao": "1"}) is None
    assert status(**{"x-hulansiao": "1", "content-length": "101"}) == 413
    assert status(**{"x-hulansiao": "1", "content-length": "1e3"}) == 400
    assert status(**{"x-hulansiao": "1", "transfer-encoding": "chunked"}) == 411
    assert status(**{"x-hulansiao": "0", "content-length": "1"}) == 403


def test_safe_filename() -> None:
    assert safe_filename("../../etc/passwd") == "passwd"
    assert safe_filename("C:\\Users\\a\\Q3 deck.pptx") == "Q3_deck.pptx"
    assert safe_filename(".hidden.pptx") == "hidden.pptx"
    assert safe_filename("募資簡報 v2.pptx") == "募資簡報_v2.pptx"
    assert safe_filename("...") == "upload.bin"
    assert len(safe_filename("a" * 500 + ".pptx")) == 120


# ------------------------------------------------------------------------------ lifecycle


def test_text_audit_streams_progress_to_done(report: AuditReport) -> None:
    with client_for(quick(report)) as client:
        job = submit_text(client)
        assert job["status"] in ("queued", "running", "done")
        assert job["kind"] == "social"
        assert job["links"]["events"] == f"/api/audits/{job['id']}/events"
        events = read_sse(client, job["links"]["events"])
        assert [kind for _, kind, _ in events] == ["queued", "started", "progress", "done"]
        assert [seq for seq, _, _ in events] == [0, 1, 2, 3]
        assert events[2][2] == {"stage": "engine", "message": "checking", "fraction": 0.5}
        assert events[3][2]["score"] == report.score.value
        resumed = read_sse(client, job["links"]["events"], **{"last-event-id": "1"})
        assert [seq for seq, _, _ in resumed] == [2, 3]
        garbage = read_sse(client, job["links"]["events"], **{"last-event-id": "abc"})
        assert len(garbage) == 4
        for invalid in ("--1", "9" * 5000):
            assert len(read_sse(client, job["links"]["events"], **{"last-event-id": invalid})) == 4
        for seen in ("3", "999"):
            stopped = client.get(job["links"]["events"], headers={"last-event-id": seen})
            assert stopped.status_code == 204
            assert not stopped.content
        detail = client.get(job["links"]["self"]).json()
        assert detail["status"] == "done"
        assert detail["findings"] == len(report.findings)
        listed = client.get("/api/audits").json()["audits"]
        assert [item["id"] for item in listed] == [job["id"]]


def test_reports_view_and_cards_are_served(report: AuditReport) -> None:
    with client_for(quick(report)) as client:
        job = submit_text(client)
        read_sse(client, job["links"]["events"])
        links = job["links"]
        html = client.get(links["html"])
        assert html.status_code == 200
        assert html.headers["content-security-policy"] == REPORT_CSP
        assert "<!doctype html>" in html.text
        served = AuditReport.model_validate_json(client.get(links["json"]).text)
        assert served.id == report.id
        assert client.get(links["md"]).text.startswith("# hulansiao report")
        view = client.get(links["view"]).json()
        assert view["score"] == report.score.value
        assert view["band_label"][1]
        finding = view["findings"][0]
        assert finding["detector"] == "pptx.pagination"
        assert finding["evidence"][0]["where"]
        for layout, size in (("landscape", (1200, 630)), ("portrait", (1080, 1350))):
            card = client.get(links["png"], params={"layout": layout})
            assert card.headers["content-type"] == "image/png"
            with Image.open(BytesIO(card.content)) as image:
                assert image.size == size
        assert client.get(links["png"], params={"layout": "square"}).status_code == 400
        unknown = client.get(f"/api/audits/{job['id']}/report.pdf")
        assert unknown.status_code == 400
        assert "unknown report format" in unknown.json()["error"]["message"]


def test_unfinished_and_unknown_audits() -> None:
    started = threading.Event()
    with client_for(blocking(started)) as client:
        job = submit_text(client)
        assert started.wait(5)
        wait_status(client, job["id"], "running")
        early = client.get(job["links"]["json"])
        assert early.status_code == 409
        assert early.json()["error"]["code"] == "not_ready"
        cancelled = client.delete(job["links"]["self"], headers=CSRF).json()
        assert cancelled["cancelled"] is True
        events = read_sse(client, job["links"]["events"])
        assert events[-1][1] == "cancelled"
        again = client.delete(job["links"]["self"], headers=CSRF).json()
        assert again == {"id": job["id"], "cancelled": False, "status": "cancelled"}
        for method, path in (
            ("GET", "/api/audits/job_missing"),
            ("GET", "/api/audits/job_missing/events"),
            ("GET", "/api/audits/job_missing/view"),
            ("GET", "/api/audits/job_missing/card.png"),
            ("DELETE", "/api/audits/job_missing"),
        ):
            response = client.request(method, path, headers=CSRF)
            assert response.status_code == 404, path
            assert response.json()["error"]["code"] == "not_found"


def test_websocket_streams_events_and_cancels() -> None:
    started = threading.Event()
    with client_for(blocking(started)) as client:
        job = submit_text(client)
        with client.websocket_connect(
            WS_BASE + job["links"]["ws"], headers={"origin": BASE}
        ) as socket:
            assert socket.receive_json()["type"] == "queued"
            assert socket.receive_json()["type"] == "started"
            socket.send_text("not json")
            socket.send_json(["not", "an", "object"])
            socket.send_json({"action": "cancel"})
            final = socket.receive_json()
            assert final["type"] == "cancelled"
            assert final["data"]["reason"].endswith("cancelled by user")
            with pytest.raises(WebSocketDisconnect) as closed:
                socket.receive_json()
            assert closed.value.code == 1000


def test_websocket_resume_and_unknown_job(report: AuditReport) -> None:
    with client_for(quick(report)) as client:
        job = submit_text(client)
        read_sse(client, job["links"]["events"])
        with client.websocket_connect(f"{WS_BASE}{job['links']['ws']}?after=1") as socket:
            assert [socket.receive_json()["seq"] for _ in range(2)] == [2, 3]
        with client.websocket_connect(f"{WS_BASE}{job['links']['ws']}?after=3") as socket:
            with pytest.raises(WebSocketDisconnect) as ended:
                socket.receive_json()
            assert ended.value.code == 1000
        with client.websocket_connect(f"{WS_BASE}/api/audits/job_missing/ws") as socket:
            message = socket.receive_json()
            assert message["type"] == "error"
            assert message["data"]["code"] == "not_found"


def test_lifespan_shutdown_cancels_running_audits() -> None:
    started = threading.Event()
    client = client_for(blocking(started))
    with client:
        job = submit_text(client)
        assert started.wait(5)
    manager = client.app.state.jobs  # type: ignore[attr-defined]
    assert manager.get(job["id"]).status is JobStatus.CANCELLED
    assert manager.closed


def test_closed_server_answers_busy() -> None:
    with client_for() as client:
        client.app.state.jobs.close()  # type: ignore[attr-defined]
        response = client.post("/api/audits", data={"target": POST_TEXT}, headers=CSRF)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "busy"
        assert client.get("/api/health").json()["status"] == "closing"


# ------------------------------------------------------------------------------ input


def test_uploaded_deck_runs_the_real_engine_and_is_cleaned_up(
    deck_bytes: bytes, uploads: Path
) -> None:
    with client_for() as client:
        response = client.post(
            "/api/audits",
            files={"file": ("../../Q3 deck.pptx", deck_bytes, "application/octet-stream")},
            headers=CSRF,
        )
        assert response.status_code == 202, response.text
        job = response.json()
        assert job["display"] == "Q3_deck.pptx"
        assert job["kind"] == "pptx"
        events = read_sse(client, job["links"]["events"])
        assert events[-1][1] == "done", events[-1]
        served = AuditReport.model_validate_json(client.get(job["links"]["json"]).text)
        assert [f.detector for f in served.findings] == ["pptx.pagination"]
        assert served.target.display_name == "Q3_deck.pptx"
        deadline = time.monotonic() + 5
        while upload_dirs(uploads):
            assert time.monotonic() < deadline, "upload directory was not removed"
            time.sleep(0.02)


def test_pdf_upload_progress_and_report_use_the_final_deck_kind() -> None:
    with client_for() as client:
        response = client.post(
            "/api/audits",
            files={"file": ("report.pdf", pitch_deck_pdf(), "application/pdf")},
            headers=CSRF,
        )
        assert response.status_code == 202
        links = response.json()["links"]
        events = read_sse(client, links["events"])
        assert events[0][2]["kind"] == "pdf"
        assert events[-1][1] == "done"
        assert events[-1][2]["kind"] == "pptx"
        assert client.get(links["self"]).json()["kind"] == "pptx"
        assert client.get("/api/audits").json()["audits"][0]["kind"] == "pptx"
        view = client.get(links["view"]).json()
        assert view["engine"] == "pptx_forensics"
        gap = next(f for f in view["findings"] if f["detector"] == "pptx.pagination")
        assert "report.pdf, page 3" in gap["evidence"][0]["where"]


def test_pdf_mode_override_is_scoped_to_one_upload(data_home: Path) -> None:
    settings = load_settings(env={"HULANSIAO_HOME": str(data_home), "HULANSIAO_OFFLINE": "1"})
    app = create_app(WebConfig(settings=settings))
    paper = citation_fixture_paper()
    with TestClient(app, base_url=BASE) as client:
        assert not client.get("/api/config").json()["scholarly_lookups"]
        for mode, expected in (("report", "pptx_forensics"), ("auto", "paper_forensics")):
            response = client.post(
                "/api/audits",
                files={"file": ("study.pdf", paper, "application/pdf")},
                data={"pdf_mode": mode},
                headers=CSRF,
            )
            assert response.status_code == 202
            links = response.json()["links"]
            assert read_sse(client, links["events"])[-1][1] == "done"
            assert client.get(links["self"]).json()["pdf_mode"] == mode
            assert client.get(links["view"]).json()["engine"] == expected


def test_pdf_mode_rejects_non_pdf_text_without_falling_back() -> None:
    with client_for() as client:
        response = client.post(
            "/api/audits", data={"target": POST_TEXT, "pdf_mode": "report"}, headers=CSRF
        )
        assert response.status_code == 202
        job = response.json()
        assert job["pdf_mode"] == "report"
        _, event, error = read_sse(client, job["links"]["events"])[-1]
        assert event == "error"
        assert error["code"] == "unsupported_target"


def test_pdf_mode_validation_before_scheduling(uploads: Path) -> None:
    with client_for() as client:
        for value, status in ((["paper", "report"], 400), ("", 400), ("slides", 422)):
            response = client.post(
                "/api/audits",
                files={"file": ("deck.pdf", pitch_deck_pdf(), "application/pdf")},
                data={"pdf_mode": value},
                headers=CSRF,
            )
            assert response.status_code == status
        assert client.get("/api/audits").json()["audits"] == []
        assert not upload_dirs(uploads)


@pytest.mark.parametrize(
    ("name", "content", "status", "code"),
    [
        ("empty.pptx", b"", 400, "input_error"),
        ("old.ppt", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 64, 415, "unsupported_target"),
        ("big.pptx", b"PK" + b"\0" * 4096, 413, "limit_exceeded"),
    ],
)
def test_rejected_uploads_leave_nothing_behind(
    uploads: Path, name: str, content: bytes, status: int, code: str
) -> None:
    with client_for(limits=Limits(max_input_bytes=1024)) as client:
        response = client.post(
            "/api/audits", files={"file": (name, content, "application/octet-stream")}, headers=CSRF
        )
        assert response.status_code == status, response.text
        assert response.json()["error"]["code"] == code
        assert upload_dirs(uploads) == []


def test_upload_is_removed_when_routing_fails_unexpectedly(
    deck_bytes: bytes, uploads: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_route(raw: str, **_: object) -> object:
        raise RecursionError("maximum recursion depth exceeded while decoding a JSON array")

    monkeypatch.setattr(web_app, "route", broken_route)
    with client_for() as client, pytest.raises(RecursionError):
        client.post(
            "/api/audits",
            files={"file": ("deck.pptx", deck_bytes, "application/octet-stream")},
            headers=CSRF,
        )
    assert upload_dirs(uploads) == []


@pytest.mark.parametrize("text", ["/etc/passwd", "~/.ssh/id_ed25519", "./notes.txt", "deck.pptx"])
def test_text_input_never_names_server_side_files(text: str) -> None:
    with client_for() as client:
        response = client.post("/api/audits", data={"target": text}, headers=CSRF)
        assert response.status_code == 400
        assert response.json()["error"]["message"] == "local file paths are not accepted here"


def test_whitespace_only_input_is_refused() -> None:
    with client_for() as client:
        response = client.post("/api/audits", data={"target": "   \n"}, headers=CSRF)
        assert response.status_code == 400
        assert response.json()["error"]["hint"].startswith("Paste a URL")


@pytest.mark.parametrize(
    ("url", "message", "hint"),
    [
        ("https://news.fictional.tw／story", "full-width punctuation (／)", "Retype the address"),
        ("https://news.fictional.tw：8080/story", "full-width punctuation (：)", "Retype"),
        ("https://[2001:db8::1/fictional", "a malformed host", "Check the host part"),
        ("https://[zzz]/x", "a malformed host", "Check the host part"),
    ],
)
def test_malformed_urls_are_refused_with_a_hint(url: str, message: str, hint: str) -> None:
    """URLs that urlsplit refuses (IME full-width punctuation, broken [IPv6]) are a 400."""
    with client_for() as client:
        response = client.post("/api/audits", data={"target": url}, headers=CSRF)
        assert response.status_code == 400, response.text
        error = response.json()["error"]
        assert error["code"] == "input_error"
        assert error["message"].startswith(f"URL has {message}")
        assert error["message"].endswith(url)
        assert error["hint"].startswith(hint)
        assert client.get("/api/health").json()["jobs"] == {"running": 0, "queued": 0}


# ------------------------------------------------------------------------------ history


def audit_upload(client: TestClient, deck_bytes: bytes, name: str) -> dict[str, Any]:
    response = client.post(
        "/api/audits", files={"file": (name, deck_bytes, "application/octet-stream")}, headers=CSRF
    )
    assert response.status_code == 202, response.text
    job: dict[str, Any] = response.json()
    assert read_sse(client, job["links"]["events"])[-1][1] == "done"
    finished: dict[str, Any] = client.get(job["links"]["self"]).json()
    return finished


def test_finished_audits_are_kept_in_the_history(deck_bytes: bytes, data_home: Path) -> None:
    with client_for() as client:
        assert client.get("/api/health").json()["history"] == "on"
        first = audit_upload(client, deck_bytes, "Q3 deck.pptx")
        second = audit_upload(client, deck_bytes, "Q4 deck.pptx")
        listed = client.get("/api/history").json()["reports"]
        assert [r["id"] for r in listed] == [second["report_id"], first["report_id"]]
        entry = listed[1]
        assert entry["display_name"] == "Q3_deck.pptx"
        assert (entry["score"], entry["band"], entry["finding_count"]) == (75.0, "HYPE", 1)
        assert entry["band_label"] == ["Hype", "過度炒作"]
        assert entry["links"]["view"] == f"/api/history/{first['report_id']}/view"
        assert entry["links"]["interrogate"] == f"/api/audits/{first['report_id']}/interrogate"
        found = client.get("/api/history", params={"query": "q3"}).json()["reports"]
        assert [r["id"] for r in found] == [first["report_id"]]
        page = client.get("/api/history", params={"limit": "1", "offset": "1"}).json()
        assert [r["id"] for r in page["reports"]] == [first["report_id"]]

        saved = AuditReport.model_validate_json(client.get(entry["links"]["json"]).text)
        assert saved.id == first["report_id"]
        assert [f.detector for f in saved.findings] == ["pptx.pagination"]
        html = client.get(entry["links"]["html"])
        assert html.headers["content-security-policy"] == REPORT_CSP
        assert client.get(entry["links"]["md"]).text.startswith("# hulansiao report")
        assert client.get(entry["links"]["view"]).json()["score"] == 75.0
        card = client.get(entry["links"]["png"], params={"layout": "portrait"})
        assert Image.open(BytesIO(card.content)).size[0] < Image.open(BytesIO(card.content)).size[1]
        assert client.get(f"/api/history/{first['report_id']}/report.pdf").status_code == 400

        deleted = client.delete(entry["links"]["self"], headers=CSRF)
        assert deleted.json() == {"id": first["report_id"], "deleted": True}
        assert client.delete(entry["links"]["self"], headers=CSRF).status_code == 404
        assert client.delete(f"/api/history/{second['report_id']}").status_code == 403
        assert client.get(entry["links"]["json"]).json()["error"]["code"] == "not_found"
        assert [r["id"] for r in client.get("/api/history").json()["reports"]] == [
            second["report_id"]
        ]
    assert (data_home / "hulansiao.sqlite3").is_file()


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"limit": "0"}, "limit must be between 1 and 500"),
        ({"limit": "501"}, "limit must be between 1 and 500"),
        ({"offset": "-1"}, "offset must not be negative"),
        ({"query": "x" * 201}, "the search text is longer than 200 characters"),
    ],
)
def test_history_paging_is_validated(params: dict[str, str], message: str) -> None:
    with client_for() as client:
        response = client.get("/api/history", params=params)
        assert response.status_code == 400
        assert response.json()["error"]["message"] == message


def test_history_off_answers_not_found(deck_bytes: bytes, data_home: Path) -> None:
    with client_for(history=False) as client:
        assert client.get("/api/health").json()["history"] == "off"
        job = audit_upload(client, deck_bytes, "deck.pptx")
        response = client.get("/api/history")
        assert response.status_code == 404
        assert "without --no-history" in response.json()["error"]["hint"]
        assert client.get(f"/api/history/{job['report_id']}/view").status_code == 404
    with client_for() as client:
        assert client.get("/api/history").json() == {"reports": []}


def test_unopenable_store_keeps_audits_running(deck_bytes: bytes, data_home: Path) -> None:
    data_home.mkdir()
    (data_home / "hulansiao.sqlite3").write_bytes(b"fictional bytes that are not SQLite " * 8)
    with client_for() as client:
        assert client.get("/api/health").json()["history"] == "unavailable"
        job = audit_upload(client, deck_bytes, "deck.pptx")
        assert job["status"] == "done"
        response = client.get("/api/history")
        assert response.status_code == 500
        error = response.json()["error"]
        assert error["code"] == "store_error"
        assert "is damaged" in error["message"]
        assert "HULANSIAO_HOME" in error["hint"]


def test_custom_runners_keep_no_history(report: AuditReport) -> None:
    with client_for(quick(report)) as client:
        assert client.get("/api/health").json()["history"] == "off"
        assert client.get("/api/history").status_code == 404


@pytest.mark.parametrize("server_enabled", [True, False])
def test_official_data_is_a_per_job_option_and_independent_of_ai(
    data_home: Path,
    report: AuditReport,
    deck_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
    *,
    server_enabled: bool,
) -> None:
    from hulansiao.core.options import OFFICIAL_DATA
    from hulansiao.core.router import Target
    from hulansiao.service.audit import AuditOutcome

    observed: list[tuple[bool, str | None]] = []

    def inspect(service: AuditService, target: Target, **kwargs: object) -> AuditOutcome:
        del target, kwargs
        observed.append((service.require_review, service.options.get(OFFICIAL_DATA)))
        return AuditOutcome(report)

    monkeypatch.setattr(AuditService, "audit_outcome", inspect)
    settings = load_settings(
        env={
            "HULANSIAO_HOME": str(data_home),
            "HULANSIAO_OFFICIAL_DATA": "1" if server_enabled else "0",
        }
    )
    with TestClient(create_app(WebConfig(settings=settings)), base_url=BASE) as client:
        config = client.get("/api/config").json()
        assert config["official_data"] is server_enabled
        assert config["official_data_available"]
        assert not config["server_keyed"]
        files = {"file": ("private.pptx", deck_bytes, "application/octet-stream")}
        submitted = client.post(
            "/api/audits", headers=CSRF, data={"official_data": "true"}, files=files
        )
        assert submitted.status_code == 202
        assert submitted.json()["official_data"] is True
        wait_status(client, submitted.json()["id"], "done")
        for extra in ({"official_data": "false"}, {}):
            response = client.post("/api/audits", headers=CSRF, data={"target": POST_TEXT, **extra})
            assert response.status_code == 202
            result = response.json()
            wait_status(client, result["id"], "done")
            assert client.get(result["links"]["self"]).json()["official_data"] is server_enabled
        expected = "1" if server_enabled else None
        assert observed == [(False, "1"), (False, expected), (False, expected)]


@pytest.mark.parametrize(
    "mode", [{"HULANSIAO_OFFLINE": "1"}, {"HULANSIAO_MOCK_UPSTREAM": "http://127.0.0.1:8791"}]
)
def test_offline_or_mock_cannot_enable_real_official_data_checks(
    data_home: Path,
    report: AuditReport,
    mode: dict[str, str],
) -> None:
    settings = load_settings(
        env={
            "HULANSIAO_HOME": str(data_home),
            "HULANSIAO_OFFICIAL_DATA": "1",
            **mode,
        }
    )
    with TestClient(
        create_app(WebConfig(settings=settings), runner=quick(report)), base_url=BASE
    ) as client:
        config = client.get("/api/config").json()
        assert not config["official_data_available"]
        assert not config["official_data"]
        refused = client.post(
            "/api/audits", headers=CSRF, data={"target": POST_TEXT, "official_data": "true"}
        )
        assert refused.status_code == 409
        assert "offline" in refused.text
        assert client.get("/api/audits").json()["audits"] == []
        response = client.post("/api/audits", headers=CSRF, data={"target": POST_TEXT})
        assert response.status_code == 202
        assert response.json()["official_data"] is False


def test_official_data_requires_one_boolean_field(report: AuditReport) -> None:
    with client_for(quick(report)) as client:
        for value, status in ((["true", "false"], 400), ("maybe", 422)):
            response = client.post(
                "/api/audits", headers=CSRF, data={"target": POST_TEXT, "official_data": value}
            )
            assert response.status_code == status
        assert client.get("/api/audits").json()["audits"] == []


@pytest.mark.parametrize(
    ("amount", "rating", "status"),
    [(490, "agrees", "source_match"), (600, "differs", "source_difference")],
)
def test_official_data_upload_joins_a_fixed_download_to_the_exact_local_claim(
    monkeypatch: pytest.MonkeyPatch,
    amount: int,
    rating: str,
    status: str,
) -> None:
    from unittest.mock import Mock

    from hulansiao.core.ports import FetchResult
    from hulansiao.engines.disclosures import ENDPOINT
    from hulansiao.net.http import HttpFetcher
    from hulansiao_testkit.decks import SlideSpec

    claim = f"雪梧工坊（9762）2020 年 11 月單月營收為新台幣 {amount} 萬元。"
    raw = build_deck([SlideSpec("月度收入", body=claim)])
    rows = [
        {
            "公司代號": "9762",
            "公司名稱": "雪梧工坊",
            "資料年月": "10911",
            "出表日期": "1091219",
            "營業收入-當月營收": "4900",
        }
    ]
    get = Mock(return_value=FetchResult(ENDPOINT, 200, {}, json.dumps(rows).encode(), AT))
    post = Mock(side_effect=AssertionError("official checks cannot send a report"))
    monkeypatch.setattr(HttpFetcher, "get", get)
    monkeypatch.setattr(HttpFetcher, "post", post)
    with client_for() as web:
        for enabled in (False, True, False):
            upload = web.post(
                "/api/audits",
                headers=CSRF,
                files={"file": ("private-9762.pptx", raw, "application/octet-stream")},
                data={"official_data": "true"} if enabled else {},
            )
            assert upload.status_code == 202
            job = upload.json()
            wait_status(web, job["id"], "done")
            report = web.get(job["links"]["json"]).json()
            entries = report["inventory"]["entries"]
            (matched,) = [entry for entry in entries if entry["passage"]["quote"] == claim]
            if enabled:
                (source,) = matched["sources"]
                assert matched["status"] == status
                assert source["rating"] == rating
                view = web.get(job["links"]["view"]).json()
                (line,) = [item["text"] for item in view["inventory"] if item["status"] == status]
                assert claim in line
                assert ENDPOINT in line
                assert "4900 千元" in line
                assert source["source"]["url"] == ENDPOINT
                assert "4900 千元" in source["source"]["quote"]
            else:
                assert matched["sources"] == []
    get.assert_called_once_with(ENDPOINT, trusted=True)
    post.assert_not_called()
