"""Persona mismatch: different people named as the same officer (chairman, CEO ...).

Names are read next to an officer title in the post text, captions, alt texts and OCR text.
A first-person title ("我是...董事長", "as CEO") is bound to the author field. Names are only
compared within one script (Han with Han, Latin with Latin): a romanised name is not proof of
a different person.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import islice
from typing import Final

from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    Verdict,
)
from hulansiao.core.ports import OcrToken
from hulansiao.engines.base import make_finding
from hulansiao.engines.social_guru.image_checks import gap
from hulansiao.engines.social_guru.lexicon import (
    FIRST_PERSON_ROLE,
    HAN_NAME,
    LATIN_NAME,
    LATIN_NOT_NAMES,
    NAME_STOP_CHARS,
    NOT_CURRENT_OFFICER,
    OFFICER_ROLE_LABELS,
    OFFICER_ROLES,
)
from hulansiao.engines.social_guru.view import Picture, PostView, TextDoc, region

PERSONA_DETECTOR: Final = "social.persona_mismatch"
_ROLE_PATTERNS: Final = {role: re.compile(pattern) for role, pattern in OFFICER_ROLES.items()}
_FIRST_PERSON_BEFORE: Final = re.compile(rf"(?:{FIRST_PERSON_ROLE.pattern})$")
_SEPARATORS: Final = re.compile(r"[\s:：,，、|｜/]*")
_SAME_LATIN_NAME: Final = 80
_MAX_ROLE_HOLDERS: Final = 128
_MAX_LATIN_NAME_CHARS: Final = 128


@dataclass(frozen=True)
class RoleHolder:
    role: str
    name: str
    script: str
    source: str
    anchor: EvidenceAnchor
    inferred: bool


def clean_name(candidate: str, script: str) -> str | None:
    """Trim a greedy Han match at a following word; reject Latin words that are not names."""
    if script == "han":
        name = candidate
        while len(name) > 2 and name[-1] in NAME_STOP_CHARS:
            name = name[:-1]
        return name if len(name) >= 2 else None
    if len(candidate) > _MAX_LATIN_NAME_CHARS:
        return None
    first = candidate.split(" ", maxsplit=1)[0].split("-", maxsplit=1)[0].lower()
    return None if first in LATIN_NOT_NAMES else candidate


def _name_at(text: str, position: int) -> tuple[str, str, int, int] | None:
    """A name starting at `position` (after separators): (name, script, start, end)."""
    start = _SEPARATORS.match(text, position)
    begin = start.end() if start else position
    for script, pattern in (("han", HAN_NAME), ("latin", LATIN_NAME)):
        match = pattern.match(text, begin)
        if match:
            name = clean_name(match.group(0), script)
            if name:
                return name, script, begin, begin + len(name)
    return None


def _name_before(text: str, position: int) -> tuple[str, str, int, int] | None:
    """A name ending right before `position` (optionally followed by a comma or space)."""
    window_start = max(0, position - 24)
    window = text[window_start:position].rstrip(" ,，、")
    for script, pattern in (("han", HAN_NAME), ("latin", LATIN_NAME)):
        for match in pattern.finditer(window):
            if match.end() != len(window):
                continue
            name = clean_name(match.group(0), script)
            if name and name == match.group(0):
                start = window_start + match.start()
                return name, script, start, start + len(name)
    return None


def _author_names(author: str) -> list[tuple[str, str]]:
    names: list[tuple[str, str]] = []
    han = HAN_NAME.search(author)
    if han and (name := clean_name(han.group(0), "han")):
        names.append((name, "han"))
    for match in LATIN_NAME.finditer(author):
        if name := clean_name(match.group(0), "latin"):
            names.append((name, "latin"))
            break
    return names


def _text_holders(view: PostView, doc: TextDoc) -> Iterator[RoleHolder]:
    text = doc.text
    for role, pattern in _ROLE_PATTERNS.items():
        for match in pattern.finditer(text):
            if NOT_CURRENT_OFFICER.search(text[max(0, match.start() - 8) : match.start()]):
                continue
            found = _name_at(text, match.end()) or _name_before(text, match.start())
            if found is not None:
                name, script, start, end = found
                span = view.span(doc, min(start, match.start()), max(end, match.end()))
                yield RoleHolder(role, name, script, doc.name, span, inferred=False)
                continue
            first_person = _FIRST_PERSON_BEFORE.search(
                text[max(0, match.start() - 40) : match.start()]
            )
            if first_person is None:
                continue
            start = match.start() - (len(first_person.group(0)))
            span = view.span(doc, start, match.end())
            for name, script in _author_names(view.post.author):
                yield RoleHolder(role, name, script, f"{doc.name} (author)", span, inferred=True)


def _image_holders(picture: Picture) -> Iterator[RoleHolder]:
    for token in picture.tokens:
        for role, pattern in _ROLE_PATTERNS.items():
            match = pattern.search(token.text)
            if match is None or NOT_CURRENT_OFFICER.search(token.text[: match.start()]):
                continue
            found = _name_at(token.text, match.end()) or _name_before(token.text, match.start())
            source = f"image {picture.name}"
            if found is not None:
                name, script, _, _ = found
                yield RoleHolder(role, name, script, source, region(picture, [token]), False)
                continue
            neighbour = _name_neighbour(picture, token)
            if neighbour is not None:
                other, name, script = neighbour
                anchor = region(picture, [token, other])
                yield RoleHolder(role, name, script, source, anchor, inferred=False)


def _name_neighbour(picture: Picture, token: OcrToken) -> tuple[OcrToken, str, str] | None:
    """A token holding just a name, right of or below a title token (nameplates, captions)."""
    x, y, w, h = token.bbox
    best: tuple[float, OcrToken, str, str] | None = None
    for other in picture.tokens:
        if other is token:
            continue
        text = other.text.strip()
        found = _name_at(text, 0)
        if found is None or found[3] != len(text):
            continue
        ox, oy, ow, oh = other.bbox
        right = ox >= x + w - 2 and abs((oy + oh / 2) - (y + h / 2)) <= max(h, oh) * 0.6
        below = oy >= y + h - 2 and abs((ox + ow / 2) - (x + w / 2)) <= max(w, ow)
        distance = gap(token.bbox, other.bbox)
        close = (right or below) and distance <= 2 * max(h, oh)
        if close and (best is None or distance < best[0]):
            best = (distance, other, found[0], found[1])
    return (best[1], best[2], best[3]) if best is not None else None


def _iter_holders(view: PostView) -> Iterator[RoleHolder]:
    for doc in view.docs:
        yield from _text_holders(view, doc)
    for picture in view.pictures:
        yield from _image_holders(picture)


def role_holders(view: PostView) -> list[RoleHolder]:
    # Bound the pairwise clustering work on large posts or OCR transcripts.
    holders = list(islice(_iter_holders(view), _MAX_ROLE_HOLDERS + 1))
    if len(holders) > _MAX_ROLE_HOLDERS:
        holders.pop()
        view.notices += (f"Only the first {_MAX_ROLE_HOLDERS} officer mentions were compared.",)
    return holders


def same_person(a: RoleHolder, b: RoleHolder) -> bool:
    if a.script == "han":
        return a.name in b.name or b.name in a.name
    # Token-sort ratio is twice the longest common subsequence length divided
    # by the combined length. Track increases in each LCS row as a bitset so
    # the browser and native engine use the same threshold without RapidFuzz.
    left = " ".join(sorted(a.name.lower().split()))
    right = " ".join(sorted(b.name.lower().split()))
    if left == right:
        return True
    masks: dict[str, int] = {}
    for index, char in enumerate(left):
        masks[char] = masks.get(char, 0) | (1 << index)
    row = 0
    for char in right:
        matches = row | masks.get(char, 0)
        row = matches & ~(matches - ((row << 1) | 1))
    return 200 * row.bit_count() >= _SAME_LATIN_NAME * (len(left) + len(right))


def _clusters(holders: Sequence[RoleHolder]) -> list[list[RoleHolder]]:
    clusters: list[list[RoleHolder]] = []
    for holder in holders:
        for cluster in clusters:
            if any(same_person(holder, member) for member in cluster):
                cluster.append(holder)
                break
        else:
            clusters.append([holder])
    return clusters


def persona_findings(view: PostView) -> list[Finding]:
    holders = role_holders(view)
    findings: list[Finding] = []
    for role in OFFICER_ROLES:
        for script in ("han", "latin"):
            group = [h for h in holders if h.role == role and h.script == script]
            clusters = _clusters(group)
            if len(clusters) >= 2:
                findings.append(_finding(role, clusters))
    return findings


def _finding(role: str, clusters: list[list[RoleHolder]]) -> Finding:
    label = OFFICER_ROLE_LABELS[role]
    people = [f"“{c[0].name}” ({', '.join(dict.fromkeys(h.source for h in c))})" for c in clusters]
    inferred = any(all(h.inferred for h in cluster) for cluster in clusters)
    evidence = [holder.anchor for cluster in clusters for holder in cluster[:2]]
    names = sorted(c[0].name for c in clusters)
    return make_finding(
        engine=EngineId.SOCIAL,
        detector=PERSONA_DETECTOR,
        title=f"Different people named as {label}",
        claim_text=f"{label}: " + " / ".join(c[0].name for c in clusters),
        impact=ImpactTier.SUPPORTING_DETAIL,
        verdict=Verdict.INTERNAL_CONTRADICTION,
        basis=Basis.PROBABILISTIC if inferred else Basis.DETERMINISTIC,
        confidence=0.8 if inferred else 0.85,
        explanation=(
            f"The post and its media name different people as {label}: {' and '.join(people)}. "
            "If they refer to the same company, the post contradicts its own images. "
            + (
                "One name comes from the author field because the post speaks in the first person. "
                if inferred
                else ""
            )
            + "Flag for human review."
        ),
        evidence=evidence,
        claim_anchors=evidence[:2],
        tags=[FindingTag.PERSONA_MISMATCH],
        trace={"role": role, "names": [*names], "inferred": inferred},
        key=f"{role}|{'|'.join(names)}",
    )
