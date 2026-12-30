"""Report files on disk: hulan-report.{html,json,md} and hulan-card.png, written atomically."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from hulansiao.core.errors import InputError
from hulansiao.core.models import AuditReport
from hulansiao.report.card import Layout, render_card
from hulansiao.report.html import render_html
from hulansiao.report.markdown import render_markdown

FORMATS: Final = ("html", "json", "md", "png")
REPORT_NAMES: Final = {
    "html": "hulan-report.html",
    "json": "hulan-report.json",
    "md": "hulan-report.md",
    "png": "hulan-card.png",
}


def parse_formats(value: str | Iterable[str]) -> list[str]:
    """Validate formats given as 'html,json' or ['html', 'json']; drops duplicates."""
    items = value.split(",") if isinstance(value, str) else list(value)
    formats = [item.strip().lower() for item in items if item.strip()]
    unknown = sorted(set(formats) - set(FORMATS))
    if unknown or not formats:
        raise InputError(
            f"unknown format {', '.join(unknown) or '(none)'}",
            hint=f"Choose from {', '.join(FORMATS)}.",
        )
    return list(dict.fromkeys(formats))


def write_reports(
    report: AuditReport,
    out: Path,
    formats: Iterable[str],
    *,
    layout: Layout = "landscape",
    notices: list[str] | None = None,
) -> list[Path]:
    """Write the requested report files; share-card notices are appended to `notices`."""
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for fmt in formats:
        if fmt == "html":
            data = render_html(report).encode("utf-8")
        elif fmt == "json":
            data = report.model_dump_json(indent=2).encode("utf-8")
        elif fmt == "png":
            card = render_card(report, layout=layout)
            data = card.png
            if notices is not None:
                notices.extend(card.notices)
        else:
            data = render_markdown(report).encode("utf-8")
        path = out / REPORT_NAMES[fmt]
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        written.append(path)
    return written
