"""Create a private offline labelling workspace from local PDF and PPTX files.

Run with --out labels.html followed by one or more source files. The HTML contains
the extracted text. The reviewer must explicitly confirm each document in a browser.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path

from hulansiao.core.errors import HulansiaoError, InputError
from hulansiao.core.limits import DEFAULT_LIMITS
from hulansiao.engines.base import EngineContext
from hulansiao.engines.pdf import read_pages
from hulansiao.engines.pptx_forensics.deck import read_deck

_MAX_HTML_DATA = 64 * 1024 * 1024


def _pages(path: Path) -> list[str]:
    """Use the same extraction boundaries as an audit, without running any checks."""
    kind = path.suffix.lower()
    if not path.is_file() or kind not in {".pdf", ".pptx"}:
        raise InputError("Choose a local PDF or PPTX file.")
    limit = DEFAULT_LIMITS.max_input_bytes
    if path.stat().st_size > limit:
        raise InputError("The source exceeds the audit input limit.")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise InputError("The source exceeds the audit input limit.")
    if kind == ".pdf":
        pdf = read_pages(data, "report.pdf", EngineContext(workdir=path.parent))
        if pdf.encrypted or pdf.partial_pages or len(pdf.lines) != pdf.page_count:
            raise InputError("The PDF is encrypted or its text extraction is incomplete.")
        pages = ["\n".join(lines) for lines in pdf.lines]
    else:
        slides = read_deck(data, name="report.pptx").slides
        # Keep physical numbering. Never export speaker notes, comments or hidden pages.
        pages = ["" if slide.hidden else slide.text for slide in slides]
    if not any(page.strip() for page in pages):
        raise InputError("No native visible text. Image-only reports need a text layer.")
    if len(pages) > 400 or sum(map(len, pages)) > 1_000_000:
        raise InputError("The evaluator accepts up to 400 pages and 1,000,000 characters.")
    return pages


def _payload(paths: list[Path]) -> str:
    records: list[str] = []
    seen: set[str] = set()
    size = 0
    for index, path in enumerate(paths, start=1):
        try:
            pages = _pages(path)
        except (HulansiaoError, OSError, ValueError, OverflowError) as exc:
            # No paths, parser diagnostics or user-controlled source material in logs.
            reason = exc.message if isinstance(exc, InputError) else "Could not read this file."
            raise InputError(f"Document {index}: {reason[:200]!a}") from None
        encoded = json.dumps(pages, ensure_ascii=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode("ascii")).hexdigest()
        if digest in seen:
            raise InputError(f"Document {index} repeats another document's visible text.")
        seen.add(digest)
        # JSON escapes control characters. Escaping markup delimiters additionally keeps
        # arbitrary HTML, closing script tags and comment nodes inert in the data block.
        record = '{"id":"doc-' + digest + '","pages":' + encoded + "}"
        record = record.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
        size += len(record)
        if size > _MAX_HTML_DATA:
            raise InputError("Workspace data exceeds 64 MiB. Use smaller batches.")
        records.append(record)
    return "[" + ",".join(records) + "]"


_STYLE = """
:root{color:#19323b;background:#f3f6f6;font:16px/1.55 system-ui,sans-serif}
*{box-sizing:border-box}
main{max-width:68rem;margin:1rem auto;padding:0 .65rem}
h1{font-size:1.65rem;margin:.5rem 0}
h2{font-size:1.1rem;margin:.2rem 0}
p{margin:.4rem 0;color:#425f68}
section,aside{background:white;border:1px solid #c1d3d6;border-radius:12px;
  padding:1rem;margin:.8rem 0}
header,.row{display:flex;gap:.7rem;align-items:center;flex-wrap:wrap}
header{justify-content:space-between}
.columns{display:grid;grid-template-columns:3fr 2fr;gap:1rem}
.columns>*{min-width:0}
label{display:block;margin:.45rem 0;font-weight:600}
button,select,textarea{font:inherit;border:1px solid #829ca3;border-radius:.4rem;
  padding:.48rem;max-width:100%}
button{background:#075e59;color:white;cursor:pointer;padding:.5rem .9rem}
button:disabled{background:#d7e5e7;color:#4e6369;cursor:default}
button.secondary{background:#fff;color:#075e59}
select{background:white;color:inherit}
textarea{width:100%;font-size:1.02rem;line-height:1.7;background:#f7fbfc;resize:vertical;white-space:pre-wrap}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;background:#ecf3f3;padding:.6rem;max-height:13rem;overflow:auto}
li{margin-bottom:1rem}
small{color:#42646b}
:focus-visible{outline:3px solid #d49326;outline-offset:2px}
#message{color:#993822}
@media(max-width:44rem){.columns{display:block}main{padding:0}section,aside{padding:.75rem}}
"""

_BODY = """
<main>
<header><h1>人工標註工作台</h1><strong id="progress" role="status"></strong></header>
<p>此頁離線運作。HTML 和下載檔都含原文，請妥善保管。重新載入或關閉頁面會清除未下載的進度。</p>
<section>
<div class="row">
<label>文件 <select id="document"></select></label>
<label>主要類別 <select id="category">
<option value="">請選擇</option><option value="arithmetic">同頁算式有誤</option>
<option value="cross_page">跨頁矛盾</option><option value="clean">算式相符的對照文件</option>
<option value="incomplete">資料不完整的對照文件</option>
</select></label>
</div>
<p>頁碼依原檔順序。可能缺少圖中文字、頁碼、隱藏投影片或註解。請對照原檔，文字有缺漏時可略過該份文件。</p>
</section>
<div class="columns">
<section>
<h2>選取原文</h2>
<label>來源頁 <select id="page"></select></label>
<label for="source">請反白一段在本頁只出現一次的完整主張</label>
<textarea id="source" rows="13" readonly spellcheck="false" dir="auto"></textarea>
<p id="empty" hidden>此頁沒有可標註的原文。</p>
</section>
<aside>
<h2>判讀與對照</h2>
<label>判讀結果 <select id="outcome">
<option value="">請選擇</option><option value="discrepancy">數值或原文矛盾</option>
<option value="arithmetic_match">算式相符</option>
<option value="unresolved">資料不足，無法判定</option>
</select></label>
<label>對照頁 <select id="other"></select></label>
<pre id="comparison" dir="auto" hidden></pre>
<p>跨頁矛盾請指定另一頁，確認日期、單位及比較範圍一致。同頁算式不需對照頁。</p>
<button type="button" id="add">加入選取的原文</button>
<p id="message" role="alert"></p>
</aside>
</div>
<section>
<h2>本份文件的標註</h2>
<ol id="labels"></ol>
<p id="hint" role="status"></p>
<label><input type="checkbox" id="confirmed" disabled>
我已親自核對本份原檔、引文、判讀及對照頁，確認標註內容可供評測。</label>
<div class="row">
<button type="button" id="export" disabled>下載已確認的 JSONL</button>
<small>只會匯出已逐份確認的文件。修改類別、增刪標註後須重新確認。</small>
</div>
</section>
</main>"""

_SCRIPT = r"""
(() => {
  "use strict";
  const el = id => document.getElementById(id);
  const docs = JSON.parse(el("data").textContent);
  el("data").remove();
  const entries = docs.map(() => ({category:"", labels:[], confirmed:false}));
  const current = () => entries[Number(el("document").value)];
  const pages = () => docs[Number(el("document").value)].pages;
  const selectedPage = () => Number(el("page").value);
  const source = el("source");
  const outcomes = new Map(Array.from(el("outcome").options, item => [item.value, item.text]));
  const message = text => { el("message").textContent = text; };
  function progress() {
    const total = entries.filter(entry => entry.confirmed).length;
    el("progress").textContent = "已確認 " + total + " / " + docs.length;
    el("export").disabled = total === 0;
    const index = Number(el("document").value);
    el("document").options[index].text = title(index);
  }
  function title(i) {
    return (i + 1) + " · " + docs[i].id.slice(4, 14) + (entries[i].confirmed ? " ✓" : "");
  }
  function preview() {
    const other = Number(el("other").value);
    el("comparison").hidden = !other;
    el("comparison").textContent = other ? pages()[other - 1] : "";
  }
  function showPage() {
    const index = selectedPage();
    source.value = pages()[index - 1];
    source.setSelectionRange(0, 0);
    source.scrollTop = 0;
    el("empty").hidden = Boolean(source.value.trim());
    el("other").replaceChildren(new Option("無", ""));
    pages().forEach((page, i) => {
      if (page.trim() && i + 1 !== index) el("other").add(new Option(String(i + 1), String(i + 1)));
    });
    el("outcome").value = "";
    message("");
    preview();
  }
  function categoryIssue(entry) {
    if (!entry.category) return "請先選擇主要類別。";
    const labels = entry.labels;
    if (!labels.length) return "請至少加入一則標註。";
    const conflicts = labels.filter(x => x.outcome === "discrepancy");
    if (entry.category === "cross_page" &&
        (!conflicts.length || conflicts.some(x => !x.other_page))) {
      return "每個跨頁矛盾都需要另一頁原文。";
    }
    if (entry.category === "arithmetic" && !conflicts.some(x => !x.other_page)) {
      return "同頁算式有誤的文件至少要有一則同頁矛盾。";
    }
    if (entry.category === "clean" && labels.some(x => x.outcome !== "arithmetic_match")) {
      return "算式相符的對照文件只保留算式相符的標註。";
    }
    if (entry.category === "incomplete" && labels.some(x => x.outcome !== "unresolved")) {
      return "資料不完整的對照文件只保留無法判定的標註。";
    }
    return "";
  }
  function renderLabels() {
    const entry = current();
    const list = el("labels");
    list.replaceChildren();
    entry.labels.forEach((item, index) => {
      const row = document.createElement("li");
      const quote = document.createElement("pre");
      quote.dir = "auto";
      quote.textContent = item.quote;
      const remove = document.createElement("button");
      remove.className = "secondary";
      remove.textContent = "移除此標註";
      remove.onclick = () => {
        entry.labels.splice(index, 1);
        entry.confirmed = false;
        renderLabels();
      };
      const other = item.other_page ? " ↔ " + item.other_page : "";
      row.append("第 " + item.page + other + " 頁 · " + outcomes.get(item.outcome), quote, remove);
      list.append(row);
    });
    const issue = categoryIssue(entry);
    el("hint").textContent = issue;
    el("confirmed").disabled = Boolean(issue);
    el("confirmed").checked = entry.confirmed;
    progress();
  }
  function showDocument() {
    el("category").value = current().category;
    el("page").replaceChildren();
    pages().forEach((page, i) => {
      el("page").add(new Option(String(i + 1) + (page.trim() ? "" : "（空白）"), String(i + 1)));
    });
    showPage();
    renderLabels();
  }
  function originalOffset(text, offset) {
    // Textarea APIs expose UTF-16 indices with CRLF collapsed to a single LF.
    let pos = 0;
    for (let i = 0; i < offset; i++) {
      if (text[pos] === "\r" && text[pos + 1] === "\n") pos++;
      pos++;
    }
    return pos;
  }
  el("add").onclick = () => {
    const entry = current();
    const page = selectedPage();
    const text = pages()[page - 1];
    const start = originalOffset(text, source.selectionStart);
    const end = originalOffset(text, source.selectionEnd);
    const quote = text.slice(start, end);
    const outcome = el("outcome").value;
    const other = Number(el("other").value);
    if (!entry.category || !outcome) return message("請選擇主要類別與判讀結果。");
    if (!/[\p{L}\p{N}]/u.test(quote)) return message("請先在來源頁反白原文。");
    if (/[\uDC00-\uDFFF]/.test(text[start]) || /[\uDC00-\uDFFF]/.test(text[end])) {
      return message("請完整選取每個字元。");
    }
    if (text.indexOf(quote) !== text.lastIndexOf(quote)) {
      return message("這段原文在本頁重複，請擴大選取範圍。");
    }
    if (entry.labels.some(x => x.page === page && x.quote === quote)) {
      return message("這段原文已標註。");
    }
    if (entry.labels.length >= 256) return message("每份文件最多 256 則標註。");
    if (entry.category === "cross_page" && outcome === "discrepancy" && !other) {
      return message("請選擇對照頁。");
    }
    if (other && outcome !== "discrepancy") return message("僅矛盾判讀需要對照頁。");
    const item = {page, quote, outcome};
    if (other) item.other_page = other;
    entry.labels.push(item);
    entry.confirmed = false;
    message("");
    renderLabels();
    source.setSelectionRange(0, 0);
    el("outcome").value = "";
    el("other").value = "";
    preview();
  };
  el("category").onchange = () => {
    current().category = el("category").value;
    current().confirmed = false;
    renderLabels();
  };
  el("confirmed").onchange = () => {
    current().confirmed = el("confirmed").checked && !categoryIssue(current());
    progress();
  };
  el("export").onclick = () => {
    const lines = [];
    entries.forEach((entry, i) => {
      if (!entry.confirmed || categoryIssue(entry)) return;
      const row = JSON.stringify({...docs[i], category:entry.category, expected:entry.labels,
        provenance:"human"});
      // A Unicode-aware line reader must see exactly one JSON object per document.
      lines.push(row.replace(/[\u0085\u2028\u2029]/g,
        ch => "\\u" + ch.charCodeAt(0).toString(16).padStart(4, "0")));
    });
    if (!lines.length) return;
    const file = new Blob([lines.join("\n") + "\n"], {type:"application/x-ndjson"});
    const link = document.createElement("a");
    link.href = URL.createObjectURL(file);
    link.download = "reviewed.jsonl";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };
  el("document").onchange = showDocument;
  el("page").onchange = showPage;
  el("other").onchange = preview;
  docs.forEach((doc, i) => el("document").add(new Option(title(i), String(i))));
  showDocument();
})();
"""


def _hash(content: str) -> str:
    return base64.b64encode(hashlib.sha256(content.encode("utf-8")).digest()).decode("ascii")


def _workspace(payload: str) -> str:
    policy = (
        f"default-src 'none'; style-src 'sha256-{_hash(_STYLE)}'; "
        f"script-src 'sha256-{_hash(_SCRIPT)}'; connect-src 'none'; "
        "form-action 'none'; base-uri 'none'; object-src 'none'"
    )
    return (
        '<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{policy}">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>人工標註工作台</title>"
        f"<style>{_STYLE}</style></head><body>{_BODY}"
        f'<script type="application/json" id="data">{payload}</script>'
        f"<script>{_SCRIPT}</script></body></html>\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path, nargs="+", help="Local PDF or PPTX files")
    parser.add_argument("--out", type=Path, required=True, help="New standalone HTML file")
    args = parser.parse_args()
    out: Path = args.out
    if out.suffix.lower() != ".html":
        parser.error("--out must be a new .html file")
    try:
        html = _workspace(_payload(args.sources))
        out.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation also rules out output symlinks and accidental source overwrite.
        with os.fdopen(
            os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
            "w",
            encoding="utf-8",
            newline="\n",
        ) as output:
            output.write(html)
    except InputError as exc:
        parser.error(exc.message)
    except OSError:
        parser.error("Cannot create this output. Choose a new path in a writable directory.")
    print(f"Prepared {len(args.sources)} documents locally. Keep the HTML and exports private.")


if __name__ == "__main__":
    main()
