"""social_guru engine: deterministic and registry checks on guru posts before any LLM call.

Inputs (see core.router): a post bundle (directory with post.json, or a .json file with a
"post" string), pasted text, a text file, a single image (OCR), a video or animated GIF
(frames), or a social media URL (browser capture, else the public link preview).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from hulansiao.core.ids import sha256_hex
from hulansiao.core.models import EngineId, Finding, ImageRegionAnchor, MediaItem
from hulansiao.core.router import LocatorKind, Target
from hulansiao.core.text import truncate
from hulansiao.engines.base import (
    AuditDocument,
    AuditMaterial,
    EngineContext,
    EngineResult,
    dedupe,
)
from hulansiao.engines.social_guru.animation import progress_findings, stuck_findings
from hulansiao.engines.social_guru.bundle import Post, load_local
from hulansiao.engines.social_guru.image_checks import badge_findings, box_stuffing_findings
from hulansiao.engines.social_guru.persona import persona_findings
from hulansiao.engines.social_guru.registry import Registry, load_registry
from hulansiao.engines.social_guru.registry_checks import (
    capability_findings,
    retired_tool_findings,
)
from hulansiao.engines.social_guru.remote import load_url
from hulansiao.engines.social_guru.rhetoric import (
    engagement_bait_findings,
    zero_artifact_findings,
)
from hulansiao.engines.social_guru.view import PostView

Detector = Callable[[PostView], list[Finding]]

DETECTORS: Final[tuple[tuple[str, Detector], ...]] = (
    ("retired tools", retired_tool_findings),
    ("tool capabilities", capability_findings),
    ("demo badges", badge_findings),
    ("persona", persona_findings),
    ("box-stuffing", box_stuffing_findings),
    ("stuck animation", stuck_findings),
    ("cosmetic progress", progress_findings),
    ("engagement bait", engagement_bait_findings),
    ("zero-artifact claims", zero_artifact_findings),
)


class SocialGuruEngine:
    engine_id = EngineId.SOCIAL

    def analyze(self, target: Target, ctx: EngineContext) -> EngineResult:
        ctx.step("social.load", f"loading {target.display_name}", 0.05)
        post = (
            load_url(target, ctx) if target.locator is LocatorKind.URL else load_local(target, ctx)
        )
        registry = load_registry()
        view = PostView(post, audit_date=ctx.clock.today(), registry=registry)
        findings: list[Finding] = []
        for position, (label, detector) in enumerate(DETECTORS, start=1):
            ctx.step(f"social.{label}", f"checking {label}", 0.2 + 0.75 * position / len(DETECTORS))
            findings.extend(detector(view))
        unique = dedupe(findings)
        media = report_media(post, unique)
        sha256 = post.sha256 or sha256_hex(post.text.encode("utf-8"))
        size = post.size if post.size is not None else len(post.text.encode("utf-8"))
        return EngineResult(
            title=title(post, target),
            findings=unique,
            media=media,
            notices=(inventory(post, registry), *post.notices, *view.notices),
            target_sha256=sha256,
            target_size=size,
            material=material(post, media),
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
        f"{post.source}: {_count(len(post.text), 'character')} of text",
        _count(len(post.captions), "caption"),
        f"{_count(len(post.stills), 'image')} ({with_ocr} read by OCR)",
    ]
    for clip in post.clips:
        read = sum(1 for frame in clip.frames if frame.tokens is not None)
        sampled = _count(len(clip.frames), "sampled frame")
        parts.append(f"{sampled} of {clip.name} ({read} read by OCR)")
    parts.append(
        f"AI tool registry as of {registry.as_of.isoformat()} ({len(registry.entries)} tools)"
    )
    return "Inspected " + ", ".join(parts) + "."


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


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
