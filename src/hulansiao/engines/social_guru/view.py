"""Shared, read-only analysis state for one post: texts, sentences, dates and anchors."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final
from urllib.parse import urlsplit

from hulansiao.core.models import ImageRegionAnchor, TextSpanAnchor
from hulansiao.core.ports import OcrToken
from hulansiao.core.router import SOCIAL_HOSTS
from hulansiao.core.text import Sentence, split_sentences
from hulansiao.engines.social_guru.bundle import Post
from hulansiao.engines.social_guru.lexicon import ARTIFACT_CUE, URL, WORKFORCE_CLAIM
from hulansiao.engines.social_guru.registry import Registry, ToolMatcher

#: Link shorteners and lead forms lead to a sign-up, not to the work itself.
FUNNEL_HOSTS: Final = frozenset(
    {
        "bit.ly",
        "lin.ee",
        "line.me",
        "reurl.cc",
        "lihi.cc",
        "lihi1.com",
        "linktr.ee",
        "t.me",
        "forms.gle",
        "tinyurl.com",
    }
)


@dataclass(frozen=True)
class TextDoc:
    """One text the post consists of; `name` is the TextSpanAnchor document."""

    name: str
    text: str


@dataclass(frozen=True)
class Picture:
    """OCR tokens of a still image or of one animation frame, in original pixels."""

    image_id: str
    name: str
    width: int
    height: int
    tokens: tuple[OcrToken, ...]
    frame_time_s: float | None = None


@dataclass(frozen=True)
class TextHit:
    doc: TextDoc
    sentence: Sentence
    start: int
    end: int


class PostView:
    """Everything the detectors share about one post, computed once."""

    def __init__(self, post: Post, *, audit_date: date, registry: Registry) -> None:
        self.post = post
        self.audit_date = audit_date
        self.registry = registry
        self.matcher = ToolMatcher(registry)
        docs = [TextDoc("post", post.text)] if post.text.strip() else []
        docs += [TextDoc(f"caption {i}", text) for i, text in enumerate(post.captions, start=1)]
        docs += [TextDoc(f"alt text of {s.name}", s.alt) for s in post.stills if s.alt]
        docs += [TextDoc(f"caption of {s.name}", s.caption) for s in post.stills if s.caption]
        docs += [TextDoc(f"caption of {c.name}", c.caption) for c in post.clips if c.caption]
        self.docs: tuple[TextDoc, ...] = tuple(docs)
        self._sentences = {doc.name: split_sentences(doc.text) for doc in self.docs}
        self.claim_day, self.dated, self.notices = _claim_day(post, audit_date)
        self.workforce: tuple[TextHit, ...] = tuple(self.find(WORKFORCE_CLAIM))
        self._workforce_sentences = {(hit.doc, hit.sentence) for hit in self.workforce}
        self.artifacts: tuple[str, ...] = _artifacts(post, self.docs)
        self.pictures: tuple[Picture, ...] = tuple(
            Picture(s.image_id, s.name, s.width, s.height, s.tokens)
            for s in post.stills
            if s.tokens
        )

    def sentences(self, doc: TextDoc) -> list[Sentence]:
        return self._sentences[doc.name]

    def find(self, pattern: re.Pattern[str]) -> Iterator[TextHit]:
        """Every match of `pattern` in every text, with its sentence."""
        for doc in self.docs:
            for sentence in self.sentences(doc):
                for match in pattern.finditer(sentence.text):
                    yield TextHit(
                        doc,
                        sentence,
                        sentence.start + match.start(),
                        sentence.start + match.end(),
                    )

    def is_headline(self, doc: TextDoc, sentence: Sentence) -> bool:
        """The post's opening sentence, or a sentence that states the AI-workforce claim."""
        sentences = self.sentences(doc)
        if doc.name == "post" and sentences and sentences[0] == sentence:
            return True
        return (doc, sentence) in self._workforce_sentences

    @staticmethod
    def span(doc: TextDoc, start: int, end: int) -> TextSpanAnchor:
        return TextSpanAnchor(document=doc.name, start=start, end=end, quote=doc.text[start:end])

    @staticmethod
    def sentence_span(doc: TextDoc, sentence: Sentence) -> TextSpanAnchor:
        return TextSpanAnchor(
            document=doc.name, start=sentence.start, end=sentence.end, quote=sentence.text
        )


def region(picture: Picture, tokens: Sequence[OcrToken]) -> ImageRegionAnchor:
    """The union box of `tokens`, clipped to the picture."""
    x0 = max(0, min(t.bbox[0] for t in tokens))
    y0 = max(0, min(t.bbox[1] for t in tokens))
    x1 = min(picture.width, max(t.bbox[0] + t.bbox[2] for t in tokens))
    y1 = min(picture.height, max(t.bbox[1] + t.bbox[3] for t in tokens))
    return ImageRegionAnchor(
        image_id=picture.image_id,
        bbox=(x0, y0, max(1, x1 - x0), max(1, y1 - y0)),
        quote=" ".join(t.text for t in tokens),
        frame_time_s=picture.frame_time_s,
    )


def _claim_day(post: Post, audit_date: date) -> tuple[date, bool, tuple[str, ...]]:
    if post.posted_on is None:
        return (
            audit_date,
            False,
            (
                (
                    "The post carries no publication date; dated tool facts were compared with the "
                    f"audit date {audit_date.isoformat()}."
                ),
            ),
        )
    if post.posted_on > audit_date:
        return (
            audit_date,
            False,
            (
                (
                    f"The post date {post.posted_on.isoformat()} is later than the audit date "
                    f"{audit_date.isoformat()}; the audit date was used."
                ),
            ),
        )
    return post.posted_on, True, ()


def _artifacts(post: Post, docs: Sequence[TextDoc]) -> tuple[str, ...]:
    """Links or references a reader could open to check the work (repo, demo, invoice...)."""
    found = [link for link in post.links if _is_work_link(link)]
    for doc in docs:
        found += [m.group(0) for m in URL.finditer(doc.text) if _is_work_link(m.group(0))]
        found += [m.group(0) for m in ARTIFACT_CUE.finditer(doc.text)]
    return tuple(dict.fromkeys(found))


def _is_work_link(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        # OCR and copied text can contain incomplete IPv6 addresses or invalid hosts.
        return False
    if not host or host in FUNNEL_HOSTS:
        return False
    return not (host in SOCIAL_HOSTS or any(host.endswith("." + h) for h in SOCIAL_HOSTS))
