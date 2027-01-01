"""The social_guru engine end to end through the audit service, and its report material."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hulansiao.core.errors import AuditCancelledError
from hulansiao.core.limits import Limits
from hulansiao.core.models import EngineId, ImageRegionAnchor, StageStatus
from hulansiao.core.ports import CancelToken, FixedClock, ProgressEvent
from hulansiao.core.router import route
from hulansiao.core.text import counted
from hulansiao.engines.base import EngineContext
from hulansiao.engines.social_guru import SocialGuruEngine
from hulansiao.engines.social_guru.animation import stuck_findings
from hulansiao.engines.social_guru.engine import DETECTORS, inventory, material, report_media, title
from hulansiao.engines.social_guru.registry import load_registry
from hulansiao.service.audit import AuditService
from hulansiao_testkit import guru

FIXTURE = Path(__file__).resolve().parents[3] / "fixtures" / "guru_25d_office"
CLOCK = FixedClock(datetime(2026, 12, 30, 9, 0, tzinfo=UTC))


@dataclass
class _Recorder:
    events: list[ProgressEvent] = field(default_factory=list)

    def emit(self, event: ProgressEvent) -> None:
        self.events.append(event)


def test_fixture_audit() -> None:
    recorder = _Recorder()
    report = AuditService(clock=CLOCK).audit(str(FIXTURE), progress=recorder)
    assert report.engine is EngineId.SOCIAL
    detectors = {finding.detector for finding in report.findings}
    assert {
        "social.retired_tool",
        "social.capability_mismatch",
        "social.demo_badge",
        "social.persona_mismatch",
        "social.box_stuffing",
        "social.stuck_animation",
        "social.cosmetic_progress",
        "social.engagement_bait",
        "social.zero_artifact",
    } == detectors
    media = {item.id for item in report.media}
    assert "image-1" in media
    for finding in report.findings:
        assert finding.evidence
        for anchor in finding.evidence:
            if isinstance(anchor, ImageRegionAnchor):
                assert anchor.image_id in media
    assert report.notices[0].startswith("Inspected post bundle guru_25d_office/post.json")
    assert report.title.startswith("番薯星球 AI 有限公司現在是 13 個 AI 員工")
    assert len(report.title) <= 80
    stages = [event.stage for event in recorder.events]
    assert stages[0] == "social.load"
    assert "social.retired tools" in stages
    assert "social.frames" in stages
    checks = [s for s in report.stages if s.name.startswith("social.")]
    assert [s.name for s in checks] == [stage for stage, _, _ in DETECTORS]
    for stage in checks:
        assert stage.status is StageStatus.RAN
        assert stage.detail == counted(
            sum(f.detector == stage.name for f in report.findings), "finding"
        )


def test_pasted_text_audit() -> None:
    report = AuditService(clock=CLOCK).audit(
        "我們是 13 個 AI 員工、零真人的公司，Jules 每天自動寫程式"
    )
    detectors = sorted(finding.detector for finding in report.findings)
    assert detectors == ["social.retired_tool", "social.zero_artifact"]
    assert report.media == ()
    assert any("no publication date" in notice for notice in report.notices)
    assert {
        s.name
        for s in report.stages
        if s.name.startswith("social.") and s.status is StageStatus.SKIPPED
    } == {"social.stuck_animation", "social.cosmetic_progress", "social.demo_badge"}


def test_image_only_uses_sidecar_for_visual_checks_but_skips_text() -> None:
    report = AuditService(clock=CLOCK).audit(str(FIXTURE / guru.OFFICE_FILE))
    stages = {s.name: s for s in report.stages}
    assert stages["social.demo_badge"].status is StageStatus.RAN
    assert stages["social.persona_mismatch"].status is StageStatus.RAN
    assert stages["social.box_stuffing"].status is StageStatus.RAN
    assert stages["social.proportion"].status is StageStatus.SKIPPED
    assert stages["social.change"].status is StageStatus.SKIPPED
    assert stages["social.retired_tool"].status is StageStatus.SKIPPED
    assert "post text" in stages["social.retired_tool"].detail


def test_missing_ocr_skips_media_checks_and_explains_what_to_supply(tmp_path: Path) -> None:
    for name in (guru.OFFICE_FILE, guru.CLIP_FILE):
        (tmp_path / name).write_bytes((FIXTURE / name).read_bytes())
    (tmp_path / "post.json").write_text(
        '{"post":"Office tour","images":[{"file":"office.png"}],"video":{"file":"agents.gif"}}',
        encoding="utf-8",
    )
    report = AuditService(clock=CLOCK).audit(str(tmp_path))
    stages = {s.name: s for s in report.stages}
    for stage in ("social.demo_badge", "social.stuck_animation", "social.cosmetic_progress"):
        assert stages[stage].status is StageStatus.SKIPPED
        assert "OCR" in stages[stage].detail
    assert stages["social.persona_mismatch"].status is StageStatus.RAN
    assert stages["social.proportion"].detail == "0 findings"


def test_two_readable_frames_allow_state_checks_but_not_progress_tracking() -> None:
    service = AuditService(clock=CLOCK, limits=Limits(video_max_frames=2))
    report = service.audit(str(FIXTURE / guru.CLIP_FILE))
    stages = {s.name: s for s in report.stages}
    assert stages["social.stuck_animation"].detail == "1 finding"
    assert stages["social.cosmetic_progress"].status is StageStatus.SKIPPED
    assert "three frames" in stages["social.cosmetic_progress"].detail


def test_post_reporting_the_retirement_gets_no_fabrication_floor() -> None:
    report = AuditService(clock=CLOCK).audit(
        "Google Jules 已在 11 月轉為唯讀，我們的工程團隊已經改用 Antigravity 開發，"
        "大家也記得把專案搬家。"
    )
    assert "social.retired_tool" not in {finding.detector for finding in report.findings}
    assert report.score.floors == ()


def test_cancelled_audit_stops_before_loading(tmp_path: Path) -> None:
    cancel = CancelToken()
    cancel.cancel("user stopped")
    ctx = EngineContext(workdir=tmp_path, clock=CLOCK, cancel=cancel)
    with pytest.raises(AuditCancelledError, match="user stopped"):
        SocialGuruEngine().analyze(route(str(FIXTURE)), ctx)


def test_report_media_keeps_stills_and_cited_frames() -> None:
    clip = guru.clip([[guru.token("Waiting for approval", 1, 1)]] * 2)
    post = guru.post(stills=[guru.still(None)], clips=[clip])
    assert [m.id for m in report_media(post, ())] == ["image-1"]
    view = guru.view(guru.post("我們是 13 個 AI 員工、零真人的公司", clips=[clip]))
    cited = tuple(stuck_findings(view))
    assert [m.id for m in report_media(post, cited)] == [
        "image-1",
        "clip-1-frame-0000",
        "clip-1-frame-0001",
    ]


def test_material_for_the_llm_stage() -> None:
    clip = replace(guru.clip([[guru.token("Rate limit", 1, 1)], []]), caption="AI 員工上班中")
    still = replace(
        guru.still([guru.token("示意", 1, 1), guru.token("營收 NT$900", 1, 40)], alt="辦公室"),
        caption="即時儀表板",
    )
    post = guru.post("貼文內容", captions=["說明文字"], stills=[still], clips=[clip])
    built = material(post, report_media(post, ()))
    assert built.persona == "social_guru_skeptic"
    assert [(d.doc_id, d.text) for d in built.documents] == [
        ("post", "貼文內容"),
        ("caption-1", "說明文字"),
        ("alt-image-1", "辦公室"),
        ("caption-image-1", "即時儀表板"),
        ("ocr-image-1", "示意\n營收 NT$900"),
        ("caption-clip-1", "AI 員工上班中"),
        ("ocr-clip-1", "[0.0s] Rate limit"),
    ]
    assert [m.id for m in built.media] == ["image-1"]
    names = [doc.name for doc in guru.view(post).docs]
    assert names == [
        "post",
        "caption 1",
        "alt text of office.png",
        "caption of office.png",
        "caption of office.gif",
    ]


def test_inventory_and_title() -> None:
    post = guru.post("\n  第一行標題  \n第二行", stills=[guru.still(None)])
    assert inventory(post, load_registry()) == (
        "Inspected test post: 14 characters of text, 0 captions, 1 image (0 read by OCR), "
        "AI tool registry as of 2026-12-30 (23 tools)."
    )
    assert title(post, route("一段夠長的貼文內容來測試標題")) == "第一行標題"
    assert (
        title(guru.post(), route("一段夠長的貼文內容來測試標題")) == "一段夠長的貼文內容來測試標題"
    )
