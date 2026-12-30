"""Builds the optional adapters an audit can use from Settings.

This is the one place adapter classes are instantiated. Keys are looked up by provider name
in Settings and handed straight to the adapter, which keeps them in a repr-safe Secret;
nothing here logs or echoes them.
"""

from __future__ import annotations

import ipaddress
from typing import Final

import httpx

from hulansiao.core.errors import ConfigError
from hulansiao.core.ports import LLMClient
from hulansiao.llm.anthropic import AnthropicClient
from hulansiao.llm.base import HttpOptions
from hulansiao.llm.gemini import GeminiClient
from hulansiao.llm.ollama import OllamaClient
from hulansiao.llm.openai import OpenAIClient
from hulansiao.llm.openrouter import OpenRouterClient
from hulansiao.service.audit import Adapters
from hulansiao.service.config import PROVIDER_ENDPOINTS, Settings

#: The key sent to the Local Mock Upstream. It accepts any non-empty key, and a real key from
#: the environment is never sent to a test server.
MOCK_UPSTREAM_KEY: Final = "hulansiao-mock-upstream"


def build_llm(
    settings: Settings, *, transport: httpx.BaseTransport | None = None
) -> LLMClient | None:
    """The client for the provider named by HULANSIAO_LLM, or None when none is selected.

    Sending audited documents to a third party is opt-in: an API key in the environment never
    selects a provider by itself. Offline mode only allows a provider on this machine (a
    loopback Ollama) or the Local Mock Upstream.
    """
    name = settings.llm_provider
    provider = settings.provider()
    if name is None or provider is None:
        return None
    key = provider.api_key
    if settings.mock_upstream is not None:
        key = MOCK_UPSTREAM_KEY
    else:
        key_env = PROVIDER_ENDPOINTS[name][0]
        if key_env is not None and not provider.configured:
            raise ConfigError(
                f"HULANSIAO_LLM={name} needs {key_env}",
                hint=f"Set {key_env} in the environment or the per-user .env file, "
                "or set HULANSIAO_LLM=none.",
            )
        if settings.offline and not _is_loopback(provider.base_url):
            raise ConfigError(
                f"HULANSIAO_OFFLINE keeps the audited material on this machine, but "
                f"HULANSIAO_LLM={name} would send it to {_host(provider.base_url)}",
                hint="Use HULANSIAO_LLM=ollama with a local Ollama, or HULANSIAO_LLM=none.",
            )
    options = HttpOptions(transport=transport)
    model, base = provider.model, provider.base_url
    match name:
        case "anthropic":
            return AnthropicClient(model=model, api_key=key, base_url=base, options=options)
        case "openai":
            return OpenAIClient(model=model, api_key=key, base_url=base, options=options)
        case "openrouter":
            return OpenRouterClient(model=model, api_key=key, base_url=base, options=options)
        case "gemini":
            return GeminiClient(model=model, api_key=key, base_url=base, options=options)
        case "ollama":
            return OllamaClient(model=model, api_key=key, base_url=base, options=options)
    raise ConfigError(f"no LLM adapter is available for provider {name!r}")


def build_adapters(settings: Settings) -> Adapters:
    """The adapters for one audit, built from Settings."""
    return Adapters(llm=build_llm(settings))


def _host(url: str) -> str:
    try:
        return httpx.URL(url).host or url
    except httpx.InvalidURL:
        return url


def _is_loopback(url: str) -> bool:
    host = _host(url)
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
