"""Source credibility from a user-supplied Media Bias/Fact Check (MBFC) style CSV.

hulansiao never bundles MBFC data: the ratings belong to MBFC, so users who hold a copy point
the option `mbfc.csv` (environment variable HULANSIAO_MBFC_CSV) at it. The file is UTF-8
(a BOM is fine), comma or tab separated, with a header row. Column names are matched without
regard to case, spaces, dashes or underscores:

=================  ==========================================================  ==========
column             accepted header names                                       required
=================  ==========================================================  ==========
domain             domain, source_url, url, website, site, host, homepage      yes
name               source, name, news_source, outlet, title                    no
factual            factual, factual_reporting, factual_rating, factuality      no
credibility        credibility, credibility_rating, mbfc_credibility_rating    no
bias               bias, bias_rating, political_bias                           no
category           category, type, questionable, flags                         no
rating URL         mbfc_url, rating_url, profile, profile_url, mbfc_link       no
rated at           rated_at, last_updated, updated, date, as_of                no
=================  ==========================================================  ==========

Factual values: VERY HIGH, HIGH, MOSTLY FACTUAL, MIXED, LOW, VERY LOW. Credibility values:
HIGH, MEDIUM, LOW (with or without "CREDIBILITY"). A category containing "questionable",
"conspiracy", "pseudoscience" or "satire" is a flag.

A low rating (factual LOW / VERY LOW, LOW credibility, or a questionable / conspiracy /
pseudoscience flag) becomes a LOW_CREDIBILITY_SOURCE finding with the CSV row as evidence; it
is a prior about the outlet, not about this article, so it is PROBABILISTIC, weighs as
background, and never decides an audit on its own. Any other rating becomes a notice.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

from hulansiao.core.errors import ConfigError
from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    FileLinesAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    Verdict,
)
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding

DETECTOR: Final = "news.source_credibility"
MAX_CSV_BYTES: Final = 32_000_000
HINT: Final = (
    "HULANSIAO_MBFC_CSV must point to a UTF-8 CSV with a header row and at least a domain "
    "column (domain, source_url or url); see the news engine documentation for the columns."
)
_COLUMNS: Final[dict[str, tuple[str, ...]]] = {
    "domain": ("domain", "sourceurl", "url", "website", "site", "host", "homepage"),
    "name": ("source", "name", "newssource", "outlet", "title"),
    "factual": ("factual", "factualreporting", "factualrating", "factuality"),
    "credibility": ("credibility", "credibilityrating", "mbfccredibilityrating"),
    "bias": ("bias", "biasrating", "politicalbias"),
    "category": ("category", "type", "questionable", "flags"),
    "rating_url": ("mbfcurl", "ratingurl", "profile", "profileurl", "mbfclink"),
    "rated_at": ("ratedat", "lastupdated", "updated", "date", "asof"),
}
_FACTUAL: Final = ("VERY HIGH", "MOSTLY FACTUAL", "HIGH", "MIXED", "VERY LOW", "LOW")
_LOW_FACTUAL: Final = frozenset({"LOW", "VERY LOW"})
_FLAG: Final = re.compile(r"questionable|conspiracy|pseudo-?science|satire|fake", re.IGNORECASE)
_STRIP_HOST: Final = ("www.", "m.", "amp.", "mobile.")


@dataclass(frozen=True)
class Rating:
    domain: str
    name: str
    factual: str
    credibility: str
    bias: str
    flags: tuple[str, ...]
    rating_url: str
    rated_at: str
    line: int
    row: str

    @property
    def low(self) -> bool:
        return self.factual in _LOW_FACTUAL or self.credibility == "LOW" or bool(self.flags)

    @property
    def title(self) -> str:
        """Short title naming the rating that made this outlet low."""
        if self.factual in _LOW_FACTUAL:
            return "Outlet rated low for factual reporting"
        if self.credibility == "LOW":
            return "Outlet rated low credibility"
        return f"Outlet listed as {self.flags[0]} source" if self.flags else "Outlet rated low"

    def describe(self) -> str:
        parts = [
            f"factual reporting {self.factual}" if self.factual else "",
            f"credibility {self.credibility}" if self.credibility else "",
            f"bias {self.bias}" if self.bias else "",
            f"flags {', '.join(self.flags)}" if self.flags else "",
            f"rated {self.rated_at}" if self.rated_at else "",
        ]
        return "; ".join(p for p in parts if p) or "no rating values"


def _key(header: str) -> str:
    return re.sub(r"[\s_\-./]+", "", header.strip().lower())


def normalize_host(value: str) -> str:
    """Bare host of a URL or domain: lower case, no scheme, port, path or www./m. prefix."""
    raw = value.strip().lower()
    if not raw:
        return ""
    host = urlsplit(raw if "://" in raw else f"//{raw}").hostname or ""
    host = host.rstrip(".")
    for prefix in _STRIP_HOST:
        if host.startswith(prefix) and host.count(".") >= 2:
            host = host[len(prefix) :]
    return host


def _factual(value: str) -> str:
    upper = " ".join(value.upper().replace("-", " ").replace("_", " ").split())
    for label in _FACTUAL:
        if label in upper:
            return label
    return upper


def _credibility(value: str) -> str:
    upper = value.upper()
    for label in ("HIGH", "MEDIUM", "LOW"):
        if label in upper:
            return label
    return upper.strip()


def load_ratings(path: Path) -> tuple[dict[str, Rating], list[str]]:
    """host -> rating, plus warnings about rows that could not be read."""
    try:
        size = path.stat().st_size
        if size > MAX_CSV_BYTES:
            raise ConfigError(
                f"the MBFC CSV is {size} bytes; the limit is {MAX_CSV_BYTES}", hint=HINT
            )
        text = path.read_bytes().decode("utf-8-sig")
    except OSError as exc:
        raise ConfigError(
            f"cannot read the MBFC CSV {path.name}: {exc.strerror}", hint=HINT
        ) from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"the MBFC CSV {path.name} is not UTF-8", hint=HINT) from exc
    first = text.split("\n", 1)[0]
    delimiter = "\t" if first.count("\t") > first.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    header = next(reader, None)
    if not header:
        raise ConfigError(f"the MBFC CSV {path.name} is empty", hint=HINT)
    positions: dict[str, int] = {}
    keys = [_key(h) for h in header]
    for column, names in _COLUMNS.items():
        for name in names:
            if name in keys and column not in positions:
                positions[column] = keys.index(name)
    if "domain" not in positions:
        raise ConfigError(f"the MBFC CSV {path.name} has no domain column", hint=HINT)
    lines = text.splitlines()
    ratings: dict[str, Rating] = {}
    warnings: list[str] = []
    for row in reader:
        line = reader.line_num
        if not any(value.strip() for value in row):
            continue
        cells = {
            column: row[index].strip() if index < len(row) else ""
            for column, index in positions.items()
        }
        host = normalize_host(cells["domain"])
        if not host or "." not in host:
            warnings.append(f"line {line} has no usable domain")
            continue
        factual = cells.get("factual", "")
        credibility = cells.get("credibility", "")
        flags = tuple(
            dict.fromkeys(m.group(0).lower() for m in _FLAG.finditer(cells.get("category", "")))
        )
        ratings.setdefault(
            host,
            Rating(
                domain=host,
                name=cells.get("name", ""),
                factual=_factual(factual) if factual else "",
                credibility=_credibility(credibility) if credibility else "",
                bias=cells.get("bias", ""),
                flags=flags,
                rating_url=cells.get("rating_url", ""),
                rated_at=cells.get("rated_at", ""),
                line=line,
                row=lines[line - 1] if 0 < line <= len(lines) else delimiter.join(row),
            ),
        )
    return ratings, warnings


def find_rating(ratings: dict[str, Rating], host: str) -> Rating | None:
    """Exact host first, then the closest parent domain (news.example.com -> example.com)."""
    parts = normalize_host(host).split(".")
    for index in range(len(parts) - 1):
        candidate = ".".join(parts[index:])
        if candidate in ratings:
            return ratings[candidate]
    return None


def credibility_check(
    path: Path, host: str, *, self_declared: bool
) -> tuple[list[Finding], list[str]]:
    """Findings and notices for the outlet at `host`. `self_declared` marks a host read from
    the page's own canonical URL (a saved file) rather than from where it was fetched."""
    ratings, warnings = load_ratings(path)
    notices = (
        [f"MBFC CSV: {len(warnings)} row(s) skipped; first: {warnings[0]}."] if warnings else []
    )
    rating = find_rating(ratings, host)
    if rating is None:
        notices.append(f"Source credibility: {host} is not in the supplied MBFC CSV.")
        return [], notices
    origin = (
        f"the page declares its address as {host}; a saved file cannot prove where it was "
        "published, so this rests on that declaration"
        if self_declared
        else f"the article was fetched from {host}"
    )
    if not rating.low:
        notices.append(
            f"Source credibility: {rating.name or rating.domain} in the supplied MBFC CSV "
            f"(line {rating.line}): {rating.describe()} ({origin})."
        )
        return [], notices
    evidence: list[EvidenceAnchor] = [
        FileLinesAnchor(
            path=path.name,
            line_start=rating.line,
            line_end=rating.line,
            quote=truncate(rating.row, 400),
        )
    ]
    link = f" Rating page: {rating.rating_url}." if rating.rating_url else ""
    finding = make_finding(
        engine=EngineId.NEWS,
        detector=DETECTOR,
        title=rating.title,
        claim_text=f"Published by {rating.name or rating.domain} ({host})",
        impact=ImpactTier.BACKGROUND_TRIVIA,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=Basis.PROBABILISTIC,
        confidence=0.45 if self_declared else 0.6,
        explanation=(
            f"The supplied MBFC CSV ({path.name}) rates {rating.name or rating.domain} as "
            f"{rating.describe()} (line {rating.line}); {origin}.{link} This rates the outlet, "
            "not this article: read its claims with care and flag for human review."
        ),
        evidence=evidence,
        tags=[FindingTag.LOW_CREDIBILITY_SOURCE],
        trace={
            "host": host,
            "matched_domain": rating.domain,
            "self_declared": self_declared,
            "factual": rating.factual,
            "credibility": rating.credibility,
            "flags": list(rating.flags),
        },
        key=f"{rating.domain}|{rating.line}",
    )
    return [finding], notices
