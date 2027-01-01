"""Operator changes reach a separate running gateway through SQLite and a real browser."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright

from hulansiao.mock_upstream.server import bind, bound_url
from hulansiao.service.demo import DemoService
from hulansiao.service.demo_admin import DemoAdmin
from hulansiao.web.demo_admin import create_admin


@pytest.mark.browser
@pytest.mark.sockets
def test_operator_browser_controls_shared_budget(tmp_path: Path) -> None:
    token = "fictional-chromium-operator-fixture"
    settings = {
        "HULANSIAO_DEMO_ADMIN_TOKEN": token,
        "HULANSIAO_DEMO_DB": str(tmp_path / "gateway.sqlite3"),
        "HULANSIAO_DEMO_MOCK": "http://127.0.0.1:8791",
    }
    gateway = DemoService.from_env(settings)
    peer = "192.0.2.88"
    with gateway.budget.reserve(peer, lease_s=30):
        assert gateway.status(peer).remaining == 2
    sock = bind("127.0.0.1", 0)
    origin = bound_url(sock)
    app = create_admin(DemoAdmin.from_env(settings), port=sock.getsockname()[1])
    config = uvicorn.Config(
        app, log_level="warning", lifespan="off", ws="none", proxy_headers=False
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not server.started:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.goto(origin)
            page.route("**/quota", lambda route: route.fulfill(status=503), times=1)
            page.fill("#password", token)
            page.get_by_role("button", name="檢視額度").click()
            expect(page.locator("#message")).to_contain_text("操作失敗")
            expect(page.locator("#password")).to_have_value("")
            expect(page.locator("#dashboard")).to_be_hidden()
            # A stale dashboard event must never replay a failed sign-in credential.
            service_calls = page.evaluate("""async () => {
                const original = window.fetch;
                let calls = 0;
                window.fetch = (...args) => { calls++; return original(...args); };
                try { await document.getElementById("refresh").onclick(); }
                finally { window.fetch = original; }
                return calls;
            }""")
            assert service_calls == 0
            page.fill("#password", token)
            page.get_by_role("button", name="檢視額度").click()
            expect(page.locator("#used")).to_have_text("1")
            expect(page.locator("#password")).to_have_value("")
            assert page.evaluate("document.documentElement.scrollWidth") <= 390
            assert page.evaluate("localStorage.length + sessionStorage.length") == 0
            page.fill("#per_client", "1")
            page.check("#paused")
            page.get_by_role("button", name="儲存限制").click()
            expect(page.locator("#mode")).to_have_text("已暫停")
            assert gateway.status("192.0.2.44").remaining == 0
            page.uncheck("#paused")
            page.get_by_role("button", name="儲存限制").click()
            expect(page.locator("#mode")).to_have_text("開放受理")
            assert gateway.status(peer).remaining == 0
            page.fill("#confirm", "RESET")
            page.get_by_role("button", name="重設計數").click()
            expect(page.locator("#used")).to_have_text("0")
            expect(page.locator("#spent")).to_have_text("1")
            assert gateway.status(peer).remaining == 1
            page.get_by_role("button", name="鎖定").click()
            expect(page.locator("#dashboard")).to_be_hidden()
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        sock.close()
