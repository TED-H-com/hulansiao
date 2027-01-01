"""Typed loader and queries for the bundled AI tool registry (hulansiao/data/ai_tool_registry.yaml).

The registry is validated when it is loaded: every dated fact must quote the vendor's page and
carry an as_of date no later than the registry's own, scheduled events must lie in the future
of their announcement, and aliases must not collide between tools. Status questions are always
asked for a day *and* the audit date, so an announcement published after the audit date is
never used against a post (AGENTS.md rule 5).
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from bisect import bisect_left
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from importlib import resources
from itertools import groupby
from typing import Annotated, Final, Literal

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from hulansiao.core.errors import ConfigError
from hulansiao.core.models import RegistryAnchor

REGISTRY_FORMAT: Final = "hulansiao.ai_tool_registry/1"
REGISTRY_PACKAGE: Final = "hulansiao.data"
REGISTRY_FILE: Final = "ai_tool_registry.yaml"
_ID = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
_MAX_QUOTE: Final = 400


class ToolStatus(StrEnum):
    PREVIEW = "preview"
    BETA = "beta"
    ACTIVE = "active"
    RESTRICTED = "restricted"
    RENAMED = "renamed"
    MERGED = "merged"
    READ_ONLY = "read_only"
    DISCONTINUED = "discontinued"


#: A tool in one of these states cannot be running new work for anyone.
RETIRED_STATES: Final = frozenset({ToolStatus.READ_ONLY, ToolStatus.DISCONTINUED})


class Support(StrEnum):
    DOCUMENTED = "documented"
    PARTIAL = "partial"
    UNDOCUMENTED = "undocumented"
    NOT_AVAILABLE = "not_available"


class CapabilityId(StrEnum):
    PUBLIC_API = "public_api"
    UNATTENDED_OPERATION = "unattended_operation"
    ORCHESTRATE_AGENTS = "orchestrate_agents"
    SCHEDULED_RUNS = "scheduled_runs"
    MCP_SERVER = "mcp_server"
    HEADLESS_CLI = "headless_cli"


def _https_url(value: str) -> str:
    if not value.startswith("https://") or any(ch.isspace() for ch in value):
        raise ValueError(f"source_url must be an https URL without spaces, not {value!r}")
    return value


def _single_line(value: str) -> str:
    if value != value.strip() or "\n" in value:
        raise ValueError("quote must be a single trimmed line copied from the source")
    return value


def _slug(value: str) -> str:
    if not _ID.match(value):
        raise ValueError(f"registry id {value!r} must be a lowercase slug")
    return value


HttpsUrl = Annotated[str, AfterValidator(_https_url)]
VerbatimQuote = Annotated[
    str, Field(min_length=1, max_length=_MAX_QUOTE), AfterValidator(_single_line)
]
Slug = Annotated[str, AfterValidator(_slug)]


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SourcedFact(_Strict):
    """A statement taken verbatim from the vendor's own page."""

    source_url: HttpsUrl
    quote: VerbatimQuote
    as_of: dt.date
    published: dt.date | None = None


class DatedFact(SourcedFact):
    date: dt.date
    label: str = Field(min_length=1)


class StatusEvent(SourcedFact):
    status: ToolStatus
    effective: dt.date | None
    scheduled: bool = False
    applies_to: tuple[str, ...] = ()
    successor: str | None = None
    successor_name: str | None = None
    note: str = ""

    def in_effect_from(self) -> dt.date:
        """First day the status holds; undated statements only hold from the day they were read."""
        return self.effective if self.effective is not None else self.as_of

    def known_by(self, audit_date: dt.date) -> bool:
        """Whether this statement was public on the audit date."""
        stated = self.published if self.published is not None else self.as_of
        return stated <= audit_date


class SupportFact(SourcedFact):
    support: Support
    scope: str = ""


class Capability(SupportFact):
    id: CapabilityId


class Misconception(SourcedFact):
    claim: str = Field(min_length=1)
    correction: str = Field(min_length=1)


class ToolEntry(_Strict):
    id: Slug
    name: str = Field(min_length=1)
    vendor: str = Field(min_length=1)
    category: Literal[
        "coding_agent",
        "research_assistant",
        "chat_assistant",
        "general_agent",
        "automation_platform",
    ]
    aliases: tuple[str, ...] = ()
    aliases_zh: tuple[str, ...] = ()
    context_aliases: tuple[str, ...] = ()
    launch_date: DatedFact | None = None
    sunset_or_readonly_date: DatedFact | None = None
    status_timeline: tuple[StatusEvent, ...] = ()
    has_public_autonomous_api: SupportFact | None = None
    capabilities: tuple[Capability, ...] = ()
    common_misconceptions: tuple[Misconception, ...] = ()

    @property
    def all_names(self) -> tuple[str, ...]:
        return (*self.aliases, *self.aliases_zh, *self.context_aliases)

    def capability(self, capability: CapabilityId) -> Capability | None:
        for item in self.capabilities:
            if item.id is capability:
                return item
        return None

    def status_on(self, day: dt.date, *, audit_date: dt.date) -> StatusEvent | None:
        """The general status in effect on `day`, using only statements public by `audit_date`."""
        best: StatusEvent | None = None
        for event in self.status_timeline:
            if event.applies_to or not event.known_by(audit_date):
                continue
            if event.in_effect_from() <= day and (
                best is None or event.in_effect_from() >= best.in_effect_from()
            ):
                best = event
        return best

    def restrictions_on(self, day: dt.date, *, audit_date: dt.date) -> tuple[StatusEvent, ...]:
        """Plan- or audience-specific restrictions in effect on `day`."""
        return tuple(
            event
            for event in self.status_timeline
            if event.applies_to and event.known_by(audit_date) and event.in_effect_from() <= day
        )

    def timeline_index(self, event: StatusEvent) -> int:
        return self.status_timeline.index(event)


class Registry(_Strict):
    format: Literal["hulansiao.ai_tool_registry/1"]
    as_of: dt.date
    entries: tuple[ToolEntry, ...] = Field(min_length=1)

    def get(self, entry_id: str) -> ToolEntry:
        for entry in self.entries:
            if entry.id == entry_id:
                return entry
        raise KeyError(entry_id)


# --------------------------------------------------------------------------- consistency


def registry_problems(registry: Registry) -> Iterator[str]:
    """Rules between fields, entries and the registry date that the schema cannot express.

    Each problem names where it is ("jules.status_timeline.2: ..."). The loader rejects a
    registry with any problem, so the queries below can rely on these rules.
    """
    ids = [entry.id for entry in registry.entries]
    if len(ids) != len(set(ids)):
        yield "entries: registry ids must be unique"
    known = set(ids)
    seen: dict[str, str] = {}
    for entry in registry.entries:
        yield from _entry_problems(entry, registry.as_of, known)
        for name in entry.all_names:
            key = alias_key(name)
            if key in seen and seen[key] != entry.id:
                yield f"{entry.id}: alias {name!r} is used by {seen[key]} and {entry.id}"
            seen[key] = entry.id


def _entry_problems(entry: ToolEntry, as_of: dt.date, known: set[str]) -> Iterator[str]:
    if not entry.all_names:
        yield f"{entry.id}: has no names to match"
    for where, fact in _facts(entry):
        if fact.published is not None and fact.published > fact.as_of:
            yield f"{entry.id}.{where}: published must not be after as_of"
        if fact.as_of > as_of:
            yield f"{entry.id}.{where}: a fact is checked after the registry as_of {as_of}"
    for index, event in enumerate(entry.status_timeline):
        for problem in _event_problems(event, known):
            yield f"{entry.id}.status_timeline.{index}: {problem}"
    effective = [e.effective for e in entry.status_timeline if e.effective is not None]
    if effective != sorted(effective):
        yield f"{entry.id}: status_timeline must be in effective-date order"
    capabilities = [c.id for c in entry.capabilities]
    if len(capabilities) != len(set(capabilities)):
        yield f"{entry.id}: lists a capability twice"
    yield from _sunset_problems(entry)


def _event_problems(event: StatusEvent, known: set[str]) -> Iterator[str]:
    if event.scheduled:
        if event.effective is None or event.published is None:
            yield "a scheduled event needs both effective and published dates"
        elif event.effective <= event.published:
            yield "a scheduled event must take effect after it was announced"
    if event.status is ToolStatus.RESTRICTED and not event.applies_to:
        yield "a restricted event must say whom it applies to (applies_to)"
    if event.applies_to and event.status is not ToolStatus.RESTRICTED:
        yield "applies_to is only meaningful for restricted events"
    if event.successor is not None and event.successor not in known:
        yield f"unknown successor {event.successor!r}"


def _sunset_problems(entry: ToolEntry) -> Iterator[str]:
    retired = [
        e
        for e in entry.status_timeline
        if e.status in RETIRED_STATES and e.effective is not None and not e.applies_to
    ]
    if entry.sunset_or_readonly_date is None:
        if retired:
            yield f"{entry.id}: has a dated retired status but no sunset_or_readonly_date"
    elif not retired:
        yield f"{entry.id}: has a sunset date but no retired status event"
    elif retired[0].effective != entry.sunset_or_readonly_date.date:
        yield f"{entry.id}: sunset_or_readonly_date must equal the first retired event date"


def _facts(entry: ToolEntry) -> Iterator[tuple[str, SourcedFact]]:
    """Every sourced fact of an entry with its field path."""
    if entry.launch_date is not None:
        yield "launch_date", entry.launch_date
    if entry.sunset_or_readonly_date is not None:
        yield "sunset_or_readonly_date", entry.sunset_or_readonly_date
    for index, event in enumerate(entry.status_timeline):
        yield f"status_timeline.{index}", event
    if entry.has_public_autonomous_api is not None:
        yield "has_public_autonomous_api", entry.has_public_autonomous_api
    for index, capability in enumerate(entry.capabilities):
        yield f"capabilities.{index}", capability
    for index, misconception in enumerate(entry.common_misconceptions):
        yield f"common_misconceptions.{index}", misconception


def alias_key(name: str) -> str:
    return unicodedata.normalize("NFKC", name).casefold().strip()


def parse_registry(text: str, *, source: str = REGISTRY_FILE) -> Registry:
    """Parse and validate registry YAML; any problem is a ConfigError naming the source.

    The schema is checked first, then the consistency rules of `registry_problems`.
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{source} is not valid YAML: {exc}") from exc
    try:
        registry = Registry.model_validate(data)
    except ValidationError as exc:
        raise _invalid(source, exc.error_count(), _first_error(exc)) from exc
    problems = list(registry_problems(registry))
    if problems:
        raise _invalid(source, len(problems), problems[0])
    return registry


def _invalid(source: str, count: int, first: str) -> ConfigError:
    return ConfigError(
        f"{source} failed validation: {count} problem(s); first: {first}",
        hint="Every dated fact needs source_url, a verbatim quote and as_of.",
    )


def _first_error(exc: ValidationError) -> str:
    error = exc.errors()[0]
    where = ".".join(str(part) for part in error.get("loc", ()))
    return f"{where}: {error.get('msg', '')}"


@cache
def load_registry() -> Registry:
    """The registry bundled with the package (validated once per process)."""
    text = resources.files(REGISTRY_PACKAGE).joinpath(REGISTRY_FILE).read_text(encoding="utf-8")
    return parse_registry(text)


def registry_anchor(entry: ToolEntry, field: str, fact: SourcedFact) -> RegistryAnchor:
    return RegistryAnchor(
        entry_id=entry.id,
        field=field,
        as_of=fact.as_of,
        source_url=fact.source_url,
        quote=fact.quote,
    )


# --------------------------------------------------------------------------- matching

_ALNUM = r"0-9A-Za-z"
AI_CONTEXT: Final = re.compile(
    r"(?<![A-Za-z])(?:AI|A\.I\.|LLM|GPT|MCP|API|SaaS|agents?|bots?|copilots?|prompts?|"
    r"automation|workflows?|models?|tools?|coding|code|deploy\w*|assistants?|employees?|"
    r"departments?)(?![A-Za-z])|人工智慧|人工智能|智能體|智能体|代理|機器人|模型|自動化|"
    r"工作流|提示詞|員工|部門|工具|程式|部署|助理|助手|外掛",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Mention:
    entry: ToolEntry
    alias: str
    start: int
    end: int
    contextual: bool

    @property
    def entry_id(self) -> str:
        return self.entry.id


class ToolMatcher:
    """Finds registry tools in free text. Longer names win over shorter ones at one position."""

    def __init__(self, registry: Registry) -> None:
        self._lookup: dict[str, tuple[ToolEntry, bool]] = {}
        plain: list[str] = []
        contextual: list[str] = []
        for entry in registry.entries:
            for name in (*entry.aliases, *entry.aliases_zh):
                self._lookup[alias_key(name)] = (entry, False)
                plain.append(name)
            for name in entry.context_aliases:
                self._lookup[alias_key(name)] = (entry, True)
                contextual.append(name)
        self._plain = _alternation(plain, ignore_case=True)
        self._context = _alternation(contextual, ignore_case=False)

    def find(self, text: str, *, context: bool | None = None) -> list[Mention]:
        """Mentions in source order.

        Context aliases (common words and personal names) count when `context` is True, or,
        when it is None, when the same sentence has an AI cue or another tool mention.
        """
        plain = [self._mention(m, contextual=False) for m in self._plain.finditer(text)]
        if context is False:
            return plain
        candidates: list[Mention] = []
        index = 0
        for match in self._context.finditer(text):
            # Both regex iterators advance in source order. Each plain alias
            # can overlap a longer name only until that name has ended.
            while index < len(plain) and plain[index].end <= match.start():
                index += 1
            if index < len(plain) and plain[index].start < match.end():
                continue
            candidates.append(self._mention(match, contextual=True))
        if not candidates:
            return plain
        if context is None:
            candidates = list(_in_context(text, plain, candidates))
        return sorted(plain + candidates, key=lambda m: m.start)

    def _mention(self, match: re.Match[str], *, contextual: bool) -> Mention:
        entry, _ = self._lookup[alias_key(match.group(0))]
        return Mention(entry, match.group(0), match.start(), match.end(), contextual)


def _alternation(names: Sequence[str], *, ignore_case: bool) -> re.Pattern[str]:
    ordered = sorted(dict.fromkeys(names), key=len, reverse=True)
    if not ordered:
        return re.compile(r"(?!x)x")
    body = "|".join(re.escape(name) for name in ordered)
    # The registry's case-insensitive aliases use ASCII Latin letters. Unicode
    # IGNORECASE also matches dotted/dotless I that have different lookup keys.
    flags = re.IGNORECASE | re.ASCII if ignore_case else 0
    return re.compile(rf"(?<![{_ALNUM}])(?:{body})(?![{_ALNUM}])", flags)


_SENTENCE_STOP = re.compile(r"[。！？!?\n]|\.(?=\s)")


def _in_context(text: str, plain: list[Mention], candidates: list[Mention]) -> Iterator[Mention]:
    """Index tool IDs and scan for AI cues once per sentence, even in long OCR runs."""
    stops = [match.start() for match in _SENTENCE_STOP.finditer(text)]
    stops.append(len(text))
    tools: dict[int, set[str]] = {}
    for item in plain:
        tools.setdefault(bisect_left(stops, item.start), set()).add(item.entry_id)
    for sentence, group in groupby(candidates, key=lambda m: bisect_left(stops, m.start)):
        start = stops[sentence - 1] + 1 if sentence else 0
        end = stops[sentence]
        cue = AI_CONTEXT.search(text, start, end)
        known = tools.get(sentence, set())
        for mention in group:
            other_tool = len(known) > 1 or bool(known and mention.entry_id not in known)
            if not other_tool:
                if cue is None:
                    # Masking a name can expose the word boundary in A.I.Cursor.
                    if not AI_CONTEXT.search(text, max(start, mention.start - 4), mention.start):
                        continue
                elif cue.start() < mention.end and mention.start < cue.end():
                    # An alias such as "Copilot" cannot be its own AI context.
                    window = text[start : mention.start] + " " + text[mention.end : end]
                    if not AI_CONTEXT.search(window):
                        continue
            known.add(mention.entry_id)
            yield mention
