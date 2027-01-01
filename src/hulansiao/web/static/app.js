// hulansiao local web UI. No frameworks, no inline code (CSP 'self'), no innerHTML with data.
"use strict";

const I18N = {
  en: {
    headline: "Drop anything. Get evidence, not vibes.",
    lead: "Audit pitch decks (.pptx or PDF), guru posts, repositories, papers and news articles. Choose PDF checks or let us select them automatically.",
    input_label: "Target to audit",
    placeholder: "Paste a URL, DOI, arXiv id, post or screenshot. Drop a PPTX, PDF, DOCX, XLSX, text file, image or video here.",
    scope_docx: "Only body paragraphs and tables are checked. Headers, footers, notes and drawings are excluded. AI review uses the extracted text.",
    scope_xlsx: "Checks stored values from visible sheets. Hidden rows and columns may be included. AI sees the extracted text. Cached results may be stale. Formulas are never run.",
    scope_text: "The file is checked as text. Table structure and formulas are not evaluated.",
    choose_file: "Choose file",
    audit: "Audit",
    official_label: "Compare with Taiwan official data",
    official_notice: "For relevant claims, this check retrieves stock exchange and household registration data without sending the file or quoted statements. It works without AI.",
    official_once: "Applies to this audit only.",
    official_server: "Enabled by this server.",
    official_unavailable: "Offline and mock servers cannot retrieve official data.",
    official_unknown: "Official data checks are disabled until server settings load.",
    pdf_mode: "PDF checks for this audit",
    pdf_auto: "Auto · use PDF content",
    pdf_report: "Report · figures and slides",
    pdf_paper: "Paper · claims and citations",
    pdf_scope: "For PDF uploads and direct PDF links. Leave Auto selected for other inputs.",
    pdf_online: "Paper checks may send reference titles and identifiers to scholarly indexes.",
    pdf_offline: "External scholarly lookups are disabled.",
    pdf_unknown: "Scholarly lookup settings are unavailable.",
    require_review: "Require both AI reviews before saving a report",
    review_optional: "A preliminary report is allowed if full review is unavailable.",
    review_forced: "Required by this server.",
    review_ready: "The provider receives source excerpts for both reviews. An incomplete review produces no report.",
    review_key: "Choose an online provider and add its API key to run both reviews.",
    review_unavailable: "Full review needs an online server without the Local Mock Upstream.",
    review_config: "Waiting for the server's AI settings before sending any text or files.",
    review_config_failed: "Unable to confirm where the server sends excerpts. Audits are paused. Reload the page or open LLM key to retry.",
    review_provider: "When you start an audit, the selected provider receives source excerpts.",
    progress: "Audit in progress",
    cancel: "Cancel",
    findings: "Findings",
    recent: "Recent audits (this server session)",
    footer: "Findings need human review. When AI is enabled, the selected provider receives excerpts from the material.",
    dl_html: "HTML report", dl_json: "JSON", dl_md: "Markdown", dl_png: "Share card", dl_png_portrait: "Portrait card",
    claim: "Claim", evidence: "Evidence", raw_trace: "Raw trace", open: "Open",
    nothing: "Paste something or drop a file first.",
    verified_math: "Internal consistency checks matched",
    no_findings: "These checks produced no findings. Review the coverage above before relying on the claims.",
    findings_n: (n) => `${n} finding${n === 1 ? "" : "s"}`,
    floor: (rule, value) => `Veto floor ${rule}: score lifted to at least ${value}`,
    queued: "Queued", started: "Started", running: "Running", done: "Done", cancelled: "Cancelled",
    failed: "Failed",
    lost: "Lost the connection to the local server. Is `hulansiao serve` still running?",
    lang_button: "中文",
    key_button: "LLM key",
    chip_off: "LLM off",
    chip_wait: "Checking AI settings",
    chip_unknown: "AI settings unavailable",
    chip_server: (name) => `Server LLM: ${name}`,
    chip_own: (name) => `Your key: ${name}`,
    byok_title: "Bring your own LLM key",
    byok_intro: "Your key stays in this browser's local storage. It is sent in a request header only when you start an audit or ask about a finding, is used for that request alone, and is never stored or logged by the server. Base URLs always come from the server's settings.",
    byok_offline: "This server runs offline: only a provider on this machine (a local Ollama) may receive the material.",
    provider: "Provider",
    model: "Model (optional)",
    model_default: (model) => `Leave empty for the server's default: ${model}`,
    api_key: "API key",
    key_needed: "Paste your API key. It is not shown again after saving.",
    key_saved: (name) => `A key for ${name} is saved in this browser. Leave the field empty to keep it.`,
    key_optional: "This provider does not need a key.",
    key_missing: "Enter the API key for this provider.",
    key_bad: "A key is up to 512 printable ASCII characters without spaces.",
    model_bad: "A model name uses letters, digits and . _ : / @ + - only, up to 200 characters.",
    model_has_key: "The model field holds the API key. Put the key in the key field.",
    storage_off: "This browser does not allow local storage, so the key cannot be saved.",
    config_failed: "The server's settings could not be loaded, so no provider can be chosen. Close this window and open it again to retry.",
    forget: "Forget key",
    close: "Close",
    save: "Save",
    interrogate: "Interrogate this flaw",
    question: "Your question",
    question_hint: (n) => "Up to " + n + " characters. The LLM receives this finding, its source text and excerpts from up to 4 recent exchanges. Chat expires after 15 minutes of inactivity.",
    new_chat: "New chat",
    recent_turns: "Recent exchanges",
    tool_lookup: "Look up evidence in this report (one extra LLM call)",
    read_anchors: "Evidence cited for this finding",
    find_passages: "Matching passages from this report",
    limited_lookup: "Partial results",
    empty_lookup: "No matches in the text checked.",
    ask: "Ask",
    stop: "Stop",
    answer_label: "LLM answer · probabilistic, needs human review",
    answering: "The LLM is answering…",
    answered: (provider, model) => `Answered by ${provider} ${model}. Check it against the evidence before relying on it.`,
    stopped: "Stopped. The answer above is incomplete.",
    question_empty: "Type a question about this finding first.",
    no_llm: "No LLM is set up. Add your own key with the LLM key button, or start hulansiao serve with HULANSIAO_LLM set.",
    cut_off: "The answer was cut off: the connection to the local server closed.",
    saved: "Saved reports (audit history)",
    saved_on: "History on",
    saved_off: "History off",
    saved_unavailable: "History unavailable",
    saved_off_note: "This server was started with --no-history, so finished reports are not saved. Download a report to keep it.",
    saved_unavailable_note: "The audit history could not be opened, so finished reports are not saved. The server log says why.",
    saved_search: "Search saved reports",
    saved_placeholder: "Search by name, title, report id or SHA-256 prefix",
    saved_none: "No saved reports yet. Finished audits appear here.",
    saved_none_match: "No saved report matches this search.",
    load_more: "Load more",
    delete: "Delete",
    delete_confirm: "Delete this saved report?",
    keep: "Keep",
    deleted: (name) => `Deleted ${name}.`,
  },
  zh: {
    headline: "丟進來就好。給你證據，不給感覺。",
    lead: "查核投資簡報（.pptx 或 PDF）、大師貼文、程式碼庫、論文與新聞。可自選 PDF 查核方式，也可由系統自動判斷。",
    input_label: "要查核的目標",
    placeholder: "貼上網址、DOI、arXiv 編號、貼文或截圖。也可拖放 PPTX、PDF、DOCX、XLSX、文字檔、圖片或影片。",
    scope_docx: "只查正文段落和表格，不含頁首頁尾、註腳與圖形。AI 複核使用擷取到的文字。",
    scope_xlsx: "只查可見工作表的儲存值，可能包含隱藏的列或欄。AI 複核使用擷取到的文字。公式快取可能過期，系統不會執行公式。",
    scope_text: "按原文查核，不會檢查表格結構或執行公式。",
    choose_file: "選擇檔案",
    audit: "開始查核",
    official_label: "比對台灣官方資料",
    official_notice: "遇到相關主張時，這項查核會下載證交所及戶政統計資料，不會傳送檔案或原文引句。無須啟用 AI。",
    official_once: "僅適用本次查核。",
    official_server: "伺服器已啟用。",
    official_unavailable: "離線及本機模擬模式無法下載官方資料。",
    official_unknown: "載入伺服器設定後才能使用官方資料查核。",
    pdf_mode: "這次的 PDF 查核方式",
    pdf_auto: "自動 · 依 PDF 內容判斷",
    pdf_report: "報告 · 檢查數字與簡報",
    pdf_paper: "論文 · 檢查主張與引文",
    pdf_scope: "適用於 PDF 上傳與 PDF 直連網址。其他輸入請保留「自動」。",
    pdf_online: "查核論文時，可能將參考文獻標題與識別碼送至學術資料庫查詢。",
    pdf_offline: "外部學術資料庫查詢已停用。",
    pdf_unknown: "尚未取得學術資料庫查詢設定。",
    require_review: "兩輪 AI 複核都完成後才產生報告",
    review_optional: "若無法完成兩輪複核，仍可取得初查報告。",
    review_forced: "伺服器已強制啟用雙審。",
    review_ready: "兩輪複核都會將原文摘錄傳給供應商。任一輪未完成就不會產生報告。",
    review_key: "請選擇線上供應商，並輸入 API 金鑰以啟用雙審。",
    review_unavailable: "完整複核需要連線。請關閉伺服器的離線模式及本機模擬服務。",
    review_config: "正在確認伺服器的 AI 設定，暫停送出文字和檔案。",
    review_config_failed: "無法確認伺服器會將摘錄傳到哪裡，已暫停查核。請重新載入頁面或開啟「LLM 金鑰」重試。",
    review_provider: "開始查核時，系統會將原文摘錄傳給所選的供應商。",
    progress: "查核進行中",
    cancel: "取消",
    findings: "發現",
    recent: "最近的查核（本次伺服器執行期間）",
    footer: "查核結果需要人工複核。啟用 AI 時，選用的供應商會收到原文摘錄。",
    dl_html: "HTML 報告", dl_json: "JSON", dl_md: "Markdown", dl_png: "分享卡", dl_png_portrait: "直式分享卡",
    claim: "主張", evidence: "證據", raw_trace: "原始追蹤", open: "開啟",
    nothing: "請先貼上內容或拖入檔案。",
    verified_math: "檔內比對吻合，原始資料仍需核實",
    no_findings: "這次檢查沒有產生可列入報告的發現。文件中的說法仍待查證，請先確認上方的檢查範圍。",
    findings_n: (n) => `${n} 個發現`,
    floor: (rule, value) => `否決下限 ${rule}：分數至少 ${value}`,
    queued: "排隊中", started: "開始", running: "執行中", done: "完成", cancelled: "已取消",
    failed: "失敗",
    lost: "與本機伺服器的連線中斷。`hulansiao serve` 還在執行嗎？",
    lang_button: "English",
    key_button: "LLM 金鑰",
    chip_off: "LLM 未啟用",
    chip_wait: "正在確認 AI 設定",
    chip_unknown: "無法確認 AI 設定",
    chip_server: (name) => `伺服器 LLM：${name}`,
    chip_own: (name) => `你的金鑰：${name}`,
    byok_title: "自備 LLM 金鑰",
    byok_intro: "金鑰只存在這個瀏覽器的本機儲存空間。只有在你開始查核或追問發現時，才會放在請求標頭中送出，只用於該次請求，伺服器不會儲存或記錄。服務網址一律採用伺服器的設定。",
    byok_offline: "這台伺服器以離線模式執行：只有這台電腦上的供應商（本機 Ollama）可以接收查核內容。",
    provider: "供應商",
    model: "模型（選填）",
    model_default: (model) => `留空則使用伺服器的預設模型：${model}`,
    api_key: "API 金鑰",
    key_needed: "貼上你的 API 金鑰。儲存後不會再顯示。",
    key_saved: (name) => `這個瀏覽器已儲存 ${name} 的金鑰。欄位留空即可沿用。`,
    key_optional: "這個供應商不需要金鑰。",
    key_missing: "請輸入這個供應商的 API 金鑰。",
    key_bad: "金鑰最多 512 個字元，須為不含空白的可列印 ASCII 字元。",
    model_bad: "模型名稱只能使用英數字與 . _ : / @ + -，最多 200 個字元。",
    model_has_key: "模型欄位填的是 API 金鑰，請把金鑰移到金鑰欄位。",
    storage_off: "這個瀏覽器不允許本機儲存，因此無法儲存金鑰。",
    config_failed: "無法載入伺服器的設定，因此無法選擇供應商。請關閉這個視窗後再開啟一次以重試。",
    forget: "忘記金鑰",
    close: "關閉",
    save: "儲存",
    interrogate: "追問這個漏洞",
    question: "你的問題",
    question_hint: (n) => "最多 " + n + " 字元。LLM 會收到本項發現、相關原文及最近 4 輪對話摘錄。閒置 15 分鐘後對話失效。",
    new_chat: "新對話",
    recent_turns: "最近的問答",
    tool_lookup: "查閱本報告的證據（多呼叫 LLM 一次）",
    read_anchors: "本項發現引用的證據",
    find_passages: "本報告中符合的段落",
    limited_lookup: "僅列出部分結果",
    empty_lookup: "查閱的文字中沒有符合的段落。",
    ask: "提問",
    stop: "停止",
    answer_label: "LLM 回答・機率性推論，需人工複核",
    answering: "LLM 正在回答…",
    answered: (provider, model) => `由 ${provider} ${model} 回答。採信前請對照證據。`,
    stopped: "已停止。上面的回答不完整。",
    question_empty: "請先輸入關於這個發現的問題。",
    no_llm: "尚未設定 LLM。請用「LLM 金鑰」按鈕加入你的金鑰，或在啟動 hulansiao serve 時設定 HULANSIAO_LLM。",
    cut_off: "回答中斷：與本機伺服器的連線已關閉。",
    saved: "已儲存的報告（查核歷史）",
    saved_on: "歷史紀錄：開啟",
    saved_off: "歷史紀錄：關閉",
    saved_unavailable: "歷史紀錄：無法使用",
    saved_off_note: "這台伺服器以 --no-history 啟動，完成的報告不會被儲存。如需保留，請下載報告。",
    saved_unavailable_note: "無法開啟查核歷史紀錄，因此完成的報告不會被儲存。原因請見伺服器日誌。",
    saved_search: "搜尋已儲存的報告",
    saved_placeholder: "以名稱、標題、報告編號或 SHA-256 前綴搜尋",
    saved_none: "還沒有已儲存的報告。完成的查核會出現在這裡。",
    saved_none_match: "沒有符合這個搜尋的已儲存報告。",
    load_more: "載入更多",
    delete: "刪除",
    delete_confirm: "要刪除這份已儲存的報告嗎？",
    keep: "保留",
    deleted: (name) => `已刪除 ${name}。`,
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

const state = {
  lang: initialLanguage(), file: null, job: null, source: null, shown: null, config: null, drawer: null,
  // The /api/config request under way, and whether the key dialog is waiting for it to open.
  configRequest: null, configFailed: false, keyOpening: false,
  // The audit history panel: mode is on, off or unavailable (null until /api/health answers).
  saved: { mode: null, query: "", reports: [], more: false, loaded: false, ticket: 0, timer: null },
};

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
  renderChip();
  renderDocumentScope();
  if ($("key-dialog").open) updateKeyHints();
}

// ------------------------------------------------------------ bring your own key
// The key lives in localStorage only. It travels in request headers (never in a URL) with the
// requests that start an audit or ask about a finding, and is never put back into the page.

const BYOK = "hulansiao.byok.";
const BYOK_FIELDS = ["provider", "key", "model"];
const KEY_PATTERN = /^[\x21-\x7e]{1,512}$/;
const MODEL_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._:\/@+-]{0,199}$/;

function readByok() {
  try {
    const provider = localStorage.getItem(`${BYOK}provider`);
    if (!provider) return null;
    return {
      provider,
      key: localStorage.getItem(`${BYOK}key`) || "",
      model: localStorage.getItem(`${BYOK}model`) || "",
    };
  } catch (error) {
    return null; // storage disabled: no key
  }
}

function writeByok(value) {
  try {
    for (const field of BYOK_FIELDS) {
      if (value[field]) localStorage.setItem(`${BYOK}${field}`, value[field]);
      else localStorage.removeItem(`${BYOK}${field}`);
    }
    return true;
  } catch (error) {
    return false;
  }
}

function forgetByok() {
  try {
    for (const field of BYOK_FIELDS) localStorage.removeItem(`${BYOK}${field}`);
  } catch (error) {
    // storage disabled: nothing was saved
  }
}

function byokHeaders() {
  const own = readByok();
  if (!own) return {};
  const headers = { "X-Hulansiao-LLM": own.provider };
  if (own.key) headers["X-Hulansiao-LLM-Key"] = own.key;
  if (own.model) headers["X-Hulansiao-LLM-Model"] = own.model;
  return headers;
}

function providerInfo(name) {
  const providers = (state.config && state.config.providers) || [];
  return providers.find((p) => p.name === name) || null;
}

function renderChip() {
  const chip = $("llm-chip");
  const own = readByok();
  const server = state.config && state.config.server_llm;
  let mode = "off";
  let text = t("chip_off");
  if (!state.config) {
    mode = "unknown";
    text = t(state.configFailed ? "chip_unknown" : "chip_wait");
  } else if (own) {
    mode = "own";
    text = t("chip_own")(own.model ? `${own.provider} · ${own.model}` : own.provider);
  } else if (server) {
    mode = "server";
    text = t("chip_server")(server);
  }
  chip.dataset.state = mode;
  chip.textContent = text;
  chip.title = text;
  renderReview();
  renderOfficialData();
  const lookup = state.config?.scholarly_lookups;
  $("pdf-hint").textContent = t("pdf_scope") + " " +
    t(lookup == null ? "pdf_unknown" : lookup ? "pdf_online" : "pdf_offline");
}

function renderOfficialData() {
  const box = $("official-data");
  const enabled = Boolean(state.config?.official_data_available);
  const forced = enabled && state.config.official_data;
  box.disabled = !enabled || forced;
  if (box.disabled) box.checked = forced;
  $("official-hint").textContent = enabled
    ? t(forced ? "official_server" : "official_once") + " " + t("official_notice")
    : t(state.config ? "official_unavailable" : "official_unknown");
}

// Selecting a browser provider replaces the server provider for this request.
function renderReview() {
  const box = $("require-review");
  const policy = state.config;
  const own = readByok();
  const forced = Boolean(policy?.require_review);
  if (forced) box.checked = true;
  box.disabled = forced || !policy;
  const keyed = own ? own.key && providerInfo(own.provider)?.needs_key : policy?.server_keyed;
  let hint = "review_optional";
  if (!policy) {
    hint = state.configFailed ? "review_config_failed" : "review_config";
  } else if (box.checked) {
    if (!policy.review_available) hint = "review_unavailable";
    else hint = keyed ? "review_ready" : "review_key";
  } else if (own || policy.server_llm) {
    hint = "review_provider";
  }
  const note = $("review-hint");
  note.textContent = (forced ? t("review_forced") + " " : "") + t(hint);
  $("review-key").hidden = hint !== "review_key" && hint !== "review_config_failed";
  return Boolean(policy) && (!box.checked || hint === "review_ready");
}

function keyError(message) {
  $("key-error").textContent = message;
  $("key-error").hidden = !message;
}

function updateKeyHints() {
  const name = $("key-provider").value;
  const info = providerInfo(name);
  const own = readByok();
  $("key-model").placeholder = info ? info.model : "";
  $("key-model-hint").textContent = info ? t("model_default")(info.model) : "";
  let hint = t("key_needed");
  if (own && own.provider === name && own.key) hint = t("key_saved")(name);
  else if (info && !info.needs_key) hint = t("key_optional");
  $("key-secret-hint").textContent = hint;
}

function chooseProvider() {
  const own = readByok();
  const name = $("key-provider").value;
  $("key-model").value = own && own.provider === name ? own.model : "";
  $("key-secret").value = "";
  keyError("");
  updateKeyHints();
}

function fillKeyDialog() {
  const providers = (state.config && state.config.providers) || [];
  const own = readByok();
  const select = $("key-provider");
  select.replaceChildren(...providers.map((p) => el("option", { value: p.name, text: p.name })));
  const fallback = (state.config && state.config.server_llm) || (providers[0] && providers[0].name) || "";
  select.value = own && providerInfo(own.provider) ? own.provider : fallback;
  $("key-offline").hidden = !(state.config && state.config.offline);
  $("key-forget").disabled = !own;
  chooseProvider();
  if (!state.config) keyError(t("config_failed"));
}

// The providers come from /api/config, which the page asks for as it starts: a dialog opened
// before the answer waits for it, and one opened after the request failed asks again.
async function openKeyDialog() {
  if (state.keyOpening || $("key-dialog").open) return;
  state.keyOpening = true;
  if (!state.config) await loadConfig();
  state.keyOpening = false;
  fillKeyDialog();
  $("key-dialog").showModal();
  $("key-provider").focus();
}

function closeKeyDialog() {
  $("key-secret").value = "";
  if ($("key-dialog").open) $("key-dialog").close();
}

function saveKey(event) {
  event.preventDefault();
  const provider = $("key-provider").value;
  const info = providerInfo(provider);
  const own = readByok();
  const typed = $("key-secret").value.trim();
  const model = $("key-model").value.trim();
  const key = typed || (own && own.provider === provider ? own.key : "");
  if (!info) return keyError(state.config ? t("key_missing") : t("config_failed"));
  if (!key && info.needs_key) return keyError(t("key_missing"));
  if (key && !KEY_PATTERN.test(key)) return keyError(t("key_bad"));
  if (model && !MODEL_PATTERN.test(model)) return keyError(t("model_bad"));
  if (key && model.includes(key)) return keyError(t("model_has_key"));
  if (!writeByok({ provider, key, model })) return keyError(t("storage_off"));
  if (state.drawer) resetConversation();
  closeKeyDialog();
  renderChip();
  return undefined;
}

function forgetKey() {
  forgetByok();
  if (state.drawer) resetConversation();
  $("key-model").value = "";
  closeKeyDialog();
  renderChip();
}

function wireKeyDialog() {
  $("key-button").addEventListener("click", openKeyDialog);
  $("review-key").addEventListener("click", openKeyDialog);
  $("require-review").addEventListener("change", renderReview);
  $("key-form").addEventListener("submit", saveKey);
  $("key-provider").addEventListener("change", chooseProvider);
  $("key-cancel").addEventListener("click", closeKeyDialog);
  $("key-forget").addEventListener("click", forgetKey);
  $("key-dialog").addEventListener("close", () => {
    $("key-secret").value = "";
    keyError("");
    // Opened from the drawer, the dialog hands focus back to the drawer's own key button.
    ($("drawer").open ? $("drawer-key") : $("key-button")).focus();
  });
  window.addEventListener("storage", (event) => {
    if (event.key === null || event.key.startsWith(BYOK)) {
      if (state.drawer) resetConversation();
      renderChip();
    }
  });
}

// One request at a time: whoever asks while one is under way waits for that one.
function loadConfig() {
  if (!state.configRequest) {
    state.configFailed = false;
    $("submit").disabled = true;
    renderChip();
    // A stalled request must not keep the user from opening the dialog to forget a key.
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 10_000);
    state.configRequest = api("/api/config", { signal: controller.signal })
      .then((config) => {
        if (!config || typeof config.server_keyed !== "boolean" ||
            typeof config.require_review !== "boolean" ||
            typeof config.review_available !== "boolean" || !Array.isArray(config.providers) ||
            !config.providers.every(p => typeof p?.name === "string" && p.name) ||
            (config.server_llm === null ? config.server_keyed :
              !config.providers.some(p => p.name === config.server_llm))) {
          throw new Error("Incomplete review settings");
        }
        state.config = config;
      })
      .catch(() => {
        state.config = null;
        state.configFailed = true;
      })
      .finally(() => {
        clearTimeout(timer);
        state.configRequest = null;
        renderChip();
        $("submit").disabled = !state.config;
      });
  }
  return state.configRequest;
}

function showError(message) {
  const box = $("form-error");
  box.textContent = message;
  box.hidden = !message;
}

function renderDocumentScope() {
  const name = state.file?.name || "";
  const key = /\.docx$/i.test(name) ? "scope_docx" : /\.xlsx$/i.test(name) ? "scope_xlsx" :
    /\.(?:csv|tsv|md|markdown)$/i.test(name) ? "scope_text" : "";
  const hint = $("document-scope");
  hint.textContent = key ? t(key) : "";
  hint.hidden = !key;
}

function setFile(file) {
  state.file = file;
  renderDocumentScope();
  $("file-chip").hidden = !file;
  $("file-name").textContent = file ? `${file.name} · ${(file.size / 1024).toFixed(0)} KB` : "";
}

function errorText(error) {
  return error.hint ? `${error.message} (${error.hint})` : error.message;
}

function isJson(response) {
  return (response.headers.get("content-type") || "").includes("application/json");
}

async function responseError(response) {
  const body = isJson(response) ? await response.json().catch(() => null) : null;
  return new Error(errorText((body && body.error) || { message: `HTTP ${response.status}`, hint: "" }));
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.method && options.method !== "GET") headers.set("X-Hulansiao", "1");
  const response = await fetch(path, { ...options, headers, credentials: "same-origin" });
  if (!response.ok) throw await responseError(response);
  return isJson(response) ? response.json() : null;
}

async function submit(event) {
  if (event) event.preventDefault();
  showError("");
  const text = $("target").value.trim();
  if (!state.file && !text) {
    showError(t("nothing"));
    return;
  }
  if (!renderReview()) {
    ($("review-key").hidden ? $("review-hint") : $("review-key")).focus();
    return;
  }
  const form = new FormData();
  if ($("require-review").checked) form.append("require_review", "true");
  if ($("official-data").checked) form.append("official_data", "true");
  if ($("pdf-mode").value !== "auto") form.append("pdf_mode", $("pdf-mode").value);
  if (state.file) form.append("file", state.file, state.file.name);
  else form.append("target", text);
  $("submit").disabled = true;
  try {
    const job = await api("/api/audits", { method: "POST", body: form, headers: byokHeaders() });
    if (!state.config?.official_data) $("official-data").checked = false;
    $("pdf-mode").value = "auto";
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
    showError(errorText(data));
    finish();
  });
  source.addEventListener("cancelled", () => {
    source.close();
    add(t("cancelled"));
    finish();
  });
}

function finish() {
  $("submit").disabled = !state.config;
  refreshSession();
  loadSaved(true);
}

async function openReport(job) {
  try {
    const view = await api(job.links.view);
    renderReport(view, job.links);
    $("result").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    showError(error.message);
  }
  $("progress").hidden = true;
  finish();
}

function scoreLabel(report, lang) {
  const band = report.band_label[lang];
  return report.band === "INSUFFICIENT" ? band : `${Math.round(report.score)} · ${band}`;
}

function gauge(score, color) {
  const root = svg("svg", { viewBox: "0 0 120 74", "aria-hidden": "true" });
  const arc = "M10 64 A50 50 0 0 1 110 64";
  root.append(svg("path", { d: arc, fill: "none", stroke: "#cbd5e1", "stroke-width": 12, "stroke-linecap": "round", pathLength: 100 }));
  if (score !== null) {
    root.append(svg("path", { d: arc, fill: "none", stroke: color, "stroke-width": 12, "stroke-linecap": "round", pathLength: 100, "stroke-dasharray": `${score.toFixed(1)} 100` }));
  }
  const value = svg("text", { x: 60, y: 58, "text-anchor": "middle", "font-size": 26, "font-weight": 700, fill: color });
  value.textContent = score === null ? "—" : score.toFixed(0);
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

function evidenceItems(finding) {
  return finding.evidence.map((item) => {
    const li = el("li");
    if (item.quote) li.append(el("q", { text: item.quote }));
    if (item.url) {
      li.append(el("a", { href: item.url, target: "_blank", rel: "noopener noreferrer", class: "where", text: item.where }));
    } else {
      li.append(el("span", { class: "where", text: item.where }));
    }
    if (item.image) li.append(figure(item.image));
    return li;
  });
}

function findingPills(finding) {
  const lang = state.lang === "zh" ? 1 : 0;
  return [pill(finding.severity_label[lang], finding.severity_color), " ", pill(finding.verdict_label[lang], "#334155")];
}

function card(finding, links) {
  const node = el("article", { class: "card", id: `finding-${finding.id}` });
  node.style.setProperty("--sev", finding.severity_color);
  node.append(
    ...findingPills(finding),
    el("h3", { text: finding.title }),
    el("p", { class: "facts", text: `${finding.detector} · ${finding.basis} · confidence ${finding.confidence.toFixed(2)} · ${finding.impact}${finding.tags.length ? " · " + finding.tags.join(", ") : ""}` }),
  );
  const claim = el("div", {}, el("h4", { text: t("claim") }), el("blockquote", { text: finding.claim }));
  for (const where of finding.claim_where) claim.append(el("span", { class: "where", text: where }));
  const list = el("ul", { class: "evidence" }, ...evidenceItems(finding));
  node.append(el("div", { class: "split" }, claim, el("div", {}, el("h4", { text: t("evidence") }), list)));
  node.append(el("p", { text: finding.explanation }));
  if (links.interrogate) {
    const ask = el("button", {
      type: "button", class: "ghost interrogate", "aria-haspopup": "dialog", "aria-controls": "drawer",
      text: t("interrogate"),
    });
    ask.addEventListener("click", () => openDrawer(finding, links.interrogate, ask));
    node.append(el("div", { class: "card-actions" }, ask));
  }
  const details = el("details", {}, el("summary", { text: `${t("raw_trace")} · ${finding.id}` }), el("pre", { text: JSON.stringify(finding.trace, null, 2) }));
  node.append(details);
  return node;
}

function renderReport(view, links) {
  state.shown = { view, links };
  const lang = state.lang === "zh" ? 1 : 0;
  const score = view.band === "INSUFFICIENT" ? null : view.score;
  $("gauge").replaceChildren(gauge(score, view.band_color));
  $("gauge").setAttribute("aria-label", score === null ? view.band_label[lang] : `Hulan Score ${Math.round(score)} / 100`);
  $("result-title").textContent = view.title;
  $("result-meta").textContent = `${view.target} · ${view.engine} · ${view.finished_at.slice(0, 16).replace("T", " ")} UTC · ${t("findings_n")(view.findings.length)}`;
  const review = view.review_status === "DOUBLE_REVIEWED" ?
    ["Two AI reviews completed", "AI 雙審完成"] : ["Preliminary", "初查"];
  $("result-band").textContent = `${review[lang]} · ${view.band_label[0]} · ${view.band_label[1]}`;
  $("result-band").style.color = view.band_color;
  const counts = {};
  for (const finding of view.findings) counts[finding.severity] = (counts[finding.severity] || 0) + 1;
  $("result-counts").replaceChildren(
    ...Object.entries(counts).map(([severity, n]) => {
      const sample = view.findings.find((f) => f.severity === severity);
      return el("li", {}, pill(`${sample.severity_label[lang]} ${n}`, sample.severity_color));
    }),
  );
  $("result-floors").textContent = score === null ? "" : view.floors.map((f) => t("floor")(f.rule, Math.round(f.floor))).join(" · ");
  $("dl-html").href = links.html;
  $("dl-json").href = links.json;
  $("dl-md").href = links.md;
  $("dl-png").href = links.png;
  $("dl-png-portrait").href = `${links.png}?layout=portrait`;
  $("notices").replaceChildren(...view.notices.map((n) => el("p", { class: "notice", text: n })));
  const cards = view.findings.map((finding) => card(finding, links));
  for (const stage of view.stages || []) {
    const page = /^pdf\.ocr\.page\.([1-9]\d*)$/.exec(stage.name)?.[1];
    if (!page || stage.status !== "RAN" || !stage.detail) continue;
    const button = el("button", { type: "button", class: "ocr-review",
      text: lang ? `校對第 ${page} 頁 OCR 摘錄` : `Edit OCR excerpt from page ${page}` });
    button.addEventListener("click", () => {
      const field = $("target");
      const label = lang ? `[OCR 摘錄 第 ${page} 頁]` : `[OCR excerpt page ${page}]`;
      setFile(null);
      $("file").value = "";
      const start = field.value.length;
      field.value += (start ? "\n" : "") + label + "\n" + stage.detail;
      field.focus();
      field.setSelectionRange(field.value.length - stage.detail.length, field.value.length);
    });
    const hint = lang ? "請對照原頁修正。按下查核才會另行審查這段文字。" :
      "Compare with the original page. Submit manually to audit the edited text separately.";
    cards.push(el("div", { class: "notice" }, button, el("p", { text: hint })));
  }
  if (view.inventory?.length) {
    const details = document.createElement("details");
    const toggle = el("input", { type: "checkbox" });
    const list = el("ol");
    function filter() {
      const rows = view.inventory.filter(row => !toggle.checked || ["unresolved", "review", "source_difference"].includes(row.status));
      list.replaceChildren(...rows.map(row => el("li", { text: row.text })));
    }
    toggle.addEventListener("change", filter);
    filter();
    const label = el("label");
    label.append(toggle, lang ? " 僅顯示待查證或複核" : " Only show open statements");
    details.append(el("summary", { text: view.inventory_heading }), label, list);
    cards.push(details);
  }
  if (view.verifications?.length) {
    const details = document.createElement("details");
    details.append(el("summary", { text: t("verified_math") + " (" + view.verifications.length + ")" }));
    for (const item of view.verifications) {
      details.append(el("p", { text: item.evidence.map(e => e.where).join(", ") + " · " + item.claim + " · " + item.explanation }));
    }
    cards.push(details);
  }
  $("cards").replaceChildren(...(cards.length ? cards : [el("p", { class: "notice", text: t("no_findings") })]));
  $("result").hidden = false;
}

// ------------------------------------------------------------ interrogate a finding
// The answer comes from POST {links.interrogate} as Server-Sent Events read through fetch
// (EventSource cannot POST), and is written into the page with textContent only.

function drawerError(message) {
  $("drawer-error").textContent = message;
  $("drawer-error").hidden = !message;
}

function setAsking(on) {
  const focused = document.activeElement;
  $("drawer-ask").disabled = on;
  $("drawer-key").disabled = on;
  $("drawer-reset").disabled = on;
  $("drawer-tools").disabled = on;
  $("drawer-question").readOnly = on;
  $("drawer-stop").disabled = !on;
  $("drawer-answer").setAttribute("aria-busy", on ? "true" : "false");
  if (on && focused === $("drawer-ask")) $("drawer-stop").focus();
  if (!on && focused === $("drawer-stop")) $("drawer-question").focus();
}

function resetConversation() {
  stopAnswer();
  if (state.drawer) state.drawer.continuation = "new";
  $("drawer").classList.remove("in-dialogue");
  $("drawer-turns").replaceChildren();
  $("drawer-history").hidden = true;
  $("drawer-history").open = false;
  $("drawer-reset").hidden = true;
  $("drawer-lookup").hidden = true;
  $("drawer-passages").replaceChildren();
  $("drawer-question").value = "";
  $("drawer-answer").textContent = "";
  $("drawer-status").textContent = "";
  drawerError("");
}

function openDrawer(finding, link, opener) {
  const max = (state.config && state.config.max_question_chars) || 2000;
  state.drawer = { finding, link, opener, controller: null };
  $("drawer-pills").replaceChildren(...findingPills(finding));
  $("drawer-title").textContent = finding.title;
  $("drawer-claim").textContent = finding.claim;
  $("drawer-evidence").replaceChildren(...evidenceItems(finding));
  $("drawer-question").maxLength = max;
  $("drawer-question-hint").textContent = t("question_hint")(max);
  $("drawer-tools").checked = false;
  resetConversation();
  setAsking(false);
  $("drawer").showModal();
  $("drawer-finding").scrollTop = 0;
  $("drawer-question").focus();
}

function closedDrawer() {
  const asking = state.drawer;
  resetConversation();
  state.drawer = null;
  setAsking(false);
  const back = asking && asking.opener;
  if (back && back.isConnected) back.focus();
}

function stopAnswer() {
  if (state.drawer && state.drawer.controller) state.drawer.controller.abort();
}

// Reads `event:`/`data:` blocks until `onEvent` says the answer is over (true) or the stream
// ends; returns whether the answer was over.
async function readEvents(body, onEvent) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return false;
    buffer += decoder.decode(value, { stream: true });
    for (let end = buffer.indexOf("\n\n"); end >= 0; end = buffer.indexOf("\n\n")) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let kind = "message";
      const data = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) kind = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5));
      }
      if (data.length && onEvent(kind, JSON.parse(data.join("\n")))) {
        reader.cancel().catch(() => undefined); // the answer is over; drop whatever follows
        return true;
      }
    }
  }
}

function answerEvent(kind, data, asking, question) {
  if (kind === "evidence") {
    const label = data.tool === "read_anchors" ? t("read_anchors") : t("find_passages");
    $("drawer-tool-label").textContent = data.limited ? label + " · " + t("limited_lookup") : label;
    const passages = data.passages.length ? data.passages : [t("empty_lookup")];
    $("drawer-passages").replaceChildren(...passages.map(text => el("li", { text })));
    $("drawer-lookup").hidden = false;
    $("drawer-lookup").open = true;
    return false;
  }
  if (kind === "token") {
    const box = $("drawer-answer");
    const following = box.scrollHeight - box.scrollTop - box.clientHeight < 24;
    if (box.firstChild) box.firstChild.appendData(data.text);
    else box.append(document.createTextNode(data.text));
    if (following) box.scrollTop = box.scrollHeight;
    return false;
  }
  if (kind === "done") {
    if (data.conversation_id) {
      asking.continuation = data.conversation_id;
      const turns = $("drawer-turns");
      turns.append(el("li", {}, el("strong", { text: question }),
        el("p", { text: $("drawer-answer").textContent })));
      while (turns.childElementCount > 4) turns.firstElementChild.remove();
      $("drawer-history").hidden = false;
      $("drawer-reset").hidden = false;
      $("drawer-question").value = "";
    }
    $("drawer-status").textContent = t("answered")(data.provider, data.model);
    $("drawer-answer").scrollIntoView({ block: "nearest" });
    return true;
  }
  if (kind === "error") {
    $("drawer-status").textContent = "";
    drawerError(errorText(data));
    return true;
  }
  return false;
}

async function askQuestion(event) {
  event.preventDefault();
  const asking = state.drawer;
  if (!asking || asking.controller) return;
  const question = $("drawer-question").value.trim();
  drawerError("");
  if (!question) {
    drawerError(t("question_empty"));
    return;
  }
  if (!state.config) {
    drawerError(t(state.configFailed ? "review_config_failed" : "review_config"));
    return;
  }
  if (!readByok() && !state.config.server_llm) {
    drawerError(t("no_llm"));
    return;
  }
  const controller = new AbortController();
  $("drawer").classList.add("in-dialogue");
  $("drawer-answer").textContent = "";
  $("drawer-lookup").hidden = true;
  $("drawer-history").open = false;
  asking.controller = controller;
  setAsking(true);
  $("drawer-status").textContent = t("answering");
  // Events for a drawer that was closed (or reopened on another finding) end the reading.
  const onEvent = (kind, data) => state.drawer !== asking || controller.signal.aborted
    || answerEvent(kind, data, asking, question);
  try {
    const response = await fetch(asking.link, {
      method: "POST",
      headers: { ...byokHeaders(), "Content-Type": "application/json", "X-Hulansiao": "1" },
      body: JSON.stringify({
        finding_id: asking.finding.id, question, conversation_id: asking.continuation,
        tools: $("drawer-tools").checked,
      }),
      credentials: "same-origin",
      signal: controller.signal,
    });
    if (!response.ok) throw await responseError(response);
    if (!(await readEvents(response.body, onEvent))) throw new Error(t("cut_off"));
  } catch (error) {
    if (state.drawer === asking) {
      const stopped = controller.signal.aborted;
      $("drawer-status").textContent = stopped ? t("stopped") : "";
      // fetch and its reader reject with a TypeError when the connection fails.
      if (!stopped) drawerError(error instanceof TypeError ? t("lost") : error.message);
    }
  } finally {
    asking.controller = null;
    if (state.drawer === asking) setAsking(false);
  }
}

function wireDrawer() {
  $("drawer-form").addEventListener("submit", askQuestion);
  $("drawer-stop").addEventListener("click", stopAnswer);
  $("drawer-reset").addEventListener("click", () => {
    resetConversation();
    $("drawer-question").focus();
  });
  $("drawer-close").addEventListener("click", () => $("drawer").close());
  $("drawer-key").addEventListener("click", openKeyDialog);
  $("drawer").addEventListener("close", closedDrawer);
}

async function refreshSession() {
  try {
    const data = await api("/api/audits");
    const lang = state.lang === "zh" ? 1 : 0;
    const items = data.audits.map((job) => {
      const label = job.score !== undefined
        ? scoreLabel(job, lang)
        : t(job.status) || job.status;
      const li = el("li", {}, el("span", { text: `${job.display} — ${label}` }));
      if (job.status === "done") {
        const button = el("button", { type: "button", class: "ghost", text: t("open") });
        button.addEventListener("click", () => openReport(job));
        li.append(button);
      }
      return li;
    });
    $("session-list").replaceChildren(...items);
    $("session").hidden = items.length === 0;
  } catch (error) {
    $("session").hidden = true;
  }
}

// ------------------------------------------------------------ saved reports (audit history)
// /api/health says whether the history is on, off (--no-history) or unavailable (the store
// did not open); /api/history is asked only when it is on. Pages hold SAVED_PAGE reports,
// newest first; one more is asked for to know whether there are more.

const SAVED_PAGE = 20;
const SAVED_MODES = ["on", "off", "unavailable"];

function savedError(message) {
  $("saved-error").textContent = message;
  $("saved-error").hidden = !message;
}

function savedRow(report) {
  const lang = state.lang === "zh" ? 1 : 0;
  const when = report.finished_at.slice(0, 16).replace("T", " ");
  const facts = `${scoreLabel(report, lang)} · ${t("findings_n")(report.finding_count)} · ${when} UTC`;
  const open = el("button", { type: "button", class: "ghost", text: t("open") });
  const remove = el("button", { type: "button", class: "ghost", text: t("delete") });
  const actions = el("span", { class: "row-actions" }, open, remove);
  open.addEventListener("click", () => openSaved(report));
  remove.addEventListener("click", () => confirmDelete(report, actions, remove));
  const text = el("span", { class: "row-text" },
    el("span", { class: "row-name", text: report.display_name }),
    el("span", { class: "muted fine", text: `${report.title} · ${facts}` }));
  return el("li", {}, text, actions);
}

function renderSaved() {
  const saved = state.saved;
  $("saved").hidden = saved.mode === null;
  if (saved.mode === null) return;
  const on = saved.mode === "on";
  $("saved-state").dataset.state = saved.mode;
  $("saved-state").textContent = t(`saved_${saved.mode}`);
  $("saved-note").textContent = on ? "" : t(`saved_${saved.mode}_note`);
  $("saved-note").hidden = on;
  $("saved-search").hidden = !on;
  $("saved-list").replaceChildren(...(on ? saved.reports.map(savedRow) : []));
  $("saved-empty").textContent = t(saved.query ? "saved_none_match" : "saved_none");
  $("saved-empty").hidden = !on || !saved.loaded || saved.reports.length > 0;
  $("saved-more").hidden = !on || !saved.more;
}

async function loadSaved(reset) {
  const saved = state.saved;
  if (saved.mode !== "on") return;
  const ticket = ++saved.ticket;
  const params = new URLSearchParams({
    limit: String(SAVED_PAGE + 1),
    offset: String(reset ? 0 : saved.reports.length),
  });
  if (saved.query) params.set("query", saved.query);
  try {
    const data = await api(`/api/history?${params}`);
    if (ticket !== saved.ticket) return; // a newer search or page was asked for meanwhile
    const page = data.reports.slice(0, SAVED_PAGE);
    const known = new Set(reset ? [] : saved.reports.map((report) => report.id));
    saved.reports = [...(reset ? [] : saved.reports), ...page.filter((report) => !known.has(report.id))];
    saved.more = data.reports.length > SAVED_PAGE;
    saved.loaded = true;
    savedError("");
    renderSaved();
  } catch (error) {
    if (ticket === saved.ticket) savedError(error.message);
  }
}

async function loadMore() {
  const before = state.saved.reports.length;
  await loadSaved(false);
  // The button stays focused while there is more; otherwise focus goes to the first new row.
  const first = $("saved-list").children[before];
  if (!state.saved.more && first) first.querySelector("button").focus();
}

async function openSaved(report) {
  savedError("");
  try {
    const view = await api(report.links.view);
    renderReport(view, report.links);
    $("result").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    savedError(error.message);
  }
}

function confirmDelete(report, actions, remove) {
  const yes = el("button", { type: "button", class: "primary", text: t("delete") });
  const keep = el("button", { type: "button", class: "ghost", text: t("keep") });
  // A labelled group, so a screen reader names the question when focus lands on Keep.
  const ask = el(
    "span", { class: "row-actions confirm", role: "group", "aria-label": t("delete_confirm") },
    el("span", { text: t("delete_confirm") }), yes, keep,
  );
  keep.addEventListener("click", () => {
    ask.replaceWith(actions);
    remove.focus();
  });
  yes.addEventListener("click", () => deleteSaved(report, ask));
  actions.replaceWith(ask);
  keep.focus();
}

async function deleteSaved(report, ask) {
  const buttons = [...ask.querySelectorAll("button")];
  for (const button of buttons) button.disabled = true;
  try {
    await api(report.links.self, { method: "DELETE" });
  } catch (error) {
    savedError(error.message);
    for (const button of buttons) button.disabled = false;
    return;
  }
  const saved = state.saved;
  const index = saved.reports.findIndex((item) => item.id === report.id);
  saved.reports = saved.reports.filter((item) => item.id !== report.id);
  if (state.shown && state.shown.links.self === report.links.self) {
    state.shown = null; // its downloads would point at the deleted report
    $("result").hidden = true;
  }
  savedError("");
  renderSaved();
  $("saved-status").textContent = t("deleted")(report.display_name);
  const rows = $("saved-list").children;
  const next = rows[Math.min(index, rows.length - 1)];
  (next ? next.querySelector("button") : $("saved-query")).focus();
}

// Typing searches once the query changes; Enter searches again even when it has not.
function searchSaved(again) {
  const saved = state.saved;
  clearTimeout(saved.timer);
  const query = $("saved-query").value.trim();
  if (query === saved.query && again !== true) return;
  saved.query = query;
  $("saved-status").textContent = "";
  loadSaved(true);
}

async function loadHealth() {
  try {
    const health = await api("/api/health");
    state.saved.mode = SAVED_MODES.includes(health.history) ? health.history : null;
  } catch (error) {
    state.saved.mode = null; // the server is not answering: the panel stays hidden
  }
  renderSaved();
  await loadSaved(true);
}

function wireSaved() {
  $("saved-query").addEventListener("input", () => {
    clearTimeout(state.saved.timer);
    state.saved.timer = setTimeout(searchSaved, 250);
  });
  $("saved-search").addEventListener("submit", (event) => {
    event.preventDefault();
    searchSaved(true);
  });
  $("saved-more").addEventListener("click", loadMore);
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
  wireKeyDialog();
  wireDrawer();
  wireSaved();
  const settings = loadConfig();
  loadHealth();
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
    if (state.shown) renderReport(state.shown.view, state.shown.links);
    refreshSession();
    renderSaved();
  });
  refreshSession();
  const fromPath = targetFromPath();
  if (fromPath) {
    $("target").value = fromPath;
    history.replaceState(null, "", "/");
    // A link must never silently spend a key or share excerpts with a provider.
    settings.then(() => {
      if (state.config && !state.config.server_llm && !readByok() &&
          !state.file && $("target").value === fromPath) submit();
    });
  }
}

init();
