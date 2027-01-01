"""Environment checks behind `hulansiao doctor`: what works on this machine and how to fix the rest.

Checks only look: nothing is downloaded or sent anywhere, no file is created (an existing audit
store is opened to count what it holds), and API keys are reported as set or not set, never
shown.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import sys
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final, Literal

from hulansiao import __version__
from hulansiao.core.errors import BusyError, ConfigError, HulansiaoError
from hulansiao.report.card import find_font
from hulansiao.service.adapters import build_capturer, usable_provider
from hulansiao.service.config import Settings, dotenv_present
from hulansiao.store.audits import AuditStore

Status = Literal["ok", "warn", "fail"]
MIN_PYTHON: Final = (3, 12)


@dataclass(frozen=True)
class Check:
    name: str
    status: Status
    detail: str
    hint: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return asdict(self)


def _python() -> Check:
    version = ".".join(str(part) for part in sys.version_info[:3])
    if sys.version_info[:2] >= MIN_PYTHON:
        return Check("python", "ok", f"Python {version} ({sys.executable})")
    return Check(
        "python", "fail", f"Python {version}", hint="hulansiao needs Python 3.12 or later."
    )


def _settings(env_file: Path, error: HulansiaoError | None) -> Check:
    found = dotenv_present(env_file)
    source = f"{env_file}" if found else f"environment only ({env_file} not found)"
    if error is not None:
        return Check("settings", "fail", f"{error.message} [{source}]", hint=error.hint)
    return Check("settings", "ok", f"loaded from {source}")


def _writable_dir(path: Path) -> tuple[bool, Path]:
    """Whether `path` exists as a writable directory or could be created; the dir checked."""
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return probe.is_dir() and os.access(probe, os.W_OK | os.X_OK), probe


def _data_home(settings: Settings) -> Check:
    ok, probe = _writable_dir(settings.home)
    state = "exists" if settings.home.is_dir() else "created on first use"
    if ok:
        return Check("data home", "ok", f"{settings.home} ({state})")
    return Check(
        "data home",
        "fail",
        f"{settings.home}: {probe} is not writable",
        hint="Point HULANSIAO_HOME at a writable directory.",
    )


def _megabytes(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MB"


def _audit_store(settings: Settings) -> Check:
    path = settings.db_path
    if not path.is_file():
        return Check("audit store", "ok", f"{path} (created by the first saved audit)")
    try:
        with AuditStore(path) as store:
            stats = store.stats()
    except BusyError as exc:
        return Check("audit store", "warn", f"{exc.message} (in {path.parent})", hint=exc.hint)
    except HulansiaoError as exc:
        return Check("audit store", "fail", f"{exc.message} (in {path.parent})", hint=exc.hint)
    reports = f"{stats.reports} saved report{'' if stats.reports == 1 else 's'}"
    cache = (
        f"HTTP cache {stats.cache_entries} entr{'y' if stats.cache_entries == 1 else 'ies'}, "
        f"{_megabytes(stats.cache_bytes)} of {_megabytes(stats.cache_max_bytes)}"
    )
    return Check("audit store", "ok", f"{path}: {reports}; {cache}")


def _font(env: Mapping[str, str]) -> Check:
    spec = find_font(env)
    if spec is not None:
        index = f" (face {spec.index})" if spec.index else ""
        return Check("share card font", "ok", f"{spec.path}{index}")
    return Check(
        "share card font",
        "warn",
        "no font with CJK glyphs found; Chinese text on hulan-card.png would be dropped",
        hint="Install Noto Sans CJK (Debian/Ubuntu: fonts-noto-cjk) or set HULANSIAO_FONT.",
    )


def _llm(settings: Settings) -> Check:
    """The same provider check an audit makes before its LLM stage."""
    name = "LLM second stage"
    try:
        provider = usable_provider(settings)
    except ConfigError as exc:
        chosen = settings.provider()
        where = f"{chosen.name}, model {chosen.model}: " if chosen is not None else ""
        return Check(name, "fail", f"{where}{exc.message}", hint=exc.hint or None)
    if provider is None:
        return Check(name, "ok", "off: deterministic checks only (HULANSIAO_LLM)")
    where = f"{provider.name}, model {provider.model}, {provider.base_url}"
    if settings.mock_upstream is not None:
        key = "mock upstream, placeholder key"
    elif provider.api_key is None:
        key = "no key needed"
    else:
        key = "API key set"
    return Check(name, "ok", f"{where} ({key})")


def _lookups(settings: Settings) -> Check:
    if settings.mock_upstream:
        return Check(
            "lookups",
            "warn",
            f"LLM, scholarly and fact-check calls go to the mock upstream at "
            f"{settings.mock_upstream}; audited pages, repository clones and registry verify "
            "still use their real hosts",
            hint="Unset HULANSIAO_MOCK_UPSTREAM for real lookups.",
        )
    if settings.offline:
        return Check("lookups", "ok", "offline: scholarly, fact-check and page lookups are skipped")
    sources = ["scholarly APIs", "page fetches"]
    sources.append(
        "Google Fact Check Tools (TFC)"
        if settings.google_factcheck_api_key
        else "Google off (no GOOGLE_FACTCHECK_API_KEY)"
    )
    sources.append("vTaiwan" if settings.services.get("vtaiwan") else "vTaiwan off")
    sources.append("report lookups enabled" if settings.factcheck_reports else "news lookups only")
    sources.append(
        "Cofacts"
        if settings.cofacts_app_secret or settings.cofacts_app_id
        else "Cofacts off (no COFACTS_APP_SECRET or COFACTS_APP_ID)"
    )
    sites = ", ".join(settings.factcheck_sites)
    sources.append(
        f"site searches: {sites}" if sites else "site searches off (HULANSIAO_FACTCHECK_SITES)"
    )
    return Check("lookups", "ok", "online: " + ", ".join(sources))


def _mbfc(settings: Settings) -> Check:
    if settings.mbfc_csv is None:
        return Check("source ratings", "ok", "none loaded (HULANSIAO_MBFC_CSV not set)")
    if settings.mbfc_csv.is_file():
        return Check("source ratings", "ok", f"user-supplied CSV {settings.mbfc_csv}")
    return Check(
        "source ratings",
        "fail",
        f"HULANSIAO_MBFC_CSV points at {settings.mbfc_csv}, which does not exist",
        hint="Fix the path or unset HULANSIAO_MBFC_CSV.",
    )


def _browser_profile(settings: Settings) -> Check:
    name = "browser profile"
    profile = settings.browser_profile
    if profile is None:
        return Check(
            name,
            "ok",
            "not set: links to posts are read from their public preview "
            "(HULANSIAO_BROWSER_PROFILE or check --browser-profile)",
        )
    if settings.offline:
        return Check(name, "ok", f"{profile} (not used in offline mode)")
    try:
        build_capturer(settings)
    except ConfigError as exc:
        return Check(name, "fail", exc.message, hint=exc.hint)
    return Check(name, "ok", f"{profile} (links to posts are captured through it)")


def _ffmpeg() -> Check:
    found = shutil.which("ffmpeg")
    if found is not None:
        return Check("ffmpeg", "ok", f"{found} (frames of video files)")
    return Check(
        "ffmpeg",
        "warn",
        "not found: frames of video files cannot be read; animated GIFs need no ffmpeg",
        hint="Install ffmpeg with your package manager and put it on PATH.",
    )


def _git() -> Check:
    found = shutil.which("git")
    if found is not None:
        return Check("git", "ok", f"{found} (clones of repository URLs and their history)")
    return Check(
        "git",
        "warn",
        "not found: repository URLs cannot be cloned and git history is not inspected",
        hint="Install git with your package manager and put it on PATH.",
    )


def _extra(name: str, modules: tuple[str, ...], purpose: str) -> Check:
    missing = [module for module in modules if importlib.util.find_spec(module) is None]
    if not missing:
        return Check(f"{name} extra", "ok", f"installed ({purpose})")
    return Check(
        f"{name} extra",
        "warn",
        f"not installed: {', '.join(missing)} ({purpose} unavailable)",
        hint=f"Install with the extra: uv tool install 'hulansiao[{name}]'.",
    )


def playwright_browsers_dir(env: Mapping[str, str]) -> Path:
    """Where Playwright keeps downloaded browsers (PLAYWRIGHT_BROWSERS_PATH or the OS cache)."""
    configured = env.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if configured and configured != "0":
        return Path(configured).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    if sys.platform == "win32":
        return Path(env.get("LOCALAPPDATA", str(Path.home()))) / "ms-playwright"
    return Path(env.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright"


def _browser(env: Mapping[str, str]) -> Check:
    check = _extra("browser", ("playwright",), "screenshots of pages and logged-in profiles")
    if check.status != "ok":
        return check
    browsers = playwright_browsers_dir(env)
    if any(browsers.glob("chromium*")):
        return Check("browser extra", "ok", f"Playwright with Chromium in {browsers}")
    return Check(
        "browser extra",
        "warn",
        f"Playwright is installed but no Chromium was found in {browsers}",
        hint="Run: playwright install chromium",
    )


def run_checks(
    settings: Settings | None,
    *,
    env_file: Path,
    settings_error: HulansiaoError | None = None,
    env: Mapping[str, str] | None = None,
) -> list[Check]:
    """All checks in display order. `settings` is None when loading them failed."""
    source = os.environ if env is None else env
    checks = [
        Check("hulansiao", "ok", f"version {__version__}"),
        _python(),
        _settings(env_file, settings_error),
    ]
    if settings is not None:
        per_settings: tuple[Callable[[Settings], Check], ...] = (
            _data_home,
            _audit_store,
            _llm,
            _lookups,
            _mbfc,
            _browser_profile,
        )
        checks.extend(check(settings) for check in per_settings)
    checks.append(_font(source))
    checks.append(_extra("ocr", ("rapidocr", "onnxruntime"), "text in screenshots and video"))
    checks.append(_ffmpeg())
    checks.append(_git())
    checks.append(_browser(source))
    return checks
