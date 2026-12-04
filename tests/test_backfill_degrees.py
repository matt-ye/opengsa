import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.backfill_degrees import (
    enforce_excerpt_budgets,
    recover_degrees_from_blocks,
    recover_degrees_offline,
    run_backfill,
)
from scripts.extract_candidates import extract_from_in_memory_blocks
from scripts.review_candidates import candidate_fingerprint
from scripts.semantic_facts import PLACEHOLDER


def _build_cand(sid: str, url: str, texts: list[str], *, evidence_mode: str = "short_excerpt") -> dict:
    source = {"id": sid, "title": "SYNTH 獎學金辦法", "url": url, "evidence_mode": evidence_mode}
    blocks = [{"locator": f"SYNTH/{i}", "text": t} for i, t in enumerate(texts)]
    cand = extract_from_in_memory_blocks(
        source,
        blocks,
        "a" * 64,
        "2026-12-01T09:00:00+08:00",
        as_of="2026-12-01",
        extraction_strategy="rules_only",
    )[0]
    cand["verification"] = {
        "status": "passed_with_gaps",
        "errors": [],
        "warnings": [],
        "checks": {
            "schema_valid": True,
            "evidence_supported": True,
            "date_and_amount_units_valid": True,
            "no_year_or_branch_mixing": True,
            "negation_and_roles_valid": True,
            "no_unresolved_conflicts": True,
        },
        "audit_findings": [],
    }
    return cand


class BackfillDegreesTests(unittest.TestCase):
    def test_offline_recovery_strips_negations_and_skips_program_descriptors(self):
        cand = _build_cand("src-1", "https://example.edu.tw/grant", ["申請資格：公私立大學三年級以上學生，碩士生不得申請。"])
        # Simulate historical record extracted prior to degree_terms upgrade
        cand["eligibility"]["degrees"] = []
        cand["field_evidence"] = [e for e in cand["field_evidence"] if e["field_path"] != "eligibility.degrees"]
        cand["eligibility"]["identity"]["text"] = "公私立大學三年級以上學生；另有排除條件"
        cand["field_evidence"][0]["excerpt"] = "申請資格：公私立大學三年級以上學生，碩士生不得申請。"
        from scripts.verify_candidates import evidence_digest
        cand["field_evidence"][0]["excerpt_sha256"] = evidence_digest(cand["field_evidence"][0]["excerpt"])

        ok, deg = recover_degrees_offline(cand, hand_ids=set())
        self.assertTrue(ok)
        self.assertEqual(deg, ["undergraduate"])
        self.assertTrue(any(e["field_path"] == "eligibility.degrees" for e in cand["field_evidence"]))

        desc = _build_cand("src-desc", "https://example.edu.tw/phd-program", ["人文社會科學博士候選人培育計畫公告。"])
        ok_desc, deg_desc = recover_degrees_offline(desc, hand_ids=set())
        self.assertFalse(ok_desc)
        self.assertEqual(deg_desc, [])

    def test_live_recovery_from_blocks_and_excerpt_budget_trimming(self):
        long_text = "申請資格：現正就讀本校博士班在學學生。" + ("詳細申請須知與應檢附證件請參閱教務處及生輔組規定辦理。" * 2)
        cand = _build_cand("src-long", "https://example.edu.tw/phd", ["在學學生獎學金辦法。"])
        cand["eligibility"]["degrees"] = []
        cand["eligibility"]["identity"]["text"] = PLACEHOLDER
        cand["field_evidence"] = [e for e in cand["field_evidence"] if e["field_path"] != "eligibility.degrees"]

        blocks = [{"locator": "main / text-block 1", "text": long_text}]
        ok, deg = recover_degrees_from_blocks(cand, blocks)
        self.assertTrue(ok)
        self.assertEqual(deg, ["phd"])

        bundle = {"candidates": [cand]}
        trimmed = enforce_excerpt_budgets(bundle, touched_cids={cand["candidate_id"]})
        self.assertEqual(trimmed, {cand["candidate_id"]})
        total = sum(len(e.get("excerpt") or "") for e in cand["field_evidence"])
        self.assertLessEqual(total, 120)

    def test_run_backfill_blocks_hash_only_and_ntu_and_syncs_fingerprints(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("data/candidates", "data"):
                (root / rel).mkdir(parents=True, exist_ok=True)
            pub = _build_cand("src-pub", "https://osa.example.edu.tw/grant", ["本校在學研究生皆可申請。"])
            pub["eligibility"]["degrees"] = []
            pub["eligibility"]["identity"]["text"] = "本校在學研究生；其餘資格請核對來源"
            pub["field_evidence"] = [e for e in pub["field_evidence"] if e["field_path"] != "eligibility.degrees"]

            ntu = _build_cand("src-ntu", "https://www.aca.ntu.edu.tw/grant", ["在學學生獎學金辦法。"])
            ntu["eligibility"]["degrees"] = []
            ntu["eligibility"]["identity"]["text"] = PLACEHOLDER

            hof = _build_cand("src-hash", "https://restricted.example.edu.tw/grant", ["在學學生獎學金辦法。"], evidence_mode="hash_only")
            hof["eligibility"]["degrees"] = []
            hof["eligibility"]["identity"]["text"] = PLACEHOLDER

            bundle = {"schema_version": "1.1.0-candidate", "candidates": [pub, ntu, hof]}
            cfg = {
                "allowed_hosts": ["osa.example.edu.tw", "www.aca.ntu.edu.tw", "restricted.example.edu.tw"],
                "max_requests": 20,
                "minimum_host_interval_seconds": 0,
                "max_run_seconds": 60,
                "sources": [
                    {"id": "src-pub", "url": pub["source_metadata"]["url"], "evidence_mode": "short_excerpt", "enabled": True},
                    {"id": "src-ntu", "url": ntu["source_metadata"]["url"], "evidence_mode": "short_excerpt", "enabled": True},
                    {"id": "src-hash", "url": hof["source_metadata"]["url"], "evidence_mode": "hash_only", "enabled": True},
                ],
            }
            obs = {
                "version": "temporal-replay-1",
                "observed_at": "2026-12-01T00:00:00+00:00",
                "http_requests": 1,
                "model_calls": 0,
                "published": False,
                "batches": [{"http_requests": 1}],
                "records": {
                    pub["candidate_id"]: {
                        "candidate_sha256": candidate_fingerprint(pub),
                        "url": pub["source_metadata"]["url"],
                        "status": "replayed",
                        "raw_sha256": "b" * 64,
                        "revision_id": "c" * 64,
                        "policy": {
                            "version": "time-policy-1",
                            "submission_mode": "undetermined",
                            "review_mode": "not_stated",
                            "rules": [],
                            "gaps": [],
                        },
                    }
                },
            }
            idx = {"candidate_sha256": "0" * 64}
            (root / "data/candidates/source-review.json").write_text(json.dumps(bundle), encoding="utf-8")
            (root / "data/scan-sources.json").write_text(json.dumps(cfg), encoding="utf-8")
            (root / "data/temporal-observations.json").write_text(json.dumps(obs), encoding="utf-8")
            (root / "data/source-chain-index.json").write_text(json.dumps(idx), encoding="utf-8")

            class _FakeFetcher:
                count = 0

                def get(self, *_args, **_kwargs):
                    raise AssertionError("network must not be called for NTU or hash_only")

            res = run_backfill(root=root, offline=True, live=True, max_sources=10, fetcher=_FakeFetcher())
            self.assertEqual(res["offline_updated"], 1)
            self.assertEqual(res["live_attempted"], 0)
            self.assertEqual(res["live_blocked"], 2)
            self.assertEqual(res["synced_temporal_records"], 1)

            saved_bundle = json.loads((root / "data/candidates/source-review.json").read_text(encoding="utf-8"))
            saved_pub = next(x for x in saved_bundle["candidates"] if x["candidate_id"] == pub["candidate_id"])
            self.assertEqual(saved_pub["eligibility"]["degrees"], ["master", "phd"])
            saved_obs = json.loads((root / "data/temporal-observations.json").read_text(encoding="utf-8"))
            self.assertEqual(saved_obs["records"][pub["candidate_id"]]["candidate_sha256"], candidate_fingerprint(saved_pub))


if __name__ == "__main__":
    unittest.main()
