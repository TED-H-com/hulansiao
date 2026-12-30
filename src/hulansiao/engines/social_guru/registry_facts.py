"""People-facing views of the bundled AI tool registry, behind `hulansiao registry list|show`.

`list_tools` answers "what was each tool's status on this day" the way the guru-post checks
ask it (`ToolEntry.status_on` and `restrictions_on` with the audit date), so a statement only
counts once it was public. An event that had not taken effect when its quote was checked
(scheduled, or effective after its as_of) is always worded as the vendor's announcement,
never as an observed status. `sourced_facts` lists every quoted fact of a tool under the field
path reports cite ("registry jules.status_timeline[2]").
"""

from __future__ import annotations

import datetime as dt
import difflib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from hulansiao.core.errors import NotFoundError
from hulansiao.engines.social_guru.registry import (
    DatedFact,
    Misconception,
    Registry,
    SourcedFact,
    StatusEvent,
    SupportFact,
    ToolEntry,
    ToolStatus,
    alias_key,
)

#: Closest ids a hint names for an unknown id.
CLOSEST_IDS: Final = 3
_LIST_HINT: Final = "List every id with `hulansiao registry list`."
_SUCCESSOR_WORD: Final = {ToolStatus.RENAMED: "to", ToolStatus.MERGED: "into"}


@dataclass(frozen=True)
class FactRef:
    """One quoted fact of a registry entry under the field path reports cite.

    `summary` says what the fact states in a few words; `notes` are the longer lines a full
    listing adds (whom a restriction applies to, the registry's note on an event).
    """

    entry: ToolEntry
    field: str
    fact: SourcedFact
    summary: str
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {"field": self.field, "summary": self.summary, **self.fact.model_dump(mode="json")}


def is_announcement(event: StatusEvent) -> bool:
    """Whether the event had not taken effect when its quote was checked, so it is the
    vendor's announcement rather than an observed status."""
    return event.scheduled or event.in_effect_from() > event.as_of


def status_phrase(event: StatusEvent) -> str:
    """`read-only from 2026-11-12`, or `discontinued from 2026-12-31 (announced 2026-10-29)`."""
    words = event.status.value.replace("_", "-")
    successor = event.successor_name or event.successor
    if successor is not None and event.status in _SUCCESSOR_WORD:
        words += f" {_SUCCESSOR_WORD[event.status]} {successor}"
    if event.applies_to:
        words += " for some plans or users"
    if event.effective is None:
        return f"{words} (no date given; on record from {event.as_of.isoformat()})"
    phrase = f"{words} from {event.effective.isoformat()}"
    if not is_announcement(event):
        return phrase
    published = f" {event.published.isoformat()}" if event.published is not None else ""
    return f"{phrase} (announced{published})"


def event_ref(entry: ToolEntry, event: StatusEvent) -> FactRef:
    return _event_ref(entry, entry.timeline_index(event), event)


def _event_ref(entry: ToolEntry, index: int, event: StatusEvent) -> FactRef:
    notes: list[str] = []
    if event.applies_to:
        notes.append(f"applies to: {', '.join(event.applies_to)}")
    if event.note:
        notes.append(f"note: {event.note}")
    return FactRef(entry, f"status_timeline[{index}]", event, status_phrase(event), tuple(notes))


def _dated(kind: str, fact: DatedFact) -> str:
    """`launch 2025-05-20 (public beta)`; a label that only repeats the kind is left out."""
    text = f"{kind} {fact.date.isoformat()}"
    if fact.label.casefold() not in kind.casefold():
        text += f" ({fact.label})"
    return text + (" (announced)" if fact.date > fact.as_of else "")


def _support(kind: str, fact: SupportFact) -> str:
    scope = f" ({fact.scope})" if fact.scope else ""
    return f"{kind}: {fact.support.value}{scope}"


def _misconception(fact: Misconception) -> str:
    return f"misconception: {fact.claim} Correction: {fact.correction}"


def sourced_facts(entry: ToolEntry) -> tuple[FactRef, ...]:
    """Every quoted fact of an entry in file order: launch, read-only or sunset date, status
    timeline, public autonomous API, capabilities and common misconceptions."""
    refs: list[FactRef] = []
    if entry.launch_date is not None:
        refs.append(
            FactRef(entry, "launch_date", entry.launch_date, _dated("launch", entry.launch_date))
        )
    sunset = entry.sunset_or_readonly_date
    if sunset is not None:
        refs.append(
            FactRef(entry, "sunset_or_readonly_date", sunset, _dated("read-only or sunset", sunset))
        )
    refs.extend(_event_ref(entry, i, event) for i, event in enumerate(entry.status_timeline))
    api = entry.has_public_autonomous_api
    if api is not None:
        refs.append(
            FactRef(entry, "has_public_autonomous_api", api, _support("public autonomous API", api))
        )
    refs.extend(
        FactRef(entry, f"capabilities[{i}]", item, _support(f"capability {item.id.value}", item))
        for i, item in enumerate(entry.capabilities)
    )
    refs.extend(
        FactRef(entry, f"common_misconceptions[{i}]", item, _misconception(item))
        for i, item in enumerate(entry.common_misconceptions)
    )
    return tuple(refs)


def _public[F: SourcedFact](fact: F | None, audit_date: dt.date) -> F | None:
    """The fact when it was public on the audit date (published, else checked, by then)."""
    if fact is None:
        return None
    stated = fact.published if fact.published is not None else fact.as_of
    return fact if stated <= audit_date else None


@dataclass(frozen=True)
class ToolSummary:
    """One tool on one day, from the statements that were public on the audit date."""

    entry: ToolEntry
    #: The general status in effect on the day, if the registry has one.
    status: FactRef | None
    #: Plan- or audience-specific restrictions in effect on the day.
    restrictions: tuple[FactRef, ...]
    #: Status events that take effect after the day.
    upcoming: tuple[FactRef, ...]
    sunset: DatedFact | None
    #: Whether the vendor documents an API for unattended use (not tied to a day).
    api: SupportFact | None

    @property
    def status_text(self) -> str:
        parts = [self.status.summary if self.status is not None else "no status on record"]
        parts.extend(ref.summary for ref in self.restrictions)
        parts.extend(f"next: {ref.summary}" for ref in self.upcoming)
        return "; ".join(parts)

    @property
    def sunset_text(self) -> str:
        if self.sunset is None:
            return ""
        announced = " (announced)" if self.sunset.date > self.sunset.as_of else ""
        return f"{self.sunset.date.isoformat()}{announced}"

    @property
    def api_text(self) -> str:
        return "" if self.api is None else self.api.support.value

    def as_dict(self) -> dict[str, object]:
        entry = self.entry
        return {
            "id": entry.id,
            "name": entry.name,
            "vendor": entry.vendor,
            "category": entry.category,
            "status_text": self.status_text,
            "status": None if self.status is None else self.status.as_dict(),
            "restrictions": [ref.as_dict() for ref in self.restrictions],
            "upcoming": [ref.as_dict() for ref in self.upcoming],
            "sunset_or_readonly_date": (
                None if self.sunset is None else self.sunset.model_dump(mode="json")
            ),
            "has_public_autonomous_api": (
                None if self.api is None else self.api.model_dump(mode="json")
            ),
        }


def summarize(entry: ToolEntry, day: dt.date, *, audit_date: dt.date) -> ToolSummary:
    """The tool on `day`, using only statements public on `audit_date`."""
    status = entry.status_on(day, audit_date=audit_date)
    upcoming = [
        event
        for event in entry.status_timeline
        if event.known_by(audit_date) and event.in_effect_from() > day
    ]
    return ToolSummary(
        entry=entry,
        status=None if status is None else event_ref(entry, status),
        restrictions=tuple(
            event_ref(entry, event) for event in entry.restrictions_on(day, audit_date=audit_date)
        ),
        upcoming=tuple(event_ref(entry, event) for event in upcoming),
        sunset=_public(entry.sunset_or_readonly_date, audit_date),
        api=entry.has_public_autonomous_api,
    )


@dataclass(frozen=True)
class ToolListing:
    """Every registry tool on one day."""

    day: dt.date
    audit_date: dt.date
    registry_as_of: dt.date
    tools: tuple[ToolSummary, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "date": self.day.isoformat(),
            "audit_date": self.audit_date.isoformat(),
            "registry_as_of": self.registry_as_of.isoformat(),
            "count": len(self.tools),
            "tools": [tool.as_dict() for tool in self.tools],
        }


def list_tools(registry: Registry, day: dt.date, *, audit_date: dt.date) -> ToolListing:
    """Every tool's status on `day`, as known on `audit_date`."""
    tools = tuple(summarize(entry, day, audit_date=audit_date) for entry in registry.entries)
    return ToolListing(day=day, audit_date=audit_date, registry_as_of=registry.as_of, tools=tools)


def closest_ids(registry: Registry, wanted: str, *, limit: int = CLOSEST_IDS) -> list[str]:
    """The registry ids nearest to `wanted`, compared with every id, name and alias."""
    owners: dict[str, str] = {}
    for entry in registry.entries:
        for name in (entry.id, entry.name, *entry.all_names):
            owners.setdefault(alias_key(name), entry.id)
    close = difflib.get_close_matches(alias_key(wanted), owners, n=len(owners), cutoff=0.6)
    return list(dict.fromkeys(owners[name] for name in close))[:limit]


def select_entries(registry: Registry, wanted: Sequence[str]) -> tuple[ToolEntry, ...]:
    """The entries with these ids, in the order given; every entry when none is given.

    Ids are compared without surrounding spaces or case. Raises NotFoundError (exit code 2)
    naming the closest ids of each unknown one.
    """
    if not wanted:
        return registry.entries
    by_id = {entry.id: entry for entry in registry.entries}
    chosen: dict[str, ToolEntry] = {}
    unknown: list[str] = []
    for raw in wanted:
        key = raw.strip().casefold()
        if key in by_id:
            chosen[key] = by_id[key]
        elif raw.strip() not in unknown:
            unknown.append(raw.strip())
    if unknown:
        raise _unknown(registry, unknown)
    return tuple(chosen.values())


def _unknown(registry: Registry, unknown: Sequence[str]) -> NotFoundError:
    noun = "id" if len(unknown) == 1 else "ids"
    suggestions = {name: closest_ids(registry, name) for name in unknown}
    if len(unknown) == 1:
        close = ", ".join(suggestions[unknown[0]])
    else:
        close = "; ".join(f"{name} -> {', '.join(ids)}" for name, ids in suggestions.items() if ids)
    hint = f"Closest ids: {close}. {_LIST_HINT}" if close else _LIST_HINT
    return NotFoundError(
        f"the AI tool registry has no entry with {noun} {', '.join(unknown)}", hint=hint
    )
