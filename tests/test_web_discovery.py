"""離線測試免費搜尋 API 陌生獎助探索引擎（不發送外部網路請求）。"""
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.discover_web_sources import (
    PROVIDER_LIMITS,
    QuotaLedger,
    TRACK_ORDER,
    approved_targets,
    run_discovery,
)

TAIPEI_TZ = timezone(timedelta(hours=8))


class FakeHTTPResponse:
    def __init__(self, payload):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class WebDiscoveryTests(unittest.TestCase):
    def _write_fake_repo(self, root):
        (root / "data/candidates").mkdir(parents=True)
        (root / "data/scan-sources.json").write_text(
            json.dumps(
                {
                    "allowed_hosts": ["www.edu.tw", "known.org.tw"],
                    "sources": [{"id": "known-1", "url": "https://www.edu.tw/known-award"}],
                }
            ),
            encoding="utf-8",
        )
        (root / "data/entry-pages.json").write_text(
            json.dumps({"pages": [{"url": "https://known.org.tw/entry"}]}),
            encoding="utf-8",
        )
        (root / "data/candidates/source-review.json").write_text(
            json.dumps(
                {
                    "candidates": [
                        {
                            "candidate_id": "cand-dismissed-1",
                            "source_metadata": {"url": "https://dismissed.org.tw/old-notice"},
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        (root / "data/scan-reviews.json").write_text(
            json.dumps({"reviews": [{"candidate_id": "cand-dismissed-1", "action": "dismissed"}]}),
            encoding="utf-8",
        )

    def test_discovery_queries_registry_covers_all_four_tracks_with_unique_ids(self):
        doc = json.loads((ROOT / "data/discovery-queries.json").read_text(encoding="utf-8"))
        queries = doc["queries"]
        self.assertGreaterEqual(len(queries), 20)
        ids = [q["id"] for q in queries]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(set(doc["tracks"]), set(TRACK_ORDER))
        self.assertEqual({q["track"] for q in queries}, set(TRACK_ORDER))
        for q in queries:
            self.assertIn(q["category"], ("living", "scholarship", "ai"))
            self.assertIn(q["provider_hint"], ("tavily", "serpapi"))

    def test_tavily_and_serpapi_payloads_dedup_host_filter_and_secret_redaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_root = tmp_path / "repo"
            out_dir = tmp_path / "out"
            self._write_fake_repo(fake_root)

            tavily_secret = "tvly-SYNTH-SECRET-KEY-999"
            serpapi_secret = "serp-SYNTH-SECRET-KEY-888"
            recorded = []

            def transport(req, timeout=25):
                url = req.full_url
                if "api.tavily.com" in url:
                    body = json.loads(req.data.decode("utf-8"))
                    recorded.append(("tavily", req.headers.get("Authorization"), body))
                    return FakeHTTPResponse(
                        {
                            "results": [
                                {"url": "https://www.edu.tw/known-award", "title": "已收錄方案", "content": "重複"},
                                {"url": "https://www.facebook.com/scholarship-post", "title": "臉書貼文", "content": "噪音"},
                                {"url": "https://dismissed.org.tw/old-notice", "title": "已駁回公告", "content": "略過"},
                                {"url": "https://new-foundation.org.tw/grant-2026", "title": "新基金會獎學金", "content": "每名三萬元"},
                                {"url": "https://www.edu.tw/new-k12-aid", "title": "教育部 K12 新補助", "content": "清寒學生"},
                            ]
                        }
                    )
                if "serpapi.com" in url:
                    parsed = urllib.parse.urlsplit(url)
                    qs = urllib.parse.parse_qs(parsed.query)
                    recorded.append(("serpapi", qs))
                    return FakeHTTPResponse(
                        {
                            "organic_results": [
                                {"link": "https://new-foundation.org.tw/grant-2026", "title": "跨引擎重複", "snippet": "應去重"},
                                {"link": "https://research.example.edu/ai-credits", "title": "Academic AI Compute Grants", "snippet": "Free GPU"},
                            ]
                        }
                    )
                raise AssertionError(f"Unexpected URL: {url}")

            report = run_discovery(
                output_dir=out_dir,
                queries_path=ROOT / "data/discovery-queries.json",
                tavily_cap=2,
                serpapi_cap=1,
                root=fake_root,
                environ={
                    "OPENGSA_TAVILY_API_KEY": tavily_secret,
                    "OPENGSA_SERPAPI_API_KEY": serpapi_secret,
                },
                transport=transport,
                now=datetime(2026, 12, 1, 10, 0, tzinfo=TAIPEI_TZ),
            )

            self.assertEqual(report["http_calls"], 3)
            self.assertEqual(report["quota"]["tavily"]["used"], 2)
            self.assertEqual(report["quota"]["serpapi"]["used"], 1)

            tavily_calls = [r for r in recorded if r[0] == "tavily"]
            self.assertEqual(len(tavily_calls), 2)
            for _, auth, payload in tavily_calls:
                self.assertEqual(auth, f"Bearer {tavily_secret}")
                self.assertEqual(payload["search_depth"], "basic")
                self.assertFalse(payload["include_answer"])
                self.assertFalse(payload["include_raw_content"])
                self.assertFalse(payload["include_images"])

            serp_calls = [r for r in recorded if r[0] == "serpapi"]
            self.assertEqual(len(serp_calls), 1)
            self.assertEqual(serp_calls[0][1]["engine"], ["google"])

            cand_urls = {c["url"]: c for c in report["candidates"]}
            self.assertEqual(
                set(cand_urls),
                {
                    "https://new-foundation.org.tw/grant-2026",
                    "https://www.edu.tw/new-k12-aid",
                    "https://research.example.edu/ai-credits",
                },
            )
            self.assertEqual(cand_urls["https://www.edu.tw/new-k12-aid"]["host_status"], "allowed")
            self.assertEqual(cand_urls["https://new-foundation.org.tw/grant-2026"]["host_status"], "new_host")

            issue_text = (out_dir / "issue.md").read_text(encoding="utf-8")
            report_text = (out_dir / "report.json").read_text(encoding="utf-8")
            self.assertNotIn(tavily_secret, issue_text + report_text)
            self.assertNotIn(serpapi_secret, issue_text + report_text)
            self.assertIn("[新網域待核可]", issue_text)
            self.assertIn("[既在白名單]", issue_text)

            ticked_body = issue_text.replace("- [ ] W001", "- [x] W001")
            picked = approved_targets(ticked_body, report["candidates"])
            self.assertEqual(len(picked), 1)
            self.assertEqual(picked[0]["id"], "W001")

    def test_monthly_quota_cap_clamp_and_429_circuit_breaker(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_root = tmp_path / "repo"
            out_dir = tmp_path / "out"
            self._write_fake_repo(fake_root)

            # Seed ledger so Tavily allows 5 remaining under cap and SerpApi allows 0;
            # call 1 returning 429 must circuit-break immediately with only 1 HTTP call.
            ledger = QuotaLedger(out_dir / "quota-ledger.json", month="2026-12")
            ledger.data["providers"]["tavily"]["used"] = PROVIDER_LIMITS["tavily"]["monthly_cap"] - 5
            ledger.data["providers"]["serpapi"]["used"] = PROVIDER_LIMITS["serpapi"]["monthly_cap"]
            ledger.save()

            calls = []

            def transport_429(req, timeout=25):
                calls.append(req.full_url)
                raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(b"rate limit"))

            report = run_discovery(
                output_dir=out_dir,
                queries_path=ROOT / "data/discovery-queries.json",
                tavily_cap=999,  # Clamped to remaining (=5) <= max_run_cap (16).
                serpapi_cap=50,
                root=fake_root,
                environ={
                    "OPENGSA_TAVILY_API_KEY": "tvly-test",
                    "OPENGSA_SERPAPI_API_KEY": "serp-test",
                },
                transport=transport_429,
                now=datetime(2026, 12, 1, 12, 0, tzinfo=TAIPEI_TZ),
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(report["paused_providers"].get("tavily"), "paused_http_429")
            self.assertEqual(report["quota"]["tavily"]["remaining_under_cap"], 4)
            self.assertEqual(report["quota"]["serpapi"]["remaining_under_cap"], 0)

    def test_dry_run_and_missing_keys_make_zero_network_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_root = tmp_path / "repo"
            self._write_fake_repo(fake_root)

            def fail_if_called(req, timeout=25):
                raise AssertionError("Transport must not be called during dry-run or missing keys")

            dry = run_discovery(
                output_dir=tmp_path / "dry",
                queries_path=ROOT / "data/discovery-queries.json",
                dry_run=True,
                root=fake_root,
                environ={},
                transport=fail_if_called,
            )
            self.assertTrue(dry["dry_run"])
            self.assertEqual(dry["http_calls"], 0)
            self.assertGreater(len(dry["query_runs"]), 0)

            no_keys = run_discovery(
                output_dir=tmp_path / "nokeys",
                queries_path=ROOT / "data/discovery-queries.json",
                dry_run=False,
                root=fake_root,
                environ={},
                transport=fail_if_called,
            )
            self.assertEqual(no_keys["http_calls"], 0)
            self.assertEqual(no_keys["active_providers"], [])
            self.assertEqual(set(no_keys["missing_keys"]), {"tavily", "serpapi"})

    def test_web_discovery_workflow_enforces_least_privilege_and_safe_inputs(self):
        wf_path = ROOT / ".github/workflows/web-discovery.yml"
        workflow = wf_path.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("schedule:", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertRegex(workflow, r"(?m)^permissions:\s*\n\s+contents: read\b")
        self.assertIn("path: work/web-discovery", workflow)
        self.assertIn("python scripts/discover_web_sources.py", workflow)
        # Disallow direct expression interpolation inside shell run blocks.
        self.assertNotRegex(workflow, r"\$\{\{\s*inputs\.")
        uses_refs = re.findall(r"uses:\s*([^\s#]+)", workflow)
        self.assertGreaterEqual(len(uses_refs), 6)
        for ref in uses_refs:
            self.assertRegex(ref, r"@[0-9a-f]{40}$", f"Unpinned action reference: {ref}")
        issue_job = workflow.split("\n  issue:\n", 1)[1]
        self.assertIn("issues: write", issue_job)
        self.assertNotIn("OPENGSA_TAVILY_API_KEY", issue_job)
        self.assertNotIn("OPENGSA_SERPAPI_API_KEY", issue_job)


if __name__ == "__main__":
    unittest.main()
