import unittest
from unittest import mock

from scripts import discover_universities as du

# 合成網站（非真實學校）：首頁 -> 學務處 -> 獎助索引頁；另有一頁只是單篇公告。
PAGES = {
    "https://www.demo.edu.tw/": '<html><head><title>示範大學</title></head><body><nav>'
        '<a href="https://osa.demo.edu.tw/">學務處</a><a href="/news">最新消息</a></nav><main><p>歡迎</p></main></body></html>',
    "https://osa.demo.edu.tw/": '<html><head><title>學務處</title></head><body><nav><a href="/aid">獎助學金專區</a>'
        '<a href="/notice">獎學金得獎名單</a><a href="/one">獎學金公告</a></nav><main><p>學務處首頁</p></main></body></html>',
    "https://osa.demo.edu.tw/aid": '<html><head><title>獎助學金專區</title></head><body><main><h1>獎助學金專區</h1>'
        '<a href="/aid/a">校內獎學金</a><a href="/aid/b">弱勢助學金</a><a href="/aid/c">急難救助金</a><a href="/aid/d">學雜費減免</a></main></body></html>',
    "https://osa.demo.edu.tw/one": '<html><head><title>公告</title></head><body><main><h1>最新公告</h1>'
        '<p>本週行政公告一則。</p></main></body></html>',
    # 單篇公告旁邊列了相關文章：內文區獎助連結超過門檻，但仍不是入口頁。
    "https://osa.demo.edu.tw/post": '<html><head><title>公告</title></head><body><main><h1>【生輔組】辦理115學年度學雜費減免申請事宜</h1>'
        '<a href="/aid/a">校內獎學金</a><a href="/aid/b">弱勢助學金</a><a href="/aid/c">急難救助金</a></main></body></html>',
    "https://osa.demo.edu.tw/p/404-1000-123.php": '<html><head><title>獎學金</title></head><body><main><h1>扶輪社獎助學金</h1>'
        '<a href="/aid/a">校內獎學金</a><a href="/aid/b">弱勢助學金</a><a href="/aid/c">急難救助金</a></main></body></html>',
}


def transport(url, headers, limit):
    if url.endswith("/robots.txt"):
        return {"status": 404, "headers": {}, "body": b""}
    body = PAGES.get(url)
    if body is None:
        return {"status": 404, "headers": {"content-type": "text/html"}, "body": b"not found"}
    return {"status": 200, "headers": {"content-type": "text/html; charset=utf-8"}, "body": body.encode()}


SCHOOL = {"id": "T001", "name": "示範大學", "url": "https://www.demo.edu.tw/"}


def browser():
    return du.Browser(50, transport=transport, sleeper=lambda seconds: None)


class DiscoverTest(unittest.TestCase):
    def test_rule_path_finds_index_page_through_student_affairs(self):
        result = du.discover(SCHOOL, browser(), None, None, {"model_calls": 0})
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["source"], "rule")
        self.assertEqual([e["url"] for e in result["entries"]], ["https://osa.demo.edu.tw/aid"])
        # 得獎名單被排除；單篇公告不是索引頁也不成卡，不會被採用。
        self.assertNotIn("https://osa.demo.edu.tw/notice", [l["url"] for l in result["rule"]["links"]])

    def test_navigation_links_do_not_make_every_page_an_index(self):
        ok, basis = du.verify(browser(), "https://osa.demo.edu.tw/one", "demo.edu.tw")
        self.assertFalse(ok, basis)

    def test_model_answer_is_used_when_verified(self):
        answers = iter([{"action": "open", "n": 1}, {"action": "answer", "n": [1]}])
        fake = lambda provider, messages, cache: ({"raw": "{}", "action": next(answers)}, False)
        with mock.patch.object(du, "ask_model", fake), mock.patch.object(du.time, "sleep"):
            result = du.discover(SCHOOL, browser(), "groq", None, {"model_calls": 5})
        self.assertEqual(result["source"], "model")
        self.assertEqual([e["url"] for e in result["entries"]], ["https://osa.demo.edu.tw/aid"])

    def test_unverified_model_answer_falls_back_to_rules(self):
        answers = iter([{"action": "open", "n": 1}, {"action": "answer", "n": [3]}])  # 第 3 個是單篇公告
        fake = lambda provider, messages, cache: ({"raw": "{}", "action": next(answers)}, False)
        with mock.patch.object(du, "ask_model", fake), mock.patch.object(du.time, "sleep"):
            result = du.discover(SCHOOL, browser(), "groq", None, {"model_calls": 5})
        self.assertEqual(result["source"], "rule")
        self.assertEqual(result["model"]["accepted"], 0)

    def test_model_error_falls_back_to_rules(self):
        def broken(provider, messages, cache):
            raise TimeoutError
        with mock.patch.object(du, "ask_model", broken):
            result = du.discover(SCHOOL, browser(), "groq", None, {"model_calls": 5})
        self.assertEqual(result["source"], "rule")
        self.assertEqual(result["model"]["steps"], [{"stop": "model_error:TimeoutError"}])

    def test_single_notices_are_not_entry_pages(self):
        for url in ("https://osa.demo.edu.tw/post", "https://osa.demo.edu.tw/p/404-1000-123.php"):
            ok, basis = du.verify(browser(), url, "demo.edu.tw")
            self.assertFalse(ok, url)
            self.assertIn("單篇公告", basis)

    def test_rate_limit_records_code_and_pauses_model_for_the_run(self):
        import io
        import urllib.error
        calls = []

        def limited(provider, messages, cache):
            calls.append(1)
            raise urllib.error.HTTPError("https://api", 429, "Too Many Requests", {}, io.BytesIO(b'{"error":"rate limit"}'))
        budget = {"model_calls": 5}
        with mock.patch.object(du, "ask_model", limited):
            first = du.discover(SCHOOL, browser(), "groq", None, budget)
            second = du.discover({**SCHOOL, "id": "T002"}, browser(), "groq", None, budget)
        self.assertEqual(first["model"]["steps"][0]["stop"], "model_error:http_429")
        self.assertIn("rate limit", first["model"]["steps"][0]["message"])
        self.assertEqual(second["model"]["steps"], [{"stop": "model_paused_after_429"}])
        self.assertEqual(len(calls), 1)  # 限速後不重試、不再呼叫
        self.assertEqual(second["source"], "rule")

    def test_model_sees_only_current_page_and_a_short_history(self):
        seen = []
        answers = iter([{"action": "open", "n": 1}, {"action": "answer", "n": [1]}])

        def fake(provider, messages, cache):
            seen.append(messages)
            return {"raw": "{}", "action": next(answers)}, False
        with mock.patch.object(du, "ask_model", fake), mock.patch.object(du.time, "sleep"):
            du.discover(SCHOOL, browser(), "groq", None, {"model_calls": 5})
        self.assertEqual([len(m) for m in seen], [2, 2])
        self.assertIn("已經走過", seen[1][1]["content"])
        self.assertNotIn("最新消息", seen[1][1]["content"])  # 首頁的連結清單不再重送

    def test_timeout_on_one_school_does_not_stop_the_next(self):
        def flaky(url, headers, limit):
            if "slow.edu.tw" in url:
                raise du.ScanError("transport_timeout")
            return transport(url, headers, limit)

        shared = du.Browser(50, transport=flaky, sleeper=lambda _: None)
        slow = {"id": "T000", "name": "逾時大學", "url": "https://www.slow.edu.tw/"}
        first, second = [du.discover(s, shared, None, None, {"model_calls": 0}) for s in (slow, SCHOOL)]
        self.assertEqual(first["status"], "home_unreachable:transport_timeout")
        self.assertEqual(second["status"], "found")

    def test_off_site_links_are_refused(self):
        with self.assertRaises(du.ScanError):
            browser().open("https://evil.example.com/", "demo.edu.tw")

    def test_issue_lists_found_and_missing(self):
        text = du.issue_markdown([
            {"id": "T001", "name": "示範大學", "status": "found", "source": "rule",
             "entries": [{"label": "獎助學金專區", "url": "https://osa.demo.edu.tw/aid", "basis": "索引頁"}]},
            {"id": "T002", "name": "另一所", "status": "not_found", "entries": []}])
        self.assertIn("- [ ] T001 示範大學（rule）網域：osa.demo.edu.tw", text)
        self.assertIn("- T002 另一所（not_found）", text)

    def test_issue_escapes_page_text(self):
        text = du.issue_markdown([{"id": "T001", "name": "示範", "status": "found", "source": "rule",
                                   "entries": [{"label": "@someone [x](y) #5", "url": "https://osa.demo.edu.tw/aid", "basis": "索引頁"}]}])
        self.assertNotIn("@someone", text)
        self.assertNotIn("#5", text)

    def test_only_ticked_schools_become_targets(self):
        results = [{"id": "T001", "status": "found", "entries": [{"url": "https://osa.demo.edu.tw/aid"}]},
                   {"id": "T002", "status": "found", "entries": [{"url": "https://osa.other.edu.tw/aid"}]}]
        body = "- [x] T001 示範（rule）網域：osa.demo.edu.tw\n- [ ] T002 另一所（rule）網域：osa.other.edu.tw\n"
        self.assertEqual(du.approved_targets(body, results), [{"url": "https://osa.demo.edu.tw/aid", "category": du.CATEGORY}])

    def test_two_hop_rule_discovery_finds_sub_office_aid_entry(self):
        two_hop_pages = {
            "https://www.twohop.edu.tw/": (
                '<html><head><title>兩跳示範大學</title></head><body><nav>'
                '<a href="https://www.twohop.edu.tw/units">行政單位</a></nav></body></html>'
            ),
            "https://www.twohop.edu.tw/units": (
                '<html><head><title>行政單位</title></head><body>'
                '<a href="https://osa.twohop.edu.tw/life">生活輔導組</a></body></html>'
            ),
            "https://osa.twohop.edu.tw/life": (
                '<html><head><title>生活輔導組</title></head><body>'
                '<a href="https://osa.twohop.edu.tw/aid">獎助學金資訊</a></body></html>'
            ),
            "https://osa.twohop.edu.tw/aid": (
                '<html><head><title>獎助學金資訊</title></head><body><main>'
                '<a href="/a1">校內獎學金</a><a href="/a2">急難救助</a><a href="/a3">弱勢助學</a>'
                '</main></body></html>'
            ),
        }

        def two_hop_transport(url, headers, limit):
            if url.endswith("/robots.txt"):
                return {"status": 404, "headers": {}, "body": b""}
            body = two_hop_pages.get(url)
            if body is None:
                return {"status": 404, "headers": {"content-type": "text/html"}, "body": b""}
            return {"status": 200, "headers": {"content-type": "text/html; charset=utf-8"}, "body": body.encode()}

        local_browser = du.Browser(50, transport=two_hop_transport, sleeper=lambda _: None)
        result = du.discover({"id": "T201", "name": "兩跳大學", "url": "https://www.twohop.edu.tw/"}, local_browser, None, None, {"model_calls": 0})
        self.assertEqual(result["status"], "found")
        self.assertEqual([e["url"] for e in result["entries"]], ["https://osa.twohop.edu.tw/aid"])

    def test_office_url_pattern_finds_osa_subdomain_even_with_generic_label(self):
        url_pages = {
            "https://www.urldemo.edu.tw/": (
                '<html><head><title>網址模式大學</title></head><body>'
                '<a href="https://osa.urldemo.edu.tw/home">學生專區</a></body></html>'
            ),
            "https://osa.urldemo.edu.tw/home": (
                '<html><head><title>學生專區</title></head><body>'
                '<a href="https://osa.urldemo.edu.tw/aid">獎學金申請專區</a></body></html>'
            ),
            "https://osa.urldemo.edu.tw/aid": (
                '<html><head><title>獎學金申請專區</title></head><body><main>'
                '<a href="/a1">獎學金一</a><a href="/a2">獎學金二</a><a href="/a3">急難救助金</a>'
                '</main></body></html>'
            ),
        }

        def url_transport(url, headers, limit):
            if url.endswith("/robots.txt"):
                return {"status": 404, "headers": {}, "body": b""}
            body = url_pages.get(url)
            if body is None:
                return {"status": 404, "headers": {"content-type": "text/html"}, "body": b""}
            return {"status": 200, "headers": {"content-type": "text/html; charset=utf-8"}, "body": body.encode()}

        local_browser = du.Browser(50, transport=url_transport, sleeper=lambda _: None)
        result = du.discover({"id": "T202", "name": "網址模式大學", "url": "https://www.urldemo.edu.tw/"}, local_browser, None, None, {"model_calls": 0})
        self.assertEqual(result["status"], "found")
        self.assertEqual([e["url"] for e in result["entries"]], ["https://osa.urldemo.edu.tw/aid"])

    def test_auto_pool_fails_over_on_groq_429_to_openrouter(self):
        import io
        import urllib.error
        used_providers = []
        answers = iter([{"action": "open", "n": 1}, {"action": "answer", "n": [1]}])

        def fake_ask(provider, messages, cache):
            used_providers.append(provider)
            if provider == "groq":
                raise urllib.error.HTTPError("https://api", 429, "Too Many Requests", {}, io.BytesIO(b'{"error":"quota"}'))
            return {"raw": "{}", "action": next(answers)}, False

        budget = {"model_calls": 10}
        with mock.patch.object(du, "confirmed_free_list", return_value=["groq", "openrouter"]), \
             mock.patch.object(du, "ask_model", fake_ask), \
             mock.patch.object(du.time, "sleep"):
            result = du.discover(SCHOOL, browser(), "auto_pool", None, budget)
        self.assertEqual(result["source"], "model")
        self.assertEqual([e["url"] for e in result["entries"]], ["https://osa.demo.edu.tw/aid"])
        self.assertIn("groq", budget["paused_providers"])
        self.assertEqual(used_providers, ["groq", "openrouter", "openrouter"])

    def test_retry_not_found_cli_requeues_only_not_found_schools(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            state_path = out_dir / "state.json"
            state_path.write_text(json.dumps({
                "done": {
                    "T1": {"id": "T1", "name": "Found", "status": "found", "source": "rule", "entries": [{"url": "https://a.edu.tw/aid", "label": "獎學金", "basis": "索引頁"}]},
                    "T2": {"id": "T2", "name": "Missing", "status": "not_found", "entries": []},
                    "T3": {"id": "T3", "name": "Down", "status": "home_unreachable:timeout", "entries": []},
                }
            }), encoding="utf-8")
            fake_roster = [
                {"id": "T1", "name": "Found", "url": "https://a.edu.tw/"},
                {"id": "T2", "name": "Missing", "url": "https://b.edu.tw/"},
                {"id": "T3", "name": "Down", "url": "https://c.edu.tw/"},
            ]
            seen_ids = []

            def fake_discover(school, br, prov, cache, budget):
                seen_ids.append(school["id"])
                return {"id": school["id"], "name": school["name"], "status": "not_found", "entries": []}

            with mock.patch.object(du, "schools_without_cards", return_value=fake_roster), \
                 mock.patch.object(du, "discover", fake_discover), \
                 mock.patch("sys.argv", ["discover_universities.py", "--output", str(out_dir), "--provider", "", "--retry-not-found"]):
                du.main()
        self.assertEqual(seen_ids, ["T2"])


if __name__ == "__main__":
    unittest.main()
