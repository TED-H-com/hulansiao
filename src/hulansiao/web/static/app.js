// hulansiao local web UI. No frameworks, no inline code (CSP 'self'), no innerHTML with data.
"use strict";

const I18N = {
  en: {
    headline: "Drop anything. Get evidence, not vibes.",
    lead: "Pitch decks, guru posts, repositories, papers and news articles. Every finding points to the slide, line, page or pixel that proves it.",
    input_label: "Target to audit",
    placeholder: "Paste a URL, DOI, arXiv id or the post text — or drop a .pptx / .pdf / image / video here, or paste a screenshot.",
    choose_file: "Choose file",
    audit: "Audit",
    progress: "Audit in progress",
    cancel: "Cancel",
    findings: "Findings",
    recent: "Recent audits (this server session)",
    footer: "Findings flag claims for human review; they are not legal conclusions. Files are processed on this machine only.",
    dl_html: "HTML report", dl_json: "JSON", dl_md: "Markdown", dl_png: "Share card", dl_png_portrait: "Portrait card",
    claim: "Claim", evidence: "Evidence", raw_trace: "Raw trace", open: "Open",
    nothing: "Paste something or drop a file first.",
    no_findings: "No findings: nothing in this target could be checked or flagged.",
    findings_n: (n) => `${n} finding${n === 1 ? "" : "s"}`,
    floor: (rule, value) => `Veto floor ${rule}: score lifted to at least ${value}`,
    queued: "Queued", started: "Started", running: "Running", done: "Done", cancelled: "Cancelled",
    failed: "Failed",
    lost: "Lost the connection to the local server. Is `hulansiao serve` still running?",
    lang_button: "中文",
  },
  zh: {
    headline: "丟進來就好。給你證據，不給感覺。",
    lead: "募資簡報、大師貼文、程式碼庫、論文與新聞。每個發現都指向能證明它的投影片、程式行、頁碼或像素。",
    input_label: "要查核的目標",
    placeholder: "貼上網址、DOI、arXiv 編號或貼文內容，或把 .pptx / .pdf / 圖片 / 影片拖進來，也可以直接貼上截圖。",
    choose_file: "選擇檔案",
    audit: "開始查核",
    progress: "查核進行中",
    cancel: "取消",
    findings: "發現",
    recent: "最近的查核（本次伺服器執行期間）",
    footer: "發現僅標示需要人工複核的主張，並非法律結論。檔案只在這台電腦上處理。",
    dl_html: "HTML 報告", dl_json: "JSON", dl_md: "Markdown", dl_png: "分享卡", dl_png_portrait: "直式分享卡",
    claim: "主張", evidence: "證據", raw_trace: "原始追蹤", open: "開啟",
    nothing: "請先貼上內容或拖入檔案。",
    no_findings: "沒有發現：這個目標沒有可查核或可標示的內容。",
    findings_n: (n) => `${n} 個發現`,
    floor: (rule, value) => `否決下限 ${rule}：分數至少 ${value}`,
    queued: "排隊中", started: "開始", running: "執行中", done: "完成", cancelled: "已取消",
    failed: "失敗",
    lost: "與本機伺服器的連線中斷。`hulansiao serve` 還在執行嗎？",
    lang_button: "English",
  },
};

function storedLanguage() {
  try {
    return localStorage.getItem("hulansiao.lang");
  } catch (error) {
    return null; // storage disabled: fall back to the browser language
  }
}

function initialLanguage() {
  const stored = storedLanguage();
  if (stored === "en" || stored === "zh") return stored;
  return (navigator.language || "en").toLowerCase().startsWith("zh") ? "zh" : "en";
}

const state = { lang: initialLanguage(), file: null, job: null, source: null, shown: null };

const $ = (id) => document.getElementById(id);
const t = (key) => I18N[state.lang][key];

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else node.setAttribute(key, value);
  }
  for (const child of children) if (child) node.append(child);
  return node;
}

function svg(tag, attrs = {}) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  return node;
}

function applyLanguage() {
  document.documentElement.lang = state.lang === "zh" ? "zh-Hant-TW" : "en";
  for (const node of document.querySelectorAll("[data-i18n]")) {
    const value = t(node.dataset.i18n);
    if (typeof value === "string") node.textContent = value;
  }
  for (const node of document.querySelectorAll("[data-i18n-placeholder]")) {
    node.placeholder = t(node.dataset.i18nPlaceholder);
  }
  $("lang-toggle").textContent = t("lang_button");
}

function showError(message) {
  const box = $("form-error");
  box.textContent = message;
  box.hidden = !message;
}

function setFile(file) {
  state.file = file;
  $("file-chip").hidden = !file;
  $("file-name").textContent = file ? `${file.name} · ${(file.size / 1024).toFixed(0)} KB` : "";
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.method && options.method !== "GET") headers.set("X-Hulansiao", "1");
  const response = await fetch(path, { ...options, headers, credentials: "same-origin" });
  const isJson = (response.headers.get("content-type") || "").includes("application/json");
  const body = isJson ? await response.json() : null;
  if (!response.ok) {
    const error = (body && body.error) || { message: `HTTP ${response.status}`, hint: "" };
    throw new Error(error.hint ? `${error.message} (${error.hint})` : error.message);
  }
  return body;
}

async function submit(event) {
  if (event) event.preventDefault();
  showError("");
  const text = $("target").value.trim();
  if (!state.file && !text) {
    showError(t("nothing"));
    return;
  }
  const form = new FormData();
  if (state.file) form.append("file", state.file, state.file.name);
  else form.append("target", text);
  $("submit").disabled = true;
  try {
    const job = await api("/api/audits", { method: "POST", body: form });
    startProgress(job);
  } catch (error) {
    showError(error.message);
    $("submit").disabled = false;
  }
}

function startProgress(job) {
  state.job = job;
  $("result").hidden = true;
  $("progress").hidden = false;
  $("events").replaceChildren();
  $("bar-fill").style.width = "4%";
  if (state.source) state.source.close();
  const source = new EventSource(job.links.events);
  state.source = source;
  const add = (text) => {
    $("events").append(el("li", { text }));
    $("events").scrollTop = $("events").scrollHeight;
  };
  source.addEventListener("queued", () => add(t("queued")));
  source.addEventListener("started", () => add(t("started")));
  source.addEventListener("progress", (e) => {
    const data = JSON.parse(e.data);
    add(data.message);
    if (typeof data.fraction === "number") $("bar-fill").style.width = `${Math.max(4, data.fraction * 100)}%`;
  });
  source.addEventListener("done", async () => {
    source.close();
    $("bar-fill").style.width = "100%";
    add(t("done"));
    await openReport(job);
  });
  source.addEventListener("error", (e) => {
    if (!e.data) {
      // Transport error: the browser reconnects with Last-Event-ID unless it gave up.
      if (source.readyState === EventSource.CLOSED) {
        showError(t("lost"));
        finish();
      }
      return;
    }
    source.close();
    const data = JSON.parse(e.data);
    add(`${t("failed")}: ${data.message}`);
    showError(data.hint ? `${data.message} (${data.hint})` : data.message);
    finish();
  });
  source.addEventListener("cancelled", () => {
    source.close();
    add(t("cancelled"));
    finish();
  });
}

function finish() {
  $("submit").disabled = false;
  refreshHistory();
}

async function openReport(job) {
  try {
    const view = await api(job.links.view);
    renderReport(view, job);
    $("result").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    showError(error.message);
  }
  $("progress").hidden = true;
  finish();
}

function gauge(score, color) {
  const shown = Math.max(0, Math.min(100, score));
  const root = svg("svg", { viewBox: "0 0 120 74", "aria-hidden": "true" });
  const arc = "M10 64 A50 50 0 0 1 110 64";
  root.append(svg("path", { d: arc, fill: "none", stroke: "#cbd5e1", "stroke-width": 12, "stroke-linecap": "round", pathLength: 100 }));
  root.append(svg("path", { d: arc, fill: "none", stroke: color, "stroke-width": 12, "stroke-linecap": "round", pathLength: 100, "stroke-dasharray": `${shown.toFixed(1)} 100` }));
  const value = svg("text", { x: 60, y: 58, "text-anchor": "middle", "font-size": 26, "font-weight": 700, fill: color });
  value.textContent = shown.toFixed(0);
  const label = svg("text", { x: 60, y: 72, "text-anchor": "middle", "font-size": 8, fill: "currentColor" });
  label.textContent = "Hulan Score 唬爛指數";
  root.append(value, label);
  return root;
}

function pill(text, color) {
  const node = el("span", { class: "pill", text });
  node.style.background = color;
  return node;
}

function figure(image) {
  const root = svg("svg", { viewBox: `0 0 ${image.width} ${image.height}`, width: image.width, role: "img" });
  root.append(svg("image", { href: image.src, width: image.width, height: image.height }));
  const [x, y, w, h] = image.bbox;
  root.append(svg("rect", { class: "hl", x, y, width: w, height: h, rx: 4 }));
  const wrap = el("div", { class: "figure" });
  wrap.append(root);
  return wrap;
}

function card(finding) {
  const lang = state.lang === "zh" ? 1 : 0;
  const node = el("article", { class: "card", id: `finding-${finding.id}` });
  node.style.setProperty("--sev", finding.severity_color);
  node.append(
    pill(finding.severity_label[lang], finding.severity_color), " ",
    pill(finding.verdict_label[lang], "#334155"),
    el("h3", { text: finding.title }),
    el("p", { class: "facts", text: `${finding.detector} · ${finding.basis} · confidence ${finding.confidence.toFixed(2)} · ${finding.impact}${finding.tags.length ? " · " + finding.tags.join(", ") : ""}` }),
  );
  const claim = el("div", {}, el("h4", { text: t("claim") }), el("blockquote", { text: finding.claim }));
  for (const where of finding.claim_where) claim.append(el("span", { class: "where", text: where }));
  const list = el("ul", { class: "evidence" });
  for (const item of finding.evidence) {
    const li = el("li");
    if (item.quote) li.append(el("q", { text: item.quote }));
    if (item.url) {
      li.append(el("a", { href: item.url, target: "_blank", rel: "noopener noreferrer", class: "where", text: item.where }));
    } else {
      li.append(el("span", { class: "where", text: item.where }));
    }
    if (item.image) li.append(figure(item.image));
    list.append(li);
  }
  node.append(el("div", { class: "split" }, claim, el("div", {}, el("h4", { text: t("evidence") }), list)));
  node.append(el("p", { text: finding.explanation }));
  const details = el("details", {}, el("summary", { text: `${t("raw_trace")} · ${finding.id}` }), el("pre", { text: JSON.stringify(finding.trace, null, 2) }));
  node.append(details);
  return node;
}

function renderReport(view, job) {
  state.shown = { view, job };
  const lang = state.lang === "zh" ? 1 : 0;
  $("gauge").replaceChildren(gauge(view.score, view.band_color));
  $("gauge").setAttribute("aria-label", `Hulan Score ${Math.round(view.score)} / 100`);
  $("result-title").textContent = view.title;
  $("result-meta").textContent = `${view.target} · ${view.engine} · ${view.finished_at.slice(0, 16).replace("T", " ")} UTC · ${t("findings_n")(view.findings.length)}`;
  $("result-band").textContent = `${view.band_label[0]} · ${view.band_label[1]}`;
  $("result-band").style.color = view.band_color;
  const counts = {};
  for (const finding of view.findings) counts[finding.severity] = (counts[finding.severity] || 0) + 1;
  $("result-counts").replaceChildren(
    ...Object.entries(counts).map(([severity, n]) => {
      const sample = view.findings.find((f) => f.severity === severity);
      return el("li", {}, pill(`${sample.severity_label[lang]} ${n}`, sample.severity_color));
    }),
  );
  $("result-floors").textContent = view.floors.map((f) => t("floor")(f.rule, Math.round(f.floor))).join(" · ");
  $("dl-html").href = job.links.html;
  $("dl-json").href = job.links.json;
  $("dl-md").href = job.links.md;
  $("dl-png").href = job.links.png;
  $("dl-png-portrait").href = `${job.links.png}?layout=portrait`;
  $("notices").replaceChildren(...view.notices.map((n) => el("p", { class: "notice", text: n })));
  const cards = view.findings.map(card);
  $("cards").replaceChildren(...(cards.length ? cards : [el("p", { class: "notice", text: t("no_findings") })]));
  $("result").hidden = false;
}

async function refreshHistory() {
  try {
    const data = await api("/api/audits");
    const lang = state.lang === "zh" ? 1 : 0;
    const items = data.audits.map((job) => {
      const label = job.score !== undefined
        ? `${Math.round(job.score)} · ${job.band_label[lang]}`
        : t(job.status) || job.status;
      const li = el("li", {}, el("span", { text: `${job.display} — ${label}` }));
      if (job.status === "done") {
        const button = el("button", { type: "button", class: "ghost", text: t("open") });
        button.addEventListener("click", () => openReport(job));
        li.append(button);
      }
      return li;
    });
    $("history-list").replaceChildren(...items);
    $("history").hidden = items.length === 0;
  } catch (error) {
    $("history").hidden = true;
  }
}

function targetFromPath() {
  const raw = decodeURIComponent(location.pathname.slice(1)) + location.search;
  const match = /^(https?):\/\/?(.+)$/i.exec(raw);
  return match ? `${match[1].toLowerCase()}://${match[2]}` : null;
}

function wireDropZone() {
  const zone = $("drop-form");
  let depth = 0;
  document.addEventListener("dragenter", (e) => { e.preventDefault(); depth += 1; zone.classList.add("dragging"); });
  document.addEventListener("dragleave", () => { depth -= 1; if (depth <= 0) zone.classList.remove("dragging"); });
  document.addEventListener("dragover", (e) => e.preventDefault());
  document.addEventListener("drop", (e) => {
    e.preventDefault();
    depth = 0;
    zone.classList.remove("dragging");
    const file = e.dataTransfer && e.dataTransfer.files[0];
    if (file) setFile(file);
    else if (e.dataTransfer) $("target").value = e.dataTransfer.getData("text/plain") || $("target").value;
  });
  document.addEventListener("paste", (e) => {
    const file = e.clipboardData && [...e.clipboardData.files].find((f) => f.type.startsWith("image/"));
    if (file) {
      e.preventDefault();
      setFile(new File([file], file.name && file.name !== "image.png" ? file.name : "screenshot.png", { type: file.type }));
    }
  });
  $("file").addEventListener("change", (e) => setFile(e.target.files[0] || null));
  $("file-clear").addEventListener("click", () => { setFile(null); $("file").value = ""; });
}

function init() {
  applyLanguage();
  wireDropZone();
  $("drop-form").addEventListener("submit", submit);
  $("cancel").addEventListener("click", async () => {
    if (state.job) await api(`/api/audits/${state.job.id}`, { method: "DELETE" }).catch((e) => showError(e.message));
  });
  $("lang-toggle").addEventListener("click", () => {
    state.lang = state.lang === "zh" ? "en" : "zh";
    try {
      localStorage.setItem("hulansiao.lang", state.lang);
    } catch (error) {
      // storage disabled: the choice lasts for this page only
    }
    applyLanguage();
    if (state.shown) renderReport(state.shown.view, state.shown.job);
    refreshHistory();
  });
  refreshHistory();
  const fromPath = targetFromPath();
  if (fromPath) {
    $("target").value = fromPath;
    history.replaceState(null, "", "/");
    submit();
  }
}

init();
