# 唬爛洨 hulansiao

**開源的唬爛、炒作與鑑識稽核工具，檢查募資簡報、大師貼文、程式碼庫、論文與新聞報導。只憑證據下結論。**

[English](README.md) · 繁體中文 · [網站與瀏覽器內試用](https://ted-h-com.github.io/hulansiao/?lang=zh-TW#try)

**[下載 v0.2.0](https://github.com/TED-H-com/hulansiao/releases/tag/v0.2.0)** · [版本紀錄](CHANGELOG.md)

[![CI](https://github.com/TED-H-com/hulansiao/actions/workflows/ci.yml/badge.svg)](https://github.com/TED-H-com/hulansiao/actions/workflows/ci.yml)
[![Pages](https://github.com/TED-H-com/hulansiao/actions/workflows/pages.yml/badge.svg)](https://ted-h-com.github.io/hulansiao/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)

hulansiao 用多疑分析師的方式讀資料：直接解析檔案本身，重算數字、核對日期與引用，並且精確記下每個問題的位置——投影片與其 XML 部件、檔案與行號範圍、PDF 頁碼、圖片區域、試算表儲存格、有日期的登錄資料或網址。可查證的證據足夠時，報告會顯示 0–100 的 **唬爛指數（Hulan Score）**，否則會標示「證據不足」。命令列預設輸出自成一檔的 HTML 報告、JSON、Markdown 與分享卡。

**無金鑰可以離線初查。要取得「AI 雙審完成」，必須提供金鑰並完成兩輪審查。** 同一供應商的第二輪會獨立找反證，看不到第一輪答案。只有兩輪都指出相同問題與原文位置，才會加入模型發現。模型發現會納入本機計分，信心值上限為 0.6，無法觸發分數下限。模擬服務、免金鑰的本機模型與未完成的審查都保留初查標記。

![虛構募資簡報範例的分享卡](https://ted-h-com.github.io/hulansiao/reports/pitch-deck/hulan-card.png)

## 三步驟快速開始

1. 用 [uv](https://docs.astral.sh/uv/) **安裝**並確認版本。

   ```sh
   uv tool install git+https://github.com/TED-H-com/hulansiao@v0.2.0
   hulansiao --version
   ```

2. **稽核**檔案、網址、DOI、arXiv 編號、程式碼庫或貼上的文字。若要重現下方範例，請將[虛構募資簡報](tests/fixtures/fixture_pitch_deck_forensics.pptx)另存為 `deck.pptx`。

   ```sh
   hulansiao check deck.pptx
   ```

3. **閱讀** `hulansiao-out/hulan-report.html`（同目錄還有 `.json`、`.md` 與 `hulan-card.png`），或執行 `hulansiao serve` 後開啟 <http://127.0.0.1:8790> 使用網頁版。

單次試用可以執行 `uvx --from git+https://github.com/TED-H-com/hulansiao@v0.2.0 hulansiao check deck.pptx`。

這份虛構簡報經過離線初查，18 張投影片都能讀取，共找到 8 個問題。以下節錄命令列輸出，省略待查證的原句清單。[查看完整報告](https://ted-h-com.github.io/hulansiao/reports/pitch-deck/hulan-report.html)。

```text
$ hulansiao check deck.pptx
霧角烘焙 A 輪募資簡報
Hulan Score 80/100 · Pure hulansiao (純唬爛) · 8 findings
初查 · Preliminary
查核清單 · Candidate statements 25 · 待複核或查證 / open 23 · 可讀頁面 / readable pages 18/18
…
┏━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ Severity ┃ Finding                                 ┃ Where                                   ┃
┡━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ Critical │ Slide 5 and its notes disagree on       │ slide 5 (p. 5), notes 5 (p. 5)          │
│          │ revenue: 3,800萬 vs 2,950萬             │                                         │
│ Critical │ Slide 5 says "零負債"; its notes record │ slide 5 (p. 5), notes 5 (p. 5)          │
│          │ debt                                    │                                         │
│ Critical │ Printed page numbers jump 15 → 20:      │ slide 15 (p. 15), slide 16 (p. 20)      │
│          │ pages 16–19 missing                     │                                         │
│ High     │ Slide 9: the chart of 營收（萬元） does │ slide 9 (p. 9), Sheet1!B5               │
│          │ not match its embedded workbook         │                                         │
│          │ (1,110萬 vs 980萬)                      │                                         │
│ High     │ Slide 7: revenue up 85% while stores    │ slide 7 (p. 7), slide 16 (p. 20)        │
│          │ went 1 → 2 and same-store sales were    │                                         │
│          │ -48%                                    │                                         │
│ High     │ Slide 6 measures related metrics over 3 │ slide 6 (p. 6)                          │
│          │ different windows: 1–9月 (Jan–Sep),     │                                         │
│          │ 1–11月 (Jan–Nov), 3–8月 (Mar–Aug)       │                                         │
│ High     │ 河灣店 is counted as operating on slide │ slide 8 (p. 8), slide 16 (p. 20), slide │
│          │ 8 but listed as planned for closure on  │ 10 (p. 10)                              │
│          │ slide 16                                │                                         │
│ Medium   │ Slide 10: the new-store monthly revenue │ slide 10 (p. 10)                        │
│          │ target is 3.2x the cited benchmark      │                                         │
│          │ (320萬 vs 100萬)                        │                                         │
└──────────┴─────────────────────────────────────────┴─────────────────────────────────────────┘
wrote hulansiao-out/hulan-report.html
wrote hulansiao-out/hulan-report.json
wrote hulansiao-out/hulan-report.md
wrote hulansiao-out/hulan-card.png
```

## 查核流程

先在本機初查。需要 AI 複核時，再選擇供應商並設定金鑰。

- 設好 `GEMINI_API_KEY` 後執行 `hulansiao check report.pdf --llm gemini --require-review`。設定 `HULANSIAO_REQUIRE_REVIEW=1` 可讓 CLI、本機網頁與 MCP 都強制雙審。未完成會停止匯出及儲存。JSON 請讀取 `review_status`。
- 從查核清單查看可讀頁面與原句，篩選待查證項目。純文字貼文能比對前後營收，並重算比例、增減幅、合計與單價乘積。英文財報若列出同幣別、同單位的本期與兩個基期金額，可分別核對兩個增減幅。本機網頁可上傳、串流多輪追問、讀取證據與搜尋段落。掃描頁可用本機 OCR 辨識，核對後再送出。
- 用 `--official-data`、`HULANSIAO_OFFICIAL_DATA=1` 或本機網頁勾選公開資料，下載適用的固定資料表，在本機核對上市公司月營收或戶籍人口。其他查核搜尋可能傳送文字，詳見下方設定。
- [摘錄 Demo 與本機額度管理](docs/DEMO.zh-TW.md)使用獨立服務。只有主動送出的摘錄會交給 Gemini Flash-Lite 做兩輪複核。未設定閘道時，展示頁停用 AI 送出功能。
- 新一組 20 份合成報告中，初測只抓到 **10 個錯誤中的 1 個**，補強後重跑抓到 10 個，10 份對照沒有誤報。前一組 200 份開發樣本也通過。[兩組實測](docs/VALIDATION.zh-TW.md)包含相同內容的 PDF 與 PPTX 測試。真實文件的準確率仍待[獨立人工標註](docs/REPORT_LABELS.zh-TW.md)。

## 檢查項目

| 目標 | hulansiao 會找什麼 |
|---|---|
| **投資與募資簡報**（`.pptx` 或 PDF） | 印出的頁碼跳號（例如從 15 跳到 20）。相關指標用不同的期間衡量（3–8月、1–9月、1–11月）。總營收成長靠新店撐起、同店卻衰退（−48%）。目標遠高於簡報自己引用的基準（3.2 倍）。數字或門市狀態在不同投影片間改變。提供 `.pptx` 原檔還能比對投影片與講者備忘稿、圖表與內嵌活頁簿，並檢查隱藏投影片、裁切過的圖片、審閱註解與被刪除投影片的殘跡。 |
| **大師與社群貼文**（文字、含圖片／GIF／影片的貼文資料夾、網址） | 已停用的 AI 工具被說成仍在運作，或被宣稱具備它沒有的能力（比對有日期、有原文出處的登錄資料）。號稱即時的儀表板上帶著 `示意 (Demo)` 標記。文字與圖片中的人名不一致。組織圖的職位塞滿 AI 產品名稱。動畫停在同一個狀態、進度條原地循環。互動誘餌，以及無從查證的人力宣稱。 |
| **程式碼庫**（github.com、gitlab.com、bitbucket.org 或 codeberg.org 上的公開 https 網址，或目錄） | 比對 README 的宣稱與程式碼：README 點名的函式，每一處定義都只是空殼；宣稱的能力（AI 模型、代理人、向量搜尋）背後只有空殼或執行不到的程式碼。以 tree-sitter 在 Python、JavaScript 與 TypeScript 中找出空殼函式、寫死的資料、先等待再回傳固定結果的「假工作」，以及什麼都不做的 UI 事件處理器。沒有任何進入點會執行到的 agent 與 engine 模組。測試替換掉自己要測的程式碼，或只斷言常數。測試失敗也不會讓 CI 失敗。建置與覆蓋率徽章的結果直接寫在圖片網址裡。授權條款、鎖定檔、測試與可見的提交歷史。被稽核的程式碼從不執行，git 只做唯讀查詢。 |
| **論文**（PDF、DOI、arXiv 編號） | Crossref、OpenAlex、Semantic Scholar 或 arXiv 都查不到的參考文獻。已撤稿的參考文獻。日期晚於稽核日期的 arXiv 編號。編號大於參考文獻清單最後一號的內文引用。引用某篇文獻來支持其摘要並未提到的內容。宣稱最佳表現、顯著性或首創，卻沒有基準、變異數或檢定。 |
| **新聞報導**（網址或 HTML） | 標題比內文更強烈：絕對化用語、拿掉內文的保留語氣、內文沒有的數字或引述。彼此矛盾的數字。事實查核比對（可設定 Cofacts、Google Fact Check Tools、台灣事實查核中心與 MyGoPen 站內搜尋及 vTaiwan 查證線索）。由你提供的 Media Bias/Fact Check CSV 媒體評等。 |

**可以離線核對的案例**

- 簡報、社群、新聞、論文都會重算「50 人中有 12 人（占 60%）」這類比例。12 除以 50 得到 24%，報告附上算式和原文位置。容許 1 個百分點的差異，略過有加權等提示的語句，簡報與貼文的比例檢查上限為 256 組不同結果，新聞與論文最多列出五組差異。
- 一般 PPTX 二維長條圖或直條圖的快取數值若超出明訂的座標軸上下限，報告會列出投影片、XML 檔案和兩處 XPath，供人工複核，不計分。
- 程式碼庫會辨識 `pytest --collect-only`、`jest --listTests`、`cargo test --no-run` 等只收集、列出或編譯測試的指令。系統只讀取設定，不執行受查程式。
- 新聞內文遭截斷時略過標題比對。論文觸及讀取上限時略過缺漏引用和誇大宣稱的判讀，仍能檢查局部算術與完整的參考條目。重複的文獻編號不自動配對。

[五輪討論與驗收案例](docs/AUDIT_REVIEW.zh-TW.md)

**查核 PDF 時怎麼選模式？** 執行 `hulansiao check report.pdf` 時，系統會依 PDF 檔案或 `.pdf` 直連網址的內容自動分類。先看結果列出的查核範圍。核對營運數字與跨頁差異時可指定 `hulansiao check report.pdf --pdf-mode report`，查論文引文則用 `--pdf-mode paper`。本機網頁可逐檔選擇。REST 表單和 MCP 工具 `audit_target` 接受 `pdf_mode`，可填 `auto`、`report` 或 `paper`。GitHub Pages 一律以報告模式查核 PDF。每項 PDF 發現附上頁碼與可選取的原文。本機可安裝 OCR 套件擷取掃描頁文字供人核對。

發現只描述證據呈現的事實，措辭中性（「印出的頁碼從 15 跳到 20」、「截至 2026-12-30 未獲佐證」），並標記為需要人工複核，從不揣測動機。

## 分數怎麼算

```
score = 100 · Σ(wᵢ · cᵢ · fᵢ) / Σ(wᵢ · cᵢ)
```

每個發現都有影響權重 wᵢ（核心論點 5.0、量化指標 3.0、佐證細節 1.0、背景瑣事 0.2）、信心值 cᵢ 與判定係數 fᵢ（已驗證 0、未經證實的誇口 0.55、挑選有利資料 0.75、內部矛盾或與來源矛盾 0.9、捏造或時序錯置 1.0）。已驗算相符的算式會留在分母。跨頁數值或引註編號吻合不計分。分數只反映報告中的發現，不能解讀為受查內容的涵蓋率或主張為假的機率。各項檢查是否執行可查看報告中的階段紀錄。

兩條否決下限只採用已確認、非機率性的證據（信心值 ≥ 0.9）：任何捏造或時序錯置，分數至少 70；財務簡報同時有關鍵遺漏與投影片／備忘稿矛盾，分數至少 65。

| 分數 | 等級 |
|---|---|
| 0–19 | 紮實 Solid |
| 20–39 | 大致可信 Mostly solid |
| 40–59 | 虛實參半 Mixed |
| 60–79 | 過度炒作 Hype |
| 80–100 | 純唬爛 Pure hulansiao |

可查證的證據太少時（Σ wᵢ · cᵢ 低於 0.5），等級為 `INSUFFICIENT`（證據不足）。命令列、網頁及輸出報告會隱藏數值。JSON 保留原始欄位，程式使用 `score.value` 前請先檢查 `score.band`。

## 使用方式

- **命令列。** `hulansiao check <目標>`，可搭配 `-f html,json,md,png`、`-o 目錄`、`--card portrait`、`--offline`、`--timeout 秒數`、`--llm 供應商`、`--model 模型` 與 `--browser-profile 目錄`。另有 `history list|show|delete`、`cache purge`、`registry list|show|verify`、`doctor` 與 `mock-upstream`。結束碼：0 已稽核、2 輸入錯誤、3 設定錯誤、4 網路錯誤、5 逾時、6 缺少選用相依套件、130 已取消。
- **網頁版。** `hulansiao serve`（127.0.0.1:8790）：拖放檔案，或貼上網址、DOI、文字，即時看稽核進度。路徑若是 http(s) 網址，就會被當成目標，所以 `http://127.0.0.1:8790/https://example.com/post` 會預填該網址。啟用 AI 時，先閱讀資料傳送提示，再按查核按鈕。可在瀏覽器中使用自己的 LLM 金鑰，用 **追問這個漏洞（Interrogate this flaw）** 針對單一發現詢問模型，並瀏覽已儲存的報告。
- **MCP 伺服器。** `hulansiao mcp` 提供 `audit_target`、`diff_pptx_forensics`（PowerPoint 或 PDF 簡報）、`verify_citations`（論文）與 `trace_repo_claims` 四個工具。

  ```sh
  claude mcp add hulansiao -- uvx --from git+https://github.com/TED-H-com/hulansiao@v0.2.0 hulansiao mcp
  ```

  ```toml
  # ~/.codex/config.toml
  [mcp_servers.hulansiao]
  command = "uvx"
  args = ["--from", "git+https://github.com/TED-H-com/hulansiao@v0.2.0", "hulansiao", "mcp"]
  ```

  [`skills/hulansiao`](skills/hulansiao/SKILL.md) 裡的代理技能會教代理程式執行稽核，並負責任地轉述發現。
- **在瀏覽器裡。** [開啟測試站](https://ted-h-com.github.io/hulansiao/?lang=zh-TW#try)後可拖放檔案、貼文字或貼截圖。初查在分頁內完成。選取原句後可先編輯，再自行決定是否送出關鍵字查詢或 AI 複核。
- **容器。** `docker build -t hulansiao .`，接著 `docker run --rm -p 127.0.0.1:8790:8790 -v hulansiao-data:/data hulansiao`。
- **使用者服務。** `sh scripts/install.sh --service` 以 uv 安裝命令列工具，並把網頁版以 `systemd --user` 服務跑在 127.0.0.1（可加 `--port N`、`--wheel 檔案`、`--uninstall`）。

## 瀏覽器可讀取的格式

| 輸入 | 查核範圍 | 上限 |
| --- | --- | --- |
| PPTX、PDF | PPTX 用簡報規則，PDF 查可選取的報告文字。掃描版 PDF 和論文引文請用本機版。 | 50 MiB |
| DOCX、XLSX | Word 正文段落及表格、Excel 可見工作表的儲存值。發現附段落或儲存格位置。公式快取可能過期，可能讀到隱藏列或欄。不執行公式、巨集或檢查圖表。 | 檔案 50 MiB，擷取文字 1 MiB |
| 貼上文字、TXT、MD、Markdown、CSV、TSV | 用貼文規則查原文，Markdown 視為純文字。比對 CSV、TSV 指標時會辨識引號包住的紀錄，並保留原文位置。支援 UTF-8、有 BOM 的 UTF-16，以及可無損還原的 Big5 中文。 | 1 MiB |
| JPG、JPEG、PNG、WebP、貼上截圖 | 在本機辨識繁中和英文。請對照原圖修正數字與單位，再按「確認文字並查核」。報告只涵蓋確認過的文字。 | 15 MiB、1,600 萬畫素，長寬各 8,192 像素以內 |

命令列和本機網頁版共用文件擷取與貼文檢查規則。可執行 `hulansiao check report.docx` 或 `hulansiao check figures.xlsx`。雙審只涵蓋擷取到的文字。試算表若把數字放在截圖裡，儲存格就沒有這些數字。遇到偵測出的未讀圖形或嵌入物件時，系統會提示人工核對，無法完成強制雙審。

舊版 PPT、DOC、XLS 請先另存成 PPTX、DOCX、XLSX。第一次使用圖片辨識會從本站載入約 7.4 MiB 的辨識檔案。取消查核會保留文字草稿。

瀏覽器回歸測試在同一篇虛構貼文中找出三項問題，包括同季營收 4,800 萬與 3,900 萬不一致、12／50 誤寫為 60%，以及已停用工具仍被描述為執行中。這組測試無法推估真實報告的準確率。

公開 **AI Demo** 只送出你確認提交的 4 至 1,000 字摘錄。兩輪都用同一款 Gemini Flash-Lite，金鑰留在伺服器。實測一段虛構營收報告，兩輪都指出同一處矛盾。現行上限為每位訪客每日 3 次、全站每日 24 次，以 UTC 換日。Demo 不會更改本機分數與下載報告。即使 AI 額度用完，仍可在分頁內初查。

## 報告沒有列出問題時，如何繼續查證

[開啟瀏覽器檢查器](https://ted-h-com.github.io/hulansiao/?lang=zh-TW#try)。檔內檢查會重算明列的比例和起訖增減幅。例如「從 100 萬增至 120 萬，成長率 50%」的實際增幅為 20%。「證據不足」表示可計分的證據太少，文件真實性仍待查證。PDF 的圖表或掃描頁面可能沒有可讀文字。

1. 在「查證報告中的說法」選取附頁碼、投影片編號或文字位置的原句。最多列出 8 句。也能跳過選檔，直接輸入關鍵字。
2. 先移除個資，保留事件、地點等有辨識度的詞。按下搜尋才會把欄位中的關鍵字送到所選網站。台灣事實查核中心（TFC）使用官網的公開 WordPress 搜尋，網站改版或無法連線時可改用官網站內搜尋。
3. 核對原報告的對象、日期與數字。Google Fact Check Explorer 和 Cofacts 會開啟搜尋結果。vTaiwan 只開啟官網，由你決定貼上什麼。這些搜尋不會改動本機分數或下載檔。

### 在本機服務啟用查核來源

已設定的來源預設只用於新聞。若願意讓指定服務收到簡報、論文或貼文節錄，可在安裝命令列工具後執行下列指令。這個例子只啟用 TFC 站內搜尋，無須金鑰。使用前請確認其他查核來源均未設定。

```sh
HULANSIAO_OFFLINE=0 HULANSIAO_FACTCHECK_REPORTS=1 HULANSIAO_FACTCHECK_SITES=tfc hulansiao check report.pdf
```

報告和貼文最多選出 3 句，略過隱藏投影片、備忘稿、註解與衍生摘要。搜尋線索和網址列在報告說明中，不計分。用 `hulansiao doctor` 檢視設定。離線模式會停用所有查詢。

| 選用設定 | 傳送內容與條件 |
|---|---|
| `HULANSIAO_FACTCHECK_SITES=tfc,mygopen` | 將關鍵字送至所選網站。 |
| `GOOGLE_FACTCHECK_API_KEY` | 以關鍵字查詢 [Google Fact Check Tools](https://developers.google.com/fact-check/tools/api/reference/rest/v1alpha1/claims/search)，限制發表網站為 TFC。索引涵蓋範圍可能不完整。 |
| `COFACTS_APP_SECRET` 或 `COFACTS_APP_ID` | 依 [Cofacts 的要求](https://api.cofacts.tw/) 事先註冊。GraphQL 會收到選出的原文。後端優先用 secret。 |
| `HULANSIAO_VTAIWAN_URL` | 填入[自架核心](https://github.com/g0v/fact-check-core)基底網址，或自管閘道的前綴。只傳第一句至 `/fact-check`，服務可能再轉送給 AI 和 Cofacts。[官方 API](https://check.vtaiwan.tw/) 另需 x402 付款，程式不會簽署付款或重送。自管閘道可產生費用。 |

## 設定

全部都是選用。設定取自環境變數；`.env` 檔只補上環境變數沒有設定的值：`~/.config/hulansiao/.env`，或以 `--env-file` 指定的檔案。工作目錄中的 `.env` 永遠不會被讀取。可從 [`.env.example`](.env.example) 複製開始。

```sh
# 第二階段：gemini | anthropic | openai | openrouter | ollama | none
HULANSIAO_LLM=anthropic
ANTHROPIC_API_KEY=...            # 依名稱讀取，絕不記錄或儲存
HULANSIAO_ANTHROPIC_MODEL=...    # 選用：各供應商的模型覆寫

HULANSIAO_OFFLINE=1              # 完全不做網路查詢
HULANSIAO_AUDIT_TIMEOUT=600      # 每次稽核的秒數上限
COFACTS_APP_ID=...               # 啟用 Cofacts 事實查核比對
HULANSIAO_FACTCHECK_SITES=tfc,mygopen
HULANSIAO_MBFC_CSV=/path/to/your-licensed-export.csv
HULANSIAO_BROWSER_PROFILE=/path/to/chromium-profile   # 需要你本人登入才看得到的貼文
HULANSIAO_HOME=/path/to/data     # SQLite 稽核紀錄與查詢快取
```

LLM 請求會依照環境變數 `HTTPS_PROXY`、`HTTP_PROXY`、`ALL_PROXY` 與 `NO_PROXY` 使用代理伺服器（不讀取 `.env` 檔中的這些變數；在 macOS 與 Windows 上，這些變數都沒設定時改用系統的代理伺服器設定）；loopback 位址上的供應商一律直接連線。只支援 http:// 與 https:// 代理伺服器：SOCKS 代理伺服器會被拒絕，並回報設定錯誤。

`hulansiao doctor` 會顯示目前的設定（只列金鑰名稱）、資料目錄、字型與選用功能。`hulansiao mock-upstream` 提供 LLM 供應商、學術索引與事實查核服務的免金鑰、相容線路格式替身，供示範與測試使用：把 `HULANSIAO_MOCK_UPSTREAM` 指向它即可（被稽核的網頁、程式碼庫複製與 `registry verify` 仍會連到真正的主機）。

選用套件：`ocr`（RapidOCR，辨識截圖文字）與 `browser`（Playwright，供 `--browser-profile` 使用）；`PATH` 上有 `ffmpeg` 時，貼文檢查可以讀取影片畫格。

## 架構

```mermaid
flowchart TD
    cli["cli: check · serve · mcp · history · cache · registry · doctor · mock-upstream"]
    web["web: REST · SSE · WebSocket · UI"]
    mcp["mcp: stdio server, 4 tools"]
    service["service: one audit pipeline · settings · composition"]
    engines["engines: pptx · social_guru · repo · paper · news · adversarial"]
    adapters["adapters: llm · net · store · vision · report · mock_upstream"]
    core["core: models · scoring · router · limits · ports · safe ZIP/XML"]
    cli --> web & mcp & service
    web --> service
    mcp --> service
    service --> engines & adapters
    engines --> core
    adapters --> core
```

相依關係只往下指，每次建置都由 `lint-imports` 強制檢查。引擎只透過 `core.ports` 的介面取用網路、語言模型、OCR、影片畫格、程式碼庫複製與頁面擷取；程式碼庫引擎會自行對所稽核的程式碼庫執行唯讀的 `git`。簡報引擎、核心與報告產生器都能在 Pyodide 中匯入。詳見 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 效能

2027-01-02（UTC）以 `scripts/bench.py` 在 [a9f5432](https://github.com/TED-H-com/hulansiao/commit/a9f5432) 量測，環境為 Linux x86_64、Python 3.12.13、56 顆 CPU。輸入是五個虛構範例，其中 `ozzlewick` 是由 `tests/hulansiao_testkit/repos.py` 建立的 Git 程式碼庫。測試時關閉網路查詢與 AI 複核，每個項目先暖機 2 次，再計時 10 次。

| 項目 | 次數 | 中位數 | 範圍 |
|---|---:|---:|---:|
| 程序內稽核 fixture_pitch_deck_forensics.pptx（暖機後） | 10 | 43.4 ms | 42.5–45.5 ms |
| 程序內稽核 guru_25d_office（暖機後） | 10 | 246.4 ms | 242.0–252.1 ms |
| 程序內稽核 ozzlewick（暖機後） | 10 | 34.9 ms | 26.5–71.6 ms |
| 程序內稽核 paper.pdf（暖機後） | 10 | 6.1 ms | 5.9–6.6 ms |
| 程序內稽核 article.html（暖機後） | 10 | 8.4 ms | 8.3–8.6 ms |
| 產生 HTML 與 Markdown 報告 | 10 | 1.4 ms | 1.4–1.5 ms |
| 產生 PNG 分享卡（1200×630） | 10 | 164.0 ms | 157.8–170.9 ms |
| CLI 啟動：hulansiao --version（新程序） | 10 | 368.1 ms | 362.8–388.7 ms |
| CLI：hulansiao check fixture_pitch_deck_forensics.pptx -f json（新程序） | 10 | 774.9 ms | 764.2–790.2 ms |
| CLI：hulansiao check guru_25d_office -f json（新程序） | 10 | 1158.4 ms | 1141.2–1169.8 ms |
| CLI：hulansiao check ozzlewick -f json（新程序） | 10 | 529.6 ms | 520.1–549.2 ms |
| CLI：hulansiao check paper.pdf -f json（新程序） | 10 | 789.9 ms | 777.7–802.6 ms |
| CLI：hulansiao check article.html -f json（新程序） | 10 | 454.0 ms | 446.3–485.1 ms |

網站的效能區塊會在每次建置網站時，於 GitHub 的執行環境重新量測。要在自己的機器上量測，請在 clone 下來的目錄執行 `uv run python scripts/bench.py`（稽核一份產生的簡報），或傳入要稽核的檔案與資料夾。

## 安全與隱私

hulansiao 把讀到的一切都當成惡意輸入：ZIP 與 XML 部件有大小與壓縮比上限並拒絕 DTD；從被稽核內容取得的每個網址都經過防 SSRF 的抓取器，並鎖定在已驗證的公開位址（透過瀏覽器設定檔擷取的貼文頁面除外：由 Chromium 自行載入該頁面及其引用的所有資源，hulansiao 只擋下指向 `localhost` 或字面上非公開 IP 位址的請求，也不會檢查重新導向之後的網址）；程式碼庫以 https 淺層複製，絕不執行其中任何東西；網頁版只聽 loopback，並檢查 Host、來源與 CSRF。完整清單與私下回報漏洞的方式請見 [SECURITY.md](SECURITY.md)。

## 開發

```sh
uv sync --frozen
scripts/check.sh      # ruff、mypy --strict、匯入規約、死碼、授權、pytest、建置
```

請參考 [CONTRIBUTING.md](CONTRIBUTING.md) 與 [AGENTS.md](AGENTS.md)。測試資料所稽核的人物、公司與金額都是虛構的。只有在測試資料提及真實事物時才會出現真實名稱，例如比對登錄資料的 AI 產品，以及論文測試資料引用的 arXiv 論文與其作者。

## 授權

[MIT](LICENSE)。第三方授權聲明：[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
