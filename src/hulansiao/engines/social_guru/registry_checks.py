"""Registry checks: retired tools named as working, and claimed capabilities a tool lacks.

Each statement in the registry is dated and quoted from the vendor. A tool's status is taken
on the post's own date, using only statements public by the audit date (AGENTS.md rule 5).
Announced (scheduled) events are always reported as the vendor's announcement.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    TextSpanAnchor,
    Verdict,
)
from hulansiao.core.text import truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.social_guru.lexicon import (
    CAPABILITY_CUES,
    PAST_CUE,
    RETIREMENT_CUE,
    WORK_CUE,
)
from hulansiao.engines.social_guru.registry import (
    RETIRED_STATES,
    Capability,
    CapabilityId,
    Mention,
    StatusEvent,
    Support,
    ToolEntry,
    ToolStatus,
    registry_anchor,
)
from hulansiao.engines.social_guru.view import PostView, TextDoc

RETIRED_DETECTOR: Final = "social.retired_tool"
CAPABILITY_DETECTOR: Final = "social.capability_mismatch"
_CLAUSE_STOP: Final = re.compile(r"[，,；;。！？!?、\n]")
#: Clause ends for the work cue. Items of a 、 list share their predicate: in
#: "Jules、Codex 每天自動寫程式" both tools are named as doing the work.
_PHRASE_STOP: Final = re.compile(r"[，,；;。！？!?\n]")
_STATUS_WORDS: Final = {
    ToolStatus.READ_ONLY: "read-only",
    ToolStatus.DISCONTINUED: "discontinued",
}
_MAX_CLAIM_ANCHORS: Final = 3


@dataclass(frozen=True)
class WorkClaim:
    """A sentence that has a registry tool doing work now."""

    mention: Mention
    doc: TextDoc
    anchor: TextSpanAnchor
    clause: str
    headline: bool
    #: The tool itself is named as working: the work cue is in its own clause and the sentence
    #: does not report a service ending. "Google Jules went read-only, so our team moved to
    #: Antigravity" agrees with Google's notice and gives the work to Antigravity.
    working: bool


def work_claims(view: PostView) -> Iterator[WorkClaim]:
    for doc in view.docs:
        for sentence in view.sentences(doc):
            if PAST_CUE.search(sentence.text) or not WORK_CUE.search(sentence.text):
                continue
            ending = RETIREMENT_CUE.search(sentence.text) is not None
            mentions = view.matcher.find(sentence.text)
            if not mentions:
                continue
            anchor = view.sentence_span(doc, sentence)
            headline = view.is_headline(doc, sentence)
            phrase_end = clause_end = 0
            working = False
            clause = ""
            aliases: set[str] = set()
            for mention in mentions:
                if mention.start >= phrase_end:
                    phrase, phrase_end = _clause(sentence.text, mention, _PHRASE_STOP)
                    working = not ending and WORK_CUE.search(phrase) is not None
                if mention.start >= clause_end:
                    clause, clause_end = _clause(sentence.text, mention, _CLAUSE_STOP)
                    aliases.clear()
                # Repeating the same name in one clause supplies no new evidence.
                if mention.alias in aliases:
                    continue
                aliases.add(mention.alias)
                yield WorkClaim(
                    mention=mention,
                    doc=doc,
                    anchor=anchor,
                    clause=clause,
                    headline=headline,
                    working=working,
                )


def retired_tool_findings(view: PostView) -> list[Finding]:
    """A tool named as doing work on a day its vendor had made it read-only or shut it down."""
    findings: list[Finding] = []
    working = (claim for claim in work_claims(view) if claim.working)
    for entry_id, claims in _by_entry(working).items():
        entry = view.registry.get(entry_id)
        retired = _retired_status(view, entry)
        if retired is None:
            continue
        holder, event = retired
        findings.append(_retired_finding(view, entry, holder, event, claims))
    return findings


def _retired_status(view: PostView, entry: ToolEntry) -> tuple[ToolEntry, StatusEvent] | None:
    event = entry.status_on(view.claim_day, audit_date=view.audit_date)
    if event is None:
        return None
    if event.status in RETIRED_STATES:
        return entry, event
    if event.status is ToolStatus.MERGED and event.successor is not None:
        successor = view.registry.get(event.successor)
        later = successor.status_on(view.claim_day, audit_date=view.audit_date)
        if later is not None and later.status in RETIRED_STATES:
            return successor, later
    return None


def _retired_finding(
    view: PostView,
    entry: ToolEntry,
    holder: ToolEntry,
    event: StatusEvent,
    claims: list[WorkClaim],
) -> Finding:
    status = _STATUS_WORDS.get(event.status, event.status.value)
    evidence: list[EvidenceAnchor] = [c.anchor for c in claims[:_MAX_CLAIM_ANCHORS]]
    evidence.append(
        registry_anchor(holder, f"status_timeline[{holder.timeline_index(event)}]", event)
    )
    if holder is not entry:
        merged = entry.status_on(view.claim_day, audit_date=view.audit_date)
        if merged is not None:
            evidence.append(
                registry_anchor(entry, f"status_timeline[{entry.timeline_index(merged)}]", merged)
            )
    announced = [
        e
        for e in holder.status_timeline
        if e.scheduled and e.known_by(view.audit_date) and e.in_effect_from() > view.claim_day
    ]
    evidence.extend(
        registry_anchor(holder, f"status_timeline[{holder.timeline_index(future)}]", future)
        for future in announced
    )
    plain = any(not c.mention.contextual for c in claims)
    confidence = (0.93 if plain else 0.9) if view.dated else 0.75
    day = view.claim_day.isoformat()
    when = (
        f"The post, dated {day}, describes {entry.name} doing work"
        if view.dated
        else (
            f"The post carries no date, so it was read as of the audit date {day}. It "
            f"describes {entry.name} doing work"
        )
    )
    via = f" ({entry.name} was merged into {holder.name})" if holder is not entry else ""
    lines = [
        f"{when}: “{truncate(claims[0].anchor.quote, 200)}”.",
        f"According to the vendor's notice, {holder.name}{via} was {status} on {day}.",
        _attribution(holder, event),
        "A tool in that state does not run new work, so the description does not match the notice.",
    ]
    lines += [_attribution(holder, future) for future in announced]
    lines.append(
        f"Registry facts as of {view.registry.as_of.isoformat()}. Flag for human review: the "
        "post may describe an earlier period."
    )
    return make_finding(
        engine=EngineId.SOCIAL,
        detector=RETIRED_DETECTOR,
        title=f"{entry.name} named as working after it became {status}",
        claim_text=truncate(claims[0].anchor.quote, 300),
        impact=_impact(claims),
        verdict=Verdict.FABRICATED_OR_ANACHRONISM,
        basis=Basis.REGISTRY,
        confidence=confidence,
        explanation=" ".join(lines),
        evidence=evidence,
        claim_anchors=[c.anchor for c in claims[:_MAX_CLAIM_ANCHORS]],
        tags=[FindingTag.RETIRED_TOOL],
        trace={
            "entry": entry.id,
            "status_holder": holder.id,
            "status": event.status.value,
            "effective": event.in_effect_from().isoformat(),
            "claim_day": view.claim_day.isoformat(),
            "post_dated": view.dated,
            "aliases": [*sorted({c.mention.alias for c in claims})],
        },
        key=f"{entry.id}|{view.claim_day.isoformat()}",
    )


def capability_findings(view: PostView) -> list[Finding]:
    """A tool credited with an ability its vendor does not document (or rules out)."""
    findings: list[Finding] = []
    seen: set[tuple[str, str]] = set()
    for claim in work_claims(view):
        entry = claim.mention.entry
        for cue_id, pattern in CAPABILITY_CUES.items():
            cue = pattern.search(claim.clause)
            capability = entry.capability(CapabilityId(cue_id))
            if cue is None or capability is None or (entry.id, cue_id) in seen:
                continue
            if capability.support not in (Support.UNDOCUMENTED, Support.NOT_AVAILABLE):
                continue
            seen.add((entry.id, cue_id))
            findings.append(_capability_finding(view, claim, capability, cue.group(0)))
        if not claim.working:
            continue
        for event in entry.restrictions_on(view.claim_day, audit_date=view.audit_date):
            terms = [t for t in event.applies_to if t.casefold() in claim.clause.casefold()]
            if terms and (entry.id, "restricted") not in seen:
                seen.add((entry.id, "restricted"))
                findings.append(_restricted_finding(view, claim, event, terms))
    return findings


def _capability_finding(
    view: PostView, claim: WorkClaim, capability: Capability, cue: str
) -> Finding:
    entry = claim.mention.entry
    capability_id = capability.id
    index = entry.capabilities.index(capability)
    ruled_out = capability.support is Support.NOT_AVAILABLE
    ability = capability_id.value.replace("_", " ")
    scope = f" Documented scope: {capability.scope}." if capability.scope else ""
    explanation = (
        f"The post credits {entry.name} with “{cue}” ({ability}): "
        f"“{truncate(claim.anchor.quote, 200)}”. {entry.vendor}'s documentation "
        f"({capability.source_url}, checked {capability.as_of.isoformat()}) "
        + (
            "states that this is not available."
            if ruled_out
            else f"does not describe this ability: “{capability.quote}”."
        )
        + scope
        + " The post shows no configuration, log or output of it doing so. Not corroborated as "
        f"of {view.audit_date.isoformat()}; flag for human review."
    )
    return make_finding(
        engine=EngineId.SOCIAL,
        detector=CAPABILITY_DETECTOR,
        title=f"{entry.name} credited with an undocumented ability ({ability})"
        if not ruled_out
        else f"{entry.name} credited with an ability its vendor rules out ({ability})",
        claim_text=truncate(claim.anchor.quote, 300),
        impact=_impact([claim]),
        verdict=Verdict.CONTRADICTED_BY_SOURCE if ruled_out else Verdict.UNVERIFIED_BOAST,
        basis=Basis.REGISTRY,
        confidence=0.85 if ruled_out else 0.75,
        explanation=explanation,
        evidence=[claim.anchor, registry_anchor(entry, f"capabilities[{index}]", capability)],
        claim_anchors=[claim.anchor],
        tags=[FindingTag.CAPABILITY_MISMATCH],
        trace={"entry": entry.id, "capability": capability_id.value, "cue": cue},
        key=f"{entry.id}|{capability_id.value}",
    )


def _restricted_finding(
    view: PostView, claim: WorkClaim, event: StatusEvent, terms: list[str]
) -> Finding:
    entry = claim.mention.entry
    plan = ", ".join(terms)
    explanation = (
        f"The post (claim date {view.claim_day.isoformat()}) has {entry.name} working on "
        f"“{plan}”: “{truncate(claim.anchor.quote, 200)}”. {_attribution(entry, event)} "
        "Flag for human review."
    )
    return make_finding(
        engine=EngineId.SOCIAL,
        detector=CAPABILITY_DETECTOR,
        title=f"{entry.name} used on a plan its vendor had stopped serving",
        claim_text=truncate(claim.anchor.quote, 300),
        impact=_impact([claim]),
        verdict=Verdict.CONTRADICTED_BY_SOURCE,
        basis=Basis.REGISTRY,
        confidence=0.85 if view.dated else 0.7,
        explanation=explanation,
        evidence=[
            claim.anchor,
            registry_anchor(entry, f"status_timeline[{entry.timeline_index(event)}]", event),
        ],
        claim_anchors=[claim.anchor],
        tags=[FindingTag.CAPABILITY_MISMATCH],
        trace={"entry": entry.id, "applies_to": [*terms], "effective": str(event.effective)},
        key=f"{entry.id}|restricted|{plan}",
    )


def _attribution(entry: ToolEntry, event: StatusEvent) -> str:
    """The vendor's statement, worded as an announcement when it was scheduled."""
    if event.scheduled and event.published is not None and event.effective is not None:
        return (
            f"{entry.vendor} announced on {event.published.isoformat()} that {entry.name} "
            f"would be {_STATUS_WORDS.get(event.status, event.status.value)} from "
            f"{event.effective.isoformat()}: “{event.quote}” ({event.source_url})."
        )
    published = f" ({event.published.isoformat()})" if event.published else ""
    return f"{entry.vendor}{published}: “{event.quote}” ({event.source_url})."


def _impact(claims: list[WorkClaim]) -> ImpactTier:
    if any(claim.headline for claim in claims):
        return ImpactTier.CORE_THESIS
    return ImpactTier.SUPPORTING_DETAIL


def _by_entry(claims: Iterator[WorkClaim]) -> dict[str, list[WorkClaim]]:
    grouped: dict[str, list[WorkClaim]] = {}
    for claim in claims:
        grouped.setdefault(claim.mention.entry_id, []).append(claim)
    return grouped


def _clause(text: str, mention: Mention, stop: re.Pattern[str]) -> tuple[str, int]:
    """Clause around a mention and the boundary where the next search can start."""
    start = mention.start
    while start > 0 and not stop.match(text, start - 1):
        start -= 1
    boundary = stop.search(text, mention.end)
    end = boundary.start() if boundary else len(text)
    return text[start:end], end
