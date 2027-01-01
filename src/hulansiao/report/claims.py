"""Shared print labels for the evidence attached to candidate statements."""

from typing import Final

from hulansiao.core.models import ClaimEntry, ClaimInventory, ClaimStatus
from hulansiao.report.anchors import describe

STATUS: Final[dict[ClaimStatus, str]] = {
    "arithmetic_match": "算式相符 · Arithmetic matches",
    "citation_match": "引註編號相符 · Reference label matches",
    "source_match": "與官方數據吻合 · Official value matches",
    "source_difference": "與官方數據有差異，待複核 · Official value differs",
    "value_match": "跨頁數值相符 · Values agree",
    "discrepancy": "有差異 · Discrepancy",
    "review": "待複核 · Review",
    "unresolved": "待查證 · Unresolved",
}


def inventory_heading(inventory: ClaimInventory) -> str:
    total = len(inventory.entries)
    pending = sum(
        e.status in ("review", "unresolved", "source_difference") for e in inventory.entries
    )
    title = f"查核清單 · Candidate statements {total} · 待複核或查證 / open {pending}"
    if inventory.pages_total is not None:
        title += f" · 可讀頁面 / readable pages {inventory.pages_readable}/{inventory.pages_total}"
    if inventory.truncated:
        title += " · 已截斷 / truncated"
    return title


def inventory_line(entry: ClaimEntry) -> str:
    passage = entry.passage
    line = f"{STATUS[entry.status]} · {describe(passage)} · {passage.quote}"
    for ref in entry.sources:
        date = ref.source.retrieved_at
        retrieved = f" ({date.isoformat()})" if date else ""
        if ref.source.source in {"twse.monthly", "moi.population"}:
            label = "證交所 TWSE" if ref.source.source == "twse.monthly" else "內政部 MOI"
            line += f" · {label} · {ref.source.quote} · {ref.rating}{retrieved} · {ref.source.url}"
        else:
            line += f" · 相關報告 / related review · {ref.rating}{retrieved} · {ref.source.url}"
    return line
