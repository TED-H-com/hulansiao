"""The one place an entry point (CLI, web app, MCP server) turns Settings into a running service.

`open_runtime` builds the adapters an audit may use (the SSRF-guarded fetcher with its SQLite
response cache, the audit history, the LLM provider HULANSIAO_LLM selects, OCR when the ocr
extra is installed, video frames, shallow clones of public repositories, and page capture
through the user's own browser profile)
and hands them to an AuditService. The Runtime owns those resources; entry points close it
when they stop.

The store is an archive and a cache, never a prerequisite: when its file cannot be opened
(damaged, unwritable, locked, or written by a newer version) audits still run, without history
or caching, and `Runtime.store_error` says why so each entry point can tell the user.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import TracebackType

from hulansiao.core.errors import BusyError, HulansiaoError, StoreError
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.net.http import HttpFetcher
from hulansiao.service.adapters import (
    ClosableLLM,
    build_capturer,
    build_cloner,
    build_frames,
    build_llm,
    build_ocr,
    keyed_provider,
)
from hulansiao.service.audit import Adapters, AuditService
from hulansiao.service.config import Settings, engine_options
from hulansiao.store.audits import AuditStore


@dataclass
class Runtime:
    """An AuditService plus the resources behind it. Use as a context manager or close()."""

    service: AuditService
    store: AuditStore | None = None
    fetcher: HttpFetcher | None = None
    #: The client of the provider HULANSIAO_LLM selects; None without one.
    llm: ClosableLLM | None = None
    #: Why the audit store could not be opened; None when it opened or was not wanted.
    store_error: HulansiaoError | None = None

    def close(self) -> None:
        if self.llm is not None:
            self.llm.close()
        if self.fetcher is not None:
            self.fetcher.close()
        if self.store is not None:
            self.store.close()

    def __enter__(self) -> Runtime:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


def trusted_origins(settings: Settings) -> list[str]:
    """Origins the fetcher may treat as trusted: configured services and LLM providers, and the
    Local Mock Upstream. Anything else, including redirects away from these, is untrusted."""
    origins = [url for url in settings.services.values() if url]
    origins += [p.base_url for p in settings.providers.values() if p.configured and p.base_url]
    if settings.mock_upstream:
        origins.append(settings.mock_upstream)
    return origins


def open_runtime(
    settings: Settings,
    *,
    limits: Limits = DEFAULT_LIMITS,
    history: bool = True,
    cache: bool = True,
) -> Runtime:
    """Build the service for `settings`.

    history: save every finished report to the audit store (hulansiao.sqlite3 in the data
    home). cache: keep fetched responses there too. With both off no file is created.
    Raises ConfigError when the selected LLM provider cannot be used (no key, or a remote
    provider in offline mode) or the browser profile is not a directory; nothing stays open
    then.
    """
    capturer = build_capturer(settings)  # first: settings that cannot be used open nothing
    llm = build_llm(settings)
    store: AuditStore | None = None
    store_error: HulansiaoError | None = None
    if history or cache:
        try:
            store = AuditStore(settings.db_path)
        except (StoreError, BusyError) as exc:
            store_error = exc
    try:
        fetcher = HttpFetcher(
            user_agent=settings.user_agent,
            limits=limits,
            offline=settings.offline,
            cache=store.http_cache if store is not None and cache else None,
            trusted_origins=trusted_origins(settings),
        )
    except BaseException:
        if store is not None:
            store.close()
        if llm is not None:
            llm.close()
        raise
    service = AuditService(
        limits=limits,
        options=engine_options(settings),
        adapters=Adapters(
            fetcher=fetcher,
            llm=llm,
            keyed_llm=llm is not None and keyed_provider(settings.provider(), settings),
            ocr=build_ocr(),
            frames=build_frames(limits),
            cloner=build_cloner(settings, limits),
            capturer=capturer,
        ),
        timeout_s=settings.audit_timeout_s,
        require_review=settings.require_review,
        history=store if history else None,
    )
    return Runtime(service=service, store=store, fetcher=fetcher, llm=llm, store_error=store_error)


def open_store(settings: Settings) -> AuditStore:
    """The audit store on its own, for the history and cache commands."""
    return AuditStore(settings.db_path)
