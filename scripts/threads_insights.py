#!/usr/bin/env python3
"""把已發布的 Threads 串文成效整理成一張表，用來決定主題輪播。只讀不寫，不發文。

用法（輸出預設印在終端機，不寫進 repo）：
  gh issue list --label threads-published --state all --limit 100 \\
    --json number,title,comments > work/threads-published.json
  python scripts/threads_insights.py --issues work/threads-published.json

權杖讀 OPENGSA_THREADS_ACCESS_TOKEN，沒有就讀 THREADS_ACCESS_TOKEN；需要洞察權限
（`threads_digest.py --verify-auth` 的 insights_access 為 true）。
"""
import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.threads_digest import (  # noqa: E402
    DEFAULT_TIMEOUT_SECONDS,
    THREADS_GRAPH_BASE,
    _default_urlopen,
    _redact_secret,
)

METRICS = ("views", "likes", "replies", "reposts", "quotes", "shares")
TITLE_RE = re.compile(r"\[Threads 草稿｜(?P<topic>[^\]]+)\]\s*(?P<date>\d{4}-\d{2}-\d{2})?")
POST_IDS_RE = re.compile(r"貼文 ID：`([0-9,\s]+)`")


def published_threads(issues):
    """從草稿 Issue 的發布留言取出每一串的主題、日期與貼文 ID（依串文順序）。"""
    rows = []
    for issue in issues:
        title = TITLE_RE.search(issue.get("title") or "")
        ids = []
        for comment in issue.get("comments") or []:
            found = POST_IDS_RE.search(comment.get("body") or "")
            if found:
                ids = re.findall(r"\d{10,}", found.group(1))
        if title and ids:
            rows.append({"issue": issue.get("number"), "topic": title.group("topic"),
                         "date": title.group("date") or "", "post_ids": ids})
    return sorted(rows, key=lambda row: (row["date"], row["issue"] or 0))


def fetch_metrics(post_id, token, transport=_default_urlopen):
    url = f"{THREADS_GRAPH_BASE}/{post_id}/insights?" + urllib.parse.urlencode(
        {"metric": ",".join(METRICS), "access_token": token})
    req = urllib.request.Request(url, headers={"User-Agent": "OpenGSA-Threads/0.1"}, method="GET")
    try:
        with transport(req, timeout=DEFAULT_TIMEOUT_SECONDS) as resp:
            data = json.loads(resp.read().decode("utf-8")).get("data") or []
    except Exception as err:
        raise RuntimeError(_redact_secret(f"insights {post_id}: {err}", token)) from None
    out = {}
    for metric in data:
        values = metric.get("values") or [metric.get("total_value") or {}]
        out[metric.get("name")] = int(values[0].get("value") or 0)
    return out


def report_markdown(rows):
    """每串一列：主文的數字，加上整串觀看；最後依主題平均主文觀看排序。"""
    lines = ["| 日期 | 主題 | 主文觀看 | 讚 | 回覆 | 轉發＋分享 | 後續則觀看 |", "|---|---|---|---|---|---|---|"]
    by_topic = {}
    for row in rows:
        first, rest = row["metrics"][0], row["metrics"][1:]
        spread = first.get("reposts", 0) + first.get("quotes", 0) + first.get("shares", 0)
        lines.append(f"| {row['date']} | {row['topic']} | {first.get('views', 0)} | {first.get('likes', 0)} "
                     f"| {first.get('replies', 0)} | {spread} | {'／'.join(str(m.get('views', 0)) for m in rest) or '—'} |")
        by_topic.setdefault(row["topic"], []).append(first.get("views", 0))
    lines += ["", "| 主題 | 則數 | 主文平均觀看 |", "|---|---|---|"]
    for topic, views in sorted(by_topic.items(), key=lambda kv: -sum(kv[1]) / len(kv[1])):
        lines.append(f"| {topic} | {len(views)} | {round(sum(views) / len(views))} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--issues", required=True, help="gh issue list --json number,title,comments 的輸出檔")
    parser.add_argument("--output", help="寫到這個檔；不給就印出來")
    args = parser.parse_args()
    token = (os.environ.get("OPENGSA_THREADS_ACCESS_TOKEN") or os.environ.get("THREADS_ACCESS_TOKEN") or "").strip()
    if not token:
        sys.exit("沒有 Threads 權杖（OPENGSA_THREADS_ACCESS_TOKEN 或 THREADS_ACCESS_TOKEN）")
    rows = published_threads(json.loads(Path(args.issues).read_text(encoding="utf-8")))
    for row in rows:
        row["metrics"] = [fetch_metrics(post_id, token) for post_id in row["post_ids"]]
    text = report_markdown(rows)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(text)


if __name__ == "__main__":
    main()
