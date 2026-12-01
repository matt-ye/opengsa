"""Offline unit tests for scripts/submit_bing_urls.py and Bing deploy workflow."""
from __future__ import annotations

import json
import re
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from scripts import submit_bing_urls

ROOT = Path(__file__).resolve().parent.parent


def _write_sitemap(path: Path, urls: list[str]) -> Path:
    items = "\n".join(f"  <url><loc>{url}</loc></url>" for url in urls)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{items}\n"
        "</urlset>\n"
    )
    path.write_text(xml, encoding="utf-8")
    return path


class TestBingSubmit(unittest.TestCase):
    def test_extract_sitemap_urls_filters_dedups_and_prioritizes(self):
        with tempfile.TemporaryDirectory() as tmp:
            sitemap = _write_sitemap(
                Path(tmp) / "sitemap.xml",
                [
                    "https://opengsa.mattye.dev/p/nsc-travel/",
                    "https://example.com/other/",
                    "http://opengsa.mattye.dev/insecure/",
                    "https://opengsa.mattye.dev/topics/phd/",
                    "https://opengsa.mattye.dev/p/nsc-travel/",
                    "https://opengsa.mattye.dev/deadlines/upcoming/",
                    "https://opengsa.mattye.dev/",
                    "https://opengsa.mattye.dev/p/moe-scholarship/",
                ],
            )
            urls = submit_bing_urls.extract_sitemap_urls(sitemap)

        self.assertEqual(
            urls,
            [
                "https://opengsa.mattye.dev/",
                "https://opengsa.mattye.dev/topics/phd/",
                "https://opengsa.mattye.dev/deadlines/upcoming/",
                "https://opengsa.mattye.dev/p/nsc-travel/",
                "https://opengsa.mattye.dev/p/moe-scholarship/",
            ],
        )

    def test_missing_api_key_skips_cleanly_without_network(self):
        calls = []

        def fake_transport(*args):
            calls.append(args)
            return 200, "{}"

        with tempfile.TemporaryDirectory() as tmp:
            sitemap = _write_sitemap(
                Path(tmp) / "sitemap.xml",
                ["https://opengsa.mattye.dev/", "https://opengsa.mattye.dev/p/a/"],
            )
            result = submit_bing_urls.run_submission(
                sitemap,
                env={},
                transport=fake_transport,
            )

        self.assertTrue(result["ok"])
        self.assertTrue(result["skipped"])
        self.assertEqual(result["reason"], "missing_bing_api_key")
        self.assertEqual(result["submitted"], 0)
        self.assertEqual(calls, [])

    def test_dry_run_returns_prioritized_sample_without_network(self):
        calls = []

        def fake_transport(*args):
            calls.append(args)
            return 200, "{}"

        with tempfile.TemporaryDirectory() as tmp:
            sitemap = _write_sitemap(
                Path(tmp) / "sitemap.xml",
                [
                    "https://opengsa.mattye.dev/p/a/",
                    "https://opengsa.mattye.dev/topics/k12/",
                    "https://opengsa.mattye.dev/",
                ],
            )
            result = submit_bing_urls.run_submission(
                sitemap,
                dry_run=True,
                env={"BING_WEBMASTER_API_KEY": "secret-123"},
                transport=fake_transport,
            )

        self.assertTrue(result["ok"])
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["selected_count"], 3)
        self.assertEqual(
            result["sample_urls"],
            [
                "https://opengsa.mattye.dev/",
                "https://opengsa.mattye.dev/topics/k12/",
                "https://opengsa.mattye.dev/p/a/",
            ],
        )
        self.assertEqual(calls, [])

    def test_quota_and_batch_chunking_over_500_urls(self):
        calls = []

        def fake_transport(method, url, payload, timeout):
            calls.append((method, url, payload, timeout))
            if "GetUrlSubmissionQuota" in url:
                return 200, json.dumps({"d": {"DailyQuota": 600, "MonthlyQuota": 10000}})
            return 200, json.dumps({"d": None})

        all_urls = ["https://opengsa.mattye.dev/"] + [
            f"https://opengsa.mattye.dev/p/item-{idx}/" for idx in range(649)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            sitemap = _write_sitemap(Path(tmp) / "sitemap.xml", all_urls)
            result = submit_bing_urls.run_submission(
                sitemap,
                max_urls=700,
                env={"OPENGSA_BING_WEBMASTER_API_KEY": "test-key-xyz"},
                transport=fake_transport,
            )

        self.assertTrue(result["ok"])
        self.assertFalse(result["skipped"])
        self.assertEqual(result["total_in_sitemap"], 650)
        self.assertEqual(result["submitted"], 600)
        self.assertEqual(result["batches"], 2)
        self.assertEqual(len(calls), 3)

        quota_method, quota_url, quota_payload, _ = calls[0]
        self.assertEqual(quota_method, "GET")
        self.assertIsNone(quota_payload)
        parsed_q = urllib.parse.parse_qs(urllib.parse.urlsplit(quota_url).query)
        self.assertEqual(parsed_q["siteUrl"], ["https://opengsa.mattye.dev"])
        self.assertEqual(parsed_q["apikey"], ["test-key-xyz"])

        self.assertEqual(calls[1][0], "POST")
        self.assertEqual(len(calls[1][2]["urlList"]), 500)
        self.assertEqual(calls[1][2]["urlList"][0], "https://opengsa.mattye.dev/")
        self.assertEqual(calls[2][0], "POST")
        self.assertEqual(len(calls[2][2]["urlList"]), 100)

    def test_zero_daily_quota_skips_submission(self):
        calls = []

        def fake_transport(method, url, payload, timeout):
            calls.append((method, url))
            return 200, json.dumps({"DailyQuota": 0, "MonthlyQuota": 1000})

        with tempfile.TemporaryDirectory() as tmp:
            sitemap = _write_sitemap(
                Path(tmp) / "sitemap.xml",
                ["https://opengsa.mattye.dev/"],
            )
            result = submit_bing_urls.run_submission(
                sitemap,
                env={"BING_WEBMASTER_API_KEY": "secret-123"},
                transport=fake_transport,
            )

        self.assertTrue(result["ok"])
        self.assertTrue(result["skipped"])
        self.assertEqual(result["reason"], "quota_exhausted")
        self.assertEqual(result["submitted"], 0)
        self.assertEqual(len(calls), 1)

    def test_http_error_redacts_api_key(self):
        secret = "super-secret+bing/key=123"

        def fake_transport(method, url, payload, timeout):
            if "GetUrlSubmissionQuota" in url:
                return 200, json.dumps({"DailyQuota": 500, "MonthlyQuota": 5000})
            return 403, f"Invalid key at ?apikey={secret} and {urllib.parse.quote(secret, safe='')}"

        with tempfile.TemporaryDirectory() as tmp:
            sitemap = _write_sitemap(
                Path(tmp) / "sitemap.xml",
                ["https://opengsa.mattye.dev/"],
            )
            result = submit_bing_urls.run_submission(
                sitemap,
                env={"BING_WEBMASTER_API_KEY": secret},
                transport=fake_transport,
            )

        serialized = json.dumps(result, ensure_ascii=False)
        self.assertFalse(result["ok"])
        self.assertNotIn(secret, serialized)
        self.assertNotIn(urllib.parse.quote(secret, safe=""), serialized)
        self.assertIn("[REDACTED]", serialized)

    def test_pages_workflow_notify_bing_security_invariants(self):
        workflow = (ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8")
        self.assertIn("notify-bing:", workflow)
        self.assertIn("needs: deploy", workflow)
        self.assertIn("continue-on-error: true", workflow)
        self.assertIn("BING_WEBMASTER_API_KEY: ${{ secrets.BING_WEBMASTER_API_KEY }}", workflow)
        self.assertIn(
            "if: github.event_name != 'pull_request' && github.ref == 'refs/heads/main'",
            workflow,
        )
        self.assertIn("persist-credentials: false", workflow)

        uses_refs = re.findall(r"uses:\s*([^\s#]+)", workflow)
        self.assertGreaterEqual(len(uses_refs), 8)
        for ref in uses_refs:
            self.assertRegex(
                ref,
                r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$",
                f"Action must be pinned to a 40-char commit SHA: {ref}",
            )


if __name__ == "__main__":
    unittest.main()
