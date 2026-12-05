# Threads 週／月報自動產製與發布設計（階段 D-2）

本文件說明 `scripts/threads_digest.py` 的內容品質閘門、串文分則規則，以及 Meta Threads API 免費串接與 30 天權杖自動續期方式。

---

## 1. 資料品質與防洗版閘門

1. **只發通過查證的來源**：`collect_digest_items()` 會排除 `known-hand-authored-candidates.json` 中的手寫卡、待補萃取卡以及 `verification.status == "failed_automated_checks"` 的項目，只整理具備公開官方來源與站內方案頁 `/p/<slug>/` 的正式方案。
2. **依方案去重**：同一 `opportunity_id` 有多份文件（例如辦法與公告）時合併為一筆，優先保留最近的有效截止日。
3. **週／月報雙週期時間窗**：
   - `weekly`（週報）：列出過去 **7 天**新觀測／更新方案，以及未來 **14 天**內截止之方案。
   - `monthly`（月報）：列出過去 **30 天**新觀測／更新方案，以及未來 **45 天**內截止之方案。
4. **空期靜默**：若當期沒有新方案且沒有即將截止項目，`should_publish` 為 `false`、產出 0 則貼文，不洗版。
5. **500 字與串文上限防線**：每則貼文軟上限 `460` 字元、硬驗證 `<= 500` 字元；單次最多 `8` 則串文（超出部分自動於末項補「…其餘 N 項見網站專頁」）。

---

## 2. Meta Threads API 免費串接規格

- **價格**：Meta 官方 Threads API 目前對個人／創作者開發者帳號提供免費發文額度（每 24 小時最多 250 篇主貼文／1,000 則回覆；實作上每次執行最多僅發 1 串 ≤ 8 則）。
- **兩段式發布流程**（`https://graph.threads.net/v1.0`）：
  1. `POST /{user_id}/threads`（`media_type=TEXT`、`text`；第 2 則起帶 `reply_to_id`）取得 `creation_id`。
  2. 短暫等候後 `POST /{user_id}/threads_publish`（`creation_id`）正式送出，取得貼文 ID 作為下一則的 `reply_to_id`。
- **長效 Token 自動續期**：
  - 長效 User Access Token 有效期為 60 天（建立滿 24 小時且未過期即可刷新重設 60 天）。
  - 呼叫 `GET https://graph.threads.net/refresh_access_token?grant_type=th_refresh_token&access_token=...`（CLI 參數 `--refresh-token`）。

---

## 3. 開通自動發布尚須準備的憑證清單（全部免費）

目前系統預設為「僅產生草稿（`work/threads-digest/issue.md` 與 `draft.json`）」，不送出外部貼文。未來要打開自動發布，僅需至 Meta Developers（免費）與 GitHub Settings → Secrets 新增：

1. **Meta App 必備 Scope（3 項）**：
   - `threads_basic`
   - `threads_content_publish`
   - `threads_manage_replies`（串接第 2 則以後回覆必填）
2. **Repository Secrets**：
   - `OPENGSA_THREADS_USER_ID`：Threads 帳號的數字 User ID（或支援 `me`）。
   - `OPENGSA_THREADS_ACCESS_TOKEN`：60 天長效 User Access Token。
   - 若要搭配每 30 天 GitHub Actions 自動刷新並回寫 Secret：另建一把僅授權本 repo `Secrets: Read and write` 的 Fine-Grained GitHub PAT（例如 `OPENGSA_SECRET_ROTATE_TOKEN`）。

---

## 4. 階段 D-2c 自動化發布與定期續期（`.github/workflows/threads-digest.yml`）

- **第一階段（草稿與手動演練）**：
  - 手動觸發 `workflow_dispatch` 時預設 `action=draft`（亦可使用 `dry_run=true` 只產生 artifact 而不發文也不建 Issue），確保排程或憑證尚未確認前不對外送出貼文。
- **第二階段（已接通憑證與自動輪換，階段 D-2c）**：
  - **`verify_auth`**：手動 `action=verify_auth` 僅透過 `python scripts/threads_digest.py --verify-auth` 檢查 `OPENGSA_THREADS_USER_ID` 與 `OPENGSA_THREADS_ACCESS_TOKEN` 是否對應成功，並檢驗 `OPENGSA_SECRET_ROTATE_TOKEN` 對本 repo Secrets 的存取權限，**完全不發出任何貼文**。
  - **定期發布**：每週一 `10:47`（`47 2 * * 1`）與每月 1 日 `11:17`（`17 3 1 * *`）具備兩組 Threads Secrets 時自動以 `--publish` 發送；若尚未齊備或手動改用 `draft`，則自動退回開啟／更新草稿 Issue。
  - **雙週權杖自動續期**：每月 1 日及 15 日 `11:23`（`23 3 1,15 * *`，亦可手動 `action=refresh_token`）執行 `--refresh-token` 並以 `OPENGSA_SECRET_ROTATE_TOKEN` 回寫更新 `OPENGSA_THREADS_ACCESS_TOKEN`，維持 60 天長效權杖不中斷；各 job 權限最小化隔離，`OPENGSA_SECRET_ROTATE_TOKEN` 僅限 `verify_auth` 與 `refresh_token` 取用。
