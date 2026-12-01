"""離線測試英／中截止日與受理期間規則擴充，及四軌全網探索查詢庫（32 筆）。"""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.extract_candidates import (
    _time_facts,
    extract_from_in_memory_blocks,
    parse_date_range_from_text,
    parse_roc_or_iso_date_from_text,
)
from scripts.semantic_facts import labelled_date_clause


def _synthetic_source(source_id="SYNTH-en-grant", title="SYNTH International Student Travel Grant"):
    return {
        "id": source_id,
        "title": title,
        "url": "https://example.test/synth-grant",
        "evidence_mode": "short_excerpt",
        "category": "scholarship",
        "resource_kind": "travel_grant",
        "scope": "nationwide",
    }


def _blank_candidate(source):
    return {
        "candidate_id": f"{source['id']}-cand",
        "title": source["title"],
        "category": "overseas_research",
        "resource_kind": source["resource_kind"],
        "source_metadata": {"source_id": source["id"], "url": source["url"]},
        "schedule": {
            "application_start": {"kind": "unknown", "value": None, "timezone": "Asia/Taipei"},
            "steps": [],
        },
        "field_evidence": [],
    }


class EnglishDateParsingTests(unittest.TestCase):
    def test_english_single_dates_spaced_compact_abbreviations_and_ordinals(self):
        cases = {
            "March 15, 2027": ("date", "2027-03-15"),
            "March15,2027": ("date", "2027-03-15"),
            "Mar. 15th, 2027": ("date", "2027-03-15"),
            "Sept. 3rd, 2027": ("date", "2027-09-03"),
            "Sept 2nd 2027": ("date", "2027-09-02"),
            "15 March 2027": ("date", "2027-03-15"),
            "15Mar2027": ("date", "2027-03-15"),
            "1st January, 2027": ("date", "2027-01-01"),
            "Dec. 21st, 2026": ("date", "2026-12-21"),
            "ApplybyMarch15,2027": ("date", "2027-03-15"),
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(parse_roc_or_iso_date_from_text(raw), expected)

    def test_invalid_or_yearless_english_dates_are_rejected(self):
        for raw in (
            "February 30, 2027",
            "Feb 29, 2027",
            "April 31, 2027",
            "March 15",
            "15 Mar",
            "grammar 15, 2027",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(parse_roc_or_iso_date_from_text(raw), ("unknown", None))

    def test_english_date_ranges_across_formats_and_invalid_order_rejected(self):
        cases = {
            "January 1 to March 31, 2027": ("2027-01-01", "2027-03-31"),
            "January1toMarch31,2027": ("2027-01-01", "2027-03-31"),
            "Jan 15, 2027 - Feb 28, 2027": ("2027-01-15", "2027-02-28"),
            "Dec 20, 2026 through Jan 10, 2027": ("2026-12-20", "2027-01-10"),
            "March 1 - 31, 2027": ("2027-03-01", "2027-03-31"),
            "15 Jan to 28 Feb 2027": ("2027-01-15", "2027-02-28"),
            "15Janto28Feb2027": ("2027-01-15", "2027-02-28"),
            "1 - 31 March 2027": ("2027-03-01", "2027-03-31"),
            "2027-01-01 to 2027-03-31": ("2027-01-01", "2027-03-31"),
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(parse_date_range_from_text(raw), expected)

        for invalid in (
            "March 15 - 1, 2027",
            "April 10, 2027 to March 1, 2027",
            "Feb 1 to Feb 30, 2027",
            "January 1 to March 31",
        ):
            with self.subTest(invalid=invalid):
                self.assertEqual(parse_date_range_from_text(invalid), (None, None))


class LabelledDateClauseTests(unittest.TestCase):
    def test_chinese_extended_and_english_labels_spaced_and_compact(self):
        zh_cases = [
            "收件期限：115年3月15日",
            "受理期限為2027-03-15",
            "報名截止：2027年3月15日",
            "收件截止日期：115/03/15",
            "受理截止：2027-04-01",
        ]
        for clause in zh_cases:
            with self.subTest(clause=clause):
                self.assertIsNotNone(labelled_date_clause(clause))

        en_cases = {
            "Application deadline: March 15, 2027": "March 15, 2027",
            "Applicationdeadline:March15,2027": "March15,2027",
            "Submission deadline is 15 March 2027": "15 March 2027",
            "Submissiondeadlineis15March2027": "15March2027",
            "Nomination deadline: 2027-03-15": "2027-03-15",
            "Applications close on Mar. 15th, 2027": "Mar. 15th, 2027",
            "ApplicationscloseonMar.15th,2027": "Mar.15th,2027",
            "Apply by 15Mar2027": "15Mar2027",
            "Due date: 2027/03/15": "2027/03/15",
            "Closing date is March 15, 2027": "March 15, 2027",
            "Submission window: Jan 1 to Mar 31, 2027": "Jan 1 to Mar 31, 2027",
            "Submissionwindow:Jan1toMar31,2027": "Jan1toMar31,2027",
            "Applications open from March 1 - 31, 2027": "March 1 - 31, 2027",
            "Openuntil15May2027": "15May2027",
        }
        for clause, expected in en_cases.items():
            with self.subTest(clause=clause):
                self.assertEqual(labelled_date_clause(clause), expected)

    def test_missing_year_is_never_extracted_or_fabricated(self):
        for clause in (
            "Application deadline: March 15",
            "Applicationdeadline:March15",
            "Closing date: 15 Mar",
            "Submission window: Jan 1 to Mar 31",
            "Open until May 1st. Published on 2027-01-01.",
            "收件期限：3月15日",
        ):
            with self.subTest(clause=clause):
                self.assertIsNone(labelled_date_clause(clause))


class TimeFactsIntegrationTests(unittest.TestCase):
    def test_time_facts_extracts_english_travel_grant_deadline_and_window(self):
        src = _synthetic_source("SYNTH-conf-travel", "SYNTH Top Conference Student Travel Grant 2027")
        cand = _blank_candidate(src)
        blocks = [
            {"locator": "body 1", "text": "Open to PhD students and applicants presenting at the conference."},
            {"locator": "body 2", "text": "Submission window: Jan 1 to Mar 31, 2027."},
        ]
        _time_facts(cand, blocks, src["id"], "a" * 64, "short_excerpt")
        self.assertEqual(cand["schedule"]["application_start"]["value"], "2027-01-01")
        student_steps = [s for s in cand["schedule"]["steps"] if s["actor"] == "student"]
        self.assertEqual(len(student_steps), 1)
        self.assertEqual(student_steps[0]["deadline"]["value"], "2027-03-31")

        cand2 = _blank_candidate(src)
        blocks2 = [
            {"locator": "body 1", "text": "Fellows and candidates apply by 15 Mar 2027."},
        ]
        _time_facts(cand2, blocks2, src["id"], "a" * 64, "short_excerpt")
        self.assertEqual(cand2["schedule"]["steps"][0]["actor"], "student")
        self.assertEqual(cand2["schedule"]["steps"][0]["deadline"]["value"], "2027-03-15")

    def test_end_to_end_english_grant_extraction(self):
        src = _synthetic_source()
        blocks = [
            {"locator": "body 1", "text": "SYNTH International Student Travel Grant for PhD students."},
            {"locator": "body 2", "text": "Eligibility: doctoral students enrolled full-time."},
            {"locator": "body 3", "text": "Application deadline: March 15, 2027."},
        ]
        cands = extract_from_in_memory_blocks(
            src, blocks, "a" * 64, "2026-12-01T00:00:00+00:00", as_of="2026-12-01", extraction_strategy="rules_only"
        )
        self.assertEqual(len(cands), 1)
        steps = cands[0]["schedule"]["steps"]
        self.assertTrue(any(s["actor"] == "student" and s["deadline"]["value"] == "2027-03-15" for s in steps))

    def test_event_noun_registration_deadline_is_not_treated_as_scholarship_deadline(self):
        src = _synthetic_source("SYNTH-zh-event", "SYNTH 合成獎學金")
        for text in (
            "說明會報名截止：2027年3月15日",
            "工作坊報名期間：2027年3月1日至3月15日",
            "獎學金說明會報名時間：115年4月1日",
            "研習講座報名截止：2027-03-20",
        ):
            with self.subTest(text=text):
                cand = _blank_candidate(src)
                _time_facts(cand, [{"locator": "body 1", "text": text}], src["id"], "a" * 64, "short_excerpt")
                self.assertEqual(cand["schedule"]["steps"], [])

        # Mixed paragraph: scholarship deadline must survive while briefing registration is ignored.
        cand_mixed = _blank_candidate(src)
        mixed_text = "本獎學金申請期限：2027年4月30日；說明會報名截止：2027年3月15日。"
        _time_facts(cand_mixed, [{"locator": "body 1", "text": mixed_text}], src["id"], "a" * 64, "short_excerpt")
        self.assertEqual([s["deadline"]["value"] for s in cand_mixed["schedule"]["steps"]], ["2027-04-30"])


class DiscoveryQueriesSeedExpansionTests(unittest.TestCase):
    def test_discovery_queries_expanded_to_32_balanced_across_four_tracks(self):
        doc = json.loads((ROOT / "data/discovery-queries.json").read_text(encoding="utf-8"))
        queries = doc["queries"]
        self.assertEqual(len(queries), 32)
        ids = [q["id"] for q in queries]
        self.assertEqual(len(ids), len(set(ids)))

        expected_tracks = ("tw_scholarships", "k12", "ai_academic", "overseas")
        self.assertEqual(tuple(doc["tracks"].keys()), expected_tracks)
        counts = {t: 0 for t in expected_tracks}
        required_fields = {"id", "track", "category", "query", "locale", "provider_hint", "max_results", "time_range"}

        for q in queries:
            self.assertEqual(set(q.keys()), required_fields)
            self.assertIn(q["track"], expected_tracks)
            counts[q["track"]] += 1
            self.assertIn(q["category"], ("living", "scholarship", "ai"))
            self.assertIn(q["locale"], ("tw", "global"))
            self.assertIn(q["provider_hint"], ("tavily", "serpapi"))
            self.assertEqual(q["max_results"], 8)
            self.assertEqual(q["time_range"], "year")
            self.assertTrue(q["query"].strip())

        self.assertEqual(counts, {t: 8 for t in expected_tracks})
        self.assertEqual(set(ids[:8]), {f"Q-TW-{i:02d}" for i in range(1, 9)})
        self.assertEqual(set(ids[8:16]), {f"Q-K12-{i:02d}" for i in range(1, 9)})
        self.assertEqual(set(ids[16:24]), {f"Q-AI-{i:02d}" for i in range(1, 9)})
        self.assertEqual(set(ids[24:32]), {f"Q-OV-{i:02d}" for i in range(1, 9)})


if __name__ == "__main__":
    unittest.main()
