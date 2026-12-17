# Langfuse 模型評測

用 Langfuse 比較確認免費的模型供應商在獎助公告萃取上的欄位正確率、
延遲與 token 用量。2026-12-17 建立。

## 範圍

- 供應商：只用 `data/model-providers.json` 中 `inference_policy` 為
  `user_reported_free`（Groq）或 `zero_price_free_only`（OpenRouter）者。
  其他供應商額度未確認前不呼叫推論，維持 catalog-only。
- 題目：Corpus B 合成樣本中 `evidence_mode=short_excerpt` 者；
  `hash_only` 樣本不送外部模型、也不送 Langfuse。
- 評分欄位：`amount_min`、`amount_max`、`college_deadline`、`student_deadline`
  與黃金標準完全一致才算對，逐題平均。
- 每家每題最多呼叫一次，429 不重試，記錄為錯誤。

## 執行

GitHub Actions 手動觸發 `Langfuse model eval` workflow（僅 repo owner）。
需要的 Secrets：既有的 `OPENGSA_MODEL_API_KEY`／`OPENGSA_OPENROUTER_API_KEY`，
以及 `LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY`（Langfuse 專案 API keys）。
`LANGFUSE_BASE_URL` 可用 repo variable 覆寫，預設 EU 區
`https://cloud.langfuse.com`。

結果在 Langfuse 以 trace + `field_accuracy` score 呈現，dataset 名稱為
`opengsa-corpus-b`；workflow artifact 附 `langfuse-report.json/.md`。

本機離線驗證管線：`python scripts/langfuse_model_eval.py --dry-run`
（mock 輸出，不呼叫任何外部服務）。

## 注意

- Langfuse Cloud 會保存送出的合成公告文字與模型輸出；真實來源原文、
  `hash_only` 內容與個資不得送入。
- 分數只反映合成邊界樣本，不代表真實公告的整體品質。
