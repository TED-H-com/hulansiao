"""Fixtures for the paper engine tests: a frozen clock and the in-process scholarly upstream."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from hulansiao.core.ports import FixedClock
from hulansiao.engines.base import EngineContext
from hulansiao.engines.paper_forensics.pdftext import PaperText, read_pdf
from hulansiao_testkit.pdfs import (
    AUDIT_TIME,
    Block,
    Heading,
    MockUpstreamFetcher,
    PaperFactory,
    citation_fixture_paper,
    scholarly_options,
    text_pdf,
)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(AUDIT_TIME)


@pytest.fixture
def fetcher(clock: FixedClock) -> MockUpstreamFetcher:
    return MockUpstreamFetcher(clock)


@pytest.fixture
def ctx(tmp_path: Path, clock: FixedClock, fetcher: MockUpstreamFetcher) -> EngineContext:
    return EngineContext(
        workdir=tmp_path, clock=clock, fetcher=fetcher, options=scholarly_options()
    )


@pytest.fixture
def offline_ctx(tmp_path: Path, clock: FixedClock) -> EngineContext:
    return EngineContext(workdir=tmp_path, clock=clock)


@pytest.fixture(scope="session")
def fixture_pdf() -> bytes:
    return citation_fixture_paper()


@pytest.fixture
def fixture_paper(fixture_pdf: bytes, offline_ctx: EngineContext) -> PaperText:
    return read_pdf(fixture_pdf, "paper.pdf", offline_ctx)


@pytest.fixture
def make_paper(offline_ctx: EngineContext) -> PaperFactory:
    """A paper with a title, an abstract, body blocks and (on page 2) a reference list."""

    def build(
        body: Sequence[Block],
        references: Sequence[str] = (),
        *,
        abstract: str = "We study gated recurrence for translation between low-resource pairs.",
        heading: str = "References",
    ) -> PaperText:
        first: list[Block] = [
            Heading("A Fictional Study of Gated Recurrence"),
            "Ilse Marrowfield. Northfold Institute for Language Systems (fictional).",
            Heading("Abstract"),
            abstract,
            *body,
        ]
        pages: list[Sequence[Block]] = [first]
        if references:
            pages.append([Heading(heading), *references])
        return read_pdf(text_pdf(pages, title="A Fictional Study"), "paper.pdf", offline_ctx)

    return build
