"""離線測試 Threads 週／月報產製、500 字與則數上限、API 兩段式發布及 Token 續期（不連外）。"""
import io
import json
from pathlib import Path
import re
import sys
import unittest
import urllib.error
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.threads_digest import (
    MAX_POSTS_PER_RUN,
    THREADS_HARD_CHAR_LIMIT,
    build_thread_posts,
    collect_digest_items,
    draft_issue_markdown,
    publish_thread,
    refresh_threads_token,
    verify_threads_auth,
)


class FakeHTTPResponse:
    def __init__(self, payload):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _make_cand(cid, opp_id, title, observed_at, deadline=None, status="passed"):
    steps = []
    if deadline:
        steps.append(
            {
                "actor": "student",
                "action": "線上申請",
                "deadline": {"kind": "date", "value": deadline, "timezone": "Asia/Taipei", "note": "明載日期"},
                "refs": [{"source": opp_id, "locator": "p#1"}],
            }
        )
    return {
        "candidate_id": cid,
        "opportunity_id": opp_id,
        "title": title,
        "category": "phd_research",
        "schedule": {"steps": steps},
        "source_metadata": {"observed_at": observed_at},
        "verification": {"status": status, "errors": []},
    }


class ThreadsDigestTests(unittest.TestCase):
    def test_weekly_and_monthly_collection_filters_unverified_and_deduplicates_opportunities(self):
        bundle = {
            "candidates": [
                _make_cand("cand-hand-1", "hand-opp", "未驗證手寫方案", "2026-11-30T10:00:00+08:00", "2026-12-10"),
                _make_cand("cand-fail-1", "fail-opp", "檢核失敗方案", "2026-11-30T10:00:00+08:00", "2026-12-10", status="failed_automated_checks"),
                _make_cand("cand-soon-a", "same-opp", "合成研究獎助（公告）", "2026-11-28T09:00:00+08:00", "2026-12-08"),
                _make_cand("cand-soon-b", "same-opp", "合成研究獎助（辦法）", "2026-10-01T09:00:00+08:00", "2026-12-12"),
                _make_cand("cand-mid", "mid-opp", "合成跨月方案", "2026-11-10T09:00:00+08:00", "2026-12-28"),
                _make_cand("cand-new-nodl", "new-opp", "合成新工具資源", "2026-11-29T09:00:00+08:00", None),
            ]
        }
        obs = {"records": {}}

        weekly = collect_digest_items(
            period="weekly",
            as_of="2026-12-01",
            candidates_bundle=bundle,
            observations=obs,
            unverified_ids={"cand-hand-1"},
        )
        self.assertEqual([x["slug"] for x in weekly["expiring"]], ["same-opp"])
        self.assertEqual(weekly["expiring"][0]["deadline"], "2026-12-08")
        self.assertEqual([x["slug"] for x in weekly["new_items"]], ["new-opp"])
        self.assertEqual(weekly["new_count"], 2)

        monthly = collect_digest_items(
            period="monthly",
            as_of="2026-12-01",
            candidates_bundle=bundle,
            observations=obs,
            unverified_ids={"cand-hand-1"},
        )
        self.assertEqual([x["slug"] for x in monthly["expiring"]], ["same-opp", "mid-opp"])

        empty = collect_digest_items(
            period="weekly",
            as_of="2027-06-01",
            candidates_bundle=bundle,
            observations=obs,
            unverified_ids={"cand-hand-1"},
        )
        self.assertEqual(build_thread_posts(empty), [])

    def test_build_thread_posts_respects_char_and_post_caps_for_large_lists(self):
        cands = [
            _make_cand(f"cand-{i:02d}", f"opp-{i:02d}", f"合成獎學金方案測試名稱第{i:02d}號獎助辦法與規定", "2026-11-30T09:00:00+08:00", f"2026-12-{(i % 14) + 2:02d}")
            for i in range(1, 26)
        ] + [
            _make_cand(f"cand-new-{i:02d}", f"new-{i:02d}", f"合成新收錄 AI 算力資源 {i:02d}", "2026-11-29T09:00:00+08:00", None)
            for i in range(1, 10)
        ]
        digest = collect_digest_items(
            period="monthly",
            as_of="2026-12-01",
            candidates_bundle={"candidates": cands},
            observations={"records": {}},
            unverified_ids=set(),
        )
        posts = build_thread_posts(digest)
        self.assertGreaterEqual(len(posts), 3)
        self.assertLessEqual(len(posts), MAX_POSTS_PER_RUN)
        for p in posts:
            self.assertLessEqual(len(p), THREADS_HARD_CHAR_LIMIT)
        md = draft_issue_markdown(digest, posts, {"published": False, "reason": "draft_only"})
        self.assertIn(f"第 1/{len(posts)} 則", md)
        self.assertIn("https://opengsa.mattye.dev/p/opp-01/", "\n".join(posts))

    def test_publish_thread_creates_reply_chain_and_redacts_secrets_on_error(self):
        posts = ["首則摘要", "第二則明細", "第三則結語"]
        token = "THQW-SYNTH-ACCESS-TOKEN-999"
        calls = []

        def transport(req, timeout=25):
            qs = urllib.parse.parse_qs(req.data.decode("utf-8"))
            calls.append((req.full_url, qs))
            step = len(calls)
            if req.full_url.endswith("/threads"):
                return FakeHTTPResponse({"id": f"container-{step}"})
            if req.full_url.endswith("/threads_publish"):
                return FakeHTTPResponse({"id": f"post-{step}"})
            raise AssertionError(req.full_url)

        no_creds = publish_thread(posts, "", "", transport=lambda *a, **k: None)
        self.assertFalse(no_creds["published"])
        self.assertEqual(no_creds["reason"], "missing_threads_credentials")

        result = publish_thread(posts, "123456789", token, transport=transport, sleep_fn=lambda _: None, container_wait_seconds=0)
        self.assertTrue(result["published"])
        self.assertEqual(len(result["post_ids"]), 3)
        self.assertEqual(len(calls), 6)
        self.assertNotIn("reply_to_id", calls[0][1])
        self.assertEqual(calls[2][1]["reply_to_id"], [result["post_ids"][0]])
        self.assertEqual(calls[4][1]["reply_to_id"], [result["post_ids"][1]])

        def failing_transport(req, timeout=25):
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                {},
                io.BytesIO(f"invalid token {token}".encode("utf-8")),
            )

        with self.assertRaises(RuntimeError) as ctx:
            publish_thread(["單則測試"], "123456789", token, transport=failing_transport, container_wait_seconds=0)
        self.assertNotIn(token, str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))

    def test_refresh_threads_token_returns_new_token_and_redacts_failures(self):
        old_token = "THQW-OLD-TOKEN-111"
        new_token = "THQW-NEW-TOKEN-222"

        def ok_transport(req, timeout=25):
            self.assertIn("grant_type=th_refresh_token", req.full_url)
            self.assertIn(old_token, req.full_url)
            return FakeHTTPResponse({"access_token": new_token, "token_type": "bearer", "expires_in": 5184000})

        ok = refresh_threads_token(old_token, transport=ok_transport)
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["access_token"], new_token)
        self.assertEqual(ok["expires_in"], 5184000)

        def err_transport(req, timeout=25):
            raise urllib.error.HTTPError(
                req.full_url,
                401,
                "Unauthorized",
                {},
                io.BytesIO(f"bad access_token={old_token}".encode("utf-8")),
            )

        bad = refresh_threads_token(old_token, transport=err_transport)
        self.assertFalse(bad["ok"])
        self.assertNotIn(old_token, bad["reason"])

    def test_verify_threads_auth_validates_id_and_redacts_errors(self):
        token = "THQW-VERIFY-TOKEN-777"
        self.assertEqual(verify_threads_auth("", token)["reason"], "missing_threads_credentials")
        self.assertEqual(verify_threads_auth("123", "")["reason"], "missing_threads_credentials")

        def match_transport(req, timeout=25):
            self.assertIn("fields=id%2Cusername", req.full_url)
            return FakeHTTPResponse({"id": "123456789", "username": "opengsa.tw"})

        ok = verify_threads_auth("123456789", token, transport=match_transport)
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["username"], "opengsa.tw")
        self.assertEqual(ok["user_id"], "123456789")

        ok_me = verify_threads_auth("me", token, transport=match_transport)
        self.assertTrue(ok_me["ok"])

        mismatch = verify_threads_auth("999999999", token, transport=match_transport)
        self.assertFalse(mismatch["ok"])
        self.assertEqual(mismatch["reason"], "user_id_mismatch")
        self.assertEqual(
            mismatch["diagnostics"],
            {
                "token_len": len(token),
                "starts_with_TH": True,
                "has_inner_whitespace": False,
                "user_id_is_digits": True,
            },
        )

        def err_transport(req, timeout=25):
            raise urllib.error.HTTPError(
                req.full_url,
                401,
                "Unauthorized",
                {},
                io.BytesIO(f"bad token {token}".encode("utf-8")),
            )

        bad = verify_threads_auth("123456789", token, transport=err_transport)
        self.assertFalse(bad["ok"])
        self.assertNotIn(token, bad["reason"])
        self.assertIn("[REDACTED]", bad["reason"])
        self.assertEqual(
            bad["diagnostics"],
            {
                "token_len": len(token),
                "starts_with_TH": True,
                "has_inner_whitespace": False,
                "user_id_is_digits": True,
            },
        )
        self.assertNotIn(token, str(bad["diagnostics"]))

    def test_threads_digest_workflow_is_sha_pinned_isolated_and_gated(self):
        wf_path = ROOT / ".github/workflows/threads-digest.yml"
        raw = wf_path.read_text(encoding="utf-8")

        self.assertIn("name: Threads digest and publish", raw)
        self.assertRegex(raw, r"(?m)^permissions:\s*\n\s+contents:\s*read\b")
        self.assertRegex(raw, r"(?m)^concurrency:\s*\n\s+group:\s*threads-digest\s*\n\s+cancel-in-progress:\s*false\b")
        self.assertIn("workflow_dispatch:", raw)
        self.assertIn("verify_auth", raw)
        self.assertIn("refresh_token", raw)
        self.assertIn("47 2 * * 1", raw)
        self.assertIn("17 3 1 * *", raw)
        self.assertIn("23 3 1,15 * *", raw)
        self.assertIn("\n  verify_auth:\n", raw)
        self.assertIn("\n  refresh_token:\n", raw)
        self.assertIn("\n  generate:\n", raw)
        self.assertIn("\n  issue:\n", raw)

        before_issue, issue_job = raw.split("\n  issue:\n", 1)
        generate_job = before_issue.split("\n  generate:\n", 1)[1]
        self.assertIn("--verify-auth", raw)
        self.assertIn("--refresh-token", raw)
        self.assertIn("--publish", generate_job)
        self.assertRegex(generate_job, r"contents:\s*read\b")
        self.assertNotIn("OPENGSA_SECRET_ROTATE_TOKEN", generate_job)
        self.assertNotIn("OPENGSA_SECRET_ROTATE_TOKEN", issue_job)
        self.assertNotIn("OPENGSA_THREADS_ACCESS_TOKEN", issue_job)
        self.assertNotIn("OPENGSA_THREADS_USER_ID", issue_job)
        self.assertIn("persist-credentials: false", generate_job)
        self.assertRegex(issue_job, r"needs:\s*generate\b")
        self.assertRegex(issue_job, r"issues:\s*write\b")

        sha_re = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$")
        uses_values = re.findall(r"uses:\s*([^\s#]+)", raw)
        self.assertGreaterEqual(len(uses_values), 6)
        for uses in uses_values:
            self.assertRegex(uses, sha_re)

        self.assertIn("should_publish", raw)
        self.assertIn("--output work/threads-digest", raw)
        self.assertIn("Threads 週報草稿（待貼上發布）", raw)
        self.assertIn("Threads 月報草稿（待貼上發布）", raw)


if __name__ == "__main__":
    unittest.main()
