"""Shell scripts as CI services run them: what each command does and whether its failure
can fail the job.

A logical line is tokenised with shlex and parsed into and-or lists of pipelines of simple
commands, including ( ) and { } groups; `bash -c '...'`, `eval`, `docker run IMAGE CMD`,
`find -exec` and `xargs CMD` are followed into the command they run. Every simple command
gets a role from `commands`.

A script is then evaluated in one scenario: every test and unknown command fails, every
print, setup and non-test command succeeds. The shell options the CI service starts the
script with (set -e, pipefail) and any `set` commands in the script are followed. A failing
command is

* swallowed when the script still succeeds: `pytest || true`, `npm test || echo failed`,
  `pytest | tee log` without pipefail, `pytest` followed by `echo done` under `set +e`;
* guarded when its failure does not stop the script and the outcome is not known: an if or
  while condition, a command before `&&` (set -e does not stop there), unknown statuses;
* strict otherwise: its failure fails the script.

PowerShell and cmd steps fail on the status of the last program that set one; echo and other
built-ins keep it. There a failure followed by other commands is guarded, not swallowed,
unless the script ends with `exit 0`.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import Final

from hulansiao.engines.repo_forensics.commands import Call, Nested, Role, resolve


@dataclass(frozen=True)
class Part:
    """One simple command of a line.

    For TEST and OTHER parts, `swallowed` says why the script succeeds even when the part
    fails ("is in `pytest || true`, which succeeds even when it fails") and `guarded` why its
    failure may not fail the script ("is an if or while condition"). Both empty: a failure
    fails the script.
    """

    role: Role
    tool: str
    text: str
    swallowed: str = ""
    guarded: str = ""


@dataclass(frozen=True)
class ShellLine:
    parts: tuple[Part, ...]
    #: False when part of the line could not be parsed (unbalanced quotes, size limits).
    complete: bool = True


# --------------------------------------------------------------------------- tokens and parse


_PUNCTUATION: Final = "();<>|&"
_OPERATORS: Final = (
    "<<<", "<<-", "&>>", "&&", "||", ";;", "|&", ">>", "<<", ">&", "<&", "&>", ">|", "<>",
    "(", ")", ";", "&", "|", "<", ">",
)  # fmt: skip
_REDIRECTS: Final = frozenset(
    {"<<<", "<<-", "&>>", ">>", "<<", ">&", "<&", "&>", ">|", "<>", "<", ">"}
)
_WRITES: Final = frozenset({">", ">>", "&>", "&>>", ">|"})
_HARMLESS_TARGETS: Final = frozenset(
    {"/dev/null", "/dev/stdout", "/dev/stderr", "$GITHUB_STEP_SUMMARY", "${GITHUB_STEP_SUMMARY}"}
)
_SEPARATORS: Final = frozenset({";", "&", ";;"})
_ALWAYS_OK: Final = frozenset({"echo", "printf", "true", ":"})
_QUIET: Final = frozenset({Role.PRINT, Role.SETUP, Role.WORK, Role.TEST_PREP, Role.SHELL})
_MAX_DEPTH: Final = 12
_MAX_TOKENS: Final = 4000
_MAX_JOIN: Final = 20
_TEXT_LIMIT: Final = 160
_HEREDOC = re.compile(r"(?<!<)<<-?(?!<)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


@dataclass(frozen=True)
class _Token:
    text: str
    op: bool


def _split_operators(run: str) -> Iterator[str]:
    i = 0
    while i < len(run):
        op = next((o for o in _OPERATORS if run.startswith(o, i)), run[i])
        yield op
        i += len(op)


def _tokens(line: str) -> list[_Token] | None:
    """shlex tokens with operators split apart, or None when quoting is unbalanced."""
    lexer = shlex.shlex(line, posix=True, punctuation_chars=_PUNCTUATION)
    lexer.whitespace_split = True
    out: list[_Token] = []
    try:
        for token in lexer:
            if token and all(ch in _PUNCTUATION for ch in token):
                out.extend(_Token(op, True) for op in _split_operators(token))
            else:
                out.append(_Token(token, False))
            if len(out) > _MAX_TOKENS:
                return None
    except ValueError:
        return None
    return out


@dataclass
class _Simple:
    words: list[str]
    redirects: list[tuple[str, str]]
    substitutions: list[str]


@dataclass
class _Group:
    body: list[_AndOr]
    subshell: bool


@dataclass
class _Pipeline:
    commands: list[_Simple | _Group]
    negated: bool


@dataclass
class _AndOr:
    first: _Pipeline
    rest: list[tuple[str, _Pipeline]]
    text: str = ""


class _Parser:
    def __init__(self, tokens: list[_Token]) -> None:
        self.tokens = tokens
        self.i = 0
        self.depth = 0
        self.braces = 0

    def peek(self, ahead: int = 0) -> _Token | None:
        j = self.i + ahead
        return self.tokens[j] if j < len(self.tokens) else None

    def parse_list(self, closer: str | None) -> list[_AndOr]:
        out: list[_AndOr] = []
        while (tok := self.peek()) is not None:
            if closer is not None and tok.text == closer and (tok.op == (closer == ")")):
                break
            if tok.op and (tok.text in _SEPARATORS or tok.text == ")"):
                self.i += 1
                continue
            start = self.i
            andor = self.parse_andor()
            if andor is None or self.i == start:
                self.i = max(self.i, start + 1)
                continue
            andor.text = _render(self.tokens[start : self.i])
            out.append(andor)
        return out

    def parse_andor(self) -> _AndOr | None:
        first = self.parse_pipeline()
        if first is None:
            return None
        rest: list[tuple[str, _Pipeline]] = []
        while (tok := self.peek()) is not None and tok.op and tok.text in ("&&", "||"):
            self.i += 1
            following = self.parse_pipeline()
            if following is None:
                break
            rest.append((tok.text, following))
        return _AndOr(first, rest)

    def parse_pipeline(self) -> _Pipeline | None:
        negated = False
        while (tok := self.peek()) is not None and not tok.op and tok.text == "!":
            negated = not negated
            self.i += 1
        command = self.parse_command()
        if command is None:
            return None
        commands = [command]
        while (tok := self.peek()) is not None and tok.op and tok.text in ("|", "|&"):
            self.i += 1
            command = self.parse_command()
            if command is None:
                break
            commands.append(command)
        return _Pipeline(commands, negated)

    def parse_command(self) -> _Simple | _Group | None:
        tok = self.peek()
        if tok is None:
            return None
        opens_group = (tok.op and tok.text == "(") or (not tok.op and tok.text == "{")
        if opens_group and self.depth < _MAX_DEPTH:
            subshell = tok.op
            closer = ")" if subshell else "}"
            self.i += 1
            self.depth += 1
            self.braces += 0 if subshell else 1
            body = self.parse_list(closer)
            self.braces -= 0 if subshell else 1
            self.depth -= 1
            end = self.peek()
            if end is not None and end.text == closer:
                self.i += 1
            self._skip_redirects()
            return _Group(body, subshell)
        return self.parse_simple()

    def _skip_redirects(self) -> None:
        while (tok := self.peek()) is not None and tok.op and tok.text in _REDIRECTS:
            self.i += 1
            target = self.peek()
            if target is not None and not target.op:
                self.i += 1

    def parse_simple(self) -> _Simple | None:
        words: list[str] = []
        redirects: list[tuple[str, str]] = []
        substitutions: list[str] = []
        while (tok := self.peek()) is not None:
            if tok.op:
                if tok.text in _REDIRECTS:
                    self.i += 1
                    target = self.peek()
                    if target is not None and not target.op:
                        self.i += 1
                        redirects.append((tok.text, target.text))
                    else:
                        redirects.append((tok.text, ""))
                    continue
                if tok.text == "(" and words and words[-1].endswith("$"):
                    inner = self._substitution()
                    substitutions.append(inner)
                    words[-1] += f"({inner})"
                    continue
                break
            if self.braces and tok.text == "}":
                break
            following = self.peek(1)
            if (
                tok.text.isdigit()
                and following is not None
                and following.op
                and following.text in _REDIRECTS
            ):
                self.i += 1
                continue
            words.append(tok.text)
            substitutions.extend(_quoted_substitutions(tok.text))
            self.i += 1
        if not words and not redirects:
            return None
        return _Simple(words, redirects, substitutions)

    def _substitution(self) -> str:
        """Consume `( ... )` after a `$` and return the text inside."""
        depth = 0
        start = self.i
        while (tok := self.peek()) is not None:
            self.i += 1
            if tok.op and tok.text == "(":
                depth += 1
            elif tok.op and tok.text == ")":
                depth -= 1
                if depth == 0:
                    return _render(self.tokens[start + 1 : self.i - 1])
        return _render(self.tokens[start + 1 : self.i])


def _render(tokens: Sequence[_Token]) -> str:
    """Tokens as shell text; `2>&1` stays together."""
    out: list[str] = []
    glue = False
    for index, token in enumerate(tokens):
        fd = (
            token.op
            and token.text in _REDIRECTS
            and index > 0
            and not tokens[index - 1].op
            and tokens[index - 1].text.isdigit()
        )
        if out and not glue and not fd:
            out.append(" ")
        out.append(token.text if token.op else _quote(token.text))
        glue = token.op and token.text in (">&", "<&")
    return "".join(out)


def _quoted_substitutions(word: str) -> list[str]:
    """Commands inside `$( ... )` or backticks that survived as part of a quoted word."""
    found: list[str] = []
    start = word.find("$(")
    while start != -1 and len(found) < 8:
        depth, i = 0, start + 1
        while i < len(word):
            if word[i] == "(":
                depth += 1
            elif word[i] == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        found.append(word[start + 2 : i])
        start = word.find("$(", i)
    parts = word.split("`")
    found.extend(parts[1::2][: max(0, 8 - len(found))])
    return found


# --------------------------------------------------------------------------- evaluation

#: Status of a command in the scenario: 0, 1 or unknown (None).
_Status = int | None
_FAILS: Final = frozenset({Role.TEST, Role.OTHER})
_CONDITIONS: Final = frozenset({"if", "elif", "while", "until"})
_SHORT_SET = re.compile(r"^[-+][A-Za-z]+$")


@dataclass
class _State:
    """Shell options that decide whether a failed command stops the script."""

    errexit: bool
    pipefail: bool | None
    note: str = ""
    #: The step fails on the last status a program set (PowerShell, cmd), not on the
    #: status of the last command.
    sticky: bool = False


@dataclass
class _Box:
    role: Role
    tool: str
    text: str
    swallowed: str = ""
    guarded: str = ""

    def freeze(self) -> Part:
        return Part(self.role, self.tool, self.text, self.swallowed, self.guarded)


@dataclass
class _Outcome:
    status: _Status
    exits: bool = False
    boxes: list[_Box] = field(default_factory=list)
    #: For and-or lists: whether a failure stops a script running with set -e.
    trips: bool | None = True
    errexit: bool = True
    note: str = ""
    text: str = ""
    sticky: bool = False


def _sticky(note: str) -> str:
    return f"is followed by other commands, and {note}, so the result depends on them"


def _failing(boxes: Sequence[_Box]) -> Iterator[_Box]:
    return (box for box in boxes if box.role in _FAILS and not box.swallowed)


def _eval_andor(node: _AndOr, depth: int, state: _State) -> _Outcome:
    errexit, note = state.errexit, state.note
    first = _eval_pipeline(node.first, depth, state)
    status, exits, boxes = first.status, first.exits, list(first.boxes)
    ran: int | None = 0
    for index, (op, pipeline) in enumerate(node.rest, start=1):
        outcome = _eval_pipeline(pipeline, depth, state)
        boxes.extend(outcome.boxes)
        if exits:
            continue
        runs = None if status is None else (status == 0) == (op == "&&")
        if runs is False:
            continue  # short-circuited
        if runs:
            ran = None if ran is None else index
            status, exits = outcome.status, outcome.exits
        elif op == "||":
            ran, status = None, 0 if outcome.status == 0 else None
        else:
            ran, status = None, 1 if outcome.status == 1 else None
    if status == 0:
        for box in _failing(boxes):
            if state.sticky and not exits:
                box.guarded = box.guarded or _sticky(note)
            else:
                box.swallowed = f"is in `{_shorten(node.text)}`, which succeeds even when it fails"
    condition = _is_condition(node.first)
    if condition:
        for box in _failing(boxes):
            box.guarded = box.guarded or "is an if or while condition"
    trips = None if ran is None else (ran == len(node.rest) and not condition)
    return _Outcome(status, exits, boxes, trips, errexit, note, node.text, state.sticky)


def _is_condition(pipeline: _Pipeline) -> bool:
    command = pipeline.commands[0]
    return (
        isinstance(command, _Simple)
        and command.words[:1] != []
        and (command.words[0] in _CONDITIONS)
    )


def _eval_pipeline(node: _Pipeline, depth: int, state: _State) -> _Outcome:
    outcomes = [_eval_command(command, depth, state) for command in node.commands]
    boxes = [box for outcome in outcomes for box in outcome.boxes]
    last = outcomes[-1]
    status: _Status
    if len(outcomes) == 1:
        status, exits = last.status, last.exits
    elif state.pipefail:
        statuses = [o.status for o in outcomes]
        status = 1 if 1 in statuses else (0 if all(s == 0 for s in statuses) else None)
        exits = False
    elif state.pipefail is False:
        status, exits = last.status, False  # without pipefail only the last command counts
    else:
        agree = last.status == 1 or all(o.status == 0 for o in outcomes)
        status, exits = (last.status if agree else None), False
    if node.negated and status is not None:
        status = 1 - status
    return _Outcome(status, exits, boxes)


def _eval_command(node: _Simple | _Group, depth: int, state: _State) -> _Outcome:
    if isinstance(node, _Group):
        inner = replace(state) if node.subshell else state
        outcomes = [_eval_andor(andor, depth, inner) for andor in node.body]
        boxes = [box for outcome in outcomes for box in outcome.boxes]
        status, exits = _sequence_status(outcomes)
        return _Outcome(status, exits and not node.subshell, boxes)
    return _eval_simple(node, depth, state)


def _sequence_status(outcomes: Sequence[_Outcome]) -> tuple[_Status, bool]:
    """Status of and-or lists run one after another, and whether the shell exits."""
    if not outcomes:
        return 0, False
    for outcome in outcomes[:-1]:
        if outcome.exits:
            return outcome.status, True
        if outcome.errexit and outcome.status != 0 and outcome.trips is not False:
            if outcome.status == 1 and outcome.trips:
                return 1, True  # set -e stops the script here
            return None, False
    return outcomes[-1].status, outcomes[-1].exits


def _eval_simple(node: _Simple, depth: int, state: _State) -> _Outcome:
    if not node.words:
        return _Outcome(0)
    if node.words[0] == "set":
        _apply_set(node.words[1:], state)
    resolved = resolve(node.words)
    if isinstance(resolved, Nested):
        if depth < _MAX_DEPTH:
            inner = state
            if resolved.errexit is not None:
                inner = _State(resolved.errexit, bool(resolved.pipefail), resolved.label)
            if resolved.script is not None:
                outcome = _eval_text(resolved.script, depth + 1, inner)
                return _Outcome(outcome.status, False, outcome.boxes)
            nested = _eval_simple(_Simple(list(resolved.words), [], []), depth + 1, inner)
            return _Outcome(nested.status, False, nested.boxes)
        resolved = Call(Role.OTHER, resolved.label)
    role, tool = resolved.role, resolved.tool
    text = _shorten(" ".join(_quote(w) for w in node.words))
    if role is Role.PRINT and any(
        op in _WRITES and target not in _HARMLESS_TARGETS for op, target in node.redirects
    ):
        role = Role.SETUP  # writes a file or a CI variable rather than printing
    if node.substitutions and role in _QUIET and _runs_more(node.substitutions, depth):
        role = Role.OTHER  # runs something that may be a test inside $( ... )
    if role is Role.PRINT and resolved.program in ("echo", "printf"):
        text = _shorten(" ".join(a for a in resolved.args if not a.startswith("-")))
    status, exits = _status(role, resolved)
    return _Outcome(status, exits, [_Box(role, tool, text)])


def _apply_set(args: Sequence[str], state: _State) -> None:
    for i, arg in enumerate(args):
        if not _SHORT_SET.match(arg):
            continue
        on = arg[0] == "-"
        if "e" in arg[1:]:
            state.errexit, state.note = on, "" if on else "after `set +e`"
        if arg[1:].endswith("o") and i + 1 < len(args):
            if args[i + 1] == "pipefail":
                state.pipefail = on
            elif args[i + 1] == "errexit":
                state.errexit, state.note = on, "" if on else "after `set +o errexit`"


def _runs_more(scripts: Sequence[str], depth: int) -> bool:
    """True when a command substitution runs more than prints, setup or non-test work."""
    if depth >= _MAX_DEPTH:
        return True
    return any(
        box.role not in _QUIET
        for script in scripts
        for box in _eval_text(script, depth + 1, _State(False, False)).boxes
    )


def _status(role: Role, call: Call) -> tuple[_Status, bool]:
    if call.program == "exit":
        if not call.args:
            return None, True  # exits with the status of the previous command
        return (0 if call.args[0] == "0" else 1 if call.args[0].isdigit() else None), True
    if role in _FAILS:
        return 1, False
    if role is Role.SHELL and call.program not in _ALWAYS_OK:
        return None, False  # [ ], test, fi: not known
    return 0, False


def _eval_text(text: str, depth: int, state: _State) -> _Outcome:
    """Evaluate a script (several lines) as one shell process."""
    outcomes: list[_Outcome] = []
    for _, _, line in script_lines(text, 1):
        tokens = _tokens(line)
        if tokens is None:
            outcomes.append(_unparsed(line, state))
            continue
        lists = _Parser(tokens).parse_list(None)
        outcomes.extend(_eval_andor(andor, depth, state) for andor in lists)
    status, _ = _sequence_status(outcomes)
    return _Outcome(status, False, [box for outcome in outcomes for box in outcome.boxes])


def _unparsed(line: str, state: _State) -> _Outcome:
    box = _Box(Role.OTHER, "", _shorten(line), guarded="could not be parsed")
    return _Outcome(None, False, [box], None, state.errexit, state.note, line, state.sticky)


def _settle(outcomes: Sequence[_Outcome]) -> None:
    """Mark failing commands whose failure does not stop the script, given what follows."""
    if not outcomes:
        return
    status, _ = _sequence_status(outcomes)
    final = len(outcomes) - 1
    for index, outcome in enumerate(outcomes):
        if outcome.status == 0 or (outcome.exits and outcome.status == 1):
            continue
        stops = outcome.errexit and outcome.trips is True and outcome.status == 1
        if stops or (index == final and outcome.status == 1):
            continue  # the script fails here
        if outcome.status is None or (outcome.errexit and outcome.trips is None):
            why = "has a result that depends on commands whose outcome is not known"
        elif not outcome.errexit:
            why = f"does not stop the script ({outcome.note or 'set -e is off'})"
        else:
            why = "does not stop the script: set -e ignores a failure before && or ||"
        if index != final and status == 0 and outcome.sticky and not outcomes[-1].exits:
            for box in _failing(outcome.boxes):
                box.guarded = box.guarded or _sticky(outcome.note)
            continue
        if index != final and status == 0:
            last = _shorten(outcomes[-1].text)
            clause = f"{why}, and the script ends with `{last}`, which succeeds"
            for box in _failing(outcome.boxes):
                box.swallowed = clause
            continue
        for box in _failing(outcome.boxes):
            box.guarded = box.guarded or why


def _quote(word: str) -> str:
    plain = word and not any(ch.isspace() or ch in "'\"\\" for ch in word)
    return word if plain else shlex.quote(word)


def _shorten(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _TEXT_LIMIT else text[: _TEXT_LIMIT - 3].rstrip() + "..."


@dataclass(frozen=True)
class ScriptLine:
    """One logical command line of a script, with its line numbers in the file."""

    line_start: int
    line_end: int
    text: str
    shell: ShellLine


def analyze_script(
    chunks: Sequence[tuple[str, int]],
    *,
    errexit: bool = True,
    pipefail: bool | None = False,
    note: str = "",
    sticky: bool = False,
) -> list[ScriptLine]:
    """Analyse script chunks (text, number of its first line) that run as one shell process.

    errexit and pipefail are the options the CI service starts the shell with; note says
    why errexit is off when it is ("Azure Pipelines runs script steps without set -e").
    sticky: the step fails on the last status a program set, as PowerShell and cmd steps do.
    """
    state = _State(errexit, pipefail, note, sticky)
    rows: list[tuple[int, int, str, list[_Outcome], bool]] = []
    for text, first in chunks:
        for start, end, logical in script_lines(text, first):
            tokens = _tokens(logical)
            if tokens is None:
                rows.append((start, end, logical, [_unparsed(logical, state)], False))
                continue
            lists = _Parser(tokens).parse_list(None)
            rows.append((start, end, logical, [_eval_andor(a, 0, state) for a in lists], True))
    _settle([outcome for row in rows for outcome in row[3]])
    return [
        ScriptLine(
            start,
            end,
            logical,
            ShellLine(tuple(b.freeze() for o in outcomes for b in o.boxes), complete),
        )
        for start, end, logical, outcomes, complete in rows
    ]


def analyze_line(line: str) -> ShellLine:
    """Roles and discarded failures of one command line run on its own with set -e."""
    rows = analyze_script([(line, 1)])
    parts = tuple(part for row in rows for part in row.shell.parts)
    return ShellLine(parts, all(row.shell.complete for row in rows))


def script_lines(text: str, first_line: int) -> Iterator[tuple[int, int, str]]:
    """(first line, last line, command) for each logical command of a script.

    Blank lines and comments are skipped, backslash continuations and lines inside open
    quotes are joined, and here-document bodies are skipped. Line numbers count from
    first_line, the number of the script's first line.
    """
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        start = i
        logical = lines[i].rstrip()
        while i + 1 < len(lines) and i - start < _MAX_JOIN:
            if logical.endswith("\\") and not logical.endswith("\\\\"):
                logical = logical[:-1].rstrip() + " " + lines[i + 1].strip()
            elif _open_quote(logical):
                logical = logical + "\n" + lines[i + 1]
            else:
                break
            i += 1
        yield first_line + start, first_line + i, logical.strip()
        i += 1
        heredoc = _HEREDOC.search(logical)
        if heredoc is not None:
            end = heredoc.group(2)
            while i < len(lines) and lines[i].strip() != end:
                i += 1
            i += 1


def _open_quote(text: str) -> bool:
    if "'" not in text and '"' not in text:
        return False
    return _tokens(text) is None
