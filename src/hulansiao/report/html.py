"""Self-contained hulan-report.html: no scripts, no external requests, images as data URIs."""

from __future__ import annotations

import json
from collections import Counter
from html import escape

from hulansiao.core.models import (
    AuditReport,
    Finding,
    HulanScore,
    ImageRegionAnchor,
    MediaItem,
    ScoreBand,
    Severity,
)
from hulansiao.core.text import counted
from hulansiao.report.anchors import describe, quote_of
from hulansiao.report.claims import inventory_heading, inventory_line
from hulansiao.report.labels import (
    BAND_COLORS,
    BAND_LABELS,
    NO_FINDINGS,
    REVIEW_LABELS,
    SEVERITY_COLORS,
    SEVERITY_LABELS,
    VERDICT_LABELS,
    score_label,
    verification_heading,
)

CSP = (
    "default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
    "base-uri 'none'; form-action 'none'"
)

_CSS = """
:root{--bg:#f8fafc;--fg:#0f172a;--muted:#475569;--card:#fff;--line:#e2e8f0;--quote:#f1f5f9}
@media (prefers-color-scheme:dark){:root{--bg:#0b1120;--fg:#e2e8f0;--muted:#94a3b8;
--card:#111827;
--line:#1f2937;--quote:#1e293b}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);
font:15px/1.55 system-ui,-apple-system,"Segoe UI",
"Noto Sans TC","PingFang TC","Microsoft JhengHei",sans-serif;overflow-wrap:anywhere}
main{max-width:1040px;margin:0 auto;padding:24px 16px 48px}
.brand{font-weight:700;letter-spacing:.02em;color:var(--muted)}
.brand span{margin-left:.35em}
h1{font-size:1.6rem;margin:.2em 0 .1em;line-height:1.25}
.meta{color:var(--muted);margin:0 0 16px}
.summary{display:grid;grid-template-columns:minmax(0,220px) minmax(0,1fr);gap:20px;
align-items:center;
background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px}
@media (max-width:640px){.summary{grid-template-columns:minmax(0,1fr)}}
.gauge text{font-weight:700}
.band{font-size:1.25rem;font-weight:700;margin:0}
.counts{display:flex;flex-wrap:wrap;gap:8px;list-style:none;padding:0;margin:10px 0 0}
.pill{display:inline-block;border-radius:999px;padding:2px 10px;color:#fff;font-size:.82rem;
font-weight:600}
.labels{margin:8px 0 0;color:var(--muted);font-size:.9rem}
section{margin-top:22px}
h2.section{font-size:1.1rem;margin:0 0 10px}
.notice{background:var(--card);border:1px dashed var(--line);border-radius:10px;
padding:8px 12px;margin:6px 0}
.card{background:var(--card);border:1px solid var(--line);border-left:6px solid var(--sev);
border-radius:12px;padding:14px 16px;margin:12px 0}
.card h3{margin:.25em 0 .35em;font-size:1.08rem;line-height:1.3}
.facts{color:var(--muted);font-size:.85rem;margin:0}
.split{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:14px;margin-top:10px}
@media (max-width:720px){.split{grid-template-columns:minmax(0,1fr)}}
.split h4{margin:0 0 6px;font-size:.82rem;text-transform:uppercase;letter-spacing:.06em;
color:var(--muted)}
blockquote{margin:0;background:var(--quote);border-radius:8px;padding:8px 10px;
white-space:pre-wrap}
ul.evidence{margin:0;padding-left:18px}
ul.evidence li{margin:0 0 6px}
.where{display:block;color:var(--muted);font-size:.82rem}
q{quotes:"“" "”"}
.explain{margin:10px 0 0}
figure{margin:10px 0 0}
figure svg{max-width:100%;height:auto;border:1px solid var(--line);border-radius:8px}
figcaption{color:var(--muted);font-size:.82rem}
.hl{fill:rgba(220,38,38,.12);stroke:#dc2626;stroke-width:3}
details{margin-top:10px}
summary{cursor:pointer;color:var(--muted);font-size:.88rem}
pre{background:var(--quote);border-radius:8px;padding:10px;overflow-x:auto;font-size:.8rem;
white-space:pre-wrap}
table{width:100%;border-collapse:collapse;font-size:.88rem;background:var(--card)}
th,td{border:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
footer{margin-top:28px;color:var(--muted);font-size:.85rem}
@media print{body{background:#fff}.card{break-inside:avoid}}
"""


def _gauge(score: HulanScore, color: str) -> str:
    shown = score_label(score.value, score.band)
    description = BAND_LABELS[score.band][0]
    arc = ""
    if score.band is not ScoreBand.INSUFFICIENT:
        description = f"{shown} of 100"
        arc = (
            f'<path d="M10 64 A50 50 0 0 1 110 64" fill="none" stroke="{color}" stroke-width="12" '
            f'stroke-linecap="round" pathLength="100" stroke-dasharray="{score.value:.1f} 100"/>'
        )
    return (
        '<svg class="gauge" viewBox="0 0 120 74" width="200" role="img" '
        f'aria-label="Hulan Score {description}">'
        '<path d="M10 64 A50 50 0 0 1 110 64" fill="none" stroke="#cbd5e1" stroke-width="12" '
        'stroke-linecap="round" pathLength="100"/>'
        f"{arc}"
        f'<text x="60" y="58" text-anchor="middle" font-size="26" fill="{color}">{shown}</text>'
        '<text x="60" y="72" text-anchor="middle" font-size="8" fill="currentColor">'
        "Hulan Score 唬爛指數</text></svg>"
    )


def _pill(text: str, color: str) -> str:
    return f'<span class="pill" style="background:{color}">{escape(text)}</span>'


def _figure(anchor: ImageRegionAnchor, media: MediaItem) -> str:
    x, y, w, h = anchor.bbox
    src = f"data:{media.mime};base64,{media.data_b64}"
    caption = media.caption or media.id
    when = f" at {anchor.frame_time_s:.1f}s" if anchor.frame_time_s is not None else ""
    return (
        f'<figure><svg viewBox="0 0 {media.width} {media.height}" width="{media.width}" '
        f'role="img" aria-label="{escape(caption)}">'
        f'<image href="{src}" width="{media.width}" height="{media.height}"/>'
        f'<rect class="hl" x="{x}" y="{y}" width="{w}" height="{h}" rx="4"/></svg>'
        f"<figcaption>{escape(caption)}{escape(when)}</figcaption></figure>"
    )


def _anchor_items(finding: Finding) -> str:
    items = []
    for anchor in finding.evidence:
        quote = quote_of(anchor).strip()
        quote_html = f"<q>{escape(quote)}</q>" if quote else ""
        items.append(f'<li>{quote_html}<span class="where">{escape(describe(anchor))}</span></li>')
    return "".join(items)


def _card(finding: Finding, media: dict[str, MediaItem]) -> str:
    sev_en, sev_zh = SEVERITY_LABELS[finding.severity]
    ver_en, ver_zh = VERDICT_LABELS[finding.verdict]
    color = SEVERITY_COLORS[finding.severity]
    claim_where = "".join(
        f'<span class="where">{escape(describe(a))}</span>' for a in finding.claim.anchors
    )
    figures = "".join(
        _figure(anchor, media[anchor.image_id])
        for anchor in finding.evidence
        if isinstance(anchor, ImageRegionAnchor) and anchor.image_id in media
    )
    tags = f" · {escape(', '.join(t.value for t in finding.tags))}" if finding.tags else ""
    trace = json.dumps(finding.trace, ensure_ascii=False, indent=2, sort_keys=True)
    return (
        f'<article class="card" id="{escape(finding.id)}" style="--sev:{color}">'
        f"{_pill(f'{sev_en} {sev_zh}', color)} {_pill(f'{ver_en} · {ver_zh}', '#334155')}"
        f"<h3>{escape(finding.title)}</h3>"
        f'<p class="facts">{escape(finding.detector)} · basis {finding.basis.value} · confidence '
        f"{finding.confidence:.2f} · impact {finding.claim.impact.value}{tags}</p>"
        '<div class="split"><div><h4>Claim 主張</h4>'
        f"<blockquote>{escape(finding.claim.text)}</blockquote>{claim_where}</div>"
        f'<div><h4>Evidence 證據</h4><ul class="evidence">{_anchor_items(finding)}</ul></div></div>'
        f'<p class="explain">{escape(finding.explanation)}</p>{figures}'
        f"<details><summary>Raw trace · {escape(finding.id)}</summary><pre>{escape(trace)}</pre>"
        "</details></article>"
    )


def render_html(report: AuditReport) -> str:
    band_en, band_zh = BAND_LABELS[report.score.band]
    color = BAND_COLORS[report.score.band]
    counts = Counter(f.severity for f in report.findings)
    count_pills = "".join(
        f"<li>{_pill(f'{SEVERITY_LABELS[s][0]} {counts[s]}', SEVERITY_COLORS[s])}</li>"
        for s in (Severity.CRITICAL, Severity.HIGH, Severity.MEDIUM, Severity.LOW, Severity.INFO)
        if counts[s]
    )
    tally = counted(len(report.findings), "finding")
    floors = ""
    if report.score.band is not ScoreBand.INSUFFICIENT:
        tally += f" · raw score {report.score.raw:.1f}"
        floors = "".join(
            f'<p class="labels">Veto floor {escape(f.rule.value)}: score lifted to at least '
            f"{f.floor:.0f} by {escape(', '.join(f.triggered_by))}</p>"
            for f in report.score.floors
        )
    labels = (
        f'<p class="labels">Labels: {escape(", ".join(label.value for label in report.labels))}</p>'
        if report.labels
        else ""
    )
    media = {m.id: m for m in report.media}
    empty = "No discrepancies flagged." if report.verifications else NO_FINDINGS
    cards = "".join(_card(f, media) for f in report.findings) or (f'<p class="notice">{empty}</p>')
    inventory = ""
    if report.inventory.entries:
        items = "".join(f"<li>{escape(inventory_line(e))}</li>" for e in report.inventory.entries)
        heading = escape(inventory_heading(report.inventory))
        inventory = (
            f"<section><details><summary>{heading}</summary><ol>{items}</ol></details></section>"
        )
    verified = ""
    if report.verifications:
        rows = "".join(_card(f, media) for f in report.verifications)
        verified = (
            f"<section><details><summary>{verification_heading(report)} "
            f"({len(report.verifications)})</summary>{rows}</details></section>"
        )
    notices = "".join(f'<p class="notice">{escape(n)}</p>' for n in report.notices)
    stages = "".join(
        f"<tr><td>{escape(s.name)}</td><td>{s.status.value}</td><td>{s.duration_ms:.0f}</td>"
        f"<td>{escape(s.detail)}</td></tr>"
        for s in report.stages
    )
    sha = f" · SHA-256 {escape(report.target.sha256[:16])}…" if report.target.sha256 else ""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
        '<meta name="referrer" content="no-referrer">'
        f"<title>hulansiao · {escape(report.title)}</title><style>{_CSS}</style></head><body><main>"
        '<div class="brand">hulansiao<span>唬爛洨</span></div>'
        f"<h1>{escape(report.title)}</h1>"
        f'<p class="meta">{escape(report.target.display_name)} · {report.engine.value} · '
        f"{report.finished_at:%Y-%m-%d %H:%M} UTC{sha}</p>"
        f'<section class="summary">{_gauge(report.score, color)}<div>'
        f'<p class="band" style="color:{color}">{escape(band_en)} · {escape(band_zh)}</p>'
        f'<p class="labels">{tally} · {REVIEW_LABELS[report.review_status]}</p>'
        f'<ul class="counts">{count_pills}</ul>{floors}{labels}</div></section>'
        + (f'<section><h2 class="section">Notices</h2>{notices}</section>' if notices else "")
        + f'<section><h2 class="section">Findings 發現</h2>{cards}</section>'
        + inventory
        + verified
        + (
            '<section><h2 class="section">Stages</h2><table><thead><tr><th>Stage</th>'
            f"<th>Status</th><th>ms</th><th>Detail</th></tr></thead><tbody>{stages}</tbody>"
            "</table></section>"
            if stages
            else ""
        )
        + f"<footer>Report {escape(report.id)} · hulansiao {escape(report.tool_version)}. "
        "Findings flag claims for human review; they are not legal conclusions.</footer>"
        "</main></body></html>"
    )
