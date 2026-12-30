"""Store fixtures: a real audit report and a store in a fresh data directory."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hulansiao.core.models import AuditReport
from hulansiao.core.ports import FixedClock
from hulansiao.service.audit import AuditService
from hulansiao.store.audits import AuditStore
from hulansiao_testkit.decks import build_deck, numbered

AUDITED_AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)


@pytest.fixture(scope="session")
def report(tmp_path_factory: pytest.TempPathFactory) -> AuditReport:
    """A real report: the pptx engine on a fictional deck with pages 16-19 missing."""
    path = tmp_path_factory.mktemp("deck") / "seed-deck.pptx"
    deck = build_deck(numbered(20, skip=range(16, 20)), title="Fictional Robotics seed round")
    path.write_bytes(deck)
    return AuditService(clock=FixedClock(AUDITED_AT)).audit(str(path))


@pytest.fixture
def store_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "hulansiao.sqlite3"


@pytest.fixture
def store(store_path: Path) -> Iterator[AuditStore]:
    with AuditStore(store_path, clock=FixedClock(AUDITED_AT)) as opened:
        yield opened
