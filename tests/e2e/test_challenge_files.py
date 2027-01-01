"""Run the frozen development challenge through real, independent file containers.

These are the same synthetic labels used during development. Re-rendering them in
two formats measures extraction and evidence locations, not out-of-sample quality.
"""

from __future__ import annotations

import html
import json
import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import sync_playwright

from hulansiao.browser import audit_pptx
from hulansiao.core.models import AuditReport, EngineId, SlideAnchor, TextSpanAnchor
from hulansiao.core.numbers import normalize_width
from hulansiao.service.audit import AuditService
from hulansiao_testkit.decks import SlideSpec, build_deck
from hulansiao_testkit.scripts import load_script

if TYPE_CHECKING:
    from scripts import generate_challenge
else:
    generate_challenge = load_script("generate_challenge")

_STYLE = """@page{size:360mm 205mm;margin:0}
body{margin:0;font:17px "Noto Sans CJK TC"}
section{padding:54px;page-break-after:always}p{white-space:pre}
"""
_A4 = """@page{size:A4}
body{font:15px "Noto Sans CJK TC"}section{white-space:pre-wrap;break-after:page}
"""


def _visible(text: str) -> str:
    return "".join(normalize_width(unicodedata.normalize("NFKC", text)).strip("。.").split())


def _assert_file(data: bytes, fmt: str, doc: generate_challenge.Document) -> None:
    name = f"{doc['id']}.{fmt}"
    output = audit_pptx(data, name)
    assert output["status"] == "ok", name
    report = AuditReport.model_validate_json(output["json"])
    (label,) = doc["expected"]
    loc = "page" if fmt == "pdf" else "slide"
    assert report.inventory.pages_readable == len(doc["pages"]), name
    matches = [
        c
        for c in report.inventory.entries
        if c.passage.document == f"{loc}-{label['page']}"
        and _visible(label["quote"]) in _visible(c.passage.quote)
    ]
    assert len(matches) == 1, (name, label, report.inventory)
    (entry,) = matches
    assert entry.status == label["outcome"], name
    checks = (*report.findings, *report.verifications)
    if label["outcome"] == "unresolved":
        assert not checks, name
        return
    (decision,) = checks
    assert entry.finding_ids == (decision.id,), name
    pages = set()
    for anchor in decision.evidence:
        assert isinstance(anchor, SlideAnchor | TextSpanAnchor)
        number = anchor.slide_index if isinstance(anchor, SlideAnchor) else anchor.page
        assert number is not None
        assert _visible(anchor.quote) in _visible(doc["pages"][number - 1]), name
        pages.add(number)
    assert label["page"] in pages, name
    if "other_page" in label:
        assert label["other_page"] in pages, name


@pytest.mark.slow
@pytest.mark.browser
@pytest.mark.timeout(240)
def test_each_development_document_in_pptx_and_pdf() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="zh-TW")
        corpus = Path(__file__).parents[1] / "fixtures" / "business_reports.jsonl"
        reports: list[generate_challenge.Document] = [
            json.loads(row) for row in corpus.read_bytes().splitlines()
        ]
        assert len(reports) == 20
        for doc in [*generate_challenge.documents(), *reports]:
            pages = doc["pages"]
            deck = build_deck(
                [SlideSpec(p.split("\n")[0], body=p.split("\n", 1)[1]) for p in pages]
            )
            _assert_file(deck, "pptx", doc)
            sections = "".join(f"<section><p>{html.escape(t)}</p></section>" for t in pages)
            page.set_content(f'<html lang="zh-Hant"><style>{_STYLE}</style>{sections}</html>')
            _assert_file(page.pdf(prefer_css_page_size=True), "pdf", doc)
        browser.close()


@pytest.mark.browser
@pytest.mark.parametrize("portrait", [False, True], ids=["running-headers", "plain-a4"])
def test_pdf_layout_and_native_routing(tmp_path: Path, portrait: bool) -> None:
    """Check printed equations with both running headers and narrow portrait line breaks."""
    style = _A4 if portrait else _STYLE
    corpus = Path(__file__).parents[1] / "fixtures" / "business_reports.jsonl"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="zh-TW")
        for row in corpus.read_bytes().splitlines():
            doc: generate_challenge.Document = json.loads(row)
            sections = []
            for n, text in enumerate(doc["pages"], 1):
                body = html.escape(text)
                if portrait:
                    sections.append(f"<section>{body}</section>")
                    continue
                body = body.replace("combined total of ", "combined total\nof ")
                sections.append(
                    f"<section>Operating results<p>{body}</p>Printed copy · Page {n}</section>"
                )
            markup = "".join(sections)
            page.set_content(f'<html lang="zh-Hant"><style>{style}</style>{markup}</html>')
            pdf = page.pdf(prefer_css_page_size=True)
            _assert_file(pdf, "pdf", doc)
            # The native host classifies a PDF before it chooses a detector.
            # An always-report browser test alone cannot catch a routing miss.
            path = tmp_path / f"{doc['id']}.pdf"
            path.write_bytes(pdf)
            native = AuditService().audit(str(path))
            assert native.engine == EngineId.PPTX, doc["id"]
            (label,) = doc["expected"]
            assert any(
                entry.passage.page == label["page"]
                and _visible(label["quote"]) in _visible(entry.passage.quote)
                and entry.status == label["outcome"]
                for entry in native.inventory.entries
            ), (doc["id"], native.engine)
        browser.close()
