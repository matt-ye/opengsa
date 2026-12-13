# 規劃與待辦

最後更新：2026-12-07。做完的項目移到對應的 PR 或查核紀錄，這裡只留還沒做的。最新全庫健檢與四階段擴展藍圖見 [docs/audits/health-and-expansion-roadmap-2026-12-01.md](audits/health-and-expansion-roadmap-2026-12-01.md)（由 Gemini 盤點建檔）。

## 管線實作不變量（跨 session 開發必讀，2026-12-07，PR #200）

1. **`data/scan-sources.json` 的 `enabled` 預設為 `True`**：早期來源允許省略 `"enabled"`。任何讀這個檔的腳本與測試（如 `scripts/scan_sources.py`、`scripts/temporal_model.py` 的 `source_allowed()`、`tests/test_temporal_backfill.py`）一律用 `.get("enabled", True)`，不可寫成 `not prof.get("enabled")`；否則沒有該鍵、又是 `short_excerpt` 的來源在重掃轉為可用時，會讓測試失敗。
2. **共用傳輸層 `node_get` 的逾時契約**：
   - `scripts/http_get.cjs` 同時有 20 秒 socket 閒置逾時和 20 秒總牆上時間逾時（`hardTimer`），逾時一律在 stderr 寫 `request_timeout`。
   - `scripts/scan_sources.py` 的 `node_get()` 把 `subprocess.TimeoutExpired` 和逾時 stderr 統一拋成 `ScanError("transport_timeout")`。
   - `Fetcher.get()` 遇到 `transport_timeout` 立即暫停該主機（`transport_timeout_host_paused`），不重試。
   - 新的呼叫端要捕捉 `ScanError` 並辨識 `"transport_timeout"`（參考 `scripts/close_source_verification.py`、`scripts/verify_candidate_sources.py`、`scripts/verify_university_roster.py`），不能只靠外層的 `except subprocess.TimeoutExpired`。
3. **探索與建卡的雙層去重**：
   - **全網探索**（`scripts/discover_web_sources.py`）：排除 `tavily.com`、`substack.com`、`scribd.com`、`getaiperks.com`。`dedupe_url_key()` 比對時忽略 `http`/`https`、`www.`、結尾斜線、`utm_*`/`fbclid`/`gclid` 等追蹤參數與 `#fragment`，已知網址包含 `data/pilot.json`。`program_title_key()` 加跨輪的 `seen_titles` 過濾同方案標題（泛稱與少於 8 字元不擋，明確不同年度不誤殺）。
   - **提案合併**（`scripts/propose_radar_update.py`）：`distinct_named_cards(cards, existing=...)` 依官網層級排優先（`.gov.tw` > `.org`／`.org.tw` > `.edu.tw` > 其他，同層級網頁優先於附件），再比對在庫的流程卡（`data/candidates/source-review.json`）；年度明確不同的不算重複。跨站只認完全相同的專有詞幹（至少 10 字元且非泛稱，記為 `same_program_cross_site`）。比對時一定要排除手寫卡、手寫卡網址和本輪替換的網址／ID。被擋的項目列在 `summary["dropped_not_distinct"]`，跨站或比到在庫卡時附 `duplicate_of`。
   - **已知的保守邊界**：民國年與西元年不換算；官方換了新網址但標題和年度沒變時，新版會進 `dropped_not_distinct`，由人工處置。

## 階段 B～D：萃取品質、探索版圖、GEO/UI 優化與社群自動分發（規劃）

- **階段 B（萃取與版圖）**：
  - 全教育階段 7 級 `eligibility.degrees` 規格、萃取器、靜態頁與前端標籤已完成統一（PR #164）；既有來源摘要於後續重掃／重萃時自動補齊學歷欄位。
  - `create_model_adapter_from_env()` 已串接已核對之免費模型能力規格（`model_limits`）與保守 token 估算器，未驗證模型仍預設拒絕呼叫（PR #165）。
  - 階段 B-3 已擴充 `labelled_date_clause()` 與英文／擴充中文截止日與區間解析、將 `data/discovery-queries.json` 擴充至 32 組四軌查詢（PR #174）。
  - Issue `#130` 已勾選之澎科大 U033、勤益 U034、靜宜 U047 與慈濟 U054（`www.tcu.edu.tw`）已納入 `allowed_hosts` 與 `data/entry-pages.json`；Issue `#172` 兩批（2026-12-02 內文、2026-12-06 留言）共勾選 108 筆：PR #176 已把內文批 7 筆勾選網址登記為來源並由其子頁產出 32 張卡；核可 PR（data/issue-172-intake）再登記 67 筆為啟用來源（新增 39 個 `allowed_hosts`），卡片待排程掃描產出；其餘 34 筆排除（黑名單／共用主機／非官方彙整站、robots 不允許或無法判讀、403 或連不上、同頁重複），清單見該 PR。
  - 後續擴展：啟用受控免費 LLM 局部補抽提升明確截止日覆蓋率，並持續透過 `Web source discovery` 擴充 K-12 法定／基金會、AI 學術算力與國外雙邊／頂會獎學金（Issue `#172` 第 151 筆以內未勾選或後續排程發現項目待續）。
- **階段 C（SEO/AEO/GEO 與 UI 瘦身）**：
  - 階段 C-1 已於 `build_pages.py`／`build_site.py` 修復全站過長與重複 `<title>`、新增 6 個靜態主題／近期截止專頁，並補齊方案頁 `dateModified`、首段結論與相關方案內部連結（PR #166）。
  - 階段 C-2 已依 `unslop-ui` 原則清除裝飾性英文大寫眉標、非步驟序號與無限脈動動畫，將燈號說明收進折疊面板並於正式站預設隱藏原型切換列（PR #169）。
  - 階段 C-3 已完成部署後 Bing Webmaster URL 自動提交（PR #171、`BING_WEBMASTER_API_KEY`）與網站根目錄 `BingSiteAuth.xml` 所有權驗證部署（PR #175）。
  - 後續項目：確認 Cloudflare AI 爬蟲分流與觀察 Google/Bing 索引覆蓋成效。
- **階段 D（陌生探索與 Threads 自動發布）**：
  - 階段 D-1 已完成免費搜尋 API（`OPENGSA_TAVILY_API_KEY`／`OPENGSA_SERPAPI_API_KEY`）四軌探索引擎（PR #167）與 `.github/workflows/web-discovery.yml` 排程／手動工作流（PR #168）。
  - 階段 D-2 已完成 `scripts/threads_digest.py` 週／月報串文自動產製／兩段式 API 發布客戶端（PR #170）與純草稿 Issue 版 `.github/workflows/threads-digest.yml` 排程工作流（PR #173）。
  - 後續項目：待 Meta Developers 帳號完成驗證並備齊憑證（`OPENGSA_THREADS_USER_ID`、`OPENGSA_THREADS_ACCESS_TOKEN`）後，再啟用自動發文與 30 天 Token 續期。

## 已定案的決定（2026-11-10）

- **第 2 階段先做 54 所沒有卡的學校**：78 校名冊中目前沒有任何卡片的 54 校先探索，已有卡的 24 校之後再處理。設計見 [docs/UNIVERSITY-DISCOVERY-DESIGN.md](UNIVERSITY-DISCOVERY-DESIGN.md)。
- **ReAct D（找入口頁）先試模型版本，失敗時退回關鍵字規則**。模型只看連結文字和頁面標題，不送內文。
- **探索預算每輪 100 次請求**，另外算，不吃每日巡檢的 50 次。
- **核可流程**：使用者在 Issue 勾選要加入的網域後，由代理開核可 PR（把網域加進 `allowed_hosts`、入口頁設為來源），使用者再合併。
- **取消「生輔組只能人工查核」的舊規定**：生輔組頁面和其他來源一樣，依 robots 與白名單規則處理；robots 不允許的路徑仍然不抓。

## 已定案的決定（2026-11-09）

- **審核節奏**：資料 PR 每週彙整一次。週一那輪開 PR，內容是整週累積的待審；週二到週六只掃描。
- **每輪上限**：變動文件 10 份、待審 60 份。原為 5 份與 24 份。
- **陌生來源探索**：先做全台大專校院，之後再做縣市社會局、部會與基金會。
- **模型**：列入規劃，用來練習「提高專案適應性」的方法。原則如下：
  - 規則優先，模型只補規則做不到的地方。
  - 模型的輸出都要經過規則驗證；出處對不上原文就丟掉。
  - 只用免費額度的模型池（`auto_pool`），每輪有呼叫上限。
  - 只能看 `hash_only` 原文的來源，原文一律不送出。
  - 開啟前先用評測集量準確度。

## 第 0 階段：穩定運行（這週）

- **觀察排程**：每天看一次。週一那輪要確認三件事：資料 PR 有開出、`status/` 狀態檔有寫入、收件匣 #116 有通知。
- **巡檢第一圈**：上限調到 10 之後，第一圈約 20 輪，以每週 6 輪計約 3–4 週。

## 第 1 階段：品質收尾（1–2 週）

萃取與資料：

- **FAOS 時程規則**：`faos-agency-months`、`faos-ntu-paper-days` 已撤下，等重新核對。
- **同一方案的多份文件**：例如輔仁不利處境助學金的公告和辦法，現在各成一張卡。改用頁面之間的連結關係（公告連到辦法）歸成同一方案，不靠標題比對。
- **評測集持續擴充**：每次抽查確認過的頁面都加進 `data/eval/page-expectations.json`。改萃取規則前後各跑一次 `scripts/evaluate_pages.py`。

模型（階段 1 的後續，仍是離線實驗，不接排程）：

- **階段 1 結果**：標題選擇節點的第一次實驗已完成（PR #125），整體不比規則好，不全面開啟；結果與原因見 [docs/AGENTIC-EXTRACTION-ARCHITECTURE.md](AGENTIC-EXTRACTION-ARCHITECTURE.md) 第 6 節。
- **標題節點第二版**：只在規則選到的標題看起來像單位名稱或口號時才呼叫模型，規則標題可用時不准回答「都不是」；腳本要跟轉址（第一版讀到 Azure 的轉址頁）。
- **案例紀錄格式**：把每次「規則錯、模型對」的案例記成固定格式，用來找出該叫模型的條件、再寫回規則和評測集。
- **接上 `model_limits`**：讓 adapter 從 `status/model-catalog.json` 和 `data/model-providers.json` 取得各家限制。

## 第 2 階段：陌生來源探索——全台大專校院（實作中）

設計與已確認的決定見 [`UNIVERSITY-DISCOVERY-DESIGN.md`](UNIVERSITY-DISCOVERY-DESIGN.md)。

- **已實作**（`scripts/discover_universities.py`、`university-discovery` workflow）：
  - 對象是名冊中還沒有卡的 54 校。
  - 每校先跑模型版本（ReAct D），再跑關鍵字規則；模型沒找到或失敗時用規則的結果。
  - 入口頁要通過確認才算數。結果寫進「大專校院獎助入口探索」Issue 的勾選清單。
- **下一步**：
  - 2026-11-10 第一次手動執行：14 校中 7 校找到入口頁（模型 2、規則 5），結果在 #130。有 7 校的模型呼叫回 HTTP 錯誤；已改成記錄狀態碼，遇到 429 這一輪就停用模型。下一輪要看錯誤原因。
  - 54 校都跑完後，比較模型與規則的找到率與正確率，決定之後以哪條為主。
  - 第一批勾選（7 校）已開成資料 PR #134，只收 2 張卡。之後勾選的學校照設計文件第 5 節的步驟開資料 PR。
  - 入口頁每週巡檢（設計文件 5.1）：第一次在週一排程跑，要看新方案有沒有併進資料 PR、請求數多少。
  - 新網站的卡先抽查，再加入評測集；用 `not_card_reason` 統計看新網站多半卡在哪一關。
  - 2026-11-11 用 #134 的 13 個入口頁查不成卡的原因（PR #136）：主因是探索給入口頁的類別是卡片類別 `living_tuition`，不是來源類別 `living`，學校頁放寬的標題與申請對象規則都沒套上。改正後同一批頁面通過提案過濾的卡從 8 張變 19 張；另加往年公告、審查結果公告、接受捐贈作業要點、「…最新公告」列表頁、表單下載頁的規則，以及去掉標題前的處室名稱。5 個入口頁已加進評測集。
- **還沒做**：名冊擴充到全台大專校院（要先查證教育部名錄的資料集）；之後再擴到縣市社會局、相關部會與基金會。

## 第 3 階段：審核效率（第 2 階段之後）

- **單張卡駁回**：已實作（PR #137）。在資料 PR 留言 `/reject <卡片 id> [問題來源] <原因>`，由 `reject-command.yml` 寫進 PR 分支的台帳，網站不顯示那張卡；PR 說明列出卡片代號。限制是駁回後要在當週合併，週一的新提案會覆蓋分支。之後可以讓週一的提案沿用 PR 分支上還沒合併的駁回。
- **週報摘要**：每週那份資料 PR 的說明由結構化差異產生，列出新增幾張、更新幾張、各來自哪些網站、哪些欄位有變。
- **模型輔助（可選）**：請模型標出值得人工細看的卡，例如金額或截止日跟上一版差很多。只用結構化差異，不送原文。

## 第 4 階段：模型修正迴圈（等標題節點第二版量測有結果）

- **觸發條件**：規則讀到頁面卻沒成卡，而且原因是 `title_not_a_program` 或 `no_eligibility_sentence`。
- **做法**：請模型提出標題和資格，必須附上原文出處；接著照樣跑 `verify_candidates`，沒過就丟掉。
- **節省呼叫**：依內容雜湊快取，內容沒變就不再呼叫。每輪有呼叫上限，用量記在 `model-usage.json`。
- **開啟條件**：先在評測集上離線量準確度，達標才接進排程。使用者決定開啟時機。

## 其他

- **狀態檔格式比較**：約 2026-12-08 比較 CSV 和 JSON 兩種狀態檔，回報哪一種比較好用。
- **最後一張手寫卡**：臺大醫學院醫學生出席國際會議及海外實習服務交換獎學金。方案名稱只出現在選單，使用者決定保留。
- **agentic skill**：把「找來源→重跑→抽查→開 PR」包成一個 skill。
- **不成卡原因的統計**：排程掃描的報告也列出各原因的數量，現在只有整批重跑和民眾提交才有。
