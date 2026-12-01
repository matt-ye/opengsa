# OpenGSA 全庫健檢、深度專題分析與永續擴展藍圖（2026-12-01）

> **產出說明**：本報告由 **Gemini** 盤查公開倉庫、GitHub Actions 執行紀錄與建置成品後撰寫，並由 Gemini 開立 PR 建檔（專案維護者：Matt Ye）。  
> **證據紀律**：本文件僅採計本輪實際檢核之倉庫檔案、測試腳本輸出、GitHub Actions 日誌與公開網站檢查結果；外部平台最新未實測之條款或申請進度皆標示為「未確認」。

---

## 1. 專案最新現況快照

- **正式公開站**：`https://opengsa.mattye.dev/`（已取消 `noindex` 與預覽標示）。
- **全庫資料規模**（以 `README.md` 與建置產物實算為準）：
  - **242 筆來源摘要**（239 筆由萃取流程產出 + 3 筆尚未取代之手寫卡：臺大醫學院出國獎學金、ChatGPT 學術研究人員版、ChatGPT Edu），對應 **240 個 `/p/<opportunity_id>/` 獨立方案頁**、sitemap、`robots.txt` 與雙 RSS 頻道（`feed.xml`、`feed-deadlines.xml`）。
  - 類別分布：生活／學費 `151`、研究工具／算力 `25`、博士研究 `21`、急難支持 `17`、成果獎 `9`、境外研究 `8`、國際會議 `6`、聘任入口 `5`。
- **巡檢設定**（`data/scan-sources.json`）：總計 `463` 筆來源（啟用 `215` 筆、停用 `248` 筆）、`245` 個 `allowed_hosts`、`33` 個每週巡檢入口頁（`data/entry-pages.json`）。
- **離線頁面基準測試**：執行 `python scripts/evaluate_pages.py --offline` 通過 **37 / 37（0 regression）**。

---

## 2. 自動排程資源掃描健檢

檢核 `.github/workflows/` 近期執行紀錄與 `status/pipeline.json`（截至 2026-12-01 最新狀態同步提交）：

| Workflow | 排程（臺北時間） | 狀態 | 實測診斷 |
|---|---|---|---|
| `Model catalog` | 週日 09:47 | 正常 | 約 14 秒完成；免費推論池確認為 `groq`（`qwen/qwen3.8-27b`）與 `openrouter`（11 個 `:free` 模型，預設 `google/gemma-4-26b-a4b-it:free`）。NVIDIA 與 SambaNova 預設型號於最新目錄回報 `model_present: false`。 |
| `University discovery` | 週六 10:37 | 運行中但命中待補 | 2026-11-28（run `46136876197`）順利更新 Issue `#130`；目前列出的 4 校入口皆由 `rule` 命中（`model` 0 筆，未下載該輪 artifact 詳細錯誤碼故標「未確認」），另有 16 校未找到或 robots 異常。`#130` 已有 **3 校勾選待開核可 PR**（U033 國立澎湖科技大學、U034 國立勤益科技大學、U047 靜宜大學），U054 慈濟大學尚未勾選。 |
| `Scan public sources`（週二～六） | 每日 09:17 | 表面成功，實際健康率偏低 | 單輪可在 3–4 分鐘內完成並更新 `status/pipeline.json`，但超過七成啟用來源未正常完成抓取／解析（詳見下方狀態分布）。 |
| **`Scan public sources`（週一資料 PR）** | 週一 09:17 | **連續兩週失敗** | 2026-11-23（run `45144894171`）與 2026-11-30（run `46395333940`）均在 `scan` 與 `entry-watch` 成功後，於 `data-pr` job 的 `unittest` 失敗，導致連續兩週無法開立資料 PR。 |

### 確診之 4 項排程與管線根因

1. **週一 `data-pr` 遭 3 支依賴活資料的脆性測試阻斷**：
   - `tests/test_radar_metadata.py`（`test_own_document_timeline_requires_the_same_url_and_revision`）、`tests/test_radar_proposal.py`（`test_new_revision_cannot_reuse_old_chain_events_or_dependent_rules`、`test_same_bytes_allow_explicit_revision_rebinding_without_new_dates`）直接向活庫存 `data/candidates/source-review.json` 搜尋與 `data/source-chains.json` 同 `revision_id` 的紀錄。當週一提案更新了這僅存的少數幾筆版本號後，交集歸零即觸發 `StopIteration`。
   - **修法**：改為以合成測試資料或圖譜節點獨立建構樣本，徹底與線上活庫存脫鉤。
2. **66 筆來源因 PDF 格式未標記而觸發 `unexpected_content_type`**：
   - 最新 `status/pipeline.json` 狀態統計（共 463 筆）：`disabled: 227`、`not_checked: 74`、**`unexpected_content_type: 66`**、`ok: 61`、`http_404: 11`、`selected_body_empty: 8`、`parser_or_request_timeout: 6`、`transport_error: 5`、`required_marker_missing: 3`、`http_500: 1`、`http_403_host_paused: 1`。
   - `scripts/scan_sources.py` 在來源未明寫 `format: "pdf"` 時預設以 `kind = "html"` 檢核 `content-type` 必須包含 `text/html`，導致所有 `.pdf` 連結與校網附件下載連結（如 `?Action=downloadfile`）全數失敗，白白消耗每日 `max_requests: 50` 額度並拖慢第一圈巡檢。
   - **修法**：無顯式 `format` 設定時，依副檔名 `.pdf` 或回應標頭 `application/pdf`／PDF magic bytes（`%PDF-`）自動切換為 `pdf` 解析，並正確維護頂層 PDF 來源的掃描游標。
3. **收件匣 Issue 重複開立 Bug（`#160`、`#161`）**：
   - `scripts/open_data_pr.py` 的 `notify()` 執行 `gh issue list --author app/github-actions`，但實測 GitHub CLI 該參數篩選回傳空陣列 `[]`（實際 JSON 欄位中的 `author.login` 才是 `app/github-actions`），造成每次通知皆重複新建一張「待審資料收件匣」。
   - **修法**：改為取得 `number,title,author` 後於 Python 端核對 `author.login` 是否為 GitHub Actions bot 帳號。
4. **排程模型層缺少 `model_limits` 設定**：
   - `docs/AGENTIC-EXTRACTION-ARCHITECTURE.md` 已指出 `create_model_adapter_from_env` 未帶 `model_limits`，即便未來在核可下啟用模型模式，也會因 `model_capabilities_required` 直接略過。

---

## 3. 五大專題深度分析

### 3.1 獎學金申請時限與學歷萃取品質（優先強化項目）
檢核建置站台內嵌之 242 筆正式上架卡片（`radar-data` 與 `pilot-data`）：
- **明確時程覆蓋率偏低**：
  - `radar-data` 中 `known.deadline` 僅 **22 / 242（9.1%）**、`known.start` 僅 **6 / 242（2.5%）**、`known.year` 僅 **16 / 242（6.6%）**。
  - `steps` 帶有精確 `YYYY-MM-DD` 截止日者僅 **41 / 242（16.9%）**，其中 **35 筆已早於 2026-12-01、未來仍有效者僅 6 筆**；`time_steps` 非空者共 **58 / 242（24.0%）**，多數卡片退化為 `unit_announced` 或 `not_stated`。
- **學歷標記大面積空白**：`eligibility.degrees` 有 **216 / 242（89.3%）為空陣列**（僅 `phd: 23`、`master: 13`，`bachelor` 與 `k12` 均為 `0`），直接影響首頁學歷與 K-12 篩選準確度。
- **優化路徑**：
  1. 解除 PDF `unexpected_content_type` 攔截，讓載有實際辦法與時程的 PDF 進入萃取管線。
  2. 擴大「當期徵件公告 → 法源辦法」的 `linked_revisions` 時間連動（延續 PR #158/#159），讓 `entry-watch` 抓到的年度公告自動帶動辦法卡更新。
  3. 在補齊 `model_limits` 並經核可後，對規則抽不出日期／學歷的 `short_excerpt` 來源啟用「免費 LLM 局部補抽 + 原文逐字 quote 驗證」（嚴守 `hash_only` 絕不外送）。

### 3.2 陌生獎金資源探索（以台灣為第一階段邊界）
- **現況瓶頸**：現行探索僅針對 78 校名冊首頁，對全台逾 140 所大專校院覆蓋尚不完整，且缺乏 22 縣市政府、中央各部會與民間基金會／學會的系統性探索通道。
- **合規擴展策略**：
  1. **結構化公開名冊取代盲爬**：匯入政府資料開放平臺（`data.gov.tw`）全台大專校院完整名冊、教育部圓夢助學網公開分類頁，以及各縣市（教育局／社會局／青年局共 66 個穩定入口）。
  2. **民間基金會與學會轉進 `entry-pages.json`**：將既有的 `docs/ENTERPRISE-SCHOLARSHIP-LANDSCAPE-AND-SOURCE-CHAINS.md` 種子來源逐批檢核後納入週期巡檢。
  3. **免費搜尋 API 週掃**：以關鍵字定期搜尋新設企業／基金會獎學金公告頁，自動整理成待核可探索 Issue（仍由人工勾選確認網域後入庫，不自動將未審網域寫入 `allowed_hosts`）。
  4. **robots 異常替代策略**：依 `AGENTS.md` §2 不繞過；對 `robots` 回 HTML 或錯誤的站點，優先以他校生輔組轉知頁或主管機關公告頁作為合法來源。

### 3.3 國外獎學金探索
- **現況**：全庫出國類方案僅 **14 筆**（`overseas_research: 8`、`international_conference: 6`），幾乎皆為國內出資赴海外；外國政府、國際組織與海外頂尖會議直發給台灣學生的獎助近乎空白。
- **探索策略**：國外資源高度集中於可預期的權威入口（約 60–100 個網域即可覆蓋多數高價值機會）：
  1. **雙邊官方／駐台機構獎學金**（如 Fulbright Taiwan、英國 Chevening、德國 DAAD、日本交流協會 MEXT、歐盟 Erasmus Mundus、法國／瑞士／荷蘭／澳紐韓星官方獎助與教育部公費／百大合作獎學金）。
  2. **國際頂級會議 Student Travel Grant**：將 `data/top-conference-travel-grants.json` 既有清冊擴展並對接官方頁面（涵蓋 CS/AI、生醫公衛、跨領域學會），追蹤每年徵件公告頁。
  3. **全球企業與研究機構博士 Fellowship**（Google、Microsoft Research、Apple、Meta、IBM、NVIDIA 等）。

### 3.4 AI 資源探索（AI for Student / Research / Campus / Academic）
- **現況**：`research_tools` 已有 **25 筆**（地方政府青年 AI 補助、AWS/GCP Research Credits、Azure for Students、GitHub Student Pack/Copilot、Google AI 學生方案、Claude Team for Scientists、ChatGPT 學術版/Edu 等），是極具擴散力的核心板塊。
- **重點缺口**：
  - **國際學術算力與開發工具**：OpenAI Researcher Access Program、Anthropic Academic / Claude for Education、Google TPU Research Cloud (TRC) 與 Vertex/Gemini Academic Grants、NVIDIA Academic Grant、Hugging Face Academic / ZeroGPU、Weights & Biases / Modal / Cursor / Perplexity 教育方案。
  - **本土學術算力與校內授權**：國網中心（NCHC）學術算力申請方案、各大學公開校園授權 AI 工具總覽。
  - **抓取策略**：針對 `robots` 允許但純靜態 HTML 空白的 SPA 頁面（`selected_body_empty`），可於未來導入受控的瀏覽器渲染工具（如 Cloudflare Browser Rendering）；明確回傳 `403` 之網站嚴守不繞過原則，優先改追官方文件／新聞稿或沿用事實紀錄基準模式。

### 3.5 K-12 獎助學金探索
- **現況缺口**：正式庫 `eligibility.degrees` 標記 `k12` 為 **0 筆**（僅靠標題關鍵字可辨識出 9 筆：學產基金、鴻海獎學鯨、善緣慈善會、南投縣出國學習、幼兒教保補助等）。過去調研的 25 筆 K-12 方案於撤下手寫卡後多數尚未經萃取管線重建。
- **補強順序**：
  1. 先修正 `extract_candidates.py` 的學歷推導規則，將高中職、五專、國中、國小、幼兒園、學產基金等關鍵詞正確映射至 `k12`（及 `bachelor`）。
  2. 將 `docs/K12-SCHOLARSHIP-LANDSCAPE-AND-SOURCE-CHAINS.md` 中的中央法定助學（國教署免學費、原民會、農業部、勞動部、退輔會、新住民子女）與大型民間公益基金會（行天宮、家扶、博幼、普仁、至善、富邦、國泰等）公開頁面導入標準萃取管線。

---

## 4. SEO / AEO / GEO 實測診斷與行銷 Skill 評估

### 4.1 建置成品與線上站實測結果
以結構化 SEO/AEO 檢核腳本實測本專案建置產物（首頁 + 240 方案頁 + `404.html`）與線上站 `https://opengsa.mattye.dev`：
- **靜態結構檢核**：**0 error / 30 warn / 252 info**。
  - **`L1-TITLE-LONG`（28 頁 warn）**：部分公告原文標題過長（> 40 字），SERP 易從尾端截斷關鍵資訊。
  - **`L1-TITLE-REPEATED`（2 頁 warn）**：`Adobe Creative Cloud` 等頁面 `<title>` 出現品牌重複字詞。
  - **`L2-BILINGUAL-CONCAT`（241 頁 info）**：頁首／導覽出現中英相鄰字串提醒，可微調空白與標點。
  - **`SITE-AI-CRAWLER-UNSPECIFIED`**：`robots.txt` 未明確區分 AI 檢索爬蟲與訓練爬蟲。
- **線上可操作性檢核**：**0 error / 1 warn / 2 info**。
  - 首頁 HTML 約 67.0KB，其中約 95% 為內嵌樣式、腳本與 JSON 資料，且方案索引摺疊於 `<details>` 內。

### 4.2 高槓桿 SEO / AEO / GEO 優化對策
- **不做無效投資**：不建置 `llms.txt`（Google 官方明示不使用，多項大樣本實測亦顯示搜尋引擎幾乎不抓取）、不新增已停顯之 `FAQPage` schema。
- **真正提升 Google AIO 與 LLM 引擎引用的 5 項措施**：
  1. **確認 Cloudflare AI 爬蟲分流放行**：檢查網域設定是否放行 `OAI-SearchBot`、`PerplexityBot`、`Claude-SearchBot` 等檢索爬蟲（訓練爬蟲可視政策分開控管；`Google-Extended` 維持現有網域決策）。
  2. **串接 Bing Webmaster Tools**：ChatGPT Search 高度依賴 Bing 索引，且 Bing AI Performance 報表是目前唯一回報 AI 引用次數與查詢詞的官方工具；可在 `pages.yml` 部署成功後自動提交更新網址。
  3. **新增靜態 SSR 主題彙整頁與近期截止專頁**：由 `scripts/build_pages.py` 依資料自動生成 `/topics/phd/`、`/topics/ai-student-tools/`、`/topics/overseas-grants/`、`/topics/k12/`、`/topics/emergency-aid/` 及 `/deadlines/upcoming/`。每頁頂段提供 40–60 字核心摘要、統計數量、可直接解析的 HTML `<table>` 比較表與官方來源連結，同時吃下「統計數據 + 來源引用 + 結構化標題」GEO 核心訊號。
  4. **升級 `/p/<slug>/` 方案實體頁**：修正 28 頁過長 `<title>` 與 2 頁重複標題；頁首增加 1 段可獨立摘錄的結論句；補上來源最後核對日（`dateModified`）、原文關鍵引文與「同類別相關方案」內部連結消除孤島頁。
  5. **站外引用池（Earned Media）**：透過每週 Threads 彙整串文與 GitHub 開放資料頁連回站內主題頁，累積社群與第三方引用訊號。

### 4.3 `coreyhaines31/marketingskills` 評估
- **建議策略：精選框架參考，不整包取代現有紀律**。
  - 建議借鏡：`product-marketing-context`（統一全站與社群定位檔）、`programmatic-seo`（設計上述主題／學歷彙整頁結構與防薄內容規範）、`social-content`（設計 Threads 串文鉤子與互動引導）。
  - 保留本專案既有標準：所有 SEO/GEO 技術規格以實證研究為準，中文社群文案保持自然口語、不套用誇大行銷套話。

---

## 5. UI / UX 深度診斷（對照 `felipebasurto/unslop-ui`）

OpenGSA 的主視覺色彩（紙白 `#f6f4ed`、森林綠 `#204c41`、赭紅 `#874625`）具備良好的學術編輯感，但多輪疊代後在 `docs/design/wireframes.html` 累積了數項符合 `unslop-ui` 反模式的介面負擔：

| `unslop-ui` 反模式 | 具體盤點位置（`docs/design/wireframes.html`） | 優化方向 |
|---|---|---|
| **U1 英文大寫眉標 + U2 裝飾序號** | 四分頁標頭 `01 / DISCOVER · ...`～`04 / KNOW YOUR RIGHTS · ...`、權益卡片 `01/02/03` 與 `LEVEL 01–03`、左側篩選 `①～⑥` | 移除純裝飾性的英文眉標與非步驟型序號，保留清楚的中文主標題與分類語意。 |
| **U3 重複副標 + U4 過度教學（Botsplaining）** | 首頁主列表上方堆疊：副標說明 + `mode-note` + 燈號 4 項定義 + `<details>進階檢視` + 8 格六角形情境按鈕 + 手機甘特圖脈動橫幅 `👈 手指左右滑動 👉` | 大幅精簡首屏高度，把操作提示與燈號定義收進 `?` 快速指南或頁尾註記，讓訪客一進站立刻看到獎助項目。 |
| **U5 外洩設計備註** | `互動原型 · 不進行個人資格核定`、正式站仍預設顯示 `合成排程示範` vs `來源草稿＋會議方案` 切換列 | 正式站移除示範模式切換列（改由網址參數如 `?demo=1` 供開發與測試使用）。 |
| **頁首按鈕過載** | 頁首右側並列 6 顆操作按鈕（快速指南、訂閱推播、分享畫面、提供回饋、提供獎助來源、GitHub Star） | 收斂為「四分頁 + 1 主 CTA（提供獎助來源）+ 1 工具／訂閱選單」，把 Star 與回饋整併進選單或頁尾。 |
| **表面裝飾與預設檢視門檻** | 混用多種系統 Emoji 與六角徽章；在未來明確截止日僅 6 筆的現況下預設開啟「甘特圖」，使首屏呈現大量無條帶列 | 統一單色 SVG 圖示；在時程覆蓋率拉升至一定門檻前，預設以「智慧清單（近期截止與可用方案置頂）」呈現，甘特圖聚焦已排程與已收藏項目。 |

---

## 6. 全自動化閉環藍圖與低成本（$0/月）永續資源缺口

### 6.1 目標營運架構

```mermaid
flowchart LR
  A["每週陌生探索<br/>開放名冊＋免費搜尋 API＋ReAct D"] -->|自動更新探索 Issue| B["人工快速勾選核可<br/>(保留合規安全閘門)"]
  B -->|source-approved| C["每日巡檢＋PDF/HTML 雙軌萃取<br/>(規則優先＋免費 LLM 補時程＋原文驗證)"]
  C -->|週一彙整| D["自動開立資料 PR<br/>(人工審閱合併＝上架)"]
  D -->|push main 觸發| E["建置靜態站＋主題/月報頁<br/>＋Bing 索引推播＋雙 RSS"]
  E -->|每週日 / 每月 1 日| F["結構化 Diff＋近期截止篩選<br/>→ 免費 LLM 產製 Threads 週/月報串文"]
  F -->|Meta 官方免費 API| G["草稿 Issue 確認或自動發布<br/>(每 30 天自動刷新 Token)"]
```

### 6.2 Threads 自動發布關鍵實務設計
- **Meta 官方 Threads API**：免費用於發文與串文（每帳號 24 小時上限 250 篇貼文／1,000 則回覆，單則上限 500 字，可用 `reply_to_id` 串接多則清單）。
- **Token 永續機制**：Threads 長效 Token 有效期 60 天，到期未刷新會永久失效。需搭配每月定期執行的 `threads-token-refresh` workflow 呼叫 `refresh_access_token`（`grant_type=th_refresh_token`），並以最小權限 Fine-Grained GitHub PAT 自動更新 Repository Secret。
- **品質與公關防線**：只收錄具明確官方日期且通過原文驗證的方案；建議前一個月先產出貼文草稿至 GitHub Issue 審閱，貼上發布標籤即送出，待時程萃取率穩定後再改為週／月排程直發。

### 6.3 達成全目標還缺少的 4 項資源（皆具免費方案，預估固定月費 $0）

1. **Meta Developer App 與 Threads API 憑證（$0）**：開通 `threads_basic`、`threads_content_publish` 權限，並準備一把僅限本 repo `Secrets: Write` 的 Fine-Grained GitHub PAT 供每 30 天自動刷新 Token（Meta 最新審查與個人測試者權限細則於實作前再核對，目前標「未確認」）。
2. **免費網頁搜尋 API（$0）**：用於全網挖掘新設立的獎學金、AI 學生資源與國外獎助（如 Brave Search API、Tavily API 或 Google Custom Search JSON API 等免費層；開通前須核對當期免費額度與條款，目前標「未確認」）。
3. **Cloudflare Browser Rendering 權限導入 CI（$0 免費額度內）**：僅針對 `robots.txt` 允許抓取、但純 HTML 解析為空（`selected_body_empty`）的動態 SPA 官網讀取渲染後內容，絕不繞過 403 或登入牆。
4. **Bing Webmaster 站點驗證與 CI 推播（$0）**：將 `opengsa.mattye.dev` 納入 Bing Webmaster Tools，於 `pages.yml` 部署完成後推播新／異動頁面並追蹤 AI Performance 引用數據。

---

## 7. 四階段實施路線圖

- **階段 A（緊急止血）**：修復 3 支脆性單元測試、修正 `scan_sources.py` 自動識別 PDF 解決 66 筆 `unexpected_content_type`、修正 `open_data_pr.py` 收件匣重複開立問題。
- **階段 B（萃取質變與補齊版圖）**：補齊 `eligibility.degrees`（解鎖 K-12 與大學部篩選）、打通 `model_limits` 並啟用規則驗證型免費 LLM 時程／學歷補抽、處理 `#130` 已勾選 3 校、導入 K-12 法定入口、AI 學術算力與國外權威獎學金種子庫。
- **階段 C（SEO/AEO/GEO 與 UI/UX 瘦身）**：套用 `unslop-ui` 精簡首頁與頁首、優化預設檢視；`build_pages.py` 新增靜態主題彙整頁與本月截止專頁、修復過長／重複 `<title>`、串接 Bing 推播與確認 Cloudflare AI 爬蟲設定。
- **階段 D（全自動陌生探索與 Threads 週／月報發布）**：接入免費搜尋 API 執行多軌道陌生探索；建立 Threads 週／月報串文自動產製、草稿／直發管線與 30 天 Token 自動續期機制。
