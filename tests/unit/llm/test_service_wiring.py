"""service.adapters.build_llm: provider selection, key presence, offline mode, mock routing."""

from __future__ import annotations

import json

import httpx
import pytest

from hulansiao.core.errors import ConfigError
from hulansiao.core.ports import LLMMessage, LLMRequest
from hulansiao.llm.anthropic import AnthropicClient
from hulansiao.llm.gemini import GeminiClient
from hulansiao.llm.ollama import OllamaClient
from hulansiao.llm.openai import OpenAIClient
from hulansiao.llm.openrouter import OpenRouterClient
from hulansiao.service.adapters import MOCK_UPSTREAM_KEY, build_llm
from hulansiao.service.config import DEFAULT_MODELS, choose_llm, load_settings

KEYS = {
    "ANTHROPIC_API_KEY": "test-key-anthropic-0001",
    "OPENAI_API_KEY": "test-key-openai-0002",
    "OPENROUTER_API_KEY": "test-key-openrouter-0003",
    "GEMINI_API_KEY": "test-key-gemini-0004",
}


def test_no_provider_selected_means_no_llm_even_with_keys_present() -> None:
    settings = load_settings(env={"HULANSIAO_HOME": "hls-home", **KEYS})
    assert build_llm(settings) is None


@pytest.mark.parametrize(
    ("name", "cls"),
    [
        ("anthropic", AnthropicClient),
        ("openai", OpenAIClient),
        ("openrouter", OpenRouterClient),
        ("gemini", GeminiClient),
        ("ollama", OllamaClient),
    ],
)
def test_the_selected_provider_is_built_with_its_default_model(name: str, cls: type) -> None:
    settings = load_settings(env={"HULANSIAO_HOME": "hls-home", "HULANSIAO_LLM": name, **KEYS})
    client = build_llm(settings)
    assert client is not None
    assert isinstance(client, cls)
    assert client.provider == name
    assert client.model == DEFAULT_MODELS[name]
    for key in KEYS.values():
        assert key not in repr(client)


def test_a_selected_provider_without_its_key_is_a_config_error() -> None:
    settings = load_settings(env={"HULANSIAO_HOME": "hls-home", "HULANSIAO_LLM": "gemini"})
    with pytest.raises(ConfigError) as caught:
        build_llm(settings)
    assert "GEMINI_API_KEY" in caught.value.message
    assert "HULANSIAO_LLM=none" in caught.value.hint


def test_errors_name_the_llm_option_when_it_chose_the_provider() -> None:
    env = {"HULANSIAO_HOME": "hls-home", "HULANSIAO_LLM": "none"}
    keyless = choose_llm(load_settings(env=env), llm="anthropic")
    with pytest.raises(ConfigError) as caught:
        build_llm(keyless)
    assert caught.value.message == "--llm anthropic needs ANTHROPIC_API_KEY"
    assert caught.value.hint == (
        "Set ANTHROPIC_API_KEY in the environment or the per-user .env file, or pass --llm none."
    )
    offline = choose_llm(load_settings(env={**env, "HULANSIAO_OFFLINE": "1", **KEYS}), llm="openai")
    with pytest.raises(ConfigError) as caught:
        build_llm(offline)
    assert caught.value.message.endswith("but --llm openai would send it to api.openai.com")
    assert caught.value.hint == "Use --llm ollama with a local Ollama, or --llm none."


def test_offline_mode_refuses_remote_providers_but_allows_a_local_ollama() -> None:
    remote = load_settings(
        env={
            "HULANSIAO_HOME": "hls-home",
            "HULANSIAO_LLM": "openai",
            "HULANSIAO_OFFLINE": "1",
            **KEYS,
        }
    )
    with pytest.raises(ConfigError) as caught:
        build_llm(remote)
    assert "api.openai.com" in caught.value.message
    local = load_settings(
        env={"HULANSIAO_HOME": "hls-home", "HULANSIAO_LLM": "ollama", "HULANSIAO_OFFLINE": "1"}
    )
    assert isinstance(build_llm(local), OllamaClient)
    lan = load_settings(
        env={
            "HULANSIAO_HOME": "hls-home",
            "HULANSIAO_LLM": "ollama",
            "HULANSIAO_OFFLINE": "1",
            "OLLAMA_HOST": "http://ollama.lan.test:11434",
        }
    )
    with pytest.raises(ConfigError):
        build_llm(lan)


def test_the_mock_upstream_gets_a_placeholder_key_never_the_real_one() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "type": "message",
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    settings = load_settings(
        env={
            "HULANSIAO_HOME": "hls-home",
            "HULANSIAO_LLM": "anthropic",
            "HULANSIAO_MOCK_UPSTREAM": "http://127.0.0.1:9",
            "HULANSIAO_OFFLINE": "1",
            **KEYS,
        }
    )
    client = build_llm(settings, transport=httpx.MockTransport(handler))
    assert client is not None
    assert client.complete(LLMRequest(system="", messages=(LLMMessage("user", "hi"),))).text == "ok"
    (request,) = seen
    assert str(request.url) == "http://127.0.0.1:9/anthropic/v1/messages"
    assert request.headers["x-api-key"] == MOCK_UPSTREAM_KEY
    assert KEYS["ANTHROPIC_API_KEY"] not in json.dumps(dict(request.headers))


@pytest.mark.parametrize("name", ["anthropic", "openai", "openrouter", "gemini", "ollama"])
def test_close_releases_the_connection_pool(name: str) -> None:
    settings = load_settings(env={"HULANSIAO_HOME": "hls-home", "HULANSIAO_LLM": name, **KEYS})
    client = build_llm(settings)
    assert isinstance(client, AnthropicClient | OpenAIClient | GeminiClient | OllamaClient)
    assert not client._http._client.is_closed
    client.close()
    assert client._http._client.is_closed
