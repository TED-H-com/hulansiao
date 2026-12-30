"""Builds the LLM client an audit can use from Settings.

Keys are looked up by provider name in Settings and handed straight to the adapter, which
keeps them in a repr-safe Secret; nothing here logs or echoes them.
"""

from __future__ import annotations

import ipaddress
from typing import Final, Protocol

import httpx

from hulansiao.core.errors import ConfigError
from hulansiao.core.ports import LLMClient
from hulansiao.llm.anthropic import AnthropicClient
from hulansiao.llm.base import HttpOptions
from hulansiao.llm.gemini import GeminiClient
from hulansiao.llm.ollama import OllamaClient
from hulansiao.llm.openai import OpenAIClient
from hulansiao.llm.openrouter import OpenRouterClient
from hulansiao.service.config import PROVIDER_ENDPOINTS, ProviderSettings, Settings

#: The key sent to the Local Mock Upstream. It accepts any non-empty key, and a real key from
#: the environment is never sent to a test server.
MOCK_UPSTREAM_KEY: Final = "hulansiao-mock-upstream"


class ClosableLLM(LLMClient, Protocol):
    """An LLM client that holds connections until closed."""

    def close(self) -> None: ...


def usable_provider(settings: Settings) -> ProviderSettings | None:
    """The provider HULANSIAO_LLM selects, or None when none is selected.

    Sending audited documents to a third party is opt-in: an API key in the environment never
    selects a provider by itself. Raises ConfigError when the selected provider cannot be
    used: its key is missing, or offline mode would send the material off this machine (only
    a loopback Ollama is allowed then). Behind the Local Mock Upstream every provider is usable.
    """
    name = settings.llm_provider
    provider = settings.provider()
    if name is None or provider is None:
        return None
    if settings.mock_upstream is not None:
        return provider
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
    return provider


def build_llm(
    settings: Settings, *, transport: httpx.BaseTransport | None = None
) -> ClosableLLM | None:
    """The client for the provider named by HULANSIAO_LLM, or None when none is selected.

    Raises ConfigError as usable_provider does. The caller closes the client when done.
    """
    provider = usable_provider(settings)
    if provider is None:
        return None
    key = MOCK_UPSTREAM_KEY if settings.mock_upstream is not None else provider.api_key
    options = HttpOptions(transport=transport)
    model, base, name = provider.model, provider.base_url, provider.name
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
