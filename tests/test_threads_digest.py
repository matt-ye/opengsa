"""離線測試 Threads 主題分眾產製、語氣切換、Issue HITL 擷取、500 字與則數上限、API 兩段式發布及 Token 續期（不連外）。"""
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
    DATA_TOPICS,
    FRIDAY_ROTATION,
    MAX_POSTS_PER_RUN,
    ROTATION_TOPICS,
    THREADS_HARD_CHAR_LIMIT,
    TOPIC_CONFIG,
    WEDNESDAY_ROTATION,
    _casual_intro,
    _casual_outro,
    build_announcement_posts,
    build_thread_posts,
    collect_digest_items,
    collect_digest_with_fallback,
    draft_issue_markdown,
    extract_posts_from_issue_markdown,
    extract_topic_tag_from_issue_markdown,
    publish_thread,
    refresh_threads_token,
    resolve_topic,
    resolve_topic_tag,
    sanitize_topic_tag,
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


def _make_cand(
    cid,
    opp_id,
    title,
    observed_at,
    deadline=None,
    status="passed",
    category="phd_research",
    resource_kind="scholarship",
    degrees=None,
    scope="nationwide",
):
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
        "category": category,
        "resource_kind": resource_kind,
        "scope": scope,
        "eligibility": {"degrees": degrees or []},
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

        empty_dl = collect_digest_items(
            period="weekly",
            as_of="2027-06-01",
            candidates_bundle=bundle,
            observations=obs,
            unverified_ids={"cand-hand-1"},
            topic="deadlines",
        )
        self.assertEqual(build_thread_posts(empty_dl), [])

    def test_topic_separation_filters_noise_and_keeps_tools_and_k12_isolated(self):
        bundle = {
            "candidates": [
                _make_cand("c-noise", "opp-noise", "最新獎助學金總表", "2026-12-01T09:00:00+08:00", None, category="living_tuition"),
                _make_cand("c-tool", "opp-tool", "GitHub Student Developer Pack", "2026-12-01T09:00:00+08:00", None, category="research_tools", resource_kind="tool_subscription"),
                _make_cand("c-k12", "opp-k12", "臺北市高中職清寒優秀獎學金", "2026-12-01T09:00:00+08:00", None, category="living_tuition", degrees=["senior_high"]),
                _make_cand("c-grad", "opp-grad", "國科會博士生研究獎學金", "2026-12-01T09:00:00+08:00", "2026-12-20", category="phd_research", degrees=["phd"]),
                _make_cand("c-ug", "opp-ug", "12.某大學清寒助學金", "2026-12-01T09:00:00+08:00", None, category="living_tuition", degrees=["undergraduate"]),
            ]
        }
        obs = {"records": {}}

        tools_d = collect_digest_items(as_of="2026-12-05", candidates_bundle=bundle, observations=obs, unverified_ids=set(), topic="tools")
        self.assertEqual([x["slug"] for x in tools_d["featured"]], ["opp-tool"])

        k12_d = collect_digest_items(as_of="2026-12-05", candidates_bundle=bundle, observations=obs, unverified_ids=set(), topic="k12")
        self.assertEqual([x["slug"] for x in k12_d["featured"]], ["opp-k12"])

        grad_d = collect_digest_items(as_of="2026-12-05", candidates_bundle=bundle, observations=obs, unverified_ids=set(), topic="grad")
        self.assertEqual([x["slug"] for x in grad_d["featured"]], ["opp-grad"])

        ug_d = collect_digest_items(as_of="2026-12-05", candidates_bundle=bundle, observations=obs, unverified_ids=set(), topic="undergrad")
        self.assertEqual([x["slug"] for x in ug_d["featured"]], ["opp-ug"])
        self.assertEqual(ug_d["featured"][0]["title"], "某大學清寒助學金")

        seen_fri = {resolve_topic("auto_fri", as_of=f"2026-12-{day:02d}") for day in (4, 11, 18, 25)}
        self.assertEqual(seen_fri, set(FRIDAY_ROTATION))
        # 同一週的週一與週五不會是同一個主題；急難與 K-12 不在任何每週輪播裡。
        for day in (7, 14, 21):
            monday = resolve_topic("auto", as_of=f"2026-12-{day:02d}", event_schedule="47 1 * * 1")
            friday = resolve_topic("auto_fri", as_of=f"2026-12-{day + 4:02d}", event_schedule="47 1 * * 5")
            self.assertEqual({monday, friday}, {"tools", "overseas"})
        seen_wed = {resolve_topic("auto_wed", as_of=f"2026-12-{day:02d}") for day in (2, 9)}
        self.assertEqual(seen_wed, set(WEDNESDAY_ROTATION))
        self.assertEqual(resolve_topic("auto_wed", as_of="2026-12-09", event_schedule="47 1 * * 3"), "undergrad")
        self.assertEqual(resolve_topic("auto_wed", as_of="2026-12-16", event_schedule="47 1 * * 3"), "grad")
        self.assertEqual(resolve_topic("auto_fri", as_of="2026-12-11", event_schedule="47 1 * * 5"), "tools")

    def test_overseas_emergency_recent_and_deadline_fallback(self):
        bundle = {
            "candidates": [
                _make_cand("c-overseas", "opp-overseas", "國科會博士生赴國外研究", "2026-12-01T09:00:00+08:00", None, category="overseas_research", degrees=["phd"]),
                _make_cand("c-emergency", "opp-emergency", "某校學生急難救助辦法", "2026-12-01T09:00:00+08:00", None, category="living_emergency", degrees=["undergraduate"]),
                _make_cand("c-tool", "opp-tool", "AWS Educate", "2026-10-01T09:00:00+08:00", None, category="research_tools", resource_kind="tool_subscription"),
            ]
        }
        obs = {"records": {}}

        ov = collect_digest_items(as_of="2026-12-09", candidates_bundle=bundle, observations=obs, unverified_ids=set(), topic="overseas")
        self.assertEqual([x["slug"] for x in ov["featured"]], ["opp-overseas"])
        self.assertEqual(ov["topic_tag"], "出國研究與會議補助")

        em = collect_digest_items(as_of="2026-12-09", candidates_bundle=bundle, observations=obs, unverified_ids=set(), topic="emergency")
        self.assertEqual([x["slug"] for x in em["featured"]], ["opp-emergency"])
        self.assertEqual(em["topic_tag"], "急難救助與生活扶助")

        # deadlines has 0 expiring on 2026-12-09 -> falls back to recent (14-day observed items).
        fb_recent = collect_digest_with_fallback(
            as_of="2026-12-09",
            candidates_bundle=bundle,
            observations=obs,
            unverified_ids=set(),
            topic="deadlines",
            allow_deadline_fallback=True,
        )
        self.assertEqual(fb_recent["topic"], "recent")
        self.assertEqual(fb_recent["fallback_from"], "deadlines")
        self.assertEqual(fb_recent["topic_tag"], "新收錄獎助精選")
        self.assertTrue(len(fb_recent["featured"]) >= 1)

        # Far-future date with 0 deadlines and 0 recent -> falls back cleanly to evergreen tools.
        fb_tools = collect_digest_with_fallback(
            as_of="2027-06-01",
            candidates_bundle=bundle,
            observations=obs,
            unverified_ids=set(),
            topic="deadlines",
            allow_deadline_fallback=True,
        )
        self.assertEqual(fb_tools["topic"], "tools")
        self.assertEqual(fb_tools["fallback_from"], "deadlines")
        self.assertEqual([x["slug"] for x in fb_tools["featured"]], ["opp-tool"])

    def test_casual_and_formal_posts_respect_char_limits_and_url_placement(self):
        cands = [
            _make_cand(f"cand-{i:02d}", f"opp-{i:02d}", f"合成{chr(64 + i)}基金會研究獎學金方案", "2026-11-30T09:00:00+08:00", f"2026-12-{(i % 14) + 2:02d}")
            for i in range(1, 12)
        ]
        digest = collect_digest_items(
            as_of="2026-12-01",
            candidates_bundle={"candidates": cands},
            observations={"records": {}},
            unverified_ids=set(),
            topic="deadlines",
        )
        casual_posts = build_thread_posts(digest, tone="casual")
        self.assertGreaterEqual(len(casual_posts), 2)
        self.assertLessEqual(len(casual_posts), MAX_POSTS_PER_RUN)
        for p in casual_posts:
            self.assertLessEqual(len(p), THREADS_HARD_CHAR_LIMIT)
            self.assertNotIn("👇", p)
            self.assertNotIn("🏷️", p)
        self.assertNotIn("[OpenGSA]", casual_posts[0])
        self.assertIn("\n\n▸ ", casual_posts[0])
        self.assertNotIn("http", casual_posts[0])
        self.assertNotIn("[OpenGSA]", casual_posts[1])
        self.assertIn("\n\n", casual_posts[1])
        self.assertIn("1. ", casual_posts[1])
        self.assertRegex(casual_posts[1], r"\n(?:⏰ |▸ )")
        self.assertTrue(casual_posts[-1].startswith("[OpenGSA] "))
        self.assertIn("https://opengsa.mattye.dev/deadlines/upcoming/", casual_posts[-1])

        topic_prefixes = {
            "grad": "[OpenGSA] #碩博研究獎助",
            "undergrad": "[OpenGSA] #大學獎助學金",
            "overseas": "[OpenGSA] #出國研究與會議補助",
            "emergency": "[OpenGSA] #急難救助與生活扶助",
            "k12": "[OpenGSA] #國高中職獎助學金",
            "tools": "[OpenGSA] #學生軟體與AI優惠",
        }
        topic_cands = [
            _make_cand("tg", "opp-tg", "國科會博士生研究獎學金", "2026-12-01T09:00:00+08:00", None, category="phd_research", degrees=["phd"]),
            _make_cand("tu", "opp-tu", "某大學清寒助學金", "2026-12-01T09:00:00+08:00", None, category="living_tuition", degrees=["undergraduate"]),
            _make_cand("to", "opp-to", "國科會補助出席國際會議", "2026-12-01T09:00:00+08:00", None, category="international_conference", degrees=["phd"]),
            _make_cand("te", "opp-te", "某校學生急難救助", "2026-12-01T09:00:00+08:00", None, category="living_emergency", degrees=["undergraduate"]),
            _make_cand("tk", "opp-tk", "某高中職獎助學金", "2026-12-01T09:00:00+08:00", None, category="living_tuition", degrees=["senior_high"]),
            _make_cand("tt", "opp-tt", "GitHub Student Pack", "2026-12-01T09:00:00+08:00", None, category="research_tools", resource_kind="tool_subscription"),
        ]
        for tname, expected_prefix in topic_prefixes.items():
            td = collect_digest_items(as_of="2026-12-05", candidates_bundle={"candidates": topic_cands}, observations={"records": {}}, unverified_ids=set(), topic=tname)
            tposts = build_thread_posts(td, tone="casual")
            self.assertNotIn("[OpenGSA]", tposts[0], (tname, expected_prefix))
            self.assertNotIn("http", tposts[0])
            self.assertNotIn("[OpenGSA]", tposts[1])
            self.assertTrue(tposts[-1].startswith("[OpenGSA] "))
            for p in tposts:
                self.assertLessEqual(len(p), THREADS_HARD_CHAR_LIMIT)
                self.assertNotIn("👇", p)

        formal_ann = build_announcement_posts(
            {
                "title": "新主題專區上線",
                "summary": "新增博士、AI 工具與近期截止獨立頁。",
                "highlights": ["支援條件篩選與甘特時間軸", "提供截止倒數 RSS 訂閱"],
                "cta_url": "https://opengsa.mattye.dev/",
                "as_of": "2026-12-05",
            }
        )
        self.assertEqual(len(formal_ann), 3)
        self.assertTrue(formal_ann[0].startswith("[OpenGSA] #系統服務公告｜2026-12-05"))
        for p in formal_ann:
            self.assertLessEqual(len(p), THREADS_HARD_CHAR_LIMIT)

        md = draft_issue_markdown(digest, casual_posts, {"published": False, "reason": "draft_only"})
        self.assertIn("threads-approved", md)
        extracted = extract_posts_from_issue_markdown(md)
        self.assertEqual(extracted, casual_posts)

    def test_item_lines_say_who_announced_the_programme(self):
        from scripts.threads_digest import _format_casual_item_line, _format_formal_item_line, _source_label
        card = lambda url, announcer="待查": {"organizations": {"announcer": {"text": announcer}}, "source_metadata": {"url": url}}
        # 公告單位有寫就用；沒寫用來源網站對應的校名；名冊沒有的用網域，不猜主辦單位。
        self.assertEqual(_source_label(card("https://x.test/a", "臺北市政府青年局")), "臺北市政府青年局")
        self.assertEqual(_source_label(card("https://osa.nccu.edu.tw/p/1")), "國立政治大學")
        self.assertEqual(_source_label(card("https://www.ht.org.tw/a")), "ht.org.tw")
        self.assertEqual(_source_label(card("https://www.edu.tw/a")), "www.edu.tw")
        self.assertEqual(_source_label({}), "")

        item = {"title": "急難慰助金", "source": "國立成功大學", "short_label": "急難支持", "deadline": None, "scope": "nationwide", "url": "https://opengsa.mattye.dev/p/x/"}
        self.assertEqual(_format_casual_item_line(item, index=2), "2. 急難慰助金\n▸ 國立成功大學｜急難支持")
        self.assertEqual(_format_casual_item_line({**item, "deadline": "2026-12-31"}, index=1), "1. 急難慰助金\n⏰ 12/31 截止｜國立成功大學")
        self.assertIn("急難慰助金（國立成功大學）", _format_formal_item_line(item))
        # 標題已經寫出單位或品牌就不重複。
        named = {**item, "title": "國立成功大學學生急難慰助金實施辦法"}
        self.assertEqual(_format_casual_item_line(named, index=1), "1. 國立成功大學學生急難慰助金實施辦法\n▸ 急難支持")
        brand = {**item, "title": "Microsoft Research PhD Fellowship", "source": "microsoft.com", "short_label": "博士研究"}
        self.assertEqual(_format_casual_item_line(brand, index=1), "1. Microsoft Research PhD Fellowship\n▸ 博士研究")

    def test_intro_and_outro_rotate_by_iso_week(self):
        from datetime import date, timedelta

        for topic in DATA_TOPICS:
            step_weeks = len(WEDNESDAY_ROTATION) if topic in WEDNESDAY_ROTATION else 1
            base = date(2026, 2, 2)
            dates = [(base + timedelta(weeks=step_weeks * i)).isoformat() for i in range(4)]
            digests = [
                {"topic": topic, "as_of": d, "total_topic_programmes": 999, "expiring_count": 999, "deadline_window_days": 30}
                for d in dates
            ]
            intros = [_casual_intro(d, 5) for d in digests]
            self.assertEqual(len(set(intros)), 4, topic)
            for intro in intros:
                self.assertNotIn("http", intro)
                self.assertLessEqual(len(intro), THREADS_HARD_CHAR_LIMIT)

            outros = [_casual_outro(d, TOPIC_CONFIG[topic]) for d in digests[:3]]
            self.assertEqual(len({o.rsplit("\n\n", 1)[1] for o in outros}), 3, topic)
            for outro in outros:
                self.assertLessEqual(len(outro), THREADS_HARD_CHAR_LIMIT)
                for bait in ("+1", "幫轉", "轉傳"):
                    self.assertNotIn(bait, outro)

    def test_extract_posts_from_issue_markdown_rejects_empty_or_oversized_blocks(self):
        with self.assertRaises(ValueError):
            extract_posts_from_issue_markdown("# No fenced text here")
        oversized = "## 第 1/1 則\n\n```text\n" + ("字" * 501) + "\n```"
        with self.assertRaises(ValueError):
            extract_posts_from_issue_markdown(oversized)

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

    def test_sanitize_and_resolve_topic_tag(self):
        self.assertEqual(sanitize_topic_tag(" #近期截止獎助 "), "近期截止獎助")
        self.assertEqual(sanitize_topic_tag("字" * 50), "字" * 50)
        for bad in (None, "", "  ", "#", "字" * 51, "a.b", "A&B"):
            self.assertEqual(sanitize_topic_tag(bad), "", bad)
        for topic in TOPIC_CONFIG:
            tag = resolve_topic_tag(topic)
            self.assertTrue(0 < len(tag) <= 50, topic)
            self.assertFalse(set("#.&") & set(tag), topic)
        self.assertEqual(resolve_topic_tag("unknown"), "獎助學金資訊")

    def test_topic_tag_round_trips_through_issue_markdown(self):
        md = draft_issue_markdown({"topic": "grad", "as_of": "2026-12-05"}, ["首則"])
        self.assertIn("- Threads 主題標籤：`碩博研究獎助`", md)
        self.assertEqual(extract_topic_tag_from_issue_markdown(md), "碩博研究獎助")

        edited = md.replace("標籤：`碩博研究獎助`", "標籤：`#自訂標籤`")
        self.assertEqual(extract_topic_tag_from_issue_markdown(edited), "自訂標籤")

        legacy = md.replace("- Threads 主題標籤：`碩博研究獎助`\n", "")
        self.assertNotIn("Threads 主題標籤", legacy)
        self.assertEqual(extract_topic_tag_from_issue_markdown(legacy.replace("\n", "\r\n")), "碩博研究獎助")
        self.assertEqual(extract_topic_tag_from_issue_markdown("# 無 metadata"), "")

    def test_publish_thread_sends_topic_tag_on_every_post_or_not_at_all(self):
        def run(**kwargs):
            creates = []

            def transport(req, timeout=25):
                if req.full_url.endswith("/threads"):
                    creates.append(urllib.parse.parse_qs(req.data.decode("utf-8")))
                return FakeHTTPResponse({"id": "x"})

            result = publish_thread(["一", "二", "三"], "123", "THQW-SYNTH", transport=transport, container_wait_seconds=0, **kwargs)
            self.assertTrue(result["published"])
            self.assertEqual(len(creates), 3)
            return result, creates

        result, creates = run(topic_tag="#近期截止獎助")
        self.assertEqual(result["topic_tag"], "近期截止獎助")
        for params in creates:
            self.assertEqual(params["topic_tag"], ["近期截止獎助"])

        for kwargs in ({}, {"topic_tag": "a.b"}, {"topic_tag": "A&B"}):
            result, creates = run(**kwargs)
            self.assertIsNone(result["topic_tag"])
            for params in creates:
                self.assertNotIn("topic_tag", params)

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

    def test_script_starts_without_third_party_packages(self):
        # verify_auth、refresh_token、publish 三個 job 不跑 pip install，載入階段只能用標準函式庫。
        import subprocess
        code = (
            "import sys, importlib.abc\n"
            "class Block(importlib.abc.MetaPathFinder):\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name.split('.')[0] in ('bs4', 'pypdf', 'requests'):\n"
            "            raise ModuleNotFoundError(name)\n"
            "sys.meta_path.insert(0, Block())\n"
            "import scripts.threads_digest\n"
        )
        done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr[-400:])

    def test_verify_threads_auth_validates_id_and_redacts_errors(self):
        token = "THQW-VERIFY-TOKEN-777"
        self.assertEqual(verify_threads_auth("", token)["reason"], "missing_threads_credentials")
        self.assertEqual(verify_threads_auth("123", "")["reason"], "missing_threads_credentials")

        def match_transport(req, timeout=25):
            if "/threads_insights?" in req.full_url:
                return FakeHTTPResponse({"data": []})
            self.assertIn("fields=id%2Cusername", req.full_url)
            return FakeHTTPResponse({"id": "123456789", "username": "opengsa.tw"})

        ok = verify_threads_auth("123456789", token, transport=match_transport)
        self.assertTrue(ok["ok"])
        self.assertTrue(ok["insights_access"])

        def no_insights_transport(req, timeout=25):
            if "/threads_insights?" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b"{}"))
            return FakeHTTPResponse({"id": "123456789", "username": "opengsa.tw"})

        without = verify_threads_auth("123456789", token, transport=no_insights_transport)
        self.assertTrue(without["ok"])
        self.assertFalse(without["insights_access"])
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
        # 每週三則草稿改由 Cloudflare Worker 準時啟動；workflow 自己不再排，Worker 的排程要留著。
        self.assertNotRegex(raw, r"cron: '47 1 \* \* [135]'")
        trigger = (ROOT / "workers/threads-trigger/wrangler.toml").read_text(encoding="utf-8")
        self.assertIn('crons = ["47 1 * * MON", "47 1 * * WED", "47 1 * * FRI"]', trigger)
        for topic in ("auto_mon", "auto_wed", "auto_fri"):
            self.assertIn(f"- {topic}\n", raw)
            self.assertIn(topic, (ROOT / "workers/threads-trigger/src/index.js").read_text(encoding="utf-8"))
        self.assertIn("23 3 1,15 * *", raw)
        self.assertIn("--allow-deadline-fallback", raw)
        self.assertIn("\n  verify_auth:\n", raw)
        self.assertIn("\n  refresh_token:\n", raw)
        self.assertIn("\n  generate:\n", raw)
        self.assertIn("\n  issue:\n", raw)
        self.assertIn("\n  publish_approved_issue:\n", raw)

        before_issue, after_issue = raw.split("\n  issue:\n", 1)
        issue_job, hitl_job = after_issue.split("\n  publish_approved_issue:\n", 1)
        generate_job = before_issue.split("\n  generate:\n", 1)[1]

        self.assertIn("--verify-auth", raw)
        self.assertIn("--refresh-token", raw)
        self.assertIn("--publish-from-issue-file", hitl_job)
        self.assertIn("OPENGSA_THREADS_AUTO_PUBLISH", generate_job)
        self.assertRegex(generate_job, r"contents:\s*read\b")
        self.assertNotIn("OPENGSA_SECRET_ROTATE_TOKEN", generate_job)
        self.assertNotIn("OPENGSA_SECRET_ROTATE_TOKEN", issue_job)
        self.assertNotIn("OPENGSA_SECRET_ROTATE_TOKEN", hitl_job)
        self.assertNotIn("OPENGSA_THREADS_ACCESS_TOKEN", issue_job)
        self.assertNotIn("OPENGSA_THREADS_USER_ID", issue_job)
        self.assertIn("persist-credentials: false", generate_job)
        self.assertIn("github.event.label.name == 'threads-approved'", hitl_job)
        self.assertIn("github.event.sender.login == github.repository_owner", hitl_job)
        self.assertRegex(issue_job, r"needs:\s*generate\b")
        self.assertRegex(issue_job, r"issues:\s*write\b")
        self.assertRegex(hitl_job, r"issues:\s*write\b")

        sha_re = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$")
        uses_values = re.findall(r"uses:\s*([^\s#]+)", raw)
        self.assertGreaterEqual(len(uses_values), 7)
        for uses in uses_values:
            self.assertRegex(uses, sha_re)

        self.assertIn("should_publish", raw)
        self.assertIn('"--output", "work/threads-digest"', raw)
        self.assertIn("threads-draft", raw)
        self.assertIn("threads-approved", raw)
        self.assertIn("threads-published", raw)


if __name__ == "__main__":
    unittest.main()
