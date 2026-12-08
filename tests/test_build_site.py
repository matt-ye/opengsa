"""驗證發布成品邊界、方案實體頁與索引設定，不取代官方資料覆核。"""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import urlparse, unquote
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts.build_site import load_full_library


class SiteBuildTests(unittest.TestCase):
    def test_all_temporal_projections_render_without_fabricated_coordinates(self):
        soup=BeautifulSoup(self.html,'html.parser')
        payload={key:json.loads(soup.select_one('#'+tag).string) for key,tag in
            [('pilot','pilot-data'),('radar','radar-data')]}
        code=r'''
const fs=require('node:fs'), assert=require('node:assert/strict');
const core=require('./docs/design/prototype.js');
const data=JSON.parse(fs.readFileSync(0,'utf8'));
const items=core.makeDrafts(data.pilot,'2026-11-03',data.radar);
assert.equal(items.length,Object.keys(data.radar.records).length);
for(const item of items){
 const mode=core.timePresentation(item);
 assert.ok(mode.label && !mode.label.includes('undefined'),item.id);
 if(item.timePolicy?.gaps.includes('multiple_cycles_need_split')){
  assert.equal(item.start.value,null);assert.equal(item.end.value,null);assert.equal(item.milestones.length,0);
 }
 if(['event_relative','recurring','continuous','unit_announced','review_only','reference','undetermined'].includes(mode.mode)){
  assert.equal(item.start.value,null,item.id);assert.equal(item.end.value,null,item.id);
 }
 if(item.start.value&&item.end.value)assert.ok(item.start.value<=item.end.value,item.id);
 const range=core.domain([item],'2026-11-03','fit'),g=core.geometry(item,range);
 if(g.bar){assert.ok(Number.isFinite(g.bar.left)&&Number.isFinite(g.bar.width),item.id);assert.ok(g.bar.width>=0,item.id);}
 assert.notEqual(item.rawState,'open',item.id); // no unreviewed replay auto-opens intake
}
for(const state of ['open','closed','upcoming','unknown','not_applicable']){
 const actual=state==='upcoming'?'not_yet_open':state;
 assert.ok(core.filterItems(items,{application:state}).every(i=>i.rawState===actual));
}
console.log(items.length+' items: temporal labels, geometry, ambiguous years, intake filters PASS');
'''
        result=subprocess.run(['node','-e',code],cwd=ROOT,input=json.dumps(payload,ensure_ascii=False),
            text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.output = Path(cls.temp.name) / "site"
        subprocess.run([sys.executable, str(ROOT / "scripts/build_site.py"), str(cls.output)], check=True, capture_output=True)
        cls.html = (cls.output / "index.html").read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_every_url_param_is_redacted_in_ga4(self):
        # GA4 串流「遮蓋資料」已設定的鍵。新增網址參數時，要先到 GA4 後台加上，再更新這裡；
        # 漏了的話，學生輸入的內容會原樣送給 Google。
        redacted = {"q", "cat", "deg", "id", "mode", "picks", "tab", "view", "compare"}
        source = (ROOT / "docs/design/prototype.js").read_text(encoding="utf-8")
        used = set(re.findall(r'\bparams\.(?:get|set)\("([^"]+)"', source))
        self.assertTrue(used)
        self.assertLessEqual(used, redacted)

    def test_ga4_events_send_only_fixed_values(self):
        # 2026-11-18 使用者核可的事件清單。新增事件要先更新這裡與 docs/DEPLOYMENT.md。
        allowed = {"select_content", "official_source_click", "rss_subscribe", "share", "pick_add", "pick_remove",
                   "tutorial_begin", "tutorial_complete", "filter_apply", "tab_view"}
        source = (ROOT / "docs/design/prototype.js").read_text(encoding="utf-8")
        calls = re.findall(r'track\((?:input\.checked\?)?"([a-z_]+)"(?::"([a-z_]+)")?', source)
        used = {name for pair in calls for name in pair if name}
        self.assertEqual(used, allowed)
        # 頁尾承諾不記錄搜尋與篩選內容：追蹤呼叫裡不得出現輸入值或網址。
        for line in source.splitlines():
            if "track(" in line and "function track" not in line:
                segment = line[line.index("track("):]
                self.assertNotRegex(segment.split(");")[0], r"\.value|location|href|query", line.strip()[:120])

    def test_only_public_artifacts_are_published(self):
        from scripts.build_pages import TOPIC_HUBS
        files = {p.relative_to(self.output).as_posix() for p in self.output.rglob("*") if p.is_file()}
        pages = {f for f in files if f.startswith("p/")}
        hubs = {f"{h['path']}/index.html" for h in TOPIC_HUBS}
        self.assertTrue(all(re.fullmatch(r"p/[a-z0-9][a-z0-9-]*/index\.html", f) for f in pages), pages)
        self.assertTrue(hubs.issubset(files), hubs - files)
        self.assertEqual(files - pages - hubs, {"index.html", "assets/opengsa-social-preview.jpg", "assets/favicon.svg", "assets/apple-touch-icon.png", "BingSiteAuth.xml", ".nojekyll", "feed.xml",
            "feed-deadlines.xml", "sitemap.xml", "robots.txt", "llms.txt", "404.html"})
        self.assertEqual((self.output / "assets/opengsa-social-preview.jpg").read_bytes(), (ROOT / "docs/assets/opengsa-social-preview.jpg").read_bytes())
        self.assertEqual((self.output / "assets/favicon.svg").read_bytes(), (ROOT / "docs/assets/favicon.svg").read_bytes())
        self.assertEqual((self.output / "assets/apple-touch-icon.png").read_bytes(), (ROOT / "docs/assets/apple-touch-icon.png").read_bytes())
        self.assertEqual((self.output / "BingSiteAuth.xml").read_bytes(), (ROOT / "docs/assets/BingSiteAuth.xml").read_bytes())

    def test_social_meta_and_favicon_precede_inline_styles(self):
        self.assertNotIn('href="data:,"', self.html)
        self.assertIn('href="https://opengsa.mattye.dev/assets/favicon.svg"', self.html)
        self.assertIn('href="https://opengsa.mattye.dev/assets/apple-touch-icon.png"', self.html)
        raw = self.html.encode("utf-8")
        style_pos = raw.find(b"<style")
        self.assertGreater(style_pos, 0)
        for marker in (
            b'name="description"',
            b'name="author" content="Matt Ye"',
            b'name="publish_date" property="og:publish_date"',
            b'property="article:published_time"',
            b'property="og:title"',
            b'property="og:description"',
            b'property="og:image"',
            b'property="og:image:width"',
            b'property="og:image:height"',
            b'name="twitter:card"',
        ):
            pos = raw.find(marker)
            self.assertGreater(pos, 0, f"missing {marker!r}")
            self.assertLess(pos, style_pos, f"{marker!r} must precede <style>")
            self.assertLess(pos, 4096, f"{marker!r} must be within first 4 KB")

        soup = BeautifulSoup(self.html, "html.parser")
        serp_desc = soup.select_one('meta[name="description"]')["content"]
        og_desc = soup.select_one('meta[property="og:description"]')["content"]
        self.assertLessEqual(len(serp_desc), 90)
        self.assertGreaterEqual(len(og_desc), 100)

        sample_prog = next((self.output / "p").glob("*/index.html")).read_text(encoding="utf-8")
        sample_hub = (self.output / "deadlines/upcoming/index.html").read_text(encoding="utf-8")
        not_found = (self.output / "404.html").read_text(encoding="utf-8")
        for dated_html in (sample_prog, sample_hub):
            self.assertIn('<meta name="author" content="Matt Ye">', dated_html)
            self.assertIn('property="og:publish_date"', dated_html)
            self.assertIn('property="article:published_time"', dated_html)
        for sub_html in (sample_prog, sample_hub, not_found):
            self.assertIn("assets/favicon.svg", sub_html)
            self.assertIn('property="og:image:width" content="1280"', sub_html)
            self.assertIn('property="og:image:height" content="640"', sub_html)
            self.assertIn('property="og:image:alt"', sub_html)

    def test_preview_is_self_contained_and_uses_named_radar_snapshot(self):
        self.assertNotIn('<script src=', self.html)
        # 外部腳本只允許兩個分析工具；spa:false 避免把站內網址變動（含搜尋條件）逐次送出。
        self.assertEqual(re.findall(r'<script[^>]*\ssrc="([^"]+)"', self.html), ['https://static.cloudflareinsights.com/beacon.min.js', 'https://www.googletagmanager.com/gtag/js?id=G-GEFSZXE0RE'])
        self.assertIn('"spa":false', self.html)
        # GA4 送出的網址不得含查詢參數（搜尋與篩選條件）
        self.assertIn("page_location:cleanUrl(location.href)", self.html)
        self.assertIn("page_referrer:cleanUrl(document.referrer)", self.html)
        self.assertIn("link_url:cleanUrl(a.href)", self.html)
        embedded = re.search(r'<script id="pilot-data" type="application/json">(.*?)</script>', self.html, re.S)
        snapshot=json.loads(embedded[1])
        full_bundle, _ = load_full_library(ROOT)
        candidates = full_bundle['candidates']
        self.assertEqual({o['id'] for o in snapshot['opportunities']},{c['candidate_id'] for c in candidates})
        self.assertEqual(len(snapshot['opportunities']),len(candidates))
        self.assertTrue(all(o['review']['status']=='draft' for o in snapshot['opportunities']))
        # 首頁程式不讀每欄出處（約 500 KB），不內嵌；方案頁照常列出官方來源（見下一個測試）。
        self.assertFalse(any('field_evidence' in o for o in snapshot['opportunities']))
        code = (ROOT / "docs/design/prototype.js").read_text(encoding="utf-8")
        self.assertNotIn("field_evidence", code)
        self.assertIn('data-radar-view="true"',self.html)
        metadata=re.search(r'<script id="radar-data" type="application/json">(.*?)</script>',self.html,re.S)
        self.assertEqual(set(json.loads(metadata[1])['records']),{c['candidate_id'] for c in candidates})
        conferences = re.search(r'<script id="conference-data" type="application/json">(.*?)</script>', self.html, re.S)
        self.assertEqual(json.loads(conferences[1]), json.loads((ROOT / "data/conference-programs.json").read_text(encoding="utf-8")))
        # 2026-11-18 使用者核可正式上線：首頁與方案頁都開放索引。
        self.assertNotIn('noindex', self.html)
        self.assertIn('property="og:image" content="https://opengsa.mattye.dev/assets/opengsa-social-preview.jpg"', self.html)
        self.assertIn('href="https://opengsa.mattye.dev/"', self.html)
        self.assertIn('獎助雷達 · 來源摘要，非即時資格核定', self.html)
        self.assertNotIn('預覽', re.sub(r'<script[\s\S]*?</script>', '', self.html).split('<main')[0])
        self.assertIn('issues/new?template=preview-feedback.yml', self.html)
        self.assertIn('請勿提交個資或私人申訴', self.html)

    def test_every_programme_has_a_crawlable_page_with_sources(self):
        snapshot = json.loads(re.search(r'<script id="pilot-data" type="application/json">(.*?)</script>', self.html, re.S)[1])
        pages = sorted((self.output / "p").glob("*/index.html"))
        full_bundle, _ = load_full_library(ROOT)
        opportunity_ids = {c["opportunity_id"] for c in full_bundle["candidates"]}
        # 同一個 opportunity_id 的卡合成一頁（2026-11-18 使用者決定），所以頁數等於方案數而非卡數。
        self.assertEqual(len(pages), len(opportunity_ids))
        all_text = "".join(p.read_text(encoding="utf-8") for p in pages)
        self.assertTrue(all(f"id={o['id']}" in all_text for o in snapshot["opportunities"]), "每張卡都要出現在某一頁")
        titles = set()
        for page in pages:
            html = page.read_text(encoding="utf-8")
            slug = page.parent.name
            self.assertIn(f'<link rel="canonical" href="https://opengsa.mattye.dev/p/{slug}/">', html)
            self.assertNotIn("noindex", html)
            # D5：未查證的方案也上架，但每一頁都要附官方來源。
            sources = re.search(r"<h2>官方來源</h2><ul>(.*?)</ul>", html, re.S)
            self.assertTrue(sources and 'href="http' in sources[1], slug)
            titles.add(re.search(r"<title>([^<]*)</title>", html)[1])
            self.assertIn("G-GEFSZXE0RE", html)
            json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)[1])
        self.assertEqual(len(titles), len(pages), "每頁標題必須不同")
        # 網址不能用帶來源版本雜湊的 candidate_id，否則來源一改版網址就變。
        self.assertFalse(any(re.search(r"-[0-9a-f]{8}$", p.parent.name) and p.parent.name.startswith("cand-") for p in pages))

    def test_homepage_lists_every_programme_without_javascript(self):
        snapshot = json.loads(re.search(r'<script id="pilot-data" type="application/json">(.*?)</script>', self.html, re.S)[1])
        visible = BeautifulSoup(re.sub(r"<script[\s\S]*?</script>", "", self.html), "html.parser")
        index = visible.select_one("#programme-index")
        self.assertIsNotNone(index)
        pages = list((self.output / "p").glob("*/index.html"))
        self.assertEqual({a["href"] for a in index.select('a[href^="p/"]')}, {f"p/{p.parent.name}/" for p in pages})

    def test_sitemap_and_robots_point_at_every_page(self):
        from scripts.build_pages import TOPIC_HUBS
        sitemap = (self.output / "sitemap.xml").read_text(encoding="utf-8")
        locs = re.findall(r"<loc>([^<]+)</loc>", sitemap)
        pages = {f"https://opengsa.mattye.dev/p/{p.parent.name}/" for p in (self.output / "p").glob("*/index.html")}
        hubs = {f"https://opengsa.mattye.dev/{h['path']}/" for h in TOPIC_HUBS}
        self.assertEqual(set(locs), pages | hubs | {"https://opengsa.mattye.dev/"})
        robots = (self.output / "robots.txt").read_text(encoding="utf-8")
        self.assertIn("Sitemap: https://opengsa.mattye.dev/sitemap.xml", robots)
        self.assertNotIn("Disallow: /" + chr(10), robots)

    def test_llms_txt_lists_core_entry_points_and_hubs(self):
        from scripts.build_pages import TOPIC_HUBS
        llms = (self.output / "llms.txt").read_text(encoding="utf-8")
        self.assertIn("# OpenGSA", llms)
        self.assertIn("https://opengsa.mattye.dev/sitemap.xml", llms)
        self.assertIn("https://opengsa.mattye.dev/feed.xml", llms)
        self.assertIn("https://opengsa.mattye.dev/feed-deadlines.xml", llms)
        self.assertIn("不代表個人資格核定", llms)
        for hub in TOPIC_HUBS:
            self.assertIn(f"https://opengsa.mattye.dev/{hub['path']}/", llms)

    def test_existing_output_is_not_overwritten_or_uploaded(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            sentinel = output / "private.txt"
            sentinel.write_text("do not publish", encoding="utf-8")
            result = subprocess.run([sys.executable, str(ROOT / "scripts/build_site.py"), str(output)], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "do not publish")

    def test_header_issue_actions_are_links_outside_the_four_page_tabs(self):
        soup=BeautifulSoup(self.html,'html.parser')
        header=soup.select_one('header.nav-wrap')
        tabs=header.select('[role="tab"]')
        self.assertEqual([t.get_text(strip=True) for t in tabs],['找獎助','獎助詳情','我的時間軸','權益與求助'])
        links=header.select('.header-actions a')
        self.assertEqual([a.get_text(strip=True) for a in links],['提供回饋 ↗','提供獎助來源 ↗','⭐ GitHub Star ↗'])
        for link,template in zip(links[:2],['preview-feedback.yml','resource-source.yml']):
            self.assertEqual(link['href'],'https://github.com/matt-ye/opengsa/issues/new?template='+template)
            self.assertTrue((ROOT/'.github/ISSUE_TEMPLATE'/template).is_file())
            self.assertIsNone(link.find_parent(attrs={'role':'tablist'}))
            self.assertEqual(link['target'],'_blank');self.assertIn('noopener',link['rel'])
        self.assertEqual(links[2]['href'],'https://github.com/matt-ye/opengsa')
        self.assertEqual(links[2]['target'],'_blank');self.assertIn('noopener',links[2]['rel'])
        rss_btn = header.select_one('.header-actions #rss-subscribe-btn')
        self.assertIsNotNone(rss_btn)
        self.assertEqual(rss_btn.get_text(strip=True), '📡 訂閱推播')
        self.assertIsNone(rss_btn.find_parent(attrs={'role': 'tablist'}))
        self.assertIsNone(soup.select_one('.review-strip a'))

    def test_mobile_header_and_compare_select_cannot_widen_page(self):
        css=(ROOT/'docs/design/wireframes.html').read_text(encoding='utf-8')
        breakpoint_at=css.index('@media(max-width:1160px){.nav{flex-wrap:wrap')
        self.assertLess(css.rindex('flex-wrap:nowrap;flex-shrink:0}'),breakpoint_at,'不可在斷點之後以基底規則蓋回 nowrap')
        self.assertIn('.compare-controls select{flex:1;min-width:0;',css)

    def test_layout_rules_stay_effective_and_primary_controls_share_chart_header(self):
        css=(ROOT/'docs/design/wireframes.html').read_text(encoding='utf-8')
        self.assertIn(':where(button:not(:disabled),select,input){font:inherit}',css,'全域字型重設不可蓋掉按鈕字級')
        self.assertNotIn('overscroll-behavior:contain',css,'圖表捲到底要能接著捲頁面')
        for columns,rule in ((8,'#persona-bar{grid-template-columns:repeat(8,'),(4,'#persona-bar{grid-template-columns:repeat(4,'),(2,'#persona-bar{grid-template-columns:repeat(2,')):
            self.assertIn(rule,css,f'情境卡片應整除為 {columns} 欄，避免落單')
        soup=BeautifulSoup(self.html,'html.parser')
        header=soup.select_one('#results-panel .chart-header')
        self.assertIsNotNone(header.select_one('#search-query'))
        toggle=header.select_one('#conference-toggle')
        self.assertEqual(toggle['aria-controls'],'conference-planner')
        self.assertIsNotNone(soup.select_one('#chart-legend .legend-panel .gantt-legend'))
        footer=soup.select_one('footer')
        self.assertEqual(footer.select_one('a[href="https://mattye.dev/"]').get_text(strip=True),'Matt Ye')
        self.assertIsNotNone(footer.select_one('a[href="https://github.com/matt-ye"]'))

    def test_guide_and_feed_text_take_library_count_from_data(self):
        js=(ROOT/'docs/design/prototype.js').read_text(encoding='utf-8')
        tours=js[js.index('const subTours'):js.index('const guideStepTitles')]
        self.assertNotRegex(tours,r'\d{2,}\s*(筆|項)','導覽文案的數量要用 {count}，不可寫死')
        self.assertIn('{count}',tours)
        soup=BeautifulSoup(self.html,'html.parser')
        self.assertEqual(soup.select_one('#feed-library-count').get_text(),'','RSS 筆數由資料填入')
        self.assertIn('" 筆來源摘要"',js,'全庫數量統一稱為來源摘要')
        self.assertIn('全部來源摘要',soup.select_one('#detail-scope-switch [data-scope="all"]').get_text())
        guide=soup.select_one('#guide-dialog').get_text()
        self.assertNotRegex(guide,r'\d{2,}\s*(筆|項)')

    def test_snapshot_date_follows_newest_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            shutil.copytree(ROOT/'data/candidates',root/'data/candidates')
            for path in (ROOT/'data').glob('*temporal-observations.json'):
                shutil.copy(path,root/'data'/path.name)
            path=root/'data/candidates/source-review.json'
            bundle=json.loads(path.read_text(encoding='utf-8'));bundle['as_of']='2099-01-02'
            path.write_text(json.dumps(bundle,ensure_ascii=False),encoding='utf-8')
            combined,_=load_full_library(root)
        self.assertEqual(combined['as_of'],'2099-01-02')

    def test_generated_summaries_put_text_in_content_not_class(self):
        js=(ROOT/'docs/design/prototype.js').read_text(encoding='utf-8')
        self.assertNotRegex(js,r'el\("summary","[^"]')

    def test_rss_modal_and_followit_integration(self):
        soup = BeautifulSoup(self.html, 'html.parser')
        dialog = soup.select_one('#rss-dialog')
        self.assertIsNotNone(dialog)
        self.assertEqual(dialog.name, 'dialog')

        form = dialog.select_one('form[action="https://api.follow.it/subscribe"]')
        self.assertIsNotNone(form)
        self.assertEqual(form['method'].lower(), 'post')
        self.assertEqual(form['target'], '_blank')
        self.assertIn('noopener', form.get('rel', ''))
        resource = form.select_one('input[name="resource"]')
        self.assertIsNotNone(resource)
        self.assertEqual(resource['value'], 'https://opengsa.mattye.dev/feed.xml')
        self.assertIsNotNone(form.select_one('input[name="email"][type="email"]'))

        followit_link = dialog.select_one('a[href="https://follow.it/now"]')
        self.assertIsNotNone(followit_link)
        self.assertEqual(followit_link['target'], '_blank')

        main_input = dialog.select_one('#feed-main-url')
        self.assertIsNotNone(main_input)
        self.assertEqual(main_input['value'], 'https://opengsa.mattye.dev/feed.xml')
        copy_main = dialog.select_one('#copy-feed-main')
        self.assertIsNotNone(copy_main)
        self.assertEqual(copy_main['data-copy'], 'https://opengsa.mattye.dev/feed.xml')

        deadlines_input = dialog.select_one('#feed-deadlines-url')
        self.assertIsNotNone(deadlines_input)
        self.assertEqual(deadlines_input['value'], 'https://opengsa.mattye.dev/feed-deadlines.xml')
        copy_deadlines = dialog.select_one('#copy-feed-deadlines')
        self.assertIsNotNone(copy_deadlines)
        self.assertEqual(copy_deadlines['data-copy'], 'https://opengsa.mattye.dev/feed-deadlines.xml')

        self.assertIsNotNone(dialog.select_one('#rss-dialog-close'))
        self.assertIsNotNone(dialog.select_one('#rss-dialog-dismiss'))

    def test_rights_sections_and_all_fragment_or_document_links_resolve(self):
        soup = BeautifulSoup(self.html, 'html.parser')
        ids = [tag['id'] for tag in soup.select('[id]')]
        self.assertEqual(len(ids), len(set(ids)), 'Duplicate IDs break fragment navigation')
        for link in soup.select('a[href^="#"]'):
            self.assertIn(link['href'][1:], ids)
        rights = soup.select_one('#rights')
        sections = rights.select('[data-rights-section]')
        self.assertEqual([s['data-rights-section'] for s in sections],
                         ['overview', 'pay', 'standards', 'grievance'])
        self.assertEqual([s['data-rights-section'] for s in sections if not s.has_attr('hidden')], ['overview'])
        controls = rights.select('#rights-view-switch [aria-controls]')
        self.assertEqual({c['aria-controls'] for c in controls}, {s['id'] for s in sections})
        for link in rights.select('a[href]'):
            url = urlparse(link['href'])
            self.assertIn(url.scheme, ('', 'https'))
            if url.netloc == 'github.com':
                self.assertTrue(url.path.startswith('/matt-ye/opengsa/blob/main/docs/'))
                local = ROOT / unquote(url.path.split('/blob/main/', 1)[1])
                self.assertTrue(local.is_file(), str(local))
        self.assertIn('支給上限', rights.select_one('#rights-pay-group').get_text())
        self.assertNotIn('29025/', str(rights))  # Removed official URL returns 410.

    def test_page_heading_and_timing_table_remain_semantic_in_the_build(self):
        soup = BeautifulSoup(self.html, 'html.parser')
        self.assertEqual(len(soup.select('main h1')), 1)
        table = soup.select_one('#dates-table table')
        self.assertEqual(len(table.select('thead th[scope="col"]')), 6)
        self.assertIn('時間類型／規則', table.get_text())
        self.assertIsNotNone(table.caption)

    def test_programme_page_renders_full_spectrum_chinese_degree_labels(self):
        from scripts.build_pages import render_programme
        card = {
            "id": "SYNTH-k12-ug",
            "title": "合成全教育階段獎學金",
            "category": "living_tuition",
            "eligibility": {
                "degrees": ["preschool", "elementary", "junior_high", "senior_high", "undergraduate"],
                "identity": {"text": "全教育階段在學學生"},
            },
            "organizations": {},
            "application": {},
            "steps": [],
            "open_questions": [],
        }
        html = render_programme(
            [card],
            "synth-k12-ug",
            [{"url": "https://example.test/k12", "title": "合成來源"}],
            set(),
            "https://opengsa.mattye.dev/",
            "",
            "",
            "2026-12-01",
            "合成全教育階段獎學金",
        )
        for label in ("幼兒", "國小", "國中", "高中職／五專", "大學部／大專"):
            self.assertIn(label, html)
        for raw_key in ("preschool", "elementary", "junior_high", "senior_high", "undergraduate"):
            self.assertNotIn(f"<dd>{raw_key}", html)
            self.assertNotIn(f"、{raw_key}", html)

    def test_topic_hubs_seo_titles_and_programme_geo_metadata(self):
        from scripts.build_pages import TOPIC_HUBS, _cjk_ratio
        all_html_pages = list((self.output / "p").glob("*/index.html")) + [
            self.output / h["path"] / "index.html" for h in TOPIC_HUBS
        ]
        seen_titles = set()
        for page in all_html_pages:
            html = page.read_text(encoding="utf-8")
            title_tag = re.search(r"<title>([^<]+)</title>", html)[1]
            self.assertNotIn(title_tag, seen_titles, str(page))
            seen_titles.add(title_tag)
            core = title_tag.rsplit("｜OpenGSA", 1)[0]
            limit = 40 if _cjk_ratio(core) > 0.3 else 60
            self.assertLessEqual(len(core), limit, f"{page}: {core}")
            segs = [s.strip() for s in re.split(r"\s*[·|｜—–]\s*", title_tag) if len(s.strip()) >= 3]
            for i, s1 in enumerate(segs):
                for j, s2 in enumerate(segs):
                    if i != j:
                        self.assertNotIn(s1, s2, f"{page}: repeated {s1!r} in {title_tag!r}")

        for hub in TOPIC_HUBS:
            hub_html = (self.output / hub["path"] / "index.html").read_text(encoding="utf-8")
            self.assertNotIn("noindex", hub_html)
            self.assertIn(f'<link rel="canonical" href="https://opengsa.mattye.dev/{hub["path"]}/">', hub_html)
            ld = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', hub_html, re.S)[1])
            types = {node["@type"] for node in ld["@graph"]}
            self.assertEqual(types, {"CollectionPage", "BreadcrumbList"})
            self.assertIn('<table class="hub-table">', hub_html)
            self.assertIn('href="https://opengsa.mattye.dev/"', hub_html)
            self.assertIn(f'href="{hub["path"]}/"', self.html)

        sample_prog = next((self.output / "p").glob("*/index.html")).read_text(encoding="utf-8")
        prog_ld = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', sample_prog, re.S)[1])
        webpage = next(n for n in prog_ld["@graph"] if n["@type"] == "WebPage")
        self.assertRegex(webpage.get("dateModified", ""), r"^\d{4}-\d{2}-\d{2}$")
        self.assertIn("主題專區與相關方案", sample_prog)


if __name__ == "__main__":
    unittest.main()
