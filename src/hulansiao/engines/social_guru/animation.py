"""Animated "AI office" audits: frames that show agents blocked, and cosmetic progress.

Both checks read OCR text of sampled frames. A blocked state (waiting for approval, rate
limits, errors, filler text) that persists across frames, or a progress value that moves
back and forth while no task completes, is reported as probabilistic: an animation can be a
deliberate illustration, so the finding asks a human to look at the frames.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Final

from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.ports import OcrToken
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.social_guru.bundle import Clip
from hulansiao.engines.social_guru.lexicon import BARE_429, BLOCKED_STATE, COUNTER_LABEL, PROGRESS
from hulansiao.engines.social_guru.media import evenly
from hulansiao.engines.social_guru.view import Picture, PostView, region

STUCK_DETECTOR: Final = "social.stuck_animation"
PROGRESS_DETECTOR: Final = "social.cosmetic_progress"
MIN_STUCK_SHARE: Final = 0.5
_MAX_FRAME_ANCHORS: Final = 4
_LOOP_TOLERANCE: Final = 3.0


def frame_pictures(clip: Clip) -> list[Picture]:
    return [
        Picture(f.image_id, clip.name, f.media.width, f.media.height, f.tokens, f.time_s)
        for f in clip.frames
        if f.tokens is not None
    ]


def loops(clip: Clip) -> bool:
    """True when the last sampled frame looks like the first (the animation repeats)."""
    if len(clip.frames) < 3:
        return False
    first, last = clip.frames[0].signature, clip.frames[-1].signature
    difference = sum(abs(a - b) for a, b in zip(first, last, strict=True)) / len(first)
    return difference <= _LOOP_TOLERANCE


def _claim(view: PostView, clip: Clip) -> tuple[str, TextSpanAnchor | None]:
    if view.workforce:
        hit = view.workforce[0]
        return hit.sentence.text, view.sentence_span(hit.doc, hit.sentence)
    return f"Animation {clip.name} presented as AI agents at work", None


def _blocked(picture: Picture) -> list[tuple[OcrToken, str]]:
    found: list[tuple[OcrToken, str]] = []
    for token in picture.tokens:
        for state, pattern in BLOCKED_STATE:
            if pattern.search(token.text) or (
                state == "rate limited" and BARE_429.match(token.text)
            ):
                found.append((token, state))
                break
    return found


def stuck_findings(view: PostView) -> list[Finding]:
    findings: list[Finding] = []
    for clip in view.post.clips:
        pictures = frame_pictures(clip)
        blocked = {p.image_id: _blocked(p) for p in pictures}
        hit_frames = [p for p in pictures if blocked[p.image_id]]
        if not hit_frames or len(hit_frames) / len(pictures) < MIN_STUCK_SHARE:
            continue
        states = Counter(state for p in hit_frames for _, state in blocked[p.image_id])
        state, _ = states.most_common(1)[0]
        quote = next(t.text for p in hit_frames for t, s in blocked[p.image_id] if s == state)
        claim_text, claim_anchor = _claim(view, clip)
        evidence: list[EvidenceAnchor] = [
            region(p, [t for t, _ in blocked[p.image_id]])
            for p in evenly(hit_frames, _MAX_FRAME_ANCHORS)
        ]
        if claim_anchor is not None:
            evidence.append(claim_anchor)
        times = ", ".join(f"{p.frame_time_s:.1f}s" for p in hit_frames[:6])
        contradiction = claim_anchor is not None
        findings.append(
            make_finding(
                engine=EngineId.SOCIAL,
                detector=STUCK_DETECTOR,
                title=f"Animation frames show “{truncate(quote, 40)}” "
                f"({len(hit_frames)} of {len(pictures)} frames)",
                claim_text=truncate(claim_text, 300),
                impact=ImpactTier.CORE_THESIS if contradiction else ImpactTier.SUPPORTING_DETAIL,
                verdict=Verdict.INTERNAL_CONTRADICTION
                if contradiction
                else Verdict.UNVERIFIED_BOAST,
                basis=Basis.PROBABILISTIC,
                confidence=0.8 if contradiction else 0.7,
                explanation=(
                    f"{len(hit_frames)} of the {len(pictures)} sampled frames of {clip.name} "
                    f"show a blocked state ({', '.join(sorted(states))}), e.g. “{quote}” at "
                    f"{times}. "
                    + (
                        "The post claims the AI staff works without people, while the animation "
                        "shows agents waiting for a person or failing rather than finishing work. "
                        if contradiction
                        else "The animation shows agents waiting or failing rather than "
                        "finishing work. "
                    )
                    + "Flag for human review."
                ),
                evidence=evidence,
                claim_anchors=[claim_anchor] if claim_anchor is not None else evidence[:1],
                tags=[FindingTag.STUCK_ANIMATION],
                trace={
                    "clip": clip.name,
                    "frames": len(pictures),
                    "blocked_frames": len(hit_frames),
                    "states": dict(states),
                    "loops": loops(clip),
                },
                key=f"{clip.clip_id}|stuck",
            )
        )
    return findings


@dataclass
class _Slot:
    """One on-screen number followed across frames by its position."""

    box: tuple[int, int, int, int]
    readings: list[tuple[Picture, OcrToken, float]] = field(default_factory=list)

    def accepts(self, token: OcrToken) -> bool:
        x, y, w, h = self.box
        tx, ty, tw, th = token.bbox
        return abs((tx + tw / 2) - (x + w / 2)) <= max(w, tw) and abs(
            (ty + th / 2) - (y + h / 2)
        ) <= max(h, th)


def _track(pictures: Sequence[Picture]) -> list[_Slot]:
    slots: list[_Slot] = []
    for picture in pictures:
        for token in picture.tokens:
            match = PROGRESS.search(token.text)
            if match is None:
                continue
            value = float(match.group(1))
            slot = next((s for s in slots if s.accepts(token)), None)
            if slot is None:
                slot = _Slot(token.bbox)
                slots.append(slot)
            if not any(r[0] is picture for r in slot.readings):
                slot.readings.append((picture, token, value))
    return slots


def _counter(pictures: Sequence[Picture]) -> list[tuple[Picture, OcrToken, int]]:
    readings: list[tuple[Picture, OcrToken, int]] = []
    for picture in pictures:
        for token in picture.tokens:
            match = COUNTER_LABEL.search(token.text)
            if match:
                readings.append((picture, token, int(match.group(1))))
                break
    return readings


def progress_findings(view: PostView) -> list[Finding]:
    findings: list[Finding] = []
    for clip in view.post.clips:
        pictures = frame_pictures(clip)
        counter = _counter(pictures)
        frozen_counter = len(counter) >= 3 and len({value for _, _, value in counter}) == 1
        for slot in _track(pictures):
            values = [value for _, _, value in slot.readings]
            drops = sum(1 for a, b in pairwise(values) if b < a - 0.5)
            if len(values) < 3 or drops < 2 or max(values) >= 100:
                continue
            sequence = " → ".join(f"{v:g}%" for v in values)
            evidence: list[EvidenceAnchor] = [
                region(p, [t]) for p, t, _ in evenly(slot.readings, _MAX_FRAME_ANCHORS)
            ]
            if frozen_counter:
                evidence += [
                    region(counter[0][0], [counter[0][1]]),
                    region(counter[-1][0], [counter[-1][1]]),
                ]
            claim_text, claim_anchor = _claim(view, clip)
            if claim_anchor is not None:
                evidence.append(claim_anchor)
            counter_note = (
                f", while “{counter[0][1].text}” stays the same in every frame"
                if frozen_counter
                else ""
            )
            findings.append(
                make_finding(
                    engine=EngineId.SOCIAL,
                    detector=PROGRESS_DETECTOR,
                    title="Progress indicator moves back and forth without finishing",
                    claim_text=truncate(claim_text, 300),
                    impact=ImpactTier.SUPPORTING_DETAIL,
                    verdict=Verdict.UNVERIFIED_BOAST,
                    basis=Basis.PROBABILISTIC,
                    confidence=0.7 if frozen_counter else 0.65,
                    explanation=(
                        f"Across the sampled frames of {clip.name} a progress value reads "
                        f"{sequence}: it falls {drops} times and never reaches 100%{counter_note}. "
                        "Progress that moves without any task completing looks like a "
                        "decorative loop rather than a record of work. Flag for human review."
                    ),
                    evidence=evidence,
                    claim_anchors=[claim_anchor] if claim_anchor is not None else evidence[:1],
                    tags=[FindingTag.STUCK_ANIMATION],
                    trace={
                        "clip": clip.name,
                        "values": [*values],
                        "drops": drops,
                        "frozen_counter": frozen_counter,
                        "loops": loops(clip),
                    },
                    key=f"{clip.clip_id}|progress|{slot.box}",
                )
            )
    return findings
