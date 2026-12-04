"""Offline tests for syncing already-observed parent -> attachment chains."""
import json
from pathlib import Path
import unittest

from scripts.export_source_chain_graph import load_graph
from scripts.scan_sources import digest
from scripts.source_chains import validate
from scripts.sync_observed_source_chains import build_observed_attachment_bundle

ROOT = Path(__file__).resolve().parents[1]


class ObservedSourceChainsTest(unittest.TestCase):
    def test_filters_invalid_hashes_and_preserves_hash_only_zero_excerpts(self):
        parent_url = "https://example.edu.tw/news/1"
        pdf_url = "https://example.edu.tw/files/grant.pdf"
        bad_pdf_url = "https://example.edu.tw/files/unverified.pdf"
        h64 = "a" * 64
        candidates_bundle = {
            "candidates": [
                {
                    "candidate_id": "cand-synth-1",
                    "program_key": "synth-prog",
                    "cycle": {"label": "115"},
                    "source_metadata": {
                        "url": parent_url,
                        "revision_id": "b" * 64,
                        "evidence_mode": "hash_only",
                    },
                }
            ]
        }
        observations = {
            "records": {
                "cand-synth-1": {
                    "observed_at": "2026-12-03T00:00:00+00:00",
                    "documents": [
                        {
                            "url": pdf_url,
                            "parent_url": parent_url,
                            "revision_id": h64,
                            "raw_sha256": "c" * 64,
                            "parent_raw_sha256": "d" * 64,
                            "format": "pdf",
                        },
                        {
                            "url": bad_pdf_url,
                            "parent_url": parent_url,
                            "revision_id": "not-hex",
                            "raw_sha256": "e" * 64,
                            "parent_raw_sha256": "f" * 64,
                            "format": "pdf",
                        },
                        {
                            "url": parent_url,
                            "parent_url": parent_url,
                            "revision_id": h64,
                            "raw_sha256": "c" * 64,
                            "parent_raw_sha256": "d" * 64,
                            "format": "html",
                        },
                    ],
                },
                "cand-missing": {
                    "observed_at": "2026-12-03T00:00:00+00:00",
                    "documents": [
                        {
                            "url": bad_pdf_url,
                            "parent_url": parent_url,
                            "revision_id": h64,
                            "raw_sha256": "c" * 64,
                            "parent_raw_sha256": "d" * 64,
                            "format": "pdf",
                        }
                    ],
                },
            }
        }
        bundle = build_observed_attachment_bundle(observations, candidates_bundle)
        self.assertTrue(validate(bundle))
        self.assertEqual(bundle["model_calls"], 0)
        self.assertEqual(bundle["http_requests"], 0)
        self.assertEqual(len(bundle["documents"]), 2)
        self.assertEqual(len(bundle["relations"]), 1)
        self.assertTrue(all(d["evidence_mode"] == "hash_only" and d["events"] == [] for d in bundle["documents"]))
        child_id = "doc-" + digest(pdf_url)[:24]
        self.assertEqual(bundle["relations"][0]["to"], child_id)
        self.assertEqual(bundle["relations"][0]["role"], "attachment")

    def test_committed_observed_attachments_integrate_into_source_chain_graph(self):
        bundle_path = ROOT / "data/source-chain-batches/batch-observed-attachments.json"
        bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
        self.assertTrue(validate(bundle))
        self.assertEqual(len(bundle["relations"]), 22)
        graph = load_graph()
        observed_edges = [e for e in graph["edges"] if e["origin"] == "observed_attachment"]
        self.assertEqual(len(observed_edges), 22)
        for e in observed_edges:
            self.assertEqual(e["role"], "attachment")
            self.assertIn(e["source"], graph["documents"])
            self.assertIn(e["target"], graph["documents"])


if __name__ == "__main__":
    unittest.main()
