"""Builds the adapters an audit can use from Settings: the LLM client, OCR, video frames and
browser capture.

Keys are looked up by provider name in Settings and handed straight to the adapter, which
keeps them in a repr-safe Secret; nothing here logs or echoes them.

An LLM client's requests run on a net.deadline transport, so a request in flight (or the pause
before a retry) ends as soon as the audit is cancelled or reaches its time limit. That
transport reads no environment, so the proxy is chosen here, from the variables httpx reads
by itself (HTTP_PROXY, HTTPS_PROXY, ALL_PROXY, NO_PROXY); a provider on this machine is always
called directly.
"""

from __future__ import annotations

import importlib.util
import ipaddress
import urllib.request
from typing import Final, Protocol

import httpx

from hulansiao.core.errors import ConfigError
from hulansiao.core.limits import Limits
from hulansiao.core.ports import FrameExtractor, LLMClient, OcrEngine, PageCapturer, RepoCloner
from hulansiao.llm.anthropic import AnthropicClient
from hulansiao.llm.base import HttpOptions
from hulansiao.llm.gemini import GeminiClient
from hulansiao.llm.ollama import OllamaClient, normalise_base
from hulansiao.llm.openai import OpenAIClient
from hulansiao.llm.openrouter import OpenRouterClient
from hulansiao.net.clone import GitCloner
from hulansiao.net.deadline import DeadlineTransport, pause
from hulansiao.service.config import PROVIDER_ENDPOINTS, ProviderSettings, Settings
from hulansiao.vision.capture import PlaywrightCapture
from hulansiao.vision.frames import FfmpegFrames
from hulansiao.vision.ocr import RapidOcrEngine

#: The key sent to the Local Mock Upstream. It accepts any non-empty key, and a real key from
#: the environment is never sent to a test server.
MOCK_UPSTREAM_KEY: Final = "hulansiao-mock-upstream"
#: The connection limits httpx gives a client of its own.
_LLM_LIMITS: Final = httpx.Limits(max_connections=100, max_keepalive_connections=20)


class ClosableLLM(LLMClient, Protocol):
    """An LLM client that holds connections until closed."""

    def close(self) -> None: ...


def usable_provider(settings: Settings) -> ProviderSettings | None:
    """The provider HULANSIAO_LLM (or --llm) selects, or None when none is selected.

    Sending audited documents to a third party is opt-in: an API key in the environment never
    selects a provider by itself. Raises ConfigError as check_provider does.
    """
    provider = settings.provider()
    if settings.llm_provider is None or provider is None:
        return None
    check_provider(provider, settings)
    return provider


def keyed_provider(provider: ProviderSettings | None, settings: Settings) -> bool:
    """Both server and per-request keys must go through the same eligibility check."""
    return (
        provider is not None
        and not settings.offline
        and settings.mock_upstream is None
        and PROVIDER_ENDPOINTS[provider.name][0] is not None
        and bool(provider.api_key and provider.api_key.strip())
        and provider.api_key != MOCK_UPSTREAM_KEY
    )


def check_provider(provider: ProviderSettings, settings: Settings) -> None:
    """Raise ConfigError when `provider` cannot be used: its key is missing, or offline mode
    would send the material off this machine (only a loopback Ollama is allowed then).
    Behind the Local Mock Upstream every provider is usable."""
    if settings.mock_upstream is not None:
        return
    name = provider.name
    key_env = PROVIDER_ENDPOINTS[name][0]
    if key_env is not None and not provider.configured:
        set_none = "pass --llm none" if settings.llm_from_option else "set HULANSIAO_LLM=none"
        raise ConfigError(
            f"{_choice(settings, name)} needs {key_env}",
            hint=f"Set {key_env} in the environment or the per-user .env file, or {set_none}.",
        )
    if settings.offline and not _is_loopback(provider.base_url):
        raise ConfigError(
            f"HULANSIAO_OFFLINE keeps the audited material on this machine, but "
            f"{_choice(settings, name)} would send it to {_host(provider.base_url)}",
            hint=f"Use {_choice(settings, 'ollama')} with a local Ollama, "
            f"or {_choice(settings, 'none')}.",
        )


def _choice(settings: Settings, value: str) -> str:
    """A provider choice written the way the user made it: `--llm X` or `HULANSIAO_LLM=X`."""
    return f"--llm {value}" if settings.llm_from_option else f"HULANSIAO_LLM={value}"


def build_llm(
    settings: Settings, *, transport: httpx.BaseTransport | None = None
) -> ClosableLLM | None:
    """The client for the provider named by HULANSIAO_LLM, or None when none is selected.

    Raises ConfigError as usable_provider does. The caller closes the client when done.
    """
    provider = usable_provider(settings)
    if provider is None:
        return None
    return client_for(provider, settings, transport=transport)


def client_for(
    provider: ProviderSettings, settings: Settings, *, transport: httpx.BaseTransport | None = None
) -> ClosableLLM:
    """The adapter for a provider check_provider accepted. Behind the Local Mock Upstream it
    sends the mock key, never the provider's own. The caller closes the client when done.

    Without a `transport` (tests pass one) the requests go through a net.deadline transport and
    the proxy the environment names for the provider; raises ConfigError as proxy_for does."""
    key = MOCK_UPSTREAM_KEY if settings.mock_upstream is not None else provider.api_key
    if transport is None:
        transport = DeadlineTransport(
            httpx.create_ssl_context(trust_env=True),
            _LLM_LIMITS,
            proxy=proxy_for(_dialled(provider)),
        )
    options = HttpOptions(transport=transport, sleep=pause)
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


def build_ocr() -> OcrEngine | None:
    """RapidOCR when the optional ocr extra is installed, else None.

    Without it, images that carry a hulansiao.ocr/1 sidecar are still read, and the report
    says which images had no text read.
    """
    if importlib.util.find_spec("rapidocr") is None:
        return None
    return RapidOcrEngine()


def build_frames(limits: Limits) -> FrameExtractor:
    """Frames of a video with ffmpeg, which is looked up when a video arrives; animated GIFs
    are decoded without it."""
    return FfmpegFrames(max_bytes=limits.video_max_bytes, max_pixels=limits.image_max_pixels)


def build_cloner(settings: Settings, limits: Limits) -> RepoCloner | None:
    """Shallow https clones of public repositories for repository URLs; git is looked up when
    a URL arrives. None in offline mode, where only local directories can be audited."""
    if settings.offline:
        return None
    return GitCloner(limits=limits)


def build_capturer(settings: Settings) -> PageCapturer | None:
    """Captures of public pages through the browser profile the user logged in with themselves.

    None without a profile, and in offline mode: a capture loads the page from the network.
    Raises ConfigError when the profile is not a directory.
    """
    profile = settings.browser_profile
    if profile is None or settings.offline:
        return None
    if not profile.is_dir():
        raise ConfigError(
            f"the browser profile {profile} is not a directory",
            hint="Pass the Chromium user-data directory you logged in with yourself "
            "(--browser-profile or HULANSIAO_BROWSER_PROFILE), or leave it unset.",
        )
    return PlaywrightCapture(profile)


def preflight(settings: Settings) -> None:
    """Raise ConfigError now when an adapter the settings ask for cannot be built, so a
    server fails at its command line rather than in its startup."""
    provider = usable_provider(settings)
    if provider is not None:
        proxy_for(_dialled(provider))
    build_capturer(settings)


def proxy_for(url: str) -> httpx.Proxy | None:
    """The proxy the environment names for requests to `url`, as httpx would choose it
    (HTTP_PROXY or HTTPS_PROXY by scheme, else ALL_PROXY, unless NO_PROXY lists the host), or
    None. A loopback host is never proxied.

    Raises ConfigError when that proxy is not an http:// or https:// URL; the message names
    the variable, never its value, which may hold a password.
    """
    try:
        target = httpx.URL(url)
    except httpx.InvalidURL:
        return None
    if target.scheme not in ("http", "https") or not target.host or _is_loopback(url):
        return None
    proxies = urllib.request.getproxies()
    name = target.scheme if proxies.get(target.scheme) else "all"
    value = proxies.get(name, "")
    if not value or urllib.request.proxy_bypass(target.netloc.decode("ascii")):
        return None
    variable = f"{name.upper()}_PROXY"
    try:
        proxy = httpx.Proxy(value if "://" in value else f"http://{value}")
    except (httpx.InvalidURL, ValueError):
        proxy = None
    if proxy is None or proxy.url.scheme not in ("http", "https") or not proxy.url.host:
        raise ConfigError(
            f"{variable} is not an http:// or https:// proxy URL",
            hint=f"LLM requests can go through an http:// or https:// proxy only: correct "
            f"{variable}, or add {target.host} to NO_PROXY to call it directly.",
        )
    return proxy


def _dialled(provider: ProviderSettings) -> str:
    """The URL the provider's adapter calls (an Ollama address may come without a scheme)."""
    return normalise_base(provider.base_url) if provider.name == "ollama" else provider.base_url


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
