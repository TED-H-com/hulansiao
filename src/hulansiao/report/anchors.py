"""One-line, human-readable location for every evidence anchor type."""

from __future__ import annotations

from hulansiao.core.models import (
    EvidenceAnchor,
    ExternalSourceAnchor,
    FileLinesAnchor,
    ImageRegionAnchor,
    RegistryAnchor,
    SlideAnchor,
    TableCellAnchor,
    TextSpanAnchor,
)


def describe(anchor: EvidenceAnchor) -> str:
    match anchor:
        case SlideAnchor():
            where = "notes" if "notesSlide" in anchor.part else "slide"
            printed = f" (printed “{anchor.printed_number}”)" if anchor.printed_number else ""
            return f"Slide {anchor.slide_index}{printed} · {where} · {anchor.part}"
        case FileLinesAnchor():
            span = (
                f"{anchor.line_start}"
                if anchor.line_start == anchor.line_end
                else f"{anchor.line_start}-{anchor.line_end}"
            )
            commit = f" @ {anchor.commit[:10]}" if anchor.commit else ""
            return f"{anchor.path}:{span}{commit}"
        case ImageRegionAnchor():
            x, y, w, h = anchor.bbox
            at = f" at {anchor.frame_time_s:.1f}s" if anchor.frame_time_s is not None else ""
            return f"Image {anchor.image_id}{at}, region x={x} y={y} w={w} h={h}"
        case TextSpanAnchor():
            page = f", page {anchor.page}" if anchor.page is not None else ""
            return f"{anchor.document}{page}, characters {anchor.start}-{anchor.end}"
        case ExternalSourceAnchor():
            status = f" (HTTP {anchor.status})" if anchor.status is not None else ""
            when = f", retrieved {anchor.retrieved_at:%Y-%m-%d}" if anchor.retrieved_at else ""
            return f"{anchor.source}: {anchor.url}{status}{when}"
        case RegistryAnchor():
            return (
                f"AI tool registry {anchor.entry_id}.{anchor.field} "
                f"(as of {anchor.as_of.isoformat()}; source {anchor.source_url})"
            )
        case TableCellAnchor():
            slide = f"slide {anchor.slide_index}, " if anchor.slide_index else ""
            return f"{slide}{anchor.part} {anchor.sheet}!{anchor.cell} = {anchor.value}"


def short_citation(anchor: EvidenceAnchor) -> str:
    """A compact citation for tight spaces such as the share card ("slide 7", "app.py:3-9")."""
    match anchor:
        case SlideAnchor():
            where = "notes" if "notesSlide" in anchor.part else "slide"
            printed = f" (p. {anchor.printed_number})" if anchor.printed_number else ""
            return f"{where} {anchor.slide_index}{printed}"
        case FileLinesAnchor():
            if anchor.line_start == anchor.line_end:
                return f"{anchor.path}:{anchor.line_start}"
            return f"{anchor.path}:{anchor.line_start}-{anchor.line_end}"
        case ImageRegionAnchor():
            at = f" @ {anchor.frame_time_s:.1f}s" if anchor.frame_time_s is not None else ""
            return f"image {anchor.image_id}{at}"
        case TextSpanAnchor():
            page = f" p. {anchor.page}" if anchor.page is not None else ""
            return f"{anchor.document}{page}"
        case ExternalSourceAnchor():
            return anchor.source
        case RegistryAnchor():
            return f"registry {anchor.entry_id}.{anchor.field}"
        case TableCellAnchor():
            return f"{anchor.sheet}!{anchor.cell}"


def quote_of(anchor: EvidenceAnchor) -> str:
    match anchor:
        case TableCellAnchor():
            return anchor.value
        case _:
            return anchor.quote or ""
