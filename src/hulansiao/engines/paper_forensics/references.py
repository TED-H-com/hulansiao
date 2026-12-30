"""Reference list: find the section, split it into entries, read identifiers and fields.

Entries are split by bracket labels ([1]), numbered labels (1.), author-year line starts
(Surname, A.) or blank lines, whichever fits the section. Per entry the parser reads the DOI
and arXiv id (repairing identifiers broken across lines), the year, the title (quoted, after
an author-year block, or the segment after the author list) and the authors' surnames.
"""

from __future__ import annotations

import itertools
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from hulansiao.engines.paper_forensics.pdftext import PaperText, Span
from hulansiao.engines.paper_forensics.structure import Section

REFERENCE_SECTIONS: Final = frozenset(
    {
        "references",
        "reference",
        "bibliography",
        "literature cited",
        "works cited",
        "reference list",
        "references and notes",
        "cited literature",
    }
)
END_SECTIONS: Final = frozenset(
    {
        "appendix",
        "acknowledgments",
        "supplementary material",
        "supplementary materials",
        "supplementary information",
        "checklist",
        "paper checklist",
        "neurips paper checklist",
        "ethics statement",
        "broader impact",
        "broader impacts",
        "author contributions",
    }
)
MAX_ENTRY_CHARS: Final = 2000
MIN_SEARCH_WORDS: Final = 3
#: Reference headings tried before one end section. Each try reads the text from its heading to
#: that end, so trying every heading of a file that repeats "References" on each page would take
#: time quadratic in its length. The first headings span the most text, so a list continued
#: under repeated heads is still found whole.
MAX_LIST_HEADINGS: Final = 8

_BRACKET = re.compile(r"(?m)^[ \t]*\[(\d{1,4})\][ \t]*")
_NUMBERED = re.compile(r"(?m)^[ \t]*(\d{1,4})\.[ \t]+(?=\S)")
#: Start of an author-year entry: "Okafor, R.", "Okafor RA,", "R. Okafor,", "van der Berg, A."
#: or a group author followed by the year, "Fictional Toolkit Team (2022)".
_AUTHOR_START = re.compile(
    r"^(?:(?:van|von|de|der|den|da|di|del|della|le|la|du)\s+)*"
    r"(?:[A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+)?,\s+(?:[A-Z]\.|[A-Z][a-z]+)"
    r"|[A-Z][\w'’\-]+\s+[A-Z]{1,3}[,.]"
    r"|(?:[A-Z]\.\s?){1,3}[A-Z][\w'’\-]+,"
    r"|[A-Z][\w'’&.\-]*(?:\s+[A-Z][\w'’&.\-]*){0,5}\s+\((?:19|20)\d{2}[a-z]?[),])"
)
_ANY_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")

#: DOI suffix characters (ASCII letters, digits and the punctuation DOIs use). The patterns
#: avoid IGNORECASE: with it, a class excluding non-ASCII would also exclude 's' and 'k',
#: whose case folds include U+017F and U+212A.
_DOI_CHARS = r"[A-Za-z0-9\-._;()/:+#%\[\]<>~]"
_DOI_URL = re.compile(rf"(?i:https?://(?:dx\.)?doi\.org/)(10\.\d{{4,9}}/{_DOI_CHARS}+)")
_DOI = re.compile(rf"(?<![\w/])(10\.\d{{4,9}}/{_DOI_CHARS}+)")
_ARXIV_PATTERNS: Final = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"10\.48550/arXiv\.(\d{4}\.\d{4,5})(?:v\d+)?",
        r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})(?:v\d+)?",
        r"arXiv\s*[:.]?\s*(\d{4}\.\s?\d{4,5})(?:v\d+)?",
        r"CoRR[,\s]+abs/(\d{4}\.\d{4,5})(?:v\d+)?",
        r"arxiv\.org/(?:abs|pdf)/([a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?",
        r"arXiv\s*:\s*([a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?",
    )
)
_IDENTIFIER_TEXT = re.compile(
    r"(?:doi\s*:?\s*|https?://(?:dx\.)?doi\.org/)?10\.\d{4,9}/\S+"
    r"|https?://\S+"
    r"|(?:arXiv\s+preprint\s+)?arXiv\s*[:.]?\s*(?:\d{4}\.\s?\d{4,5}|[a-z\-]+/\d{7})(?:v\d+)?"
    r"|CoRR[,\s]+abs/\S+",
    re.IGNORECASE,
)
_QUOTED_TITLE = re.compile(r"[“\"]\s*([^“”\"]{8,400}?)\s*[,.;:]?\s*[”\"]")
_APA = re.compile(
    r"^(?P<authors>.+?)\s*\((?:[A-Za-z]{3,9}\.?\s+)?(?:19|20)\d{2}[a-z]?(?:[,;][^)]*)?\)\s*[.,:]?\s*"
    r"(?P<rest>.+)$"
)
_ACM = re.compile(r"^(?P<authors>.+?)\.\s+(?:19|20)\d{2}[a-z]?\.\s+(?P<rest>.+)$")
_COLON_TITLE = re.compile(r"^(?P<authors>[^:]{3,400}?):\s+(?P<rest>.+)$")
_YEAR_PAREN = re.compile(r"\((?:[A-Za-z]{3,9}\.?\s+)?((?:19|20)\d{2})[a-z]?(?:[,;][^)]*)?\)")
_YEAR = re.compile(r"(?<![\d.\-/–])((?:19|20)\d{2})[a-z]?(?![\d\-/–])")
_NOT_TITLE_START = re.compile(
    r"^(?:in\b|in:|proceedings\b|proc\.|journal\b|arxiv\b|preprint\b|vol\b|vol\.|pp\.|"
    r"doi\b|https?:|retrieved\b|available\b|accessed\b|technical report\b|ph\.?d\.?\b)",
    re.IGNORECASE,
)
_SEGMENT_END = re.compile(r"(?<=[^\s])([.?!])(?=\s+[\"“A-Z0-9(\[]|\s*$)")
_ABBREVIATION = re.compile(
    r"(?:\b(?:et al|vol|no|pp|proc|conf|int|eds?|jr|sr|dr|inc|ltd|co|st|vs)|(?<![\w])[A-Z]|"
    r"(?<![\w])[A-Z]\.[A-Z])$",
    re.IGNORECASE,
)
_INITIAL = re.compile(r"^(?:[A-Z]\.?-?){1,3}$|^[A-Z]\.(?:-[A-Z]\.)?$")
_NAME_TOKEN = re.compile(r"^[A-ZÀ-ɏ][\w'’\-]*\.?,?$|^(?:and|&|et|al\.?,?)$")
_PARTICLE = frozenset(
    {"van", "von", "de", "der", "den", "da", "di", "del", "della", "le", "la", "du"}
)
_BOOK = re.compile(r"\b(?:University Press|Press|Publishers?|Verlag|ISBN|edition)\b", re.IGNORECASE)
_SOFTWARE = re.compile(r"\b(?:github|gitlab|software|zenodo|version\s+\d)\b", re.IGNORECASE)
_URL = re.compile(r"https?://\S+", re.IGNORECASE)


class Style(StrEnum):
    BRACKET = "bracket"
    NUMBERED = "numbered"
    AUTHOR_YEAR = "author_year"
    PARAGRAPH = "paragraph"


class Kind(StrEnum):
    ARTICLE = "article"
    BOOK = "book"
    WEB = "web"
    SOFTWARE = "software"


@dataclass(frozen=True)
class Reference:
    index: int
    label: str | None
    raw: str
    start: int
    end: int
    doi: str | None
    arxiv_id: str | None
    title: str | None
    authors: tuple[str, ...]
    year: int | None
    kind: Kind
    query: str

    @property
    def display(self) -> str:
        return f"[{self.label}]" if self.label else f"reference {self.index}"

    @property
    def searchable(self) -> bool:
        return self.title is not None and len(self.title.split()) >= MIN_SEARCH_WORDS


@dataclass(frozen=True)
class ReferenceList:
    heading: Span
    start: int
    end: int
    style: Style
    references: tuple[Reference, ...]


def find_reference_list(paper: PaperText, found: Sequence[Section]) -> ReferenceList | None:
    """The reference section with the most entries (the last one on a tie).

    A reference section runs to the next end section (appendix, acknowledgments, checklist and
    the like) or to the end of the text, so a list continued under a repeated "References" head
    stays whole. Of the reference headings before the same end, the first MAX_LIST_HEADINGS are
    tried, and only the chosen list is parsed.
    """
    tried: Counter[int] = Counter()
    best: tuple[Section, int, Style, list[tuple[int, int, str | None]]] | None = None
    for section, end in zip(found, _list_ends(paper, found), strict=True):
        if section.name not in REFERENCE_SECTIONS or tried[end] == MAX_LIST_HEADINGS:
            continue
        tried[end] += 1
        style, bounds = split_entries(paper.text, section.start, end)
        if best is None or len(bounds) >= len(best[3]):
            best = (section, end, style, bounds)
    if best is None:
        return None
    section, end, style, bounds = best
    references = tuple(
        parse_entry(paper, index, label, start, stop)
        for index, (start, stop, label) in enumerate(bounds, start=1)
    )
    return ReferenceList(section.heading, section.start, end, style, references)


def _list_ends(paper: PaperText, found: Sequence[Section]) -> list[int]:
    """Per section, the start of the next end section, or the end of the text."""
    ends: list[int] = []
    end = len(paper.text)
    for section in reversed(found):
        ends.append(end)
        if section.name in END_SECTIONS or "checklist" in section.name:
            end = section.heading.start
    return ends[::-1]


def split_entries(
    text: str, start: int, end: int
) -> tuple[Style, list[tuple[int, int, str | None]]]:
    """Entry bounds (absolute offsets) and the label printed before each entry."""
    body = text[start:end]
    for style, pattern in ((Style.BRACKET, _BRACKET), (Style.NUMBERED, _NUMBERED)):
        matches = list(pattern.finditer(body))
        labels = [int(m.group(1)) for m in matches]
        if _sequential(labels, first_max=2 if style is Style.BRACKET else 1):
            bounds = [
                (
                    start + m.start(),
                    start + (matches[i + 1].start() if i + 1 < len(matches) else len(body)),
                    m.group(1),
                )
                for i, m in enumerate(matches)
            ]
            return style, [_trim(text, a, b, label) for a, b, label in bounds if text[a:b].strip()]
    author_year = _author_year_starts(body)
    if len(author_year) >= 2:
        bounds = [
            (
                start + a,
                start + (author_year[i + 1] if i + 1 < len(author_year) else len(body)),
                None,
            )
            for i, a in enumerate(author_year)
        ]
        return Style.AUTHOR_YEAR, [_trim(text, a, b, None) for a, b, _ in bounds]
    paragraphs = [
        (start + m.start(), start + m.end(), None)
        for m in re.finditer(r"\S(?:.|\n(?!\n))*", body)
        if len(m.group(0)) > 20
    ]
    return Style.PARAGRAPH, [_trim(text, a, b, None) for a, b, _ in paragraphs]


def _trim(text: str, start: int, end: int, label: str | None) -> tuple[int, int, str | None]:
    chunk = text[start:end]
    lead = len(chunk) - len(chunk.lstrip())
    stop = start + len(chunk.rstrip())
    return start + lead, min(stop, start + lead + MAX_ENTRY_CHARS), label


def _sequential(labels: Sequence[int], *, first_max: int) -> bool:
    if not labels or labels[0] > first_max:
        return False
    if len(labels) == 1:
        return labels[0] == 1
    steps = sum(1 for a, b in itertools.pairwise(labels) if b == a + 1)
    return steps / (len(labels) - 1) >= 0.8


def _author_year_starts(body: str) -> list[int]:
    starts: list[int] = []
    previous = ""
    for match in re.finditer(r"[^\n]+", body):
        line = match.group(0).strip()
        if not line:
            continue
        if not starts or (previous.rstrip().endswith(".") and _AUTHOR_START.match(line)):
            starts.append(match.start() + (len(match.group(0)) - len(match.group(0).lstrip())))
        previous = line
    with_year = sum(
        1
        for i, s in enumerate(starts)
        if _ANY_YEAR.search(body[s : starts[i + 1] if i + 1 < len(starts) else len(body)])
    )
    return starts if starts and with_year >= 0.7 * len(starts) else []


# --------------------------------------------------------------------------- one entry


def parse_entry(paper: PaperText, index: int, label: str | None, start: int, end: int) -> Reference:
    original = paper.text[start:end]
    body = _strip_label(original, label)
    joined = repair_identifiers(body)
    doi = extract_doi(joined)
    arxiv_id = extract_arxiv(joined)
    masked = re.sub(r"\s+", " ", _IDENTIFIER_TEXT.sub(" ", joined)).strip(" ,;")
    title, authors_text = extract_title(masked)
    urls = [u for u in _URL.findall(joined) if "doi.org/" not in u and "arxiv.org/" not in u]
    return Reference(
        index=index,
        label=label,
        raw=re.sub(r"\s+", " ", original).strip(),
        start=start,
        end=end,
        doi=doi,
        arxiv_id=arxiv_id,
        title=title,
        authors=surnames(authors_text),
        year=extract_year(masked),
        kind=_kind(masked, doi, arxiv_id, urls),
        query=masked[:300],
    )


def _strip_label(entry: str, label: str | None) -> str:
    if label is None:
        return entry
    return re.sub(rf"^\s*(?:\[{label}\]|{label}\.)\s*", "", entry, count=1)


def repair_identifiers(entry: str) -> str:
    """Join DOIs, arXiv ids and URLs broken across lines, then collapse whitespace."""
    text = re.sub(r"(10\.\d{4,9}/\S*[./_\-])[ \t]*\n\s*(?=[\w(])", r"\1", entry)
    text = re.sub(r"(10\.\d{4,9}/\S*\d)[ \t]*\n\s*(\d[\w./\-()]*)", r"\1\2", text)
    text = re.sub(r"(?i)(arxiv\s*:?\s*\d{4}\.)\s*\n\s*(\d{4,5})", r"\1\2", text)
    text = re.sub(r"(https?://\S*[/._\-])[ \t]*\n\s*(?=\S)", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def clean_doi(doi: str) -> str:
    """Strip sentence punctuation and unbalanced closing brackets from the end of a DOI."""
    value = doi.rstrip(".,;:'\"")
    pairs = {")": "(", "]": "[", "}": "{", ">": "<"}
    while value and value[-1] in pairs and value.count(value[-1]) > value.count(pairs[value[-1]]):
        value = value[:-1].rstrip(".,;:'\"")
    return value


def extract_doi(text: str) -> str | None:
    match = _DOI_URL.search(text) or _DOI.search(text)
    if match is None:
        return None
    doi = clean_doi(match.group(1))
    return doi if "/" in doi and len(doi.split("/", 1)[1]) >= 1 else None


def extract_arxiv(text: str) -> str | None:
    for pattern in _ARXIV_PATTERNS:
        match = pattern.search(text)
        if match:
            return re.sub(r"\s+", "", match.group(1))
    return None


def extract_year(text: str) -> int | None:
    paren = _YEAR_PAREN.search(text)
    if paren:
        return int(paren.group(1))
    years = _YEAR.findall(text)
    return int(years[-1]) if years else None


def extract_title(text: str) -> tuple[str | None, str]:
    """(title, author text) from an entry with identifiers and URLs removed."""
    quoted = _QUOTED_TITLE.search(text)
    if quoted:
        return _valid_title(quoted.group(1)), text[: quoted.start()]
    for pattern in (_APA, _ACM):
        match = pattern.match(text)
        if match and _looks_like_authors(match.group("authors")):
            return _valid_title(_first_segment(match.group("rest"))), match.group("authors")
    colon = _COLON_TITLE.match(text)
    if colon and _looks_like_authors(colon.group("authors")):
        return _valid_title(_first_segment(colon.group("rest"))), colon.group("authors")
    segments = split_segments(text)
    if len(segments) >= 2 and _looks_like_authors(segments[0]):
        return _valid_title(segments[1]), segments[0]
    if segments and not _looks_like_authors(segments[0]):
        return _valid_title(segments[0]), ""
    return None, segments[0] if segments else ""


def split_segments(text: str) -> list[str]:
    """Split at sentence ends that do not follow an initial or a common abbreviation."""
    segments: list[str] = []
    cursor = 0
    for match in _SEGMENT_END.finditer(text):
        before = text[cursor : match.start()]
        if match.group(1) == "." and _ABBREVIATION.search(before.rstrip()):
            continue
        piece = text[cursor : match.end() if match.group(1) in "?!" else match.start()].strip()
        if piece:
            segments.append(piece)
        cursor = match.end()
    tail = text[cursor:].strip()
    if tail:
        segments.append(tail)
    return segments


def _first_segment(text: str) -> str:
    segments = split_segments(text)
    return segments[0] if segments else text


def _valid_title(candidate: str) -> str | None:
    title = re.sub(r"\s+", " ", candidate).strip(" .,;:")
    words = title.split()
    if len(words) < 2 or len(title) < 8 or _NOT_TITLE_START.match(title):
        return None
    if sum(ch.isdigit() for ch in title) > len(title) / 3:
        return None
    return title[:400]


def _looks_like_authors(text: str) -> bool:
    tokens = text.replace(",", " , ").split()
    words = [t for t in tokens if t != ","]
    if not words or len(words) > 120:
        return False
    namey = sum(
        1
        for w in words
        if _NAME_TOKEN.match(w) or _INITIAL.match(w.rstrip(",")) or w.lower() in _PARTICLE
    )
    has_separator = "," in text or " and " in text or "&" in text or "et al" in text
    return namey / len(words) >= 0.75 and (has_separator or len(words) <= 4)


def surnames(text: str) -> tuple[str, ...]:
    """Surnames from an author list in 'A. Smith', 'Smith, A.' or 'Smith AB' form."""
    cleaned = re.sub(r"\bet\s+al\.?.*$", "", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+(?:and|&)\s+", ", ", cleaned.replace("&", " & "))
    out: list[str] = []
    for piece in re.split(r"[,;]", cleaned):
        words = [w.strip(".") for w in piece.split() if w.strip(".")]
        words = [w for w in words if w.lower() not in {"and", "&"}]
        if not words or all(_INITIAL.match(w) or _INITIAL.match(w + ".") for w in words):
            continue
        if len(words) >= 2 and re.fullmatch(r"[A-Z]{1,3}", words[-1]):
            name = words[0]
        else:
            name = next(
                (w for w in reversed(words) if not (_INITIAL.match(w) or _INITIAL.match(w + "."))),
                words[-1],
            )
            position = words.index(name)
            first = position
            while first > 0 and words[first - 1].lower() in _PARTICLE:
                first -= 1
            name = " ".join(words[first : position + 1])
        particle = name.split()[0].lower() in _PARTICLE
        if particle or (any(ch.isalpha() for ch in name) and name[0].isupper()):
            out.append(name)
        if len(out) >= 30:
            break
    return tuple(dict.fromkeys(out))


def _kind(text: str, doi: str | None, arxiv_id: str | None, urls: Sequence[str]) -> Kind:
    if doi or arxiv_id:
        return Kind.ARTICLE
    if _SOFTWARE.search(text) or any("github.com" in u or "gitlab.com" in u for u in urls):
        return Kind.SOFTWARE
    if urls:
        return Kind.WEB
    if _BOOK.search(text):
        return Kind.BOOK
    return Kind.ARTICLE
