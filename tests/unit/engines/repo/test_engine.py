"""RepoEngine wiring: local directories, URL targets through the cloner port, the service."""

from __future__ import annotations

import os
import shutil
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from hulansiao.core.errors import AuditCancelledError, AuditTimeoutError, InputError
from hulansiao.core.models import EngineId, StageStatus, TargetKind
from hulansiao.core.ports import CancelToken, FixedClock, ProgressEvent
from hulansiao.core.router import route
from hulansiao.engines.adversarial import PERSONAS
from hulansiao.engines.base import EngineContext
from hulansiao.engines.repo_forensics import RepoEngine
from hulansiao.engines.repo_forensics import engine as engine_module
from hulansiao.engines.repo_forensics.gitinfo import GIT_TIMEOUT_S
from hulansiao.engines.repo_forensics.tree import walk_repo
from hulansiao.service.audit import Adapters, AuditService, engine_for
from hulansiao_testkit.repos import git_available, make_repo, write_files

CLOCK = FixedClock(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
FILES = {
    "README.md": "# Ledgerly **toolkit**\n\nLedger tools.\n",
    "ledgerly/__init__.py": "VERSION = '1.0'\n",
    "ledgerly/core.py": "def total(rows):\n    return sum(rows)\n",
}


class CopyCloner:
    """A RepoCloner that 'clones' by copying a prepared local tree."""

    def __init__(self, source: Path) -> None:
        self.source = source
        self.calls: list[tuple[str, Path]] = []
        self.cancels: list[CancelToken | None] = []

    def clone(self, url: str, dest: Path, *, cancel: CancelToken | None = None) -> Path:
        self.calls.append((url, dest))
        self.cancels.append(cancel)
        shutil.copytree(self.source, dest, symlinks=True)
        return dest


class Recorder:
    def __init__(self) -> None:
        self.events: list[ProgressEvent] = []

    def emit(self, event: ProgressEvent) -> None:
        self.events.append(event)


def test_local_directory(tmp_path: Path) -> None:
    root = tmp_path / "ledgerly"
    write_files(root, FILES)
    progress = Recorder()
    ctx = EngineContext(workdir=tmp_path / "work", clock=CLOCK, progress=progress)
    result = RepoEngine().analyze(route(str(root)), ctx)
    assert result.title == "Ledgerly toolkit"
    assert result.notices[0].startswith("Inspected 3 files (3 read)")
    assert "Git metadata: no .git directory" in " ".join(result.notices)
    assert result.target_size == sum(len(v) for v in FILES.values())
    assert result.target_sha256 is not None
    assert len(result.target_sha256) == 64
    stages = [
        "repo.walk",
        "repo.git",
        "repo.parse",
        "repo.code",
        "repo.reach",
        "repo.ci",
        "repo.claims",
        "repo.hygiene",
    ]
    assert [s.name for s in result.stages] == stages
    assert result.stages[1].status is StageStatus.SKIPPED
    assert result.stages[2].detail == "2 source files parsed"
    assert [e.stage for e in progress.events] == stages
    assert result.material is not None
    assert result.material.persona == "code_auditor"
    assert [d.doc_id for d in result.material.documents] == ["readme", "listing"]
    assert all(f.engine is EngineId.REPO for f in result.findings)


def test_the_model_reviewer_is_not_asked_about_code_it_is_not_shown(tmp_path: Path) -> None:
    # The model gets the README, the file listing and the git log, not the source. Asked
    # whether "code shown" implements each claim, it could only answer that none does.
    root = tmp_path / "ledgerly"
    write_files(root, FILES)
    ctx = EngineContext(workdir=tmp_path / "work", clock=CLOCK)
    material = RepoEngine().analyze(route(str(root)), ctx).material
    assert material is not None
    assert {d.doc_id for d in material.documents} <= {"readme", "listing", "git-log"}
    assert "not the source code" in material.focus
    persona = PERSONAS[material.persona]
    assert not any("code shown" in check for check in persona.checks)
    assert any("listing" in check for check in persona.checks)


def test_code_findings_and_parse_notices_reach_the_result(tmp_path: Path) -> None:
    root = tmp_path / "ledgerly"
    write_files(
        root,
        {
            **FILES,
            "ledgerly/forecast.py": "def forecast(rows):\n    pass\n",
            "ledgerly/broken.py": "def f(:\n",
        },
    )
    ctx = EngineContext(workdir=tmp_path / "work", clock=CLOCK)
    result = RepoEngine().analyze(route(str(root)), ctx)
    stubs = [f for f in result.findings if f.detector == "repo.code.stub"]
    assert [f.title for f in stubs] == ["forecast only contains pass"]
    assert result.stages[3].detail == "1 finding"
    assert any("(ledgerly/broken.py)" in notice for notice in result.notices)


def test_title_falls_back_to_the_target_name(tmp_path: Path) -> None:
    write_files(tmp_path / "plain", {"main.py": "print(1)\n"})
    ctx = EngineContext(workdir=tmp_path / "work", clock=CLOCK)
    assert RepoEngine().analyze(route(str(tmp_path / "plain")), ctx).title == "plain"


def test_url_needs_a_cloner(tmp_path: Path) -> None:
    target = route("https://github.com/brambleford/ledgerly")
    assert target.kind is TargetKind.REPO
    with pytest.raises(InputError) as caught:
        RepoEngine().analyze(target, EngineContext(workdir=tmp_path, clock=CLOCK))
    assert "--offline" in caught.value.hint


def test_url_is_cloned_into_the_workdir(tmp_path: Path) -> None:
    source = tmp_path / "source"
    write_files(source, FILES)
    cloner = CopyCloner(source)
    work = tmp_path / "work"
    work.mkdir()
    ctx = EngineContext(workdir=work, clock=CLOCK, cloner=cloner)
    result = RepoEngine().analyze(route("https://github.com/brambleford/ledgerly"), ctx)
    assert cloner.calls == [("https://github.com/brambleford/ledgerly", work / "repo")]
    assert cloner.cancels == [ctx.cancel]  # a cancel or the time limit stops the clone too
    assert result.stages[0].name == "repo.clone"
    assert result.stages[0].detail == "brambleford/ledgerly"
    assert result.title == "Ledgerly toolkit"


def test_cancellation_is_honoured(tmp_path: Path) -> None:
    write_files(tmp_path / "r", FILES)
    token = CancelToken()
    token.cancel("user pressed stop")
    ctx = EngineContext(workdir=tmp_path, clock=CLOCK, cancel=token)
    with pytest.raises(AuditCancelledError):
        RepoEngine().analyze(route(str(tmp_path / "r")), ctx)


class CancelOnStage(Recorder):
    """Progress that cancels the audit when a stage starts, like a timeout firing there."""

    def __init__(self, token: CancelToken, stage: str) -> None:
        super().__init__()
        self.token = token
        self.stage = stage

    def emit(self, event: ProgressEvent) -> None:
        super().emit(event)
        if event.stage == self.stage:
            self.token.cancel("audit timed out")


def test_cancel_while_listing_files_stops_the_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A cancel that arrives while the files are listed stops the listing itself, instead of
    # waiting for a walk that a hostile tree can keep busy.
    write_files(tmp_path / "r", {**FILES, "docs/guide.md": "Guide\n"})
    finished: list[object] = []

    def walk(*args: Any, **kwargs: Any) -> object:
        tree = walk_repo(*args, **kwargs)
        finished.append(tree)
        return tree

    monkeypatch.setattr(engine_module, "walk_repo", walk)
    token = CancelToken()
    progress = CancelOnStage(token, "repo.walk")
    ctx = EngineContext(workdir=tmp_path, clock=CLOCK, cancel=token, progress=progress)
    with pytest.raises(AuditCancelledError):
        RepoEngine().analyze(route(str(tmp_path / "r")), ctx)
    assert finished == []


@pytest.mark.skipif(not git_available(), reason="git is not installed")
def test_service_audits_a_git_repository(tmp_path: Path) -> None:
    root = tmp_path / "ledgerly"
    head = make_repo(root, FILES)
    assert isinstance(engine_for(EngineId.REPO), RepoEngine)
    report = AuditService(clock=CLOCK).audit(str(root))
    assert report.engine is EngineId.REPO
    assert report.target.kind is TargetKind.REPO
    assert report.title == "Ledgerly toolkit"
    assert f"git HEAD {head[:12]}, 1 commit" in report.notices[0]
    assert {s.name for s in report.stages} >= {"route", "repo_forensics", "repo.walk", "repo.git"}
    assert report.findings


@pytest.mark.skipif(not git_available(), reason="git is not installed")
def test_another_repository_named_by_the_git_directory_stays_out_of_the_report(
    tmp_path: Path,
) -> None:
    """A folder unpacked inside the auditor's own repository names it through .git/commondir."""
    own = tmp_path / "own-work"
    make_repo(own, {"pay.md": "bands\n"}, message="Private: Larkspan salary bands 2027")
    root = own / "inbox" / "ledgerly"
    write_files(root, FILES)
    (root / ".git").mkdir()
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (root / ".git" / "commondir").write_text("../../../.git\n", encoding="utf-8")
    outcome = AuditService(clock=CLOCK).audit_outcome(route(str(root)))
    assert "Larkspan" not in outcome.report.model_dump_json()
    assert outcome.material is not None
    assert [d.doc_id for d in outcome.material.documents] == ["readme", "listing"]
    assert "git HEAD" not in outcome.report.notices[0]
    assert (
        "Git metadata: the .git directory refers to another repository, so git history was not "
        "inspected." in outcome.report.notices
    )


class CancelDuringGit(Recorder):
    """Records progress and, when given a token, cancels it shortly after the git stage starts."""

    def __init__(self, token: CancelToken | None) -> None:
        super().__init__()
        self.token = token
        self.timer: threading.Timer | None = None

    def emit(self, event: ProgressEvent) -> None:
        super().emit(event)
        if event.stage == "repo.git" and self.token is not None:
            self.timer = threading.Timer(0.5, self.token.cancel, ("user pressed stop",))
            self.timer.start()


@pytest.mark.skipif(not git_available() or not hasattr(os, "mkfifo"), reason="needs git, FIFOs")
@pytest.mark.parametrize("stop", ["time limit", "cancel"])
def test_a_git_command_that_blocks_ends_with_the_audit(tmp_path: Path, stop: str) -> None:
    """The repository's config includes a FIFO, so git waits for a writer that never comes;
    the audit's time limit or a cancel still ends the audit within seconds."""
    root = tmp_path / "ledgerly"
    make_repo(root, FILES)
    os.mkfifo(root / ".git" / "hold")
    with (root / ".git" / "config").open("a", encoding="utf-8") as config:
        config.write("[include]\n\tpath = hold\n")
    token = CancelToken()
    progress = CancelDuringGit(token if stop == "cancel" else None)
    service = AuditService(clock=CLOCK, timeout_s=2 if stop == "time limit" else None)
    expected = AuditTimeoutError if stop == "time limit" else AuditCancelledError
    started = time.monotonic()
    try:
        with pytest.raises(expected):
            service.audit(str(root), progress=progress, cancel=token)
        assert time.monotonic() - started < GIT_TIMEOUT_S / 2  # not when git's own limit ends
        assert "repo.git" in [e.stage for e in progress.events]
    finally:
        if progress.timer is not None:
            progress.timer.join()


def test_service_passes_the_cloner_adapter(tmp_path: Path) -> None:
    source = tmp_path / "source"
    write_files(source, FILES)
    cloner = CopyCloner(source)
    service = AuditService(clock=CLOCK, adapters=Adapters(cloner=cloner))
    report = service.audit("https://codeberg.org/brambleford/ledgerly")
    assert report.title == "Ledgerly toolkit"
    assert cloner.calls[0][0] == "https://codeberg.org/brambleford/ledgerly"
    assert not cloner.calls[0][1].exists()  # the temporary workdir is removed afterwards


def test_unreadable_directory_precludes_claims_about_absent_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "ledgerly"
    write_files(root, FILES)
    with monkeypatch.context() as local:
        original = os.scandir

        def restricted(path: Any) -> Any:
            if path == root / "ledgerly":
                raise PermissionError
            return original(path)

        local.setattr(os, "scandir", restricted)
        result = RepoEngine().analyze_dir(root, root.name, EngineContext(tmp_path / "work"))
    assert result.review_skip_reason == "incomplete repository inventory"
    assert "Directories that could not be listed: 1." in result.notices
    assert not result.findings
