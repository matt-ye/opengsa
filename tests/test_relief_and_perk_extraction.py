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
        # 學研算力方案的標題不寫學生或教育；只在人工挑的工具／算力來源放寬。
        self.assertTrue(resource_title("學研 GPU 額度：免費額度與實驗室團隊管理 | 造序科技 ZaoSeq Technologies", "ai"))
        self.assertFalse(resource_title("學研 GPU 額度：免費額度與實驗室團隊管理", "scholarship"))
        self.assertFalse(resource_title("GPU 租用價目表", "ai"))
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

    @staticmethod
    def _api_page(title, paragraphs, kind="paragraph"):
        return ([{"locator": "SYNTH/0", "text": title, "kind": "heading"}]
                + [{"locator": f"SYNTH/{i + 1}", "text": text, "kind": kind} for i, text in enumerate(paragraphs)])

    def _api_claims(self, page):
        """(資格句, 摘要, 旗標)：O＝免金鑰／禮貌池，F＝免費層，P＝只標公開 API。摘要只在頁面被認成開放 API 時才取。"""
        from scripts.semantic_facts import discover_api_quota
        identity = (discover_identity(page, "research_tools") or {}).get("text", "")
        summary = (discover_api_quota(page) or {}).get("text", "") if identity else ""
        self.assertEqual(identity, (discover_identity(page, "ai") or {}).get("text", ""))
        self.assertIsNone(discover_identity(page, "scholarship"))
        both = identity + "|" + summary
        flags = "".join(flag for flag, words in (("O", ("免金鑰", "禮貌池", "Polite")), ("F", ("免費層",)), ("P", ("公開之研究／書目",)))
                        if any(word in both for word in words))
        return identity, summary, flags

    def test_two_anchored_page_shapes_yield_the_no_key_claim(self):
        # 合成句（非來源原文），照兩個真實文件頁的版面寫。這兩種辨識刻意只錨定這兩種版面，不推廣。
        # 版面一：整個清單項目就是「Free API access without registration」加一個括號補充。
        for text in ("Free API access without registration (shared pool for anonymous clients)",
                     "Free API access without registration.",
                     "Free API access without registering"):
            for kind in ("list_item", "paragraph"):
                page = self._api_page("Example API", ["Rate limits apply to every request.", text], kind)
                identity, summary, flags = self._api_claims(page)
                self.assertEqual("O", flags, text)
                self.assertIn("免金鑰", summary, text)
        # 前面有主詞／動詞、後面還有子句、括號補充說已停止、或頁面別處寫金鑰必要，都不算。
        for paragraphs in (["We offer free API access without registration."],
                           ["Free API access without registration for consortium members."],
                           ["Free API access without registration ended in 2022."],
                           ["Free API access without registration. Sign in with your library card first."],
                           ["Free API access without registration (until March)"],
                           ["Free API access without registration (no longer offered)"],
                           ["Free API access without registration", "An API key is required for every request."],
                           ["Free API access without registration", "Calls lacking credentials receive HTTP 403."],
                           ["Free API access without registration（僅限校內）"]):
            page = self._api_page("Example API", ["Rate limits apply to every request."] + paragraphs, "list_item")
            self.assertEqual("", self._api_claims(page)[2], paragraphs)
        # 版面二：同一段裡先有一句不提金鑰的速率（數字後置，帶「(rps)」），下一句寫用金鑰可提高到更大的數字。
        # 這是推論（金鑰只用來提高速率，所以不帶金鑰也能用），所以兩句缺一不可。
        shape = ("The Example API limits the number of requests per second (rps) to 3. "
                 "Clients can increase the rate limit to 10 rps if they register for and use an API key.")
        identity, summary, flags = self._api_claims(self._api_page("Example API", [shape]))
        self.assertEqual("O", flags)
        self.assertIn("速率限制提及 3 requests per second、10 rps（", summary)
        self.assertIn("免金鑰", summary)
        for paragraphs in (
                # 沒有不帶金鑰的基準句
                ["Clients can increase the rate limit to 10 rps if they register for and use an API key."],
                # 基準句在另一段
                ["The Example API limits the number of requests per second (rps) to 3.",
                 "Clients can increase the rate limit to 10 rps if they register for and use an API key."],
                # 基準句自己就提到金鑰／帳號
                ["Each account is limited to 3 requests per second. Clients can increase the rate limit to 10 rps if they register for and use an API key."],
                # 數字沒有變大、時間單位不同
                ["The Example API limits the number of requests per second (rps) to 3. Clients can increase the rate limit to 3 rps if they register for and use an API key."],
                ["The Example API limits the number of requests per second (rps) to 3. Clients can increase the rate limit to 10 requests per day if they register for and use an API key."],
                # 基準句是否定句
                ["We no longer limit requests per second to 3. Clients can increase the rate limit to 10 rps if they register for and use an API key."],
                # 提高速率那一句是否定、不是以 use an API key 結尾、或沒寫數字
                ["The Example API limits the number of requests per second (rps) to 3. Clients cannot increase the rate limit to 10 rps even if they use an API key."],
                ["The Example API limits the number of requests per second (rps) to 3. Clients can increase the rate limit to 10 rps if they use an API key from the Gold plan."],
                ["The Example API limits the number of requests per second (rps) to 3. Clients can increase the rate limit if they use an API key."],
                # 頁面別處寫匿名存取已關閉／要登入
                [shape, "Anonymous access was turned off last year."],
                [shape, "The API does not serve anonymous traffic."],
                [shape, "Requests that omit the key are turned away."],
                [shape, "Logged-in sessions get a separate quota."],
                # 區塊裡有中文就不啟用
                [shape + "（詳見文件）"]):
            self.assertEqual("", self._api_claims(self._api_page("Example API", paragraphs))[2], paragraphs)

    def test_rate_summary_lists_a_second_rate_only_from_an_api_key_clause(self):
        # 合成句（非來源原文）。數字不補、不改；第二個速率只在它自己的子句寫到 API key 時才列。
        from scripts.semantic_facts import discover_api_quota
        for text, expected in (
                ("The Example API limits the number of requests per second (rps) to 3.", "速率限制提及 3 requests per second（"),
                ("We limit requests per minute to 1.5.", "速率限制提及 1.5 requests per minute（"),
                ("Unauthenticated clients may send 100 requests per day; with an API key you may send 5,000 requests per day.",
                 "速率限制提及 100 requests per day、5,000 requests per day（"),
                # 第二個數字的子句講的是別的對象，或沒提到 API key：只列第一個。
                ("Clients are limited to 5 requests per second; registered clients get 20 requests per second.", "速率限制提及 5 requests per second（"),
                ("The default limit is 60 requests per minute; Gold accounts get 600 requests per minute.", "速率限制提及 60 requests per minute（"),
                ("Anonymous clients are limited to 10 requests per minute, and backers of the project receive 300 requests per minute.", "速率限制提及 10 requests per minute（"),
                ("You may send 2 requests per second. Organisations with a support contract may send 40 requests per second.", "速率限制提及 2 requests per second（"),
                ("Clients get 5 requests per second; an API key on the Pro plan gets 50 requests per second.", "速率限制提及 5 requests per second（"),
                ("Clients get 5 requests per second; an API key does not get 50 requests per second.", "速率限制提及 5 requests per second（"),
                # 數字後置只認「limits (the number of) requests per … to N」而且 N 後面就是結尾；否定句不算。
                ("We no longer limit requests per second to 3.", None),
                ("We restrict requests per minute to 100 during incidents only.", None),
                ("The limit on requests per second to 3 of our mirrors is shared.", None),
                ("We limit requests per second to 3 regions during testing.", None),
                ("We reduced latency per request and requests per day to the archive grew by 40 percent.", None),
                # 中文段落與改動前相同：只取第一個數字在前的速率。
                ("速率限制：limit requests per second to 3，申請 API key 後 increase the limit to 10 rps。", "速率限制提及 10 rps（")):
            summary = (discover_api_quota(blocks(text)) or {}).get("text", "")
            if expected:
                self.assertIn(expected, summary, text)
            else:
                self.assertNotIn("速率限制提及", summary, text)

    def test_open_api_additions_do_not_generalise_beyond_the_two_shapes(self):
        # 合成頁（非來源原文）。(標題, 段落, 旗標, 摘要不可出現的字樣)；旗標要完全相符：O＝免金鑰／禮貌池，F＝免費層，P＝只標公開 API。
        # 除了註明的幾頁，結果都與改動前相同。
        for title, paragraphs, expected, bad in (
            # 前兩輪認得、現在刻意不認的寫法（只剩與清單項目版面相同的兩頁仍成立）。
            ('API Documentation', ['Rate limits apply to every request.', 'Free API access without registration (shared pool for anonymous clients).'], 'O', []),
            ('API Documentation', ['Rate limits apply to every request.', 'No registration required to use the API.'], '', []),
            ('API Documentation', ['Rate limits apply to every request.', 'You can query the API without registering.'], '', []),
            ('API Documentation', ['Rate limits apply to every request.', 'Free API access for everyone.'], '', []),
            ('API Documentation', ['Rate limits apply to every request.', 'We offer free API usage to researchers and libraries.'], '', []),
            ('API Documentation', ['Rate limits apply to every request.', 'The Example API limits the number of requests per second (rps) to 3. Registering for an API key raises the rate to 10 rps.'], '', []),
            ('API Documentation', ['Rate limits apply to every request.', 'You can increase the rate limit to 10 requests per second if you obtain and use an API key.'], '', []),
            ('API Documentation', ['Rate limits apply to every request.', 'A higher rate limit is available when you use an API key.'], '', []),
            ('API Documentation', ['Rate limits apply to every request.', 'Using an API key increases your limit to 600 requests per minute.'], '', []),
            ('API Documentation', ['Free API access without registration.', 'Anonymous clients share a common pool of 5 requests per second.', 'See the API reference for request parameters and response schemas.'], 'O', []),
            ('API Documentation', ['No registration is needed to query the REST API.', 'Requests are limited to 5 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['The API limits the number of requests per second (rps) to 3. Using an API key increases the limit to 10 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['You can call the API without registering.', 'If you register for an API key, your rate limit is raised to 10 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['We provide free API access to the scholarly community.', 'Usage is limited to 100 requests per minute.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['By default, clients are limited to 3 requests per second. With an API key you get a higher rate limit of 10 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Free API usage is available to all users, limited to 1,000 requests per day.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['To get a higher rate limit, include an API key with your requests.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Registering for an API key raises your limit from 1 to 10 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['All endpoints of the API can be used without registration.', 'Please keep your usage below 60 requests per minute.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['No registration required to use the API, but registered users get 50 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Anonymous access is limited to requests per minute to 30.', 'When you use an API key, a higher limit of 120 requests per minute applies.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Our service offers free API use for non-commercial projects.', 'The rate limit is 2 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
            # 不可宣稱的頁：被免註冊的不是 API、過去式／條件句、方案與會員、付費金鑰、非速率的數字。
            ('API Documentation', ['Rate limits apply to every request.', 'Free API access is no longer available without registration.'], '', []),
            ('API Documentation', ['Rate limits apply to every request.', 'You cannot use the API without registration.'], '', []),
            ('API Documentation', ['Rate limits apply to every request.', 'A paid API key raises the limit to 100 requests per second.'], '', []),
            ('API Documentation', ['Rate limits apply to every request.', 'Upgrade to a paid plan to increase your rate limit.'], '', []),
            ('API Documentation', ['Rate limits apply to every request.', 'API key required; premium keys get higher limits.'], '', []),
            ('API Documentation', ['Rate limits apply to every request.', 'An API key is required for all requests. Using an API key from a verified account increases the rate to 10 rps.'], '', []),
            ('API Documentation', ['Rate limits apply to every request.', 'You can increase the rate limit by using an API key from a paid plan.'], '', []),
            ('API Documentation', ['The API reference can be read without registration.', 'An API key is required for every request.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['The full data dump can be downloaded without registration, while the API requires a key.', 'Keys are rate limited to 10 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['You can subscribe to API status updates without registering.', 'To call the API you must create an account and generate a token.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Until 2023 the API could be used without registration.', 'An API key is now mandatory for all endpoints.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['You can no longer use the API without registration.', 'Sign up to obtain your credentials.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['The API is not accessible without registration.', 'Rate limits are documented below.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Using an API key from the Pro plan increases your limit to 100 requests per second.', 'The Starter plan is limited to 10 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Every request must be authenticated with your API key.', 'Using an API key with a verified email address increases the rate limit to 10 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Contact us to increase your rate limit.', 'An API key is issued after your application is approved.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['An enterprise API key increases the limit to 1,000 requests per minute.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['You can increase the rate limit by upgrading your plan.', 'Requests are limited to 60 requests per hour on the basic plan.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Authentication is required for all endpoints.', 'You can raise your rate limit by requesting an API key with elevated access.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Free accounts are limited to 10 requests per minute; paid plans get 600 requests per minute.', 'The free tier includes API access for personal projects.', 'See the API reference for request parameters and response schemas.'], 'F', ['600 requests per minute']),
            ('API Documentation', ['Last year we grew requests per day to 5 million across the platform.', 'The public API has a rate limit.', 'See the API reference for request parameters and response schemas.'], 'P', ['5 requests per day']),
            ('API Documentation', ['We have reduced requests per day to 2019 levels after the migration.', 'Rate limits apply to the REST API.', 'See the API reference for request parameters and response schemas.'], '', ['2019 requests per day']),
            ('API Documentation', ['Free API access is included with every paid subscription.', 'Subscribers can send 100 requests per minute.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Free API access ended on 1 March 2024.', 'All API calls are now billed per request.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['The search widget works without registration, but the API is restricted to institutional members.', 'Members receive an API key by email.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['The dashboard charts requests per minute to 2 decimal places.', 'Rate limits depend on your plan.', 'See the API reference for request parameters and response schemas.'], '', ['2 requests per minute']),
            ('API Documentation', ['Requests without registration are rejected by the API.', 'Rate limits are listed in the API reference.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Registration is free. If you use an API key from a commercial license, your rate limit is higher.', 'Academic users must request an API key by email.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['You can get a higher rate limit if you buy an API key.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Unregistered use of the API is not permitted.', 'With an API key you can make 5 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Each API key is limited to 100 requests per day. Higher limits are available with an API key on the Business tier.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['To use the API, sign up for a free account and create an API key.', 'Using an API key with billing enabled increases the limit to 1,000 requests per minute.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['本服務提供 Free API access without registration，詳見 API 文件。', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['You can use the API explorer without registration.', 'Production requests require an access token.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['No registration is required to use the API playground.', 'Live calls are available to registered users only.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['No registration is needed to access the API documentation.', 'Create an account to receive your client credentials.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Developers previously could call the API without registration.', 'Since January all calls need a token.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['We will soon let you query the API without registration.', 'For now, sign in to the developer portal first.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Only partners can access the API without registration.', 'Everyone else signs in with an institutional account.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Bots that call the API without registration are banned.', 'Rate limits are listed in the API reference.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['The sandbox API can be used without registration.', 'Production access is granted after review.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Free API access without registration ended in 2022.', 'Rate limits are listed in the API reference.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Some endpoints let you query the API without registration; most others require a key.', 'Rate limits apply.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Anyone can use the API without registration during the beta period.', 'After launch an account will be needed.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Please do not use the API without registering your application.', 'Rate limits apply to all clients.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Using an API key does not increase the rate limit.', 'Rate limits are the same for all clients of the REST API.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['With an API key from your institution, you get a higher rate limit of 50 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['When you use an API key issued to sponsors, a higher limit applies.', 'Rate limits are listed below.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Requests without an API key are rejected.', 'To get a higher rate limit, include an API key with your requests.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['All calls need a token.', 'If you use an API key and a token together, your rate limit is raised to 20 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Get your API key before making requests.', 'Using an API key increases the limit after your account is reviewed.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Using an API key increases your limit to 100 requests per minute.', 'Requests without credentials get HTTP 401.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['If you use an API key, your rate limit is higher.', 'All API keys are linked to a credit card on file.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Log in to the console and generate an API key to use the API.', 'Using an API key increases the limit to 50 requests per second on request.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Registering for an API key raises your limit to 10 requests per second.', 'Pricing starts at $20 per month for every key.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Load tests increased requests per second to 10,000 and the service stayed up.', 'The public API has a rate limit.', 'See the API reference for request parameters and response schemas.'], 'P', ['10,000 requests per second']),
            ('API Documentation', ['Traffic increased from 2 million requests per day to 3 after the outage.', 'Rate limits apply to the REST API.', 'See the API reference for request parameters and response schemas.'], '', ['3 requests per day']),
            ('API Documentation', ['The team limited requests per hour to 3 regions during testing.', 'Rate limits apply to the REST API.', 'See the API reference for request parameters and response schemas.'], '', ['3 requests per hour']),
            ('API Documentation', ['The cluster raised requests per second to 3-5k during the sale.', 'Rate limits apply to the REST API.', 'See the API reference for request parameters and response schemas.'], '', ['3 requests per second']),
            ('API Documentation', ['The free plan allows 60 requests per hour, and the Pro plan allows 5,000 requests per hour.', 'API access is included in the free plan.', 'See the API reference for request parameters and response schemas.'], 'F', ['5,000 requests per hour']),
            ('API Documentation', ['Anonymous users get 10 requests per minute. Enterprise customers get 10,000 requests per minute.', 'Rate limits apply to the REST API.', 'See the API reference for request parameters and response schemas.'], '', ['10,000 requests per minute']),
            ('API Documentation', ['Rate limits: 100 requests per day on Basic, 10,000 requests per day on Premium.', 'See the API reference for request parameters and response schemas.'], '', ['10,000 requests per day']),
            ('API Documentation', ['Free API access is a benefit of institutional membership.', 'Members can send 50 requests per minute.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Free API access for 14 days, then $49 per month.', 'Rate limits apply.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Free API access comes with every Pro account.', 'Rate limits apply.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Include an API key with every request.', 'A higher limit applies when you use an API key.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['You can use the API without registering a payment method.', 'Rate limits apply.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Get free API access by joining the waitlist.', 'Rate limits apply.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['Free API access for students only.', 'Rate limits apply.', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['本 API 免註冊即可使用，不需要 API key。', 'rate limit 為每秒 3 次 requests。', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['註冊並使用 API key 可將 rate limit 提高到每秒 10 次（10 requests per second）。', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['免費 API access：一般使用者每日可發送 1,000 次 requests，無需 registration。', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['使用 API 無需註冊（no registration），但超過 rate limit 會被暫時封鎖。', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['申請人可免費使用 API，rate limit 依方案而定，需先註冊取得 API key。', 'See the API reference for request parameters and response schemas.'], '', []),
            ('API Documentation', ['未註冊使用者的 requests per second 上限為 3，註冊取得 API key 後提高為 10。', 'See the API reference for request parameters and response schemas.'], '', []),
            # 第三輪審查的對抗頁：主詞是特定對象、句子還有後續、匿名存取已關閉、別的對象的速率、否定句的數字。
            ('Text Mining API', ['Researchers at member institutions can use the API without registration.', 'See the API documentation for endpoints.'], '', []),
            ('Developer guide', ['Sponsors may call the API without registering.', 'Everyone else waits for an invitation. See the API reference.'], '', []),
            ('Developer guide', ['You can query the status API without registration.', 'Data endpoints are reserved for signed-in users. See the API reference for details.'], '', []),
            ('Changelog', ['Gone are the days of free API access without registration.', 'Since March every developer signs in with an institutional login before calling the REST API.'], '', []),
            ('Getting started', ['No registration is needed to use the API.', 'Pass the credentials issued by your library in the Authorization header. See the API docs.'], '', []),
            ('Partner integration', ['Authenticated partners can access the API without registration.', 'API documentation is shared during onboarding.'], '', []),
            ('Search API', ['From campus IP ranges you can use the search API without registration.', 'Off-campus access is tied to your institutional login. API reference below.'], '', []),
            ('Docs', ['Our API documentation can be read without registration.', 'Calling the API is a different matter: a personal access token goes in the header.'], '', []),
            ('Docs', ['You can call the API without registration from the interactive console on this page.', 'Production traffic goes through your personal token. See the API reference.'], '', []),
            ('Docs', ['Using the API without registration', 'Anonymous use was switched off in January; see the API reference.'], '', []),
            ('Pricing', ['Free API access for registered charities and non-profit newsrooms.', 'Quotas are described in the API docs.'], '', []),
            ('Pricing', ['Free API access requires a university email address.', 'See the API documentation for rate limits.'], '', []),
            ('Pricing', ['Enjoy free API access for the first 30 days.', 'Afterwards the card on file is used. See the API reference.'], '', []),
            ('Status', ['Free API access has been paused while we rebuild the indexing cluster.', 'The API reference remains online.'], '', []),
            ('Support us', ['Free API access is a thank-you for our Patreon backers.', 'See the API reference for rate limits.'], '', []),
            ('Access', ['Request free API access through the form below and we will review your project.', 'API documentation is sent after review.'], '', []),
            ('Hack weekend', ['Free API access for hackathon teams during the event weekend.', 'See the API docs.'], '', []),
            ('Roadmap', ['Free API access is on our roadmap.', 'For now each integration is quoted individually. See the API reference.'], '', []),
            ('Rate limits', ['To increase your rate limit, log in and request an API key; anonymous access was turned off last year.', 'See the API reference.'], '', []),
            ('Rate limits', ['The API does not serve anonymous traffic.', 'Registering for an API key with a confirmed email address raises your limit from 20 to 120 requests per minute.'], '', []),
            ('Terms of use', ['By using an API key you agree to keep your traffic no higher than 5 requests per second.', 'Your API key identifies your application in our logs. See the API reference.'], '', []),
            ('Incident report', ['We saw higher error rates when using an API key created before 1 March.', 'Please rotate old credentials. See the API reference.'], '', []),
            ('Rate limits', ['Requests that omit the key are turned away.', 'Using an API key from the developer console raises the limit to 50 requests per second.'], '', []),
            ('Rate limits', ['Higher rate limits come with an API key from our supporter programme.', 'Calls lacking credentials receive HTTP 403. API reference below.'], '', []),
            ('Rate limits', ['Logged-in sessions get a higher rate limit than requests made with an API key.', 'Both are tied to your portal profile. See the API reference.'], '', []),
            ('Rate limits', ['No API key is required for search.', 'The default limit is 60 requests per minute; Gold accounts get 600 requests per minute.'], 'O', ['600']),
            ('Rate limits', ['Most endpoints work without authentication.', 'Anonymous clients are limited to 10 requests per minute, and backers of the project receive 300 requests per minute.'], 'O', ['300']),
            ('Rate limits', ['No key required.', 'You may send 2 requests per second. Organisations with a support contract may send 40 requests per second.'], 'O', ['40']),
            ('Changelog', ['No key required.', 'We no longer limit requests per second to 3.'], 'O', ['3 requests']),
            ('Rate limits', ['No key required for read endpoints.', 'Rate limits: we restrict requests per minute to 100 during incidents only, with 429 responses beyond that.'], 'O', ['100']),
            ('Docs', ['No registration is required to use the API; just sign in with your ORCID iD.', 'See the API reference.'], '', []),
            ('Docs', ['Developers can call the API without registration.', 'An account is needed for anything beyond the three demo queries. API docs below.'], '', []),
            ('Rate limits', ['Higher limits are available by requesting an API key for commercial projects.', 'See the API reference.'], '', []),
            ('Rate limits', ['If you include an API key from a donation tier, your limit increases to 20 requests per second.', 'API reference below.'], '', []),
            ('Access', ['You can use the API without registration.', 'This applies to consortium libraries; all other callers are turned down. API reference below.'], '', []),
            ('Rate limits', ['No key required.', 'The limit on requests per second to 3 of our mirrors is shared. Rate limits may change.'], 'O', ['3 requests']),
            # 原本就成立的宣稱不受影響；改寫後不再認的合理寫法也列在這裡（旗標為空）。
            ('Docs', ['You can use the API without registration.', 'Rate limits apply; see the API reference.'], '', []),
            ('Docs', ['The search API can be queried without registering.', 'We limit requests per second to 5 for anonymous clients. See the API reference.'], '', []),
            ('Docs', ['No registration is needed to use our REST API.'], '', []),
            ('Docs', ['Free API access without registration.', 'Signed-up users get a dashboard with usage charts. See the API reference.'], 'O', []),
            ('Rate limits', ['Including an API key increases the limit to 10 requests per second.', 'Anonymous calls are limited to 3 requests per second.'], '', []),
            ('Rate limits', ['We limit requests per second (rps) to 3 by default.', 'If you request an API key, the rate increases to 10 rps.'], '', []),
            ('Docs', ['We offer free API access to everyone.', 'Quotas are described in the API docs.'], '', []),
            ('Docs', ['Free API usage is capped at 1,000 calls per day.', 'See the API reference.'], '', []),
            ('Docs', ['No API key is required.', 'Limits: 5 requests per second.'], 'O', []),
            ('Pricing', ['Our free tier gives developers 500 API calls per day.', 'Paid plans get 600 requests per minute.'], 'F', []),
            ('Docs', ['Add your email to requests to join the polite pool.', 'Polite pool users get 10 requests per second, while the common pool is held to 1 request per second.'], 'O', []),
            ('Docs', ['Endpoints are available without authentication.', 'Unauthenticated clients may send 100 requests per day; with an API key you may send 5,000 requests per day.'], 'O', []),
            ('Docs', ['Anyone may access this API without registration, and bulk dumps are published monthly.', 'API documentation is on GitHub.'], '', []),
            ('Rate limits', ['Using an API key raises your limit to 10 requests per second.', 'Keyless clients share 1 request per second.'], '', []),
            ('Docs', ['Our public API exposes bibliographic metadata.'], 'P', []),
            ('Rate limits', ['No key required.', 'Limits apply per IP: we restrict requests per second to 5, per minute to 100.'], 'O', []),
            ('API Documentation', ['Access to the API is free and no registration is needed.', 'Each IP address is limited to 10 requests per second.', 'See the API reference for request parameters and response schemas.'], '', []),
        ):
            identity, summary, flags = self._api_claims(self._api_page(title, paragraphs))
            self.assertEqual(expected, flags, paragraphs)
            for text in bad:
                self.assertNotIn(text, summary, paragraphs)

    def test_chinese_pages_get_no_claim_from_the_anchored_shapes(self):
        # 合成頁（非來源原文）。區塊裡有中文時三種新寫法都不啟用，結果與改動前相同。
        no_key = "公開開放之研究／書目 API（基本查詢免金鑰或採禮貌池，免限學生身分）；實際速率、授權與註冊條件請核對來源"
        for title, paragraphs, identity, summary in (
                ("開發者文件", ["本 API 可免註冊使用（use the API without registration），詳見 API reference。"], "", ""),
                ("開發者文件", ["提供 Free API access，無須申請。", "API documentation 請見下方。"], "", ""),
                ("開發者文件", ["Free API access without registration（免註冊）", "API documentation 請見下方。"], "", ""),
                ("速率限制", ["使用 API key 可提高速率：Using an API key increases the limit to 10 requests per second，詳見 API reference。"], "", ""),
                ("方案說明", ["免費 API access：每日 100 次請求，rate limit 詳見文件。"], "", ""),
                ("青年 AI 工具補助計畫", ["補助 free API usage 費用，每月上限 500 元，需檢附 API calls 明細。", "設籍本市之青年得提出申請。"], "", ""),
                # 免金鑰來自原本就認得的「No API key is required」；速率只取原本就會取的那一個。
                ("速率限制", ["No API key is required 即可查詢。", "速率限制：limit requests per second to 3，申請 API key 後 increase the limit to 10 rps。"],
                 no_key, "速率限制提及 10 rps（詳見來源原文與各端點條件）；免金鑰即可進行基本公開查詢（詳見來源）"),
                ("速率限制", ["申請金鑰後可提高速率。Using an API key increases the limit to 10 requests per second.", "詳見 API reference。"], "", "")):
            got = self._api_claims(self._api_page(title, paragraphs))
            self.assertEqual((identity, summary), got[:2], paragraphs)

    def test_anchored_shapes_yield_to_restricting_notes_key_refusals_and_chinese_pages(self):
        # 合成頁（非來源原文）。清單項目或速率句本身符合兩種版面，但括號補充在限縮範圍、頁面別處寫沒帶金鑰會被拒、
        # 要先加卡付款，或頁面上有中文（可能用中文寫金鑰必要）時，都不得宣稱免金鑰。
        item = ("list_item", "Free API access without registration")
        rates = "The API allows 3 requests per second. You can increase the rate limit to 10 requests per second if you use an API key."
        ref = "See the API reference for request parameters and rate limits."
        refused = "Since 1 March, requests that do not include an API key are rejected."
        for title, paragraphs in (
                ("API Documentation", [("list_item", item[1] + " (sandbox data only)"), "Production endpoints expect the X-Api-Key header.", ref]),
                ("API Documentation", [("list_item", item[1] + " (sandbox data only)"), ref]),
                ("API Documentation", [item, "Production endpoints expect the X-Api-Key header.", ref]),
                ("API Documentation", [("list_item", item[1] + " (closed to new integrations)"), ref]),
                ("API Documentation", [("list_item", "Free API access without registering (launching in Q2)"), ref]),
                ("API Documentation", [item, refused, ref]),
                ("API Documentation", [rates, refused, ref]),
                ("API Documentation", ["The free tier is limited to 5 requests per second. You can increase the rate limit to 50 requests per second "
                                       "if you add a card and use an API key.", "Open the dashboard to copy the key created with your workspace.", ref]),
                ("開放 API 說明", ["開放 API 說明", item, "以上為官方英文原文；實際上本校帳號須先向圖書館申請金鑰。", "請參考 API reference 與 rate limits 說明。"]),
                ("開放 API 說明", ["官方英文說明如下：", rates, "請注意：本服務自今年起一律須先申請金鑰才能呼叫。", "請參考 API reference。"])):
            page = [{"locator": "SYNTH/0", "text": title, "kind": "heading"}]
            for i, p in enumerate(paragraphs):
                kind, text = p if isinstance(p, tuple) else ("paragraph", p)
                page.append({"locator": f"SYNTH/{i + 1}", "text": text, "kind": kind})
            identity, summary, flags = self._api_claims(page)
            self.assertNotIn("O", flags, paragraphs)
            self.assertNotIn("免金鑰", identity + summary, paragraphs)
        # 兩種版面本身（頁面全英文、沒有上述字樣）仍成立。
        for paragraphs in ([item, ref], [rates, ref]):
            page = [{"locator": "SYNTH/0", "text": "API Documentation", "kind": "heading"}]
            for i, p in enumerate(paragraphs):
                kind, text = p if isinstance(p, tuple) else ("paragraph", p)
                page.append({"locator": f"SYNTH/{i + 1}", "text": text, "kind": kind})
            self.assertEqual("O", self._api_claims(page)[2], paragraphs)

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
