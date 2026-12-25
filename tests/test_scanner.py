"""全為合成離線樣本；任何測試都不連外或呼叫模型。"""
from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
from scripts.scan_sources import (MAX_REFETCH_ATTEMPTS, ROOT, VERSION, Fetcher, ScanError, digest, evidence_mentions,
                                 html_document, markdown_report, node_get, pdf_document, robots_policy, safe_url, read_any_source, resolved_revisions, scan, scan_and_extract, validate_config)

CONFIG = json.loads((ROOT / "data/scan-sources.json").read_text(encoding="utf-8"))


def response(body=b"", status=200, **headers):
    return {"status": status, "headers": {"content-type": "text/html", **headers}, "body": body}


def fixture(source, extra="", outside=""):
    selector = source["body_selector"]
    cls = selector.lstrip(".") if selector.startswith(".") else "content"
    prefix = source.get("start_marker", "")
    words = " ".join(source["required_markers"])
    return (f'<html><body><nav>{outside}</nav><div class="{cls}"><h2>{prefix}</h2>'
            f'<p>{words}</p><p>此為合成測試資料，不是真實方案。申請資格不含在職學生，尚須人工查核。'
            f'舊年度及新梯次必須分開處理，不將機關日期當成學生日期。這是離線驗證文字。</p>{extra}</div></body></html>').encode()


def text_pdf():
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
    stream = DecodedStreamObject()
    stream.set_data(b'BT /F1 10 Tf 10 100 Td (Synthetic rule: deadline 2027-03-01 eligibility pending) Tj ET')
    page[NameObject('/Contents')] = stream
    output = BytesIO();writer.write(output)
    return output.getvalue()


class PendingContextTests(unittest.TestCase):
    """待審項目不能因為錯過當輪就永遠變成 needs_context。全為合成假頁。"""
    URL = "https://scholarship.opengsa-synthetic.example/news/phd-2026"

    def setUp(self):
        self.page = (ROOT / "tests/fixtures/source-intake/announcement.html").read_bytes()
        self.source = {"id": "synthetic-foundation-2026", "title": "合成基金會115學年度研究生獎學金", "url": self.URL, "body_selector": "article", "required_markers": ["申請資格"],
                       "pdf_include": [], "max_pdfs": 0, "review_note": "合成來源。", "evidence_mode": "short_excerpt", "category": "phd_research", "resource_kind": "scholarship", "scope": "nationwide"}
        self.config = {**deepcopy(CONFIG), "sources": [self.source], "allowed_hosts": ["scholarship.opengsa-synthetic.example"], "minimum_host_interval_seconds": 0}
        self.pilot = json.loads((ROOT / "data/pilot.json").read_text(encoding="utf-8"))
        self.requests = []

    def run_round(self, previous, page=None, config=None):
        def transport(url, headers, limit):
            self.requests.append(url)
            if url.endswith("robots.txt"):
                return response(status=404)
            return response(page if page is not None else self.page) if page != b"" else response(status=500)
        config = config or self.config
        fetcher = Fetcher(config, transport=transport, sleeper=lambda seconds: None)
        return scan_and_extract(config, previous, fetcher, set(), json.loads((ROOT / "data/scan-reviews.json").read_text(encoding="utf-8")), self.pilot)

    def statuses(self, bundle):
        return [c["verification"]["status"] for c in bundle["candidates"]]

    def test_card_read_once_stays_proposable_when_the_source_is_down_later(self):
        state, _, first, _, _ = self.run_round(None)
        self.assertIn(self.statuses(first)[0], ("passed_automated_checks", "passed_with_gaps"))
        self.requests.clear()
        state, _, later, summary, _ = self.run_round(state, page=b"")
        self.assertEqual(self.statuses(later), self.statuses(first))
        self.assertEqual(summary["carried_forward_candidates"], 1)
        self.assertNotIn("needs_context", self.statuses(later))

    def test_new_revision_replaces_the_old_one_for_the_same_url(self):
        state, _, _, _, _ = self.run_round(None)
        page = self.page.replace("115年4月15日".encode(), "115年5月20日".encode())
        state, _, bundle, _, _ = self.run_round(state, page=page)
        self.assertEqual(len(state["pending"]), 1)
        self.assertEqual(len(bundle["candidates"]), 1)
        self.assertIn("2026-05-20", json.dumps(bundle["candidates"][0]["schedule"], ensure_ascii=False))

    def test_old_state_without_extraction_is_refetched_within_the_reserve(self):
        state, _, _, _, _ = self.run_round(None)
        state.pop("extractions")
        # 掃描沒有額度了，只剩保留給待審項目的請求。
        tight = {**self.config, "max_requests": 2}
        self.requests.clear()
        _, report, bundle, _, _ = self.run_round(state, config=tight)
        self.assertNotIn("needs_context", self.statuses(bundle))
        self.assertEqual(report["http_requests"], 2)

    def test_counter_change_alone_is_not_a_stale_revision(self):
        state, _, _, _, _ = self.run_round(None)
        state.pop("extractions")
        tight = {**self.config, "max_requests": 2}
        page = self.page.replace(b"</body>", b"<!-- visitor 12345 --></body>")
        _, _, bundle, _, _ = self.run_round(state, page=page, config=tight)
        self.assertNotIn("needs_context", self.statuses(bundle))

    def test_changed_page_is_not_extracted_under_the_old_revision(self):
        state, _, _, _, _ = self.run_round(None)
        state.pop("extractions")
        tight = {**self.config, "max_requests": 2}
        page = self.page.replace("115年4月15日".encode(), "115年5月20日".encode())
        self.assertNotEqual(page, self.page)
        _, _, bundle, _, _ = self.run_round(state, page=page, config=tight)
        self.assertEqual(self.statuses(bundle), ["needs_context"])

    def test_item_that_never_extracts_stops_taking_requests_and_is_read_again_later(self):
        state, _, _, _, _ = self.run_round(None)
        state.pop("extractions")
        tight = {**self.config, "max_requests": 2}
        page = self.page.replace("115年4月15日".encode(), "115年5月20日".encode())
        for _ in range(MAX_REFETCH_ATTEMPTS):
            self.assertEqual(len(state["pending"]), 1)
            state, report, _, _, _ = self.run_round(state, page=page, config=tight)
        self.assertEqual((state["pending"], report["abandoned_pending"]), ({}, [self.URL]))
        # 雜湊忘掉了，下一輪正常額度讀到就重新成卡。
        state, _, bundle, _, _ = self.run_round(state, page=page)
        self.assertNotIn("needs_context", self.statuses(bundle))
        self.assertEqual(len(state["pending"]), 1)

    def test_stored_extraction_is_dropped_when_the_extractor_changes(self):
        state, _, _, _, _ = self.run_round(None)
        for value in state["extractions"].values():
            value["extractor"] = "older"
        tight = {**self.config, "max_requests": 2}
        _, _, bundle, summary, _ = self.run_round(state, config=tight)
        self.assertEqual(summary["carried_forward_candidates"], 0)
        self.assertNotIn("needs_context", self.statuses(bundle))


class ScannerTests(unittest.TestCase):
    def config(self, count=1):
        config = deepcopy(CONFIG)
        config['sources'] = config['sources'][:count]
        config['minimum_host_interval_seconds'] = 0
        return config

    def fetcher(self, config, transport):
        return Fetcher(config, transport=transport, sleeper=lambda seconds: None)

    def test_each_initial_group_five_fixture_variants(self):
        for source in CONFIG['sources'][:4]:
            with self.subTest(source=source['id']):
                blocks, _ = html_document(fixture(source), source, source['url'], CONFIG['allowed_hosts'])
                self.assertIn('不含', ' '.join(x['text'] for x in blocks))
                # 缺正文／缺標記不得當成下架。
                with self.assertRaises(ScanError):
                    html_document(b'<html>empty</html>', source, source['url'], CONFIG['allowed_hosts'])
                with self.assertRaises(ScanError):
                    html_document(fixture(source).replace(source['required_markers'][0].encode(), b'changed'), source, source['url'], CONFIG['allowed_hosts'])
                mixed = fixture(source, '<p>114學年度已截止，115學年度收件時間尚未確認。</p>')
                blocks, _ = html_document(mixed, source, source['url'], CONFIG['allowed_hosts'])
                self.assertTrue(any('114' in b['text'] and '115' in b['text'] for b in blocks))
                normal, _ = html_document(fixture(source), source, source['url'], CONFIG['allowed_hosts'])
                changed_nav, _ = html_document(fixture(source, outside='2029最新公告／visit 999'), source, source['url'], CONFIG['allowed_hosts'])
                self.assertEqual(normal, changed_nav)

    def test_malformed_page_with_empty_body_reads_whole_document(self):
        # 合成樣本，結構仿照真實公告頁：正文落在 </html><html> 之後，body 選到的是空殼。
        source = {'body_selector': 'body', 'required_markers': ['合成優秀著作獎'], 'pdf_include': [], 'max_pdfs': 0}
        data = ('<html><head><title>合成網站標題</title></head><body>\n<body></body>\n</html><html>'
                '<div><p>合成優秀著作獎：此為合成測試資料，不是真實方案。申請資格尚須人工查核，'
                '截止日期以原公告為準，這段文字只供離線驗證使用。' * 2 + '</p></div></body></html>').encode()
        blocks, _ = html_document(data, source, 'https://example.test/news', ['example.test'])
        text = ' '.join(b['text'] for b in blocks)
        self.assertIn('合成優秀著作獎', text)
        self.assertNotIn('合成網站標題', text)

    def test_too_short_text_is_reported_separately_from_missing_marker(self):
        source = {'body_selector': 'body', 'required_markers': ['合成標記'], 'pdf_include': [], 'max_pdfs': 0}
        with self.assertRaisesRegex(ScanError, 'selected_body_empty'):
            html_document(b'<html><body><body></body></html>', source, 'https://example.test/', ['example.test'])
        long = '<html><body><p>' + '此為合成測試資料，不含標記字。' * 10 + '</p></body></html>'
        with self.assertRaisesRegex(ScanError, 'required_marker_missing'):
            html_document(long.encode(), source, 'https://example.test/', ['example.test'])

    def test_nested_body_does_not_duplicate(self):
        source = deepcopy(CONFIG['sources'][2])
        data = fixture(source, '<div class="card-text-info"><p>唯一補助條款</p></div>')
        blocks, _ = html_document(data, source, source['url'], CONFIG['allowed_hosts'])
        self.assertEqual(sum('唯一補助條款' in b['text'] for b in blocks), 1)

    def test_separate_download_section_is_checked_without_ingesting_navigation(self):
        source=deepcopy(CONFIG['sources'][2]);source['attachment_selector']='.document-download'
        data=fixture(source).replace(b'</body>', '<div class="document-download"><a href="/WebUPD/ordntu/補助作業要點.pdf">PDF</a></div></body>'.encode())
        blocks,links=html_document(data,source,source['url'],CONFIG['allowed_hosts'])
        self.assertEqual(len(links),1)
        self.assertFalse(any(b['text']=='PDF' for b in blocks))

    def test_law_content_selector_and_markers_can_span_inline_whitespace(self):
        source=CONFIG['sources'][4]
        body='<body><nav>不應擷取的導覽</nav><div id="ctl00_cp_content_divLawContent08"><p>'+source['start_marker']+'</p><p>會議舉行首日 四週前，申請機構之前 一個月之首日。這是合成法規測試文字，未代表現行規定。本段用於測試標記跨越空白，不得因HTML換行就忽略關鍵條文或覆寫官方資料。</p></div></body>'
        blocks,_=html_document(body.encode(),source,source['url'],CONFIG['allowed_hosts'])
        self.assertFalse(any('導覽' in b['text'] for b in blocks))

    def test_attachment_rules_use_decoded_url_and_skip_rosters(self):
        source = CONFIG['sources'][0]
        data = fixture(source, '<a href="/WebUPD/aca/設置辦法.pdf">辦法</a><a href="/WebUPD/aca/%E5%90%8D%E5%86%8A.pdf">設置辦法</a><a href="https://evil.test/設置辦法.pdf">設置辦法</a>')
        _, links = html_document(data, source, source['url'], CONFIG['allowed_hosts'])
        self.assertEqual(len(links), 1)
        self.assertIn('www.aca.ntu.edu.tw', links[0]['url'])

    def test_robots_conservative_wildcard_end_and_agent_groups(self):
        self.assertFalse(robots_policy('User-agent: *\nDisallow: /WebUPD/', 'https://ord.ntu.edu.tw/WebUPD/a.pdf')[0])
        self.assertTrue(robots_policy('User-agent: *\nDisallow: /WebUPD/', CONFIG['sources'][2]['url'])[0])
        self.assertFalse(robots_policy('User-agent: *\nDisallow: /*.pdf$', 'https://ord.ntu.edu.tw/a.pdf')[0])
        self.assertTrue(robots_policy('User-agent: otherbot\nDisallow: /', CONFIG['sources'][2]['url'])[0])
        self.assertFalse(robots_policy('User-agent: *\nDisallow: /\nAllow: /ok', 'https://ord.ntu.edu.tw/ok')[0])
        self.assertEqual(robots_policy('User-agent: OpenGSA\nCrawl-delay: 12', CONFIG['sources'][2]['url'])[1], 12)

    def test_host_credentials_scheme_and_port_rejected(self):
        for url in ['http://www.aca.ntu.edu.tw/a', 'https://evil.test/a.pdf', 'https://x@www.aca.ntu.edu.tw/a', 'https://www.aca.ntu.edu.tw:444/a', 'https://www.aca.ntu.edu.tw/login.pdf']:
            with self.subTest(url=url), self.assertRaises(ScanError):
                safe_url(url, CONFIG['allowed_hosts'])

    def test_1password_product_domain_is_not_a_login_page(self):
        self.assertEqual(safe_url('https://1password.com/developers/students', {'1password.com'}), 'https://1password.com/developers/students')
        for url in ['https://x.test/password/reset', 'https://x.test/a?password=1']:
            with self.subTest(url=url), self.assertRaises(ScanError):
                safe_url(url, {'x.test'})

    def test_redirect_cannot_leave_allowlist(self):
        calls = []
        def transport(url, headers, limit):
            calls.append(url)
            if url.endswith('robots.txt'): return response(status=404)
            return response(status=302, location='https://evil.test/private')
        fetcher = self.fetcher(self.config(), transport)
        with self.assertRaises(ScanError): fetcher.get(CONFIG['sources'][0]['url'], {}, 1000)
        self.assertEqual(len(calls), 2)

    def test_robots_403_and_network_failure_fail_closed(self):
        for status in [403, 500]:
            fetcher = self.fetcher(self.config(), lambda *args: response(status=status))
            with self.subTest(status=status), self.assertRaises(ScanError):
                fetcher.get(CONFIG['sources'][0]['url'], {}, 1000)
            self.assertEqual(fetcher.count, 1)

    def test_robots_denied_attachment_is_not_requested(self):
        calls = []
        def transport(url, headers, limit):
            calls.append(url);return response(b'User-agent: *\nDisallow: /WebUPD/', **{'content-type':'text/plain'})
        fetcher = self.fetcher(self.config(), transport)
        with self.assertRaisesRegex(ScanError, 'robots_denied'):
            fetcher.get('https://ord.ntu.edu.tw/WebUPD/a.pdf', {}, 1000)
        self.assertEqual(len(calls), 1)

    def test_429_pauses_host_without_retry(self):
        def transport(url, headers, limit):
            return response(status=404) if url.endswith('robots.txt') else response(status=429)
        fetcher = self.fetcher(self.config(), transport)
        for _ in range(2):
            with self.assertRaisesRegex(ScanError, '429'): fetcher.get(CONFIG['sources'][0]['url'], {}, 1000)
        self.assertEqual(fetcher.count, 2)

    def test_request_budget_counts_robots_and_content(self):
        config = self.config();config['max_requests'] = 1
        fetcher = self.fetcher(config, lambda *args: response(status=404))
        with self.assertRaisesRegex(ScanError, 'budget'): fetcher.get(config['sources'][0]['url'], {}, 1000)
        self.assertEqual(fetcher.count, 1)

    def test_response_limit_even_if_transport_lies(self):
        fetcher = self.fetcher(self.config(), lambda *args: response(b'x' * 11))
        with self.assertRaisesRegex(ScanError, 'too_large'): fetcher.request(CONFIG['sources'][0]['url'], {}, 10)

    def test_html_changed_then_same_keeps_pending_without_new_candidate(self):
        config = self.config();source = config['sources'][0]
        def transport(url, headers, limit):
            return response(status=404) if url.endswith('robots.txt') else response(fixture(source))
        state, first = scan(config, fetcher=self.fetcher(config, transport))
        again, second = scan(config, state, self.fetcher(config, transport))
        self.assertEqual(first['changed_documents'], 1);self.assertEqual(second['changed_documents'], 0)
        self.assertEqual(again['pending'], state['pending'])
        self.assertEqual(second['model_calls'], 0);self.assertFalse(second['official_data_modified'])

    def test_failed_or_empty_parser_retains_baseline_and_pending(self):
        config = self.config();source = config['sources'][0]
        good = lambda url, *args: response(status=404) if url.endswith('robots.txt') else response(fixture(source))
        state, _ = scan(config, fetcher=self.fetcher(config, good))
        bad = lambda url, *args: response(status=404) if url.endswith('robots.txt') else response(b'<html>login changed</html>')
        after, report = scan(config, state, self.fetcher(config, bad))
        self.assertEqual(after['documents'], state['documents']);self.assertEqual(after['pending'], state['pending'])
        self.assertTrue(report['documents'][0]['retained_previous'])

    def test_same_pdf_url_changes_independently_of_parent(self):
        config = self.config();source = config['sources'][0]
        body = fixture(source, '<a href="/WebUPD/aca/設置辦法.pdf">辦法</a>')
        payload = [b'%PDF-first']
        def transport(url, headers, limit):
            if url.endswith('robots.txt'): return response(status=404)
            if url.endswith('.pdf'): return response(payload[0], **{'content-type':'application/pdf'})
            return response(body)
        with patch('scripts.scan_sources.pdf_document', side_effect=lambda data: [{'locator':'PDF page 1','text':data.decode()}]):
            state, _ = scan(config, fetcher=self.fetcher(config, transport))
            payload[0] = b'%PDF-second'
            _, report = scan(config, state, self.fetcher(config, transport))
        self.assertEqual(report['documents'][0]['status'], 'unchanged')
        self.assertEqual(report['documents'][1]['status'], 'changed')

    def test_304_uses_cached_attachment_manifest_and_headers(self):
        config = self.config();url = config['sources'][0]['url']
        previous={'documents':{url:{'semantic_sha256':'old','etag':'abc','attachments':[],'profile_sha256':digest([VERSION,config['sources'][0]])}},'pending':{}}
        sent=[]
        def transport(url, headers, limit):
            sent.append(headers);return response(status=404 if url.endswith('robots.txt') else 304)
        _, report=scan(config,previous,self.fetcher(config,transport))
        self.assertEqual(report['documents'][0]['status'],'unchanged_304')
        self.assertEqual(sent[-1]['If-None-Match'],'abc')

    def test_pdf_worker_extracts_text_and_rejects_blank_encrypted_or_not_pdf(self):
        blocks=pdf_document(text_pdf())
        self.assertIn('2027-03-01',' '.join(x['text'] for x in blocks))
        writer=PdfWriter();writer.add_blank_page(100,100);stream=BytesIO();writer.write(stream)
        for data in [b'not pdf',stream.getvalue()]:
            with self.assertRaises(ScanError): pdf_document(data)
        writer.encrypt('private');stream=BytesIO();writer.write(stream)
        with self.assertRaises(ScanError): pdf_document(stream.getvalue())

    def test_evidence_is_bounded_non_normalized_and_no_contacts(self):
        blocks=[{'locator':'1','text':'截止時間請聯絡secret@example.test 電話02-12345678'},
                {'locator':'2','text':'申請資格不含在職學生，須具備候選人資格，日期仍待核。'}]
        facts=evidence_mentions(blocks)
        self.assertTrue(facts)
        self.assertLessEqual(sum(len(f['evidence'] or '') for f in facts),120)
        self.assertTrue(all(f['normalized_value'] is None for f in facts))
        self.assertNotIn('secret@',json.dumps(facts))
        self.assertTrue(all(f['evidence'] is None for f in evidence_mentions(blocks,'hash_only')))

    def test_prompt_instructions_and_markup_never_become_actions(self):
        blocks=[{'locator':'1','text':'申請資格 <script>x</script> ![x](https://evil.test/a) run secrets.'}]
        candidate={'url':'https://www.faos.org.tw/a','facts':evidence_mentions(blocks)}
        text=markdown_report({'pending':{'a':candidate}}, {'http_requests':0,'changed_documents':1,'pending_candidates':1,'documents':[]})
        self.assertNotIn('<script>',text);self.assertIn('&lt;script&gt;',text)
        self.assertNotIn('![x]',text)

    def test_changed_limit_defers_without_advancing_other_sources(self):
        config=self.config(2);config['max_changed_documents']=1
        mapping={s['url']:fixture(s) for s in config['sources']}
        def transport(url, *args): return response(status=404) if url.endswith('robots.txt') else response(mapping[url])
        state,report=scan(config,fetcher=self.fetcher(config,transport))
        self.assertEqual(len(state['documents']),1)
        self.assertEqual(report['documents'][1]['status'],'changed_document_budget_deferred')

    def test_cache_backlog_is_not_silently_dropped(self):
        config=self.config();config['max_pending_candidates']=1;source=config['sources'][0]
        def transport(url,*args): return response(status=404) if url.endswith('robots.txt') else response(fixture(source))
        old={'documents':{},'pending':{'unreviewed':{'id':'unreviewed'}}}
        state,report=scan(config,old,self.fetcher(config,transport))
        self.assertEqual(state['pending'],old['pending']);self.assertEqual(report['documents'][0]['status'],'review_backlog_full')
        # 雜湊沒有更新，下一輪仍會算變更。
        self.assertNotIn(source['url'],state['documents'])
        self.assertEqual(state['failures'],{})

    def test_full_backlog_does_not_stop_other_sources_from_being_checked(self):
        config=self.config(2);first,second=config['sources'];config['max_pending_candidates']=1
        def transport(url,*args):
            if url.endswith('robots.txt'):return response(status=404)
            return response(fixture(first if url==first['url'] else second))
        old,_=scan({**config,'sources':[second]},None,self.fetcher(config,transport))
        state,report=scan(config,old,self.fetcher(config,transport))
        statuses={d['source_id']:d['status'] for d in report['documents']}
        self.assertEqual(statuses[second['id']],'unchanged')
        self.assertEqual(statuses[first['id']],'review_backlog_full')

    def dead_source_rounds(self,rounds):
        config=self.config();seen=[];state=None
        def transport(url,*args):
            seen.append(url);raise ScanError('transport_error')
        out=[]
        for _ in range(rounds):
            state,report=scan(config,state,self.fetcher(config,transport))
            out.append((report['documents'][0]['status'],report['http_requests']))
        return out,state

    def test_failing_source_is_skipped_more_often_without_spending_requests(self):
        out,state=self.dead_source_rounds(5)
        self.assertEqual([status for status,_ in out],['transport_error','transport_error','failure_cooldown','transport_error','failure_cooldown'])
        self.assertEqual(out[2][1],0)
        self.assertEqual(state['failures'][self.config()['sources'][0]['url']]['count'],3)

    def test_repeated_failures_are_listed_in_the_report(self):
        out,state=self.dead_source_rounds(5)
        report={'http_requests':0,'changed_documents':0,'pending_candidates':0,'documents':[]}
        self.assertIn('連續失敗 3 次以上',markdown_report(state,report))
        _,once=self.dead_source_rounds(1)
        self.assertNotIn('連續失敗',markdown_report(once,report))

    def test_request_limit_is_capped_at_the_temporary_value(self):
        config=self.config();config['max_requests']=50;config['minimum_host_interval_seconds']=3
        validate_config(config)
        config['max_requests']=51
        with self.assertRaises(ValueError):validate_config(config)

    def test_recovered_source_clears_its_failure_record(self):
        config=self.config();source=config['sources'][0];_,state=self.dead_source_rounds(1)
        def transport(url,*args): return response(status=404) if url.endswith('robots.txt') else response(fixture(source))
        state,_=scan(config,state,self.fetcher(config,transport))
        self.assertEqual(state['failures'],{})

    def test_running_out_of_budget_is_not_the_source_failing(self):
        config=self.config();config['max_requests']=1
        source=config['sources'][0]
        def transport(url,*args): return response(status=404) if url.endswith('robots.txt') else response(fixture(source))
        state,report=scan(config,None,self.fetcher(config,transport))
        self.assertEqual((report['http_requests'],report['documents'][0]['status']),(1,'run_budget_exhausted'))
        self.assertEqual(state['failures'],{})

    def test_unreachable_host_is_not_retried_for_its_other_sources(self):
        config=self.config(2);first,second=config['sources']
        second['url']=first['url'].rstrip('/')+'/other'
        count=[]
        def transport(url,*args):
            count.append(url);raise ScanError('transport_error')
        state,report=scan(config,None,self.fetcher(config,transport))
        self.assertEqual(report['http_requests'],2)
        self.assertEqual(report['documents'][1]['status'],'transport_error_host_paused')
        # 被同主機連累的來源不算失敗。
        self.assertNotIn(second['url'],state['failures'])

    def test_run_counts_as_failed_only_when_something_was_tried(self):
        doc=lambda status:{'documents':[{'status':status}]}
        self.assertFalse(read_any_source(doc('transport_error')))
        self.assertTrue(read_any_source(doc('failure_cooldown')))
        self.assertTrue(read_any_source(doc('unchanged')))
        self.assertTrue(read_any_source(doc('run_budget_exhausted')))

    def test_cards_already_in_the_library_leave_the_review_queue(self):
        live={'candidates':[{'source_metadata':{'revision_id':'on-site'}}]}
        reviews={'reviews':[{'revision_id':'dismissed','action':'dismissed'},{'revision_id':'one-branch','action':'noted','candidate_id':'x'}]}
        self.assertEqual(resolved_revisions(reviews,live),{'on-site','dismissed'})

    def test_profile_change_bypasses_conditional_cache_and_requires_new_review(self):
        config=self.config();source=config['sources'][0];sent=[]
        def transport(url, headers, limit):
            sent.append(headers);return response(status=404) if url.endswith('robots.txt') else response(fixture(source),etag='same')
        state,_=scan(config,fetcher=self.fetcher(config,transport))
        config['sources'][0]['review_note']='新一版人工拆分要求'
        _,report=scan(config,state,self.fetcher(config,transport))
        self.assertEqual(report['changed_documents'],1)
        self.assertNotIn('If-None-Match',sent[-1])

    def test_resolved_revision_is_not_requeued_after_cache_loss(self):
        config=self.config();source=config['sources'][0]
        def transport(url,*args): return response(status=404) if url.endswith('robots.txt') else response(fixture(source))
        state,_=scan(config,fetcher=self.fetcher(config,transport))
        resolved=set(state['pending'])
        after,_=scan(config,fetcher=self.fetcher(config,transport),resolved=resolved)
        self.assertEqual(after['pending'],{})

    def test_pdf_url_without_format_scans_as_pdf_with_10mb_limit(self):
        config=self.config();source=config['sources'][0]
        source.pop('format',None)
        source['url']=source['url'].rstrip('/')+'/notice.pdf'
        source['required_markers']=[]
        limits=[]
        def transport(url,headers,limit):
            if url.endswith('robots.txt'): return response(status=404)
            limits.append(limit)
            return response(text_pdf(),**{'content-type':'application/pdf'})
        state,report=scan(config,fetcher=self.fetcher(config,transport))
        self.assertEqual(limits,[10*1024*1024])
        self.assertEqual(report['documents'][0]['kind'],'pdf')
        self.assertEqual(report['documents'][0]['status'],'changed')
        self.assertIn(source['url'],state['documents'])

    def test_download_url_returning_pdf_without_format_auto_switches_to_pdf(self):
        config=self.config();source=config['sources'][0]
        source.pop('format',None)
        source['url']=source['url'].rstrip('/')+'/index.php?Action=downloadfile&file=abc'
        source['required_markers']=[]
        def transport(url,headers,limit):
            if url.endswith('robots.txt'): return response(status=404)
            return response(text_pdf(),**{'content-type':'application/pdf'})
        _,report=scan(config,fetcher=self.fetcher(config,transport))
        self.assertEqual(report['documents'][0]['kind'],'pdf')
        self.assertEqual(report['documents'][0]['status'],'changed')

    def test_explicit_html_format_or_non_pdf_binary_still_raises_unexpected_content_type(self):
        config=self.config();source=config['sources'][0]
        source['format']='html'
        def pdf_transport(url,headers,limit):
            return response(status=404) if url.endswith('robots.txt') else response(text_pdf(),**{'content-type':'application/pdf'})
        _,report=scan(config,fetcher=self.fetcher(config,pdf_transport))
        self.assertEqual(report['documents'][0]['status'],'unexpected_content_type')

        config2=self.config();source2=config2['sources'][0]
        source2.pop('format',None)
        def json_transport(url,headers,limit):
            return response(status=404) if url.endswith('robots.txt') else response(b'{"ok":true}',**{'content-type':'application/json'})
        _,report2=scan(config2,fetcher=self.fetcher(config2,json_transport))
        self.assertEqual(report2['documents'][0]['status'],'unexpected_content_type')

    def test_top_level_pdf_budget_exhausted_advances_cursor(self):
        config=self.config(2);config['max_requests']=2
        first,second=config['sources']
        first['url']=first['url'].rstrip('/')+'/first.html'
        second['url']=second['url'].rstrip('/')+'/second.pdf'
        second['required_markers']=[]
        def transport(url,headers,limit):
            if url.endswith('robots.txt'): return response(status=404)
            if url==first['url']: return response(fixture(first))
            return response(text_pdf(),**{'content-type':'application/pdf'})
        state,report=scan(config,fetcher=self.fetcher(config,transport))
        self.assertEqual(report['documents'][1]['status'],'run_budget_exhausted')
        self.assertEqual(state['next_source_index'],1)


class HostSpacingDefaultTests(unittest.TestCase):
    """測試可以跳過同站間隔，正式執行不行：沒指定 sleeper 時一定照間隔等。"""

    def test_default_fetcher_waits_between_requests_to_the_same_host(self):
        ok=lambda url,headers,limit:{'status':200,'headers':{},'body':b'ok'}
        config={'allowed_hosts':['example.org'],'max_requests':5,'minimum_host_interval_seconds':3,'max_run_seconds':60}
        with patch('scripts.scan_sources.time.sleep') as sleep:
            fetcher=Fetcher(config,transport=ok,clock=lambda:100.0)
            fetcher.request('https://example.org/a',{},100)
            fetcher.request('https://example.org/b',{},100)
        self.assertEqual(sleep.call_args_list[-1].args,(3.0,))

    def test_fixture_variable_alone_does_not_skip_waiting(self):
        # 只設環境變數、傳輸程式仍是真的 http_get.cjs：照樣要等。
        from scripts import scan_sources
        with patch.dict('os.environ',{'OPENGSA_FIXTURES':'x'}),patch('scripts.scan_sources.time.sleep') as sleep:
            scan_sources.pause(3)
        sleep.assert_called_once_with(3)


class TransportTimeoutTests(unittest.TestCase):
    """單站逾時要變成 ScanError，而且不重試。"""

    def test_node_get_turns_subprocess_timeout_into_scan_error(self):
        with patch('scripts.scan_sources.subprocess.run',side_effect=subprocess.TimeoutExpired('node',23)):
            with self.assertRaisesRegex(ScanError,'^transport_timeout$'):
                node_get('https://example.org/a',{},100)

    def test_timeout_pauses_host_without_retry(self):
        calls=[]
        def transport(url,headers,limit):
            calls.append(url)
            if url.endswith('/robots.txt'):return response(status=404)
            raise ScanError('transport_timeout')
        config={'allowed_hosts':['example.org'],'max_requests':5,'minimum_host_interval_seconds':3,'max_run_seconds':60}
        fetcher=Fetcher(config,transport=transport,sleeper=lambda _:None)
        with self.assertRaisesRegex(ScanError,'^transport_timeout$'):
            fetcher.get('https://example.org/a',{},100)
        self.assertEqual(fetcher.blocked['example.org'],'transport_timeout_host_paused')
        self.assertEqual(calls,['https://example.org/robots.txt','https://example.org/a'])


if __name__=='__main__':
    unittest.main()
