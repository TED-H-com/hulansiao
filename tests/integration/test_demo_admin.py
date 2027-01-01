"""Strictly local operator access, isolated from public excerpt requests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hulansiao.core.errors import ConfigError
from hulansiao.service.demo import DemoService
from hulansiao.service.demo_admin import DemoAdmin
from hulansiao.web.demo import create_demo
from hulansiao.web.demo_admin import create_admin

ORIGIN = "http://127.0.0.1:8793"
TOKEN = "fictional-test-token-for-local-operator"
AUTH = {"Authorization": f"Bearer {TOKEN}", "Origin": ORIGIN}
INSPECT = {"action": "inspect"}
PEER = ("127.0.0.1", 49000)


def env(tmp_path: Path) -> dict[str, str]:
    return {
        "HULANSIAO_DEMO_DB": str(tmp_path / "quota.db"),
        "HULANSIAO_DEMO_ADMIN_TOKEN": TOKEN,
        "HULANSIAO_DEMO_MOCK": "http://127.0.0.1:8791",
    }


def test_missing_or_weak_operator_token_fails_startup(tmp_path: Path) -> None:
    for weak in ("", "short", " " * 32, "秘密" * 20, "X" * 257):
        with pytest.raises(ConfigError, match="HULANSIAO_DEMO_ADMIN_TOKEN"):
            DemoAdmin.from_env({**env(tmp_path), "HULANSIAO_DEMO_ADMIN_TOKEN": weak})


def test_only_authentic_local_requests_reach_the_admin_api(tmp_path: Path) -> None:
    operator = DemoAdmin.from_env(env(tmp_path))
    assert TOKEN not in repr(operator)
    app = create_admin(operator)
    with TestClient(app, base_url=ORIGIN, client=("192.0.2.20", 49000)) as remote:
        assert remote.get("/").status_code == 403
        assert remote.post("/quota", headers=AUTH, json=INSPECT).status_code == 403
    with TestClient(app, base_url=ORIGIN, client=PEER) as local:
        for path in ("/", "/operator.js", "/operator.css"):
            page = local.get(path)
            assert page.status_code == 200
            assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
            assert page.headers["cache-control"] == "no-store"
            assert TOKEN not in page.text
        assert local.get("/", headers={"host": "evil.invalid"}).status_code == 403
        assert local.get("/?token=value").status_code == 403
        for headers in (
            {"origin": ORIGIN},
            {"authorization": AUTH["Authorization"]},
            {**AUTH, "Origin": "https://ted-h-com.github.io"},
            {**AUTH, "Authorization": "Bearer wrong"},
            {**AUTH, "Cookie": "pin=1"},
            {**AUTH, "Forwarded": "for=127.0.0.1"},
            {**AUTH, "X-Forwarded-For": "192.0.2.90"},
        ):
            response = local.post("/quota", headers=headers, json=INSPECT)
            assert response.status_code == 403
            assert response.json() == {"error": "access_denied"}
            assert "access-control-allow-origin" not in response.headers
        assert local.get("/openapi.json").status_code == 404
        assert local.get("/v1/demo/status").status_code == 404
    with TestClient(create_demo(DemoService.from_env(env(tmp_path)))) as public:
        assert public.post("/quota", headers=AUTH, json=INSPECT).status_code == 404
        assert public.get("/operator.js").status_code == 404


def test_operator_scoped_policy_updates_are_visible_to_a_running_gateway(tmp_path: Path) -> None:
    operator = DemoAdmin.from_env(env(tmp_path))
    gateway = DemoService.from_env(env(tmp_path))
    policy = {
        "action": "configure",
        "revision": 0,
        "daily": 5,
        "per_client": 1,
        "concurrent": 1,
        "paused": False,
    }
    with TestClient(create_admin(operator), base_url=ORIGIN, headers=AUTH, client=PEER) as client:
        for bad in (
            {**INSPECT, "token": TOKEN},
            {**policy, "daily": 25},
            {**policy, "concurrent": 0},
            {**policy, "per_client": True},
            {**policy, "paused": 1},
            {**policy, "model": "x"},
            {"action": "reset", "spent": 0},
        ):
            result = client.post("/quota", json=bad)
            assert result.status_code == 400
            assert result.json() == {"error": "invalid_command"}
        response = client.post("/quota", json=policy)
        assert response.status_code == 200
        assert response.json()["revision"] == 1
        assert gateway.status(PEER[0]).remaining == 1
        assert client.post("/quota", json=policy).status_code == 409
        with gateway.budget.reserve(PEER[0], lease_s=10):
            usage = client.post("/quota", json=INSPECT)
            assert usage.json()["spent"] == usage.json()["in_flight"] == 1
            assert PEER[0] not in usage.text
            assert TOKEN not in usage.text
            assert "bucket" not in usage.text
            assert "ticket" not in usage.text
            reset = {"action": "reset", "day": usage.json()["day"], "spent": 1, "revision": 1}
            assert client.post("/quota", json=reset).status_code == 400
            assert client.post("/quota", json={**reset, "confirm": "RESET"}).status_code == 409
        assert gateway.status(PEER[0]).remaining == 0
        response = client.post("/quota", json={**reset, "confirm": "RESET"})
        assert response.status_code == 200
        assert response.json()["spent"] == 1
        assert response.json()["used"] == 0
        assert gateway.status(PEER[0]).remaining == 1
    assert TOKEN.encode() not in gateway.budget.path.read_bytes()
