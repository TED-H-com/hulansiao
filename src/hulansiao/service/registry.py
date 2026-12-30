"""`hulansiao registry verify`: check the AI tool registry's quotes against its source pages.

The pages are fetched through the fetcher open_runtime builds for audits (SSRF guard, size
caps, retries), without an LLM, a browser capture, the audit history or the response cache: a
verification always reads the live pages and writes no files. The run's time limit is the
audit limit (HULANSIAO_AUDIT_TIMEOUT, or --timeout). Pages it leaves unfetched are reported
unreachable with the reason, and no single request waits longer than the limit.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import replace

from hulansiao.core.errors import ConfigError
from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.core.ports import CancelToken, Clock, ProgressSink, SystemClock
from hulansiao.engines.social_guru.registry import load_registry
from hulansiao.engines.social_guru.registry_facts import select_entries
from hulansiao.engines.social_guru.registry_verify import RegistryVerification, verify_registry
from hulansiao.service.compose import open_runtime
from hulansiao.service.config import Settings


def verify_sources(
    settings: Settings,
    ids: Sequence[str] = (),
    *,
    progress: ProgressSink | None = None,
    clock: Clock | None = None,
) -> RegistryVerification:
    """Check every quoted fact of the tools with these ids (every tool when none is given).

    Raises NotFoundError (exit code 2) for an unknown id and ConfigError (exit code 3) in
    offline mode, both before anything is fetched.
    """
    registry = load_registry()
    entries = select_entries(registry, ids)
    if settings.offline:
        raise ConfigError(
            "registry verify fetches the vendors' pages, but offline mode makes no network lookups",
            hint="Run it without --offline and with HULANSIAO_OFFLINE unset; "
            "`hulansiao registry show ID` prints the quotes without fetching anything.",
        )
    seconds = settings.audit_timeout_s
    fetch_only = replace(settings, llm_provider=None, browser_profile=None)
    token = CancelToken()
    with open_runtime(fetch_only, limits=_limits(seconds), history=False, cache=False) as runtime:
        if runtime.fetcher is None:
            raise ConfigError("no HTTP fetcher is available to read the registry's source pages")
        fetcher = runtime.fetcher.with_cancel(token)
        timer = _start_deadline(token, seconds)
        try:
            return verify_registry(
                registry,
                entries,
                fetcher,
                clock=clock or SystemClock(),
                cancel=token,
                progress=progress,
            )
        finally:
            if timer is not None:
                timer.cancel()


def _limits(seconds: float | None) -> Limits:
    """The audit limits, with no single request allowed to outlast the whole run."""
    if seconds is None:
        return DEFAULT_LIMITS
    return replace(
        DEFAULT_LIMITS,
        http_timeout_s=min(DEFAULT_LIMITS.http_timeout_s, seconds),
        http_connect_timeout_s=min(DEFAULT_LIMITS.http_connect_timeout_s, seconds),
    )


def _start_deadline(token: CancelToken, seconds: float | None) -> threading.Timer | None:
    """Cancel `token` once `seconds` have passed; the fetcher stops at its next check."""
    if seconds is None:
        return None
    timer = threading.Timer(
        seconds, token.cancel, kwargs={"reason": f"time limit of {seconds:g} s reached"}
    )
    timer.daemon = True
    timer.name = "hulansiao-registry-deadline"
    timer.start()
    return timer
