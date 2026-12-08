# 免費搜尋 API 全網陌生獎助資源探索設計（階段 D-1）

本文件說明 `scripts/discover_web_sources.py` 與 `data/discovery-queries.json` 的安全邊界、免費額度控管、去重邏輯與人工核可進件流程。

---

## 1. 目標與原則

- **補齊 blind spot**：既有 `discover_universities.py` 僅掃描 78 所大專校院名冊首頁；本引擎針對臺灣全國政府／基金會、K-12 各級學生、AI 學術算力與國外獎學金／頂會差旅進行主動探索。
- **不繞過安全閘門**：搜尋引擎找到的新網域與網址，**一律先寫入待審探索清單（`work/web-discovery/issue.md`）**，絕不自動修改 `data/scan-sources.json`（`allowed_hosts` 或 `sources`）、`data/entry-pages.json` 或公開卡片。
- **零成本永續**：只使用免費層額度，不綁定計費呼叫，且在程式層硬性保留超過 60% 的安全緩衝。

---

## 2. 免費搜尋 API 額度契約

| 供應商 | Repository Secret 環境變數 | 官方免費月額度 | 程式硬性月上限 | 預設單輪上限（硬夾上限） | 嚴格省額設定 |
|---|---|---:|---:|---:|---|
| **Tavily Search** | `OPENGSA_TAVILY_API_KEY` | 1,000 credits/月（每月 1 日重置） | **400 / 月** | **12**（最多 16） | 強制 `search_depth="basic"`（1 credit）、`include_answer=false`、`include_raw_content=false`、`include_images=false`，絕不呼叫 `advanced`（2 credits） |
| **SerpApi (Google)** | `OPENGSA_SERPAPI_API_KEY` | 250 searches/月（50/小時） | **80 / 月** | **3**（最多 4） | 固定 `engine="google"`、僅抓第 1 頁（`num<=10`）、依查詢 `locale` 設 `hl/gl` |

### 熔斷與快取記帳
1. **月台帳**：`work/web-discovery/quota-ledger.json` 依臺北時區（`Asia/Taipei`）`YYYY-MM` 計數；跨月自動歸零重新計量。
2. **先檢核再送出**：每次 HTTP 前檢查 `remaining >= 1`，達月上限立即標記 `monthly_quota_cap_reached` 並停止該供應商呼叫。
3. **錯誤即停、絕不重試 429**：遇到 HTTP `401` / `402` / `403` / `429` 立刻暫停該供應商當輪全部後續查詢。
4. **金鑰不落盤**：錯誤訊息（包含 SerpApi GET query string 中的 `api_key`）、JSON 報告與 Issue Markdown 皆經過遮罩處理，絕不含金鑰字串。

---

## 3. 四軌探索設計（`data/discovery-queries.json`）

每週單輪採四軌交錯輪替（cross-track interleaving）並於 `work/web-discovery/state.json` 保存 `cursor`，使每輪少量查詢即可均勻涵蓋四軌：

1. `tw_scholarships`：各部會與縣市政府獎助學金、急難慰助、公益基金會與碩博士論文獎。
2. `k12`：幼兒園免學費／教保補助、國小至高中職五專、學產基金及法定弱勢子女就學補助。
3. `ai_academic`：AI Research Credits / Researcher Access、GPU 算力申請、Student Developer Packs、國網中心與青年 AI 工具補助。
4. `overseas`：駐台機構與外國政府獎學金（Fulbright / Chevening / DAAD / MEXT）、公費留學、頂會 Student Travel Grant 與博士 Fellowship。

### 噪音過濾與去重
- **網址去重**：自動排除已登記於 `data/scan-sources.json`、`data/entry-pages.json`、`data/pilot.json`、`data/candidates/*.json` 與 `data/scan-reviews.json`（含駁回紀錄）的網址，以及先前輪次看過的網址。內部用 `dedupe_url_key()` 比對，忽略 `http`/`https`、`www.`、結尾斜線、`utm_*`/`fbclid`/`gclid` 等追蹤參數與 `#fragment`；對外候選仍輸出 `canonical_url`。
- **方案標題去重**：`program_title_key()` 比對在庫標題、本輪結果與跨輪 `work/web-discovery/state.json` 的 `seen_titles`（保留最近 2000 筆）。泛稱、少於 8 字元的短名與明確不同年度不擋。
- **網域黑名單**（`BLOCKED_HOST_SUFFIXES`）：除社群平台、論壇、購物網站與內容農場外，也排除 `tavily.com`、`substack.com`、`scribd.com`、`getaiperks.com` 等非官方的百科、轉貼與彙整站。
- **摘要揭露**：`issue.md` 摘要列出三類略過筆數：已知／重複網址、重複方案標題、黑名單網域。
- 針對保留的候選網址標註：`[既在白名單]`（主機已於 `allowed_hosts`）或 `[新網域待核可]`。

---

## 4. 人工核可與進件流程

使用者在探索 Issue 勾選 `- [x] Wxxx` 後，依序執行即可轉入現有標準提交流程（與大專校院探索一致）：

```bash
gh issue view <編號> --json body --jq .body > work/web-discovery/issue-body.md
python scripts/discover_web_sources.py --approved work/web-discovery/issue-body.md
python scripts/run_hand_replacement.py --targets work/web-discovery/approved-targets.json --output work/web-discovery/intake
python scripts/run_hand_replacement.py --targets work/web-discovery/approved-targets.json --output work/web-discovery/intake --propose
```

---

## 5. GitHub Actions Workflow 實作（`.github/workflows/web-discovery.yml`）

- **觸發時機**：支援手動 `workflow_dispatch`（可指定 `track`、`providers`、`tavily_cap`、`serpapi_cap`、`dry_run`），以及每週日臺北 `10:17` 例行排程（避開每日 09:17 掃描、週六 10:37 大專校院探索與週日 09:47 型號清單）。
- **最小權限與安全隔離**：
  - 頂層 `permissions: { contents: read }`，`checkout` 設定 `persist-credentials: false`。
  - `discover` job：僅讀取 `OPENGSA_TAVILY_API_KEY` 與 `OPENGSA_SERPAPI_API_KEY`，透過 `actions/cache` 續存 `work/web-discovery/`（保留月額度台帳與輪替游標），並上傳 `report.json` 與 `issue.md`。
  - `issue` job：僅具 `issues: write` 權限、不帶搜尋 API Secret，負責開立「全網陌生獎助資源探索」Issue；若已有開啟中的同名 Issue 且本輪有新候選，改以留言追加，完整保留先前已勾選的項目。
