"""第 3 階段：免費搜尋 API 陌生獎助資源探索（設計見 docs/WEB-SEARCH-DISCOVERY-DESIGN.md）。

- 透過 Tavily Search API（OPENGSA_TAVILY_API_KEY）與 SerpApi（OPENGSA_SERPAPI_API_KEY）探索新來源。
- 嚴守免費額度上限：
  - Tavily：官方免費 1,000 credits/月（basic=1），程式硬性月上限 400、單輪最多 16（預設 12）。
  - SerpApi：官方免費 250 searches/月，程式硬性月上限 80、單輪最多 4（預設 3）。
- 絕不重試 HTTP 429；月用量累計於 work/web-discovery/quota-ledger.json（依臺北月份重置）。
- 只產出待審探索清單（work/web-discovery/issue.md 與 report.json），絕不自動改寫 allowed_hosts 或資料檔案。
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.audit_providers import NoRedirect
from scripts.audit_sources import canonical_url
from scripts.expand_sources import read, save
from scripts.propose_radar_update import GENERIC_TITLE_STEMS, title_year
from scripts.run_source_intake import safe_text

TAIPEI_TZ = timezone(timedelta(hours=8))
DEFAULT_QUERIES_PATH = ROOT / "data/discovery-queries.json"
DEFAULT_OUTPUT_DIR = ROOT / "work/web-discovery"
DEFAULT_TIMEOUT_SECONDS = 25

PROVIDER_LIMITS = {
    "tavily": {
        "env_key": "OPENGSA_TAVILY_API_KEY",
        "free_monthly_allowance": 1000,
        "monthly_cap": 400,
        "default_run_cap": 12,
        "max_run_cap": 16,
        "endpoint": "https://api.tavily.com/search",
        "unit_label": "credits",
    },
    "serpapi": {
        "env_key": "OPENGSA_SERPAPI_API_KEY",
        "free_monthly_allowance": 250,
        "monthly_cap": 80,
        "default_run_cap": 3,
        "max_run_cap": 4,
        "endpoint": "https://serpapi.com/search.json",
        "unit_label": "searches",
    },
}

BLOCKED_HOST_SUFFIXES = (
    "facebook.com",
    "fb.com",
    "instagram.com",
    "threads.net",
    "threads.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "youtu.be",
    "tiktok.com",
    "linkedin.com",
    "ptt.cc",
    "dcard.tw",
    "threads.io",
    "wikipedia.org",
    "wikimedia.org",
    "104.com.tw",
    "1111.com.tw",
    "yes123.com.tw",
    "shopee.tw",
    "momoshop.com.tw",
    "pchome.com.tw",
    "books.com.tw",
    "reddit.com",
    "medium.com",
    "pixnet.net",
    "line.me",
    "tavily.com",
    "substack.com",
    "scribd.com",
    "getaiperks.com",
)

TRACKING_PARAMS = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "spm", "from"}

_NOTICE = r"(?:【[^】]*】|\[[^\]]*\]|轉知|轉發|函轉|生活組公告|生輔組公告)"
_NOTICE_EDGE = re.compile(rf"^[\s:：]*{_NOTICE}[\s:：]*|[\s:：]*{_NOTICE}[\s:：]*$")
_YEAR_TERMS = re.compile(
    r"(?<!\d)(?:20\d{2}|1[01]\d)\s*(?:學年度|學年|年度|年)"
    r"|(?<!\d)1[01]\d(?:-[12](?!\d)|[12](?!\w))"
    r"|第\s*[12一二]\s*學期|[上下]學期|學期"
)
_TITLE_TAIL = re.compile(
    "申請公告|訊息公告|最新消息|申請資訊|申請辦法|實施要點|實施計畫|設置要點|作業要點|甄選簡章|簡章|開始申請|受理申請|申請表"
)

TRACK_ORDER = ("tw_scholarships", "k12", "ai_academic", "overseas")
TRACK_LABELS = {
    "tw_scholarships": "臺灣國內獎助學金與急難救助",
    "k12": "K-12 國中小／高中職與幼兒獎助學金",
    "ai_academic": "AI 學術算力與學生研究資源",
    "overseas": "國外官方獎學金、頂會差旅與博士研究計畫",
}


def taipei_month(now=None):
    dt = now.astimezone(TAIPEI_TZ) if now else datetime.now(TAIPEI_TZ)
    return dt.strftime("%Y-%m")


def _redact_secret(text, secret):
    if not text:
        return ""
    out = str(text)
    if secret:
        out = out.replace(secret, "[REDACTED]")
        out = out.replace(urllib.parse.quote_plus(secret), "[REDACTED]")
    out = re.sub(r"(api_key=)[^&\s]+", r"\1[REDACTED]", out)
    out = re.sub(r"(Bearer\s+)[^\s\"']+", r"\1[REDACTED]", out, flags=re.I)
    return out


def _is_blocked_host(host):
    h = (host or "").lower().strip(".")
    if not h:
        return True
    return any(h == suffix or h.endswith("." + suffix) for suffix in BLOCKED_HOST_SUFFIXES)


def dedupe_url_key(url):
    """去重專用鍵（不對外輸出）：忽略 scheme、www.、結尾斜線、追蹤參數與 fragment。"""
    parts = urllib.parse.urlsplit(canonical_url(url))
    host = parts.hostname.removeprefix("www.")
    if parts.port not in (None, 80, 443):
        host += f":{parts.port}"
    path = re.sub(r"/{2,}", "/", urllib.parse.unquote(parts.path)).rstrip("/") or "/"
    # 保留字元重新編碼，鍵再套一次本函式（state.json 讀回）結果才會相同。
    path = re.sub(r"[%?#<>]", lambda m: f"%{ord(m[0]):02X}", path)
    query = sorted(
        (k, v)
        for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if not (k.lower().startswith("utm_") or k.lower() in TRACKING_PARAMS)
    )
    return urllib.parse.urlunsplit(("https", host, path, urllib.parse.urlencode(query), ""))


def _url_key_or_none(url):
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        return None
    try:
        return dedupe_url_key(url)
    except ValueError:
        return None


def _strip_notices(text):
    text = text.strip()
    while True:
        stripped = _NOTICE_EDGE.sub("", text).strip()
        if stripped == text:
            return text
        text = stripped


def program_title_key(title):
    """回傳 (方案詞幹, 年度)；認不出專一方案時回傳 None，不做標題去重。"""
    text = _strip_notices(title or "")
    # 只切直線或前後有空白的破折號，不能切到 6/12-7/3、K-12。
    head = re.split(r"[｜|]|\s+[-—–]\s+", text, maxsplit=1)[0]
    if len(re.sub(r"\s", "", head)) >= 8:
        text = _strip_notices(head)
    year = title_year(text)
    text = _YEAR_TERMS.sub("", text)
    if year:
        text = text.replace(year, "")  # 沒接「年」的西元年，例如 "2026 Fellowship"
    text = _TITLE_TAIL.sub("", text)
    stem = re.sub(r"\W+", "", text).casefold()
    if len(stem) < 8 or stem in GENERIC_TITLE_STEMS:
        return None
    return stem, year


def _is_duplicate_title(title_map, core_stem, year):
    years = title_map.get(core_stem)
    return years is not None and (not year or "" in years or year in years)


def _record_title(title_map, core_stem, year):
    title_map.setdefault(core_stem, set()).add(year)


def classify_host(host):
    h = (host or "").lower()
    if h.endswith(".gov.tw"):
        return "tw_gov"
    if h.endswith(".edu.tw"):
        return "tw_edu"
    if h.endswith(".org.tw"):
        return "tw_org"
    if h.endswith((".edu", ".ac.uk", ".ac.jp", ".edu.sg", ".edu.au")) or ".ac." in h:
        return "global_edu_org"
    if h.endswith(".org"):
        return "global_edu_org"
    return "other"


def _default_urlopen(req, timeout=DEFAULT_TIMEOUT_SECONDS):
    return urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout)


def search_tavily(query_item, api_key, transport=_default_urlopen):
    """Call Tavily Search API strictly in basic (1 credit) mode."""
    payload = {
        "query": query_item["query"],
        "search_depth": "basic",
        "max_results": min(max(int(query_item.get("max_results") or 8), 1), 10),
        "include_answer": False,
        "include_raw_content": False,
        "include_images": False,
    }
    if query_item.get("time_range"):
        payload["time_range"] = query_item["time_range"]
    req = urllib.request.Request(
        PROVIDER_LIMITS["tavily"]["endpoint"],
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "OpenGSA-Discovery/0.1 (+https://github.com/matt-ye/opengsa)",
        },
        method="POST",
    )
    with transport(req, timeout=DEFAULT_TIMEOUT_SECONDS) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    results = []
    for item in data.get("results") or []:
        url = (item.get("url") or "").strip()
        if url:
            results.append(
                {
                    "url": url,
                    "title": item.get("title") or "",
                    "snippet": item.get("content") or "",
                    "score": item.get("score"),
                }
            )
    return results


def search_serpapi(query_item, api_key, transport=_default_urlopen):
    """Call SerpApi Google Search API (page 1 only, 1 search credit)."""
    is_tw = query_item.get("locale", "tw") == "tw"
    params = {
        "engine": "google",
        "q": query_item["query"],
        "api_key": api_key,
        "hl": "zh-tw" if is_tw else "en",
        "gl": "tw" if is_tw else "us",
        "num": min(max(int(query_item.get("max_results") or 8), 1), 10),
    }
    url = PROVIDER_LIMITS["serpapi"]["endpoint"] + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "OpenGSA-Discovery/0.1 (+https://github.com/matt-ye/opengsa)"},
        method="GET",
    )
    with transport(req, timeout=DEFAULT_TIMEOUT_SECONDS) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    results = []
    for item in data.get("organic_results") or []:
        link = (item.get("link") or "").strip()
        if link:
            results.append(
                {
                    "url": link,
                    "title": item.get("title") or "",
                    "snippet": item.get("snippet") or "",
                    "score": None,
                }
            )
    return results


class QuotaLedger:
    """Persist monthly free-tier quota consumption by Taipei YYYY-MM."""

    def __init__(self, path, month=None):
        self.path = Path(path)
        self.month = month or taipei_month()
        self.data = self._load()

    def _load(self):
        if self.path.exists():
            loaded = read(self.path)
            if loaded.get("month") == self.month and isinstance(loaded.get("providers"), dict):
                return loaded
        return {
            "schema_version": "web-discovery-quota-1",
            "month": self.month,
            "providers": {
                name: {
                    "used": 0,
                    "monthly_cap": spec["monthly_cap"],
                    "free_monthly_allowance": spec["free_monthly_allowance"],
                    "last_run_at": None,
                }
                for name, spec in PROVIDER_LIMITS.items()
            },
        }

    def used(self, provider):
        return int(self.data["providers"].get(provider, {}).get("used", 0))

    def remaining(self, provider):
        cap = PROVIDER_LIMITS[provider]["monthly_cap"]
        return max(0, cap - self.used(provider))

    def can_consume(self, provider, units=1):
        return self.remaining(provider) >= units

    def consume(self, provider, units=1, now_iso=None):
        if not self.can_consume(provider, units):
            raise RuntimeError(f"monthly_quota_cap_reached:{provider}")
        entry = self.data["providers"].setdefault(
            provider,
            {
                "used": 0,
                "monthly_cap": PROVIDER_LIMITS[provider]["monthly_cap"],
                "free_monthly_allowance": PROVIDER_LIMITS[provider]["free_monthly_allowance"],
                "last_run_at": None,
            },
        )
        entry["used"] = int(entry.get("used", 0)) + units
        entry["last_run_at"] = now_iso or datetime.now(TAIPEI_TZ).isoformat(timespec="seconds")

    def save(self):
        save(self.path, self.data)


def known_inventory(root=ROOT):
    """Collect already tracked/dismissed URL dedupe keys, program titles and allowed hosts from repo data."""
    root = Path(root)
    known_urls = set()
    known_titles = {}
    allowed_hosts = set()
    source_urls_by_id = {}
    cand_urls_by_id = {}

    def add_url(url):
        key = _url_key_or_none(url)
        if key:
            known_urls.add(key)
        return key

    def add_title(title):
        found = program_title_key(title)
        if found:
            _record_title(known_titles, *found)

    cfg_path = root / "data/scan-sources.json"
    if cfg_path.exists():
        cfg = read(cfg_path)
        allowed_hosts.update((h or "").lower() for h in cfg.get("allowed_hosts") or [])
        for src in cfg.get("sources") or []:
            key = add_url(src.get("url"))
            if key:
                source_urls_by_id[src["id"]] = key

    ep_path = root / "data/entry-pages.json"
    if ep_path.exists():
        for page in read(ep_path).get("pages") or []:
            add_url(page.get("url"))

    pilot_path = root / "data/pilot.json"
    if pilot_path.exists():
        for src in read(pilot_path).get("sources") or []:
            add_url(src.get("url"))
            add_title(src.get("title") or "")

    for cpath in sorted((root / "data/candidates").glob("*.json")):
        bundle = read(cpath)
        for cand in bundle.get("candidates") or []:
            add_title(cand.get("title") or "")
            key = add_url((cand.get("source_metadata") or {}).get("url"))
            if key:
                cand_urls_by_id[cand["candidate_id"]] = key

    rev_path = root / "data/scan-reviews.json"
    if rev_path.exists():
        rev = read(rev_path)
        for item in rev.get("reviews") or []:
            add_url(item.get("url"))
            if item.get("source_id") in source_urls_by_id:
                known_urls.add(source_urls_by_id[item["source_id"]])
            if item.get("candidate_id") in cand_urls_by_id:
                known_urls.add(cand_urls_by_id[item["candidate_id"]])

    return {"known_urls": known_urls, "known_titles": known_titles, "allowed_hosts": allowed_hosts}


def _interleave_by_track(queries):
    buckets = {}
    for q in queries:
        buckets.setdefault(q["track"], []).append(q)
    tracks = [t for t in TRACK_ORDER if t in buckets] + [t for t in buckets if t not in TRACK_ORDER]
    out = []
    idx = 0
    while True:
        added = False
        for t in tracks:
            if idx < len(buckets[t]):
                out.append(buckets[t][idx])
                added = True
        if not added:
            break
        idx += 1
    return out


def select_queries(queries, cursor=0, track="all", available_providers=None, caps=None):
    """Select balanced cross-track queries respecting provider availability and per-run caps."""
    filtered = [q for q in queries if track in ("all", None, "") or q.get("track") == track]
    if not filtered:
        return [], cursor
    available = list(("tavily", "serpapi") if available_providers is None else available_providers)
    if not available:
        return [], cursor
    ordered = _interleave_by_track(filtered)
    start = cursor % len(ordered)
    rotated = ordered[start:] + ordered[:start]
    caps = caps or {p: PROVIDER_LIMITS[p]["default_run_cap"] for p in PROVIDER_LIMITS}
    remaining = {p: max(0, int(caps.get(p, 0))) for p in available}
    total_slots = sum(remaining.values())
    if total_slots <= 0:
        return [], start

    selected = []
    consumed_steps = 0
    for q in rotated:
        consumed_steps += 1
        hint = q.get("provider_hint") or "tavily"
        chosen = hint if remaining.get(hint, 0) > 0 else next((p for p in available if remaining.get(p, 0) > 0), None)
        if not chosen:
            break
        remaining[chosen] -= 1
        selected.append({**q, "assigned_provider": chosen})
        if len(selected) >= total_slots or all(v <= 0 for v in remaining.values()):
            break
    next_cursor = (start + consumed_steps) % len(ordered)
    return selected, next_cursor


def run_discovery(
    output_dir=DEFAULT_OUTPUT_DIR,
    queries_path=DEFAULT_QUERIES_PATH,
    providers_arg="auto",
    track="all",
    tavily_cap=None,
    serpapi_cap=None,
    dry_run=False,
    root=ROOT,
    environ=None,
    transport=_default_urlopen,
    now=None,
):
    env = os.environ if environ is None else environ
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    current_now = now or datetime.now(TAIPEI_TZ)
    month = taipei_month(current_now)

    query_doc = read(queries_path)
    all_queries = query_doc.get("queries") or []
    ledger = QuotaLedger(output_dir / "quota-ledger.json", month=month)
    state_path = output_dir / "state.json"
    state = read(state_path) if state_path.exists() else {"cursor": 0, "seen_urls": []}

    requested = (
        ["tavily", "serpapi"]
        if providers_arg in ("auto", "both", None, "")
        else [providers_arg]
    )
    keys = {p: env.get(PROVIDER_LIMITS[p]["env_key"], "").strip() for p in requested if p in PROVIDER_LIMITS}
    active_providers = [p for p in requested if p in keys and (keys[p] or dry_run)]

    run_caps = {
        "tavily": min(
            PROVIDER_LIMITS["tavily"]["max_run_cap"],
            max(0, PROVIDER_LIMITS["tavily"]["default_run_cap"] if tavily_cap is None else int(tavily_cap)),
            ledger.remaining("tavily"),
        ),
        "serpapi": min(
            PROVIDER_LIMITS["serpapi"]["max_run_cap"],
            max(0, PROVIDER_LIMITS["serpapi"]["default_run_cap"] if serpapi_cap is None else int(serpapi_cap)),
            ledger.remaining("serpapi"),
        ),
    }

    plan, next_cursor = select_queries(
        all_queries,
        cursor=int(state.get("cursor", 0)),
        track=track,
        available_providers=active_providers,
        caps=run_caps,
    )

    inventory = known_inventory(root=root)
    # 舊版 state.json 存原始網址，讀入時一律轉成去重鍵。
    seen_url_keys = [k for k in map(_url_key_or_none, state.get("seen_urls") or []) if k]
    known_urls = inventory["known_urls"] | set(seen_url_keys)
    known_titles = inventory["known_titles"]
    stored = state.get("seen_titles") or []
    if isinstance(stored, dict):
        stored = [{"stem": stem, "year": year} for stem, years in stored.items() for year in years]
    seen_title_pairs = [(row["stem"], row.get("year") or "") for row in stored]
    for pair in seen_title_pairs:
        _record_title(known_titles, *pair)
    allowed_hosts = inventory["allowed_hosts"]

    http_calls = 0
    paused_providers = {}
    query_runs = []
    candidates = []
    filtered_counts = {"known_or_seen": 0, "blocked_host": 0, "invalid_url": 0, "duplicate_program_title": 0}
    run_seen_urls = {}  # 用 dict 保留順序，裁切時才是留最近的
    run_seen_titles = {}
    new_title_pairs = []

    for q in plan:
        provider = q["assigned_provider"]
        api_key = keys.get(provider, "")
        if dry_run:
            query_runs.append(
                {
                    "id": q["id"],
                    "track": q["track"],
                    "provider": provider,
                    "status": "dry_run_planned",
                    "results": 0,
                }
            )
            continue
        if provider in paused_providers:
            query_runs.append(
                {
                    "id": q["id"],
                    "track": q["track"],
                    "provider": provider,
                    "status": paused_providers[provider],
                    "results": 0,
                }
            )
            continue
        if not ledger.can_consume(provider, 1):
            paused_providers[provider] = "monthly_quota_cap_reached"
            query_runs.append(
                {
                    "id": q["id"],
                    "track": q["track"],
                    "provider": provider,
                    "status": "monthly_quota_cap_reached",
                    "results": 0,
                }
            )
            continue

        ledger.consume(provider, 1, now_iso=current_now.isoformat(timespec="seconds"))
        http_calls += 1
        try:
            raw_results = (
                search_tavily(q, api_key, transport=transport)
                if provider == "tavily"
                else search_serpapi(q, api_key, transport=transport)
            )
        except urllib.error.HTTPError as err:
            reason = f"http_{err.code}"
            try:
                err.close()
            except Exception:
                pass
            if err.code in (401, 402, 403, 429):
                paused_providers[provider] = f"paused_{reason}"
            query_runs.append(
                {
                    "id": q["id"],
                    "track": q["track"],
                    "provider": provider,
                    "status": reason,
                    "error": _redact_secret(f"HTTP {err.code}", api_key),
                    "results": 0,
                }
            )
            continue
        except Exception as err:
            query_runs.append(
                {
                    "id": q["id"],
                    "track": q["track"],
                    "provider": provider,
                    "status": "error_" + type(err).__name__,
                    "error": _redact_secret(str(err)[:160], api_key),
                    "results": 0,
                }
            )
            continue

        accepted_here = 0
        for item in raw_results:
            raw_url = item["url"]
            if not raw_url.startswith(("http://", "https://")):
                filtered_counts["invalid_url"] += 1
                continue
            try:
                norm_url = canonical_url(raw_url)
                url_key = dedupe_url_key(norm_url)
            except ValueError:
                filtered_counts["invalid_url"] += 1
                continue
            host = (urllib.parse.urlsplit(norm_url).hostname or "").lower()
            if _is_blocked_host(host):
                filtered_counts["blocked_host"] += 1
                continue
            if url_key in known_urls or url_key in run_seen_urls:
                filtered_counts["known_or_seen"] += 1
                continue
            found = program_title_key(item.get("title") or "")
            if found:
                if _is_duplicate_title(known_titles, *found) or _is_duplicate_title(run_seen_titles, *found):
                    filtered_counts["duplicate_program_title"] += 1
                    continue
                _record_title(run_seen_titles, *found)
                new_title_pairs.append(found)
            run_seen_urls[url_key] = None
            accepted_here += 1
            cid = f"W{len(candidates) + 1:03d}"
            candidates.append(
                {
                    "id": cid,
                    "track": q["track"],
                    "category": q["category"],
                    "query_id": q["id"],
                    "provider": provider,
                    "url": norm_url,
                    "host": host,
                    "host_class": classify_host(host),
                    "host_status": "allowed" if host in allowed_hosts else "new_host",
                    "title": safe_text(item.get("title") or norm_url, 80),
                    "snippet": safe_text(item.get("snippet") or "", 140),
                }
            )
        query_runs.append(
            {
                "id": q["id"],
                "track": q["track"],
                "provider": provider,
                "status": "ok",
                "results": len(raw_results),
                "new_candidates": accepted_here,
            }
        )

    if not dry_run:
        ledger.save()
        if plan:
            state["cursor"] = next_cursor
        state["seen_urls"] = list(dict.fromkeys([*seen_url_keys, *run_seen_urls]))[-2000:]
        state["seen_titles"] = [
            {"stem": stem, "year": year}
            for stem, year in list(dict.fromkeys([*seen_title_pairs, *new_title_pairs]))[-2000:]
        ]
        save(state_path, state)

    report = {
        "schema_version": "web-discovery-report-1",
        "generated_at": current_now.isoformat(timespec="seconds"),
        "month": month,
        "dry_run": bool(dry_run),
        "active_providers": active_providers,
        "missing_keys": [p for p in requested if p in PROVIDER_LIMITS and not keys.get(p)],
        "http_calls": http_calls,
        "paused_providers": paused_providers,
        "quota": {
            p: {
                "used": ledger.used(p),
                "monthly_cap": PROVIDER_LIMITS[p]["monthly_cap"],
                "free_monthly_allowance": PROVIDER_LIMITS[p]["free_monthly_allowance"],
                "remaining_under_cap": ledger.remaining(p),
                "unit": PROVIDER_LIMITS[p]["unit_label"],
            }
            for p in PROVIDER_LIMITS
        },
        "filtered_counts": filtered_counts,
        "query_runs": query_runs,
        "candidates": candidates,
    }
    save(output_dir / "report.json", report)
    (output_dir / "issue.md").write_text(issue_markdown(report), encoding="utf-8")
    return report


def issue_markdown(report):
    """Render sanitized discovery checklist grouped by track, with monthly free-tier quota table."""
    lines = [
        "# 全網陌生獎助資源探索（搜尋引擎自動推薦）",
        "",
        "勾選想納入查核與進件的候選來源（`- [x] Wxxx`），由維護者確認新網域可信後加入 `allowed_hosts` 並跑提交流程（見 `docs/WEB-SEARCH-DISCOVERY-DESIGN.md`）。",
        "",
        "## 本月免費搜尋額度使用狀況（" + report["month"] + "）",
        "",
        "| 供應商 | 本月已用 | 程式硬上限 | 官方免費月額度 | 剩餘可用（硬上限內） |",
        "|---|---:|---:|---:|---:|",
    ]
    for p, q in report["quota"].items():
        lines.append(f"| `{p}` | {q['used']} | {q['monthly_cap']} | {q['free_monthly_allowance']} | {q['remaining_under_cap']} |")
    lines += [
        "",
        f"- 本輪模式：{'乾跑（未送出外部請求）' if report['dry_run'] else '實際探索'} · HTTP 請求：{report['http_calls']} 次 · 新候選：{len(report['candidates'])} 筆",
    ]
    counts = report.get("filtered_counts") or {}
    lines.append(
        f"- 已去重略過：已知／重複網址 {counts.get('known_or_seen', 0)} 筆、"
        f"重複方案標題 {counts.get('duplicate_program_title', 0)} 筆、黑名單網域 {counts.get('blocked_host', 0)} 筆"
    )
    if report.get("missing_keys"):
        lines.append(f"- 尚未設定金鑰之供應商：{', '.join(report['missing_keys'])}")
    if report.get("paused_providers"):
        lines.append("- 本輪熔斷／暫停：" + "、".join(f"{k}({v})" for k, v in report["paused_providers"].items()))
    lines.append("")

    by_track = {}
    for item in report["candidates"]:
        by_track.setdefault(item["track"], []).append(item)

    if not report["candidates"]:
        lines.append("_本輪未產生新的待審候選來源（可能皆已收錄、無啟用金鑰或為乾跑模式）。_")
        return "\n".join(lines) + "\n"

    for track in TRACK_ORDER:
        items = by_track.get(track)
        if not items:
            continue
        lines += [f"## {TRACK_LABELS.get(track, track)}（{len(items)}）", ""]
        for item in items:
            host_badge = "既在白名單" if item["host_status"] == "allowed" else "新網域待核可"
            lines.append(
                f"- [ ] {item['id']} [{host_badge}] {item['title']}（`{item['host']}` · 來自 `{item['provider']}`）"
            )
            lines.append(f"  - 網址：{item['url']}")
            if item["snippet"]:
                lines.append(f"  - 摘要線索：{item['snippet']}")
        lines.append("")
    return "\n".join(lines)


def approved_targets(issue_body, candidates):
    """將使用者勾選的 `- [x] Wxxx` 轉成 run_hand_replacement.py --targets 相容清單。"""
    ticked = set(re.findall(r"^- \[[xX]\] (W\d+)\b", issue_body or "", re.M))
    return [
        {"url": c["url"], "category": c["category"], "host": c["host"], "id": c["id"]}
        for c in candidates
        if c["id"] in ticked
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--queries", type=Path, default=DEFAULT_QUERIES_PATH)
    parser.add_argument("--providers", choices=("auto", "tavily", "serpapi", "both"), default="auto")
    parser.add_argument("--track", choices=("all",) + TRACK_ORDER, default="all")
    parser.add_argument("--tavily-cap", type=int, default=None)
    parser.add_argument("--serpapi-cap", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--approved", type=Path, help="Issue 內文檔：將勾選項目轉存為 approved-targets.json")
    args = parser.parse_args()

    if args.approved:
        report = read(args.output / "report.json")
        targets = approved_targets(args.approved.read_text(encoding="utf-8"), report.get("candidates") or [])
        save(args.output / "approved-targets.json", targets)
        print(json.dumps({"approved_targets": len(targets)}, ensure_ascii=False))
        return

    report = run_discovery(
        output_dir=args.output,
        queries_path=args.queries,
        providers_arg=args.providers,
        track=args.track,
        tavily_cap=args.tavily_cap,
        serpapi_cap=args.serpapi_cap,
        dry_run=args.dry_run,
    )
    print(
        json.dumps(
            {
                "month": report["month"],
                "dry_run": report["dry_run"],
                "http_calls": report["http_calls"],
                "candidates": len(report["candidates"]),
                "quota": {k: {"used": v["used"], "cap": v["monthly_cap"]} for k, v in report["quota"].items()},
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
