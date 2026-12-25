"""Offline unit tests for scripts/backfill_missing_deadlines.py and temporal-backfill.yml."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import backfill_missing_deadlines
from scripts.extract_candidates import DisabledModelAdapter
from scripts.review_candidates import candidate_fingerprint
from scripts.temporal_reextract import read, replay, save

ROOT = Path(__file__).resolve().parents[1]

EXPECTED_DATED_PILOT_IDS = {
    "discovery-d110a7556f8af0ec9",
    "discovery-d9a614762aa399daf",
    "discovery-issue-51244b764a0d",
    "discovery-issue-580a5041a60d",
    "discovery-dd1d6aadae79b974f",
    "discovery-d45d7fa20454d61e9",
    "discovery-d5590244274281533",
    "discovery-de353dc9afe64126c",
    "discovery-db63c3469507f7fb9",
    "discovery-dd1d73643a940d42a",
    "discovery-d43fc410a0da128c1",
    "discovery-dd9aa03af8249f283",
    "discovery-d39290f7ac0b9e418",
    "discovery-issue-591f42bdb1a0",
    "discovery-dd006890a65479978",
    "discovery-d499794bfaf2679e8",
    "discovery-d8c821029453648f2",
    "discovery-d11f1efff6e6bd621",
}

EXPECTED_PILOT_IDS = EXPECTED_DATED_PILOT_IDS | {
    "discovery-issue-91df2926e16a",
    "discovery-issue-9667793ba586",
    "discovery-dc733b1fd06b60b8d",
    "discovery-issue-c5e90b00ffff",
    "discovery-d38c03063a5cb2023",
    "discovery-issue-7da91ea93707",
    "discovery-daf7fac9b00bae084",
    "discovery-issue-87b38e387dec",
    "discovery-issue-46f3883348e6",
}


class TemporalBackfillTests(unittest.TestCase):
    def test_pilot_selection_matches_remaining_short_excerpt_and_prioritizes_dated(self):
        bundle = read(ROOT / "data/candidates/source-review.json")
        obs = read(ROOT / "data/temporal-observations.json")
        cfg = read(ROOT / "data/scan-sources.json")
        profiles = {s["id"]: s for s in cfg["sources"]}

        selection = backfill_missing_deadlines.select_missing_deadline_candidates(
            bundle["candidates"],
            profiles,
            obs,
            max_sources=15,
        )

        self.assertGreaterEqual(selection["eligible_total"], 15)
        self.assertEqual(len(selection["selected_source_ids"]), 15)
        self.assertGreaterEqual(selection["blocked_hash_only_count"], 38)
        self.assertGreaterEqual(
            selection["total_missing_deadline"],
            selection["eligible_total"] + selection["blocked_hash_only_count"],
        )

        from urllib.parse import urlsplit
        from scripts.temporal_model import source_allowed

        for cand in bundle["candidates"]:
            if not backfill_missing_deadlines._is_missing_explicit_deadline(cand, obs):
                continue
            sid = cand["source_metadata"]["source_id"]
            prof = profiles.get(sid)
            host = (urlsplit(cand["source_metadata"]["url"]).hostname or "").lower()
            if "ntu.edu.tw" in host or not prof or not prof.get("enabled", True):
                self.assertFalse(source_allowed(cand, prof) if prof else False, sid)
                self.assertNotIn(sid, selection["selected_source_ids"])
        for cand in selection["selected_candidates"]:
            sid = cand["source_metadata"]["source_id"]
            self.assertTrue(source_allowed(cand, profiles[sid]), sid)

    def test_sources_tried_three_times_on_the_same_revision_are_skipped_until_the_page_changes(self):
        bundle = read(ROOT / "data/candidates/source-review.json")
        obs = read(ROOT / "data/temporal-observations.json")
        profiles = {s["id"]: s for s in read(ROOT / "data/scan-sources.json")["sources"]}
        select = backfill_missing_deadlines.select_missing_deadline_candidates
        first = select(bundle["candidates"], profiles, obs, max_sources=1)["selected_candidates"][0]
        sid, revision = first["source_metadata"]["source_id"], first["source_metadata"]["revision_id"]

        tried = {sid: {"revision_id": revision, "count": 3}}
        skipped = select(bundle["candidates"], profiles, obs, max_sources=15, attempts=tried)
        self.assertNotIn(sid, skipped["selected_source_ids"])
        self.assertIn(sid, skipped["skipped_after_attempts"])
        # 兩次還沒到上限；內容改版（版本雜湊不同）重新計算；指名要跑的不受限。
        for attempts in ({sid: {"revision_id": revision, "count": 2}}, {sid: {"revision_id": "older", "count": 9}}):
            self.assertEqual(select(bundle["candidates"], profiles, obs, max_sources=1, attempts=attempts)["selected_source_ids"], [sid])
        named = select(bundle["candidates"], profiles, obs, max_sources=1, attempts=tried, explicit_source_ids=[sid])
        self.assertEqual(named["selected_source_ids"], [sid])

    def test_attempts_count_real_tries_only_and_reset_on_success_or_new_revision(self):
        update = backfill_missing_deadlines.update_attempts
        cand = lambda cid, sid, rev: {"candidate_id": cid, "source_metadata": {"source_id": sid, "revision_id": rev}}
        selected = [cand("c-tried", "s-tried", "r1"), cand("c-quota", "s-quota", "r1"), cand("c-blocked", "s-blocked", "r1"),
                    cand("c-ok", "s-ok", "r1"), cand("c-changed", "s-changed", "r2"), cand("c-unreached", "s-unreached", "r1")]
        before = {"s-tried": {"revision_id": "r1", "count": 2}, "s-ok": {"revision_id": "r1", "count": 2},
                  "s-changed": {"revision_id": "r1", "count": 3}, "s-quota": {"revision_id": "r1", "count": 1}}
        statuses = {"c-tried": ["model_no_verified_claims"], "c-quota": ["model_budget_or_quota_deferred"],
                    "c-ok": ["model_verified_proposal"], "c-changed": ["model_no_verified_claims"]}
        after = update(before, selected, statuses, {"c-ok"}, {"s-blocked": {"status": "blocked"}, "s-unreached": {"status": None}})
        self.assertEqual(after["s-tried"], {"revision_id": "r1", "count": 3})
        self.assertEqual(after["s-quota"], {"revision_id": "r1", "count": 1})
        self.assertEqual(after["s-blocked"], {"revision_id": "r1", "count": 1})
        self.assertNotIn("s-ok", after)
        self.assertEqual(after["s-changed"], {"revision_id": "r2", "count": 1})
        self.assertNotIn("s-unreached", after)
        self.assertEqual(before["s-tried"]["count"], 2)

    def test_source_allowed_defaults_missing_enabled_to_true_and_blocks_disabled(self):
        """省略 enabled 視為啟用；明確設為 False 才擋下。合成資料。"""
        from scripts.temporal_model import source_allowed

        cand = {"source_metadata": {"url": "https://www.nstc.gov.tw/rule", "evidence_mode": "short_excerpt"}}
        profile = {"id": "nstc-conference-rule", "evidence_mode": "short_excerpt"}
        self.assertTrue(source_allowed(cand, profile))
        self.assertFalse(source_allowed(cand, {**profile, "enabled": False}))

    def test_free_verified_pool_and_auto_pool_provider_selection(self):
        fake_env = {
            "OPENGSA_MODEL_MODE": "extract",
            "OPENGSA_MODEL_API_KEY": "groq-key",
            "OPENGSA_OPENROUTER_API_KEY": "openrouter-key",
            "OPENGSA_GEMINI_API_KEY": "gemini-key",
            "OPENGSA_CEREBRAS_API_KEY": "cerebras-key",
            "OPENGSA_MISTRAL_API_KEY": "mistral-key",
            "OPENGSA_NVIDIA_API_KEY": "nvidia-key",
            "OPENGSA_SAMBANOVA_API_KEY": "samba-key",
            "OPENGSA_SILICONFLOW_API_KEY": "sf-key",
        }
        adapter, status = backfill_missing_deadlines.build_free_verified_pool(
            environ=fake_env,
            provider_pool="free_verified",
            tokenizer_path=None,
            max_calls=24,
        )
        self.assertEqual(status, "ready")
        names = [a.provider_name for a in adapter.adapters]
        self.assertEqual(set(names), {"groq", "openrouter"})

        full_adapter, full_status = backfill_missing_deadlines.build_free_verified_pool(
            environ=fake_env,
            provider_pool="auto_pool",
            tokenizer_path=None,
            max_calls=48,
        )
        self.assertEqual(full_status, "ready")
        self.assertEqual(full_adapter.max_calls, 48)
        self.assertEqual(
            {a.provider_name for a in full_adapter.adapters},
            {"groq", "gemini", "cerebras", "mistral", "sambanova", "openrouter", "siliconflow", "nvidia"},
        )

        self.assertEqual(backfill_missing_deadlines.MAX_CALLS_HARD_CAP, 60)
        self.assertEqual(backfill_missing_deadlines.DEFAULT_MAX_CALLS, 48)
        clamped_adapter, _ = backfill_missing_deadlines.build_free_verified_pool(
            environ=fake_env,
            provider_pool="auto_pool",
            tokenizer_path=None,
            max_calls=999,
        )
        self.assertEqual(clamped_adapter.max_calls, 60)

        off_adapter, off_status = backfill_missing_deadlines.build_free_verified_pool(
            environ={**fake_env, "OPENGSA_MODEL_MODE": "off"},
            provider_pool="free_verified",
            tokenizer_path=None,
        )
        self.assertIsInstance(off_adapter, DisabledModelAdapter)
        self.assertEqual(off_status, "off_mode")

    def test_dry_run_makes_zero_network_or_model_calls(self):
        out_dir = ROOT / "work/test-backfill-dry"
        shutil.rmtree(out_dir, ignore_errors=True)
        try:
            report = backfill_missing_deadlines.run_backfill(
                out_dir,
                max_sources=12,
                dry_run=True,
                environ={},
            )
            self.assertTrue(report["dry_run"])
            self.assertEqual(len(report["source_ids"]), 12)
            self.assertEqual(report["source_http_requests"], 0)
            self.assertEqual(report["model_usage"]["calls"], 0)
            self.assertTrue((out_dir / "report.json").is_file())
            self.assertTrue((out_dir / "issue.md").is_file())
            issue_text = (out_dir / "issue.md").read_text(encoding="utf-8")
            self.assertIn("`dry_run`", issue_text)
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)

    def test_backfill_reconciles_quote_verified_claims_without_mutating_data(self):
        bundle = read(ROOT / "data/candidates/source-review.json")
        target_sid = "discovery-issue-91df2926e16a"
        cand = next(c for c in bundle["candidates"] if c["source_metadata"]["source_id"] == target_sid)
        out_dir = ROOT / "work/test-backfill-mock"
        shutil.rmtree(out_dir, ignore_errors=True)

        class FakeAdapter:
            enabled = True
            mode = "extract"
            provider_name = "groq"

            def usage_summary(self):
                return {
                    "enabled": True,
                    "calls": 1,
                    "calls_by_provider": {"groq": 1},
                    "hash_only_bytes_sent": 0,
                }

        def fake_replay(batch_dir, source_ids=None, max_round_requests=20, on_document=None):
            batch_dir = Path(batch_dir)
            batch_dir.mkdir(parents=True, exist_ok=True)
            rev = "a" * 64
            blocks = [
                {"locator": "p[0]", "text": "受理期間自115年9月1日起至115年9月30日止提出申請。"}
            ]
            if on_document:
                on_document(cand, blocks, rev, "2026-12-03T00:00:00Z")
            rec = {
                "status": "replayed",
                "candidate_sha256": candidate_fingerprint(cand),
                "url": cand["source_metadata"]["url"],
                "raw_sha256": "b" * 64,
                "revision_id": rev,
                "observed_at": "2026-12-03T00:00:00Z",
                "format": "html",
                "policy": {
                    "version": "time-policy-1",
                    "submission_mode": "undetermined",
                    "review_mode": "not_stated",
                    "rules": [],
                },
            }
            state = {
                "version": "temporal-replay-1",
                "http_requests": 1,
                "model_calls": 0,
                "published": False,
                "batches": [{"http_requests": 1, "attempted_urls": [cand["source_metadata"]["url"]], "observed_at": "2026-12-03T00:00:00Z"}],
                "records": {cand["candidate_id"]: rec},
            }
            save(batch_dir / "temporal-observations.json", state)
            return state

        fake_claim = {
            "field_path": "schedule.student_deadline",
            "value": "2026-09-30",
            "locator": "p[0]",
            "quote": "115年9月30日",
            "status": "evidence_checked_pending_review",
        }

        try:
            with patch.object(
                backfill_missing_deadlines.TemporalBatchHarness,
                "run_source",
                return_value={
                    "candidate_id": cand["candidate_id"],
                    "source_id": target_sid,
                    "status": "model_verified_proposal",
                    "claims": [fake_claim],
                },
            ):
                report = backfill_missing_deadlines.run_backfill(
                    out_dir,
                    max_sources=1,
                    source_ids=[target_sid],
                    adapter_factory=lambda: (FakeAdapter(), "ready"),
                    replay_fn=fake_replay,
                )

            self.assertFalse(report["published"])
            self.assertEqual(report["source_ids"], [target_sid])
            self.assertEqual(report["source_http_requests"], 1)
            self.assertEqual(report["model_usage"]["hash_only_bytes_sent"], 0)
            self.assertEqual(report["reconciled_candidates"], 1)

            proposed = json.loads((out_dir / "temporal-observations.proposed.json").read_text(encoding="utf-8"))
            proposed_pol = proposed["records"][cand["candidate_id"]]["policy"]
            self.assertEqual(proposed_pol["rules"][0]["value"], "2026-09-30")
            issue_text = (out_dir / "issue.md").read_text(encoding="utf-8")
            self.assertIn(target_sid, issue_text)
            self.assertIn("2026-09-30", issue_text)
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)

    def test_temporal_backfill_workflow_security_and_free_only_invariants(self):
        wf_path = ROOT / ".github/workflows/temporal-backfill.yml"
        raw = wf_path.read_text(encoding="utf-8")

        self.assertIn("workflow_dispatch:", raw)
        self.assertNotIn("\nschedule:", raw)
        self.assertRegex(raw, r"(?m)^permissions:\s*\n\s+contents:\s*read\b")
        self.assertIn("github.actor == github.repository_owner", raw)
        self.assertIn("persist-credentials: false", raw)
        self.assertIn("python scripts/backfill_missing_deadlines.py", raw)
        self.assertIn("--attempts work/temporal-backfill-attempts/attempts.json", raw)

        # Must never interpolate workflow inputs directly inside run blocks.
        run_blocks = "\n".join(re.findall(r"(?s)run:\s*\|\n(.*?)(?=\n\s*- |\Z)", raw))
        self.assertNotRegex(run_blocks, r"\$\{\{\s*inputs\.")

        # All action uses must be pinned to 40-char commit SHAs.
        uses_refs = re.findall(r"uses:\s*([^\s#]+)", raw)
        self.assertGreaterEqual(len(uses_refs), 4)
        for ref in uses_refs:
            self.assertRegex(ref, r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$")

        backfill_job, issue_job = raw.split("\n  issue:\n", 1)
        self.assertIn("default: 'auto_pool'", raw)
        self.assertIn("default: '48'", raw)
        for secret_env in (
            "OPENGSA_MODEL_API_KEY",
            "OPENGSA_GEMINI_API_KEY",
            "OPENGSA_CEREBRAS_API_KEY",
            "OPENGSA_MISTRAL_API_KEY",
            "OPENGSA_SAMBANOVA_API_KEY",
            "OPENGSA_OPENROUTER_API_KEY",
            "OPENGSA_SILICONFLOW_API_KEY",
            "OPENGSA_NVIDIA_API_KEY",
        ):
            self.assertIn(secret_env, backfill_job)

        self.assertIn("needs: backfill", issue_job)
        self.assertIn("issues: write", issue_job)
        self.assertNotIn("SECRET", issue_job)

    def test_replay_marks_single_timeout_blocked_and_continues(self):
        bundle = read(ROOT / "data/candidates/source-review.json")
        sid_timeout = "discovery-issue-91df2926e16a"
        sid_ok = "discovery-dc733b1fd06b60b8d"
        cand_timeout = next(c for c in bundle["candidates"] if c["source_metadata"]["source_id"] == sid_timeout)
        cand_ok = next(c for c in bundle["candidates"] if c["source_metadata"]["source_id"] == sid_ok)
        out_dir = ROOT / "work/test-replay-timeout"
        shutil.rmtree(out_dir, ignore_errors=True)

        html = (
            "<html><head><title>獎助學金核發要點</title></head><body>"
            "<h1>花蓮縣清寒優秀學生獎學金核發要點</h1>"
            "<p>第一條 本要點為獎助設籍本縣之在學清寒優秀學生順利完成學業，特訂定本要點。</p>"
            "<p>第二條 申請資格為就讀國內公私立大專校院或高中職之在學學生，前學期學業成績達八十分以上且無懲處紀錄者。</p>"
            "<p>第三條 本年度申請期間自115年9月1日起至115年9月30日止，請備齊相關申請文件向所屬學校提出申請。</p>"
            "<p>第四條 經審查通過者，每名核發獎學金新臺幣一萬元整，由本府一次撥付學校轉發。</p>"
            "</body></html>"
        ).encode("utf-8")

        def fake_transport(url, headers, limit):
            if url.endswith("/robots.txt"):
                return {
                    "status": 200,
                    "headers": {"content-type": "text/plain"},
                    "body": b"User-agent: *\nAllow: /\n",
                    "url": url,
                }
            if url == cand_timeout["source_metadata"]["url"]:
                raise subprocess.TimeoutExpired("node", 23)
            return {
                "status": 200,
                "headers": {"content-type": "text/html; charset=utf-8"},
                "body": html,
                "url": url,
            }

        try:
            state = replay(
                out_dir,
                transport=fake_transport,
                source_ids=[sid_timeout, sid_ok],
                max_round_requests=10,
            )
            self.assertEqual(state["records"][cand_timeout["candidate_id"]]["status"], "blocked")
            self.assertEqual(state["records"][cand_timeout["candidate_id"]]["reason"], "transport_timeout")
            self.assertEqual(state["records"][cand_ok["candidate_id"]]["status"], "replayed")
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)

    def test_run_backfill_attachments_passes_cumulative_budget_and_reconciles_pdf(self):
        bundle = read(ROOT / "data/candidates/source-review.json")
        target_sid = "discovery-dd1d6aadae79b974f"
        cand = next(c for c in bundle["candidates"] if c["source_metadata"]["source_id"] == target_sid)
        out_dir = ROOT / "work/test-backfill-att-budget"
        shutil.rmtree(out_dir, ignore_errors=True)

        class FakeAdapter:
            enabled = True
            calls = 2
            max_calls = 24
            rate_limited_429 = False
            provider_name = "gemini"

            def usage_summary(self):
                return {
                    "enabled": True,
                    "calls": 2,
                    "calls_by_provider": {"gemini": 2},
                    "hash_only_bytes_sent": 0,
                }

        parent_rev = "1" * 64
        parent_raw = "2" * 64
        pdf_url = f"{cand['source_metadata']['url'].rstrip('/')}/notice.pdf"
        # Same host as parent URL for strict temporal_observation validation:
        from urllib.parse import urlsplit
        p_split = urlsplit(cand["source_metadata"]["url"])
        pdf_url = f"{p_split.scheme}://{p_split.netloc}/view-doc/notice-2026"
        pdf_rev = "3" * 64
        pdf_raw = "4" * 64

        def fake_replay(batch_dir, source_ids=None, max_round_requests=20, on_document=None):
            batch_dir = Path(batch_dir)
            batch_dir.mkdir(parents=True, exist_ok=True)
            if on_document:
                on_document(cand, [{"locator": "p[0]", "text": "詳見附件"}], parent_rev, "2026-12-03T00:00:00Z")
            state = {
                "version": "temporal-replay-1",
                "http_requests": 16,
                "model_calls": 0,
                "published": False,
                "batches": [{"http_requests": 16, "attempted_urls": [cand["source_metadata"]["url"]], "observed_at": "2026-12-03T00:00:00Z"}],
                "records": {
                    cand["candidate_id"]: {
                        "status": "replayed",
                        "candidate_sha256": candidate_fingerprint(cand),
                        "url": cand["source_metadata"]["url"],
                        "raw_sha256": parent_raw,
                        "revision_id": parent_rev,
                        "observed_at": "2026-12-03T00:00:00Z",
                        "format": "html",
                        "policy": {
                            "version": "time-policy-1",
                            "submission_mode": "undetermined",
                            "review_mode": "not_stated",
                            "rules": [],
                        },
                    }
                },
            }
            save(batch_dir / "temporal-observations.json", state)
            return state

        seen_att_budget = []

        def fake_follow_attachments(att_dir, previous, chunk, max_round_requests=20, on_document=None):
            seen_att_budget.append(max_round_requests)
            att_dir = Path(att_dir)
            att_dir.mkdir(parents=True, exist_ok=True)
            state = read(previous)
            if on_document:
                on_document(
                    cand,
                    [{"locator": "PDF/p1/1", "text": "收件截止 2026-10-15"}],
                    pdf_rev,
                    "2026-12-03T00:00:00Z",
                    doc_url=pdf_url,
                    doc_raw_sha256=pdf_raw,
                )
            state["http_requests"] += 2
            state["batches"].append({"http_requests": 2, "attempted_urls": [pdf_url], "kind": "linked_pdf", "observed_at": "2026-12-03T00:00:00Z"})
            state["records"][cand["candidate_id"]]["attachment_attempts"] = [{"parent_url": cand["source_metadata"]["url"], "url": pdf_url, "status": "read"}]
            save(att_dir / "temporal-observations.json", state)
            return state

        parent_empty = {"candidate_id": cand["candidate_id"], "source_id": target_sid, "status": "model_rules_only_no_verified_claim", "claims": []}
        pdf_verified = {
            "candidate_id": cand["candidate_id"],
            "source_id": target_sid,
            "status": "model_verified_proposal",
            "claims": [
                {
                    "field_path": "schedule.student_deadline",
                    "value": "2026-10-15",
                    "locator": "PDF/p1/1",
                    "quote": "2026-10-15",
                    "status": "evidence_checked_pending_review",
                }
            ],
        }

        try:
            with patch.object(
                backfill_missing_deadlines.TemporalBatchHarness,
                "run_source",
                side_effect=[parent_empty, pdf_verified],
            ):
                report = backfill_missing_deadlines.run_backfill(
                    out_dir,
                    max_sources=1,
                    max_requests=40,
                    attachments=True,
                    source_ids=[target_sid],
                    adapter_factory=lambda: (FakeAdapter(), "ready"),
                    replay_fn=fake_replay,
                    follow_attachments_fn=fake_follow_attachments,
                )

            # Must pass cumulative budget (16 + 20 = 36), never starved raw remaining (20) vs 16.
            self.assertEqual(seen_att_budget, [36])
            self.assertEqual(report["source_http_requests"], 18)
            self.assertEqual(report["reconciled_candidates"], 1)

            proposed = read(out_dir / "temporal-observations.proposed.json")
            rec = proposed["records"][cand["candidate_id"]]
            self.assertEqual(rec["policy"]["rules"][0]["value"], "2026-10-15")
            self.assertEqual(rec["documents"][0]["url"], pdf_url)
            issue_text = (out_dir / "issue.md").read_text(encoding="utf-8")
            self.assertIn("2026-10-15", issue_text)
            self.assertIn("附件:read", issue_text)
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)

    def test_render_issue_markdown_combines_multiple_reviews_per_source(self):
        fake_report = {
            "dry_run": False,
            "provider_pool": "auto_pool",
            "total_missing_deadline": 1,
            "blocked_hash_only_count": 0,
            "source_ids": ["s1"],
            "max_sources": 1,
            "source_http_requests": 2,
            "max_requests": 40,
            "max_calls": 24,
            "reconciled_candidates": 1,
            "model_usage": {"calls": 2, "calls_by_provider": {"gemini": 2}, "hash_only_bytes_sent": 0},
            "selected_summary": [{"source_id": "s1", "title": "測試獎學金"}],
            "replay_statuses": {"s1": {"status": "replayed", "submission_mode": "deadline_only", "attachment_status": "read"}},
            # PDF claim comes first, later parent review has empty claims -> must NOT overwrite PDF claim!
            "model_reviews": [
                {
                    "source_id": "s1",
                    "status": "model_verified_proposal",
                    "claims": [{"field_path": "schedule.student_deadline", "value": "2026-10-15"}],
                },
                {
                    "source_id": "s1",
                    "status": "model_rules_only_no_verified_claim",
                    "claims": [],
                },
            ],
        }
        md = backfill_missing_deadlines.render_issue_markdown(fake_report)
        self.assertIn("model_verified_proposal", md)
        self.assertIn("`schedule.student_deadline`=2026-10-15", md)

    def test_run_backfill_retains_prior_replayed_record_when_replay_is_blocked(self):
        bundle = read(ROOT / "data/candidates/source-review.json")
        obs = read(ROOT / "data/temporal-observations.json")
        target_sid = "discovery-issue-85ca26f6d5fb"
        cand = next(c for c in bundle["candidates"] if c["source_metadata"]["source_id"] == target_sid)
        prior = obs["records"][cand["candidate_id"]]
        self.assertEqual(prior["status"], "replayed")

        out_dir = ROOT / "work/test-backfill-blocked-guard"
        shutil.rmtree(out_dir, ignore_errors=True)

        class FakeAdapter:
            enabled = True
            calls = 0
            max_calls = 48
            rate_limited_429 = False

            def usage_summary(self):
                return {"enabled": True, "calls": 0, "calls_by_provider": {}, "hash_only_bytes_sent": 0}

        def fake_blocked_replay(batch_dir, source_ids=None, max_round_requests=20, on_document=None):
            batch_dir = Path(batch_dir)
            batch_dir.mkdir(parents=True, exist_ok=True)
            state = {
                "version": "temporal-replay-1",
                "http_requests": 1,
                "model_calls": 0,
                "published": False,
                "batches": [{"http_requests": 1, "attempted_urls": [cand["source_metadata"]["url"]], "observed_at": "2026-12-03T00:00:00Z"}],
                "records": {
                    cand["candidate_id"]: {
                        "candidate_sha256": candidate_fingerprint(cand),
                        "url": cand["source_metadata"]["url"],
                        "status": "blocked",
                        "reason": "transport_timeout",
                        "observed_at": "2026-12-03T00:00:00Z",
                    }
                },
            }
            save(batch_dir / "temporal-observations.json", state)
            return state

        try:
            report = backfill_missing_deadlines.run_backfill(
                out_dir,
                max_sources=1,
                source_ids=[target_sid],
                adapter_factory=lambda: (FakeAdapter(), "ready"),
                replay_fn=fake_blocked_replay,
            )
            self.assertEqual(report["replay_statuses"][target_sid]["status"], "blocked")
            self.assertEqual(report["replay_statuses"][target_sid]["reason"], "transport_timeout")

            proposed = read(out_dir / "temporal-observations.proposed.json")
            kept = proposed["records"][cand["candidate_id"]]
            self.assertEqual(kept["status"], "replayed")
            self.assertEqual(kept["policy"], prior["policy"])
            issue_text = (out_dir / "issue.md").read_text(encoding="utf-8")
            self.assertIn("transport_timeout", issue_text)
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
