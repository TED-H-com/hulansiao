(function () {
  "use strict";

  const STORAGE_KEY = "hulansiao-site-lang";
  const MB = 1024 * 1024;

  const I18N = {
    en: {
      "meta.title": "唬爛洨 hulansiao — Open-source bullshit, hype & forensics auditor",
      "meta.description": "Open-source universal bullshit, hype & forensics auditor for pitch decks, guru posts, repositories, papers and news articles.",
      "skip": "Skip to content",
      "nav.aria": "Primary navigation",
      "nav.how": "How it works",
      "nav.demos": "Demos",
      "nav.try": "Try it",
      "nav.install": "Install",
      "header.langToggle": "中文",
      "header.langAria": "Switch language to Traditional Chinese",

      "hero.tagline": "The open-source universal bullshit, hype & forensics auditor.",
      "hero.body": "Drop in a pitch deck, a guru post, a repository, a paper or a news article. It finds exaggerated, cherry-picked or fabricated claims and attaches proof a reader can open.",
      "hero.ctaTry": "Try it in your browser",
      "hero.ctaInstall": "Install",

      "catches.title": "What it catches",
      "catches.lead": "Concrete detectors across five target types, grounded in the underlying file structure and public records.",
      "catches.deck.meta": "PPTX / PDF",
      "catches.deck.title": "Pitch decks",
      "catches.deck.1": "Skipped page numbers and growth rates that disagree with the printed amounts. English reports can give both quarterly and annual baselines.",
      "catches.deck.2": "In PPTX files, hidden slides, speaker notes that contradict the slide, cropped images and charts that disagree with embedded workbooks.",
      "catches.deck.3": "Related metrics on one slide measured over different time windows (Mar–Aug vs Jan–Sep vs Jan–Nov), or total growth from new stores while same-store sales fell.",
      "catches.deck.4": "A monthly revenue target far above the cited store’s results (for example 3.2×), even when the figures appear on different slides.",

      "catches.guru.meta": "text, screenshots, short videos",
      "catches.guru.title": "Guru posts",
      "catches.guru.1": "AI-tool claims checked against a dated registry (a tool its vendor had made read-only or shut down by the post's date cannot be \"running your company\").",
      "catches.guru.2": "Conflicting revenue figures and incorrect growth rates in a post. Demo labels and mock data on screenshots.",
      "catches.guru.3": "Org charts that give departments or job titles to AI products and link no work those products produced.",
      "catches.guru.4": "Zero-artifact \"100% zero-human\" claims with no repo, commit or trace.",

      "catches.repo.meta": "git / source tree",
      "catches.repo.title": "Repositories",
      "catches.repo.1": "README claims that have no code behind them.",
      "catches.repo.2a": "Stub functions (",
      "catches.repo.2b": ") in place of real logic.",
      "catches.repo.3": "Hard-coded sample data and sleep timers in place of the work the README describes.",
      "catches.repo.4": "Tests that mock the unit under test, and CI that passes even when the tests fail.",
      "catches.repo.label": "Result label:",

      "catches.paper.meta": "PDF, DOI, arXiv",
      "catches.paper.title": "Papers",
      "catches.paper.1": "References that do not exist, checked against OpenAlex, Crossref, Semantic Scholar and arXiv.",
      "catches.paper.2": "Real papers cited for a conclusion they do not support.",
      "catches.paper.3": "Superiority or significance claims (\"state-of-the-art\", \"significantly\") with no baseline, variance or statistical test reported in the paper.",

      "catches.news.meta": "URL / saved .html page",
      "catches.news.title": "News articles",
      "catches.news.1": "Headline vs body mismatches.",
      "catches.news.2": "Claims checked against fact-check sources (Cofacts and other fact-check services).",
      "catches.news.3": "Source ratings from a dataset the user supplies.",

      "how.title": "How it works",
      "how.lead": "Local checks come first. Two completed, authenticated AI passes are required for double review.",
      "how.flowAria": "Audit pipeline",
      "how.step1": "Universal drop (URL, file, screenshot, text)",
      "how.step2": "Target router",
      "how.step3": "Deterministic forensics: 5 engines",
      "how.step4": "AI review and independent challenge with the same provider",
      "how.step5": "Evidence-grounded report: HTML, JSON, Markdown, PNG share card",
      "how.p1.title": "Evidence or it did not happen",
      "how.p1.bodyA": "Every finding carries an anchor you can open: slide + XML path, ",
      "how.p1.bodyB": ", image region, text span, URL, registry entry or workbook cell.",
      "how.p2.title": "Deterministic first",
      "how.p2.body": "Parsers and rules run before any language model. LLM findings are marked probabilistic, must quote the audited text verbatim, have capped confidence and can never raise the score floor on their own.",
      "how.p3.title": "Neutral wording",
      "how.p3.body": "Findings say what the evidence shows (\"not corroborated as of 2026-12-30\") and flag items for human review; no insults, no guessing at intent.",

      "score.title": "The Hulan Score",
      "score.lead": "Higher scores indicate stronger concerns among the checks performed. A zero cannot certify a document.",
      "score.weightsTitle": "Impact weights",
      "score.wThesis": "Core thesis",
      "score.wMetric": "Quantitative metric",
      "score.wSupport": "Supporting detail",
      "score.wTrivia": "Background trivia",
      "score.weightsNote": "Nine true trivia lines cannot dilute one core fabrication.",
      "score.vetoTitle": "Veto floors",
      "score.veto70": "A confirmed fabrication or anachronism sets the score to at least 70.",
      "score.veto65": "A confirmed critical omission plus a slide-vs-notes contradiction in a financial deck sets it to at least 65.",
      "score.bandsAria": "Hulan Score bands",
      "band.SOLID": "Solid",
      "band.MOSTLY_SOLID": "Mostly solid",
      "band.MIXED": "Mixed",
      "band.HYPE": "Hype",
      "band.PURE_HULANSIAO": "Pure hulansiao",
      "band.INSUFFICIENT": "Insufficient evidence",
      "score.insufficientDesc": "Shown when the findings carry too little weight to give a score, for example when nothing in a deck was flagged.",

      "sev.CRITICAL": "Critical",
      "sev.HIGH": "High",
      "sev.MEDIUM": "Medium",
      "sev.LOW": "Low",
      "sev.INFO": "Info",

      "demos.title": "Demos",
      "demos.lead": "Demo inputs are fictional test fixtures from the repository: invented people, companies and amounts (real AI products and one real paper are named only so the checks have something to compare against). Each one is audited offline, without an LLM, when the site is built.",
      "demos.empty": "The demo reports are generated when the site is built.",
      "demos.openReport": "Open the full report",
      "demos.openJson": "JSON",
      "demos.openMarkdown": "Markdown",
      "demos.versionLabel": "Version",
      "demos.auditedLabel": "Audited as of",
      "findings.one": "1 finding",
      "findings.other": "{n} findings",

      "try.title": "Try it in your browser",
      "try.lead": "Files and pasted text stay in this tab. Check the recognized text before auditing an image. For scanned PDFs or paper citations, use the local app.",
      "audit.onlyOpen": "Only show open statements",
      "audit.claims": "Candidate statements · {n} · Readable pages {read}/{total} · Select a passage to look it up",
      "audit.claimsText": "Candidate statements · {n} · Select a passage to look it up",
      "audit.truncated": "List truncated",
      "audit.unresolved": "Unresolved",
      "audit.arithmetic_match": "Arithmetic matches",
      "audit.citation_match": "Reference label matches",
      "audit.value_match": "Values agree",
      "audit.review": "Review",
      "audit.discrepancy": "Discrepancy",
      "audit.local": "Preliminary · local rules",
      "audit.verified": "Internal checks matched · {n}. Source data remains unverified.",
      "audit.title": "Demo · Two AI reviews of one excerpt",
      "audit.note": "Only the excerpt you send goes to the Demo service and Gemini Flash-Lite. Remove sensitive data. The local file, score and downloads stay unchanged.",
      "audit.label": "Excerpt to send (4–1,000 characters)",
      "audit.quota": "Check availability",
      "audit.send": "Send excerpt for two reviews",
      "audit.reset": "Cancel and clear",
      "audit.off": "AI Demo unavailable. Local checks and manual lookups are available.",
      "audit.idle": "Select a suggested passage or paste an excerpt. Nothing has been sent.",
      "audit.wait": "Contacting the Demo service…",
      "audit.quotaError": "Could not refresh availability. Try again later.",
      "audit.previous": "Last review",
      "audit.error": "Review incomplete. Check availability and try again later.",
      "audit.limit": "Busy or daily allowance reached. Check availability before retrying.",
      "audit.mock": "Simulation only · no live AI review.",
      "audit.live": "Demo · {model}.",
      "audit.remaining": "{n} left. Resets at {time}.",
      "audit.done": "Two passes agreed on {n} items for review and differed on {d}. This does not establish truth.",
      "audit.long": "Maximum 1,000 characters. Shorten the excerpt before sending.",
      "audit.CHERRY_PICKED": "Check the baseline and sample",
      "audit.UNVERIFIED_BOAST": "Check the original source",
      "audit.INTERNAL_CONTRADICTION": "Compare the scope and period",
      "check.title": "Look up a claim",
      "check.scope": "Local checks run · {ran}　Skipped · {skipped}　External sources are separate.",
      "check.suggested": "Select a passage to fill in keywords. These are review suggestions and do not affect the score.",
      "check.none": "No suitable passages were selected. You can enter keywords from the report below.",
      "check.page": "Page {n}",
      "check.slide": "Slide {n}",
      "check.label": "Keywords to send",
      "check.placeholder": "Enter a subject or a short phrase",
      "check.privacy": "Review the text first. Clicking a search sends only the keywords above to that site. Open vTaiwan and paste text yourself. Searches do not change the local score or downloads.",
      "check.tfc": "Search TFC",
      "check.google": "Google Fact Check Explorer ↗",
      "check.cofacts": "Cofacts search ↗",
      "check.vtaiwan": "Open vTaiwan ↗",
      "check.idle": "No TFC search yet.",
      "check.wait": "Searching TFC…",
      "check.failed": "TFC search was unavailable. Try again or use the site search.",
      "check.empty": "TFC returned no reports for these terms. Try fewer keywords. A missing match does not confirm a claim.",
      "check.results": "Related TFC reports · {n}. Compare the original claim, date and context before applying any rating.",
      "check.fallback": "Search on the TFC website ↗",
      "try.size": "The first check downloads about {mb} MB (the Python runtime, its packages and hulansiao), so it takes a moment; later checks in this tab reuse them.",
      "try.dropTitle": "Drop a file here or click to choose",
      "try.dropHint": "PPTX · PDF · DOCX · XLSX",
      "try.textLimit": "up to 1 MiB",
      "try.imageLimit": "up to 15 MiB",
      "try.textLabel": "Paste text or a screenshot",
      "try.placeholder": "Paste a post, report excerpt or image",
      "try.submit": "Check text locally",
      "try.confirm": "Confirm and check text",
      "try.clear": "Clear",
      "try.cancel": "Cancel",
      "try.err.worker_timeout": "The check timed out. Try a shorter excerpt or smaller file.",
      "try.preview": "Image for comparison",
      "try.ocrGuide": "Compare the text with the image. Correct numbers and units before checking.",
      "try.stage.ocr": "Recognizing Chinese and English in this tab…",
      "try.ocrReady": "Text ready for your review.",
      "try.err.legacy_office": "Save older PPT, DOC or XLS files as PPTX, DOCX, XLSX or a searchable PDF first.",
      "try.err.text_limit": "Text exceeds 1 MiB. Check a shorter excerpt.",
      "try.err.ocr_invalid": "Cannot read this image. Choose a still JPG, PNG or WebP.",
      "try.err.ocr_limit": "Choose an image up to 15 MiB and 16 megapixels, with neither side over 8192 pixels.",
      "try.err.ocr_failed": "Text recognition failed. Reload the page or paste the text.",
      "try.err.ocr_timeout": "Recognition timed out. Crop the image and try again.",
      "check.offset": "Text · character {n}",
      "try.limit": "up to {mb} MiB",
      "try.unavailable": "The in-browser checker is not available here. Use the command line instead.",
      "try.stage.file": "Reading the file…",
      "try.stage.runtime": "Loading the Python runtime…",
      "try.stage.packages": "Loading Python packages…",
      "try.stage.install": "Installing hulansiao…",
      "try.stage.read": "Reading the document…",
      "try.stage.facts": "Extracting figures…",
      "try.stage.checks": "Running local checks…",
      "try.stage.render": "Writing the reports…",
      "try.done": "Check complete.",
      "try.err.unsupported_target": "Choose a supported document, text file or image, or paste the text.",
      "try.err.too_large": "This file is larger than {mb} MB, the limit of the in-browser checker. Use the command line instead.",
      "try.err.unavailable": "The in-browser checker is not available here. Use the command line instead.",
      "try.err.runtime": "The Python runtime could not be loaded in this browser. Reload the page to try again, or use the command line.",
      "try.err.no_readable_text": "No readable text found. Paste the text or choose a clearer image or a file with selectable text.",
      "try.err.input_error": "The file could not be read. Check its format and encoding.",
      "try.err.limit_exceeded": "The input exceeds a safety limit for size, parts or compression.",
      "try.err.unsafe_input": "The checker cannot safely open part of this file.",
      "try.err.internal": "The checker stopped with an internal error. Reload the page to try again, or use the command line.",
      "try.err.detail": "Details: {detail}",
      "try.coverage": "Coverage and limitations",
      "try.findingsTitle": "Findings",
      "try.noFindings": "The local rules found no reportable discrepancy. Claims in this document still need independent verification. Start with a statement below.",
      "try.downloadLabel": "Download the report:",
      "try.downloadHtml": "HTML",
      "try.downloadJson": "JSON",
      "try.downloadMd": "Markdown",
      "try.another": "Check another file",
      "try.iframeTitle": "Audit report preview",

      "install.title": "Install",
      "install.lead": "Try an audit, install the local app or connect an agent.",
      "install.release": "Downloads and release notes",
      "install.copy": "Copy",
      "install.copied": "Copied",
      "install.uvxTitle": "One-off run with uv",
      "install.shTitle": "Install the command (Linux/macOS, needs uv)",
      "install.uvToolTitle": "Install the command (any OS with uv)",
      "install.webTitle": "Local web app",
      "install.webPre": "Then open ",
      "install.webPost": " in your browser.",
      "install.dockerTitle": "Docker",
      "install.dockerBuildLabel": "Build image",
      "install.dockerRunLabel": "Run container",
      "install.mcpTitle": "MCP server for agents",
      "install.skillTitle": "Agent Skill",
      "install.skillPre": "Copy ",
      "install.skillMid": " into ",
      "install.skillOr": " or ",
      "install.skillPost": ".",
      "install.validation": "On a fresh synthetic set, the checker caught 1 of 10 errors before tuning and 10 of 10 afterwards. See both test sets and their limits.",
      "install.setup": "Demo setup and local quota management",
      "install.keysTitle": "Local checks work offline. AI double review needs a key.",
      "install.keysPre": "Use --require-review with a keyed provider to withhold incomplete reports. For the web app or MCP, set HULANSIAO_REQUIRE_REVIEW=1. Read provider keys from the environment or ",
      "install.keysPost": ". Only the provider you select receives the key.",

      "perf.title": "Performance",
      "perf.colLabel": "Benchmark",
      "perf.colRuns": "Runs",
      "perf.colMedian": "Median",
      "perf.colRange": "Min–Max",
      "perf.measuredLabel": "Measured",
      "perf.envLabel": "Environment",

      "footer.license": "MIT License",
      "footer.fictional": "All demo inputs are fictional: invented people, companies and amounts; real AI products and one real paper are named only so the checks have something to compare against.",
      "footer.disclaimer": "Findings are evidence for human review, not verdicts about people."
    },

    "zh-TW": {
      "meta.title": "唬爛洨 hulansiao — 開源的萬用唬爛、炒作與鑑識稽核工具",
      "meta.description": "開源的萬用唬爛、炒作與鑑識稽核工具，支援募資簡報、大師貼文、程式碼儲存庫、學術論文與新聞報導。",
      "skip": "跳至主要內容",
      "nav.aria": "主要導覽",
      "nav.how": "運作方式",
      "nav.demos": "範例報告",
      "nav.try": "線上試用",
      "nav.install": "安裝",
      "header.langToggle": "English",
      "header.langAria": "切換語言為英文",

      "hero.tagline": "開源的萬用唬爛、炒作與鑑識稽核工具",
      "hero.body": "丟入一份簡報、大師貼文、程式碼儲存庫、學術論文或新聞報導，工具會揪出誇大、挑櫻桃或捏造的宣稱，並附上讀者可直接開啟查驗的證據。",
      "hero.ctaTry": "在瀏覽器中試用",
      "hero.ctaInstall": "安裝工具",

      "catches.title": "能抓出哪些問題",
      "catches.lead": "針對五類常見目標，直接深入底層檔案結構與公開紀錄進行具體檢驗。",
      "catches.deck.meta": "PPTX / PDF",
      "catches.deck.title": "募資簡報",
      "catches.deck.1": "頁碼跳號，或增減幅和列出的金額不符。英文財報可分別重算季增率與年增率。",
      "catches.deck.2": "PPTX 檔案另可檢查隱藏投影片、與投影片內容矛盾的講者備忘稿、遭裁切的圖片，以及數字與內嵌試算表不符的圖表。",
      "catches.deck.3": "同一張投影片上的相關指標各自挑選不同時間區間（3–8 月 vs 1–9 月 vs 1–11 月），或是總營收靠新展店撐起、既有同店營收卻下滑。",
      "catches.deck.4": "單店月營收目標遠高於參考門市實績（例如 3.2 倍），即使兩個數字分別出現在不同頁。",

      "catches.guru.meta": "文字、截圖、短影音",
      "catches.guru.title": "大師貼文",
      "catches.guru.1": "將 AI 工具宣稱比對附日期的功能登錄檔（貼文發布時已被官方改為唯讀或關閉的產品，不可能「正在自動營運你的公司」）。",
      "catches.guru.2": "貼文中的營收歧異與增減幅錯誤，以及截圖裡的「Demo」或「示意」標示。",
      "catches.guru.3": "把部門或職稱配給各家 AI 產品、卻沒有附上任何實際產出的組織架構圖。",
      "catches.guru.4": "號稱「100% 零人工」，卻提不出任何儲存庫、commit 或執行軌跡的零產物宣稱。",

      "catches.repo.meta": "git / 原始碼目錄",
      "catches.repo.title": "程式碼儲存庫",
      "catches.repo.1": "README 裡沒有對應程式碼的功能宣稱。",
      "catches.repo.2a": "空殼函式（",
      "catches.repo.2b": "），並未實作實際邏輯。",
      "catches.repo.3": "寫死的樣本資料，以及用 sleep 計時器代替 README 所描述的運算。",
      "catches.repo.4": "在測試裡把受測單元本身 mock 掉，以及測試失敗也照樣通過的 CI。",
      "catches.repo.label": "判定標籤：",

      "catches.paper.meta": "PDF、DOI、arXiv",
      "catches.paper.title": "學術論文",
      "catches.paper.1": "交叉比對 OpenAlex、Crossref、Semantic Scholar 與 arXiv，揪出根本不存在的幽靈文獻。",
      "catches.paper.2": "引用真實存在的論文，但該文獻根本不支持文中宣稱的結論。",
      "catches.paper.3": "宣稱「最先進」或「顯著」，論文中卻沒有基準比較、變異數或統計檢定。",

      "catches.news.meta": "網址 / 已儲存的 .html 網頁",
      "catches.news.title": "新聞報導",
      "catches.news.1": "標題與內文不符（標題誇大或內文直接否定標題）。",
      "catches.news.2": "將報導宣稱比對事實查核資料來源（Cofacts 真的假的及其他查核服務）。",
      "catches.news.3": "依據使用者自備的資料集標註來源評級。",

      "how.title": "運作方式",
      "how.lead": "先做檔內初查。要取得雙審完成標記，必須使用金鑰並完成兩輪 AI 審查。",
      "how.flowAria": "稽核流程",
      "how.step1": "萬用輸入（網址、檔案、截圖、文字）",
      "how.step2": "目標路由器",
      "how.step3": "確定性鑑識：5 大引擎",
      "how.step4": "同一供應商審查兩次，第二輪獨立找反證",
      "how.step5": "附證據錨點的報告：HTML、JSON、Markdown、PNG 分享卡",
      "how.p1.title": "沒證據就不算數",
      "how.p1.bodyA": "每項發現都附帶可開啟查驗的證據錨點：投影片與 XML 路徑、",
      "how.p1.bodyB": "、影像區域、文字區段、網址、登錄檔條目或試算表儲存格。",
      "how.p2.title": "確定性檢驗優先",
      "how.p2.body": "剖析器與規則引擎一律先於語言模型執行。LLM 的發現會標示為機率性推論、必須逐字引述受稽核原文、設有信心上限，且永遠無法單獨拉高分數下限。",
      "how.p3.title": "措辭中立客觀",
      "how.p3.body": "報告只陳述證據顯示的結果（例如「截至 2026-12-30 查無佐證」），並標記項目供人工複核；不謾罵，也不臆測動機。",

      "score.title": "唬爛指數（Hulan Score）",
      "score.lead": "分數越高，已查項目中的疑點越多或越嚴重。零分仍無法保證整份文件正確。",
      "score.weightsTitle": "影響權重",
      "score.wThesis": "核心論點",
      "score.wMetric": "量化指標",
      "score.wSupport": "佐證細節",
      "score.wTrivia": "背景瑣事",
      "score.weightsNote": "九句真實的背景瑣事，也無法稀釋一項核心捏造。",
      "score.vetoTitle": "下限門檻（Veto floors）",
      "score.veto70": "確認存在捏造內容或時代錯置時，分數至少為 70。",
      "score.veto65": "財務簡報中若同時確認有重大遺漏與「投影片對講者備忘稿矛盾」，分數至少為 65。",
      "score.bandsAria": "唬爛指數區間",
      "band.SOLID": "紮實",
      "band.MOSTLY_SOLID": "大致可信",
      "band.MIXED": "虛實參半",
      "band.HYPE": "過度炒作",
      "band.PURE_HULANSIAO": "純唬爛",
      "band.INSUFFICIENT": "證據不足",
      "score.insufficientDesc": "當發現的加權總和太低、不足以評分時顯示，例如簡報中沒有任何項目被標記。",

      "sev.CRITICAL": "致命",
      "sev.HIGH": "嚴重",
      "sev.MEDIUM": "中等",
      "sev.LOW": "輕微",
      "sev.INFO": "資訊",

      "demos.title": "範例報告",
      "demos.lead": "範例輸入皆為儲存庫中的虛構測試資料：人物、公司與金額皆為虛構（真實的 AI 產品與一篇真實論文僅為了讓檢驗有比對對象而出現）。每一份都在建置網站時離線稽核，不使用 LLM。",
      "demos.empty": "範例報告會在建置網站時自動產生。",
      "demos.openReport": "開啟完整報告",
      "demos.openJson": "JSON",
      "demos.openMarkdown": "Markdown",
      "demos.versionLabel": "版本",
      "demos.auditedLabel": "稽核基準日",
      "findings.one": "1 項發現",
      "findings.other": "{n} 項發現",

      "try.title": "在瀏覽器中試用",
      "try.lead": "檔案與貼上的文字都在本分頁處理。圖片會先辨識文字，等你核對後再查。掃描版 PDF 和論文引文請用本機版。",
      "audit.onlyOpen": "只看待複核或查證的原句",
      "audit.claims": "查核清單 {n} 項 · 可讀頁數 {read}/{total} · 點選原句帶入查證",
      "audit.claimsText": "查核清單 {n} 項 · 點選原句帶入查證",
      "audit.truncated": "清單已截斷",
      "audit.unresolved": "待查證",
      "audit.arithmetic_match": "算式相符",
      "audit.citation_match": "引註編號相符",
      "audit.value_match": "跨頁數值相符",
      "audit.review": "待複核",
      "audit.discrepancy": "有差異",
      "audit.local": "初查 · 僅檔內規則",
      "audit.verified": "檔內比對吻合 {n} 項，原始資料仍待查證。",
      "audit.title": "Demo · AI 摘錄雙審",
      "audit.note": "只有按下送出才會把下方摘錄交給 Demo 服務與 Gemini Flash-Lite 輕量模型。請先移除敏感資料。原檔不會上傳，檔內評分與下載報告不變。",
      "audit.label": "即將送出的摘錄（4 至 1,000 字）",
      "audit.quota": "查看可用額度",
      "audit.send": "送出摘錄進行雙審",
      "audit.reset": "取消並清除",
      "audit.off": "AI Demo 未啟用。仍可使用檔內初查和手動搜尋。",
      "audit.idle": "可選取上方原句或貼上摘錄。目前尚未傳送。",
      "audit.wait": "正在連線至 Demo 服務…",
      "audit.quotaError": "暫時無法更新可用額度，請稍後再試。",
      "audit.previous": "上次雙審",
      "audit.error": "雙審未完成。請檢查額度或稍後再試。",
      "audit.limit": "服務忙碌或已達每日上限。請先查看可用額度。",
      "audit.mock": "模擬模式，未使用真實 AI。",
      "audit.live": "輕量模型 Demo · {model}。",
      "audit.remaining": "剩餘 {n} 次，於 {time} 重置。",
      "audit.done": "兩輪一致建議複核 {n} 項，意見不同 {d} 項。尚未證實內容真偽。",
      "audit.long": "摘錄超過 1,000 字，請縮短後再送出。",
      "audit.CHERRY_PICKED": "請核對基準與樣本",
      "audit.UNVERIFIED_BOAST": "請核對原始資料",
      "audit.INTERNAL_CONTRADICTION": "請核對口徑與期間",
      "check.title": "查證報告中的說法",
      "check.scope": "檔內檢查已執行 {ran} 項，略過 {skipped} 項。外部資料需另行查詢。",
      "check.suggested": "點選原句可帶入建議關鍵字。這些是待查證的內容，不列入評分。",
      "check.none": "沒有選出適合查證的原句。可以自行輸入報告中的關鍵字。",
      "check.page": "第 {n} 頁",
      "check.slide": "投影片 {n}",
      "check.label": "即將送出的關鍵字",
      "check.placeholder": "輸入對象、事件或短語",
      "check.privacy": "請先移除個資。點選搜尋才會將上方關鍵字送至該站。vTaiwan 由你開啟後自行貼上文字。外部搜尋不會改動檔內評分或下載報告。",
      "check.tfc": "搜尋台灣事實查核中心",
      "check.google": "Google 事實查核探索工具 ↗",
      "check.cofacts": "Cofacts 真的假的 ↗",
      "check.vtaiwan": "開啟 vTaiwan 查核 ↗",
      "check.idle": "尚未查詢台灣事實查核中心。",
      "check.wait": "正在搜尋台灣事實查核中心…",
      "check.failed": "這次無法取得查核結果。請稍後重試，或開啟官網站內搜尋。",
      "check.empty": "這組關鍵字沒有找到 TFC 報告，可以減少關鍵字再試。查無相符資料不代表說法正確。",
      "check.results": "找到 {n} 篇 TFC 相關報告。請核對原始說法、時間與適用範圍。標籤是原報告的判定。",
      "check.fallback": "前往 TFC 官網搜尋 ↗",
      "try.size": "第一次檢驗會下載約 {mb} MB（Python 執行環境、相關套件與 hulansiao），需要一點時間；同一分頁之後的檢驗會直接沿用。",
      "try.dropTitle": "拖放檔案，或點這裡選擇",
      "try.dropHint": "PPTX · PDF · DOCX · XLSX",
      "try.textLimit": "上限 1 MiB",
      "try.imageLimit": "上限 15 MiB",
      "try.textLabel": "貼上文字或截圖",
      "try.placeholder": "貼上貼文、報告段落或圖片",
      "try.submit": "在本機查核文字",
      "try.confirm": "確認文字並查核",
      "try.clear": "清除",
      "try.cancel": "取消",
      "try.err.worker_timeout": "查核逾時，請縮短文字或改用較小的檔案。",
      "try.preview": "核對用原圖",
      "try.ocrGuide": "請對照原圖修正數字、單位與文字。查核只涵蓋你確認的文字。",
      "try.stage.ocr": "正在本分頁辨識繁體中文與英文…",
      "try.ocrReady": "文字辨識完成，請核對。",
      "try.err.legacy_office": "舊版 PPT、DOC、XLS 請先另存為 PPTX、DOCX、XLSX，或可選取文字的 PDF。",
      "try.err.text_limit": "文字超過 1 MiB，請分段查核。",
      "try.err.ocr_invalid": "無法讀取圖片，請選擇靜態 JPG、PNG 或 WebP。",
      "try.err.ocr_limit": "圖片限 15 MiB、1,600 萬畫素以內，長寬各不超過 8,192 像素。",
      "try.err.ocr_failed": "文字辨識失敗，請重新載入或直接貼上文字。",
      "try.err.ocr_timeout": "辨識逾時，請裁切圖片後重試。",
      "check.offset": "文字第 {n} 字",
      "try.limit": "上限 {mb} MiB",
      "try.unavailable": "這裡無法使用瀏覽器內建檢驗器，請改用命令列工具。",
      "try.stage.file": "正在讀取檔案…",
      "try.stage.runtime": "正在載入 Python 執行環境…",
      "try.stage.packages": "正在載入 Python 套件…",
      "try.stage.install": "正在安裝 hulansiao…",
      "try.stage.read": "正在讀取文件…",
      "try.stage.facts": "正在擷取數字…",
      "try.stage.checks": "正在執行本機檢查…",
      "try.stage.render": "正在產生報告…",
      "try.done": "檢驗完成。",
      "try.err.unsupported_target": "請選擇上方列出的文件、文字檔或圖片，也可以直接貼上文字。",
      "try.err.too_large": "檔案超過瀏覽器檢驗器的 {mb} MB 上限，請改用命令列工具。",
      "try.err.unavailable": "這裡無法使用瀏覽器內建檢驗器，請改用命令列工具。",
      "try.err.runtime": "此瀏覽器無法載入 Python 執行環境。請重新整理頁面再試一次，或改用命令列工具。",
      "try.err.no_readable_text": "找不到可讀取的文字。請改用清晰的圖片、可選取文字的文件，或先在本機版進行文字辨識。",
      "try.err.input_error": "無法讀取檔案，請檢查格式及文字編碼。",
      "try.err.limit_exceeded": "內容超出安全上限，請確認大小、內部檔案數量或壓縮比。",
      "try.err.unsafe_input": "為了安全，檢驗器無法開啟這份檔案中的部分內容。",
      "try.err.internal": "檢驗器發生內部錯誤而中止。請重新整理頁面再試一次，或改用命令列工具。",
      "try.err.detail": "詳細訊息：{detail}",
      "try.coverage": "檢驗範圍與限制",
      "try.findingsTitle": "發現",
      "try.noFindings": "檔內規則沒有找到足以列入報告的矛盾，文件中的說法仍待查證。你可以從下方挑選原句或自行輸入關鍵字。",
      "try.downloadLabel": "下載報告：",
      "try.downloadHtml": "HTML",
      "try.downloadJson": "JSON",
      "try.downloadMd": "Markdown",
      "try.another": "檢驗其他檔案",
      "try.iframeTitle": "稽核報告預覽",

      "install.title": "安裝與執行",
      "install.lead": "單次查核、安裝本機網頁版或串接 AI 代理。",
      "install.release": "下載與版本說明",
      "install.copy": "複製",
      "install.copied": "已複製",
      "install.uvxTitle": "使用 uv 單次執行",
      "install.shTitle": "安裝命令列工具（Linux / macOS，需已安裝 uv）",
      "install.uvToolTitle": "安裝命令列工具（任何已安裝 uv 的作業系統）",
      "install.webTitle": "本機網頁應用程式",
      "install.webPre": "接著開啟 ",
      "install.webPost": " 即可使用。",
      "install.dockerTitle": "Docker",
      "install.dockerBuildLabel": "建置映像檔",
      "install.dockerRunLabel": "啟動容器",
      "install.mcpTitle": "AI 代理用 MCP 伺服器",
      "install.skillTitle": "Agent Skill（代理技能）",
      "install.skillPre": "將 ",
      "install.skillMid": " 複製到 ",
      "install.skillOr": " 或 ",
      "install.skillPost": "。",
      "install.validation": "新一組合成報告有 10 個錯誤，初測抓到 1 個，補強後重測抓到 10 個。查看兩組實測與限制。",
      "install.setup": "Demo 設定及本機額度管理",
      "install.keysTitle": "離線可初查，AI 雙審須有金鑰",
      "install.keysPre": "命令列加上 --require-review，未完成雙審就不匯出。本機網頁與 MCP 可設定 HULANSIAO_REQUIRE_REVIEW=1。金鑰由環境變數或 ",
      "install.keysPost": " 讀取，只會交給你選定的供應商。",

      "perf.title": "效能實測",
      "perf.colLabel": "測試項目",
      "perf.colRuns": "執行次數",
      "perf.colMedian": "中位數",
      "perf.colRange": "最小–最大",
      "perf.measuredLabel": "量測日期",
      "perf.envLabel": "測試環境",

      "footer.license": "MIT 授權條款",
      "footer.fictional": "所有範例輸入皆為虛構：包含虛構的人物、公司與金額；真實的 AI 產品與一篇真實論文僅為了讓檢驗有比對對象而出現。",
      "footer.disclaimer": "稽核發現僅為供人工複核的證據，並非對個人的裁決。"
    }
  };

  const BAND_CLASSES = {
    SOLID: "band-solid",
    MOSTLY_SOLID: "band-mostly-solid",
    MIXED: "band-mixed",
    HYPE: "band-hype",
    PURE_HULANSIAO: "band-pure-hulansiao",
    INSUFFICIENT: "band-insufficient"
  };

  const SEVERITY_CLASSES = {
    CRITICAL: "sev-critical",
    HIGH: "sev-high",
    MEDIUM: "sev-medium",
    LOW: "sev-low",
    INFO: "sev-info"
  };

  /* Error codes from try.js (and the engine) that have their own message. */
  const TRY_ERRORS = new Set([
    "unsupported_target",
    "worker_timeout", "legacy_office", "text_limit", "ocr_invalid", "ocr_limit", "ocr_failed", "ocr_timeout",
    "too_large",
    "unavailable",
    "runtime",
    "input_error",
    "no_readable_text",
    "limit_exceeded",
    "unsafe_input"
  ]);

  const DOWNLOADS = [
    { id: "try-download-html", field: "html", type: "text/html;charset=utf-8", suffix: ".html" },
    { id: "try-download-json", field: "json", type: "application/json;charset=utf-8", suffix: ".json" },
    { id: "try-download-md", field: "markdown", type: "text/markdown;charset=utf-8", suffix: ".md" }
  ];

  let currentLang = detectInitialLang();
  let demosData = null;
  let perfData = null;

  const tryState = {
    info: null,
    busy: false,
    runId: 0,
    progress: null,
    statusKey: null,
    error: null,
    result: null,
    blobUrls: []
  };

  function hasKey(table, key) {
    return Object.prototype.hasOwnProperty.call(table, key);
  }

  function validateDictionaries() {
    const languages = Object.keys(I18N);
    for (const lang of languages) {
      for (const other of languages) {
        for (const key of Object.keys(I18N[lang])) {
          if (!hasKey(I18N[other], key)) {
            console.error("[hulansiao i18n] Key missing in " + other + ":", key);
          }
        }
      }
    }
  }

  function normalizeLangTag(raw) {
    return raw === "en" || raw === "zh-TW" ? raw : null;
  }

  function detectInitialLang() {
    const fromQuery = normalizeLangTag(new URLSearchParams(window.location.search).get("lang"));
    if (fromQuery) {
      return fromQuery;
    }
    try {
      const saved = normalizeLangTag(window.localStorage.getItem(STORAGE_KEY));
      if (saved) {
        return saved;
      }
    } catch (_err) {
      // Storage can be disabled; the browser language decides then.
    }
    const navLang = window.navigator && window.navigator.language ? window.navigator.language : "";
    return navLang.toLowerCase().startsWith("zh") ? "zh-TW" : "en";
  }

  /* t("findings.other", {n: 3}) fills {n}; unknown keys are reported and shown as the key. */
  function t(key, vars) {
    const table = I18N[currentLang];
    let text;
    if (hasKey(table, key)) {
      text = table[key];
    } else {
      console.error("[hulansiao i18n] Unknown key:", key);
      text = key;
    }
    if (vars) {
      text = text.replace(/\{(\w+)\}/g, function (match, name) {
        return hasKey(vars, name) ? String(vars[name]) : match;
      });
    }
    return text;
  }

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [name, value] of Object.entries(attrs)) {
        if (value === null || value === undefined || value === false) {
          continue;
        }
        if (name === "className") {
          node.className = String(value);
        } else if (value === true) {
          node.setAttribute(name, "");
        } else {
          node.setAttribute(name, String(value));
        }
      }
    }
    const list = Array.isArray(children) ? children : [children];
    for (const child of list) {
      if (child === null || child === undefined) {
        continue;
      }
      node.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function byId(id) {
    return document.getElementById(id);
  }

  function pickLocalized(value) {
    if (typeof value === "string") {
      return value;
    }
    if (value && typeof value === "object") {
      for (const lang of [currentLang, "en", "zh-TW"]) {
        if (typeof value[lang] === "string" && value[lang]) {
          return value[lang];
        }
      }
    }
    return "";
  }

  /* Only same-site relative paths from the generated JSON become links or images. */
  function safeRelativeUrl(raw) {
    if (typeof raw !== "string") {
      return null;
    }
    const trimmed = raw.trim();
    if (!trimmed || /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(trimmed) || trimmed.startsWith("/") || trimmed.startsWith("\\")) {
      return null;
    }
    return trimmed;
  }

  function normalizeBand(rawBand) {
    const upper = String(rawBand || "")
      .trim()
      .toUpperCase()
      .replace(/[\s-]+/g, "_");
    return hasKey(BAND_CLASSES, upper) ? upper : "INSUFFICIENT";
  }

  function formatScoreNumber(score) {
    if (typeof score !== "number" || !Number.isFinite(score)) {
      return "";
    }
    return String(Math.round(score));
  }

  function formatBadgeText(score, rawBand) {
    const band = normalizeBand(rawBand);
    const label = t("band." + band);
    if (band === "INSUFFICIENT") {
      return label;
    }
    const number = formatScoreNumber(score);
    return number ? number + " · " + label : label;
  }

  function formatFindings(count) {
    const n = Number.isFinite(count) ? Math.max(0, Math.trunc(count)) : 0;
    return n === 1 ? t("findings.one") : t("findings.other", { n: n });
  }

  function formatMs(value) {
    if (typeof value !== "number" || !Number.isFinite(value)) {
      return "—";
    }
    return (Math.round(value * 10) / 10).toFixed(1);
  }

  function formatMb(bytes) {
    const mb = bytes / MB;
    return mb >= 10 ? String(Math.round(mb)) : String(Math.round(mb * 10) / 10);
  }

  function readVars(node) {
    const raw = node.getAttribute("data-i18n-vars");
    if (!raw) {
      return null;
    }
    try {
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : null;
    } catch (_err) {
      console.error("[hulansiao i18n] Bad data-i18n-vars on", node);
      return null;
    }
  }

  function applyTranslations() {
    document.documentElement.lang = currentLang;
    document.title = t("meta.title");
    const metaDesc = document.querySelector('meta[name="description"]');
    if (metaDesc) {
      metaDesc.setAttribute("content", t("meta.description"));
    }
    const langBtn = byId("lang-toggle");
    if (langBtn) {
      langBtn.setAttribute("lang", currentLang === "en" ? "zh-TW" : "en");
    }

    for (const node of document.querySelectorAll("[data-i18n]")) {
      if (node.classList.contains("copy-btn") && node.dataset.copied === "true") {
        node.textContent = t("install.copied");
        continue;
      }
      node.textContent = t(node.getAttribute("data-i18n"), readVars(node));
    }

    for (const node of document.querySelectorAll("[data-i18n-attr]")) {
      for (const pair of node.getAttribute("data-i18n-attr").split(",")) {
        const sep = pair.indexOf(":");
        if (sep > 0) {
          node.setAttribute(pair.slice(0, sep).trim(), t(pair.slice(sep + 1).trim()));
        }
      }
    }

    if (demosData) {
      renderDemos(demosData);
    }
    if (perfData) {
      renderPerformance(perfData);
    }
    renderTryStatus();
    renderTryError();
    renderTryResult();
  }

  function setLanguage(nextLang) {
    currentLang = nextLang === "zh-TW" ? "zh-TW" : "en";
    try {
      window.localStorage.setItem(STORAGE_KEY, currentLang);
    } catch (_err) {
      // The choice still applies to this page view.
    }
    const url = new URL(window.location.href);
    url.searchParams.set("lang", currentLang);
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
    applyTranslations();
  }

  /* Demos */
  function renderDemos(data) {
    const contentWrap = byId("demos-content");
    const emptyNotice = byId("demos-empty");
    const metaEl = byId("demos-meta");
    const gridEl = byId("demos-grid");

    const metaParts = [];
    if (typeof data.version === "string" && data.version.trim()) {
      metaParts.push(t("demos.versionLabel") + " " + data.version.trim());
    }
    if (typeof data.generated_at === "string" && data.generated_at.trim()) {
      metaParts.push(t("demos.auditedLabel") + " " + data.generated_at.trim());
    }
    metaEl.textContent = metaParts.join(" · ");
    metaEl.hidden = metaParts.length === 0;

    const cards = [];
    for (const item of data.reports) {
      if (!item || typeof item !== "object") {
        continue;
      }
      const titleText = pickLocalized(item.title) || String(item.id || "");
      const summaryText = pickLocalized(item.summary);
      const children = [];

      const cardUrl = safeRelativeUrl(item.card);
      if (cardUrl) {
        const img = el("img", {
          className: "demo-card-img",
          src: cardUrl,
          alt: titleText,
          width: 1200,
          height: 630,
          loading: "lazy",
          decoding: "async"
        });
        const imgWrap = el("div", { className: "demo-card-img-wrap" }, img);
        img.addEventListener("error", function () {
          imgWrap.hidden = true;
        });
        children.push(imgWrap);
      }

      const badge = el(
        "span",
        { className: "score-badge " + BAND_CLASSES[normalizeBand(item.band)] },
        formatBadgeText(item.score, item.band)
      );
      const count = typeof item.findings === "number" ? item.findings : 0;
      children.push(el("div", { className: "demo-card-top" }, [badge, el("span", { className: "demo-findings" }, formatFindings(count))]));
      children.push(el("h3", { className: "demo-title" }, titleText));
      if (summaryText) {
        children.push(el("p", { className: "demo-summary" }, summaryText));
      }

      const links = [];
      const targets = [
        [item.report, "demos.openReport"],
        [item.json, "demos.openJson"],
        [item.markdown, "demos.openMarkdown"]
      ];
      for (const [raw, key] of targets) {
        const href = safeRelativeUrl(raw);
        if (href) {
          links.push(el("a", { href: href }, t(key)));
        }
      }
      if (links.length > 0) {
        children.push(el("div", { className: "demo-links" }, links));
      }
      cards.push(el("article", { className: "card demo-card", "data-demo": String(item.id || "") }, children));
    }

    if (cards.length === 0) {
      contentWrap.hidden = true;
      emptyNotice.hidden = false;
      return;
    }
    gridEl.replaceChildren(...cards);
    emptyNotice.hidden = true;
    contentWrap.hidden = false;
  }

  async function fetchJson(url) {
    const response = await window.fetch(url, { headers: { Accept: "application/json" } });
    if (!response.ok) {
      throw new Error(url + ": HTTP " + response.status);
    }
    return response.json();
  }

  async function loadDemos() {
    try {
      const data = await fetchJson("reports/index.json");
      if (!data || !Array.isArray(data.reports) || data.reports.length === 0) {
        throw new Error("reports/index.json lists no reports");
      }
      if (data.benchmarks !== false) loadPerformance();
      demosData = data;
      renderDemos(demosData);
    } catch (_err) {
      demosData = null;
      byId("demos-content").hidden = true;
      byId("demos-empty").hidden = false;
    }
  }

  /* Performance */
  function renderPerformance(data) {
    const section = byId("performance");
    const metaParts = [];
    if (typeof data.measured_at === "string" && data.measured_at.trim()) {
      metaParts.push(t("perf.measuredLabel") + ": " + data.measured_at.trim());
    }
    if (typeof data.environment === "string" && data.environment.trim()) {
      metaParts.push(t("perf.envLabel") + ": " + data.environment.trim());
    }
    const metaEl = byId("perf-meta");
    metaEl.textContent = metaParts.join(" · ");
    metaEl.hidden = metaParts.length === 0;

    const rows = [];
    for (const row of data.rows) {
      if (!row || typeof row !== "object") {
        continue;
      }
      const runs = typeof row.runs === "number" && Number.isFinite(row.runs) ? String(row.runs) : "—";
      rows.push(
        el("tr", null, [
          el("td", null, pickLocalized(row.label)),
          el("td", { className: "num" }, runs),
          el("td", { className: "num" }, formatMs(row.median_ms) + " ms"),
          el("td", { className: "num" }, formatMs(row.min_ms) + "–" + formatMs(row.max_ms) + " ms")
        ])
      );
    }
    if (rows.length === 0) {
      section.hidden = true;
      return;
    }
    byId("perf-tbody").replaceChildren(...rows);
    section.hidden = false;
  }

  async function loadPerformance() {
    try {
      const data = await fetchJson("perf.json");
      if (!data || !Array.isArray(data.rows) || data.rows.length === 0) {
        throw new Error("perf.json has no rows");
      }
      perfData = data;
      renderPerformance(perfData);
    } catch (_err) {
      perfData = null;
      byId("performance").hidden = true;
    }
  }

  /* Try it in your browser: the page side. try.js loads the checker and runs the audit. */
  function setVars(node, vars) {
    node.setAttribute("data-i18n-vars", JSON.stringify(vars));
    node.textContent = t(node.getAttribute("data-i18n"), vars);
    node.hidden = false;
  }

  function setTryEnabled(enabled) {
    const text = byId("try-text");
    text.disabled = !enabled;
    byId("try-submit").disabled = !enabled || !text.value.trim();
    byId("try-clear").disabled = !enabled || (!text.value && byId("try-preview").hidden);
    byId("try-file-input").disabled = !enabled;
    byId("try-dropzone").classList.toggle("is-disabled", !enabled);
  }

  function markTryUnavailable() {
    tryState.info = null;
    setTryEnabled(false);
    byId("try-unavailable").hidden = false;
  }

  async function loadTryInfo() {
    const checker = window.HulansiaoTry;
    if (!checker || typeof checker.info !== "function") {
      markTryUnavailable();
      return;
    }
    try {
      const info = await checker.info();
      tryState.info = info;
      setVars(byId("try-size"), { mb: formatMb(info.downloadBytes) });
      setVars(byId("try-limit"), { mb: formatMb(info.maxDeckBytes) });
      setTryEnabled(!tryState.busy);
    } catch (_err) {
      markTryUnavailable();
    }
  }

  function revokeBlobUrls() {
    for (const url of tryState.blobUrls) {
      URL.revokeObjectURL(url);
    }
    tryState.blobUrls = [];
  }

  function renderTryStatus() {
    const status = byId("try-status");
    const wrap = byId("try-progress");
    const bar = byId("try-progress-bar");
    const progress = tryState.progress;
    if (progress) {
      status.textContent = t("try.stage." + progress.stage);
      if (typeof progress.fraction === "number" && Number.isFinite(progress.fraction)) {
        bar.value = Math.min(1, Math.max(0, progress.fraction));
      } else {
        bar.removeAttribute("value");
      }
      wrap.hidden = false;
      return;
    }
    wrap.hidden = true;
    status.textContent = tryState.statusKey ? t(tryState.statusKey) : "";
  }

  function renderTryError() {
    const box = byId("try-error");
    const error = tryState.error;
    if (!error) {
      box.hidden = true;
      return;
    }
    byId("try-error-text").textContent = t(error.key, error.vars);
    const detail = byId("try-error-detail");
    detail.textContent = error.detail ? t("try.err.detail", { detail: error.detail }) : "";
    detail.hidden = !error.detail;
    box.hidden = false;
  }

  // Suggestions stay in memory. Only a button click may send the editable query.
  const lookup = { controller: null, state: "idle", records: [], selected: null };
  const tfcOrigin = "https://tfc-taiwan.org.tw";
  const tfcLabels = new Map([
    ["incorrect", "錯誤"], ["partially-incorrect", "部分錯誤"], ["correct", "正確"],
    ["fact-clarification", "事實釐清"], ["evidence-insufficient", "證據不足"]
  ]);

  function locationLabel(span) {
    if (span.page) return t("check.page", { n: span.page });
    if (span.slide_index || span.document?.startsWith("slide-")) {
      return t("check.slide", { n: span.slide_index || span.document.slice(6) });
    }
    return t("check.offset", { n: (span.start ?? 0) + 1 });
  }

  function renderLookup() {
    const input = byId("check-query");
    const choices = tryState.result ? tryState.result.suggestions : [];
    byId("check-guide").hidden = !tryState.result;
    byId("check-guide").textContent = t(choices.length ? "check.suggested" : "check.none");
    byId("check-choices").replaceChildren(...choices.map(function (item) {
      const place = locationLabel(item);
      const button = el("button", { type: "button", "aria-pressed": String(lookup.selected === item) },
        [el("strong", null, place), item.text]);
      button.addEventListener("click", function () {
        resetLookup(item);
        input.focus({ preventScroll: true });
      });
      return button;
    }));
    renderLookupStatus();
  }

  function renderLookupStatus() {
    const empty = !byId("check-query").value.trim();
    byId("check-tfc").disabled = empty || lookup.state === "wait";
    byId("check-google").disabled = empty;
    byId("check-cofacts").disabled = empty;
    byId("check-status").textContent = t("check." + lookup.state, { n: lookup.records.length });
    byId("check-fallback").hidden = lookup.state !== "failed" && lookup.state !== "empty";
    byId("check-records").replaceChildren(...lookup.records.map(function (record) {
      return el("li", null, [
        el("a", { href: record.url, target: "_blank", rel: "noopener noreferrer" }, record.title),
        el("span", null, ["台灣事實查核中心", record.date, record.label].filter(Boolean).join(" · "))
      ]);
    }));
  }

  function resetLookup(item) {
    if (lookup.controller) lookup.controller.abort();
    lookup.controller = null;
    lookup.records = [];
    lookup.state = "idle";
    if (item !== undefined) {
      if (item === null) byId("try-open").checked = false;
      lookup.selected = item;
      clearDemo(item ? item.text : "");
      byId("check-query").value = item ? item.query.slice(0, 160) : "";
      renderLookup();
    } else {
      renderLookupStatus();
    }
  }

  // WordPress titles contain entities. Keep them plain text throughout, including on errors.
  function tfcRecord(row) {
    if (!row || typeof row.link !== "string" || !row.title || typeof row.title.rendered !== "string") return null;
    let url;
    try {
      url = new URL(row.link);
    } catch (_err) {
      return null;
    }
    if (url.origin !== tfcOrigin || url.username || url.password || !/^\/fact-check-reports\/[^/]+\/?$/.test(url.pathname)) return null;
    const title = row.title.rendered.slice(0, 600).replace(/<[^>]*>/g, "").replace(
      /&(#x[\da-f]+|#\d+|amp|quot|lt|gt|apos|nbsp);/gi, function (match, entity) {
        if (!entity.startsWith("#")) return { amp: "&", quot: '"', lt: "<", gt: ">", apos: "'", nbsp: " " }[entity.toLowerCase()];
        const code = Number(entity.slice(1).replace(/^x/i, "0x"));
        return code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : match;
      }).trim();
    if (!title) return null;
    const prefix = "fact-check-report-classification-";
    const tag = Array.isArray(row.class_list) && row.class_list.find(value => typeof value === "string" && value.startsWith(prefix));
    const date = typeof row.date === "string" && /^\d{4}-\d\d-\d\dT/.test(row.date) ? row.date.slice(0, 10) : "";
    return { url: url.origin + url.pathname, title, date, label: tag && tfcLabels.get(tag.slice(prefix.length)) };
  }

  async function readTfc(response) {
    if (!response.ok || !response.body) throw new Error("Search unavailable");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let size = 0;
    let text = "";
    while (true) {
      const part = await reader.read();
      if (part.done) break;
      size += part.value.length;
      if (size > 256 * 1024) {
        await reader.cancel();
        throw new Error("Oversize search response");
      }
      text += decoder.decode(part.value, { stream: true });
    }
    const rows = JSON.parse(text + decoder.decode());
    if (!Array.isArray(rows)) throw new Error("Invalid search response");
    const records = rows.slice(0, 5).map(tfcRecord).filter(Boolean);
    if (rows.length && !records.length) throw new Error("Unusable search results");
    return records;
  }

  async function searchTfc() {
    const query = byId("check-query").value.trim();
    if (!query || lookup.controller) return;
    const url = new URL("/wp-json/wp/v2/fact-check-reports", tfcOrigin);
    url.search = new URLSearchParams({ search: query, per_page: "5", _fields: "date,link,title,class_list" });
    const controller = new AbortController();
    lookup.controller = controller;
    lookup.state = "wait";
    lookup.records = [];
    renderLookupStatus();
    const timer = setTimeout(() => controller.abort(), 12000);
    try {
      const response = await fetch(url, {
        credentials: "omit", cache: "no-store", redirect: "error", referrerPolicy: "no-referrer",
        signal: controller.signal
      });
      const records = await readTfc(response);
      if (lookup.controller !== controller) return;
      lookup.records = records;
      lookup.state = records.length ? "results" : "empty";
    } catch (_err) {
      if (lookup.controller === controller) lookup.state = "failed";
    } finally {
      clearTimeout(timer);
      if (lookup.controller === controller) {
        lookup.controller = null;
        renderLookupStatus();
      }
    }
  }

  const gateway = document.querySelector('meta[name="hulansiao-demo"]').content;
  const demo = { state: "idle", controller: null, quota: null, review: null };

  function clearDemo(value) {
    if (demo.controller) demo.controller.abort();
    demo.controller = demo.quota = demo.review = null;
    demo.state = "idle";
    if (value !== undefined) byId("demo-text").value = value;
    renderDemo();
  }

  function renderDemo() {
    const count = Array.from(byId("demo-text").value.trim()).length;
    const { quota, review } = demo;
    byId("demo-controls").hidden = !gateway;
    byId("demo-note").hidden = !gateway;
    byId("demo-review").disabled = !!demo.controller || count < 4 || count > 1000 ||
      !!(quota && (!quota.remaining || quota.mode === "unavailable"));
    byId("demo-quota").disabled = !!demo.controller;
    const status = byId("demo-status");
    const evidence = byId("demo-evidence");
    evidence.replaceChildren();
    if (!gateway || (demo.state === "ready" && quota.mode === "unavailable")) {
      status.textContent = t("audit.off");
    } else if (demo.state !== "ready") {
      status.textContent = t("audit." + (count > 1000 ? "long" : demo.state));
    } else {
      status.textContent = t("audit." + quota.mode, { model: quota.model }) + " " + t("audit.remaining",
        { n: quota.remaining, time: new Date(quota.resets_at).toLocaleString(currentLang) });
    }
    if (review) {
      // A status refresh may change availability or switch between live and mock.
      // Keep the original review's provenance even while that refresh is pending.
      if (demo.state !== "ready" || review.mode !== quota.mode) {
        status.textContent += " " + t("audit.previous") + " · " + t("audit." + review.mode, { model: review.model });
      }
      status.textContent += " " + t("audit.done", { n: review.findings.length, d: review.disagreements });
      for (const f of review.findings) {
        const parts = [el("strong", null, t("audit." + f.verdict)), el("div", null, f.quote)];
        if (f.counter_quote) parts.push(el("div", null, f.counter_quote));
        evidence.append(el("li", null, parts));
      }
    }
  }

  async function requestDemo(send) {
    if (!gateway || demo.controller || (send && byId("demo-review").disabled)) return;
    const text = byId("demo-text").value.trim();
    const controller = new AbortController();
    demo.controller = controller;
    demo.state = "wait";
    if (send) demo.review = null;
    renderDemo();
    const failureState = send ? "error" : "quotaError";
    const timer = setTimeout(() => controller.abort(), 65000);
    try {
      const response = await fetch(gateway + "/v1/demo/" + (send ? "review" : "status"), {
        method: send ? "POST" : "GET", credentials: "omit", cache: "no-store",
        referrerPolicy: "no-referrer", redirect: "error", signal: controller.signal,
        headers: send ? { "Content-Type": "application/json" } : {},
        body: send ? JSON.stringify({ text }) : undefined
      });
      if (demo.controller !== controller) return;
      if (!response.ok) {
        demo.state = response.status === 429 ? "limit" : failureState;
        return;
      }
      const r = await response.json();
      if (demo.controller !== controller) return;
      controller.signal.throwIfAborted();
      const points = send ? Array.from(text) : [];
      if (r.demo !== true || !["live", "mock", "unavailable"].includes(r.mode) ||
          r.model !== "gemini-3.5-flash-lite" || !Number.isSafeInteger(r.remaining) || r.remaining < 0 ||
          !Number.isFinite(Date.parse(r.resets_at))) throw new Error();
      if (send && (r.mode === "unavailable" || r.reviews !== 2 ||
          r.basis !== "PROBABILISTIC" || !Array.isArray(r.findings) ||
          !Number.isSafeInteger(r.disagreements) || r.disagreements < 0 ||
          r.findings.some(f => !["CHERRY_PICKED", "UNVERIFIED_BOAST", "INTERNAL_CONTRADICTION"].includes(f.verdict) ||
            !Number.isInteger(f.start) || !Number.isInteger(f.end) || f.start < 0 || f.end > points.length ||
            !f.quote || f.quote !== points.slice(f.start, f.end).join("") ||
            (f.verdict === "INTERNAL_CONTRADICTION" && !f.counter_quote) ||
            (f.counter_quote && !text.includes(f.counter_quote))))) throw new Error();
      demo.quota = { mode: r.mode, model: r.model, remaining: r.remaining, resets_at: r.resets_at };
      if (send) demo.review = r;
      demo.state = "ready";
    } catch {
      if (demo.controller === controller) demo.state = failureState;
    } finally {
      clearTimeout(timer);
      if (demo.controller === controller) {
        demo.controller = null;
        renderDemo();
      }
    }
  }

  function setupLookup() {
    byId("demo-quota").addEventListener("click", () => requestDemo(false));
    byId("demo-review").addEventListener("click", () => requestDemo(true));
    byId("demo-clear").addEventListener("click", () => clearDemo(""));
    byId("demo-text").addEventListener("input", () => clearDemo());
    const input = byId("check-query");
    input.addEventListener("input", () => resetLookup());
    byId("check-tfc").addEventListener("click", searchTfc);
    function external(id, destination) {
      byId(id).addEventListener("click", function () {
        const query = input.value.trim();
        if (query) window.open(destination(encodeURIComponent(query)), "_blank", "noopener,noreferrer");
      });
    }
    external("check-google", q => "https://toolbox.google.com/factcheck/explorer/search/" + q + "?hl=" + currentLang);
    external("check-cofacts", q => "https://cofacts.tw/search?type=messages&q=" + q);
    external("check-fallback", q => tfcOrigin + "/?s=" + q);
  }

  function renderClaims() {
    const inv = tryState.result?.report.inventory;
    byId("try-claims").hidden = !inv?.entries.length;
    const list = byId("try-statements");
    list.replaceChildren();
    if (!inv?.entries.length) return;
    const open = byId("try-open").checked;
    const rows = inv.entries.filter(e => !open || ["unresolved", "review"].includes(e.status));
    const paged = Number.isInteger(inv.pages_readable) && Number.isInteger(inv.pages_total);
    byId("try-claims-title").textContent = t(paged ? "audit.claims" : "audit.claimsText", {
      n: rows.length, read: inv.pages_readable, total: inv.pages_total
    }) + (inv.truncated ? " · " + t("audit.truncated") : "");
    for (const item of rows) {
      const p = item.passage;
      const where = locationLabel(p);
      const button = el("button", { type: "button" }, [
        el("strong", null, where + " · " + t("audit." + item.status) + " "), p.quote
      ]);
      button.addEventListener("click", function () {
        resetLookup({ text: p.quote, query: Array.from(p.quote).slice(0, 100).join("") });
        byId("check-query").focus();
      });
      list.append(el("li", null, [button]));
    }
  }

  function renderTryResult() {
    renderClaims();
    renderLookup();
    renderDemo();
    byId("try-iframe").hidden = !tryState.result;
    const wrap = byId("try-result");
    const result = tryState.result;
    if (!result) {
      for (const id of ["try-result-title", "try-result-badge", "try-result-findings", "try-notices",
                        "try-equations", "try-findings", "try-verified-title", "try-claims-title"]) {
        byId(id).replaceChildren();
      }
      wrap.hidden = true;
      return;
    }
    const report = result.report;
    const score = report.score && typeof report.score === "object" ? report.score : {};
    const findings = Array.isArray(report.findings) ? report.findings : [];
    byId("try-result-title").textContent = typeof report.title === "string" && report.title ? report.title : result.fileName;
    const badge = byId("try-result-badge");
    badge.className = "score-badge " + BAND_CLASSES[normalizeBand(score.band)];
    badge.textContent = formatBadgeText(score.value, score.band);
    byId("try-result-findings").textContent = formatFindings(findings.length);

    const checks = (report.stages || []).filter(stage => /^(?:pptx|social)\./.test(stage.name));
    byId("check-scope").textContent = t("check.scope", {
      ran: checks.filter(stage => stage.status === "RAN").length,
      skipped: checks.filter(stage => stage.status === "SKIPPED").length
    });
    const notices = Array.isArray(report.notices) ? report.notices : [];
    byId("try-notices").replaceChildren(...notices.map((text) => el("li", null, text)));
    byId("try-coverage").hidden = !checks.length && !notices.length;

    const items = [];
    for (const finding of findings) {
      const severity = hasKey(SEVERITY_CLASSES, finding.severity) ? finding.severity : "INFO";
      items.push(
        el("li", { className: "finding-item" }, [
          el("span", { className: "sev-badge " + SEVERITY_CLASSES[severity] }, t("sev." + severity)),
          el("span", { className: "finding-title" }, String(finding.title || ""))
        ])
      );
    }
    const verified = report.verifications || [];
    byId("try-verified").hidden = verified.length === 0;
    byId("try-verified-title").textContent = t("audit.verified", { n: verified.length });
    byId("try-equations").replaceChildren(...verified.map(function (v) {
      const a = v.evidence[0];
      const where = locationLabel(a);
      return el("li", null, [el("strong", null, where + " · " + v.title), el("div", null, a.quote)]);
    }));
    byId("try-findings").replaceChildren(...items);
    byId("try-findings").hidden = items.length === 0;
    byId("try-findings-empty").hidden = items.length > 0;
    wrap.hidden = false;
  }

  function downloadName(fileName, suffix) {
    const base = String(fileName || "deck")
      .replace(/\.(?:pptx|pdf|txt|md|markdown|csv|tsv|docx|xlsx)$/i, "")
      .replace(/[^a-zA-Z0-9._\u4e00-\u9fff-]+/g, "-")
      .replace(/^[-.]+|-+$/g, "");
    return (base || "deck") + "-hulan-report" + suffix;
  }

  function showTryResult(fileName, result) {
    revokeBlobUrls();
    for (const item of DOWNLOADS) {
      const url = URL.createObjectURL(new Blob([result[item.field]], { type: item.type }));
      tryState.blobUrls.push(url);
      const link = byId(item.id);
      link.href = url;
      link.download = downloadName(fileName, item.suffix);
    }
    byId("try-iframe").srcdoc = result.html;
    tryState.result = { fileName: fileName, report: result.report, suggestions: result.suggestions || [] };
    renderTryResult();
  }

  function showPreview(visible) {
    byId("try-preview").hidden = !visible;
    byId("try-dropzone").hidden = visible;
    byId("try-file-input").hidden = visible;
    byId("try-ocr-guide").hidden = !visible;
    const submit = byId("try-submit");
    submit.dataset.i18n = visible ? "try.confirm" : "try.submit";
    submit.textContent = t(submit.dataset.i18n);
    if (!visible) {
      const image = byId("try-image");
      image.width = image.height = 0;
    }
  }

  function resetTry(focusInput, keepText = false) {
    window.hulansiaoOCR?.cancel();
    byId("try-cancel").hidden = true;
    if (!keepText) {
      byId("try-text").value = "";
      showPreview(false);
    }
    tryState.runId += 1;
    tryState.busy = false;
    tryState.progress = null;
    tryState.statusKey = null;
    tryState.error = null;
    tryState.result = null;
    resetLookup(null);
    revokeBlobUrls();
    for (const item of DOWNLOADS) {
      byId(item.id).removeAttribute("href");
      byId(item.id).removeAttribute("download");
    }
    byId("try-iframe").removeAttribute("srcdoc");
    renderTryStatus();
    renderTryError();
    renderTryResult();
    const input = byId("try-file-input");
    input.value = "";
    if (tryState.info) {
      setTryEnabled(true);
      if (focusInput) {
        input.focus();
      }
    }
  }

  function failTry(code, vars, detail) {
    tryState.progress = null;
    tryState.statusKey = null;
    tryState.error = {
      key: TRY_ERRORS.has(code) ? "try.err." + code : "try.err.internal",
      vars: vars || null,
      detail: detail || ""
    };
    renderTryStatus();
    renderTryError();
  }

  async function chooseFile(file, fromText = false) {
    if (!file || tryState.busy) {
      return;
    }
    const info = tryState.info;
    const checker = window.HulansiaoTry;
    // Keep the current draft and original image until a replacement succeeds.
    resetTry(false, true);
    if (!info || !checker) {
      failTry("unavailable");
      return;
    }
    const runId = tryState.runId;
    tryState.busy = true;
    byId("try-cancel").hidden = false;
    setTryEnabled(false);
    tryState.progress = { stage: "file", fraction: null };
    renderTryStatus();
    try {
      if (/\.(?:jpe?g|png|webp)$/i.test(file.name)) {
        if (!window.hulansiaoOCR) return failTry("ocr_failed");
        const preview = byId("try-image").cloneNode(false);
        const text = await window.hulansiaoOCR.recognize(file, (fraction) => {
          if (runId !== tryState.runId) return;
          tryState.progress = { stage: "ocr", fraction };
          renderTryStatus();
        }, preview);
        if (runId !== tryState.runId) return;
        if (!text.trim()) return failTry("no_readable_text");
        byId("try-image").replaceWith(preview);
        byId("try-text").value = text;
        showPreview(true);
        tryState.progress = null;
        tryState.statusKey = "try.ocrReady";
        renderTryStatus();
        return;
      }
      const result = await checker.audit(file, function (event) {
        if (runId === tryState.runId) {
          tryState.progress = event;
          renderTryStatus();
        }
      });
      if (runId !== tryState.runId) {
        return;
      }
      tryState.progress = null;
      tryState.statusKey = "try.done";
      renderTryStatus();
      if (!fromText) {
        showPreview(false);
        byId("try-text").value = "";
      }
      showTryResult(file.name, result);
    } catch (err) {
      if (runId !== tryState.runId) {
        return;
      }
      const code = err && typeof err.code === "string" ? err.code : "internal";
      const vars = code === "too_large" ? { mb: formatMb(info.maxDeckBytes) } : null;
      failTry(code, vars, err && typeof err.detail === "string" ? err.detail : "");
    } finally {
      if (runId === tryState.runId) {
        tryState.busy = false;
        byId("try-cancel").hidden = true;
        setTryEnabled(true);
        if (tryState.statusKey === "try.ocrReady") byId("try-text").focus();
        byId("try-file-input").value = "";
      }
    }
  }

  function setupTrySection() {
    setupLookup();
    byId("try-open").addEventListener("change", renderClaims);
    const input = byId("try-file-input");
    const dropzone = byId("try-dropzone");

    const text = byId("try-text");
    text.addEventListener("input", function () {
      if (tryState.result || tryState.error) resetTry(false, true);
      setTryEnabled(canDrop());
    });
    text.addEventListener("paste", function (event) {
      const image = event.clipboardData?.files[0];
      if (image && !event.clipboardData.getData("text/plain") && canDrop()) {
        event.preventDefault();
        chooseFile(image);
      }
    });
    byId("try-submit").addEventListener("click", function () {
      const name = byId("try-preview").hidden ? "pasted.txt" : "confirmed-ocr.txt";
      chooseFile(new File([text.value], name, { type: "text/plain" }), true);
    });
    byId("try-clear").addEventListener("click", function () {
      resetTry(false);
      text.focus();
    });
    byId("try-cancel").addEventListener("click", function () {
      if (tryState.progress?.stage !== "ocr") window.HulansiaoTry.cancel();
      resetTry(false, true);
      text.focus();
    });

    input.addEventListener("change", function () {
      if (input.files && input.files[0]) {
        chooseFile(input.files[0]);
      }
    });

    function canDrop() {
      return Boolean(tryState.info) && !tryState.busy;
    }
    for (const type of ["dragenter", "dragover"]) {
      dropzone.addEventListener(type, function (event) {
        event.preventDefault();
        dropzone.classList.toggle("is-dragover", canDrop());
      });
    }
    dropzone.addEventListener("dragleave", function (event) {
      if (!dropzone.contains(event.relatedTarget)) {
        dropzone.classList.remove("is-dragover");
      }
    });
    dropzone.addEventListener("drop", function (event) {
      event.preventDefault();
      dropzone.classList.remove("is-dragover");
      const files = event.dataTransfer && event.dataTransfer.files;
      if (canDrop() && files && files[0]) {
        chooseFile(files[0]);
      }
    });

    byId("try-reset").addEventListener("click", function () {
      resetTry(true);
    });
    window.addEventListener("pagehide", revokeBlobUrls);
    // try.js is the next deferred script; it has run by the time DOMContentLoaded fires.
    document.addEventListener("DOMContentLoaded", loadTryInfo);
  }

  /* Copy buttons */
  function setupCopyButtons() {
    const timers = new WeakMap();
    for (const btn of document.querySelectorAll(".copy-btn[data-copy-target]")) {
      btn.addEventListener("click", async function () {
        const source = byId(btn.getAttribute("data-copy-target"));
        const clipboard = window.navigator.clipboard;
        if (!source || !clipboard || typeof clipboard.writeText !== "function") {
          return;
        }
        try {
          await clipboard.writeText(source.textContent || "");
        } catch (_err) {
          return; // Clipboard access refused: the command stays selectable in its box.
        }
        window.clearTimeout(timers.get(btn));
        btn.dataset.copied = "true";
        btn.classList.add("is-copied");
        btn.textContent = t("install.copied");
        timers.set(
          btn,
          window.setTimeout(function () {
            delete btn.dataset.copied;
            btn.classList.remove("is-copied");
            btn.textContent = t("install.copy");
          }, 1800)
        );
      });
    }
  }

  function init() {
    validateDictionaries();
    byId("lang-toggle").addEventListener("click", function () {
      setLanguage(currentLang === "en" ? "zh-TW" : "en");
    });
    applyTranslations();
    setupTrySection();
    setupCopyButtons();
    loadDemos();
  }

  init();
})();
