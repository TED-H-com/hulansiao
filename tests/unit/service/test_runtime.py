"""open_runtime: the fetcher, response cache, audit history, LLM client and vision adapters
behind every entry point."""

from __future__ import annotations

import importlib.util
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from hulansiao.core.errors import ConfigError, HulansiaoError, StoreError
from hulansiao.core.models import AuditReport, EngineId
from hulansiao.core.ports import CancelToken, Fetcher, FetchResult
from hulansiao.core.router import Target
from hulansiao.engines.base import EngineContext, EngineResult
from hulansiao.llm.ollama import OllamaClient
from hulansiao.net.clone import GitCloner
from hulansiao.net.http import HttpFetcher
from hulansiao.service import audit as audit_module
from hulansiao.service import compose
from hulansiao.service.adapters import preflight
from hulansiao.service.audit import Adapters, AuditService
from hulansiao.service.compose import open_runtime, trusted_origins
from hulansiao.service.config import Settings, load_settings
from hulansiao.store.audits import AuditStore
from hulansiao.vision.capture import PlaywrightCapture
from hulansiao.vision.frames import FfmpegFrames
from hulansiao.vision.ocr import RapidOcrEngine
from hulansiao_testkit.decks import build_deck, numbered


@pytest.fixture
def deck(tmp_path: Path) -> str:
    path = tmp_path / "deck.pptx"
    path.write_bytes(build_deck(numbered(20, skip=range(16, 20))))
    return str(path)


def settings_in(tmp_path: Path, **env: str) -> Settings:
    return load_settings({"HULANSIAO_HOME": str(tmp_path / "home"), **env})


class Archive:
    def __init__(self, error: HulansiaoError | None = None) -> None:
        self.saved: list[AuditReport] = []
        self.error = error

    def save_report(self, report: AuditReport) -> None:
        if self.error is not None:
            raise self.error
        self.saved.append(report)


# ------------------------------------------------------------------------------- history


def test_finished_reports_are_archived(deck: str) -> None:
    archive = Archive()
    report = AuditService(history=archive).audit(deck)
    assert archive.saved == [report]
    assert not any("audit history" in notice for notice in report.notices)


def test_a_failed_save_becomes_a_notice_not_a_failed_audit(
    deck: str, caplog: pytest.LogCaptureFixture
) -> None:
    archive = Archive(StoreError("the disk holding hulansiao.sqlite3 is full"))
    report = AuditService(history=archive).audit(deck)
    assert report.score.value == 75.0
    assert report.notices[-1] == (
        "This report was not saved to the audit history: the disk holding hulansiao.sqlite3 is full"
    )
    assert "was not saved to the history" in caplog.text


# ------------------------------------------------------------------------------ fetchers


class RecordingEngine:
    engine_id = EngineId.PPTX

    def __init__(self) -> None:
        self.fetcher: Fetcher | None = None
        self.cancel: CancelToken | None = None

    def analyze(self, target: Target, ctx: EngineContext) -> EngineResult:
        self.fetcher = ctx.fetcher
        self.cancel = ctx.cancel
        return EngineResult(title="recorded", findings=())


class PlainFetcher:
    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        raise AssertionError("the recording engine fetches nothing")

    def post(
        self,
        url: str,
        *,
        json_body: object,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: int | None = None,
        trusted: bool = False,
    ) -> FetchResult:
        raise AssertionError("the recording engine fetches nothing")


class ViewingFetcher(PlainFetcher):
    def __init__(self, cancel: CancelToken | None = None) -> None:
        self.cancel = cancel

    def with_cancel(self, cancel: CancelToken) -> ViewingFetcher:
        return ViewingFetcher(cancel)


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> RecordingEngine:
    engine = RecordingEngine()
    monkeypatch.setattr(audit_module, "engine_for", lambda engine_id: engine)
    return engine


def test_engines_get_a_fetcher_view_bound_to_the_audit_token(
    recorder: RecordingEngine, deck: str
) -> None:
    shared = ViewingFetcher()
    token = CancelToken()
    AuditService(adapters=Adapters(fetcher=shared)).audit(deck, cancel=token)
    assert isinstance(recorder.fetcher, ViewingFetcher)
    assert recorder.fetcher is not shared
    assert recorder.fetcher.cancel is recorder.cancel
    assert shared.cancel is None


def test_fetchers_without_views_are_passed_through(recorder: RecordingEngine, deck: str) -> None:
    plain = PlainFetcher()
    AuditService(adapters=Adapters(fetcher=plain)).audit(deck)
    assert recorder.fetcher is plain


# ------------------------------------------------------------------------------- runtime


def test_runtime_keeps_history_and_cache_in_the_data_home(tmp_path: Path, deck: str) -> None:
    settings = settings_in(tmp_path)
    with open_runtime(settings) as runtime:
        assert isinstance(runtime.fetcher, HttpFetcher)
        assert runtime.store is not None
        assert runtime.service.history is runtime.store
        assert runtime.store_error is None
        report = runtime.service.audit(deck)
    assert settings.db_path.is_file()
    with AuditStore(settings.db_path) as store:
        assert [summary.id for summary in store.list_reports()] == [report.id]


def test_no_history_still_caches_and_saves_nothing(tmp_path: Path, deck: str) -> None:
    settings = settings_in(tmp_path)
    with open_runtime(settings, history=False) as runtime:
        assert runtime.store is not None
        assert runtime.service.history is None
        runtime.service.audit(deck)
    with AuditStore(settings.db_path) as store:
        assert store.list_reports() == []


def test_without_history_and_cache_no_file_is_created(tmp_path: Path, deck: str) -> None:
    settings = settings_in(tmp_path)
    with open_runtime(settings, history=False, cache=False) as runtime:
        assert runtime.store is None
        runtime.service.audit(deck)
    assert not settings.home.exists()


def test_closing_the_runtime_closes_the_store(tmp_path: Path) -> None:
    runtime = open_runtime(settings_in(tmp_path))
    store = runtime.store
    assert store is not None
    runtime.close()
    runtime.close()
    with pytest.raises(HulansiaoError, match="is closed"):
        store.stats()


def test_a_damaged_store_leaves_audits_running(tmp_path: Path, deck: str) -> None:
    settings = settings_in(tmp_path)
    settings.home.mkdir(parents=True)
    settings.db_path.write_bytes(b"not a database, just some fictional bytes" * 4)
    with open_runtime(settings) as runtime:
        assert runtime.store is None
        assert runtime.service.history is None
        assert isinstance(runtime.store_error, StoreError)
        assert "is damaged" in runtime.store_error.message
        assert runtime.service.audit(deck).score.value == 75.0


def test_the_store_and_llm_are_closed_when_the_fetcher_cannot_be_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[AuditStore] = []
    clients: list[OllamaClient] = []

    class TrackedStore(AuditStore):
        def __init__(self, path: Path) -> None:
            super().__init__(path)
            opened.append(self)

    def tracked_llm(settings: Settings) -> OllamaClient:
        client = OllamaClient(model="fixture-model", api_key=None)
        clients.append(client)
        return client

    def broken_fetcher(**_: object) -> HttpFetcher:
        raise RuntimeError("fetcher failed")

    monkeypatch.setattr(compose, "AuditStore", TrackedStore)
    monkeypatch.setattr(compose, "build_llm", tracked_llm)
    monkeypatch.setattr(compose, "HttpFetcher", broken_fetcher)
    with pytest.raises(RuntimeError, match="fetcher failed"):
        open_runtime(settings_in(tmp_path))
    with pytest.raises(HulansiaoError, match="is closed"):
        opened[0].stats()
    assert clients[0]._http._client.is_closed


def test_the_selected_llm_provider_joins_the_runtime(tmp_path: Path) -> None:
    settings = settings_in(tmp_path, HULANSIAO_LLM="ollama")
    with open_runtime(settings, history=False, cache=False) as runtime:
        assert isinstance(runtime.service.adapters.llm, OllamaClient)
        assert runtime.service.adapters.fetcher is runtime.fetcher
    with open_runtime(settings_in(tmp_path), history=False, cache=False) as runtime:
        assert runtime.service.adapters.llm is None


def test_closing_the_runtime_closes_the_llm_client(tmp_path: Path) -> None:
    runtime = open_runtime(settings_in(tmp_path, HULANSIAO_LLM="ollama"), history=False)
    client = runtime.llm
    assert isinstance(client, OllamaClient)
    assert runtime.service.adapters.llm is client
    assert not client._http._client.is_closed
    runtime.close()
    assert client._http._client.is_closed


def test_an_unusable_provider_fails_the_runtime_before_anything_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[AuditStore] = []

    class TrackedStore(AuditStore):
        def __init__(self, path: Path) -> None:
            super().__init__(path)
            opened.append(self)

    monkeypatch.setattr(compose, "AuditStore", TrackedStore)
    settings = settings_in(tmp_path, HULANSIAO_LLM="openai")
    with pytest.raises(ConfigError, match="HULANSIAO_LLM=openai needs OPENAI_API_KEY"):
        open_runtime(settings)
    assert opened == []
    assert not settings.home.exists()


# -------------------------------------------------------------------------------- vision


def test_frames_join_every_runtime_and_ocr_only_with_the_extra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_find_spec = importlib.util.find_spec

    def find_spec(name: str) -> object:
        return None if name == "rapidocr" else real_find_spec(name)

    monkeypatch.setattr(importlib.util, "find_spec", find_spec)
    with open_runtime(settings_in(tmp_path), history=False, cache=False) as runtime:
        assert isinstance(runtime.service.adapters.frames, FfmpegFrames)
        assert runtime.service.adapters.ocr is None
        assert runtime.service.adapters.capturer is None
    installed = object()

    def find_installed(name: str) -> object:
        return installed if name == "rapidocr" else real_find_spec(name)

    monkeypatch.setattr(importlib.util, "find_spec", find_installed)
    with open_runtime(settings_in(tmp_path), history=False, cache=False) as runtime:
        assert isinstance(runtime.service.adapters.ocr, RapidOcrEngine)


def test_repositories_are_cloned_except_offline(tmp_path: Path) -> None:
    settings = settings_in(tmp_path)
    with open_runtime(settings, history=False, cache=False) as runtime:
        assert isinstance(runtime.service.adapters.cloner, GitCloner)
    offline = replace(settings, offline=True)
    with open_runtime(offline, history=False, cache=False) as runtime:
        assert runtime.service.adapters.cloner is None


def test_a_browser_profile_captures_pages_except_offline(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    settings = settings_in(tmp_path, HULANSIAO_BROWSER_PROFILE=str(profile))
    with open_runtime(settings, history=False, cache=False) as runtime:
        assert isinstance(runtime.service.adapters.capturer, PlaywrightCapture)
    offline = replace(settings, offline=True)
    with open_runtime(offline, history=False, cache=False) as runtime:
        assert runtime.service.adapters.capturer is None


def test_a_missing_browser_profile_fails_the_runtime_before_anything_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[object] = []
    monkeypatch.setattr(compose, "build_llm", built.append)
    settings = settings_in(tmp_path, HULANSIAO_BROWSER_PROFILE=str(tmp_path / "missing"))
    with pytest.raises(ConfigError, match="is not a directory") as caught:
        open_runtime(settings)
    assert caught.value.hint is not None
    assert "--browser-profile" in caught.value.hint
    assert built == []
    assert not settings.home.exists()


def test_preflight_checks_the_provider_and_the_browser_profile(tmp_path: Path) -> None:
    preflight(settings_in(tmp_path))
    with pytest.raises(ConfigError, match="needs OPENAI_API_KEY"):
        preflight(settings_in(tmp_path, HULANSIAO_LLM="openai"))
    with pytest.raises(ConfigError, match="is not a directory"):
        preflight(settings_in(tmp_path, HULANSIAO_BROWSER_PROFILE=str(tmp_path / "missing")))


def test_trusted_origins_are_configured_services_providers_and_the_mock(tmp_path: Path) -> None:
    settings = settings_in(tmp_path)
    plain = trusted_origins(settings)
    assert "https://api.openalex.org" in plain
    assert settings.providers["ollama"].base_url in plain  # keyless, so always configured
    assert settings.providers["openai"].base_url not in plain  # no key, not configured
    assert "http://127.0.0.1:8791" not in plain
    mocked = trusted_origins(settings_in(tmp_path, HULANSIAO_MOCK_UPSTREAM="http://127.0.0.1:8791"))
    assert "http://127.0.0.1:8791" in mocked
