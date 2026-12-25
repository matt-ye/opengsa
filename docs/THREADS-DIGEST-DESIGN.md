# Threads 1-3-5 三軌分眾排程與 HITL 審核發布設計（階段 D-2e）

本文件說明 `scripts/threads_digest.py` 與 `.github/workflows/threads-digest.yml` 的主題分眾、雙語氣排版、原生 `topic_tag`、GitHub Issue Human-in-the-Loop（HITL）審核發布流程，以及 Meta Threads API 免費串接與 60 天權杖自動續期方式。

---

## 1. 主題分眾與資料品質閘門

1. **只採計通過查證的來源**：`collect_digest_items()` 排除 `known-hand-authored-candidates.json` 中的手寫卡、待補萃取卡以及 `verification.status == "failed_automated_checks"` 的項目。
2. **雜訊排除與去重**：過濾總表／入口型標題（例如「最新獎助學金總表」、「教育商店」），清除題首編號前綴，並依 `opportunity_id` 與主題詞幹去重（避免同校多筆學雜費減免重複占滿篇幅）。
3. **八類資料主題＋一類公告主題（單串單受眾，互不混類）**：
   - `deadlines`（近期截止提醒）：僅抓未來 **30 天**內有明確截止日之方案。週一排程若開啟 `--allow-deadline-fallback` 且 0 筆即將截止，**整串切換**為 `recent`（近 14 天新收錄精選）或常青 `tools`（學生軟體與 AI 算力），不拿無關項目硬塞 `deadlines`。
   - `recent`（近期新收錄精選）：近 14 天內完成來源查證的新增或更新方案。
   - `grad`（碩博研究與出國補助）：博士研究、成果獎、國際會議、出國研究與碩博學籍方案，排除純 K-12 與軟體優惠。
   - `undergrad`（大學部獎助與急難支持）：一般大學／大專獎助與急難支持，排除純 K-12、純碩博與軟體優惠。
   - `tools`（學生軟體優惠與 AI 算力）：獨立分組，並依 ISO 週次輪播常青精選方案。
   - `overseas`（出國研究與會議補助）：國際會議差旅、千里馬與海外交流專題，對齊 `/topics/overseas-grants/`。
   - `emergency`（急難救助與生活扶助）：突發變故與急難慰問專題，對齊 `/topics/emergency-aid/`。
   - `k12`（國高中職與五專獎助）：獨立分組，對齊 `/topics/k12/`。
   - `announcement`（站台服務與改版公告）：僅供大改版或新服務上線使用。
4. **版面紀律與 Threads 推薦對齊**：
   - **首則不放識別首行**（2026-12-25 起）：第 1 則的第一句就是鉤子，用「你」「我」直接問或點出損失，接著列前 3 項；`[OpenGSA]` 只出現在最後一則的導流行。主題分類由 API 的 `topic_tag` 帶。
   - **原生 `topic_tag` 同步送出**：透過 `sanitize_topic_tag()` 去除 `#` 與不合規字元（限 1～50 字元、排除 `.` 與 `&`），發布時於**主文與每則 `reply_to_id` 回覆**統一帶入同一 `topic_tag`；草稿 Issue 中可透過 `- Threads 主題標籤：\`...\`` 直接覆寫。
   - **獨立可讀的子串結構**：第 2 則明細開頭附單行主題脈絡並採「兩行式＋空行分隔」（使用 `⏰` 與 `▸`，避免過多重複 emoji），第 3 則包含單一主題頁連結、實務申請提醒與開放式互動問句，讓任一則子文單獨被推薦時仍具脈絡。
   - **去罐頭 Hook、結尾提問輪換與手機版面規約**：各資料主題提供 **4 組不同切角的口語開場**與 **3 組具體低門檻的結尾提問**，並依各主題實際排程出現次數（而非共用單一週次）輪換，避免週三／週五輪播主題鎖死在同一句型並降低主題疲勞；**日常第 1 則不放 `http` 連結**是本專案為手機完讀與視覺清潔所採的實作規範，並非 Meta 官方明文規則。

---

## 2. 一、三、五三軌排程與 GitHub Issue HITL 審核流程

- **排程設計（臺北時間 UTC+8）**：
  - **週一 `09:47`（`47 1 * * 1`）**：`tools` / `overseas` 隔週輪播；精選項目裡有 7 天內截止的，主文附一行提醒。
  - **週三 `09:47`（`47 1 * * 3`）**：主力學制軌輪播（單雙週輪流：`grad` ↔ `undergrad`）。
  - **週五 `09:47`（`47 1 * * 5`）**：`overseas` / `tools` 隔週輪播，與週一錯開。`deadlines`、`emergency`、`k12` 不在每週排程裡，要發時手動執行（見文末）。
  - **每月 1 日、15 日 `11:23`（`23 3 1,15 * *`）**：執行 `--refresh-token` 並透過 `OPENGSA_SECRET_ROTATE_TOKEN` 回寫 `OPENGSA_THREADS_ACCESS_TOKEN`。
- **預設 HITL 人工把關門檻**：
  1. 排程預設只建立／更新帶有 `threads-draft` 標籤的 GitHub Issue，不直接對外發帖（若未來確認改為全自動直發，於 Repository Variables 設定 `OPENGSA_THREADS_AUTO_PUBLISH=true` 即可）。
  2. 維護者（限 `github.repository_owner`）可在該 Issue 內直接修改 `- Threads 主題標籤：\`...\`` 與 `` ```text ... ``` `` 區塊內容，確認無誤後加上 **`threads-approved`** 標籤。
  3. `publish_approved_issue` job 會檢查 sender 為 repo owner 且 Issue 同時具備 `threads-draft`、尚未有 `threads-published`，接著呼叫 `--publish-from-issue-file` 發布至 Meta Threads，完成後留言附上貼文 ID、將標籤切換為 `threads-published` 並關閉 Issue；若本期不發，直接關閉 Issue 即可。

---

## 3. Meta Threads API 免費串接與憑證清冊

- **Meta App 必備 Scope**：`threads_basic`、`threads_content_publish`、`threads_manage_replies`。
- **Repository Secrets**：`OPENGSA_THREADS_USER_ID`、`OPENGSA_THREADS_ACCESS_TOKEN`、`OPENGSA_SECRET_ROTATE_TOKEN`。
- **唯讀檢核**：手動執行 `workflow_dispatch` 選 `action=verify_auth` 可同時驗證 Threads 憑證與 `OPENGSA_SECRET_ROTATE_TOKEN` 對 Secrets API 的存取權，全程不發任何公開貼文。

## 準時啟動（`workers/threads-trigger`）

GitHub 的排程實測會晚 5 到 15 小時，所以每週三則草稿由 Cloudflare Worker 的定時觸發在臺北時間週一、三、五 09:47 呼叫 `workflow_dispatch`，依星期帶 `auto_mon`／`auto_wed`／`auto_fri`。Worker 只會啟動「產生草稿」，不會發文。權杖續期仍用 GitHub 自己的排程。

- 部署：在 `workers/threads-trigger/` 執行 `npx wrangler deploy`。
- 密鑰：`npx wrangler secret put GITHUB_TOKEN`，貼上只限本 repo、只有 Actions 讀寫權限的 fine-grained token。權杖不進版控。
- 檢查：`node workers/threads-trigger/test.mjs`。

## 成效彙整與手動產生特定主題

**看哪個主題有人看**：`scripts/threads_insights.py` 從已發布草稿 Issue 的留言取出貼文 ID，讀每則的觀看、讚、回覆、轉發與分享，整理成一張表，最後依主題的主文平均觀看排序。只讀不寫，不發文。

```bash
gh issue list --label threads-published --state all --limit 100 --json number,title,comments > work/threads-published.json
python scripts/threads_insights.py --issues work/threads-published.json
```

- 權杖要有洞察權限：`python scripts/threads_digest.py --verify-auth` 輸出的 `insights_access` 為 `true`。
- 結果預設印在終端機。`work/` 不進版控，成效數字與據此做的主題決策不寫進 repo。

**想發某個不在每週輪播裡的主題**（例如急難、K-12）：Actions 頁 → Threads digest → Run workflow，`action` 選 `draft`、`topic` 選主題。會開一則草稿 Issue，加上 `threads-approved` 才發布。
