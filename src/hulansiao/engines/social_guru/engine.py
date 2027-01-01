"""social_guru engine: deterministic and registry checks on guru posts before any LLM call.

Inputs (see core.router): a post bundle (directory with post.json, or a .json file with a
"post" string), pasted text, a text file, a single image (OCR), a video or animated GIF
(frames), or a social media URL (browser capture, else the public link preview).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from functools import partial
from typing import Final

from hulansiao.core.ids import sha256_hex
from hulansiao.core.models import (
    EngineId,
    Finding,
    ImageRegionAnchor,
    MediaItem,
    StageRecord,
    StageStatus,
    Verdict,
)
from hulansiao.core.router import LocatorKind, Target
from hulansiao.core.text import counted, truncate
from hulansiao.engines.base import (
    AuditDocument,
    AuditMaterial,
    EngineContext,
    EngineResult,
    dedupe,
)
from hulansiao.engines.equations import DECK_EQUATION_LIMIT
from hulansiao.engines.pptx_forensics.arithmetic import arithmetic_findings
from hulansiao.engines.pptx_forensics.change import change_findings
from hulansiao.engines.proportions import ProportionSource, proportion_findings
from hulansiao.engines.social_guru.animation import (
    PROGRESS_DETECTOR,
    STUCK_DETECTOR,
    progress_findings,
    stuck_findings,
)
from hulansiao.engines.social_guru.bundle import Post, load_document, load_local
from hulansiao.engines.social_guru.consistency import post_conflicts
from hulansiao.engines.social_guru.image_checks import (
    BADGE_DETECTOR,
    BOX_DETECTOR,
    badge_findings,
    box_stuffing_findings,
)
from hulansiao.engines.social_guru.persona import PERSONA_DETECTOR, persona_findings
from hulansiao.engines.social_guru.registry import Registry, load_registry
from hulansiao.engines.social_guru.registry_checks import (
    CAPABILITY_DETECTOR,
    RETIRED_DETECTOR,
    capability_findings,
    retired_tool_findings,
)
from hulansiao.engines.social_guru.remote import load_url
from hulansiao.engines.social_guru.rhetoric import (
    BAIT_DETECTOR,
    ZERO_ARTIFACT_DETECTOR,
    engagement_bait_findings,
    zero_artifact_findings,
)
from hulansiao.engines.social_guru.view import PostView

Detector = Callable[[PostView], list[Finding]]


def _sources(view: PostView) -> Iterator[ProportionSource]:
    # Only submitted text and captions. Raw image OCR needs visual confirmation.
    for doc in view.docs:
        yield ProportionSource(doc.text, partial(view.span, doc))


def _proportions(view: PostView) -> list[Finding]:
    return proportion_findings(EngineId.SOCIAL, _sources(view), include_verified=True)


def _arithmetic(view: PostView) -> list[Finding]:
    # Parenthesized shares are handled exclusively by the proportion detector.
    return arithmetic_findings(_sources(view), engine=EngineId.SOCIAL)


def _changes(view: PostView) -> list[Finding]:
    return change_findings(_sources(view), engine=EngineId.SOCIAL, include_verified=True)


DETECTORS: Final[tuple[tuple[str, str, Detector], ...]] = (
    ("social.internal_contradiction", "metric consistency", post_conflicts),
    ("social.proportion", "proportion", _proportions),
    ("social.arithmetic", "arithmetic", _arithmetic),
    ("social.change", "changes", _changes),
    (RETIRED_DETECTOR, "retired tools", retired_tool_findings),
    (CAPABILITY_DETECTOR, "tool capabilities", capability_findings),
    (BADGE_DETECTOR, "demo badges", badge_findings),
    (PERSONA_DETECTOR, "persona", persona_findings),
    (BOX_DETECTOR, "box-stuffing", box_stuffing_findings),
    (STUCK_DETECTOR, "stuck animation", stuck_findings),
    (PROGRESS_DETECTOR, "cosmetic progress", progress_findings),
    (BAIT_DETECTOR, "engagement bait", engagement_bait_findings),
    (ZERO_ARTIFACT_DETECTOR, "zero-artifact claims", zero_artifact_findings),
)


def _skip_reason(stage: str, view: PostView) -> str | None:
    """Check the same input channels used by each detector, including OCR sidecars."""
    if stage in (STUCK_DETECTOR, PROGRESS_DETECTOR):
        if not view.post.clips:
            return "No sampled animation or video."
        readable = max(sum(bool(f.tokens) for f in clip.frames) for clip in view.post.clips)
        if not readable:
            return "No readable frame text. Supply frame OCR or enable OCR."
        if stage == PROGRESS_DETECTOR and readable < 3:
            return "Progress tracking needs OCR text on at least three frames of one clip."
        return None
    if stage == BADGE_DETECTOR:
        if not view.post.stills:
            return "No still images."
        if not view.pictures:
            return "No readable image text. Supply an OCR sidecar or enable OCR."
        return None
    if any(doc.text.strip() for doc in view.docs):
        return None
    if stage in (PERSONA_DETECTOR, BOX_DETECTOR):
        return None if view.pictures else "No post text, captions, alt text or still-image OCR."
    return "No post text, captions or alt text."


class SocialGuruEngine:
    engine_id = EngineId.SOCIAL

    def analyze(
        self, target: Target, ctx: EngineContext, *, data: bytes | None = None
    ) -> EngineResult:
        """Run the same checks on routed sources and in-memory document uploads."""
        ctx.step("social.load", f"loading {target.display_name}", 0.05)
        if data is not None:
            post = load_document(data, target.display_name, ctx)
        elif target.locator is LocatorKind.URL:
            post = load_url(target, ctx)
        else:
            post = load_local(target, ctx)
        result = self._analyze_post(post, target, ctx)
        return post.office.annotate(result) if post.office else result

    def _analyze_post(self, post: Post, target: Target, ctx: EngineContext) -> EngineResult:
        """Check a loaded, bounded post, including in-memory browser transcripts."""
        registry = load_registry()
        view = PostView(post, audit_date=ctx.clock.today(), registry=registry)
        findings: list[Finding] = []
        verifications: list[Finding] = []
        records: list[StageRecord] = []
        for position, (stage, label, detector) in enumerate(DETECTORS, start=1):
            reason = _skip_reason(stage, view)
            action = "skipping" if reason else "checking"
            ctx.step(f"social.{label}", f"{action} {label}", 0.2 + 0.75 * position / len(DETECTORS))
            if reason:
                records.append(StageRecord(name=stage, status=StageStatus.SKIPPED, detail=reason))
                continue
            tick = time.perf_counter()
            found = dedupe(detector(view))
            checks = [f for f in found if f.verdict is Verdict.VERIFIED]
            verifications.extend(checks)
            findings.extend(f for f in found if f.verdict is not Verdict.VERIFIED)
            detail = counted(len(found) - len(checks), "finding")
            if checks:
                detail += f", {counted(len(checks), 'check')} matched"
            if (
                detector in (_arithmetic, _proportions, _changes)
                and len(found) == DECK_EQUATION_LIMIT
            ):
                view.notices += (f"{stage} reached the limit of {len(found)} distinct checks.",)
            records.append(
                StageRecord(
                    name=stage,
                    status=StageStatus.RAN,
                    detail=detail,
                    duration_ms=round((time.perf_counter() - tick) * 1000, 2),
                )
            )
        unique = dedupe(findings)
        media = report_media(post, unique)
        sha256 = post.sha256 or sha256_hex(post.text.encode("utf-8"))
        size = post.size if post.size is not None else len(post.text.encode("utf-8"))
        return EngineResult(
            title=title(post, target),
            findings=unique,
            verifications=dedupe(verifications),
            media=media,
            notices=(inventory(post, registry), *post.notices, *view.notices),
            stages=tuple(records),
            target_sha256=sha256,
            target_size=size,
            material=material(post, media),
            review_skip_reason=post.review_skip_reason,
        )


def title(post: Post, target: Target) -> str:
    for line in post.text.splitlines():
        if line.strip():
            return truncate(line.strip(), 80)
    return target.display_name


def report_media(post: Post, findings: tuple[Finding, ...]) -> tuple[MediaItem, ...]:
    """Every still, plus the animation frames that some finding points at."""
    referenced = {
        anchor.image_id
        for finding in findings
        for anchor in finding.evidence
        if isinstance(anchor, ImageRegionAnchor)
    }
    frames = [
        frame.media for clip in post.clips for frame in clip.frames if frame.image_id in referenced
    ]
    return (*(still.media for still in post.stills), *frames)


def inventory(post: Post, registry: Registry) -> str:
    with_ocr = sum(1 for still in post.stills if still.tokens is not None)
    parts = [
        f"{post.source}: {counted(len(post.text), 'character')} of text",
        counted(len(post.captions), "caption"),
        f"{counted(len(post.stills), 'image')} ({with_ocr} read by OCR)",
    ]
    for clip in post.clips:
        read = sum(1 for frame in clip.frames if frame.tokens is not None)
        sampled = counted(len(clip.frames), "sampled frame")
        parts.append(f"{sampled} of {clip.name} ({read} read by OCR)")
    parts.append(
        f"AI tool registry as of {registry.as_of.isoformat()} ({len(registry.entries)} tools)"
    )
    return "Inspected " + ", ".join(parts) + "."


def material(post: Post, media: tuple[MediaItem, ...]) -> AuditMaterial:
    documents: list[AuditDocument] = []
    if post.text.strip():
        documents.append(AuditDocument("post", "Post text", post.text))
    documents += [
        AuditDocument(f"caption-{i}", f"Caption {i}", text)
        for i, text in enumerate(post.captions, start=1)
    ]
    for still in post.stills:
        if still.alt:
            documents.append(
                AuditDocument(f"alt-{still.image_id}", f"Alt text of {still.name}", still.alt)
            )
        if still.caption:
            documents.append(
                AuditDocument(
                    f"caption-{still.image_id}", f"Caption of {still.name}", still.caption
                )
            )
        if still.tokens:
            text = "\n".join(token.text for token in still.tokens)
            documents.append(AuditDocument(f"ocr-{still.image_id}", f"Text in {still.name}", text))
    for clip in post.clips:
        if clip.caption:
            documents.append(
                AuditDocument(f"caption-{clip.clip_id}", f"Caption of {clip.name}", clip.caption)
            )
        lines = [
            f"[{frame.time_s:.1f}s] " + " | ".join(token.text for token in frame.tokens)
            for frame in clip.frames
            if frame.tokens
        ]
        if lines:
            documents.append(
                AuditDocument(
                    f"ocr-{clip.clip_id}", f"Text in frames of {clip.name}", "\n".join(lines)
                )
            )
    return AuditMaterial(
        persona="social_guru_skeptic",
        documents=tuple(documents),
        media=tuple(m for m in media if m.id.startswith("image-")),
        focus=(
            "Claims about AI employees and autonomous tools, tool capabilities and dates, "
            "figures shown on dashboards, and who the post says runs the company."
        ),
    )
