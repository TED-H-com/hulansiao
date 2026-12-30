"""Animated AI-office checks: agents stuck in a blocked state, and cosmetic progress loops."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence

from hulansiao.core.models import (
    Basis,
    FindingTag,
    ImageRegionAnchor,
    ImpactTier,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.ports import OcrToken
from hulansiao.engines.social_guru.animation import loops, progress_findings, stuck_findings
from hulansiao_testkit import guru

token = guru.token
_CLAIM = "我們是 13 個 AI 員工、零真人的公司。"


def _frames(
    states: Sequence[str], progress: Sequence[int], counter: str = "Tasks completed: 0"
) -> list[list[OcrToken]]:
    return [
        [
            token("Agent #07", 20, 20, 120, 24),
            token(state, 20, 60, 220, 24),
            token(counter, 20, 100, 200, 24),
            token(f"{value}%", 300, 140, 60, 24),
        ]
        for state, value in zip(states, progress, strict=True)
    ]


_STUCK = ["Waiting for approval"] * 6
_PROGRESS = [34, 61, 12, 78, 45, 34]


def test_stuck_agents_contradict_a_workforce_claim() -> None:
    clip = guru.clip(_frames(_STUCK, _PROGRESS))
    (finding,) = stuck_findings(guru.view(guru.post(_CLAIM, clips=[clip])))
    assert finding.title == "Animation frames show “Waiting for approval” (6 of 6 frames)"
    assert finding.verdict is Verdict.INTERNAL_CONTRADICTION
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.confidence == 0.8
    assert finding.claim.impact is ImpactTier.CORE_THESIS
    assert finding.tags == (FindingTag.STUCK_ANIMATION,)
    *frames, claim = finding.evidence
    assert [a.image_id for a in frames if isinstance(a, ImageRegionAnchor)] == [
        "clip-1-frame-0000",
        "clip-1-frame-0002",
        "clip-1-frame-0003",
        "clip-1-frame-0005",
    ]
    first = frames[0]
    assert isinstance(first, ImageRegionAnchor)
    assert (first.bbox, first.frame_time_s) == ((20, 60, 220, 24), 0.0)
    assert isinstance(claim, TextSpanAnchor)
    assert claim.quote == _CLAIM
    assert finding.trace["states"] == {"waiting for approval": 6}


def test_stuck_agents_without_a_claim() -> None:
    clip = guru.clip(_frames(["Rate limit exceeded", "429", "Error", "Working"], [1, 2, 3, 4]))
    (finding,) = stuck_findings(guru.view(guru.post("看看我們的辦公室", clips=[clip])))
    assert finding.verdict is Verdict.UNVERIFIED_BOAST
    assert finding.confidence == 0.7
    assert finding.claim.impact is ImpactTier.SUPPORTING_DETAIL
    assert finding.claim.text == "Animation office.gif presented as AI agents at work"
    assert finding.trace["states"] == {"rate limited": 2, "error": 1}
    assert finding.claim.anchors == finding.evidence[:1]


def test_brief_blocked_states_are_not_reported() -> None:
    states = ["Waiting for approval", "Working", "Working", "Done"]
    clip = guru.clip(_frames(states, [10, 40, 70, 100]))
    assert stuck_findings(guru.view(guru.post(_CLAIM, clips=[clip]))) == []


def test_frames_without_ocr_are_skipped() -> None:
    clip = guru.clip(_frames(_STUCK, _PROGRESS))
    unread = dataclasses.replace(
        clip, frames=tuple(dataclasses.replace(f, tokens=None) for f in clip.frames)
    )
    view = guru.view(guru.post(_CLAIM, clips=[unread]))
    assert stuck_findings(view) == []
    assert progress_findings(view) == []


def test_progress_that_moves_back_and_forth() -> None:
    clip = guru.clip(_frames(_STUCK, _PROGRESS))
    (finding,) = progress_findings(guru.view(guru.post(_CLAIM, clips=[clip])))
    assert finding.title == "Progress indicator moves back and forth without finishing"
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.confidence == 0.7
    assert "34% → 61% → 12% → 78% → 45% → 34%" in finding.explanation
    assert "falls 3 times and never reaches 100%" in finding.explanation
    assert "“Tasks completed: 0” stays the same in every frame" in finding.explanation
    assert finding.trace["frozen_counter"] is True
    assert finding.trace["values"] == [34.0, 61.0, 12.0, 78.0, 45.0, 34.0]


def test_progress_with_a_moving_counter() -> None:
    frames = [
        frame
        for index, value in enumerate(_PROGRESS)
        for frame in _frames(["Working"], [value], counter=f"Tasks completed: {index}")
    ]
    (finding,) = progress_findings(guru.view(guru.post(clips=[guru.clip(frames)])))
    assert finding.confidence == 0.65
    assert finding.trace["frozen_counter"] is False


def test_real_progress_is_not_reported() -> None:
    for values in ([10, 30, 50, 70, 90, 95], [40, 80, 100, 20, 60, 100], [50, 10]):
        clip = guru.clip(_frames(["Working"] * len(values), values))
        assert progress_findings(guru.view(guru.post(clips=[clip]))) == []


def test_loop_detection() -> None:
    clip = guru.clip(_frames(_STUCK, _PROGRESS))
    assert not loops(clip)
    first, *middle, last = clip.frames
    looped = dataclasses.replace(
        clip, frames=(first, *middle, dataclasses.replace(last, signature=first.signature))
    )
    assert loops(looped)
    assert not loops(dataclasses.replace(clip, frames=clip.frames[:2]))
