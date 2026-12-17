import unittest

from scripts.langfuse_model_eval import (
    ELIGIBLE_POLICIES,
    load_providers,
    parse_json_output,
    score_output,
)


class LangfuseModelEvalTest(unittest.TestCase):
    def test_only_confirmed_free_providers_are_eligible(self):
        providers = load_providers()
        self.assertEqual(set(providers), {"groq", "openrouter"})
        for cfg in providers.values():
            self.assertIn(cfg["inference_policy"], ELIGIBLE_POLICIES)

    def test_parse_json_output_with_code_fence(self):
        parsed = parse_json_output('```json\n{"amount_min": 40000}\n```')
        self.assertEqual(parsed, {"amount_min": 40000})

    def test_score_output_exact_fields(self):
        expected = {"amount_min": 525000, "amount_max": 900000,
                    "college_deadline": "2026-01-30"}
        score, detail = score_output(
            expected,
            {"amount_min": 525000, "amount_max": 900000,
             "college_deadline": "2026-01-31"})
        self.assertAlmostEqual(score, 2 / 3)
        self.assertEqual(detail, {"amount_min": True, "amount_max": True,
                                  "college_deadline": False})

    def test_score_output_unparseable_is_zero(self):
        score, _ = score_output({"amount_min": 1}, None)
        self.assertEqual(score, 0.0)


if __name__ == "__main__":
    unittest.main()
