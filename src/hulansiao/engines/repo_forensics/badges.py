"""README status badges whose value is written into the image URL.

A build, test or coverage badge reports the project's current state, and badge services compute
it from CI runs or coverage reports. A static badge (shields.io `/badge/<label>-<message>-<color>`
or `/static/v1?label=...&message=...`, badgen.net `/badge/<label>/<message>`) shows whatever
text its URL spells out, so it says "passing" or "100%" whatever the code or its CI does. That
is read from the URL alone, so the finding is DETERMINISTIC; whether the build passes is not
known, so the verdict is UNVERIFIED_BOAST. Only badges that read as a check and its result are
reported ("build: passing", "coverage: 100%"); static badges for facts that do not change with
the code (licence, language version, "PRs welcome", "works with: some tool") are left alone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final
from urllib.parse import parse_qs, unquote, urlsplit

from hulansiao.core.models import (
    Basis,
    EngineId,
    Finding,
    FindingTag,
    ImpactTier,
    Verdict,
)
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.repo_forensics.markdown import Badge
from hulansiao.engines.repo_forensics.snapshot import Snapshot
from hulansiao.engines.repo_forensics.tree import RepoFile

#: Static status badges reported per README.
CAP_BADGES: Final = 5
STATIC_BADGE_CONFIDENCE: Final = 0.9
#: Badge labels whose value a service computes from the code, its CI or its users.
_STATUS = re.compile(
    r"(?i:(?:(?:ci|unit|integration|e2e|test|code|branch|line)\s+)?(?:build|builds|ci|tests?|"
    r"testing|coverage|codecov|checks?|pipeline|quality|security|vulnerabilities|audit|lint|"
    r"linting|uptime|downloads?)(?:\s+status)?)"
)
#: Badge messages that report a result: passing, a grade, a percentage or a count.
_RESULT = re.compile(
    r"(?i:passing|passed|pass|success|successful|succeeded|ok|green|stable|healthy|clean|"
    r"secure|verified|none|0 vulnerabilities|no vulnerabilities|[a-f][+-]?|a-plus|"
    r"[0-9]{1,3}(?:\.[0-9]+)?\s?%|[0-9]+(?:\.[0-9]+)?[kmb]?\+?(?:/(?:day|week|month|year))?)"
)


@dataclass(frozen=True)
class StaticBadge:
    label: str
    message: str
    line: int
    url: str

    @property
    def shown(self) -> str:
        return f"{self.label}: {self.message}" if self.label else self.message


def static_badge(badge: Badge) -> StaticBadge | None:
    """The label and message a static badge URL spells out; None for computed badges."""
    parts = urlsplit(badge.image_url)
    host = (parts.hostname or "").lower()
    fields: list[str] = []
    if host == "img.shields.io" and parts.path.startswith("/badge/"):
        fields = _shields_fields(parts.path.removeprefix("/badge/"))
    elif host == "img.shields.io" and parts.path.startswith("/static/"):
        query = parse_qs(parts.query)
        fields = [query.get("label", [""])[0], query.get("message", [""])[0], ""]
    elif host == "badgen.net" and parts.path.startswith("/badge/"):
        fields = [unquote(f) for f in parts.path.removeprefix("/badge/").split("/")]
    if len(fields) < 2:
        return None
    label, message = (fields[0], fields[1]) if len(fields) >= 3 else (badge.alt, fields[0])
    label, message = " ".join(label.split()), " ".join(message.split())
    if not (_STATUS.fullmatch(label) and _RESULT.fullmatch(message)):
        return None
    return StaticBadge(label, message, badge.line, badge.image_url)


def _shields_fields(spec: str) -> list[str]:
    """shields.io static path: '-' separates label, message and colour; '--' is a dash,
    '__' an underscore and '_' a space."""
    spec = spec.rsplit(".", 1)[0] if spec.endswith((".svg", ".png", ".json")) else spec
    spec = spec.replace("--", "\x00").replace("__", "\x01").replace("_", " ")
    return [unquote(f.replace("\x00", "-").replace("\x01", "_")) for f in spec.split("-")]


def badge_findings(snap: Snapshot, readme: RepoFile, badges: tuple[Badge, ...]) -> list[Finding]:
    found = [s for b in badges if (s := static_badge(b)) is not None]
    return [_finding(snap, readme, badge) for badge in found[:CAP_BADGES]]


def _finding(snap: Snapshot, readme: RepoFile, badge: StaticBadge) -> Finding:
    anchor = snap.anchor(readme, badge.line)
    measured = any(ch.isdigit() for ch in badge.message)
    what = badge.label or "status"
    return make_finding(
        engine=EngineId.REPO,
        detector="repo.claims.badge",
        title=f'README shows a fixed "{badge.shown}" badge',
        claim_text=f'README badge: "{badge.shown}"',
        impact=ImpactTier.QUANTITATIVE_METRIC if measured else ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=Basis.DETERMINISTIC,
        confidence=STATIC_BADGE_CONFIDENCE,
        explanation=(
            f'As of {snap.as_of}, {readme.path}:{badge.line} shows a "{badge.shown}" badge. '
            f"Badge services compute {what} badges from CI runs or reports; this image is "
            f"static ({truncate(badge.url, 120)}), so it shows the same text whatever the code "
            "or its CI does. It is not evidence either way. Flag for human review."
        ),
        evidence=[anchor],
        claim_anchors=[anchor],
        tags=(FindingTag.SELF_INCRIMINATING_BADGE,),
        trace={"label": badge.label, "message": badge.message, "url": badge.url[:300]},
        key=f"{readme.path}:{badge.line}:{badge.url[:200]}",
    )
