"""Runtime settings from environment variables (and an optional .env file).

Keys are read by name and never logged or echoed. `HULANSIAO_MOCK_UPSTREAM` points every
external service (LLM providers, scholarly APIs, fact-check sources) at one Local Mock
Upstream server, each under its own path prefix, for closed-loop tests and offline demos.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Final

from hulansiao import __version__
from hulansiao.core import options as opt
from hulansiao.core.errors import ConfigError

LLM_PROVIDERS: Final = ("gemini", "anthropic", "openai", "openrouter", "ollama")

#: Provider -> (API key variable, default base URL). Default models live in DEFAULT_MODELS.
PROVIDER_ENDPOINTS: Final[dict[str, tuple[str | None, str]]] = {
    "gemini": ("GEMINI_API_KEY", "https://generativelanguage.googleapis.com"),
    "anthropic": ("ANTHROPIC_API_KEY", "https://api.anthropic.com"),
    "openai": ("OPENAI_API_KEY", "https://api.openai.com"),
    "openrouter": ("OPENROUTER_API_KEY", "https://openrouter.ai/api"),
    "ollama": (None, "http://127.0.0.1:11434"),
}

#: Default model per provider (override with HULANSIAO_<PROVIDER>_MODEL). Checked on 2026-12-30
#: against each provider's model documentation: Gemini API "Models" (gemini-3.5-flash-lite is
#: a stable, low-cost model and the documented successor of the deprecated gemini-2.5-flash),
#: Claude API models overview (claude-opus-5-5), OpenAI "Models" (gpt-6-luna is the lowest-cost
#: GPT-6 model with Chat Completions, structured outputs and image input), the OpenRouter model
#: catalogue (openai/gpt-6-luna) and the Ollama library (qwen3.5:9b: text and image, 256K context).
DEFAULT_MODELS: Final[dict[str, str]] = {
    "gemini": "gemini-3.5-flash-lite",
    "anthropic": "claude-opus-5-5",
    "openai": "gpt-6-luna",
    "openrouter": "openai/gpt-6-luna",
    "ollama": "qwen3.5:9b",
}

#: External lookup services -> default base URL.
SERVICE_URLS: Final[dict[str, str]] = {
    "openalex": "https://api.openalex.org",
    "crossref": "https://api.crossref.org",
    "semantic_scholar": "https://api.semanticscholar.org",
    "arxiv": "https://export.arxiv.org",
    "cofacts": "https://api.cofacts.tw",
    "google_factcheck": "https://factchecktools.googleapis.com",
    "tfc": "https://tfc-taiwan.org.tw",
    "mygopen": "https://www.mygopen.com",
}

#: Seconds one audit may run before it is stopped (HULANSIAO_AUDIT_TIMEOUT; 0 or none = no limit).
DEFAULT_AUDIT_TIMEOUT_S: Final = 600.0

_TRUE: Final = frozenset({"1", "true", "yes", "on"})
_FALSE: Final = frozenset({"0", "false", "no", "off", ""})


@dataclass(frozen=True)
class ProviderSettings:
    name: str
    model: str
    base_url: str
    api_key: str | None = field(default=None, repr=False)

    @property
    def configured(self) -> bool:
        return self.api_key is not None or self.name == "ollama"


@dataclass(frozen=True)
class Settings:
    home: Path
    offline: bool = False
    require_review: bool = False
    llm_provider: str | None = None
    #: True when --llm chose llm_provider for this run, so messages name the option the user
    #: typed rather than HULANSIAO_LLM.
    llm_from_option: bool = False
    providers: Mapping[str, ProviderSettings] = field(default_factory=dict)
    services: Mapping[str, str] = field(default_factory=lambda: dict(SERVICE_URLS))
    mock_upstream: str | None = None
    cofacts_app_id: str | None = field(default=None, repr=False)
    cofacts_app_secret: str | None = field(default=None, repr=False)
    google_factcheck_api_key: str | None = field(default=None, repr=False)
    factcheck_reports: bool = False
    official_data: bool = False
    #: Opt-in fact-check site searches (HULANSIAO_FACTCHECK_SITES), e.g. ("tfc", "mygopen").
    factcheck_sites: tuple[str, ...] = ()
    mbfc_csv: Path | None = None
    #: A Chromium user-data directory the user logged in with themselves
    #: (HULANSIAO_BROWSER_PROFILE); posts behind a login are captured through it.
    browser_profile: Path | None = None
    contact_email: str | None = field(default=None, repr=False)
    audit_timeout_s: float | None = DEFAULT_AUDIT_TIMEOUT_S
    user_agent: str = f"hulansiao/{__version__} (+https://github.com/TED-H-com/hulansiao)"

    @property
    def db_path(self) -> Path:
        return self.home / "hulansiao.sqlite3"

    def provider(self, name: str | None = None) -> ProviderSettings | None:
        """Settings for the named provider, or for the selected one when name is None."""
        chosen = name or self.llm_provider
        if chosen is None:
            return None
        return self.providers.get(chosen)


def _flag(env: Mapping[str, str], name: str) -> bool:
    value = env.get(name, "").strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ConfigError(f"{name} must be 1/0, true/false, yes/no or on/off, not {value!r}")


def _optional(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name, "").strip()
    return value or None


def _timeout(env: Mapping[str, str], name: str) -> float | None:
    value = env.get(name, "").strip().lower()
    if not value:
        return DEFAULT_AUDIT_TIMEOUT_S
    if value in {"0", "none", "off"}:
        return None
    try:
        seconds = float(value)
    except ValueError:
        seconds = -1.0
    if not 0 < seconds < float("inf"):
        raise ConfigError(f"{name} must be a number of seconds, 0 or none, not {value!r}")
    return seconds


def parse_llm(value: str, *, setting: str = "HULANSIAO_LLM") -> str | None:
    """The provider a HULANSIAO_LLM (or --llm) value selects, or None for `none`."""
    chosen = value.strip().lower()
    if chosen == "none":
        return None
    if chosen not in LLM_PROVIDERS:
        raise ConfigError(
            f"{setting} must be one of {', '.join(LLM_PROVIDERS)} or none, not {chosen!r}"
        )
    return chosen


def choose_llm(settings: Settings, *, llm: str | None = None, model: str | None = None) -> Settings:
    """Settings with the LLM provider and model given on the command line for one run.

    `llm` (--llm) replaces HULANSIAO_LLM and is validated the same way; `model` (--model)
    replaces HULANSIAO_<PROVIDER>_MODEL of the provider that ends up selected. API keys still
    come only from the environment or the .env file, never from the command line.
    """
    if llm is not None:
        settings = replace(
            settings, llm_provider=parse_llm(llm, setting="--llm"), llm_from_option=True
        )
    if model is None:
        return settings
    chosen = model.strip()
    if not chosen:
        raise ConfigError("--model needs a model name")
    provider = settings.provider()
    if provider is None:
        raise ConfigError(
            f"--model {chosen} needs an LLM provider, and none is selected",
            hint="Choose one with --llm or HULANSIAO_LLM.",
        )
    providers = dict(settings.providers)
    providers[provider.name] = replace(provider, model=chosen)
    return replace(settings, providers=providers)


def default_env_file(env: Mapping[str, str] | None = None) -> Path:
    """Per-user .env location: $XDG_CONFIG_HOME/hulansiao/.env (~/.config/hulansiao/.env).

    A .env in the current directory is never read implicitly: an audited repository could
    otherwise redirect a provider base URL and receive the API key from the environment.
    """
    source = os.environ if env is None else env
    config_home = source.get("XDG_CONFIG_HOME", "").strip()
    base = Path(config_home).expanduser() if config_home else Path.home() / ".config"
    return base / "hulansiao" / ".env"


def engine_options(settings: Settings) -> dict[str, str]:
    """EngineContext.options for an audit: service URLs (none when offline) and user ids."""
    options: dict[str, str] = {opt.USER_AGENT: settings.user_agent}
    if not settings.offline:
        options.update({opt.service_key(name): url for name, url in settings.services.items()})
    if settings.official_data and not settings.offline and not settings.mock_upstream:
        options[opt.OFFICIAL_DATA] = "1"
    if settings.factcheck_reports:
        options[opt.FACTCHECK_REPORTS] = "1"
    # A local mock never needs the operator's credentials.
    if not settings.offline:
        for key, credential in (
            (opt.COFACTS_APP_ID, settings.cofacts_app_id),
            (opt.COFACTS_APP_SECRET, settings.cofacts_app_secret),
            (opt.GOOGLE_FACTCHECK_API_KEY, settings.google_factcheck_api_key),
        ):
            if credential:
                options[key] = "mock-credential" if settings.mock_upstream else credential
    if settings.factcheck_sites:
        options[opt.FACTCHECK_SITES] = ",".join(settings.factcheck_sites)
    if settings.mbfc_csv is not None:
        options[opt.MBFC_CSV] = str(settings.mbfc_csv)
    if settings.contact_email:
        options[opt.CONTACT_EMAIL] = settings.contact_email
    return options


def dotenv_present(path: Path) -> bool:
    """Whether there is a .env at `path` to read.

    A path that cannot be looked up (in a directory you cannot search) counts as present, so
    that read_dotenv reports why it cannot be read instead of treating it as missing.
    """
    try:
        return path.is_file()
    except OSError:
        return True


def read_dotenv(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines (quotes stripped, comments and blank lines ignored).

    The file is UTF-8, with or without a byte order mark. One that cannot be read, or is in
    another encoding (Latin-1, Big5, the UTF-16 that Windows PowerShell 5.1 writes with `>`),
    is a ConfigError naming the file.
    """
    values: dict[str, str] = {}
    if not dotenv_present(path):
        return values
    try:
        data = path.read_bytes()
    except OSError as exc:
        reason = exc.strerror or str(exc)
        raise ConfigError(
            f"cannot read {path}: {reason[:1].lower()}{reason[1:]}",
            hint="Make it readable for your user, or point --env-file at another file.",
        ) from exc
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        # exc.object is what follows the byte order mark, if there is one.
        bad_line = exc.object.count(b"\n", 0, exc.start) + 1
        raise ConfigError(
            f"{path} is not UTF-8 text (line {bad_line})",
            hint="Save it as UTF-8; in Windows PowerShell 5.1 write it with "
            "Set-Content -Encoding utf8 rather than >.",
        ) from exc
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, sep, value = stripped.removeprefix("export ").partition("=")
        key = key.strip()
        if not sep or not key.isidentifier():
            raise ConfigError(f"{path.name} line {number} is not KEY=VALUE")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def load_settings(env: Mapping[str, str] | None = None, *, dotenv: Path | None = None) -> Settings:
    """Settings from the process environment, filled in (not overridden) by a .env file."""
    merged: dict[str, str] = {}
    if dotenv is not None:
        merged.update(read_dotenv(dotenv))
    merged.update(os.environ if env is None else env)

    home_raw = _optional(merged, "HULANSIAO_HOME")
    if home_raw:
        home = Path(home_raw).expanduser()
    else:
        data_home = _optional(merged, "XDG_DATA_HOME")
        base = Path(data_home).expanduser() if data_home else Path.home() / ".local" / "share"
        home = base / "hulansiao"

    mock = _optional(merged, "HULANSIAO_MOCK_UPSTREAM")
    if mock is not None:
        mock = mock.rstrip("/")
        if not mock.startswith(("http://", "https://")):
            raise ConfigError("HULANSIAO_MOCK_UPSTREAM must be an http(s) URL")

    providers: dict[str, ProviderSettings] = {}
    for name in LLM_PROVIDERS:
        key_var, default_url = PROVIDER_ENDPOINTS[name]
        prefix = f"HULANSIAO_{name.upper()}"
        base_url = _optional(merged, f"{prefix}_BASE_URL")
        if name == "ollama":
            base_url = base_url or _optional(merged, "OLLAMA_HOST")
        if mock is not None:
            base_url = f"{mock}/{name}"
        providers[name] = ProviderSettings(
            name=name,
            model=_optional(merged, f"{prefix}_MODEL") or DEFAULT_MODELS[name],
            base_url=(base_url or default_url).rstrip("/"),
            api_key=_optional(merged, key_var) if key_var else None,
        )

    llm_value = _optional(merged, "HULANSIAO_LLM")
    llm = None if llm_value is None else parse_llm(llm_value)

    services = {
        name: (
            f"{mock}/{name}"
            if mock is not None
            else (_optional(merged, f"HULANSIAO_{name.upper()}_URL") or url).rstrip("/")
        )
        for name, url in SERVICE_URLS.items()
    }
    vtaiwan = _optional(merged, "HULANSIAO_VTAIWAN_URL")
    if vtaiwan:
        services["vtaiwan"] = f"{mock}/vtaiwan" if mock else vtaiwan.rstrip("/")
    mbfc = _optional(merged, "HULANSIAO_MBFC_CSV")
    browser = _optional(merged, "HULANSIAO_BROWSER_PROFILE")
    return Settings(
        home=home,
        offline=_flag(merged, "HULANSIAO_OFFLINE"),
        require_review=_flag(merged, "HULANSIAO_REQUIRE_REVIEW"),
        llm_provider=llm,
        providers=providers,
        services=services,
        mock_upstream=mock,
        cofacts_app_id=_optional(merged, "COFACTS_APP_ID"),
        cofacts_app_secret=_optional(merged, "COFACTS_APP_SECRET"),
        google_factcheck_api_key=_optional(merged, "GOOGLE_FACTCHECK_API_KEY"),
        official_data=_flag(merged, "HULANSIAO_OFFICIAL_DATA"),
        factcheck_reports=_flag(merged, "HULANSIAO_FACTCHECK_REPORTS"),
        factcheck_sites=tuple(
            dict.fromkeys(
                name.lower()
                for name in (_optional(merged, "HULANSIAO_FACTCHECK_SITES") or "")
                .replace(",", " ")
                .split()
            )
        ),
        mbfc_csv=Path(mbfc).expanduser() if mbfc else None,
        browser_profile=Path(browser).expanduser() if browser else None,
        contact_email=_optional(merged, "HULANSIAO_CONTACT_EMAIL"),
        audit_timeout_s=_timeout(merged, "HULANSIAO_AUDIT_TIMEOUT"),
    )
