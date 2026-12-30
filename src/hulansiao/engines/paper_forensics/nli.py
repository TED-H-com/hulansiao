"""Lexical inference between a citing claim and the abstract of the cited work.

Deterministic and explainable, and therefore only a heuristic: every result is reported as
probabilistic. Each abstract sentence is a candidate premise, scored by the weighted share
of the claim's content terms it contains (named entities count more, generic research words
less). Among the relevant premises the relation is

* CONTRADICTS when a shared term is negated on one side only ("rely on recurrence" against
  "dispensing with recurrence"), when the two use opposite words around a shared term
  ("faster" against "slower"), or when they give different numbers for the same unit;
* SUPPORTS when a relevant premise shows none of these cues;
* IRRELEVANT when no abstract sentence shares enough of the claim.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from hulansiao.core.text import split_sentences

RELEVANT: Final = 0.3
#: A contradicting premise may trail the most relevant premise by this much relevance.
MARGIN: Final = 0.15
NEGATION_WINDOW: Final = 6
ANTONYM_WINDOW: Final = 5
STEM_CHARS: Final = 7

_TOKEN = re.compile(r"\d+(?:[.,]\d+)*%?|[^\W\d_]+|[,;:()\[\]]", re.UNICODE)
_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_BOUNDARY_WORDS: Final = frozenset(
    {"but", "while", "whereas", "although", "though", "however", "yet", "unlike", "which"}
)
_BOUNDARY_PUNCT: Final = frozenset({",", ";", ":", "(", ")", "[", "]"})
_NEGATIONS: Final = frozenset(
    {
        "not", "no", "never", "without", "nor", "neither", "none", "cannot", "lack", "lacks",
        "lacking", "absent", "absence", "eliminate", "eliminates", "eliminated", "eliminating",
        "dispense", "dispenses", "dispensed", "dispensing", "remove", "removes", "removed",
        "removing", "avoid", "avoids", "avoided", "avoiding", "abandon", "abandons",
        "abandoned", "abandoning", "instead", "rather", "fails", "fail", "failed",
        "不", "沒", "無", "未", "非", "免",
    }
)  # fmt: skip
_STOPWORDS: Final = frozenset(
    {
        "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "by", "from", "as",
        "at", "that", "this", "these", "those", "is", "are", "was", "were", "be", "been", "being",
        "it", "its", "their", "there", "here", "we", "our", "us", "they", "them", "he", "she",
        "his", "her", "you", "your", "i", "me", "my", "can", "could", "may", "might", "will",
        "would", "shall", "should", "must", "do", "does", "did", "done", "has", "have", "had",
        "having", "not", "no", "than", "then", "so", "such", "also", "into", "over", "under",
        "about", "above", "below", "between", "through", "during", "within", "upon", "via", "per",
        "each", "both", "all", "any", "some", "more", "most", "less", "least", "very", "much",
        "many", "few", "other", "another", "same", "only", "just", "even", "still", "yet",
        "however", "while", "whereas", "although", "though", "which", "who", "whom", "whose",
        "what", "when", "where", "why", "how", "if", "because", "since", "thus", "therefore",
        "hence", "et", "al", "e", "g", "ie", "eg", "cf", "vs", "fig", "figure", "table",
        "section", "using", "use", "used", "uses", "based", "show", "shows", "shown", "showed",
        "propose", "proposed", "proposes", "present", "presents", "paper", "work", "works", "study",
        "studies", "approach", "approaches", "method", "methods", "new", "novel", "recent",
        "recently", "well", "often", "typically",
    }
)  # fmt: skip
_GENERIC: Final = frozenset(
    {"model", "models", "result", "results", "performance", "task", "tasks", "data", "dataset",
     "datasets", "system", "systems", "network", "networks", "experiment", "experiments",
     "training", "learning", "large", "small"}
)  # fmt: skip
_ANTONYMS: Final = (
    ({"more", "greater", "larger", "higher"}, {"less", "fewer", "smaller", "lower"}),
    ({"increase", "increases", "increased", "increasing"},
     {"decrease", "decreases", "decreased", "decreasing", "reduce", "reduces", "reduced"}),
    ({"faster", "quicker"}, {"slower"}),
    ({"better", "best", "superior"}, {"worse", "worst", "inferior"}),
    ({"improve", "improves", "improved", "improving", "improvement"},
     {"degrade", "degrades", "degraded", "hurt", "hurts", "worsen", "worsens"}),
    ({"outperform", "outperforms", "outperformed"},
     {"underperform", "underperforms", "underperformed"}),
    ({"necessary", "required", "essential"}, {"unnecessary", "superfluous"}),
    ({"sufficient"}, {"insufficient"}),
    ({"effective"}, {"ineffective"}),
    ({"significant"}, {"insignificant"}),
    ({"consistent"}, {"inconsistent"}),
    ({"simple", "simpler"}, {"complex", "complicated"}),
    ({"提升", "增加", "優於", "更好"}, {"降低", "減少", "劣於", "更差"}),
)  # fmt: skip
_ANTONYM_OF: Final = {
    word: (group, side)
    for group, pair in enumerate(_ANTONYMS)
    for side, words in enumerate(pair)
    for word in words
}


class Relation(StrEnum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    IRRELEVANT = "irrelevant"


@dataclass(frozen=True)
class Token:
    surface: str
    lower: str
    term: str
    negated: bool
    content: bool


@dataclass(frozen=True)
class Analysis:
    text: str
    tokens: tuple[Token, ...]
    entities: frozenset[str] = field(default_factory=frozenset)

    @property
    def terms(self) -> dict[str, str]:
        """Content term -> first surface form."""
        out: dict[str, str] = {}
        for token in self.tokens:
            if token.content:
                out.setdefault(token.term, token.surface)
        return out


@dataclass(frozen=True)
class Judgement:
    relation: Relation
    premise: str | None
    relevance: float
    shared: tuple[str, ...] = ()
    cues: tuple[str, ...] = ()
    #: A premise about as relevant as the contradicting one reads as supporting.
    mixed: bool = False
    entity_shared: bool = False


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"(?i)\bcan't\b|\bcannot\b", "can not", text)
    return re.sub(r"(?i)n['\u2019]t\b", " not", text)


def stem(word: str) -> str:
    """Light stemmer: plural and 3rd-person -s removed, then cut to STEM_CHARS characters."""
    lower = word.casefold()
    if _CJK.search(lower) or lower[:1].isdigit():
        return lower
    if len(lower) > 4 and lower.endswith("ies"):
        lower = lower[:-3] + "y"
    elif len(lower) > 3 and lower.endswith("s") and not lower.endswith(("ss", "us", "is")):
        lower = lower[:-1]
    return lower[:STEM_CHARS]


def _pieces(text: str) -> list[str]:
    """Word, number and clause-punctuation tokens; CJK runs split into single characters."""
    out: list[str] = []
    for match in _TOKEN.finditer(text):
        piece = match.group(0)
        if _CJK.search(piece):
            out.extend(piece)
        else:
            out.append(piece)
    return out


def analyse(text: str, entities: frozenset[str] = frozenset()) -> Analysis:
    pieces = _pieces(_normalise(text))
    tokens: list[Token] = []
    negation_left = 0
    for index, piece in enumerate(pieces):
        lower = piece.casefold()
        if piece in _BOUNDARY_PUNCT or lower in _BOUNDARY_WORDS:
            negation_left = 0
            tokens.append(Token(piece, lower, lower, negated=False, content=False))
            continue
        if lower in _NEGATIONS:
            negation_left = NEGATION_WINDOW
            tokens.append(Token(piece, lower, lower, negated=False, content=False))
            continue
        negated = negation_left > 0
        negation_left = max(0, negation_left - 1)
        cjk = bool(_CJK.search(piece))
        content = (
            lower not in _STOPWORDS
            and lower not in _ANTONYM_OF
            and (cjk or len(lower) > 1 or lower.isdigit())
        )
        term = stem(piece)
        if cjk and index + 1 < len(pieces) and _CJK.search(pieces[index + 1]):
            term = piece + pieces[index + 1]
        elif cjk:
            content = False
        tokens.append(Token(piece, lower, term, negated, content))
    return Analysis(text, tuple(tokens), entities)


def entity_terms(text: str) -> frozenset[str]:
    """Terms written like names: capitalised inside a sentence, acronyms, letters with digits."""
    found: set[str] = set()
    for sentence in split_sentences(_normalise(text)):
        words = re.findall(r"[^\W_]+(?:-[^\W_]+)*", sentence.text)
        for position, word in enumerate(words):
            for part in word.split("-"):
                upper_inside = position > 0 and part[:1].isupper()
                acronym = len(part) >= 2 and part.isupper() and part.isalpha()
                mixed = bool(re.search(r"[A-Za-z]", part) and re.search(r"\d", part))
                if (upper_inside or acronym or mixed) and part.casefold() not in _STOPWORDS:
                    found.add(stem(part))
    return frozenset(found)


def _weight(term: str, surface: str, entities: frozenset[str]) -> float:
    if term in entities:
        return 2.5
    if surface.casefold() in _GENERIC:
        return 0.5
    return 1.0


def relevance(claim: Analysis, premise: Analysis) -> tuple[float, tuple[str, ...]]:
    """Weighted share of the claim's content terms present in the premise."""
    terms = claim.terms
    if not terms:
        return 0.0, ()
    premise_terms = premise.terms
    total = sum(_weight(t, s, claim.entities) for t, s in terms.items())
    shared = tuple(s for t, s in terms.items() if t in premise_terms)
    hit = sum(_weight(t, s, claim.entities) for t, s in terms.items() if t in premise_terms)
    return hit / total, shared


def _polarity(analysis: Analysis) -> dict[str, bool]:
    """Term -> negated, for content terms (a term both asserted and negated is skipped)."""
    seen: dict[str, set[bool]] = {}
    for token in analysis.tokens:
        if token.content:
            seen.setdefault(token.term, set()).add(token.negated)
    return {term: next(iter(values)) for term, values in seen.items() if len(values) == 1}


def _negation_cue(analysis: Analysis, term: str) -> str:
    """The negation word governing the first negated occurrence of `term`."""
    last = ""
    for token in analysis.tokens:
        if token.lower in _NEGATIONS:
            last = token.surface
        if token.term == term and token.negated:
            return last
    return last


def _antonym_hits(analysis: Analysis, shared: set[str]) -> dict[int, tuple[int, str]]:
    """Antonym group -> (side, word) for antonyms within reach of a shared term."""
    hits: dict[int, tuple[int, str]] = {}
    tokens = analysis.tokens
    for index, token in enumerate(tokens):
        entry = _ANTONYM_OF.get(token.lower)
        if entry is None:
            continue
        window = tokens[max(0, index - ANTONYM_WINDOW) : index + ANTONYM_WINDOW + 1]
        if any(other.content and other.term in shared for other in window):
            group, side = entry
            if token.negated:
                side = 1 - side
            hits.setdefault(group, (side, token.surface))
    return hits


def _numbers(analysis: Analysis) -> dict[str, set[float]]:
    """Unit term -> values: '28.4 BLEU', 'BLEU score of 41.8'; years are left out."""
    out: dict[str, set[float]] = {}
    tokens = analysis.tokens
    for index, token in enumerate(tokens):
        if not token.lower[:1].isdigit():
            continue
        raw = token.lower.rstrip("%")
        try:
            value = float(raw.replace(",", ""))
        except ValueError:
            continue
        if token.lower.isdigit() and 1900 <= value <= 2100:
            continue
        unit = "%" if token.lower.endswith("%") else None
        if unit is None:
            after = tokens[index + 1] if index + 1 < len(tokens) else None
            if after is not None and after.content and not after.lower[:1].isdigit():
                unit = after.term
            else:
                before = [t for t in tokens[max(0, index - 4) : index] if t.content]
                unit = before[-1].term if before else None
        if unit is not None:
            out.setdefault(unit, set()).add(value)
    return out


def _than_sides(analysis: Analysis, shared: set[str]) -> tuple[set[str], str] | None:
    """Shared terms before 'than', and the first shared term after it (the compared item)."""
    lowers = [t.lower for t in analysis.tokens]
    if "than" not in lowers:
        return None
    pivot = lowers.index("than")
    before = {t.term for t in analysis.tokens[:pivot] if t.content and t.term in shared}
    after = [t.term for t in analysis.tokens[pivot + 1 :] if t.content and t.term in shared]
    if not before or not after:
        return None
    return before, after[0]


def _swapped(claim: Analysis, premise: Analysis, shared: set[str]) -> bool:
    """Both compare the same items in opposite order ('A faster than B', 'B slower than A')."""
    claim_sides, premise_sides = _than_sides(claim, shared), _than_sides(premise, shared)
    if claim_sides is None or premise_sides is None:
        return False
    (claim_before, claim_after), (premise_before, premise_after) = claim_sides, premise_sides
    return claim_after in premise_before and premise_after in claim_before


def contradiction_cues(claim: Analysis, premise: Analysis) -> list[str]:
    """Readable reasons why the premise says the opposite of the claim (empty if none)."""
    cues: list[str] = []
    claim_polarity, premise_polarity = _polarity(claim), _polarity(premise)
    surfaces = claim.terms
    shared = set(claim_polarity) & set(premise_polarity)
    for term in sorted(shared, key=lambda t: list(surfaces).index(t) if t in surfaces else 0):
        if claim_polarity[term] == premise_polarity[term]:
            continue
        surface = surfaces.get(term, term)
        if premise_polarity[term]:
            cue = _negation_cue(premise, term)
            cues.append(f'the abstract negates "{surface}" ("{cue}"); the claim asserts it')
        else:
            cue = _negation_cue(claim, term)
            cues.append(f'the claim negates "{surface}" ("{cue}"); the abstract asserts it')
    shared_terms = set(claim.terms) & set(premise.terms)
    claim_antonyms = _antonym_hits(claim, shared_terms)
    premise_antonyms = _antonym_hits(premise, shared_terms)
    swapped = _swapped(claim, premise, shared_terms)
    reversed_items = " about the compared items in reverse order" if swapped else ""
    for group, (side, word) in claim_antonyms.items():
        other = premise_antonyms.get(group)
        if other is not None and (other[0] != side) != swapped:
            cues.append(
                f'the claim says "{word}" where the abstract says "{other[1]}"{reversed_items}'
            )
    claim_numbers, premise_numbers = _numbers(claim), _numbers(premise)
    for unit, values in claim_numbers.items():
        stated = premise_numbers.get(unit)
        if not stated or values & stated:
            continue
        cues.append(
            f"the claim gives {_fmt(values)} where the abstract gives {_fmt(stated)} "
            f'for "{_unit_surface(claim, unit)}"'
        )
    return cues


def _fmt(values: set[float]) -> str:
    return " / ".join(f"{v:g}" for v in sorted(values))


def _unit_surface(analysis: Analysis, unit: str) -> str:
    return next((t.surface for t in analysis.tokens if t.term == unit), unit)


def premise_sentences(abstract: str) -> list[str]:
    """Abstract sentences long enough to serve as premises."""
    return [s.text for s in split_sentences(abstract) if len(s.text.split()) >= 3]


def judge(claim: str, abstract: str) -> Judgement:
    """Relation between a claim and an abstract, with the premise sentence it rests on."""
    entities = entity_terms(abstract) | entity_terms(claim)
    claim_analysis = analyse(claim, entities)
    premises = premise_sentences(abstract)
    if not premises or not claim_analysis.terms:
        return Judgement(Relation.IRRELEVANT, premises[0] if premises else None, 0.0)
    scored: list[tuple[float, int, Analysis, tuple[str, ...]]] = []
    for index, premise in enumerate(premises):
        analysis = analyse(premise, entities)
        score, shared = relevance(claim_analysis, analysis)
        scored.append((score, index, analysis, shared))
    scored.sort(key=lambda item: (-item[0], item[1]))
    best_score, _, best, best_shared = scored[0]
    if best_score < RELEVANT or len(best_shared) < 2:
        return Judgement(Relation.IRRELEVANT, best.text, round(best_score, 3), best_shared)
    for score, _, analysis, shared in scored:
        if score < max(RELEVANT, best_score - MARGIN) or len(shared) < 2:
            break
        cues = contradiction_cues(claim_analysis, analysis)
        if cues:
            mixed = analysis is not best and not contradiction_cues(claim_analysis, best)
            entity = any(stem(s) in entities for s in shared)
            return Judgement(
                Relation.CONTRADICTS,
                analysis.text,
                round(score, 3),
                shared,
                tuple(cues),
                mixed,
                entity,
            )
    entity = any(stem(s) in entities for s in best_shared)
    return Judgement(
        Relation.SUPPORTS, best.text, round(best_score, 3), best_shared, (), False, entity
    )
