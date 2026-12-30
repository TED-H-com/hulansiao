"""Production LLM clients go through the proxy the environment names (HTTP_PROXY, HTTPS_PROXY,
ALL_PROXY and NO_PROXY, the variables httpx reads), while a provider on this machine is always
called directly."""

from __future__ import annotations

from pathlib import Path

import pytest

from hulansiao.core.errors import ConfigError
from hulansiao.core.ports import LLMMessage, LLMRequest, LLMResponse
from hulansiao.service.adapters import build_llm, preflight, proxy_for
from hulansiao.service.config import Settings, load_settings
from hulansiao_testkit.llm_server import LoopbackProvider, json_reply

#: Proxy settings of the developer's own shell must not leak into these tests.
PROXY_VARIABLES = ("http_proxy", "https_proxy", "all_proxy", "no_proxy", "REQUEST_METHOD")
REMOTE = "http://llm.fictional.test:11434"
PROXY = "http://proxy.fictional.test:3128"
CHAT = json_reply(
    b'{"model": "fictional-thinker-1", "message": {"role": "assistant", "content": '
    b'"Pages 16 to 19 are not in this file."}, "done": true, "done_reason": "stop"}'
)
REQUEST = LLMRequest(
    system="You review a fictional bakery's pitch deck.",
    messages=(LLMMessage("user", "Which pages are missing?"),),
    max_tokens=64,
)


@pytest.fixture(autouse=True)
def no_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)


def ollama_at(tmp_path: Path, base_url: str) -> Settings:
    return load_settings(
        {
            "HULANSIAO_HOME": str(tmp_path / "home"),
            "HULANSIAO_LLM": "ollama",
            "HULANSIAO_OLLAMA_BASE_URL": base_url,
            "HULANSIAO_OLLAMA_MODEL": "fictional-thinker-1",
        }
    )


def ask(settings: Settings) -> LLMResponse:
    client = build_llm(settings)
    assert client is not None
    try:
        return client.complete(REQUEST)
    finally:
        client.close()


@pytest.mark.sockets
def test_a_remote_provider_is_called_through_the_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with LoopbackProvider(CHAT) as proxy:
        monkeypatch.setenv("HTTP_PROXY", proxy.url)
        response = ask(ollama_at(tmp_path, REMOTE))
    assert response.text == "Pages 16 to 19 are not in this file."
    assert [head.split("\r\n")[0] for head in proxy.heads] == [f"POST {REMOTE}/api/chat HTTP/1.1"]


@pytest.mark.sockets
def test_a_provider_on_this_machine_is_called_directly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with LoopbackProvider(CHAT) as provider, LoopbackProvider(CHAT) as proxy:
        monkeypatch.setenv("HTTP_PROXY", proxy.url)
        monkeypatch.setenv("ALL_PROXY", proxy.url)
        response = ask(ollama_at(tmp_path, provider.url))
    assert response.text == "Pages 16 to 19 are not in this file."
    assert [head.split("\r\n")[0] for head in provider.heads] == ["POST /api/chat HTTP/1.1"]
    assert proxy.heads == []


@pytest.mark.parametrize(
    ("variables", "expected"),
    [
        ({}, None),
        ({"HTTP_PROXY": PROXY}, PROXY),
        ({"all_proxy": "proxy.fictional.test:3128"}, PROXY),
        ({"HTTPS_PROXY": PROXY}, None),
        ({"HTTP_PROXY": PROXY, "NO_PROXY": "llm.fictional.test"}, None),
        ({"HTTP_PROXY": PROXY, "no_proxy": ".fictional.test"}, None),
        ({"HTTP_PROXY": PROXY, "NO_PROXY": "*"}, None),
    ],
)
def test_the_proxy_follows_the_environment(
    monkeypatch: pytest.MonkeyPatch, variables: dict[str, str], expected: str | None
) -> None:
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    proxy = proxy_for(REMOTE)
    assert (None if proxy is None else str(proxy.url)) == expected


def test_proxy_credentials_travel_as_proxy_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "HTTP_PROXY", "http://fictional-user:sk-test-FAKE0000@proxy.fictional.test:3128"
    )
    proxy = proxy_for(REMOTE)
    assert proxy is not None
    assert str(proxy.url) == "http://proxy.fictional.test:3128"
    assert proxy.auth == ("fictional-user", "sk-test-FAKE0000")


@pytest.mark.parametrize(
    "value",
    [
        "socks5://fictional-user:sk-test-FAKE0000@proxy.fictional.test:1080",
        "ftp://fictional-user:sk-test-FAKE0000@proxy.fictional.test:21",
        "http://fictional-user:sk-test-FAKE0000@proxy.fictional.test:port",
    ],
)
def test_an_unusable_proxy_stops_the_server_at_its_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("ALL_PROXY", value)
    settings = ollama_at(tmp_path, REMOTE)
    for build in (preflight, build_llm):
        with pytest.raises(ConfigError) as caught:
            build(settings)
        error = caught.value
        assert error.exit_code == 3
        assert error.message == "ALL_PROXY is not an http:// or https:// proxy URL"
        assert error.hint is not None
        assert "NO_PROXY" in error.hint
        assert "FAKE0000" not in f"{error.message} {error.hint}"
