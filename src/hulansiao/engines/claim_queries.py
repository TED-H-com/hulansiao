"""Bounded selection of visible source sentences for manual or opt-in fact checks.

Candidates do not affect scoring. No notes, hidden slides, OCR, linked papers or derived
context are eligible. This module must remain importable by the Pyodide checker.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

from hulansiao.core.models import (
    Basis,
    ClaimEntry,
    ClaimInventory,
    ClaimSource,
    ClaimStatus,
    Finding,
    SlideAnchor,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.numbers import normalize_width
from hulansiao.core.text import fold, split_sentences
from hulansiao.engines.base import AuditDocument, AuditMaterial, EngineResult

CHECK_CUES: Final = re.compile(
    r"政府|市府|縣府|政院|部會|衛福部|補助|補貼|津貼|發放|免費|政策|新制|規定|法案|禁止|罰款|"
    r"研究|證實|宣布|網傳|傳言|據傳|謠言|疫苗|"
    r"(?<![A-Za-z])(?:government|ministry|subsid\w*|grants?|free|policy|law|ban(?:s|ned)?|"
    r"study|research|announc\w*|viral|vaccines?)(?![A-Za-z])",
    re.IGNORECASE,
)
_CJK: Final = "㐀-䶿一-鿿豈-﫿"
#: Function words and time words removed before choosing search keywords.
_FUNCTION_WORDS: Final = """表示 指出 提到 強調 宣布 宣稱 透露 認為 今年 明年 去年 後年 今天
    今日 昨天 昨日 目前 未來 近日 日前 已經 可能 可望 有望 將會 沒有 以及 並且 而且 如果 因為
    所以 但是 不過 這個 那個 他們 我們 你們 的 了 在 是 將 於 為 對 從 把 被 也 都 就 還 再 又
    並 而 且 與 和 及 或 這 那 其 之 起 每 已 可 會 要 有 沒 不 很 更 最 只 讓 使 給 到 說 稱 向
    跟 同 以 所 因 若 如 但 卻 則 即 便 仍 才 約 近 逾 個 位 名"""
_FUNCTION: Final = re.compile("|".join(sorted(_FUNCTION_WORDS.split(), key=len, reverse=True)))
_LATIN_STOP_WORDS: Final = """the and for with from that this will would have has had are was
    were been being into over about after before said says more most than then also just they
    their its"""
_LATIN_STOP: Final = frozenset(_LATIN_STOP_WORDS.split())


def keywords(text: str, limit: int = 2) -> str:
    """Search terms for keyword search engines (WordPress, Blogger). Chinese has no spaces,
    so the claim is cut at function words: the first chunk (usually the subject) and the
    tail of the longest other chunk (usually the head noun) are kept."""
    norm = unicodedata.normalize("NFKC", text)
    chunks = [c for c in re.split(rf"[^{_CJK}]+", _FUNCTION.sub(" ", norm)) if len(c) >= 2]
    latin = [
        w for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]{2,}", norm) if w.lower() not in _LATIN_STOP
    ]
    if len("".join(chunks)) >= len("".join(latin)) and chunks:
        terms = [chunks[0][:5]]
        rest = sorted(chunks[1:], key=len, reverse=True)
        if rest:
            terms.append(rest[0][-4:])
        return " ".join(dict.fromkeys(terms[:limit]))
    capitalised = [w for w in latin if w[0].isupper()]
    ordered = [*capitalised, *sorted(latin, key=len, reverse=True)]
    return " ".join(list(dict.fromkeys(ordered))[:limit])


_SOURCE = re.compile(r"page-([1-9]\d*)|slide-([1-9]\d*)|abstract|body|post")
_MEASURE = re.compile(
    r"\d[\d,.]*\s*(?:[%％]|人|家|倍|萬|億|元|件|公[里尺]|噸|次|年|billion|million|users|people)"
    r"|成長|增長|下降|減少|提高|佔比|比例|市占|調查|統計|報告指出|首次|唯一|最大|第一"
    r"|\b(?:increased?|decreased?|declined?|grew|largest|only|first|survey|statistics)\b",
    re.IGNORECASE,
)
_PRIVATE = re.compile(
    r"@|://|(?:\d[ -]?){9}|(?:api[-_ ]?key|password|密碼)\s*[:=：]", re.IGNORECASE
)
# Long amounts are eligible only for local checks. Exclude them from all search queries.
_LOCAL_REVENUE = re.compile(
    r"((?:營收|營業收入)\s*(?:為|是|達|:)?\s*(?:新台幣|新臺幣|NT\$)?\s*)"
    r"[0-9]{9,15}(?=\s*(?:千|仟|萬|百萬|億)?元)",
    re.IGNORECASE,
)
_MAX_CHARS: Final = 200_000
_MAX_PER_SOURCE: Final = 2


@dataclass(frozen=True)
class Suggestion:
    document: str
    start: int
    text: str
    query: str
    page: int | None


def _page(doc: AuditDocument, offset: int) -> int | None:
    if doc.doc_id.startswith("page-"):
        return int(doc.doc_id[5:])
    if doc.page_starts:
        return bisect_right(doc.page_starts, offset) or None
    return None


def _local_quantity(plain: str, linked: frozenset[str]) -> bool:
    if plain.strip(" .。") in linked:
        return True
    return bool(
        re.search(r"\d", plain)
        and re.search(
            r"\b(?:mean|totals?|sum|averaging|combined|count|number|each|"
            r"per|had|held|has|were|was|built|made|produced|operated|"
            r"completed|delivered|shipped|employed|recorded|reported)\b",
            plain,
            re.IGNORECASE,
        )
    )


def _lines(text: str, joined: frozenset[str]) -> Iterator[tuple[int, str]]:
    """Keep up to three original PDF lines together only when anchored as one passage."""
    lines = iter(re.finditer(r"[^\n\r]+", text))
    for line in lines:
        stop = line.end()
        skip = 0
        if joined:
            limit = min(line.start() + 300, len(text))
            boundary = stop
            for extra in (1, 2):
                if boundary >= limit or text[boundary] != "\n":
                    break
                end = text.find("\n", boundary + 1, limit + 1)
                if end < 0:
                    end = len(text)
                if end > limit or end == boundary + 1:
                    break
                if text[line.start() : end].strip(" .。") in joined:
                    stop, skip = end, extra
                boundary = end
        for _ in range(skip):
            next(lines, None)
        yield line.start(), text[line.start() : stop]


def _ranked(
    material: AuditMaterial, *, for_search: bool, linked: frozenset[str] = frozenset()
) -> list[tuple[int, int, Suggestion]]:
    ranked: list[tuple[int, int, Suggestion]] = []
    seen: set[str] = set()
    joined = frozenset(quote for quote in linked if "\n" in quote)
    left = _MAX_CHARS
    for doc in material.documents:
        if left <= 0:
            break
        if (
            doc.hidden
            or not doc.quotable
            or not (_SOURCE.fullmatch(doc.doc_id) or (not for_search and doc.doc_id == "headline"))
        ):
            continue
        text = doc.text[:left]
        left -= len(text)
        allow_join = not for_search and doc.doc_id.startswith("page-")
        for offset, line in _lines(text, joined if allow_join else frozenset()):
            if offset + len(line) == len(text) < len(doc.text):
                break
            for sentence in split_sentences(line):
                raw = sentence.text
                if not (10 if for_search else 4) <= len(raw) <= 300:
                    continue
                normalized = unicodedata.normalize("NFKC", raw)
                if _PRIVATE.search(normalized) and (
                    for_search or _PRIVATE.search(_LOCAL_REVENUE.sub(r"\1", normalized))
                ):
                    continue
                plain = normalize_width(raw)
                if (
                    not for_search
                    and not re.search(r"\d", plain)
                    and (len(plain) < 10 or re.fullmatch(r"[A-Za-z -]{1,22}", plain))
                ):
                    continue
                rank = 2 * bool(CHECK_CUES.search(plain)) + bool(_MEASURE.search(plain))
                # Local decisions stay visible even if unsuitable for keyword searches.
                if not for_search and not rank:
                    rank = int(_local_quantity(plain, linked))
                if not rank and (
                    for_search
                    or not re.search(
                        r"\d[\d,.]*\s*(?:名|個|份|本|組|箱|臺|台|筆|戶|間|所|項|套|張|位|人次)"
                        r"|營收|銷量|金額|員工|平均|每件|合計|總計|revenue|sales|profit"
                        r"|total|average|\d+ of \d+",
                        plain,
                        re.IGNORECASE,
                    )
                ):
                    continue
                key = fold(plain)
                if for_search and key in seen:
                    continue
                seen.add(key)
                query = keywords(plain) if for_search else ""
                if for_search and not query:
                    continue
                start = offset + sentence.start
                item = Suggestion(doc.doc_id, start, raw, query, _page(doc, start))
                ranked.append((-rank, len(ranked), item))
    return ranked


def suggestions(material: AuditMaterial | None, limit: int = 8) -> list[Suggestion]:
    """External search stays opt-in, deduplicated and stricter than local inventory."""
    if not material or limit <= 0:
        return []
    ranked = _ranked(material, for_search=True)
    chosen: list[Suggestion] = []
    counts: dict[tuple[str, int | None], int] = {}
    for _, _, item in sorted(ranked, key=lambda x: (x[0], x[1])):
        source = (item.document, item.page)
        if counts.get(source, 0) >= _MAX_PER_SOURCE:
            continue
        counts[source] = counts.get(source, 0) + 1
        chosen.append(item)
        if len(chosen) == limit:
            break
    return chosen


def _matches(item: Suggestion, finding: Finding) -> bool:
    for anchor in finding.evidence:
        if isinstance(anchor, SlideAnchor):
            if item.document != f"slide-{anchor.slide_index}" or "/slides/" not in anchor.part:
                continue
        elif isinstance(anchor, TextSpanAnchor):
            if item.document != anchor.document and (
                not anchor.page or item.document != f"page-{anchor.page}"
            ):
                continue
            if item.page is not None and anchor.page is not None and item.page != anchor.page:
                continue
            if item.start >= anchor.end or anchor.start >= item.start + len(item.text):
                continue
        else:
            continue
        quote = anchor.quote.strip()
        if quote and (quote in item.text or item.text in quote):
            return True
    return False


def _status(items: list[Finding], sources: tuple[ClaimSource, ...]) -> ClaimStatus:
    if any(
        f.basis is not Basis.PROBABILISTIC
        and f.verdict
        in {
            Verdict.INTERNAL_CONTRADICTION,
            Verdict.CONTRADICTED_BY_SOURCE,
            Verdict.FABRICATED_OR_ANACHRONISM,
        }
        for f in items
    ):
        return "discrepancy"
    ratings = {
        ref.rating for ref in sources if ref.source.source in {"twse.monthly", "moi.population"}
    }
    if "differs" in ratings:
        return "source_difference"
    if any(f.verdict is not Verdict.VERIFIED for f in items):
        return "review"
    if ratings == {"agrees"}:
        return "source_match"
    if items and all(f.trace.get("operation") == "citation_label" for f in items):
        return "citation_match"
    if items and all(f.trace.get("operation") == "cross_page" for f in items):
        return "value_match"
    return "arithmetic_match" if items else "unresolved"


def local_statements(material: AuditMaterial | None) -> list[Suggestion]:
    """Bounded unhidden text eligible for a local join with public datasets."""
    if material is None:
        return []
    return [item for _, _, item in _ranked(material, for_search=False)[:256]]


def inventory(result: EngineResult, findings: tuple[Finding, ...]) -> ClaimInventory:
    """Local leads with exact source offsets. No extra lookups, no contribution to scoring."""
    material = result.material
    if material is None:
        return ClaimInventory()
    linked_quotes = frozenset(
        a.quote.strip(" .。")
        for check in (*findings, *result.verifications)
        for a in check.evidence
        if isinstance(a, SlideAnchor | TextSpanAnchor)
    )
    ranked = _ranked(material, for_search=False, linked=linked_quotes)
    maximum = 256
    entries = []
    # A finding can link multiple pages or carry two anchors on the same page.
    # Index each target once, retaining the report's order within each document.
    by_document: dict[str, list[Finding]] = {}
    for finding in (*findings, *result.verifications):
        targets: set[str] = set()
        for anchor in finding.evidence:
            if isinstance(anchor, SlideAnchor) and "/slides/" in anchor.part:
                targets.add(f"slide-{anchor.slide_index}")
            elif isinstance(anchor, TextSpanAnchor):
                targets.add(anchor.document)
                if anchor.page is not None:
                    targets.add(f"page-{anchor.page}")
        for target in targets:
            by_document.setdefault(target, []).append(finding)
    references: dict[str, list[ClaimSource]] = {}
    for ref in result.sources:
        references.setdefault(ref.document, []).append(ref)
    for _, _, item in ranked[:maximum]:
        linked = [f for f in by_document.get(item.document, ()) if _matches(item, f)]
        passage = TextSpanAnchor(
            document=item.document,
            start=item.start,
            end=item.start + len(item.text),
            quote=item.text,
            page=item.page,
        )
        sources = tuple(
            source
            for source in references.get(item.document, ())
            if passage.start <= source.start < passage.end
        )
        entries.append(
            ClaimEntry(
                passage=passage,
                status=_status(linked, sources),
                finding_ids=tuple(f.id for f in linked),
                sources=sources,
            )
        )
    visible = [
        doc
        for doc in material.documents
        if not doc.hidden
        and doc.quotable
        and (_SOURCE.fullmatch(doc.doc_id) or doc.doc_id == "headline")
    ]
    return ClaimInventory(
        entries=tuple(entries),
        pages_total=material.page_count,
        pages_readable=len(visible) if material.page_count is not None else None,
        truncated=len(ranked) > maximum or sum(len(doc.text) for doc in visible) > _MAX_CHARS,
    )
