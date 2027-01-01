"""Offline labelling tests. Browser-generated fixtures never enter a benchmark dataset."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Page, expect, sync_playwright

from hulansiao_testkit.decks import SlideSpec, build_deck
from hulansiao_testkit.pdfs import encrypted_pdf, image_only_pdf, text_pdf

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "label_reports.py"
INJECTION = '</script><script>window.injected=true</script><img src="https://invalid.example/">'
QUOTE = "🚀  星舟工坊本期銷售  48 台。\ne\u0301 & <指標>"
OTHER = "星舟工坊本期銷售 71 台。"
MATCH = "Income went from 120 to 240, an increase of 100%."


def _run(out: Path, *sources: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, sources), "--out", str(out)],
        capture_output=True,
        encoding="utf-8",
        check=False,
        cwd=out.parent,
    )


@pytest.fixture(scope="module")
def workspace(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("private-reports")
    deck = directory / "private-source-name.pptx"
    deck.write_bytes(
        build_deck(
            [
                SlideSpec(
                    "月度摘錄",
                    body=f"{INJECTION}\n{QUOTE}\n重複 重複",
                    notes="omit-these-notes",
                    comments=("omit-this-comment",),
                ),
                SlideSpec("omit-this-hidden-slide", hidden=True),
                SlideSpec("摘要", body=OTHER, table=(("部門", "數量"), ("海運", "17"))),
            ]
        )
    )
    pdf = directory / "text.pdf"
    pdf.write_bytes(text_pdf([["Plain report"], [MATCH]], author="omit-this-author"))
    output = directory / "labels.html"
    result = _run(output, deck, pdf)
    assert result.returncode == 0, result.stderr
    return output


def test_cli_preserves_page_indices_without_leaking_metadata_or_labelling(
    workspace: Path,
) -> None:
    if os.name == "posix":
        assert not stat.S_IMODE(workspace.stat().st_mode) & 0o077
    html = workspace.read_text(encoding="utf-8")
    assert "connect-src 'none'" in html
    assert "default-src 'none'" in html
    assert "innerHTML" not in html
    assert "fetch(" not in html
    assert "localStorage" not in html
    assert INJECTION not in html
    assert "private-source-name" not in html
    assert "omit-" not in html
    data = html.partition('type="application/json" id="data">')[2].split("</script>", 1)[0]
    deck, pdf = json.loads(data)
    assert set(deck) == set(pdf) == {"id", "pages"}
    assert deck["id"] != pdf["id"]
    assert QUOTE in deck["pages"][0]
    assert INJECTION in deck["pages"][0]
    assert deck["pages"][1] == ""
    assert OTHER in deck["pages"][2]
    assert "海運" in deck["pages"][2]
    assert pdf["pages"] == ["Plain report", MATCH]


def test_cli_rejects_ambiguous_or_incomplete_material(tmp_path: Path) -> None:
    output = tmp_path / "workspace.html"
    source = tmp_path / "bad.pdf"
    for payload in (image_only_pdf(), encrypted_pdf([["Private"]], password="example"), b"broken"):
        source.write_bytes(payload)
        assert _run(output, source).returncode != 0
        assert not output.exists()
    source.write_bytes(text_pdf([[MATCH]]))
    assert _run(output, source, source).returncode != 0
    assert not output.exists()
    output.write_text("keep", encoding="utf-8")
    assert _run(output, source).returncode != 0
    assert output.read_text(encoding="utf-8") == "keep"


def _select(page: Page, quote: str) -> None:
    page.locator("#source").evaluate(
        """(node, quote) => {
          const at = node.value.indexOf(quote);
          if (at < 0) throw new Error("Source text changed");
          node.focus();
          node.setSelectionRange(at, at + quote.length);
        }""",
        quote,
    )


def _download(page: Page) -> list[dict[str, Any]]:
    with page.expect_download() as received:
        page.click("#export")
    download = received.value
    assert download.suggested_filename == "reviewed.jsonl"
    data = download.path().read_bytes()
    download.delete()
    return [json.loads(line) for line in data.splitlines()]


@pytest.mark.browser
def test_browser_confirms_each_document_preserves_exact_selection_and_stays_offline(
    workspace: Path,
) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844}, offline=True)
        requests: list[str] = []
        errors: list[str] = []
        page.on("request", lambda req: requests.append(req.url))
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(workspace.as_uri())
        expect(page.locator("#confirmed")).to_be_disabled()
        expect(page.locator("#export")).to_be_disabled()
        assert not page.evaluate("Boolean(window.injected)")
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
        page.select_option("#category", "cross_page")
        page.select_option("#outcome", "discrepancy")
        _select(page, "重複")
        page.click("#add")
        expect(page.locator("#message")).to_contain_text("重複")
        _select(page, QUOTE)
        page.click("#add")
        expect(page.locator("#message")).to_contain_text("對照頁")
        expect(page.locator("#other option")).to_have_count(2)
        page.select_option("#other", "3")
        expect(page.locator("#comparison")).to_contain_text(OTHER)
        page.click("#add")
        assert page.locator("#labels pre").text_content() == QUOTE
        expect(page.locator("#export")).to_be_disabled()
        page.check("#confirmed")
        expect(page.locator("#export")).to_be_enabled()
        page.select_option("#document", "1")
        expect(page.locator("#confirmed")).not_to_be_checked()
        page.select_option("#category", "clean")
        page.select_option("#page", "2")
        page.select_option("#outcome", "arithmetic_match")
        _select(page, MATCH)
        page.click("#add")
        (deck,) = _download(page)
        assert deck["category"] == "cross_page"
        assert deck["provenance"] == "human"
        assert deck["expected"] == [
            {
                "page": 1,
                "quote": QUOTE,
                "outcome": "discrepancy",
                "other_page": 3,
            }
        ]
        assert QUOTE in deck["pages"][0]
        page.check("#confirmed")
        deck_again, pdf = _download(page)
        assert deck_again == deck
        assert pdf["provenance"] == "human"
        assert pdf["category"] == "clean"
        assert pdf["expected"] == [{"page": 2, "quote": MATCH, "outcome": "arithmetic_match"}]
        page.select_option("#category", "incomplete")
        expect(page.locator("#confirmed")).to_be_disabled()
        (remaining,) = _download(page)
        assert remaining == deck
        page.select_option("#document", "0")
        page.click("#labels button")
        expect(page.locator("#confirmed")).not_to_be_checked()
        expect(page.locator("#export")).to_be_disabled()
        assert not errors
        assert requests == [workspace.as_uri()]
        browser.close()
