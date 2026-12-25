# 缺失截止日免費 LLM 受控補抽試點（階段 B-4）

本文件說明 `scripts/backfill_missing_deadlines.py` 與 `.github/workflows/temporal-backfill.yml` 的隱私邊界、免費供應商篩選、試點範圍與人工審查流程。

---

## 1. 為什麼採「12 筆公開來源試點」？

全網探索與批次匯入（PR #134 ~ #176）為確保零外洩風險，`expand_sources.py` 預設將全部自動發現來源標為 `hash_only`。這使得 `source_allowed()` 會擋下所有尚未經核可改標的來源，導致缺失日期（`undetermined`）且可送模型檢查的來源為 0 筆。

2026-12-03 經維護者核可，挑選 **17 筆公開政府／校園／全國性基金會與教育資源**（優先排序含當期年度／報名關鍵字之公告頁，排除任何臺大教務處／研發處等受限網域）於 `data/scan-sources.json` 與 `data/candidates/source-review.json` 升級為 `short_excerpt` 作為受控試點：

1. `discovery-d110a7556f8af0ec9`（`assistance.ncnu.edu.tw`）— 台灣電力與能源工程協會電網人才聯盟獎學金
2. `discovery-d9a614762aa399daf`（`osa.nfu.edu.tw`）— 聯合報系文化基金會新聞／紀念獎學金
3. `discovery-issue-580a5041a60d`（`www.auden.com.tw`）— 2026 耀登炳南大專院校優秀人才獎學金
4. `discovery-dd1d6aadae79b974f`（`www.zlsh.tp.edu.tw`）— 115 學年度桃園市清寒優秀學生獎學金等 6 項
5. `discovery-d45d7fa20454d61e9`（`www.zlsh.tp.edu.tw`）— 艋舺龍山寺 115 學年第一學期獎學金
6. `discovery-dee429838fc77da11`（`www.zlsh.tp.edu.tw`）— 維多利亞實驗高中 116 學年度「夢想一百」助學計畫
7. `discovery-d5590244274281533`（`www.hgsh.hc.edu.tw`）— 育田基金會「2026 癌友家庭子女─育秧獎學金」
8. `discovery-issue-51244b764a0d`（`ifi.immigration.gov.tw`）— 新住民及子女培力與獎助學金計畫
9. `discovery-issue-91df2926e16a`（`edu.law.moe.gov.tw`）— 教育部學產基金低收入戶學生助學金實施要點
10. `discovery-issue-9667793ba586`（`edu.law.moe.gov.tw`）— 幼兒就讀教保服務機構補助辦法
11. `discovery-dc733b1fd06b60b8d`（`glrs.hl.gov.tw`）— 花蓮縣清寒優秀學生獎學金核發要點
12. `discovery-issue-c5e90b00ffff`（`welfare.ntpc.gov.tw`）— 新北市政府急難救助
13. `discovery-d38c03063a5cb2023`（`www.csroc.org.tw`）— 中華民國電腦學會資訊人社會關懷獎學金
14. `discovery-issue-7da91ea93707`（`www.ht.org.tw`）— 行天宮急難濟助
15. `discovery-daf7fac9b00bae084`（`www.you-care.org.tw`）— 大手拉小手助學計畫
16. `discovery-issue-87b38e387dec`（`claude.com`）— Claude Team plan for scientists
17. `discovery-issue-46f3883348e6`（`azure.microsoft.com`）— Azure for Students

其餘所有未列入試點之 `hash_only` 來源與受限校內頁維持嚴格禁外送。

---

## 2. 安全與免費額度護欄

- **免費供應商故障轉移池**：預設 `auto_pool` 啟用維護者確認為免費層的 8 家供應商故障轉移池（`groq` → `gemini` → `cerebras` → `mistral` → `sambanova` → `openrouter` → `siliconflow` → `nvidia`），遇 429 立即切換不重試；亦可手動選 `free_verified` 僅限定 `groq + openrouter`。
- **硬上限**：單輪最多 `15` 個來源（預設 `12`）、`40` 次來源站 HTTP 請求（預設 `30`，每微批 `<= 8` 來源／`<= 20` 請求並追蹤有限官方附件）、`24` 次免費 LLM 推論。
- **逐字引文核驗**：任何 LLM 抽取出的起訖日必須能精準對應到原文短片段並由本地規則再次解析驗證；未通過者一律丟棄，且模型原始長文不入庫、不進 Artifact。
- **試滿 3 次就不再挑**：每個來源記下嘗試次數與當時的版本雜湊（`--attempts`，Actions 用快取在各輪之間保存，只存來源 id、版本雜湊與次數）。同一版內容試滿 3 次仍沒有通過核驗的日期就略過，來源內容改版後重新計算；用 `source_ids` 指名的來源不受限。額度用完或被限流而延後的不算一次。
- **手動觸發、絕不自動改版**：`.github/workflows/temporal-backfill.yml` 不設 `schedule:`，僅由 repo 擁有者手動 `workflow_dispatch`，結果先開立 GitHub Issue「缺失截止日免費 LLM 補抽待審報告」並上傳 `temporal-observations.proposed.json` Artifact，經人工確認後才另開資料 PR 套用。

---

## 3. 本機測試與 Actions 操作

```powershell
# 離線乾跑（0 HTTP / 0 LLM，確認試點清單與 hash_only 擋下數）
python scripts/backfill_missing_deadlines.py --dry-run --output work/tmp-backfill-dry
```

在 GitHub Actions 選擇 **Temporal deadline backfill (free LLM pilot) → Run workflow** 即可執行免費試點並於完成後產出待審 Issue 與提案檔。
