# Demo 摘錄複核與額度管理

公開頁面只傳送使用者選定並確認送出的 4 到 1,000 字。請先移除個資、未公開財報和金鑰。正式模式會把摘錄交給 Google 的 `gemini-3.5-flash-lite`，每次最多兩次請求，每次至多 1,536 個輸出 token，兩次共用 45 秒期限，無自動重試。瀏覽器不能改模型、指定網址或代送金鑰。公開服務沒有檔案上傳、報告查詢、工具呼叫或額度管理路由。

兩次複核使用同一個模型。第二次獨立尋找可排除疑慮的脈絡，看不到第一次的答覆。只列出兩次都指出相同原文位置和類別的項目，最多三項。矛盾項目要有兩處原文。每項信心上限 0.6，供人工複核，不計入評分。意見不同會另外計數。兩次都沒提出疑慮，仍然無法證明全文正確。任一輪回答不完整、超限或引文無法核對，整次請求就會失敗。

## 用本機模擬服務驗證

在專案目錄執行 `uv sync --frozen`。下列三段各開一個終端機。測試資料庫與正式額度分開。

第一個終端機啟動專案的 Local Mock Upstream。

```sh
uv run --frozen hulansiao mock-upstream --port 8791
```

第二個終端機啟動雙重複核服務。設定 `HULANSIAO_DEMO_MOCK` 後永遠使用模擬憑證，模擬服務停機也不會改用付費服務。

```sh
export HULANSIAO_DEMO_DB="$HOME/.local/share/hulansiao-demo/mock.sqlite3"
export HULANSIAO_DEMO_MOCK=http://127.0.0.1:8791
export HULANSIAO_DEMO_ORIGIN=http://127.0.0.1:8000
uv run --frozen python -m hulansiao.web.demo
```

第三個終端機建置及啟動測試頁。這個快速版本省略瀏覽器本機檔案分析元件。要測整站時移除 `--no-browser-checker`。

```sh
uv run --frozen python scripts/build_site.py --out _site --bench-runs 0 \
  --no-browser-checker --demo-origin http://127.0.0.1:8792
uv run --frozen python -m http.server 8000 --bind 127.0.0.1 --directory _site
```

開啟 <http://127.0.0.1:8000/>，查看額度，輸入一段虛構內容，確認後送出。也可以直接測試下列請求。

```sh
curl -fsS http://127.0.0.1:8792/v1/demo/status
curl -fsS http://127.0.0.1:8792/v1/demo/review \
  -H 'Origin: http://127.0.0.1:8000' -H 'Content-Type: application/json' \
  --data '{"text":"Revenue grew 300% in 2026"}'
```

成功時 `mode` 為 `mock`、`reviews` 為 2，`remaining` 扣一次。模擬結果只用來確認串接流程。只需健康檢查時使用 GET，無須 Origin，也不會呼叫模型。POST 只接受 JSON 物件和單一 `text` 欄位，上限 12 KiB。兩個端點都不接受 Cookie 或查詢參數。

## 部署獨立的 HTTPS 服務

1. 在受控主機以獨立的低權限帳號執行。只為該程序注入專用的 `GEMINI_API_KEY`，另在供應商端限制專案用量。不要把金鑰放入 Pages、Git、前端建置變數、命令列或日誌。直接執行模組時讀程序環境，沒有載入專案 `.env` 的步驟。缺少金鑰時 GET 回傳 `mode=unavailable`，POST 回 503。若供應商拒絕金鑰或停用模型，POST 仍會失敗，狀態端點僅表示已設定。
2. 清除 `HULANSIAO_DEMO_MOCK` 和 `HULANSIAO_DEMO_ORIGIN`，前端來源預設精確限制為 `https://ted-h-com.github.io`。同一網域的其他 Pages 專案也有此 Origin。Origin 能被非瀏覽器程式自行填寫，公開額度有遭耗盡的風險。請搭配入口限流與供應商上限。
3. 一般啟動方式 `python -m hulansiao.web.demo` 只聽本機 8792 且忽略轉送標頭，反向代理後的使用者將共用代理的來源額度。若主機上僅有信任的本機程序，且只有一層直接接收用戶端連線的同機代理，可改用下列方式，讓每個來源分別計算。依照 [Uvicorn 的代理設定](https://uvicorn.dev/settings/) 僅信任本機代理。切勿將 trusted IP 設為萬用字元。

```sh
uv run --frozen uvicorn hulansiao.web.demo:create_demo --factory \
  --host 127.0.0.1 --port 8792 --no-access-log --limit-concurrency 16 \
  --proxy-headers --forwarded-allow-ips 127.0.0.1
```

下列範例適用於專用網域與既有 HTTPS 憑證。在 NGINX 的 `http` 區塊設定[來源限流](https://nginx.org/en/docs/http/ngx_http_limit_req_module.html)，在該站的 `server` 區塊只轉送兩條路由。[轉送標頭](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_set_header)要覆寫成實際連線位址。若前面還有 CDN，需先按該服務的受信任來源清單還原實際位址。不要轉送管理埠 8793、模擬服務 8791 或個人稽核服務。

```nginx
# http
limit_req_zone $binary_remote_addr zone=demo_sources:10m rate=10r/m;

# 以下放在既有的 HTTPS server 區塊內
location ~ ^/v1/demo/(status|review)$ {
    access_log off;
    client_max_body_size 12k;
    client_body_timeout 5s;
    limit_req zone=demo_sources burst=6 nodelay;
    limit_req_status 429;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header Authorization "";
    proxy_set_header Forwarded "";
    proxy_read_timeout 55s;
    proxy_pass http://127.0.0.1:8792;
}
location / { return 404; }
```

4. 在 Pages 建置時設定 `HULANSIAO_DEMO_GATEWAY` 為實際 HTTPS 來源，例如 `https://demo.example.org`，不含路徑或結尾斜線。只提供這個公開網址。重新建置後檢查 GET 顯示正確模式。再用已授權的測試文字驗證兩輪複核。如果沒有公開服務，留空即可關閉前端送出入口。

## 額度與本機管理

正式服務及管理程序須採用相同的本機 SQLite 路徑與環境上限。預設檔案是 `~/.local/share/hulansiao-demo/quota.sqlite3`。可用 `HULANSIAO_DEMO_DB` 指定持久化私有檔案。預設每日受理上限如下。

| 設定 | 預設 | 計量 |
| --- | ---: | --- |
| `HULANSIAO_DEMO_DAILY` | 24 | 全站每日受理次數 |
| `HULANSIAO_DEMO_PER_CLIENT` | 3 | 每個 IPv4 或 IPv6 /64 來源每日受理次數 |
| `HULANSIAO_DEMO_CONCURRENT` | 2 | 共用同一資料庫的同步處理上限 |

每次受理都會先預扣，包含後續超時、上游錯誤與斷線。未受理的額度不足與忙碌請求回 429。保留中的工作跨日仍佔用並行名額，異常停機後最久 75 秒釋放。每日 UTC 00:00 自動重算。資料庫只保存管理設定、預扣紀錄與依日期計算的來源摘要，不保存原文、報告、金鑰或明文 IP。摘要仍屬可連結的資料，請限制資料庫與備份存取。後續成功受理新請求時清除過期且已結束的舊日紀錄。同機多個程序應共用同一個本機資料庫。獨立磁碟上的副本各有自己的上限。

在另一個本機終端機啟動管理程序。以密碼管理器產生 32 到 256 個隨機可見 ASCII 字元的獨立權杖。以下 Bash 範例連到前面的模擬資料庫。正式環境請改成與正式服務相同的檔案與環境上限。

```bash
export HULANSIAO_DEMO_DB="$HOME/.local/share/hulansiao-demo/mock.sqlite3"
unset GEMINI_API_KEY
read -rs -p '管理權杖 ' HULANSIAO_DEMO_ADMIN_TOKEN
export HULANSIAO_DEMO_ADMIN_TOKEN
uv run --frozen python -m hulansiao.web.demo_admin
unset HULANSIAO_DEMO_ADMIN_TOKEN
```

開啟 <http://127.0.0.1:8793/> 並輸入同一個管理權杖。管理介面只允許本機連線，拒絕轉送標頭，不經公開代理。跨主機操作可用 SSH 本機連接埠轉送並維持相同的 8793 埠號。權杖僅在網頁記憶體內供這一頁使用，鎖定或離頁時清除。管理畫面顯示彙總數字，可暫停新請求、調低上限與恢復額度。儲存的限制會跨程序與重新啟動生效。

「重設計數」須輸入 `RESET`。它只重設可調整限額的目前計數，保留當日實際受理量，持續套用環境設定的全站及單一來源硬上限。若已有工作執行中、其他人修改設定、重新整理後有新受理或已跨日，請重新確認再操作。沒有出現更新成功訊息時，先重新整理查明結果。
