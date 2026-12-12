"""急難救助、家庭補助與學生優惠的成卡規則：只在這兩類來源放寬，獎學金來源維持原規則。不連外、不呼叫模型。"""
import unittest

from scripts.expand_sources import clean_title, named_candidate, resource_title
from scripts.propose_radar_update import FORM_DOCUMENT, GENERIC_TITLE, distinct_named_cards
from scripts.semantic_facts import discover_identity


def blocks(*texts, kind="paragraph"):
    return [{"locator": f"SYNTH/{i}", "text": text, "kind": kind} for i, text in enumerate(texts)]


RELIEF = blocks("申請對象：本校學生家庭遭逢重大變故，經濟陷入困境者。", "檢附證明文件向生活輔導組申請。")
PERK = blocks("Students get free access with a verified school email.")


class ReliefAndPerkTests(unittest.TestCase):
    def test_relief_titles_count_only_for_living_sources(self):
        self.assertTrue(resource_title("學生急難濟助實施辦法", "living"))
        self.assertFalse(resource_title("學生急難濟助實施辦法", "scholarship"))
        self.assertTrue(resource_title("Tableau for Students", "ai"))
        self.assertFalse(resource_title("Tableau for Students", None))
        # 給研究人員的方案也算 AI 優惠；只在 ai 類別放寬。
        self.assertTrue(resource_title("Claude Team plan for scientists", "ai"))
        self.assertTrue(resource_title("研究人員方案", "ai"))
        self.assertFalse(resource_title("Claude Team plan for scientists", None))

    def test_household_eligibility_is_found_only_for_living_sources(self):
        self.assertIsNone(discover_identity(RELIEF))
        found = discover_identity(RELIEF, "living")
        self.assertEqual(found["kind"], "eligibility_clause")
        self.assertIn("請核對來源", found["text"])
        row = {"category": "living", "url": "https://example.test/relief"}
        self.assertTrue(named_candidate(row, {"title": "學生急難濟助", "kind": "html", "blocks": RELIEF}, None))
        self.assertFalse(named_candidate({**row, "category": "scholarship"}, {"title": "學生急難濟助", "kind": "html", "blocks": RELIEF}, None))

    def test_perk_page_uses_body_rule_or_the_title_that_names_students(self):
        self.assertIn("看來源", discover_identity(PERK, "ai")["text"])
        marketing = blocks("Build anything together.", "Plans for every team.")
        self.assertIsNone(discover_identity(marketing, "ai"))
        titled = blocks("Figma for Education", kind="heading") + marketing
        self.assertEqual(discover_identity(titled, "ai")["units"][0]["text"], "Figma for Education")
        self.assertIsNone(discover_identity(titled, "living"))

    def test_english_phd_students_read_as_eligibility(self):
        found = discover_identity(blocks("Eligible applicants are PhD students enrolled at a university in the region."))
        self.assertEqual(found["kind"], "eligibility_clause")
        self.assertIn("phd", found["degrees"])

    def test_titles_drop_attachment_numbers_dates_and_law_system_names(self):
        self.assertEqual(clean_title("附件1：115年單親培力計畫"), "115年單親培力計畫")
        self.assertEqual(clean_title("國立清華大學學生急難貸款辦法1140514"), "國立清華大學學生急難貸款辦法")
        self.assertEqual(clean_title("教育部主管法規共用系統-法規內容-低收入戶學生助學金實施要點"), "低收入戶學生助學金實施要點")
        self.assertEqual(clean_title("2026 鴻海科技獎"), "2026 鴻海科技獎")

    def test_resource_lists_and_attachment_tables_do_not_become_cards(self):
        self.assertTrue(GENERIC_TITLE.search("政府機關急難救助資源"))
        for title in ("急難扶助辦法-附表檢附證明及補助標準表", "辦理各項扶助慰問金申辦說明表", "單親培力計畫就學助費申請QA"):
            self.assertTrue(FORM_DOCUMENT.search(title), title)
        self.assertFalse(FORM_DOCUMENT.search("單親培力計畫"))

    def test_attachment_with_a_year_is_the_same_program_as_the_page(self):
        card = lambda i, title, url: {"candidate_id": i, "title": title, "source_metadata": {"url": url}}
        kept, dropped = distinct_named_cards([card("a", "115年單親培力計畫", "https://x.test/a.odt"), card("b", "單親培力計畫", "https://x.test/p")])
        self.assertEqual([c["candidate_id"] for c in kept], ["b"])
        self.assertEqual(dropped[0]["reason"], "same_title_same_site")



class ResearcherPlanTest(unittest.TestCase):
    def test_researcher_eligibility_beats_student_testimonial(self):
        page = blocks(
            "As an MD-PhD student juggling course work and lab experiments, having a tool this versatile has been transformative.",
            "Principal investigators (PIs) or equivalent at accredited universities and nonprofit research institutes are eligible to apply.")
        found = discover_identity(page, "ai")
        self.assertEqual(found["kind"], "eligibility_clause")
        self.assertTrue(found["text"].startswith("由計畫主持人（PI）"))
        self.assertEqual(found["applicant"], "principal_investigator")
        self.assertEqual(found["units"][0]["locator"], "SYNTH/1")

    def test_teaser_article_inside_main_is_not_the_body(self):
        from bs4 import BeautifulSoup
        from scripts.expand_sources import body_selector
        long = "<p>" + "Eligibility and pricing details. " * 20 + "</p>"
        teaser = BeautifulSoup("<main>" + long + "<article><p>Related story</p></article></main>", "html.parser")
        self.assertEqual(body_selector(teaser), "main")
        # 正文本身就是 article（公告頁）時照舊取 article。
        notice = BeautifulSoup("<main><nav>Home</nav><article>" + long + "</article></main>", "html.parser")
        self.assertEqual(body_selector(notice), "article")

    def test_pi_program_card_has_pi_applicant_not_student_step(self):
        from scripts.extract_candidates import extract_from_in_memory_blocks
        from scripts.verify_candidates import verify_candidate
        source = {"id": "synthetic-pi-plan", "url": "https://example.org/plan", "title": "Team plan for scientists",
                  "category": "research_tools", "resource_kind": "tool_subscription", "evidence_mode": "hash_only"}
        page = blocks("Verified principal investigators qualify for the plan and then add their research team to free seats.",
                      "As a PhD student, I use it every day.")
        card = extract_from_in_memory_blocks(source, page, "e" * 64, "2026-11-19T12:00:00+08:00", as_of="2026-11-19")[0]
        self.assertEqual(card["participants"]["applicant"], "principal_investigator")
        self.assertEqual([s["actor"] for s in card["schedule"]["steps"]], ["principal_investigator"])
        self.assertIn("研究團隊成員由主持人加入", card["eligibility"]["identity"]["text"])
        self.assertEqual(card["schedule"]["steps"][0]["refs"], card["eligibility"]["identity"]["refs"])
        # 檢核也擋住「主持人方案卻寫學生申請」。
        card["schedule"]["steps"][0]["actor"] = "student"
        errors = verify_candidate(card)["verification"]["errors"]
        self.assertIn("principal_investigator_program_has_student_step", errors)

    def test_student_perk_card_keeps_student_step(self):
        from scripts.extract_candidates import extract_from_in_memory_blocks
        source = {"id": "synthetic-student-perk", "url": "https://example.org/edu", "title": "Tool for Students",
                  "category": "research_tools", "resource_kind": "tool_subscription", "evidence_mode": "hash_only"}
        card = extract_from_in_memory_blocks(source, PERK, "e" * 64, "2026-11-19T12:00:00+08:00", as_of="2026-11-19")[0]
        self.assertEqual([s["actor"] for s in card["schedule"]["steps"]], ["student"])
        self.assertNotEqual(card["participants"]["applicant"], "principal_investigator")

    def test_student_perk_unchanged(self):
        self.assertNotIn("計畫主持人", discover_identity(PERK, "ai")["text"])


class OpenResearchApiExtractionTest(unittest.TestCase):
    def test_open_api_titles_count_only_for_ai_and_research_tools(self):
        for title in ("Rate Limits - GroqDocs", "Pricing · Cloudflare Workers AI docs", "REST API - Crossref", "CORE API"):
            self.assertTrue(resource_title(title, "ai"), title)
            self.assertTrue(resource_title(title, "research_tools"), title)
            self.assertFalse(resource_title(title, "living"), title)
            self.assertFalse(resource_title(title, "scholarship"), title)
            self.assertFalse(resource_title(title, None), title)

    def test_generic_docs_h1_prefers_page_title_for_research_tools(self):
        from scripts.expand_sources import prepare_response
        html = (
            "<html><head><title>Pricing · Cloudflare Workers AI docs</title></head>"
            "<body><article><h1>Pricing</h1>"
            "<p>Our free allocation allows anyone to use a total of 10,000 Neurons per day at no charge. "
            "Workers AI is included in both the Free and Paid Workers plans.</p></article></body></html>"
        ).encode("utf-8")
        resp = {"body": html, "headers": {"content-type": "text/html; charset=utf-8"}, "url": "https://developers.cloudflare.com/workers-ai/platform/pricing/"}
        prepared = prepare_response(resp, {}, ["developers.cloudflare.com"], category="research_tools")
        self.assertEqual(prepared["title"], "Pricing · Cloudflare Workers AI docs")

    def test_open_api_eligibility_only_applies_to_ai_and_research_tools(self):
        no_key = blocks("Query all of OpenAlex over HTTP — free to start, no key required.", "Basic use is free.")
        free_tier = blocks("Our free allocation allows anyone to use a total of 10,000 Neurons per day at no charge.")
        self.assertIsNone(discover_identity(no_key))
        self.assertIsNone(discover_identity(no_key, "living"))
        self.assertIsNone(discover_identity(free_tier, "scholarship"))

        no_key_claim = discover_identity(no_key, "research_tools")
        self.assertEqual(no_key_claim["kind"], "eligibility_clause")
        self.assertIn("免金鑰", no_key_claim["text"])

        free_claim = discover_identity(free_tier, "ai")
        self.assertEqual(free_claim["kind"], "eligibility_clause")
        self.assertIn("僅限處理公開資料", free_claim["text"])

        # 標題含 Academic 但正文為公開免認證 API 時，不誤判為學生優惠。
        academic_api = blocks("Semantic Scholar Academic Graph API", kind="heading") + blocks(
            "Most Semantic Scholar endpoints are available to the public without authentication, rate-limited to 1000 requests per second."
        )
        academic_claim = discover_identity(academic_api, "research_tools")
        self.assertIn("公開開放之研究／書目 API", academic_claim["text"])

    def test_open_api_card_extracts_quota_with_field_evidence_and_passes_verification(self):
        from scripts.extract_candidates import extract_from_in_memory_blocks
        from scripts.verify_candidates import verify_candidate
        source = {
            "id": "synthetic-workers-ai",
            "url": "https://developers.cloudflare.com/workers-ai/platform/pricing/",
            "title": "Cloudflare Workers AI 免費額度與定價",
            "category": "research_tools",
            "resource_kind": "tool_subscription",
            "evidence_mode": "hash_only",
        }
        page = blocks(
            "Our free allocation allows anyone to use a total of 10,000 Neurons per day at no charge.",
            "Workers AI is included in both the Free and Paid Workers plans.",
        )
        card = extract_from_in_memory_blocks(source, page, "a" * 64, "2026-12-09T12:00:00+08:00", as_of="2026-12-09")[0]
        self.assertIn("10,000 Neurons", card["benefit"]["summary"])
        self.assertTrue(card["benefit"]["refs"])
        ev_paths = {e["field_path"] for e in card["field_evidence"]}
        self.assertIn("benefit.summary", ev_paths)
        self.assertIn("eligibility.identity", ev_paths)
        ver = verify_candidate(card, in_memory_blocks=page)
        self.assertEqual(ver["verification"]["errors"], [])

    def test_public_api_without_key_or_free_claim_does_not_say_free(self):
        # NCBI／ClinicalTrials.gov 只寫「公開 API」：標開放對象，不宣稱免金鑰或免費額度。
        page = blocks("The E-utilities are the public API to the NCBI Entrez system and allow access to all Entrez databases.")
        claim = discover_identity(page, "research_tools")
        self.assertEqual(claim["kind"], "eligibility_clause")
        self.assertNotIn("免金鑰", claim["text"])
        self.assertNotIn("免費", claim["text"])
        self.assertIsNone(discover_identity(page, "living"))

    def test_spelled_out_rate_limit_is_quoted_from_source(self):
        from scripts.semantic_facts import discover_api_quota
        page = blocks("Frequency: Please do not post more than three URL requests per second.")
        quota = discover_api_quota(page)
        self.assertIn("three URL requests per second", quota["text"])
        self.assertIsNone(discover_api_quota(blocks("Please be polite to our servers.")))

    def test_scholarship_card_does_not_use_api_quota_rule(self):
        from scripts.extract_candidates import extract_from_in_memory_blocks
        source = {
            "id": "synthetic-scholarship",
            "url": "https://example.edu.tw/scholarship",
            "title": "範例大學研究生獎學金",
            "category": "living_tuition",
            "resource_kind": "scholarship",
            "evidence_mode": "hash_only",
        }
        page = blocks("本獎學金開放本校碩士班在學學生申請，提供 free access 與 rate limits 說明。")
        card = extract_from_in_memory_blocks(source, page, "b" * 64, "2026-12-09T12:00:00+08:00", as_of="2026-12-09")[0]
        self.assertEqual(card["benefit"]["summary"], "金額請見來源")


    def test_student_perk_card_benefit_summary_is_not_rewritten_by_api_quota(self):
        # 學生優惠頁正文提到 free plan、API keys，也不改成開放 API 的額度摘要或資格。
        from scripts.extract_candidates import extract_from_in_memory_blocks
        source = {"id": "synthetic-student-perk-free-plan", "url": "https://example.org/education", "title": "Tool for Education",
                  "category": "research_tools", "resource_kind": "tool_subscription", "evidence_mode": "hash_only"}
        page = blocks("Tool for Education", kind="heading") + blocks(
            "Get free access to the Plus plan with a verified school email.",
            "Our free plan is available to all users, with rate limits on the API.",
        )
        card = extract_from_in_memory_blocks(source, page, "c" * 64, "2026-12-12T12:00:00+08:00", as_of="2026-12-12")[0]
        self.assertEqual(card["benefit"], {"summary": "金額請見來源", "items": [], "refs": []})
        self.assertNotIn("benefit.summary", {e["field_path"] for e in card["field_evidence"]})

    def test_negated_free_tier_is_not_reported_as_free(self):
        from scripts.semantic_facts import discover_api_quota
        for text in ("There is no free tier; API keys are required for all applications.",
                     "We do not offer a free plan for API users.", "本服務不提供免費方案，API 需付費。"):
            page = blocks(text)
            self.assertIsNone(discover_api_quota(page), text)
            self.assertIsNone(discover_identity(page, "research_tools"), text)
        self.assertIn("免費層", discover_api_quota(blocks("No credit card required. Free tier available to all developers."))["text"])

    def test_open_access_content_is_not_a_no_key_claim(self):
        page = blocks("Access millions of open access papers through our API.")
        self.assertIsNone(discover_identity(page, "research_tools"))
        available = discover_identity(blocks("Our publicly available REST API exposes the metadata."), "research_tools")
        self.assertNotIn("免金鑰", available["text"])
        self.assertIn("免金鑰", discover_identity(blocks("Polite pool: include your email in requests."), "research_tools")["text"])

    def test_student_title_is_not_flipped_to_open_api(self):
        for body in ("Our free plan gives all users unlimited pages.", "Create API keys for your applications in the dashboard."):
            page = blocks("Tool for Students", kind="heading") + blocks(body)
            claim = discover_identity(page, "research_tools")
            self.assertIn("學生優惠", claim["text"], body)
            self.assertNotIn("免限學生身分", claim["text"], body)

    def test_negation_after_phrase_and_trials_are_not_a_free_tier(self):
        from scripts.semantic_facts import discover_api_quota
        for text in ("The free tier is no longer available for API users.",
                     "The free plan has been discontinued for all API users and developers.",
                     "目前未提供 free tier，API users 須付費。",
                     "免費方案已停止，free plan users 的 API 請求將被拒絕。",
                     "Free plan 提供 14 天 free trial，供 API developers 試用。",
                     "Free plan: start a 14-day free trial for API users."):
            page = blocks("Rate limits apply to every endpoint.", text)
            self.assertIsNone(discover_identity(page, "research_tools"), text)
            self.assertNotIn("免費層", discover_api_quota(page)["text"], text)
            self.assertIsNone(discover_api_quota(blocks(text)), text)

    def test_key_required_or_retired_pool_is_not_a_no_key_claim(self):
        from scripts.semantic_facts import discover_api_quota
        for text in ("Requests without authentication are rejected.",
                     "To call the endpoints, an API key is required.",
                     "The polite pool has been retired."):
            page = blocks(text)
            self.assertIsNone(discover_identity(page, "research_tools"), text)
            self.assertIsNone(discover_api_quota(page), text)
        # 「No API key is required」不是在說要金鑰。
        self.assertIn("免金鑰", discover_identity(blocks("No key required. No API key is required for the public endpoints."), "research_tools")["text"])

    def test_rate_limits_or_api_keys_alone_are_not_a_free_tier(self):
        for text in ("Rate limits regulate how frequently users and applications can access our API.",
                     "Create API keys for your applications in the dashboard.",
                     "API keys are issued to paying customers only; rate limits apply to all requests."):
            self.assertIsNone(discover_identity(blocks(text), "research_tools"), text)
            self.assertIsNone(discover_identity(blocks(text), "ai"), text)

    def test_credit_grant_and_subsidy_pages_are_not_open_api_pages(self):
        # 依四種頁面型態合成的文字（非來源原文）：研究雲端額度申請、地方政府課程、訂閱費補助。只出現 free／API 一詞不算開放 API 文件。
        from scripts.extract_candidates import extract_from_in_memory_blocks
        from scripts.semantic_facts import open_api_page
        pages = {
            "Cloud Credit for Research": ("The program gives researchers free access to cloud services at no charge to their applications.",
                                          "Promotional credits can be used for compute, storage and API usage."),
            "Apply for cloud research credits": ("Get free access to cloud computing for your research; credits cover API requests made by your applications.",
                                                 "Faculty and PhD students at accredited institutions can submit a proposal."),
            "青年數位工具人才培育計畫開放報名": ("課程全程免費（free access），學員可使用生成式 AI 工具與 API 完成專題，名額有限。",
                                    "設籍或就學就業於本市之青年均可報名。"),
            "青年AI工具補助計畫": ("補助 AI 工具訂閱費，每人每月上限 500 元；使用 free plan 的 users 不在補助範圍，API 用量費亦不補助。",
                            "設籍本市之 18 至 35 歲青年得提出申請。"),
        }
        for title, body in pages.items():
            page = blocks(title, kind="heading") + blocks(*body)
            self.assertIsNone(open_api_page(page), title)
            claim = discover_identity(page, "research_tools")
            self.assertNotIn("API", (claim or {}).get("text", ""), title)
            source = {"id": "synthetic-not-api", "url": "https://example.org/program", "title": title,
                      "category": "research_tools", "resource_kind": "tool_subscription", "evidence_mode": "hash_only"}
            for card in extract_from_in_memory_blocks(source, page, "d" * 64, "2026-12-12T12:00:00+08:00", as_of="2026-12-12"):
                self.assertNotIn("API", card["eligibility"]["identity"]["text"], title)
                self.assertNotIn("免費層", card["benefit"]["summary"], title)
        # 同樣的免費句，頁面有端點／速率文件時才算開放 API。
        self.assertIsNotNone(open_api_page(blocks("Free access for all developers.", "Rate limits: 30 requests per minute per endpoint.")))

    def test_guards_only_cancel_the_sentence_they_are_in(self):
        # 否定句只抵銷同一句的肯定句；每句都單獨成頁，另加一段速率文件讓頁面算 API 文件。
        from scripts.semantic_facts import discover_api_quota
        doc = "Rate limits apply to every request."
        for text, claim, quota in (
                ("No key required for basic search. An API key is required only for the bulk endpoints.", "免金鑰", "免金鑰"),
                ("An API key is required only for write access; reading works without authentication.", "免金鑰", "免金鑰"),
                ("Our free plan includes 1,000 API requests per day; start a free trial of Pro for higher limits.", "免費層", "免費層"),
                ("Free tier users are no longer limited to 5 requests per minute.", "免費層", "免費層"),
                ("No API key is required.", "免金鑰", "免金鑰"),
                ("The API no longer requires an API key.", "免金鑰", "免金鑰")):
            page = blocks(doc, text)
            self.assertIn(claim, discover_identity(page, "research_tools")["text"], text)
            self.assertIn(quota, discover_api_quota(blocks(text))["text"], text)  # 摘要上限兩項，不放速率文件那段

    def test_negative_phrasings_do_not_yield_the_claim(self):
        from scripts.semantic_facts import discover_api_quota
        doc = "Rate limits apply to every request."
        for text, word in (
                ("You cannot call the endpoints without authentication.", "免金鑰"),
                ("Requests without authentication return 403.", "免金鑰"),
                ("The polite pool no longer exists.", "Polite Pool"),
                ("We have sunset the free plan.", "免費"),
                ("Free access to the API was removed in 2025.", "免費"),
                ("The free plan does not include API access.", "免費"),
                ("免費方案不含 API 存取。", "免費")):
            for page in (blocks(text), blocks(doc, text)):
                self.assertIsNone(discover_identity(page, "research_tools"), text)
                self.assertNotIn(word, (discover_api_quota(page) or {}).get("text", ""), text)
                self.assertNotIn("免金鑰", (discover_api_quota(page) or {}).get("text", ""), text)

    def test_guards_are_scoped_to_their_clause(self):
        # 合成句（非來源原文）。肯定與否定要在同一個子句才互相抵銷；alone＝單獨一句就看得出是 API 文件。
        from scripts.semantic_facts import discover_api_quota
        doc = "Rate limits apply to every request."
        for text, word, alone in (
                ("No key required for search, but an API key is required for bulk downloads.", "免金鑰", True),
                ("Most endpoints are available without authentication, although an API key is required for higher rate limits.", "免金鑰", True),
                ("The free tier does not include priority support, but developers get 500 requests per day.", "免費層", True),
                ("Our free tier gives developers 1,000 API calls per month. Sign up to get an API key.", "免費層", True),
                ("The free tier (i.e. no credit card needed) lets developers make 100 requests per day.", "免費層", True),
                ("Unlike a free trial, the free tier for developers never expires.", "免費層", False),
                ("Free plan users are no longer required to add a credit card to call the API.", "免費層", False),
                ("Free tier requests are not rejected when the quota is exceeded; they are queued.", "免費層", False),
                ("Add your email to join the polite pool and no longer share rate limits with anonymous traffic.", "禮貌池", True)):
            for page in [blocks(doc, text)] + ([blocks(text)] if alone else []):
                self.assertIn(word, discover_identity(page, "research_tools")["text"], text)
            quota_word = "Polite Pool" if word == "禮貌池" else word
            self.assertIn(quota_word, discover_api_quota(blocks(text))["text"], text)
        for text, word in (
                ("Free plan for individual users. API access is not included in the free plan.", "免費"),
                ("The free plan includes the web dashboard for all users. The API is not free: it requires a paid subscription.", "免費"),
                ("The free plan for developers (approx. 100 requests per day) has been discontinued.", "免費"),
                ("Only paid plans include API access; the free tier is for the dashboard.", "免費"),
                ("Without authentication, requests are rejected.", "免金鑰"),
                ("Access without authentication is not possible.", "免金鑰")):
            for page in (blocks(text), blocks(doc, text)):
                self.assertIsNone(discover_identity(page, "research_tools"), text)
                self.assertNotIn(word, (discover_api_quota(page) or {}).get("text", ""), text)

    def test_guards_cancel_only_claims_about_the_same_thing(self):
        # 合成句（非來源原文）。否定要講的是免費層本身／免認證本身才抵銷；超過額度才拒絕、試用與免費層並列、改寫不算否定。
        from scripts.semantic_facts import discover_api_quota
        doc = "Rate limits apply to every request."
        for text, word in (
                ("The free tier allows 60 API requests per minute and additional requests are rejected with a 429 status code.", "免費層"),
                ("We provide free access to U.S. Geological Survey data through this REST API.", "免費層"),
                ("The read endpoints can be used without authentication and return an error only when the rate limit is exceeded.", "免金鑰"),
                ("Requests without authentication are blocked after 100 calls per day; register for a key to raise the limit.", "免金鑰"),
                ("Start on the free tier with 100 API calls per day, or begin a free trial of the Pro plan.", "免費層"),
                ("We haven't changed the free tier limits: 100 API requests per day.", "免費層"),
                ("We haven't removed the free tier; developers still get 100 requests per day.", "免費層"),
                ("The free tier is not being discontinued: it still covers 200 API calls per day.", "免費層"),
                ("The free plan, like the free trial, includes 100 API calls per day.", "免費層")):
            self.assertIn(word, discover_identity(blocks(doc, text), "research_tools")["text"], text)
            self.assertIn(word, discover_api_quota(blocks(text))["text"], text)
        for text, word in (
                ("Developers who want API calls must upgrade from the free plan. Rate limits start at 60 RPM.", "免費"),
                ("Our API has separate pricing from the free plan. Rate limits are listed below.", "免費"),
                ("No key is required to browse the API documentation, but every API call needs a bearer token.", "免金鑰"),
                ("No key is required to view the pricing page, but all API requests need a token.", "免金鑰"),
                ("Without authentication, you can't access any endpoints.", "免金鑰"),
                ("Starting in v3, the REST API no longer accepts requests without authentication.", "免金鑰"),
                ("Free plan requests are rejected with 403 since the API moved to paid plans in 2025.", "免費")):
            for page in (blocks(text), blocks(doc, text)):
                self.assertIsNone(discover_identity(page, "research_tools"), text)
                self.assertNotIn(word, (discover_api_quota(page) or {}).get("text", ""), text)

    def test_negated_refusal_or_payment_word_is_not_a_requirement(self):
        # 合成句（非來源原文）。「不會被拒絕」「不必付費」是在說可以用，不能讀成要認證／要付費。
        from scripts.semantic_facts import discover_api_quota
        doc = "See the API reference for request parameters and response schemas."
        for text, word in (
                ("Requests without authentication are never rejected, but they share a common quota.", "免金鑰"),
                ("Requests without authentication are not blocked, but they are limited to 1 request per second.", "免金鑰"),
                ("You can call the API without authentication, and you won't get an error unless you exceed 100 requests per day.", "免金鑰"),
                ("Queries without authentication won't be rejected; they just run in the slower shared pool.", "免金鑰"),
                ("You don't need a paid plan to get started: the free tier covers 1,000 requests per month.", "免費層"),
                ("The free tier includes 500 requests per day and does not require a paid account.", "免費層"),
                ("The free plan gives you 100 requests per day, and batch endpoints are only available on paid plans.", "免費層")):
            self.assertIn(word, discover_identity(blocks(doc, text), "research_tools")["text"], text)
            self.assertIn(word, discover_api_quota(blocks(text))["text"], text)
        # 沒有否定的拒絕／付費字樣照舊擋住。
        for text in ("Requests without authentication are not accepted.",
                     "The free plan is for the dashboard, and API requests require a paid plan."):
            self.assertIsNone(discover_identity(blocks(doc, text), "research_tools"), text)

    def test_chinese_text_never_triggers_an_open_api_claim(self):
        # 合成句（非來源原文）。開放 API 的肯定字樣只認英文：中文的免費方案／免費額度／請求／呼叫出現在停用公告、
        # 方案比較、補助、課程、校園授權、獎項頁，一律不宣稱；真正的中文 API 文件頁也不宣稱（已知限制）。
        from scripts.semantic_facts import discover_api_quota, open_api_page
        for body in (("免費方案已於 2026 年 1 月停止，既有金鑰的請求將被拒絕。Rate limit：60 RPM。",),
                     ("免費方案不支援 API 呼叫，請升級至專業版。Rate limit：60 RPM。",),
                     ("免費方案無法呼叫 API。專業版 rate limit 為 60 RPM。",),
                     ("每位獲補助者可獲得新臺幣 3,000 元免費額度，可用於 API 呼叫與 GPU 運算。", "平台以 REST API 提供，rate limit 請見技術文件。"),
                     ("課程期間學員可使用主辦單位提供的免費額度呼叫語言模型，名額 30 人。", "課程內容涵蓋 REST API 串接與 rate limit 處理。"),
                     ("全校教職員生皆可啟用免費方案，每日 50 次請求；請以學校信箱登入。", "API rate limits 依原廠公告。"),
                     ("獲獎團隊將獲贈雲端平台免費額度，得用於模型呼叫。", "決選名單將公告於競賽網站，rate limit 另行公告。"),
                     ("免費層每分鐘可發 60 次 API 請求，超過額度的請求會被拒絕。", "Rate limit：60 RPM。"),
                     ("Free use of the images is permitted for research; bulk API requests need a signed licence.",
                      "See the API reference for request parameters and response schemas.")):
            page = blocks("公告", kind="heading") + blocks(*body)
            self.assertIsNone(open_api_page(page), body[0])
            self.assertNotIn("免限學生身分", (discover_identity(page, "research_tools") or {}).get("text", ""), body[0])
            self.assertNotIn("免費層", (discover_api_quota(page) or {}).get("text", ""), body[0])
        # 中文頁上的英文句照樣算；「free use」要寫明是 API 的。
        self.assertIn("免費層", discover_identity(blocks("開發者文件：The free tier includes 1,000 API requests per day。"), "research_tools")["text"])
        self.assertIn("免費層", discover_identity(blocks("Free use of the API is limited to 1,000 requests per day."), "research_tools")["text"])

    def test_sentence_splitter_keeps_abbreviations_numbers_and_urls_whole(self):
        from scripts.semantic_facts import discover_api_quota, unit_sentences
        for text in ("Use a client (e.g. Python or curl) with v3.0 of the API at https://api.example.org/v3.0/works.",
                     "Anonymous clients (i.e. Those without a key) may send approx. 1.5 requests per second vs. 10 for members etc. in total."):
            self.assertEqual(unit_sentences(blocks(text)), [text])
        self.assertEqual(len(unit_sentences(blocks("No key required. Rate limits apply! 每日上限 100 次。Sign up?"))), 4)
        quota = discover_api_quota(blocks("Anonymous clients may send 1.5 requests per second."))
        self.assertIn("提及 1.5 requests per second", quota["text"])

    def test_real_page_phrasings_free_api_access_no_registration_and_key_only_for_rate(self):
        # 合成句（非來源原文），依兩個真實文件頁的句型寫：清單項目「Free API access without registration」，
        # 以及「不帶金鑰每秒 N 次、帶金鑰提高到 M 次」。後者是推論：金鑰只用來提高速率，所以不帶金鑰也能用。
        from scripts.semantic_facts import discover_api_quota
        doc = "Rate limits apply to every request."
        for text, word in (
                ("Free API access without registration (shared pool for anonymous clients).", "免金鑰"),
                ("No registration required to use the API.", "免金鑰"),
                ("You can query the API without registering.", "免金鑰"),
                ("Free API access for everyone.", "免費層"),
                ("We offer free API usage to researchers and libraries.", "免費層"),
                ("The Example API limits the number of requests per second (rps) to 3. Registering for an API key raises the rate to 10 rps.", "免金鑰"),
                ("You can increase the rate limit to 10 requests per second if you obtain and use an API key.", "免金鑰"),
                ("A higher rate limit is available when you use an API key.", "免金鑰"),
                ("Using an API key increases your limit to 600 requests per minute.", "免金鑰")):
            for page in (blocks(doc, text), blocks(doc, text, kind="list_item")):
                self.assertIn(word, discover_identity(page, "research_tools")["text"], text)
            self.assertIn(word, discover_api_quota(blocks(text))["text"], text)  # 摘要上限兩項，不放速率文件那段
            self.assertIsNone(discover_identity(blocks(doc, text), "scholarship"), text)
        for text in ("Free API access is no longer available without registration.",
                     "You cannot use the API without registration.",
                     "A paid API key raises the limit to 100 requests per second.",
                     "Upgrade to a paid plan to increase your rate limit.",
                     "API key required; premium keys get higher limits.",
                     "An API key is required for all requests. Using an API key from a verified account increases the rate to 10 rps.",
                     "You can increase the rate limit by using an API key from a paid plan."):
            for page in (blocks(text), blocks(doc, text)):
                self.assertIsNone(discover_identity(page, "research_tools"), text)
                summary = (discover_api_quota(page) or {}).get("text", "")
                self.assertNotIn("免金鑰", summary, text)
                self.assertNotIn("免費", summary, text)
        # 文件免註冊可讀，不代表 API 免註冊；同頁 API 段落寫要付費金鑰。
        page = blocks("Free access to the documentation without registration.", "API access: a paid API key is required for every request.")
        self.assertIsNone(discover_identity(page, "research_tools"))
        self.assertIsNone(discover_api_quota(page))

    def test_rate_summary_reads_postposed_numbers_and_lists_two_rates(self):
        # 合成句（非來源原文）。數字不補、不改：小數整個取，最多列兩個。
        from scripts.semantic_facts import discover_api_quota
        for text, expected in (
                ("The Example API limits the number of requests per second (rps) to 3. Registering for an API key raises the rate to 10 rps.",
                 "速率限制提及 3 requests per second、10 rps（"),
                ("Anonymous traffic is capped at requests per second to 1.5 for all endpoints.", "速率限制提及 1.5 requests per second（"),
                ("Clients are limited to 5 requests per second; registered clients get 20 requests per second and 50 requests per second at night.",
                 "速率限制提及 5 requests per second、20 requests per second（"),
                # 第二個速率的子句有會員／方案字樣就不列。
                ("Clients are limited to 5 requests per second; members get 20 requests per second and partners 50 requests per second.",
                 "速率限制提及 5 requests per second（"),
                ("We reduced latency per request and requests per day to the archive grew by 40 percent.", None)):
            summary = (discover_api_quota(blocks(text)) or {}).get("text", "")
            if expected:
                self.assertIn(expected, summary, text)
            else:
                self.assertNotIn("速率限制提及", summary, text)
        self.assertNotIn("50 requests", discover_api_quota(blocks("Limited to 5 requests per second; members get 20 requests per second and partners 50 requests per second."))["text"])

    def test_narrowed_open_api_additions_claim_only_the_api_itself(self):
        # 合成頁（非來源原文）。免註冊、金鑰只提高速率、free API access、數字後置的速率這四種寫法都收到最窄，守門看整頁：
        # 寧可少報。每頁另加一段 API reference 的句子，讓頁面看得出是 API 文件。
        from scripts.semantic_facts import discover_api_quota
        ctx = "See the API reference for request parameters and response schemas."

        def claims(paragraphs):
            page = blocks(*paragraphs, ctx)
            identity = (discover_identity(page, "research_tools") or {}).get("text", "")
            summary = (discover_api_quota(page) or {}).get("text", "")
            self.assertEqual(identity, (discover_identity(page, "ai") or {}).get("text", ""), paragraphs)
            self.assertIsNone(discover_identity(page, "scholarship"), paragraphs)
            return identity, summary, identity + "|" + summary

        # (段落, 要有的宣稱字樣, 摘要要帶的速率)
        for paragraphs, word, rates in (
                (["Free API access without registration.", "Anonymous clients share a common pool of 5 requests per second."], "免金鑰", []),
                (["No registration is needed to query the REST API.", "Requests are limited to 5 requests per second."], "免金鑰", []),
                (["The API limits the number of requests per second (rps) to 3. Using an API key increases the limit to 10 requests per second."], "免金鑰", ["3 requests per second", "10 requests per second"]),
                (["You can call the API without registering.", "If you register for an API key, your rate limit is raised to 10 requests per second."], "免金鑰", []),
                (["We provide free API access to the scholarly community.", "Usage is limited to 100 requests per minute."], "免費層", []),
                (["By default, clients are limited to 3 requests per second. With an API key you get a higher rate limit of 10 requests per second."], "免金鑰", ["3 requests per second", "10 requests per second"]),
                (["Free API usage is available to all users, limited to 1,000 requests per day."], "免費層", ["1,000 requests per day"]),
                (["To get a higher rate limit, include an API key with your requests."], "免金鑰", []),
                (["Registering for an API key raises your limit from 1 to 10 requests per second."], "免金鑰", []),
                (["All endpoints of the API can be used without registration.", "Please keep your usage below 60 requests per minute."], "免金鑰", []),
                (["No registration required to use the API, but registered users get 50 requests per second."], "免金鑰", []),
                (["Anonymous access is limited to requests per minute to 30.", "When you use an API key, a higher limit of 120 requests per minute applies."], "免金鑰", ["30 requests per minute"]),
                (["Our service offers free API use for non-commercial projects.", "The rate limit is 2 requests per second."], "免費層", [])):
            identity, summary, both = claims(paragraphs)
            self.assertIn(word, identity, paragraphs)
            for rate in rates:
                self.assertIn(rate, summary, paragraphs)
        # (段落, 免費層宣稱是否本來就成立, 摘要不可出現的字樣)：都不可宣稱免金鑰。
        for paragraphs, free_ok, bad in (
                (["The API reference can be read without registration.", "An API key is required for every request."], False, []),
                (["The full data dump can be downloaded without registration, while the API requires a key.", "Keys are rate limited to 10 requests per second."], False, []),
                (["You can subscribe to API status updates without registering.", "To call the API you must create an account and generate a token."], False, []),
                (["Until 2023 the API could be used without registration.", "An API key is now mandatory for all endpoints."], False, []),
                (["You can no longer use the API without registration.", "Sign up to obtain your credentials."], False, []),
                (["The API is not accessible without registration.", "Rate limits are documented below."], False, []),
                (["Using an API key from the Pro plan increases your limit to 100 requests per second.", "The Starter plan is limited to 10 requests per second."], False, []),
                (["Every request must be authenticated with your API key.", "Using an API key with a verified email address increases the rate limit to 10 requests per second."], False, []),
                (["Contact us to increase your rate limit.", "An API key is issued after your application is approved."], False, []),
                (["An enterprise API key increases the limit to 1,000 requests per minute."], False, []),
                (["You can increase the rate limit by upgrading your plan.", "Requests are limited to 60 requests per hour on the basic plan."], False, []),
                (["Authentication is required for all endpoints.", "You can raise your rate limit by requesting an API key with elevated access."], False, []),
                (["Free accounts are limited to 10 requests per minute; paid plans get 600 requests per minute.", "The free tier includes API access for personal projects."], True, ["600 requests per minute"]),
                (["Last year we grew requests per day to 5 million across the platform.", "The public API has a rate limit."], True, ["5 requests per day"]),
                (["We have reduced requests per day to 2019 levels after the migration.", "Rate limits apply to the REST API."], False, ["2019 requests per day"]),
                (["Free API access is included with every paid subscription.", "Subscribers can send 100 requests per minute."], False, []),
                (["Free API access ended on 1 March 2024.", "All API calls are now billed per request."], False, []),
                (["The search widget works without registration, but the API is restricted to institutional members.", "Members receive an API key by email."], False, []),
                (["The dashboard charts requests per minute to 2 decimal places.", "Rate limits depend on your plan."], False, ["2 requests per minute"]),
                (["Requests without registration are rejected by the API.", "Rate limits are listed in the API reference."], False, []),
                (["Registration is free. If you use an API key from a commercial license, your rate limit is higher.", "Academic users must request an API key by email."], False, []),
                (["You can get a higher rate limit if you buy an API key."], False, []),
                (["Unregistered use of the API is not permitted.", "With an API key you can make 5 requests per second."], False, []),
                (["Each API key is limited to 100 requests per day. Higher limits are available with an API key on the Business tier."], False, []),
                (["To use the API, sign up for a free account and create an API key.", "Using an API key with billing enabled increases the limit to 1,000 requests per minute."], True, []),
                (["本服務提供 Free API access without registration，詳見 API 文件。"], False, []),
                (["You can use the API explorer without registration.", "Production requests require an access token."], False, []),
                (["No registration is required to use the API playground.", "Live calls are available to registered users only."], False, []),
                (["No registration is needed to access the API documentation.", "Create an account to receive your client credentials."], False, []),
                (["Developers previously could call the API without registration.", "Since January all calls need a token."], False, []),
                (["We will soon let you query the API without registration.", "For now, sign in to the developer portal first."], False, []),
                (["Only partners can access the API without registration.", "Everyone else signs in with an institutional account."], False, []),
                (["Bots that call the API without registration are banned.", "Rate limits are listed in the API reference."], False, []),
                (["The sandbox API can be used without registration.", "Production access is granted after review."], False, []),
                (["Free API access without registration ended in 2022.", "Rate limits are listed in the API reference."], False, []),
                (["Some endpoints let you query the API without registration; most others require a key.", "Rate limits apply."], False, []),
                (["Anyone can use the API without registration during the beta period.", "After launch an account will be needed."], False, []),
                (["Please do not use the API without registering your application.", "Rate limits apply to all clients."], False, []),
                (["Using an API key does not increase the rate limit.", "Rate limits are the same for all clients of the REST API."], False, []),
                (["With an API key from your institution, you get a higher rate limit of 50 requests per second."], False, []),
                (["When you use an API key issued to sponsors, a higher limit applies.", "Rate limits are listed below."], False, []),
                (["Requests without an API key are rejected.", "To get a higher rate limit, include an API key with your requests."], False, []),
                (["All calls need a token.", "If you use an API key and a token together, your rate limit is raised to 20 requests per second."], False, []),
                (["Get your API key before making requests.", "Using an API key increases the limit after your account is reviewed."], False, []),
                (["Using an API key increases your limit to 100 requests per minute.", "Requests without credentials get HTTP 401."], False, []),
                (["If you use an API key, your rate limit is higher.", "All API keys are linked to a credit card on file."], False, []),
                (["Log in to the console and generate an API key to use the API.", "Using an API key increases the limit to 50 requests per second on request."], False, []),
                (["Registering for an API key raises your limit to 10 requests per second.", "Pricing starts at $20 per month for every key."], False, []),
                (["Load tests increased requests per second to 10,000 and the service stayed up.", "The public API has a rate limit."], False, ["10,000 requests per second"]),
                (["Traffic increased from 2 million requests per day to 3 after the outage.", "Rate limits apply to the REST API."], False, ["3 requests per day"]),
                (["The team limited requests per hour to 3 regions during testing.", "Rate limits apply to the REST API."], False, ["3 requests per hour"]),
                (["The cluster raised requests per second to 3-5k during the sale.", "Rate limits apply to the REST API."], False, ["3 requests per second"]),
                (["The free plan allows 60 requests per hour, and the Pro plan allows 5,000 requests per hour.", "API access is included in the free plan."], True, ["5,000 requests per hour"]),
                (["Anonymous users get 10 requests per minute. Enterprise customers get 10,000 requests per minute.", "Rate limits apply to the REST API."], False, ["10,000 requests per minute"]),
                (["Rate limits: 100 requests per day on Basic, 10,000 requests per day on Premium."], False, ["10,000 requests per day"]),
                (["Free API access is a benefit of institutional membership.", "Members can send 50 requests per minute."], False, []),
                (["Free API access for 14 days, then $49 per month.", "Rate limits apply."], False, []),
                (["Free API access comes with every Pro account.", "Rate limits apply."], False, []),
                (["Include an API key with every request.", "A higher limit applies when you use an API key."], False, []),
                (["You can use the API without registering a payment method.", "Rate limits apply."], False, []),
                (["Get free API access by joining the waitlist.", "Rate limits apply."], False, []),
                (["Free API access for students only.", "Rate limits apply."], False, [])):
            identity, summary, both = claims(paragraphs)
            self.assertNotIn("免金鑰", both, paragraphs)
            self.assertNotIn("禮貌池", identity, paragraphs)
            if not free_ok:
                self.assertNotIn("免費層", both, paragraphs)
            for text in bad:
                self.assertNotIn(text, summary, paragraphs)

    def test_course_mentioning_api_endpoints_is_not_an_open_api_page(self):
        from scripts.extract_candidates import extract_from_in_memory_blocks
        from scripts.semantic_facts import open_api_page
        page = blocks("青年 AI 應用課程", kind="heading") + blocks("課程免費（free access），學員可使用 API endpoints 完成專題。")
        self.assertIsNone(open_api_page(page))
        self.assertIsNone(discover_identity(page, "research_tools"))
        source = {"id": "synthetic-course", "url": "https://example.org/course", "title": "青年 AI 應用課程",
                  "category": "research_tools", "resource_kind": "tool_subscription", "evidence_mode": "hash_only"}
        for card in extract_from_in_memory_blocks(source, page, "f" * 64, "2026-12-12T12:00:00+08:00", as_of="2026-12-12"):
            self.assertNotIn("API", card["eligibility"]["identity"]["text"])
            self.assertNotIn("免費層", card["benefit"]["summary"])

    def test_not_limited_to_students_is_not_a_student_offer(self):
        text = "The free tier is open to everyone and not limited to students."
        for category in ("ai", "research_tools"):
            self.assertNotIn("學生優惠", (discover_identity(blocks(text), category) or {}).get("text", ""))
        # 同一段另有真正的學生優惠句時照舊。
        self.assertIn("學生優惠", discover_identity(blocks(text + " Students get 50% off with a verified school email."), "ai")["text"])


if __name__ == "__main__":
    unittest.main()
