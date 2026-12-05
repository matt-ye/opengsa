"""第 4 階段：Threads 週／月報串文產製、草稿預覽與 Meta Threads API 發布／續期工具。

設計重點（docs/THREADS-DIGEST-DESIGN.md）：
- 僅採計通過來源驗證之正式候選卡片（排除手寫／待補萃取卡片），並以 opportunity_id 去重。
- 預設僅產出草稿（work/threads-digest/draft.json 與 issue.md），發送 0 次外部 HTTP。
- 僅於顯式傳入 --publish 且具備 OPENGSA_THREADS_USER_ID / OPENGSA_THREADS_ACCESS_TOKEN 時執行兩段式發文。
- 每則嚴格 ≤ 500 字元（軟目標 480 字元），空窗期自動跳過不發文。
"""
import argparse
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.audit_providers import NoRedirect
from scripts.build_pages import CATEGORY_LABELS, programme_slugs, seo_title_core

SITE_URL = "https://opengsa.mattye.dev/"

TAIPEI_TZ = timezone(timedelta(hours=8))
DEFAULT_OUTPUT_DIR = ROOT / "work/threads-digest"
THREADS_GRAPH_BASE = "https://graph.threads.net/v1.0"
THREADS_REFRESH_URL = "https://graph.threads.net/refresh_access_token"
THREADS_HARD_CHAR_LIMIT = 500
THREADS_SOFT_CHAR_LIMIT = 460
MAX_POSTS_PER_RUN = 8
DEFAULT_TIMEOUT_SECONDS = 25

PERIOD_CONFIG = {
    "weekly": {"label": "本週", "new_days": 7, "deadline_days": 14},
    "monthly": {"label": "本月", "new_days": 30, "deadline_days": 45},
}


def taipei_today_str(now=None):
    dt = now.astimezone(TAIPEI_TZ) if now else datetime.now(TAIPEI_TZ)
    return dt.strftime("%Y-%m-%d")


def _redact_secret(text, secret):
    if not text:
        return ""
    out = str(text)
    if secret:
        out = out.replace(secret, "[REDACTED]")
        out = out.replace(urllib.parse.quote_plus(secret), "[REDACTED]")
    out = re.sub(r"(access_token=)[^&\s]+", r"\1[REDACTED]", out)
    return out


def _default_urlopen(req, timeout=DEFAULT_TIMEOUT_SECONDS):
    return urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout)


def _to_taipei_date(iso_str):
    if not iso_str or not isinstance(iso_str, str):
        return None
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TAIPEI_TZ)
        return dt.astimezone(TAIPEI_TZ).date()
    except ValueError:
        m = re.match(r"^(\d{4}-\d{2}-\d{2})", iso_str)
        return date.fromisoformat(m.group(1)) if m else None


def _candidate_deadlines(cand, rec):
    found = []
    for step in (cand.get("schedule") or {}).get("steps", []):
        dl = step.get("deadline") or {}
        if dl.get("kind") in ("date", "datetime") and isinstance(dl.get("value"), str):
            m = re.match(r"^(\d{4}-\d{2}-\d{2})", dl["value"])
            if m:
                found.append(m.group(1))
    end_dl = (rec.get("time_dates") or {}).get("end") or {}
    if end_dl.get("kind") in ("date", "datetime") and isinstance(end_dl.get("value"), str):
        m = re.match(r"^(\d{4}-\d{2}-\d{2})", end_dl["value"])
        if m:
            found.append(m.group(1))
    return sorted(set(found))


def _unverified_set(root=ROOT):
    root = Path(root)
    if root.resolve() == ROOT.resolve():
        from scripts.radar_metadata import known_hand_authored, pending_extractor

        return known_hand_authored() | pending_extractor()
    kh_path = root / "data/known-hand-authored-candidates.json"
    if not kh_path.exists():
        return set()
    data = json.loads(kh_path.read_text(encoding="utf-8"))
    return set(data.get("candidate_ids", [])) | set(data.get("pending_extractor", []))


def collect_digest_items(
    period="weekly",
    as_of=None,
    root=ROOT,
    candidates_bundle=None,
    observations=None,
    unverified_ids=None,
):
    """Collect verified upcoming-deadline and newly observed programmes for a weekly/monthly digest."""
    if period not in PERIOD_CONFIG:
        raise ValueError(f"Unsupported period: {period}")
    cfg = PERIOD_CONFIG[period]
    as_of_str = as_of or taipei_today_str()
    as_of_date = date.fromisoformat(as_of_str)
    new_since = as_of_date - timedelta(days=cfg["new_days"])
    deadline_until = as_of_date + timedelta(days=cfg["deadline_days"])

    if candidates_bundle is None or observations is None:
        from scripts.build_site import load_full_library

        candidates_bundle, observations = load_full_library(root)
    cands = candidates_bundle.get("candidates") or []
    records = (observations or {}).get("records") or {}
    unverified = _unverified_set(root) if unverified_ids is None else set(unverified_ids)

    opps = [
        {"id": c["candidate_id"], "opportunity_id": c.get("opportunity_id") or c["candidate_id"]}
        for c in cands
    ]
    slug_map = programme_slugs(opps) if opps else {}

    grouped = {}
    for cand in cands:
        cid = cand["candidate_id"]
        if cid in unverified:
            continue
        if (cand.get("verification") or {}).get("status") == "failed_automated_checks":
            continue
        slug = slug_map[cid]
        rec = records.get(cid, {})
        obs_str = rec.get("observed_at") or (cand.get("source_metadata") or {}).get("observed_at")
        obs_date = _to_taipei_date(obs_str)
        deadlines = [
            d for d in _candidate_deadlines(cand, rec)
            if as_of_date <= date.fromisoformat(d) <= deadline_until
        ]
        slot = grouped.setdefault(
            slug,
            {
                "slug": slug,
                "title": seo_title_core(cand.get("title") or slug),
                "category": cand.get("category") or "other",
                "category_label": CATEGORY_LABELS.get(cand.get("category"), "獎助"),
                "url": f"{SITE_URL}p/{slug}/",
                "deadlines": set(),
                "latest_observed": None,
            },
        )
        slot["deadlines"].update(deadlines)
        if obs_date and (slot["latest_observed"] is None or obs_date > slot["latest_observed"]):
            slot["latest_observed"] = obs_date

    expiring = []
    new_items = []
    for slot in grouped.values():
        earliest_dl = min(slot["deadlines"]) if slot["deadlines"] else None
        is_new = bool(slot["latest_observed"] and new_since <= slot["latest_observed"] <= as_of_date)
        item = {
            "slug": slot["slug"],
            "title": slot["title"],
            "category": slot["category"],
            "category_label": slot["category_label"],
            "url": slot["url"],
            "deadline": earliest_dl,
            "observed_date": slot["latest_observed"].isoformat() if slot["latest_observed"] else None,
            "is_new": is_new,
        }
        if earliest_dl:
            expiring.append(item)
        if is_new:
            new_items.append(item)

    expiring.sort(key=lambda x: (x["deadline"], x["title"], x["slug"]))
    new_items.sort(key=lambda x: (x["observed_date"], x["title"], x["slug"]))
    new_items.reverse()
    new_only = [item for item in new_items if not item["deadline"]]

    return {
        "schema_version": "threads-digest-1",
        "period": period,
        "period_label": cfg["label"],
        "as_of": as_of_str,
        "new_window_days": cfg["new_days"],
        "deadline_window_days": cfg["deadline_days"],
        "total_verified_programmes": len(grouped),
        "expiring_count": len(expiring),
        "new_count": len(new_items),
        "expiring": expiring,
        "new_items": new_only,
    }


def _format_item_line(item, kind, max_line_len=140):
    tag = f"{item['deadline']} 截止" if kind == "expiring" else f"{item['observed_date']} 新增"
    prefix = f"• {tag}｜"
    suffix = f"\n{item['url']}"
    avail = max(12, max_line_len - len(prefix) - len(suffix))
    title = item["title"]
    if len(title) > avail:
        title = title[: avail - 1].rstrip(" 　·｜-") + "…"
    return f"{prefix}{title}{suffix}"


def _pack_section_posts(header, lines, more_url, max_chars=THREADS_SOFT_CHAR_LIMIT, max_posts=3):
    if not lines:
        return []
    posts = []
    idx = 0
    while idx < len(lines) and len(posts) < max_posts:
        part_header = header if not posts else f"{header}（續）"
        current = part_header
        while idx < len(lines):
            candidate = f"{current}\n{lines[idx]}"
            reserve = 32 if (len(posts) == max_posts - 1 and idx + 1 < len(lines)) else 0
            if len(candidate) + reserve <= max_chars:
                current = candidate
                idx += 1
            else:
                break
        if current == part_header:
            # 單行過長時的保底裁切，避免無限迴圈與超過字數上限。
            trimmed = lines[idx][: max(20, max_chars - len(part_header) - 2)]
            current = f"{part_header}\n{trimmed}"
            idx += 1
        posts.append(current)
    remaining = len(lines) - idx
    if remaining > 0 and posts:
        note = f"\n…其餘 {remaining} 項見：{more_url}"
        if len(posts[-1]) + len(note) <= THREADS_HARD_CHAR_LIMIT:
            posts[-1] += note
    return posts


def build_thread_posts(digest, max_chars=THREADS_SOFT_CHAR_LIMIT):
    """Build a multi-post Threads thread cleanly bounded under 500 chars per post."""
    max_chars = min(int(max_chars), THREADS_HARD_CHAR_LIMIT - 20)
    if not digest["expiring"] and not digest["new_items"]:
        return []

    label = digest["period_label"]
    intro = (
        f"【OpenGSA {label}獎助快報｜{digest['as_of']}】\n"
        f"整理通過公開來源查證的獎助資源動態：\n"
        f"• 未來 {digest['deadline_window_days']} 天內截止：{digest['expiring_count']} 項\n"
        f"• 過去 {digest['new_window_days']} 天新收錄／更新：{digest['new_count']} 項\n\n"
        f"完整清單與篩選：{SITE_URL}deadlines/upcoming/\n（往下展開逐項明細 👇）"
    )
    if len(intro) > THREADS_HARD_CHAR_LIMIT:
        intro = intro[: THREADS_HARD_CHAR_LIMIT - 1] + "…"

    expiring_lines = [_format_item_line(item, "expiring") for item in digest["expiring"]]
    new_lines = [_format_item_line(item, "new") for item in digest["new_items"]]

    max_body_posts = MAX_POSTS_PER_RUN - 2
    exp_budget = max(1, max_body_posts - (1 if new_lines else 0))
    exp_posts = _pack_section_posts(
        f"⏰ 近期即將截止（未來 {digest['deadline_window_days']} 天）",
        expiring_lines,
        f"{SITE_URL}deadlines/upcoming/",
        max_chars=max_chars,
        max_posts=exp_budget,
    )
    rem_budget = max_body_posts - len(exp_posts)
    new_posts = (
        _pack_section_posts(
            f"🆕 {label}新收錄／更新方案",
            new_lines,
            f"{SITE_URL}",
            max_chars=max_chars,
            max_posts=max(1, rem_budget),
        )
        if rem_budget > 0
        else []
    )

    outro = (
        "📌 提醒：以上皆整理自公開簡章與公告，申請資格與實際截止日仍請以主辦單位最新原文為準。\n\n"
        f"全庫互動篩選與時間軸：{SITE_URL}\n"
        f"截止倒數 RSS：{SITE_URL}feed-deadlines.xml\n"
        "#獎學金 #研究生補助 #OpenGSA"
    )
    if len(outro) > THREADS_HARD_CHAR_LIMIT:
        outro = outro[: THREADS_HARD_CHAR_LIMIT - 1] + "…"

    posts = [intro, *exp_posts, *new_posts, outro][:MAX_POSTS_PER_RUN]
    for idx, text in enumerate(posts):
        if len(text) > THREADS_HARD_CHAR_LIMIT:
            raise ValueError(f"Post {idx + 1} exceeds Threads {THREADS_HARD_CHAR_LIMIT} char limit: {len(text)}")
    return posts


def draft_issue_markdown(digest, posts, publish_result=None):
    lines = [
        f"# Threads {digest['period_label']}獎助快報草稿（{digest['as_of']}）",
        "",
        f"- 篩選基準日：`{digest['as_of']}` · 近期截止窗：未來 `{digest['deadline_window_days']}` 天（{digest['expiring_count']} 項）· 新增窗：過去 `{digest['new_window_days']}` 天（{digest['new_count']} 項）",
        f"- 狀態：{'可發布（共 ' + str(len(posts)) + ' 則）' if posts else '本期無新增與近期截止項目，略過不發'}",
    ]
    if publish_result:
        if publish_result.get("published"):
            lines.append(f"- Threads API 發布結果：已發布 {len(publish_result.get('post_ids', []))} 則（首則 ID：`{publish_result['post_ids'][0]}`）")
        else:
            lines.append(f"- 發布狀態：未發布（`{publish_result.get('reason', 'dry_run')}`）")
    lines.append("")

    if not posts:
        lines.append("_本期無須發布貼文。_")
        return "\n".join(lines) + "\n"

    for idx, text in enumerate(posts, 1):
        lines += [
            f"## 第 {idx}/{len(posts)} 則（{len(text)}/{THREADS_HARD_CHAR_LIMIT} 字元）",
            "",
            "```text",
            text,
            "```",
            "",
        ]
    return "\n".join(lines)


def _post_form(url, params, access_token, transport=_default_urlopen):
    encoded = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "OpenGSA-Threads/0.1 (+https://github.com/matt-ye/opengsa)",
        },
        method="POST",
    )
    try:
        with transport(req, timeout=DEFAULT_TIMEOUT_SECONDS) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        try:
            body = err.read(512).decode("utf-8", "replace")
            err.close()
        except Exception:
            body = ""
        raise RuntimeError(_redact_secret(f"Threads HTTP {err.code}: {body}", access_token)) from None
    except Exception as err:
        raise RuntimeError(_redact_secret(f"Threads request error: {err}", access_token)) from None


def publish_thread(
    posts,
    user_id,
    access_token,
    transport=_default_urlopen,
    sleep_fn=time.sleep,
    container_wait_seconds=1.5,
):
    """Publish a sequential text reply thread using Meta Threads two-step container API."""
    if not posts:
        return {"published": False, "reason": "no_posts", "post_ids": []}
    if not user_id or not access_token:
        return {"published": False, "reason": "missing_threads_credentials", "post_ids": []}
    if len(posts) > MAX_POSTS_PER_RUN:
        return {"published": False, "reason": "post_count_exceeds_cap", "post_ids": []}
    for p in posts:
        if len(p) > THREADS_HARD_CHAR_LIMIT:
            return {"published": False, "reason": "post_exceeds_char_limit", "post_ids": []}

    user_segment = urllib.parse.quote(str(user_id).strip(), safe="")
    create_url = f"{THREADS_GRAPH_BASE}/{user_segment}/threads"
    publish_url = f"{THREADS_GRAPH_BASE}/{user_segment}/threads_publish"

    published_ids = []
    parent_id = None
    for idx, text in enumerate(posts):
        create_params = {
            "media_type": "TEXT",
            "text": text,
            "access_token": access_token,
        }
        if idx > 0 and parent_id:
            create_params["reply_to_id"] = parent_id
        created = _post_form(create_url, create_params, access_token, transport=transport)
        creation_id = created.get("id")
        if not creation_id:
            return {
                "published": False,
                "reason": "missing_creation_id",
                "post_ids": published_ids,
            }
        if container_wait_seconds > 0:
            sleep_fn(container_wait_seconds)
        published = _post_form(
            publish_url,
            {"creation_id": creation_id, "access_token": access_token},
            access_token,
            transport=transport,
        )
        post_id = published.get("id")
        if not post_id:
            return {
                "published": False,
                "reason": "missing_published_id",
                "post_ids": published_ids,
            }
        published_ids.append(post_id)
        parent_id = post_id
    return {"published": True, "reason": "ok", "post_ids": published_ids}


def refresh_threads_token(access_token, transport=_default_urlopen):
    """Refresh an unexpired 60-day Threads long-lived token (>= 24h old)."""
    if not access_token:
        return {"ok": False, "reason": "missing_threads_credentials"}
    url = THREADS_REFRESH_URL + "?" + urllib.parse.urlencode(
        {"grant_type": "th_refresh_token", "access_token": access_token}
    )
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "OpenGSA-Threads/0.1 (+https://github.com/matt-ye/opengsa)"},
        method="GET",
    )
    try:
        with transport(req, timeout=DEFAULT_TIMEOUT_SECONDS) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        try:
            body = err.read(512).decode("utf-8", "replace")
            err.close()
        except Exception:
            body = ""
        return {"ok": False, "reason": _redact_secret(f"http_{err.code}:{body}", access_token)}
    except Exception as err:
        return {"ok": False, "reason": _redact_secret(str(err), access_token)}

    new_token = data.get("access_token")
    if not new_token:
        return {"ok": False, "reason": "missing_access_token_in_response"}
    return {
        "ok": True,
        "access_token": new_token,
        "token_type": data.get("token_type", "bearer"),
        "expires_in": int(data.get("expires_in") or 0),
    }


def verify_threads_auth(user_id, access_token, transport=_default_urlopen):
    """Verify OPENGSA_THREADS_USER_ID and OPENGSA_THREADS_ACCESS_TOKEN via GET /me or /{id} without posting."""
    uid = str(user_id or "").strip()
    token = str(access_token or "").strip()
    diag = {
        "token_len": len(token),
        "starts_with_TH": token.startswith("TH"),
        "has_inner_whitespace": any(ch.isspace() for ch in token),
        "user_id_is_digits": uid.isdigit() or uid == "me",
    }
    if not uid or not token:
        return {"ok": False, "reason": "missing_threads_credentials", "diagnostics": diag}
    user_segment = urllib.parse.quote(uid, safe="")
    url = (
        f"{THREADS_GRAPH_BASE}/{user_segment}?"
        + urllib.parse.urlencode({"fields": "id,username", "access_token": token})
    )
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "OpenGSA-Threads/0.1 (+https://github.com/matt-ye/opengsa)"},
        method="GET",
    )
    try:
        with transport(req, timeout=DEFAULT_TIMEOUT_SECONDS) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        try:
            body = err.read(512).decode("utf-8", "replace")
            err.close()
        except Exception:
            body = ""
        return {"ok": False, "reason": _redact_secret(f"http_{err.code}:{body}", token), "diagnostics": diag}
    except Exception as err:
        return {"ok": False, "reason": _redact_secret(str(err), token), "diagnostics": diag}

    resolved_id = str(data.get("id") or "")
    if not resolved_id:
        return {"ok": False, "reason": "missing_user_id_in_response", "diagnostics": diag}
    id_matches = uid == "me" or resolved_id == uid
    result = {
        "ok": bool(id_matches),
        "reason": "ok" if id_matches else "user_id_mismatch",
        "user_id": resolved_id,
        "username": str(data.get("username") or ""),
    }
    if not id_matches:
        result["diagnostics"] = diag
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--period", choices=tuple(PERIOD_CONFIG), default="weekly")
    parser.add_argument("--as-of", default=None, help="基準日 YYYY-MM-DD（預設臺北今日）")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--verify-auth", action="store_true", help="只驗證 OPENGSA_THREADS_USER_ID 與 OPENGSA_THREADS_ACCESS_TOKEN 是否有效（不發文）")
    parser.add_argument("--publish", action="store_true", help="使用環境變數憑證發布至 Meta Threads")
    parser.add_argument("--refresh-token", action="store_true", help="刷新 60 天 Threads 長效權杖")
    parser.add_argument("--token-output-file", type=Path, default=None, help="僅供自動化輪換 Secret 時寫入新權杖")
    args = parser.parse_args()

    if args.verify_auth:
        user_id = os.environ.get("OPENGSA_THREADS_USER_ID", "").strip()
        token = os.environ.get("OPENGSA_THREADS_ACCESS_TOKEN", "").strip()
        checked = verify_threads_auth(user_id, token)
        print(json.dumps(checked, ensure_ascii=False))
        sys.exit(0 if checked.get("ok") else 1)

    if args.refresh_token:
        token = os.environ.get("OPENGSA_THREADS_ACCESS_TOKEN", "").strip()
        refreshed = refresh_threads_token(token)
        if refreshed["ok"] and args.token_output_file:
            args.token_output_file.parent.mkdir(parents=True, exist_ok=True)
            args.token_output_file.write_text(refreshed["access_token"], encoding="utf-8")
        safe_out = {k: v for k, v in refreshed.items() if k != "access_token"}
        print(json.dumps(safe_out, ensure_ascii=False))
        sys.exit(0 if refreshed.get("ok") else 1)

    digest = collect_digest_items(period=args.period, as_of=args.as_of, root=ROOT)
    posts = build_thread_posts(digest)
    publish_result = {"published": False, "reason": "draft_only", "post_ids": []}
    if args.publish:
        user_id = os.environ.get("OPENGSA_THREADS_USER_ID", "").strip()
        token = os.environ.get("OPENGSA_THREADS_ACCESS_TOKEN", "").strip()
        publish_result = publish_thread(posts, user_id, token)

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    draft_payload = {
        "digest": digest,
        "should_publish": bool(posts),
        "posts": posts,
        "publish_result": publish_result,
    }
    from scripts.expand_sources import save

    save(out_dir / "draft.json", draft_payload)
    (out_dir / "issue.md").write_text(draft_issue_markdown(digest, posts, publish_result), encoding="utf-8")
    print(
        json.dumps(
            {
                "period": digest["period"],
                "as_of": digest["as_of"],
                "expiring": digest["expiring_count"],
                "new": digest["new_count"],
                "posts": len(posts),
                "published": publish_result["published"],
                "reason": publish_result["reason"],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
