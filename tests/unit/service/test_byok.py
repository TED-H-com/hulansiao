"""service.byok: one-off LLM clients from a user's own key, under the HULANSIAO_LLM rules."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from hulansiao.core.errors import ConfigError, HulansiaoError, InputError
from hulansiao.core.ports import LLMMessage, LLMRequest
from hulansiao.service.adapters import MOCK_UPSTREAM_KEY, usable_provider
from hulansiao.service.byok import (
    MAX_KEY_CHARS,
    MAX_MODEL_CHARS,
    LLMNotAllowedError,
    OwnKeyLLM,
    own_key_llm,
)
from hulansiao.service.config import DEFAULT_MODELS, LLM_PROVIDERS, Settings, load_settings

USER_KEY = "byok-user-key-fictional-4711"
SERVER_KEYS = {
    "ANTHROPIC_API_KEY": "server-key-anthropic-0001",
    "OPENAI_API_KEY": "server-key-openai-0002",
    "OPENROUTER_API_KEY": "server-key-openrouter-0003",
    "GEMINI_API_KEY": "server-key-gemini-0004",
}
#: Every provider behind one fictional host, so a test sees where each request went.
SERVER_BASES = {
    f"HULANSIAO_{name.upper()}_BASE_URL": f"https://llm.example.org/{name}"
    for name in LLM_PROVIDERS
}
REQUEST = LLMRequest(system="Answer briefly.", messages=(LLMMessage("user", "Hello"),))


def settings(**env: str) -> Settings:
    return load_settings(env={"HULANSIAO_HOME": "hls-home", **SERVER_KEYS, **SERVER_BASES, **env})


def refused_with_echo(request: httpx.Request) -> httpx.Response:
    """A provider that rejects the key and quotes it back, as some do."""
    return httpx.Response(
        401,
        json={
            "type": "error",
            "error": {
                "type": "authentication_error",
                "code": "invalid_api_key",
                "message": f"Incorrect API key provided: {USER_KEY}",
            },
        },
    )


@pytest.mark.parametrize("name", LLM_PROVIDERS)
def test_own_key_goes_to_the_server_endpoint_with_the_chosen_model(name: str) -> None:
    client = own_key_llm(settings(), f" {name.upper()} ", key=USER_KEY, model="fictional-model-7")
    assert isinstance(client, OwnKeyLLM)
    assert (client.provider, client.model) == (name, "fictional-model-7")
    assert USER_KEY not in repr(client)
    with respx.mock(assert_all_called=False) as router:
        route = router.route(host="llm.example.org").mock(side_effect=refused_with_echo)
        with pytest.raises(HulansiaoError) as caught:
            client.complete(REQUEST)
    request = route.calls.last.request
    assert request.url.path.startswith(f"/{name}/")
    sent_headers = json.dumps(dict(request.headers))
    assert USER_KEY in sent_headers
    assert not any(key in sent_headers for key in SERVER_KEYS.values())
    assert "fictional-model-7" in f"{request.url} {request.content.decode()}"
    assert USER_KEY not in f"{caught.value.message} {caught.value.hint}"
    client.close()


def test_without_a_model_the_server_default_is_used() -> None:
    chosen = settings(HULANSIAO_ANTHROPIC_MODEL="server-model-1")
    assert own_key_llm(chosen, "anthropic", key=USER_KEY).model == "server-model-1"
    assert own_key_llm(chosen, "gemini", key=USER_KEY, model="  ").model == DEFAULT_MODELS["gemini"]


def test_an_unknown_provider_is_refused_without_echoing_it() -> None:
    with pytest.raises(InputError) as caught:
        own_key_llm(settings(), "evil-provider<script>", key=USER_KEY)
    assert caught.value.http_status == 400
    assert "evil" not in f"{caught.value.message} {caught.value.hint}"
    assert "openai" in caught.value.hint


@pytest.mark.parametrize(
    "key", ["two words", "x" * (MAX_KEY_CHARS + 1), "schlüssel-1234567", "tab\tinside"]
)
def test_a_malformed_key_is_refused_without_echoing_it(key: str) -> None:
    with pytest.raises(InputError) as caught:
        own_key_llm(settings(), "openai", key=key)
    assert caught.value.http_status == 400
    assert caught.value.message == "the API key is not usable"
    assert key.strip() not in caught.value.hint


@pytest.mark.parametrize(
    "model",
    ["-rm", "two words", "m" * (MAX_MODEL_CHARS + 1), "模型", "a\nb", "<script>", "a?b=c"],
)
def test_a_malformed_model_name_is_refused_without_echoing_it(model: str) -> None:
    with pytest.raises(InputError) as caught:
        own_key_llm(settings(), "openai", key=USER_KEY, model=model)
    assert caught.value.http_status == 400
    assert caught.value.message == "the model name is not usable"
    assert model not in caught.value.hint


def test_a_model_field_holding_the_key_is_refused() -> None:
    with pytest.raises(InputError) as caught:
        own_key_llm(settings(), "openai", key=USER_KEY, model=f"gpt/{USER_KEY}")
    assert caught.value.message == "the model field holds the API key"
    assert USER_KEY not in caught.value.hint


def test_a_keyed_provider_needs_the_users_key_but_ollama_does_not() -> None:
    with pytest.raises(InputError, match="the openai provider needs an API key"):
        own_key_llm(settings(), "openai")
    client = own_key_llm(settings(), "ollama")
    with respx.mock(assert_all_called=False) as router:
        route = router.route(host="llm.example.org").mock(side_effect=refused_with_echo)
        with pytest.raises(HulansiaoError):
            client.complete(REQUEST)
    assert "authorization" not in route.calls.last.request.headers
    client.close()


def test_offline_mode_refuses_a_remote_provider_with_the_command_line_message() -> None:
    with pytest.raises(ConfigError) as cli:
        usable_provider(settings(HULANSIAO_LLM="openai", HULANSIAO_OFFLINE="1"))
    with pytest.raises(LLMNotAllowedError) as web:
        own_key_llm(settings(HULANSIAO_OFFLINE="1"), "openai", key=USER_KEY)
    assert web.value.http_status == 409
    assert web.value.code == "llm_not_allowed"
    assert (web.value.message, web.value.hint) == (cli.value.message, cli.value.hint)
    assert "llm.example.org" in web.value.message
    local = settings(HULANSIAO_OFFLINE="1", HULANSIAO_OLLAMA_BASE_URL="http://127.0.0.1:11434")
    own_key_llm(local, "ollama").close()


def test_behind_the_mock_upstream_the_mock_key_is_sent_instead_of_the_users() -> None:
    mocked = settings(HULANSIAO_MOCK_UPSTREAM="http://mock.example.org", HULANSIAO_OFFLINE="1")
    client = own_key_llm(mocked, "anthropic", key=USER_KEY)
    keyless = own_key_llm(mocked, "openai")
    with respx.mock(assert_all_called=False) as router:
        route = router.route(host="mock.example.org").mock(side_effect=refused_with_echo)
        for each in (client, keyless):
            with pytest.raises(HulansiaoError):
                each.complete(REQUEST)
    first, second = (call.request for call in route.calls)
    assert first.headers["x-api-key"] == MOCK_UPSTREAM_KEY
    assert USER_KEY not in json.dumps(dict(first.headers))
    assert second.headers["authorization"] == f"Bearer {MOCK_UPSTREAM_KEY}"
    client.close()
    keyless.close()


def test_scrub_removes_the_key_and_close_happens_once() -> None:
    client = own_key_llm(settings(), "openai", key=USER_KEY)
    assert client.scrub(f"rejected {USER_KEY}\n  for openai") == "rejected [redacted] for openai"
    client.close()
    client.close()
    with pytest.raises(RuntimeError, match="closed"):
        client.complete(REQUEST)


@pytest.mark.parametrize(
    ("name", "extra"),
    [
        ("openai", {"HULANSIAO_MOCK_UPSTREAM": "http://mock.example.org"}),
        ("openai", {"HULANSIAO_OFFLINE": "1", "HULANSIAO_OPENAI_BASE_URL": "http://127.0.0.1"}),
        ("ollama", {}),
    ],
)
def test_key_alone_cannot_upgrade_an_offline_mock_or_unkeyed_provider(
    name: str,
    extra: dict[str, str],
) -> None:
    client = own_key_llm(settings(**extra), name, key=USER_KEY)
    try:
        assert not client.keyed_review
    finally:
        client.close()
