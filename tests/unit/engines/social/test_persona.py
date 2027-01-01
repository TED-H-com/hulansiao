"""Persona mismatch: different people named as the same officer in a post and its images."""

from __future__ import annotations

from hulansiao.core.models import Basis, FindingTag, ImageRegionAnchor, TextSpanAnchor, Verdict
from hulansiao.engines.social_guru.bundle import Still
from hulansiao.engines.social_guru.persona import clean_name, persona_findings, role_holders
from hulansiao_testkit import guru

token = guru.token


def _plate(text: str) -> Still:
    return guru.still([token(text, 430, 176, 180, 34)])


def test_chairman_in_the_text_differs_from_the_nameplate() -> None:
    view = guru.view(
        guru.post("董事長王大明親自設計整套 AI 組織", stills=[_plate("董事長 李小華")])
    )
    (finding,) = persona_findings(view)
    assert finding.title == "Different people named as 董事長 / Chairman"
    assert finding.claim.text == "董事長 / Chairman: 王大明 / 李小華"
    assert finding.verdict is Verdict.INTERNAL_CONTRADICTION
    assert finding.basis is Basis.DETERMINISTIC
    assert finding.confidence == 0.85
    assert finding.tags == (FindingTag.PERSONA_MISMATCH,)
    text, image = finding.evidence
    assert text == TextSpanAnchor(document="post", start=0, end=6, quote="董事長王大明")
    assert image == ImageRegionAnchor(
        image_id="image-1", bbox=(430, 176, 180, 34), quote="董事長 李小華"
    )


def test_same_name_is_no_mismatch() -> None:
    view = guru.view(guru.post("董事長王大明親自設計", stills=[_plate("董事長：王大明")]))
    assert persona_findings(view) == []


def test_name_before_the_title() -> None:
    holders = role_holders(guru.view(guru.post("王大明董事長說 AI 很好用")))
    assert [(h.role, h.name) for h in holders] == [("chairman", "王大明")]


def test_first_person_title_uses_the_author() -> None:
    post = guru.post(
        "我是番薯星球的董事長，AI 幫我管公司",
        author="王大明 (Wang Da-Ming)",
        stills=[_plate("董事長 李小華")],
    )
    (finding,) = persona_findings(guru.view(post))
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.confidence == 0.8
    assert "One name comes from the author field" in finding.explanation
    assert finding.trace["names"] == ["李小華", "王大明"]


def test_vice_and_former_officers_are_not_compared() -> None:
    for text in ("副董事長李小華與董事長王大明", "前董事長李小華交棒給董事長王大明"):
        assert persona_findings(guru.view(guru.post(text))) == []


def test_name_on_a_separate_token_next_to_the_title() -> None:
    tokens = [token("董事長", 100, 100, 80, 30), token("李小華", 190, 100, 80, 30)]
    post = guru.post("董事長王大明親自設計", stills=[guru.still(tokens)])
    (finding,) = persona_findings(guru.view(post))
    image = finding.evidence[-1]
    assert image == ImageRegionAnchor(
        image_id="image-1", bbox=(100, 100, 170, 30), quote="董事長 李小華"
    )


def test_latin_names_are_compared_loosely() -> None:
    same = guru.post(
        "Chairman John Smith says the AI team ships daily", stills=[_plate("Chairman: Jon Smith")]
    )
    assert persona_findings(guru.view(same)) == []
    other = guru.post(
        "Chairman John Smith says the AI team ships daily", stills=[_plate("Chairman Mary Jones")]
    )
    (finding,) = persona_findings(guru.view(other))
    assert finding.claim.text == "董事長 / Chairman: John Smith / Mary Jones"


def test_scripts_are_not_compared_with_each_other() -> None:
    post = guru.post("董事長王大明親自設計", stills=[_plate("Chairman David Lee")])
    assert persona_findings(guru.view(post)) == []


def test_latin_name_order_and_threshold_are_preserved() -> None:
    for name in ("Smith John", "Joan Smitt", "John Smite"):
        post = guru.post(f"Chairman John Smith. Chairman {name}.")
        assert persona_findings(guru.view(post)) == []
    other = guru.post("Chairman John Smith. Chairman Joan Smote.")
    assert len(persona_findings(guru.view(other))) == 1


def test_officer_comparison_is_bounded_and_disclosed() -> None:
    view = guru.view(guru.post("Chairman John Smith. " * 1_000))
    assert len(role_holders(view)) == 128
    assert "first 128 officer mentions" in view.notices[-1]
    assert clean_name("A" + "b" * 128, "latin") is None


def test_clean_name() -> None:
    assert clean_name("王大明說", "han") == "王大明"
    assert clean_name("李明說", "han") == "李明"
    assert clean_name("The Board", "latin") is None
    assert clean_name("Mary Jones", "latin") == "Mary Jones"
