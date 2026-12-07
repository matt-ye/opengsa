# Threads 主題分眾自動排程與 HITL 審核發布設計（階段 D-2d）

本文件說明 `scripts/threads_digest.py` 的主題分眾、雙語氣排版規則、GitHub Issue Human-in-the-Loop（HITL）審核發布流程，以及 Meta Threads API 免費串接與 60 天權杖自動續期方式。

---

## 1. 主題分眾與資料品質閘門

1. **只採計通過查證的來源**：`collect_digest_items()` 排除 `known-hand-authored-candidates.json` 中的手寫卡、待補萃取卡以及 `verification.status == "failed_automated_checks"` 的項目。
2. **雜訊排除與去重**：過濾總表／入口型標題（例如「最新獎助學金總表」、「教育商店」），清除題首編號前綴，並依 `opportunity_id` 與主題詞幹去重（避免同校多筆學雜費減免重複占滿篇幅）。
3. **五類資料主題＋一類公告主題（互不混雜）**：
   - `deadlines`（近期截止提醒）：僅抓未來 **30 天**內有明確截止日之方案；若 0 筆到期則靜默不發，不拿常青項目填版面。
   - `grad`（碩博研究與出國補助）：博士研究、成果獎、國際會議、出國研究與碩博學籍方案，排除純 K-12 與軟體優惠。
   - `undergrad`（大學部獎助與急難支持）：一般大學／大專獎助與急難支持，排除純 K-12、純碩博與軟體優惠。
   - `k12`（國高中職與五專獎助）：獨立分組，不混入大學或研究所清單。
   - `tools`（學生軟體優惠與 AI 算力）：獨立分組，並依 ISO 週次輪播常青精選方案。
   - `announcement`（站台服務與改版公告）：僅供大改版或新服務上線使用。
4. **雙語氣切換、前置識別標籤與版面紀律**：
   - **統一識別首行 `[OpenGSA] #<類型>` 與 API `topic_tag`**：每串第 1 則開頭固定標示 `[OpenGSA]` 與該篇類型標籤（`#近期截止獎助`、`#碩博研究獎助`、`#大學獎助學金`、`#國高中職獎助學金`、`#學生軟體與AI優惠`、`#系統服務公告`）；透過 Threads API 發布時，主文與每則回覆皆統一帶入同一個 `topic_tag` 參數（去掉前導 `#`，遵守 1–50 字元且不含 `.`、`&` 的規則），不需發文後再手動指定主題。
   - **日常資料主題預設 `casual`（學長姐口語提醒）**：嚴格維持 **2～4 則**串文、每則 `≤ 500` 字元；**第 1 則純文字不放任何連結**，中間則條列 `4～5` 筆精選，最後一則統一附對應主題頁連結、合規提醒與話題標籤。
   - **大改版／新服務支援 `formal`（正式資訊快報）**：透過 `--topic announcement` 或 `--tone formal` 啟用結構化更新公告格式。

---

## 2. 自動排程與 GitHub Issue HITL 審核流程（`.github/workflows/threads-digest.yml`）

- **排程設計（臺北時間 UTC+8）**：
  - 每週一 `09:47`（`47 1 * * 1`）：執行 `deadlines`（近期截止提醒）。
  - 每週四 `09:47`（`47 1 * * 4`）：依 ISO 週次自動輪播（`grad` → `undergrad` → `tools` → `k12`）。
  - 每月 1 日、15 日 `11:23`（`23 3 1,15 * *`）：執行 `--refresh-token` 並透過 `OPENGSA_SECRET_ROTATE_TOKEN` 回寫 `OPENGSA_THREADS_ACCESS_TOKEN`。
- **預設 HITL 人工把關門檻**：
  1. 排程預設只建立／更新帶有 `threads-draft` 標籤的 GitHub Issue，不直接對外發帖（若未來確認要改為全自動直發，於 GitHub Repository Variables 設定 `OPENGSA_THREADS_AUTO_PUBLISH=true` 即可）。
  2. 維護者（限 `github.repository_owner`）可在該 Issue 內直接修改 `` ```text ... ``` `` 區塊內容或 `- Threads 主題標籤：\`...\`` 欄位，確認無誤後加上 **`threads-approved`** 標籤。
  3. `publish_approved_issue` job 會檢查 sender 為 repo owner 且 Issue 同時具備 `threads-draft`、尚未有 `threads-published`，接著呼叫 `--publish-from-issue-file` 發布至 Meta Threads，完成後留言附上貼文 ID、將標籤切換為 `threads-published` 並關閉 Issue；若本期決定不發，直接關閉 Issue 即可。

---

## 3. Meta Threads API 免費串接與憑證清冊

- **Meta App 必備 Scope**：`threads_basic`、`threads_content_publish`、`threads_manage_replies`。
- **Repository Secrets**：`OPENGSA_THREADS_USER_ID`、`OPENGSA_THREADS_ACCESS_TOKEN`、`OPENGSA_SECRET_ROTATE_TOKEN`。
- **唯讀檢核**：手動執行 `workflow_dispatch` 選 `action=verify_auth` 可同時驗證 Threads 憑證與 `OPENGSA_SECRET_ROTATE_TOKEN` 對 Secrets API 的存取權，全程不發任何公開貼文。
