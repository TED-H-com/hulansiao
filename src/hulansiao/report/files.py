"""Report files on disk: hulan-report.{html,json,md} and hulan-card.png, written atomically.

A directory that cannot be created or written (the name of an existing file, a read-only or
missing parent, a full disk) is an InputError naming the path and the reason, never a bare
OSError; a partly written file is removed.
"""

from __future__ import annotations

import contextlib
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
    """Write the requested report files; share-card notices are appended to `notices`.

    Raises InputError when `out` cannot be created or a file in it cannot be written.
    """
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _unwritable(f"cannot create the report directory {out}", exc) from exc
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
        try:
            tmp.write_bytes(data)
            tmp.replace(path)
        except OSError as exc:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
            raise _unwritable(f"cannot write {path}", exc) from exc
        written.append(path)
    return written


def _unwritable(what: str, exc: OSError) -> InputError:
    reason = exc.strerror or str(exc)
    return InputError(
        f"{what}: {reason[:1].lower()}{reason[1:]}",
        hint="Name a directory you can write to; it is created when it does not exist.",
    )
