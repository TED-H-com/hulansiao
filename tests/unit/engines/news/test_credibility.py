"""Source credibility from a user-supplied MBFC-style CSV (fictional outlets only)."""

from __future__ import annotations

from pathlib import Path

import pytest

from hulansiao.core.errors import ConfigError
from hulansiao.core.models import Basis, FileLinesAnchor, FindingTag, ImpactTier
from hulansiao.engines.news_forensics.credibility import (
    credibility_check,
    find_rating,
    load_ratings,
    normalize_host,
)
from hulansiao_testkit.news import write_mbfc_csv

ROWS = (
    (
        "Wugang Evening",
        "https://www.wugang-evening.example/",
        "Mixed",
        "Low Credibility",
        "Right",
        "",
        "https://ratings.example/wugang-evening",
        "2026-11-02",
    ),
    (
        "Lumen Harbor Times",
        "lumen-harbor-times.example",
        "High",
        "High Credibility",
        "Least Biased",
        "",
        "",
        "2026-10-15",
    ),
    ("Misty Bay Wire", "mistybay-wire.example", "Very Low", "", "", "", "", ""),
    ("Harbor Truth Daily", "harbor-truth.example", "", "", "", "Questionable Source", "", ""),
)


@pytest.fixture
def ratings_csv(tmp_path: Path) -> Path:
    return write_mbfc_csv(tmp_path / "ratings.csv", ROWS)


def test_normalize_host() -> None:
    assert normalize_host("https://www.Wugang-Evening.example:443/news/1") == (
        "wugang-evening.example"
    )
    assert normalize_host("m.news.wugang-evening.example") == "news.wugang-evening.example"
    assert normalize_host("www.example") == "www.example"
    assert normalize_host("  ") == ""


def test_load_ratings(ratings_csv: Path) -> None:
    ratings, warnings = load_ratings(ratings_csv)
    assert warnings == []
    rating = ratings["wugang-evening.example"]
    assert (rating.factual, rating.credibility, rating.bias) == ("MIXED", "LOW", "Right")
    assert rating.line == 2
    assert rating.row.startswith("Wugang Evening,")
    assert ratings["mistybay-wire.example"].factual == "VERY LOW"
    assert ratings["harbor-truth.example"].flags == ("questionable",)
    assert not ratings["lumen-harbor-times.example"].low


def test_tab_separated_with_bom_and_bad_rows(tmp_path: Path) -> None:
    path = tmp_path / "ratings.tsv"
    write_mbfc_csv(path, [*ROWS[:2], ("No Domain", "", "Low", "", "", "", "", "")], delimiter="\t")
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    ratings, warnings = load_ratings(path)
    assert set(ratings) == {"wugang-evening.example", "lumen-harbor-times.example"}
    assert warnings == ["line 4 has no usable domain"]


def test_find_rating_uses_parent_domains(ratings_csv: Path) -> None:
    ratings, _ = load_ratings(ratings_csv)
    found = find_rating(ratings, "news.wugang-evening.example")
    assert found is not None
    assert found.domain == "wugang-evening.example"
    assert find_rating(ratings, "example") is None
    assert find_rating(ratings, "other.example") is None


def test_low_rating_is_a_finding_with_the_csv_row(ratings_csv: Path) -> None:
    findings, notices = credibility_check(
        ratings_csv, "wugang-evening.example", self_declared=False
    )
    assert notices == []
    (finding,) = findings
    assert finding.title == "Outlet rated low credibility"
    assert finding.basis is Basis.PROBABILISTIC
    assert finding.confidence == 0.6
    assert finding.claim.impact is ImpactTier.BACKGROUND_TRIVIA
    assert finding.tags == (FindingTag.LOW_CREDIBILITY_SOURCE,)
    (anchor,) = finding.evidence
    assert isinstance(anchor, FileLinesAnchor)
    assert (anchor.path, anchor.line_start, anchor.line_end) == ("ratings.csv", 2, 2)
    assert anchor.quote == ratings_csv.read_text(encoding="utf-8").splitlines()[1]
    assert "https://ratings.example/wugang-evening" in finding.explanation
    assert "not this article" in finding.explanation


def test_self_declared_host_lowers_confidence(ratings_csv: Path) -> None:
    findings, _ = credibility_check(ratings_csv, "mistybay-wire.example", self_declared=True)
    (finding,) = findings
    assert finding.title == "Outlet rated low for factual reporting"
    assert finding.confidence == 0.45
    assert "declares its address" in finding.explanation
    flagged, _ = credibility_check(ratings_csv, "harbor-truth.example", self_declared=False)
    assert flagged[0].title == "Outlet listed as questionable source"


def test_other_ratings_are_notices(ratings_csv: Path) -> None:
    findings, notices = credibility_check(
        ratings_csv, "lumen-harbor-times.example", self_declared=False
    )
    assert findings == []
    (notice,) = notices
    assert "factual reporting HIGH" in notice
    assert "line 3" in notice
    missing, notices = credibility_check(ratings_csv, "unrated.example", self_declared=False)
    assert missing == []
    assert notices == ["Source credibility: unrated.example is not in the supplied MBFC CSV."]


def test_unusable_files_raise_config_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as missing:
        load_ratings(tmp_path / "absent.csv")
    assert missing.value.hint
    no_domain = tmp_path / "nodomain.csv"
    no_domain.write_text("source,factual_reporting\nWugang Evening,Low\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="no domain column"):
        load_ratings(no_domain)
    empty = tmp_path / "empty.csv"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(ConfigError, match="empty"):
        load_ratings(empty)
    latin = tmp_path / "latin.csv"
    latin.write_bytes("domain,name\nwugang-evening.example,Caf\xe9\n".encode("latin-1"))
    with pytest.raises(ConfigError, match="not UTF-8"):
        load_ratings(latin)
