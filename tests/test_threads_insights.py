import unittest

from scripts.threads_insights import published_threads, report_markdown


class ThreadsInsightsTests(unittest.TestCase):
    def test_reads_post_ids_from_publish_comment_and_ranks_topics(self):
        issues = [
            {"number": 2, "title": "[Threads 草稿｜tools] 2026-12-09 學生軟體優惠與 AI 算力",
             "comments": [{"body": "已透過 Threads API 發布完成，貼文 ID：`18098835239168707, 17916696546590501`。"}]},
            {"number": 1, "title": "[Threads 草稿｜deadlines] 2026-12-07 近期截止提醒",
             "comments": [{"body": "看起來可以"}, {"body": "貼文 ID：`17973328019962960`。"}]},
            {"number": 3, "title": "[Threads 草稿｜grad] 2026-12-16 尚未發布", "comments": []},
        ]
        rows = published_threads(issues)
        self.assertEqual([row["topic"] for row in rows], ["deadlines", "tools"])
        self.assertEqual(rows[1]["post_ids"], ["18098835239168707", "17916696546590501"])
        rows[0]["metrics"] = [{"views": 858, "likes": 18, "replies": 10, "reposts": 2, "shares": 5}]
        rows[1]["metrics"] = [{"views": 12047, "likes": 109, "shares": 90, "reposts": 18}, {"views": 2481}]
        text = report_markdown(rows)
        self.assertIn("| 2026-12-09 | tools | 12047 | 109 | 0 | 108 | 2481 |", text)
        self.assertLess(text.index("| tools | 1 | 12047 |"), text.index("| deadlines | 1 | 858 |"))


if __name__ == "__main__":
    unittest.main()
