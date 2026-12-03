# 缺失截止日免費 LLM 受控補抽試點（階段 B-4）

本文件說明 `scripts/backfill_missing_deadlines.py` 與 `.github/workflows/temporal-backfill.yml` 的隱私邊界、免費供應商篩選、試點範圍與人工審查流程。

---

## 1. 為什麼採「12 筆公開來源試點」？

全網探索與批次匯入（PR #134 ~ #176）為確保零外洩風險，`expand_sources.py` 預設將全部自動發現來源標為 `hash_only`。這使得 `source_allowed()` 會擋下所有尚未經核可改標的來源，導致缺失日期（`undetermined`）且可送模型檢查的來源為 0 筆。

2026-12-03 經維護者核可，先挑選 **12 筆公開政府／全國性基金會／全額獎助方案**（排除任何臺大教務處／研發處等受限網域）於 `data/scan-sources.json` 與 `data/candidates/source-review.json` 升級為 `short_excerpt` 作為受控試點：

1. `discovery-issue-91df2926e16a`（`edu.law.moe.gov.tw`）— 教育部學產基金低收入戶學生助學金實施要點
2. `discovery-issue-9667793ba586`（`edu.law.moe.gov.tw`）— 幼兒就讀教保服務機構補助辦法
3. `discovery-dc733b1fd06b60b8d`（`glrs.hl.gov.tw`）— 花蓮縣清寒優秀學生獎學金核發要點
4. `discovery-issue-51244b764a0d`（`ifi.immigration.gov.tw`）— 新住民及子女培力與獎助學金計畫
5. `discovery-issue-c5e90b00ffff`（`welfare.ntpc.gov.tw`）— 新北市政府急難救助
6. `discovery-d38c03063a5cb2023`（`www.csroc.org.tw`）— 中華民國電腦學會資訊人社會關懷獎學金
7. `discovery-issue-7da91ea93707`（`www.ht.org.tw`）— 行天宮急難濟助
8. `discovery-daf7fac9b00bae084`（`www.you-care.org.tw`）— 大手拉小手助學計畫
9. `discovery-d110a7556f8af0ec9`（`assistance.ncnu.edu.tw`）— 台灣電力與能源工程協會電網人才聯盟獎學金
10. `discovery-d9a614762aa399daf`（`osa.nfu.edu.tw`）— 聯合報系文化基金會新聞／紀念獎學金
11. `discovery-issue-87b38e387dec`（`claude.com`）— Claude Team plan for scientists
12. `discovery-issue-46f3883348e6`（`azure.microsoft.com`）— Azure for Students

其餘所有未列入試點之 `hash_only` 來源與受限校內頁維持嚴格禁外送。

---

## 2. 安全與免費額度護欄

- **僅限確認免費供應商**：依 `data/model-providers.json` 的 `inference_policy`，只允許 `user_reported_free`（`groq`）與 `zero_price_free_only`（`openrouter`）進入免費供應商池，其餘計費狀態未明之供應商即使設有 Secret 也不會被本工作流載入。
- **硬上限**：單輪最多 `15` 個來源（預設 `12`）、`40` 次來源站 HTTP 請求（預設 `30`，每微批 `<= 8` 來源／`<= 20` 請求並追蹤有限官方附件）、`24` 次免費 LLM 推論。
- **逐字引文核驗**：任何 LLM 抽取出的起訖日必須能精準對應到原文短片段並由本地規則再次解析驗證；未通過者一律丟棄，且模型原始長文不入庫、不進 Artifact。
- **手動觸發、絕不自動改版**：`.github/workflows/temporal-backfill.yml` 不設 `schedule:`，僅由 repo 擁有者手動 `workflow_dispatch`，結果先開立 GitHub Issue「缺失截止日免費 LLM 補抽待審報告」並上傳 `temporal-observations.proposed.json` Artifact，經人工確認後才另開資料 PR 套用。

---

## 3. 本機測試與 Actions 操作

```powershell
# 離線乾跑（0 HTTP / 0 LLM，確認試點清單與 hash_only 擋下數）
python scripts/backfill_missing_deadlines.py --dry-run --output work/tmp-backfill-dry
```

在 GitHub Actions 選擇 **Temporal deadline backfill (free LLM pilot) → Run workflow** 即可執行免費試點並於完成後產出待審 Issue 與提案檔。
