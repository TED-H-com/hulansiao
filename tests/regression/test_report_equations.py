"""Development pairs used while building the rules. Never a blind accuracy estimate."""

import json
from pathlib import Path

import pytest

from hulansiao.core.ids import sha256_hex
from hulansiao.core.models import SlideAnchor, TextSpanAnchor, Verdict
from hulansiao.engines.base import EngineContext
from hulansiao.engines.pdf import PdfPages
from hulansiao.engines.pptx_forensics import PptxEngine
from hulansiao_testkit.decks import SlideSpec, build_deck

DATA = Path(__file__).parents[1] / "fixtures" / "equation_pairs.json"
PAIRS: list[dict[str, str]] = json.loads(DATA.read_text(encoding="utf-8"))


@pytest.mark.parametrize("variant", ["wrong", "correct"])
@pytest.mark.parametrize("source", ["pdf_text", "pptx"])
@pytest.mark.parametrize(
    "pair", PAIRS, ids=[f"{i:02d}-{p['category']}" for i, p in enumerate(PAIRS, 1)]
)
def test_equation_pair(pair: dict[str, str], variant: str, source: str, tmp_path: Path) -> None:
    sentence = pair[variant]
    engine = PptxEngine()
    ctx = EngineContext(workdir=tmp_path)
    if source == "pdf_text":
        data = sentence.encode()
        pages = PdfPages(
            name="report.pdf",
            sha256=sha256_hex(data),
            size=len(data),
            lines=(("營運概況", sentence),),
            page_count=1,
        )
        result = engine.analyze_pdf(pages, ctx)
    else:
        deck = build_deck([SlideSpec("營運概況", body=sentence)])
        result = engine.analyze_bytes(deck, "report.pptx", ctx)
    assert len(result.findings) == int(variant == "wrong"), pair["expected"]
    assert len(result.verifications) == int(variant == "correct"), pair["expected"]
    (decision,) = result.findings + result.verifications
    assert decision.verdict is (
        Verdict.INTERNAL_CONTRADICTION if variant == "wrong" else Verdict.VERIFIED
    )
    assert decision.trace["formula"]
    assert decision.trace["computed"] is not None
    anchor = decision.evidence[0]
    assert isinstance(anchor, SlideAnchor | TextSpanAnchor)
    assert anchor.quote
    assert anchor.quote in sentence
    if isinstance(anchor, TextSpanAnchor):
        assert anchor.page == 1
    else:
        assert anchor.slide_index == 1
