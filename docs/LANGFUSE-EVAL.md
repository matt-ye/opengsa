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

## 2026-12-17 首次評測結果

- Groq `qwen/qwen3.8-27b`：欄位正確率 92.9%（有評分 7 題中 6 題全對，
  B12 明確時間題 0.5），平均延遲約 200–380ms，連續三次零錯誤。
  含 prompt injection 樣本未被假指令影響。
- OpenRouter 零價模型（gemma-4-26b／31b `:free`）：上游持續限流，
  多數請求 429；改用 `models` 陣列在五個零價模型間自動 fallback
  （OpenRouter 2026-08-13 API 更新）後再測。
- Langfuse Cloud 已於 2026-11-16 關閉舊 ingestion API（僅剩 score），
  trace 必須走 OTLP `/api/public/otel/v1/traces` 並帶
  `x-langfuse-ingestion-version: 4`；已驗證 traces 與
  `field_accuracy` 分數在後台可見。
- Groq 403 排查：供應商前面的 Cloudflare 會擋 python-urllib 預設
  User-Agent，呼叫時需帶自訂 UA。
- OpenRouter 後續排查：`models` 陣列上限 3 個；gemma 免費模型會把
  token 花在 reasoning 上（max_tokens 300 時 content 為空），提高到
  2000 並 `reasoning.exclude` 後可用性恢復（零錯誤），但欄位正確率
  僅 14.3%、平均延遲約 7.6 秒，遠不如 Groq。
- 結論：OpenGSA 萃取主力用 Groq；OpenRouter 零價模型只適合當
  最後備援，不適合當主力或交叉驗證。
