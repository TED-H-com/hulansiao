"""verify_sources: the registry's quotes checked through the fetcher open_runtime builds."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hulansiao.core.errors import ConfigError, NotFoundError
from hulansiao.core.limits import DEFAULT_LIMITS
from hulansiao.core.ports import FixedClock
from hulansiao.engines.social_guru.registry_verify import ACCEPT, Outcome
from hulansiao.service import registry as registry_service
from hulansiao.service.audit import AuditService
from hulansiao.service.compose import Runtime
from hulansiao.service.config import Settings, load_settings
from hulansiao_testkit.vendor_site import VendorSite, facts_of

T0 = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)


def settings_in(tmp_path: Path, **env: str) -> Settings:
    return load_settings({"HULANSIAO_HOME": str(tmp_path / "home"), **env})


def test_every_quote_is_looked_for_once_per_page_without_llm_history_or_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = VendorSite.of("jules")
    built = site.serve(monkeypatch)
    # Neither an LLM without its key nor a missing browser profile matters here.
    settings = settings_in(
        tmp_path, HULANSIAO_LLM="anthropic", HULANSIAO_BROWSER_PROFILE=str(tmp_path / "none")
    )
    result = registry_service.verify_sources(settings, ["jules"], clock=FixedClock(T0))
    facts = facts_of("jules")
    assert [(check.ref.field, check.outcome) for check in result.checks] == [
        (ref.field, Outcome.CONFIRMED) for ref in facts
    ]
    assert result.ok
    assert result.checked_at == T0
    assert site.requested == list(dict.fromkeys(ref.fact.source_url for ref in facts))
    assert {headers["accept"] for headers in site.headers} == {ACCEPT}
    assert {headers["user-agent"] for headers in site.headers} == {settings.user_agent}
    (options,) = built
    assert (options["limits"], options["cache"], options["offline"]) == (
        DEFAULT_LIMITS,
        None,
        False,
    )
    assert not settings.db_path.exists()


def test_the_time_limit_also_bounds_each_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = VendorSite.of("jules").serve(monkeypatch)
    for seconds in (7.0, 45.0, None):
        settings = replace(settings_in(tmp_path), audit_timeout_s=seconds)
        assert registry_service.verify_sources(settings, ["jules"]).ok
    assert [
        (options["limits"].http_timeout_s, options["limits"].http_connect_timeout_s)
        for options in built
    ] == [(7.0, 7.0), (30.0, 10.0), (30.0, 10.0)]


def test_pages_left_when_the_time_runs_out_are_not_fetched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = VendorSite.of("jules")
    site.delay_s = 0.5
    site.serve(monkeypatch)
    settings = replace(settings_in(tmp_path), audit_timeout_s=0.05)
    result = registry_service.verify_sources(settings, ["jules"])
    first = facts_of("jules")[0].fact.source_url
    assert site.requested == [first]
    assert [(check.outcome, check.detail) for check in result.checks] == [
        (Outcome.CONFIRMED, "quote found in the page text")
        if check.ref.fact.source_url == first
        else (Outcome.UNREACHABLE, "not fetched: time limit of 0.05 s reached")
        for check in result.checks
    ]
    assert not result.ok


def test_offline_mode_stops_before_anything_is_fetched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = VendorSite.of("jules").serve(monkeypatch)
    with pytest.raises(ConfigError) as caught:
        registry_service.verify_sources(settings_in(tmp_path, HULANSIAO_OFFLINE="1"))
    assert caught.value.exit_code == 3
    assert caught.value.message == (
        "registry verify fetches the vendors' pages, but offline mode makes no network lookups"
    )
    assert caught.value.hint == (
        "Run it without --offline and with HULANSIAO_OFFLINE unset; "
        "`hulansiao registry show ID` prints the quotes without fetching anything."
    )
    assert built == []


def test_an_unknown_id_stops_before_anything_is_fetched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = VendorSite.of("jules").serve(monkeypatch)
    with pytest.raises(NotFoundError, match="no entry with id notebooklm"):
        registry_service.verify_sources(settings_in(tmp_path), ["jules", "notebooklm"])
    assert built == []


def test_a_runtime_without_a_fetcher_is_a_configuration_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def bare_runtime(settings: Settings, **_: object) -> Runtime:
        return Runtime(service=AuditService())

    monkeypatch.setattr(registry_service, "open_runtime", bare_runtime)
    with pytest.raises(ConfigError, match="no HTTP fetcher is available"):
        registry_service.verify_sources(settings_in(tmp_path), ["jules"])
