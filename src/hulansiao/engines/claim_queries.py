"""Bounded selection of visible source sentences for manual or opt-in fact checks.

Candidates do not affect scoring. No notes, hidden slides, OCR, linked papers or derived
context are eligible. This module must remain importable by the Pyodide checker.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass
from typing import Final

from hulansiao.core.numbers import normalize_width
from hulansiao.core.text import fold, split_sentences
from hulansiao.engines.base import AuditDocument, AuditMaterial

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


def suggestions(material: AuditMaterial | None, limit: int = 8) -> list[Suggestion]:
    """Prefer explicit claims and numbers. Preserve verbatim text and original offsets."""
    if not material or limit <= 0:
        return []
    ranked: list[tuple[int, int, Suggestion]] = []
    seen: set[str] = set()
    left = _MAX_CHARS
    for doc in material.documents:
        if left <= 0:
            break
        if doc.hidden or not doc.quotable or not _SOURCE.fullmatch(doc.doc_id):
            continue
        text = doc.text[:left]
        left -= len(text)
        for line in re.finditer(r"[^\n\r]+", text):
            if line.end() == len(text) < len(doc.text):
                break
            for sentence in split_sentences(line.group()):
                raw = sentence.text
                if not 10 <= len(raw) <= 300 or _PRIVATE.search(raw):
                    continue
                plain = normalize_width(raw)
                rank = 2 * bool(CHECK_CUES.search(plain)) + bool(_MEASURE.search(plain))
                if not rank:
                    continue
                key = fold(plain)
                if key in seen:
                    continue
                seen.add(key)
                query = keywords(plain)
                if not query:
                    continue
                start = line.start() + sentence.start
                item = Suggestion(doc.doc_id, start, raw, query, _page(doc, start))
                ranked.append((-rank, len(ranked), item))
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
