"""Controlled free-LLM backfill workflow for existing programmes missing explicit deadlines.

Only operates on candidates missing concrete dates whose source_metadata AND scan-sources profile
both explicitly allow short_excerpt (and excludes NTU academic/research-affairs hosts).
Only admits providers with confirmed-free pricing policies (groq, openrouter).
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Callable, Iterable, Mapping
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.extract_candidates import DisabledModelAdapter  # noqa: E402
from scripts.providers import PROVIDERS, VERIFIED_PROVIDER_CAPABILITIES  # noqa: E402
from scripts.radar_metadata import known_hand_authored  # noqa: E402
from scripts.review_candidates import candidate_fingerprint  # noqa: E402
from scripts.scan_sources import digest  # noqa: E402
from scripts.temporal_model import (  # noqa: E402
    MODEL,
    TemporalBatchHarness,
    build_provider_pool_from_env,
    install_tokenizer,
    reconcile_verified_claims_to_policy,
    source_allowed,
)
from scripts.temporal_reextract import ROUND_REQUEST_LIMIT, follow_attachments, read, replay, save  # noqa: E402
from scripts.time_policy import validate_temporal_snapshot  # noqa: E402

FREE_VERIFIED_POLICIES = ("user_reported_free", "zero_price_free_only")
MAX_SOURCES_HARD_CAP = 15
MAX_REQUESTS_HARD_CAP = 40
MAX_CALLS_HARD_CAP = 60
DEFAULT_MAX_CALLS = 48
MICRO_BATCH_SIZE = 8
MICRO_BATCH_HTTP_LIMIT = 20
DEFAULT_OUTPUT_DIR = ROOT / "work/temporal-backfill"
DEFAULT_TOKENIZER_PATH = ROOT / "work/tokenizers/qwen3.8-27b.json"
_DATED_ANNOUNCEMENT_RE = re.compile(r"11[456]年|11[456]學年|202[567]|截止|受理|報名|deadline|apply", re.I)
_LAW_TITLE_RE = re.compile(r"辦法|要點|法規|附表")
# 同一個來源、同一版內容，補抽幾次都沒有通過核驗的日期就不再挑它；來源內容改版後重新計算。
ATTEMPT_LIMIT = 3
# 額度用完、被限流而延後的不算一次嘗試：模型根本沒看到這份文件。
_NOT_AN_ATTEMPT_RE = re.compile(r"deferred|exhausted|rate_limited|429")


def confirmed_free_providers(providers: Mapping[str, dict] | None = None) -> tuple[str, ...]:
    """Return provider names whose documented pricing policy is confirmed free."""
    table = PROVIDERS if providers is None else providers
    return tuple(
        name
        for name, spec in table.items()
        if spec.get("inference_policy") in FREE_VERIFIED_POLICIES
        and name in VERIFIED_PROVIDER_CAPABILITIES
    )


def _is_missing_explicit_deadline(candidate: dict, observations: dict | None) -> bool:
    """True when candidate lacks an active non-undetermined observation with a concrete value."""
    records = (observations or {}).get("records") or {}
    rec = records.get(candidate["candidate_id"])
    if not rec or rec.get("status") != "replayed":
        return True
    if rec.get("candidate_sha256") != candidate_fingerprint(candidate):
        return True
    if rec.get("url") != (candidate.get("source_metadata") or {}).get("url"):
        return True
    policy = rec.get("policy") or {}
    if policy.get("submission_mode") == "undetermined":
        return True
    return not any(rule.get("value") for rule in (policy.get("rules") or []))


def read_attempts(path: Path | None) -> dict:
    """Load the per-source attempt ledger; a missing or unreadable file means no history."""
    if not path or not Path(path).is_file():
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _attempts_exhausted(attempts: Mapping[str, dict] | None, candidate: dict) -> bool:
    meta = candidate.get("source_metadata") or {}
    entry = (attempts or {}).get(meta.get("source_id")) or {}
    return entry.get("revision_id") == meta.get("revision_id") and int(entry.get("count", 0)) >= ATTEMPT_LIMIT


def update_attempts(
    attempts: Mapping[str, dict] | None,
    selected: Iterable[dict],
    review_statuses: Mapping[str, list[str]],
    verified_ids: Iterable[str],
    replay_statuses: Mapping[str, dict],
) -> dict:
    """Count one attempt per source that was really tried and produced no verified date."""
    updated = {sid: dict(entry) for sid, entry in (attempts or {}).items()}
    verified = set(verified_ids)
    for cand in selected:
        meta = cand["source_metadata"]
        sid, revision = meta["source_id"], meta.get("revision_id")
        if cand["candidate_id"] in verified:
            updated.pop(sid, None)
            continue
        statuses = review_statuses.get(cand["candidate_id"]) or []
        tried = any(not _NOT_AN_ATTEMPT_RE.search(status or "") for status in statuses) if statuses else (
            (replay_statuses.get(sid) or {}).get("status") == "blocked"
        )
        if not tried:
            continue
        previous = updated.get(sid) or {}
        count = int(previous.get("count", 0)) + 1 if previous.get("revision_id") == revision else 1
        updated[sid] = {"revision_id": revision, "count": count}
    return updated


def _host_sort_key(candidate: dict) -> tuple[int, int, str, str]:
    title = candidate.get("title") or ""
    is_law = bool(_LAW_TITLE_RE.search(title))
    has_date_hint = bool(_DATED_ANNOUNCEMENT_RE.search(title))
    # Prioritize dated-announcement pages ahead of general notices and timeless regulations.
    title_tier = 0 if (has_date_hint and not is_law) else (1 if not is_law else 2)
    host = (urlsplit((candidate.get("source_metadata") or {}).get("url") or "").hostname or "").lower()
    host_tier = 0 if host.endswith(".gov.tw") else (1 if host.endswith(".org.tw") else 2)
    return (title_tier, host_tier, host, (candidate.get("source_metadata") or {}).get("source_id") or "")


def select_missing_deadline_candidates(
    candidates: Iterable[dict],
    profiles: Mapping[str, dict],
    observations: dict | None,
    *,
    hand_ids: set[str] | None = None,
    max_sources: int = 12,
    explicit_source_ids: Iterable[str] | None = None,
    attempts: Mapping[str, dict] | None = None,
) -> dict:
    """Select missing-deadline candidates allowed under source_allowed(), blocking all hash_only.

    Sources already tried ATTEMPT_LIMIT times on the same revision are skipped unless named explicitly."""
    capped_sources = max(1, min(int(max_sources), MAX_SOURCES_HARD_CAP))
    hand = known_hand_authored() if hand_ids is None else set(hand_ids)
    requested = {sid.strip() for sid in (explicit_source_ids or []) if sid.strip()}

    total_missing = 0
    blocked_hash_only = 0
    eligible_by_source: dict[str, dict] = {}
    skipped_after_attempts: set[str] = set()

    for cand in candidates:
        if cand["candidate_id"] in hand:
            continue
        if not _is_missing_explicit_deadline(cand, observations):
            continue
        total_missing += 1
        sid = (cand.get("source_metadata") or {}).get("source_id")
        profile = profiles.get(sid) if sid else None
        if not profile or not source_allowed(cand, profile):
            blocked_hash_only += 1
            continue
        if requested and sid not in requested:
            continue
        if not requested and _attempts_exhausted(attempts, cand):
            skipped_after_attempts.add(sid)
            continue
        eligible_by_source.setdefault(sid, cand)

    ordered = sorted(eligible_by_source.values(), key=_host_sort_key)
    selected = ordered[:capped_sources]
    return {
        "selected_source_ids": [c["source_metadata"]["source_id"] for c in selected],
        "selected_candidates": selected,
        "eligible_total": len(ordered),
        "skipped_after_attempts": sorted(skipped_after_attempts - set(eligible_by_source)),
        "blocked_hash_only_count": blocked_hash_only,
        "total_missing_deadline": total_missing,
    }


def build_free_verified_pool(
    environ: Mapping[str, str] | None = None,
    *,
    provider_pool: str = "auto_pool",
    tokenizer_path: Path | None = None,
    max_calls: int = DEFAULT_MAX_CALLS,
):
    """Build a bounded adapter/pool from user-confirmed free providers or strict free_verified subset."""
    raw_env = dict(os.environ if environ is None else environ)
    capped_calls = max(1, min(int(max_calls), MAX_CALLS_HARD_CAP))
    allowed_free = confirmed_free_providers()
    all_verified = tuple(VERIFIED_PROVIDER_CAPABILITIES.keys())

    choice = (provider_pool or "auto_pool").strip().lower()
    if choice == "auto_pool":
        target_providers = set(all_verified)
        preferred = "auto_pool"
    elif choice == "free_verified":
        target_providers = set(allowed_free)
        preferred = "groq" if "groq" in target_providers else next(iter(target_providers), "")
    elif choice in all_verified:
        target_providers = {choice}
        preferred = choice
    else:
        raise ValueError(f"unsupported_or_unconfirmed_provider_pool:{provider_pool}")

    filtered_env: dict[str, str] = {}
    mode = raw_env.get("OPENGSA_MODEL_MODE", "extract").strip().lower()
    if mode == "off":
        return DisabledModelAdapter(), "off_mode"
    if mode not in ("extract", "audit", "both"):
        raise ValueError(f"invalid_model_mode:{mode}")

    filtered_env["OPENGSA_MODEL_MODE"] = mode
    filtered_env["OPENGSA_MODEL_PROVIDER"] = preferred
    filtered_env["OPENGSA_SILICONFLOW_REGION"] = raw_env.get("OPENGSA_SILICONFLOW_REGION") or "com"

    for pname in target_providers:
        for env_key in PROVIDERS.get(pname, {}).get("key_envs", ()):
            val = raw_env.get(env_key, "")
            if str(val).strip():
                filtered_env[env_key] = str(val).strip()

    tokenizer = None
    if "groq" in target_providers and tokenizer_path is not None:
        has_groq_key = any(filtered_env.get(k) for k in PROVIDERS["groq"]["key_envs"])
        if has_groq_key:
            try:
                install_tokenizer(tokenizer_path)
                from tokenizers import Tokenizer  # type: ignore

                tokenizer = Tokenizer.from_file(str(tokenizer_path))
            except Exception:
                tokenizer = None

    adapter, status = build_provider_pool_from_env(
        filtered_env,
        tokenizer=tokenizer,
        mode=mode,
        max_calls=capped_calls,
    )
    if hasattr(adapter, "adapters"):
        adapter.adapters = [a for a in adapter.adapters if a.provider_name in target_providers]
        adapter.enabled = any(a.enabled for a in adapter.adapters)
    elif getattr(adapter, "enabled", False) and getattr(adapter, "provider_name", None) not in target_providers:
        return DisabledModelAdapter(), "off_provider_policy"
    return adapter, status


def render_issue_markdown(report: dict) -> str:
    """Render sanitized Markdown summary for human review in a GitHub Issue."""
    usage = report.get("model_usage") or {}
    by_prov = usage.get("calls_by_provider") or {}
    prov_text = ", ".join(f"`{k}`: {v}" for k, v in sorted(by_prov.items()) if v) or "無呼叫"
    lines = [
        "# 缺失截止日免費 LLM 補抽待審報告",
        "",
        "由受控免費 LLM 補抽工作流（`scripts/backfill_missing_deadlines.py`）產生，嚴守 `hash_only` 禁外送與僅限免費政策已確認供應商邊界。所有建議規則均須經過逐字引文核驗且經人工審查後，才會併入正式資料。",
        "",
        "## 本輪執行摘要",
        "",
        "| 項目 | 數值 |",
        "|---|---|",
        f"| 模式 | {'`dry_run`（0 HTTP／0 推論）' if report.get('dry_run') else '`backfill`（實測）'} |",
        f"| 供應商池 | `{report.get('provider_pool')}`（{prov_text}） |",
        f"| 缺日期總候選 / 受 `hash_only` 擋下 | {report.get('total_missing_deadline', 0)} / {report.get('blocked_hash_only_count', 0)} |",
        f"| 本輪選出 `short_excerpt` 試點來源 | {len(report.get('source_ids') or [])} / {report.get('max_sources')} |",
        f"| 同一版內容已試滿 {ATTEMPT_LIMIT} 次而略過的來源 | {len(report.get('skipped_after_attempts') or [])} |",
        f"| 來源 HTTP 請求 | {report.get('source_http_requests', 0)} / {report.get('max_requests')} |",
        f"| 免費 LLM 推論次數 | {usage.get('calls', 0)} / {report.get('max_calls')} |",
        f"| 受限原文外送位元組（`hash_only_bytes_sent`） | {usage.get('hash_only_bytes_sent', 0)} |",
        f"| 通過引文核驗並融合至提案數 | {report.get('reconciled_candidates', 0)} |",
        "",
        "## 候選來源明細（僅列短識別與建議欄位，不保存原文長段）",
        "",
        "| `source_id` | 方案名稱 | 模型狀態 | 核驗建議 | 規則重點 |",
        "|---|---|---|---|---|",
    ]
    reviews_by_sid: dict[str, list[dict]] = {}
    for rev_row in (report.get("model_reviews") or []):
        sid_key = rev_row.get("source_id")
        if sid_key:
            reviews_by_sid.setdefault(sid_key, []).append(rev_row)
    replay_by_sid = report.get("replay_statuses") or {}
    for row in report.get("selected_summary") or []:
        sid = row["source_id"]
        title = str(row["title"]).replace("|", "｜")[:48]
        revs = reviews_by_sid.get(sid) or []
        rstat = replay_by_sid.get(sid) or {}
        if report.get("dry_run"):
            status_label = "dry_run_queued"
            claims_count = 0
            claims_desc = "（待實測執行）"
        else:
            claims = [c for rev in revs for c in (rev.get("claims") or [])]
            if any(rev.get("claims") for rev in revs):
                status_label = next(
                    (rev.get("status") for rev in reversed(revs) if rev.get("claims") and rev.get("status")),
                    "model_verified_proposal",
                )
            elif revs and any(rev.get("status") for rev in revs):
                status_label = next(rev["status"] for rev in reversed(revs) if rev.get("status"))
            elif rstat.get("status") == "blocked":
                status_label = f"blocked ({rstat.get('reason') or 'unknown'})"
            elif rstat.get("status") == "replayed":
                status_label = f"replayed ({rstat.get('submission_mode') or 'unknown'})"
            else:
                status_label = "rules_only_or_skipped"
            claims_count = len(claims)
            extracted_vals = rstat.get("extracted_values") or []
            if claims:
                claims_desc = "；".join(
                    f"`{c.get('field_path')}`={c.get('value')}" for c in claims[:3]
                )
            elif extracted_vals:
                claims_desc = "規則抽取：" + "；".join(str(v) for v in extracted_vals[:3])
            else:
                claims_desc = rstat.get("reason") or "無明確日期提案"
            att_stat = rstat.get("attachment_status")
            att_reason = rstat.get("attachment_reason")
            if att_stat:
                att_note = f"附件:{att_stat}" + (f"({att_reason})" if att_reason else "")
                claims_desc = f"{claims_desc}｜{att_note}"
        lines.append(f"| `{sid}` | {title} | `{status_label}` | {claims_count} | {claims_desc.replace('|', '｜')} |")

    lines.extend(
        [
            "",
            "> 本流程不會自動改寫 `main` 或發布網站；請於對應 Actions Artifact 檢視 `temporal-observations.proposed.json` 後另開資料 PR 套用。",
        ]
    )
    return "\n".join(lines) + "\n"


def _merge_replayed_claims(
    state: dict,
    verified_by_candidate: Mapping[str, list[dict]],
) -> int:
    reconciled = 0
    for cid, rows in verified_by_candidate.items():
        rec = (state.get("records") or {}).get(cid)
        if not rec or rec.get("status") != "replayed" or "policy" not in rec:
            continue
        all_claims = []
        block_doc_map = {}
        for r in rows:
            doc_url = r.get("document_url")
            doc_rev = r.get("document_revision_id")
            doc_raw = r.get("document_raw_sha256")
            if doc_url and doc_rev and doc_raw and rec.get("url") and rec.get("raw_sha256"):
                docs = rec.setdefault("documents", [])
                if not any(d.get("url") == doc_url and d.get("revision_id") == doc_rev for d in docs):
                    docs.append(
                        {
                            "url": doc_url,
                            "revision_id": doc_rev,
                            "raw_sha256": doc_raw,
                            "parent_url": rec["url"],
                            "parent_raw_sha256": rec["raw_sha256"],
                            "format": "pdf",
                        }
                    )
            for cl in r.get("claims", []):
                all_claims.append(cl)
                if doc_url and doc_rev:
                    block_doc_map[cl["locator"]] = {"url": doc_url, "revision_id": doc_rev}
        if all_claims:
            rec["policy"] = reconcile_verified_claims_to_policy(
                rec["policy"],
                all_claims,
                rows[0]["source_id"],
                rec["revision_id"],
                block_doc_map=block_doc_map or None,
            )
            reconciled += 1
    return reconciled


def run_backfill(
    output: Path,
    *,
    max_sources: int = 12,
    max_requests: int = MAX_REQUESTS_HARD_CAP,
    max_calls: int = DEFAULT_MAX_CALLS,
    provider_pool: str = "auto_pool",
    attachments: bool = False,
    dry_run: bool = False,
    source_ids: Iterable[str] | None = None,
    attempts_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
    adapter_factory: Callable | None = None,
    replay_fn: Callable = replay,
    follow_attachments_fn: Callable = follow_attachments,
) -> dict:
    """Execute bounded missing-deadline backfill and write report/issue/proposal under work/."""
    out_dir = Path(output).resolve()
    if not out_dir.is_relative_to(ROOT / "work") or out_dir.exists():
        raise ValueError("new_work_output_required")

    capped_sources = max(1, min(int(max_sources), MAX_SOURCES_HARD_CAP))
    capped_requests = max(1, min(int(max_requests), MAX_REQUESTS_HARD_CAP))
    capped_calls = max(1, min(int(max_calls), MAX_CALLS_HARD_CAP))

    bundle = read(ROOT / "data/candidates/source-review.json")
    baseline = read(ROOT / "data/temporal-observations.json")
    config = read(ROOT / "data/scan-sources.json")
    profiles = {s["id"]: s for s in config["sources"]}

    attempts = read_attempts(attempts_path)
    selection = select_missing_deadline_candidates(
        bundle["candidates"],
        profiles,
        baseline,
        max_sources=capped_sources,
        explicit_source_ids=source_ids,
        attempts=attempts,
    )
    selected_cands = selection["selected_candidates"]
    selected_ids = selection["selected_source_ids"]

    out_dir.mkdir(parents=True)
    report: dict = {
        "version": "temporal-backfill-1",
        "observed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dry_run": bool(dry_run),
        "published": False,
        "provider_pool": provider_pool,
        "allowed_free_providers": list(confirmed_free_providers()),
        "max_sources": capped_sources,
        "max_requests": capped_requests,
        "max_calls": capped_calls,
        "source_ids": selected_ids,
        "selected_summary": [
            {
                "candidate_id": c["candidate_id"],
                "source_id": c["source_metadata"]["source_id"],
                "title": c["title"],
                "evidence_mode": c["source_metadata"]["evidence_mode"],
            }
            for c in selected_cands
        ],
        "eligible_total": selection["eligible_total"],
        "skipped_after_attempts": selection["skipped_after_attempts"],
        "blocked_hash_only_count": selection["blocked_hash_only_count"],
        "total_missing_deadline": selection["total_missing_deadline"],
        "source_http_requests": 0,
        "model_status": "dry_run" if dry_run else "off",
        "model_reviews": [],
        "reconciled_candidates": 0,
        "model_usage": {"enabled": False, "calls": 0, "hash_only_bytes_sent": 0},
    }

    if dry_run or not selected_ids:
        save(out_dir / "report.json", report)
        (out_dir / "issue.md").write_text(render_issue_markdown(report), encoding="utf-8")
        return report

    factory = adapter_factory or (
        lambda: build_free_verified_pool(
            environ=environ,
            provider_pool=provider_pool,
            tokenizer_path=DEFAULT_TOKENIZER_PATH,
            max_calls=capped_calls,
        )
    )
    adapter, model_status = factory()
    report["model_status"] = model_status

    harness = TemporalBatchHarness(adapter, checkpoint_path=out_dir / "checkpoint.json")
    harness.pre_batch_hook({"planned_count": len(selected_cands)})
    verified_by_candidate: dict[str, list[dict]] = {}
    review_statuses: dict[str, list[str]] = {}

    def on_document(candidate, blocks, revision, observed, doc_url=None, doc_raw_sha256=None):
        profile = profiles[candidate["source_metadata"]["source_id"]]
        try:
            row = harness.run_source(candidate, profile, blocks, revision)
            if doc_url:
                row["document_url"] = doc_url
                row["document_revision_id"] = revision
                row["document_raw_sha256"] = doc_raw_sha256
        except Exception as err:
            row = {
                "candidate_id": candidate["candidate_id"],
                "source_id": profile["id"],
                "status": "model_review_failed_rules_retained",
                "error_type": type(err).__name__,
                "claims": [],
            }
        report["model_reviews"].append(row)
        review_statuses.setdefault(candidate["candidate_id"], []).append(str(row.get("status") or ""))
        if row.get("claims"):
            verified_by_candidate.setdefault(candidate["candidate_id"], []).append(row)

    combined_records: dict = {}
    combined_batches: list = []
    used_http = 0

    for batch_idx in range(0, len(selected_ids), MICRO_BATCH_SIZE):
        remaining_http = capped_requests - used_http
        if remaining_http <= 0:
            break
        chunk = selected_ids[batch_idx : batch_idx + MICRO_BATCH_SIZE]
        per_chunk_budget = min(MICRO_BATCH_HTTP_LIMIT, remaining_http)
        rules_dir = out_dir / f"batch-{batch_idx // MICRO_BATCH_SIZE}" / "rules"
        state = replay_fn(
            rules_dir,
            source_ids=chunk,
            max_round_requests=per_chunk_budget,
            on_document=on_document,
        )
        used_http += int(state.get("http_requests", 0))
        if attachments and used_http < capped_requests:
            prior_http = int(state.get("http_requests", 0))
            att_budget = min(MICRO_BATCH_HTTP_LIMIT, capped_requests - used_http)
            att_max_round = min(ROUND_REQUEST_LIMIT, prior_http + att_budget)
            if att_budget > 0 and (rules_dir / "temporal-observations.json").exists():
                att_dir = out_dir / f"batch-{batch_idx // MICRO_BATCH_SIZE}" / "attachments"
                att_state = follow_attachments_fn(
                    att_dir,
                    rules_dir / "temporal-observations.json",
                    chunk,
                    max_round_requests=att_max_round,
                    on_document=on_document,
                )
                used_http += max(0, int(att_state.get("http_requests", 0)) - prior_http)
                state = att_state
        combined_records.update(state.get("records") or {})
        combined_batches.extend(state.get("batches") or [])

    aggregate_state = {
        "version": "temporal-replay-1",
        "observed_at": report["observed_at"],
        "http_requests": used_http,
        "model_calls": 0,
        "published": False,
        "batches": combined_batches,
        "records": combined_records,
    }
    reconciled = _merge_replayed_claims(aggregate_state, verified_by_candidate)
    harness.post_batch_hook(report["model_reviews"])

    usage = adapter.usage_summary() if adapter else {"enabled": False, "calls": 0, "hash_only_bytes_sent": 0}
    if usage.get("hash_only_bytes_sent", 0) != 0:
        raise ValueError("restricted_source_leak")

    merged = deepcopy(aggregate_state)
    merged_records = deepcopy(baseline["records"])
    for cid, new_rec in aggregate_state["records"].items():
        old_rec = merged_records.get(cid)
        if (
            old_rec
            and old_rec.get("status") == "replayed"
            and new_rec.get("status") == "blocked"
        ):
            # Never overwrite an existing replayed policy snapshot with transient transport/404 blocks.
            continue
        merged_records[cid] = new_rec
    merged["records"] = merged_records
    merged["baseline"] = {
        "sha256": digest(baseline),
        "previous_round_http_requests": baseline.get("http_requests", 0),
        "note": "Controlled missing-deadline backfill proposal; unchanged records retained.",
    }
    errors = validate_temporal_snapshot(bundle, merged)
    if errors:
        raise ValueError(f"invalid_temporal_proposal:{errors}")

    save(out_dir / "temporal-observations.proposed.json", merged)
    report["source_http_requests"] = used_http
    report["model_usage"] = usage
    report["reconciled_candidates"] = reconciled
    report["replay_statuses"] = {}
    for c in selected_cands:
        rec = combined_records.get(c["candidate_id"]) or {}
        pol = rec.get("policy") or {}
        attempts = rec.get("attachment_attempts") or []
        latest_att = attempts[-1] if attempts else {}
        report["replay_statuses"][c["source_metadata"]["source_id"]] = {
            "status": rec.get("status"),
            "reason": rec.get("reason"),
            "submission_mode": pol.get("submission_mode"),
            "extracted_values": [r.get("value") for r in (pol.get("rules") or []) if r.get("value")],
            "attachment_status": latest_att.get("status"),
            "attachment_reason": latest_att.get("reason"),
            "attachment_url": latest_att.get("url"),
        }
    if attempts_path:
        # 只記來源 id、版本雜湊與次數，不含原文。
        ledger = update_attempts(attempts, selected_cands, review_statuses, verified_by_candidate, report["replay_statuses"])
        Path(attempts_path).parent.mkdir(parents=True, exist_ok=True)
        save(Path(attempts_path), ledger)
    save(out_dir / "report.json", report)
    (out_dir / "issue.md").write_text(render_issue_markdown(report), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--max-sources", type=int, default=12)
    parser.add_argument("--max-requests", type=int, default=MAX_REQUESTS_HARD_CAP)
    parser.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS)
    parser.add_argument(
        "--provider-pool",
        choices=("auto_pool", "free_verified", *VERIFIED_PROVIDER_CAPABILITIES.keys()),
        default="auto_pool",
    )
    parser.add_argument("--source-ids", default="")
    parser.add_argument("--attempts", type=Path, default=None, help="每個來源的嘗試次數紀錄；同一版內容試滿上限就略過")
    parser.add_argument("--attachments", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    explicit = [s.strip() for s in args.source_ids.split(",") if s.strip()] or None
    report = run_backfill(
        args.output,
        max_sources=args.max_sources,
        max_requests=args.max_requests,
        max_calls=args.max_calls,
        provider_pool=args.provider_pool,
        attachments=args.attachments,
        dry_run=args.dry_run,
        source_ids=explicit,
        attempts_path=args.attempts,
    )
    print(
        json.dumps(
            {
                "dry_run": report["dry_run"],
                "selected_sources": len(report["source_ids"]),
                "blocked_hash_only": report["blocked_hash_only_count"],
                "source_http_requests": report["source_http_requests"],
                "model_calls": report["model_usage"].get("calls", 0),
                "reconciled_candidates": report["reconciled_candidates"],
                "published": False,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
