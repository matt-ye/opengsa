"""第 4 階段：Threads 1-3-5 三軌分眾串文產製、原生 topic_tag、獨立子串排版、Issue 審核後發布及權杖續期工具。

設計重點（docs/THREADS-DIGEST-DESIGN.md）：
- 僅採計通過來源驗證之正式候選卡片（排除手寫／待補萃取卡片），並以 opportunity_id 與主題詞幹去重。
- 1-3-5 三軌分眾產稿（deadlines／recent／grad／undergrad／tools／overseas／emergency／k12／announcement），單一受眾搭配單一原生 topic_tag。
- 日常預設「學長姐口語提醒」3 則短串文：首則第一句就是鉤子並直接列前 3 項（無識別首行、無網址）、第 2 則獨立脈絡清單（兩行空行排版、去重複 emoji）、第 3 則單一主題連結 + 實務提醒 + 對話邀請。
- 僅於顯式傳入 `--publish` 或 `--publish-from-issue-file` 且具備憑證時執行兩段式發文。
- 每則嚴格 ≤ 500 字元（軟目標 460 字元），無有效內容時靜默不發文（deadlines 可選 fallback 整串改發 recent／tools）。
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
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.audit_providers import NoRedirect
from scripts.build_pages import (
    CATEGORY_LABELS,
    K12_DEGREES,
    K12_KEYWORDS_RE,
    programme_slugs,
    seo_title_core,
)

SITE_URL = "https://opengsa.mattye.dev/"

TAIPEI_TZ = timezone(timedelta(hours=8))
DEFAULT_OUTPUT_DIR = ROOT / "work/threads-digest"
THREADS_GRAPH_BASE = "https://graph.threads.net/v1.0"
THREADS_REFRESH_URL = "https://graph.threads.net/refresh_access_token"
THREADS_HARD_CHAR_LIMIT = 500
THREADS_SOFT_CHAR_LIMIT = 460
MAX_POSTS_PER_RUN = 4
THREADS_TOPIC_TAG_MAX_LEN = 50
DEFAULT_TIMEOUT_SECONDS = 25

PERIOD_CONFIG = {
    "weekly": {"label": "本週", "new_days": 7, "deadline_days": 14},
    "monthly": {"label": "本月", "new_days": 30, "deadline_days": 45},
}

# 依 2026-12 各主題貼文的實際觀看調整：工具算力與出國補助每週各一則，週一、週五錯開。
# 近期截止不再單獨成串，改成附在當則的一行；急難與 K-12 改為手動產生（workflow_dispatch）。
MONDAY_ROTATION = ("tools", "overseas")
WEDNESDAY_ROTATION = ("grad", "undergrad")
FRIDAY_ROTATION = ("overseas", "tools")
INTRO_ITEM_COUNT = 3
ROTATION_TOPICS = FRIDAY_ROTATION

TOPIC_CONFIG = {
    "deadlines": {
        "label": "近期截止提醒",
        "post_tag": "#近期截止獎助",
        "deadline_days": 30,
        "new_days": 14,
        "evergreen": False,
        "default_tone": "casual",
        "cta_url": f"{SITE_URL}deadlines/upcoming/",
        "cta_label": "完整近期截止倒數清單與官方原文連結",
        "reply_header": "接下來 30 天內即將截止的獎助學金與補助：",
        "outro_tip": "實務提醒：多數校內初審與線上送件會比主辦單位公告早 3～7 天關門，資格條件與截止時刻仍以官方最新原文為準。",
        "outro_prompt": "如果這幾項你剛好也在準備，或有發現漏列哪一筆近期截止獎助，歡迎留言告訴我們。",
        "outro_prompts": [
            "這幾件裡，你覺得哪個單位的核章或收件最趕？",
            "你申請時最常卡在哪份文件：推薦信、成績單，還是清寒證明？",
            "有沒有哪次差點錯過截止日？當時是卡在哪一關？",
        ],
        "hashtags": "#獎學金 #截止倒數 #OpenGSA",
    },
    "recent": {
        "label": "近期新收錄精選",
        "post_tag": "#新收錄獎助精選",
        "deadline_days": 45,
        "new_days": 14,
        "evergreen": False,
        "default_tone": "casual",
        "cta_url": SITE_URL,
        "cta_label": "近期新收錄方案完整篩選與原文對照",
        "reply_header": "最近兩週通過來源查證、值得先存的精選獎助資源：",
        "outro_tip": "實務提醒：新收錄案常在學期轉換前後開放申請，詳細資格與收件期限請點進對應來源再確認。",
        "outro_prompt": "平常都在找哪一類獎助或研究資源？歡迎留言許願，我們排優先收錄來源。",
        "outro_prompts": [
            "這批裡面哪一筆的資格條件你看不太懂？留言說是哪一條。",
            "你平常是從系網、學務處公告，還是同學口中得知獎助消息？",
            "你最缺哪一類資源：生活費、研究經費，還是出國補助？",
        ],
        "hashtags": "#獎學金 #OpenGSA",
    },
    "grad": {
        "label": "碩博研究與出國補助",
        "post_tag": "#碩博研究獎助",
        "deadline_days": 45,
        "new_days": 30,
        "evergreen": True,
        "default_tone": "casual",
        "cta_url": f"{SITE_URL}topics/phd/",
        "cta_label": "碩博研究獎助完整清單與官方來源",
        "reply_header": "碩博士班可優先評估申請的研究獎助與論文獎勵：",
        "outro_tip": "實務提醒：部分國科會或校內博士生方案有「不得兼職」或「不得重複請領」規定，送件前務必看清楚排除條款。",
        "outro_prompt": "有申請過哪一項覺得特別推薦或地雷要注意的嗎？歡迎在下面分享給學弟妹。",
        "outro_prompts": [
            "你申請研究獎助時，最花時間的是研究計畫、推薦信還是系所簽核？",
            "有沒有被「不得兼職」或「不得重複請領」卡住過？是哪種情況？",
            "你的研究經費缺口最常出現在哪裡：生活費、耗材還是開會？",
        ],
        "hashtags": "#研究所 #碩博生 #OpenGSA",
    },
    "undergrad": {
        "label": "大學部獎助與急難支持",
        "post_tag": "#大學獎助學金",
        "deadline_days": 45,
        "new_days": 30,
        "evergreen": True,
        "default_tone": "casual",
        "cta_url": SITE_URL,
        "cta_label": "大學部獎助學金全庫互動篩選與原文連結",
        "reply_header": "大學部近期可優先對照資格的獎助學金精選：",
        "outro_tip": "實務提醒：民間基金會常要求附上成績單、在學證明或推薦信，建議提前一週準備好文件，實際資格以主辦公告為準。",
        "outro_prompt": "你申請過門檻最友善的大學部獎學金是哪一個？歡迎留言補充。",
        "outro_prompts": [
            "你申請獎學金時卡過哪份文件？成績單、自傳還是推薦信？",
            "你們學校的獎學金公告最常出現在哪裡？",
            "第一次申請獎學金時，你最希望有人先告訴你什麼？",
        ],
        "hashtags": "#獎學金 #大學生 #OpenGSA",
    },
    "tools": {
        "label": "學生軟體優惠與 AI 算力",
        "post_tag": "#學生軟體與AI優惠",
        "deadline_days": 45,
        "new_days": 30,
        "evergreen": True,
        "default_tone": "casual",
        "cta_url": f"{SITE_URL}topics/ai-student-tools/",
        "cta_label": "學生軟體與 AI 算力完整清單",
        "reply_header": "學生信箱／研究身分可直接申請的免費軟體與算力：",
        "outro_tip": "小提醒：多數方案要驗證學校信箱（.edu.tw）或在學證明，部分每年需續驗一次；實際資格與免費額度仍以各家最新官網為準。",
        "outro_prompt": "如果還有哪個你覺得超划算、站上還沒收到的學生方案，歡迎留言分享，我們一起補進公開資料庫。",
        "outro_prompts": [
            "你用 .edu.tw 信箱領過哪個學生優惠最省錢？",
            "學生身分驗證時，哪一家最難過？卡在哪一步？",
            "寫論文或做專題時，哪個軟體或算力費用最讓你心痛？",
        ],
        "hashtags": "#學生優惠 #AI工具 #OpenGSA",
    },
    "overseas": {
        "label": "出國研究與會議補助",
        "post_tag": "#出國研究與會議補助",
        "deadline_days": 45,
        "new_days": 30,
        "evergreen": True,
        "default_tone": "casual",
        "cta_url": f"{SITE_URL}topics/overseas-grants/",
        "cta_label": "出國研究與國際會議補助完整專區",
        "reply_header": "出國開會、海外實習與短期研究可搭配申請的補助：",
        "outro_tip": "實務提醒：出席國際會議與海外研究補助通常要預留 4～8 週跑校內推薦與核銷流程，出發前務必先確認是否可追溯核銷。",
        "outro_prompt": "最近有準備去哪裡開會或交換嗎？哪一關經費申請最卡，歡迎聊聊。",
        "outro_prompts": [
            "出國開會最常遇到哪一關核銷痛點？收據、匯率還是登機證？",
            "從投稿被接受到補助送件，哪個單位的簽核你等最久？",
            "出國費用裡哪一項最難找到補助：機票、住宿還是註冊費？",
        ],
        "hashtags": "#國際會議 #出國研究 #OpenGSA",
    },
    "emergency": {
        "label": "急難救助與生活扶助",
        "post_tag": "#急難救助與生活扶助",
        "deadline_days": 45,
        "new_days": 30,
        "evergreen": True,
        "default_tone": "casual",
        "cta_url": f"{SITE_URL}topics/emergency-aid/",
        "cta_label": "急難救助與生活扶助方案總覽",
        "reply_header": "遇突發狀況或經濟壓力時可優先聯繫的急難與生活支持：",
        "outro_tip": "實務提醒：急難慰問與生活扶助多半為常態收件、不限固定梯次，若校內生輔組或學產基金有同時符合者，可先詢問導師或學務處窗口。",
        "outro_prompt": "如果身邊有同學需要緊急支援卻不知道窗口在哪，這篇可以先存起來備用。",
        "outro_prompts": [
            "你知道自己學校的急難救助要找哪個窗口嗎？生輔組、導師還是其他？",
            "申請急難或生活扶助時，哪份證明最難取得？",
            "給剛遇到狀況的同學一個建議，你會請他先找誰？",
        ],
        "hashtags": "#急難救助 #生活助學 #OpenGSA",
    },
    "k12": {
        "label": "國高中職與五專獎助",
        "post_tag": "#國高中職獎助學金",
        "deadline_days": 45,
        "new_days": 30,
        "evergreen": True,
        "default_tone": "casual",
        "cta_url": f"{SITE_URL}topics/k12/",
        "cta_label": "國高中職與五專獎助完整專區",
        "reply_header": "國中小、高中職與五專學生可留意申請的獎助方案：",
        "outro_tip": "實務提醒：地方政府與高職獎學金多半由學校教務／學務處統一彙辦送件，記得先問班導或註冊組校內收件截止日。",
        "outro_prompt": "家裡或身邊有需要這類資訊的弟妹與家長嗎？歡迎留言告訴我們還想查哪個縣市。",
        "outro_prompts": [
            "你們學校的獎學金是班導、註冊組還是學務處在收件？",
            "幫孩子或自己申請時，哪份證明文件最難準備？",
            "你最想查哪個縣市或哪一類學校的獎助？",
        ],
        "hashtags": "#獎學金 #高中職 #OpenGSA",
    },
    "announcement": {
        "label": "站台服務與改版公告",
        "post_tag": "#系統服務公告",
        "deadline_days": 0,
        "new_days": 0,
        "evergreen": False,
        "default_tone": "formal",
        "cta_url": SITE_URL,
        "cta_label": "正式入口與完整說明",
        "reply_header": "本次更新重點：",
        "outro_tip": "若發現資料疏漏或有新獎助來源想補充，歡迎於頁面「提供回饋／提供獎助來源」告知。",
        "outro_prompt": "",
        "hashtags": "#OpenGSA #服務更新",
    },
}

DATA_TOPICS = ("deadlines", "recent", "grad", "undergrad", "tools", "overseas", "emergency", "k12")

GRAD_CATEGORIES = {
    "phd_research",
    "outcome_award",
    "international_conference",
    "overseas_research",
    "indirect_support",
}
GRAD_TITLE_RE = re.compile(r"博士|碩士|研究生|研究所|博士候選人|千里馬|教學助理|論文獎|博班|碩班")
UNDERGRAD_ONLY_TITLE_RE = re.compile(r"大專|大學部|四技|二技|專科")
TOOL_TITLE_RE = re.compile(r"Adobe|GitHub|AWS|Google Cloud|Google AI|AI工具|青年數位工具|數位力", re.I)
NOISE_TITLE_RE = re.compile(r"最新獎助學金總表|獎助學金總表$|一覽表$|彙整表$|^教育商店$|最新消息專區$")
LEADING_INDEX_RE = re.compile(r"^\s*(?:\d{1,3}[\.．、]\s*|﹝[^﹞]{1,20}﹞\s*|【(?:課程|公告|轉知|最新消息|徵件|轉發)】\s*)")
TRAILING_SOURCE_RE = re.compile(r"\s+(?:[-｜|·]\s*(?:國立[^｜|]+|臺北市立[^｜|]+|Adobe[^｜|]*|臺北市政府青年局))$")
SHORT_CATEGORY_LABELS = {
    "living_tuition": "生活助學",
    "living_emergency": "急難支持",
    "phd_research": "博士研究",
    "outcome_award": "論文成果獎",
    "international_conference": "國際會議",
    "overseas_research": "出國研究",
    "indirect_support": "聘任獎勵",
    "research_tools": "工具算力",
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


def resolve_topic(topic="auto", as_of=None, event_schedule=None):
    """Resolve schedule/auto tokens into one concrete topic code."""
    as_of_str = as_of or taipei_today_str()
    iso_week = date.fromisoformat(as_of_str).isocalendar()[1]
    if event_schedule == "47 1 * * 1" or topic == "auto_mon":
        return MONDAY_ROTATION[(iso_week - 1) % len(MONDAY_ROTATION)]
    if event_schedule == "47 1 * * 3" or topic == "auto_wed":
        return WEDNESDAY_ROTATION[(iso_week - 1) % len(WEDNESDAY_ROTATION)]
    if event_schedule in ("47 1 * * 4", "47 1 * * 5") or topic in ("auto", "auto_fri"):
        return FRIDAY_ROTATION[(iso_week - 1) % len(FRIDAY_ROTATION)]
    if topic not in (*TOPIC_CONFIG, "all"):
        raise ValueError(f"Unsupported topic: {topic}")
    return topic


def sanitize_topic_tag(tag):
    """Return a Threads API-safe topic_tag, or "" when it cannot be sent."""
    clean = str(tag or "").strip().lstrip("#").strip()
    if len(clean) > THREADS_TOPIC_TAG_MAX_LEN or "." in clean or "&" in clean:
        return ""
    return clean


def resolve_topic_tag(topic):
    return sanitize_topic_tag(TOPIC_CONFIG.get(topic, {}).get("post_tag", "#獎助學金資訊"))


def _clean_display_title(raw_title):
    title = seo_title_core(raw_title or "")
    for _ in range(3):
        stripped = LEADING_INDEX_RE.sub("", title).strip()
        if stripped == title:
            break
        title = stripped
    title = TRAILING_SOURCE_RE.sub("", title).strip()
    title = re.sub(r"[，,\s]*收件期間[：:].*$", "", title).strip()
    title = re.sub(r"[（(]\s*截止日.*$", "", title).strip()
    title = re.sub(r"，申請時間自\d+年.*$", "", title).strip()
    title = re.sub(r"\s*申請事宜[。.]?$", "", title).strip()
    return title.rstrip("。.")


SCHOOL_ROSTER_PATH = ROOT / "data/source-expansion/university-source-inventory.json"
_PLACEHOLDER_ORGS = {"", "待查", "未確認", "unknown"}
_school_names_cache = {}


def _registrable_domain(host):
    parts = (host or "").lower().split(".")
    return ".".join(parts[-3:] if parts[-1] == "tw" else parts[-2:])


def _school_names(root=ROOT):
    """大專校院名冊：註冊網域 -> 校名。讀不到名冊就當成沒有，草稿照樣產生。"""
    key = str(root)
    if key not in _school_names_cache:
        names = {}
        try:
            rows = json.loads((Path(root) / SCHOOL_ROSTER_PATH.relative_to(ROOT)).read_text(encoding="utf-8"))
            for row in rows if isinstance(rows, list) else next((v for v in rows.values() if isinstance(v, list)), []):
                host = urlsplit(row.get("url") or "").hostname
                if host and row.get("name"):
                    names[_registrable_domain(host)] = row["name"]
        except (OSError, ValueError, AttributeError):
            names = {}
        _school_names_cache[key] = names
    return _school_names_cache[key]


def _source_label(cand, root=ROOT):
    """這筆資料是誰公告的：卡片有公告單位就用它，否則用來源網站對應的校名，再不然用網域。不猜主辦單位。"""
    announcer = (((cand.get("organizations") or {}).get("announcer") or {}).get("text") or "").strip()
    if announcer not in _PLACEHOLDER_ORGS:
        return announcer
    host = (urlsplit((cand.get("source_metadata") or {}).get("url") or "").hostname or "").lower()
    if not host:
        return ""
    school = _school_names(root).get(_registrable_domain(host))
    if school:
        return school
    bare = re.sub(r"^www\.", "", host)
    # www.edu.tw 去掉 www 只剩「edu.tw」會看不出是哪個網站，這種保留原樣。
    return host if re.fullmatch(r"(?:edu|gov|org|com|net)\.tw", bare) else bare


def _title_stem(title):
    s = re.sub(r"（[^）]*）|\([^)]*\)", "", title)
    s = re.sub(r"^(?:財團法人|社團法人|中華民國|教育部)", "", s.strip())
    s = re.sub(r"\d+|第[一二三四五六七八九十]+學?[年學期梯次屆]*|日?間?學制", "", s)
    s = re.sub(r"[\s\-－—·｜|、,，:：/]+", "", s)
    return s[:12].lower()


def _classify_card_topics(cand, clean_title):
    cat = cand.get("category") or "other"
    rk = cand.get("resource_kind") or ""
    degrees = set((cand.get("eligibility") or {}).get("degrees") or [])

    # 軟體優惠／AI 工具與算力獨立成組，不混入獎助學金主題。
    if cat == "research_tools" or rk == "tool_subscription":
        return {"tools"}

    topics = set()
    has_k12 = bool(degrees & K12_DEGREES) or bool(K12_KEYWORDS_RE.search(clean_title))
    has_higher = bool(degrees & {"undergraduate", "master", "phd"})
    has_grad = (
        cat in GRAD_CATEGORIES
        or bool(degrees & {"phd", "master"})
        or bool(GRAD_TITLE_RE.search(clean_title))
    )

    if has_k12:
        topics.add("k12")
    if cat in {"international_conference", "overseas_research"}:
        topics.add("overseas")
    if cat == "living_emergency":
        topics.add("emergency")
    if has_grad and (not has_k12 or bool(degrees & {"phd", "master"})):
        topics.add("grad")
    if cat in {"living_tuition", "living_emergency"}:
        grad_only_degrees = bool(degrees) and degrees.issubset({"phd", "master"})
        grad_only_title = bool(GRAD_TITLE_RE.search(clean_title)) and not UNDERGRAD_ONLY_TITLE_RE.search(clean_title)
        if not has_k12 and not grad_only_degrees and not grad_only_title:
            topics.add("undergrad")
        elif has_k12 and has_higher and "undergraduate" in degrees:
            topics.add("undergrad")
    elif not topics:
        topics.add("undergrad")
    return topics


def _generic_title(title):
    # 驗證、續期、發布這幾個步驟不裝套件；這條規則的模組要 bs4，所以用到才載入。
    from scripts.propose_radar_update import GENERIC_TITLE
    return bool(GENERIC_TITLE.search(title))


def collect_digest_items(
    period="weekly",
    as_of=None,
    root=ROOT,
    candidates_bundle=None,
    observations=None,
    unverified_ids=None,
    topic="all",
    max_items=5,
):
    """Collect verified programmes filtered and deduplicated by topic and period."""
    if period not in PERIOD_CONFIG:
        raise ValueError(f"Unsupported period: {period}")
    resolved_topic = resolve_topic(topic, as_of=as_of) if topic in ("auto", "auto_mon", "auto_wed", "auto_fri") else topic
    if resolved_topic not in (*DATA_TOPICS, "all"):
        raise ValueError(f"Unsupported data topic: {resolved_topic}")

    cfg = PERIOD_CONFIG[period]
    tcfg = TOPIC_CONFIG.get(resolved_topic, {})
    as_of_str = as_of or taipei_today_str()
    as_of_date = date.fromisoformat(as_of_str)
    dl_days = tcfg.get("deadline_days", cfg["deadline_days"]) if resolved_topic != "all" else cfg["deadline_days"]
    new_days = tcfg.get("new_days", cfg["new_days"]) if resolved_topic != "all" else cfg["new_days"]
    new_since = as_of_date - timedelta(days=new_days)
    deadline_until = as_of_date + timedelta(days=dl_days)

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
        raw_title = cand.get("title") or slug_map[cid]
        clean_title = _clean_display_title(raw_title)
        if NOISE_TITLE_RE.search(clean_title) or NOISE_TITLE_RE.search(raw_title):
            continue
        card_topics = _classify_card_topics(cand, clean_title)
        if resolved_topic not in ("all", "deadlines", "recent") and resolved_topic not in card_topics:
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
                "title": clean_title,
                "stem": _title_stem(clean_title),
                "source": _source_label(cand, root),
                "category": cand.get("category") or "other",
                "category_label": CATEGORY_LABELS.get(cand.get("category"), "獎助"),
                "short_label": SHORT_CATEGORY_LABELS.get(cand.get("category"), "獎助"),
                "scope": cand.get("scope") or "nationwide",
                "topics": set(card_topics),
                "url": f"{SITE_URL}p/{slug}/",
                "deadlines": set(),
                "latest_observed": None,
            },
        )
        slot["deadlines"].update(deadlines)
        slot["topics"].update(card_topics)
        if len(clean_title) > len(slot["title"]) and len(clean_title) <= 36:
            slot["title"] = clean_title
        if obs_date and (slot["latest_observed"] is None or obs_date > slot["latest_observed"]):
            slot["latest_observed"] = obs_date

    pool = []
    expiring = []
    new_items = []
    for slot in grouped.values():
        earliest_dl = min(slot["deadlines"]) if slot["deadlines"] else None
        is_new = bool(slot["latest_observed"] and new_since <= slot["latest_observed"] <= as_of_date)
        item = {
            "slug": slot["slug"],
            "title": slot["title"],
            "stem": slot["stem"],
            "source": slot["source"],
            "generic_title": _generic_title(slot["title"]),
            "category": slot["category"],
            "category_label": slot["category_label"],
            "short_label": slot["short_label"],
            "scope": slot["scope"],
            "topics": sorted(slot["topics"]),
            "url": slot["url"],
            "deadline": earliest_dl,
            "observed_date": slot["latest_observed"].isoformat() if slot["latest_observed"] else None,
            "is_new": is_new,
        }
        pool.append(item)
        if earliest_dl:
            expiring.append(item)
        if is_new:
            new_items.append(item)

    expiring.sort(key=lambda x: (x["deadline"], x["scope"] != "nationwide", x["title"], x["slug"]))
    new_items.sort(key=lambda x: (x["observed_date"], x["scope"] == "nationwide", x["title"], x["slug"]))
    new_items.reverse()
    new_only = [item for item in new_items if not item["deadline"]]

    # 挑選精選項目：期限迫近優先 -> 全國性優先於單校 -> 近期更新 -> 依週次輪播常青項目。
    evergreen = bool(tcfg.get("evergreen"))
    if resolved_topic == "deadlines":
        candidates_pool = list(expiring)
    elif resolved_topic == "recent":
        candidates_pool = list(new_items)
    else:
        candidates_pool = list(pool)
    candidates_pool.sort(
        key=lambda x: (
            # 標題看不出是哪個方案的列表頁排最後，有明確名稱的方案先上。
            1 if x["generic_title"] else 0,
            0 if x["deadline"] else 1,
            x["deadline"] or "9999-99-99",
            0 if (resolved_topic == "grad" and x["category"] in GRAD_CATEGORIES) else 1,
            0 if x["scope"] == "nationwide" else 1,
            0 if x["is_new"] else 1,
            -(date.fromisoformat(x["observed_date"]).toordinal() if x["observed_date"] else 0),
            x["slug"],
        )
    )
    deduped = []
    seen_stems = set()
    for item in candidates_pool:
        # 不同單位的同名方案（各校的「急難慰助金」）是不同方案，但一則貼文裡同名只列一個。
        stem = item["stem"] or item["slug"]
        if stem in seen_stems:
            continue
        seen_stems.add(stem)
        deduped.append(item)

    if evergreen and len(deduped) > max_items:
        # 保留有近期截止日的項目，其餘依 ISO 週次輪替精選，讓常青主題（如軟體優惠）每期不重複。
        urgent = [x for x in deduped if x["deadline"]][:max_items]
        rest = [x for x in deduped if x not in urgent]
        need = max_items - len(urgent)
        if rest and need > 0:
            iso_week = as_of_date.isocalendar()[1]
            offset = ((iso_week - 1) * need) % len(rest)
            rotated = rest[offset:] + rest[:offset]
            featured = urgent + rotated[:need]
        else:
            featured = urgent[:max_items]
    else:
        featured = deduped[:max_items]

    return {
        "schema_version": "threads-digest-2",
        "topic": resolved_topic,
        "topic_label": tcfg.get("label", "獎助動態"),
        "topic_tag": resolve_topic_tag(resolved_topic),
        "tone": tcfg.get("default_tone", "casual"),
        "period": period,
        "period_label": cfg["label"],
        "as_of": as_of_str,
        "new_window_days": new_days,
        "deadline_window_days": dl_days,
        "total_verified_programmes": len(grouped),
        "total_topic_programmes": len(grouped),
        "expiring_count": len(expiring),
        "new_count": len(new_items),
        "expiring": expiring,
        "new_items": new_only,
        "featured": featured,
    }


def collect_digest_with_fallback(
    period="weekly",
    as_of=None,
    root=ROOT,
    candidates_bundle=None,
    observations=None,
    unverified_ids=None,
    topic="deadlines",
    max_items=5,
    allow_deadline_fallback=False,
):
    """Collect digest items; when deadlines is empty and fallback enabled, switch the whole thread to recent -> tools."""
    resolved = resolve_topic(topic, as_of=as_of) if topic in ("auto", "auto_mon", "auto_wed", "auto_fri") else topic
    if candidates_bundle is None or observations is None:
        from scripts.build_site import load_full_library

        candidates_bundle, observations = load_full_library(root)
    digest = collect_digest_items(
        period=period,
        as_of=as_of,
        root=root,
        candidates_bundle=candidates_bundle,
        observations=observations,
        unverified_ids=unverified_ids,
        topic=resolved,
        max_items=max_items,
    )
    if resolved == "deadlines" and allow_deadline_fallback and not digest["featured"]:
        for fb_topic in ("recent", "tools"):
            fb = collect_digest_items(
                period=period,
                as_of=as_of,
                root=root,
                candidates_bundle=candidates_bundle,
                observations=observations,
                unverified_ids=unverified_ids,
                topic=fb_topic,
                max_items=max_items,
            )
            if fb["featured"]:
                fb["fallback_from"] = "deadlines"
                return fb
    return digest


def _source_for_line(item):
    """標題已經寫出單位名稱就不重複。"""
    source = item.get("source") or ""
    title = item.get("title") or ""
    if not source or source in title:
        return ""
    # 來源只剩網域時，標題已經有品牌名（microsoft.com 對「Microsoft Office 365」）就不重複。
    if re.fullmatch(r"[a-z0-9.-]+", source):
        brand = max(source.split(".")[:-1] or [source], key=len)
        if len(brand) >= 4 and brand in title.lower():
            return ""
    return source


def _format_casual_item_line(item, index=None, max_title_len=52):
    source = _source_for_line(item)
    if item.get("deadline"):
        mm_dd = item["deadline"][5:].replace("-", "/")
        meta = f"⏰ {mm_dd} 截止" + (f"｜{source}" if source else "")
    elif source:
        meta = f"▸ {source}｜{item.get('short_label') or '獎助'}"
    elif item.get("scope") in ("ntu", "local"):
        meta = "▸ 校內／地方" if item.get("scope") == "local" else "▸ 校內方案"
    else:
        meta = f"▸ {item.get('short_label') or '獎助'}"
    title = item["title"]
    if len(title) > max_title_len:
        title = title[: max_title_len - 1].rstrip(" 　·｜-") + "…"
    head = f"{index}. {title}" if index is not None else f"• {title}"
    return f"{head}\n{meta}"


def _format_formal_item_line(item, max_line_len=140):
    tag = f"{item['deadline']} 截止" if item.get("deadline") else (item.get("short_label") or "獎助")
    prefix = f"• {tag}｜"
    source = _source_for_line(item)
    suffix = (f"（{source}）" if source else "") + f"\n{item['url']}"
    avail = max(12, max_line_len - len(prefix) - len(suffix))
    title = item["title"]
    if len(title) > avail:
        title = title[: avail - 1].rstrip(" 　·｜-") + "…"
    return f"{prefix}{title}{suffix}"


def _pack_lines_into_posts(header, lines, max_chars, max_posts, separator="\n\n"):
    if not lines:
        return []
    posts = []
    idx = 0
    while idx < len(lines) and len(posts) < max_posts:
        part_header = (header if not posts else f"{header}（續）") if header else ""
        current = part_header
        while idx < len(lines):
            if current == part_header:
                candidate = f"{part_header}\n\n{lines[idx]}" if part_header else lines[idx]
            else:
                candidate = f"{current}{separator}{lines[idx]}"
            if len(candidate) <= max_chars:
                current = candidate
                idx += 1
            else:
                break
        if current == part_header:
            trimmed = lines[idx][: max(20, max_chars - len(part_header) - 2)]
            current = f"{part_header}\n\n{trimmed}" if part_header else trimmed
            idx += 1
        posts.append(current)
    return posts


def _post_prefix(topic):
    post_tag = TOPIC_CONFIG.get(topic, {}).get("post_tag", "#獎助學金資訊")
    return f"[OpenGSA] {post_tag}"


def _topic_variant_index(topic, as_of_str):
    """Return per-topic occurrence index so scheduled rotation cycles through all copy variants."""
    iso_week = date.fromisoformat(as_of_str or taipei_today_str()).isocalendar()[1]
    if topic in WEDNESDAY_ROTATION:
        return (iso_week - 1) // len(WEDNESDAY_ROTATION)
    return iso_week - 1


def _casual_intro(digest, shown_count):
    """主文：第一句就是鉤子（不放識別首行），接著直接列前幾項，因為回覆的觀看只有主文的一到兩成。"""
    topic = digest.get("topic") or "all"
    total = digest.get("total_topic_programmes", 0)
    expiring = digest.get("expiring_count", 0)
    as_of_str = digest.get("as_of") or taipei_today_str()
    variant = _topic_variant_index(topic, as_of_str)
    n = shown_count

    hooks = {
        "deadlines": [
            f"這 {expiring} 筆獎助快截止了，你送件了嗎？\n\n校內收件通常比公告早，今天就去問系辦。最近的 {n} 筆：",
            f"再拖就沒了。{expiring} 筆獎助 30 天內截止。\n\n推薦信和核章最花時間，現在開始還來得及。先看這 {n} 筆：",
            f"推薦信還沒開口要？{expiring} 筆獎助正在倒數。\n\n要別人簽名的文件先處理，其他的最後一天也能補。最近的 {n} 筆：",
            f"公告寫的截止日，不一定是你的截止日。\n\n校內常常提早收件，{expiring} 筆快到期的我排好了。這 {n} 筆先查：",
        ],
        "recent": [
            f"這 {n} 筆獎助剛公告，知道的人還不多。\n\n趁還不用趕件，先看自己符不符合：",
            f"每次看到獎學金都剛好截止？這次換你先知道。\n\n最近兩週新收錄的 {n} 筆：",
            f"獎助公告散在幾十個網站，你不可能每個都逛。\n\n我逛完了，這兩週新增的 {n} 筆在這裡：",
            f"新公告的獎助，早看的人準備時間最多。\n\n這兩週剛收錄的 {n} 筆：",
        ],
        "grad": [
            f"研究生的獎助，沒有人會主動通知你。\n\n碩博能申請的我整理了 {total} 筆。你沒看過的大概在這 {n} 筆裡：",
            f"每個月只靠助理費過活？\n\n還有 {total} 筆碩博獎助你可能沒申請過。先看這 {n} 筆：",
            f"找到獎學金，才發現不能兼領，白忙一場。\n\n{total} 筆碩博獎助我都附了原文，申請前先看排除條款。這 {n} 筆先對：",
            f"你的指導教授不會轉寄每一則獎助公告。\n\n所以我整理了 {total} 筆碩博能申請的。這 {n} 筆先看：",
        ],
        "undergrad": [
            f"成績不是前幾名，也有獎學金可以拿。你申請過嗎？\n\n大學部能申請的有 {total} 筆，這 {n} 筆不只看成績：",
            f"獎學金不會自己來找你。\n\n學校沒轉發的還有很多，大學部能申請的我整理了 {total} 筆。先看這 {n} 筆：",
            f"一份成績單加一份自傳，可以投好幾筆獎學金。你投了幾筆？\n\n大學部能申請的 {total} 筆裡，這 {n} 筆先看：",
            f"打工一個月的錢，一筆獎學金就有了。你卻沒申請？\n\n大學部能申請的 {total} 筆，先看這 {n} 筆：",
        ],
        "tools": [
            f"你的學校信箱可以免費領軟體和 GPU 額度，你領了嗎？\n\n學生身分就能拿的我查到 {total} 個，很多人到畢業都不知道。先講 {n} 個：",
            f"還在自己刷卡訂閱軟體？先停一下。\n\n學生身分能免費或打折的有 {total} 個。這 {n} 個最常被漏掉：",
            f"畢業那天，學生優惠就失效了。\n\n你現在還能領的有 {total} 個，沒領就是放著過期。先看這 {n} 個：",
            f"跑實驗的算力費，為什麼要自己出？\n\n{total} 個學生軟體和算力方案，來源我都查過了。這 {n} 個先領：",
        ],
        "overseas": [
            f"論文被國際研討會接受了，機票錢卻還沒著落？先別急著自費。\n\n出國補助我整理了 {total} 筆，這 {n} 筆先看：",
            f"出國開會的補助多半要出發前送件，回國才想到就晚了。\n\n{total} 筆出國補助，這 {n} 筆現在就能準備：",
            f"註冊費加機票就是好幾萬，你打算全部自己付嗎？\n\n先看這 {n} 筆出國補助，站上一共 {total} 筆：",
            f"指導教授沒有經費，不代表你不能出國發表。\n\n能自己申請的出國補助有 {total} 筆，先看這 {n} 筆：",
        ],
        "emergency": [
            f"家裡突然出事、這個月生活費斷了，先不要想休學。\n\n急難和生活補助有 {total} 筆可以申請，這 {n} 筆先看：",
            f"急難救助不用等到走投無路才申請。\n\n有狀況就可以問，{total} 筆裡先看這 {n} 筆：",
            f"缺錢這件事，很多人不好意思開口問。\n\n所以我直接整理好了，{total} 筆急難和生活補助，先看這 {n} 筆：",
            f"急難補助最怕的是不知道有、或太晚才問。\n\n先把這 {n} 筆存起來，站上一共 {total} 筆：",
        ],
        "k12": [
            f"家裡有國高中生？這些獎助學校不一定會通知。\n\n國高中職能申請的有 {total} 筆，先看這 {n} 筆：",
            f"國高中的獎助多半由學校統一送件，校內截止更早。\n\n現在就問導師，先看這 {n} 筆，站上一共 {total} 筆：",
            f"獎學金不是只看段考名次。\n\n有的看家境、才藝或家裡突然的變故，國高中職能申請的 {total} 筆裡先看這 {n} 筆：",
            f"國高中也有獎學金，只是很少人知道要去哪裡找。\n\n我整理了 {total} 筆，先看這 {n} 筆：",
        ],
    }
    choices = hooks.get(topic) or [f"這 {n} 筆獎助的來源我都查過了，先看："]
    parts = [choices[variant % len(choices)]]

    featured = list(digest.get("featured") or [])
    picks = []
    for item in featured[:INTRO_ITEM_COUNT]:
        title = item["title"] if len(item["title"]) <= 30 else item["title"][:29].rstrip(" 　·｜-") + "…"
        source = _source_for_line(item)
        picks.append(f"▸ {title}" + (f"（{source}）" if source else ""))
    if picks:
        parts.append("\n".join(picks))
    if topic != "deadlines":
        soon = (date.fromisoformat(as_of_str) + timedelta(days=7)).isoformat()
        urgent = sum(1 for item in featured if item.get("deadline") and as_of_str <= item["deadline"] <= soon)
        if urgent:
            parts.append(f"⏰ 其中 {urgent} 筆 7 天內截止。")
    return "\n\n".join(parts)


def _casual_outro(digest, tcfg):
    topic = digest.get("topic") or "all"
    total = digest.get("total_topic_programmes", 0)
    primary_url = tcfg.get("cta_url", SITE_URL)
    cta_label = tcfg.get("cta_label", "完整清單與官方原文連結")
    tip = tcfg.get("outro_tip") or "實務提醒：申請資格與實際截止日仍以主辦單位最新官網公告為準。"
    prompts = tcfg.get("outro_prompts")
    if prompts:
        variant = _topic_variant_index(topic, digest.get("as_of") or taipei_today_str())
        prompt = prompts[variant % len(prompts)]
    else:
        prompt = tcfg.get("outro_prompt") or "歡迎留言補充漏列的公開來源或分享申請經驗。"

    if topic in ("deadlines", "recent"):
        head = f"[OpenGSA] {cta_label}：\n{primary_url}"
    else:
        head = f"[OpenGSA] {cta_label}（共 {total} 筆）：\n{primary_url}"

    return f"{head}\n\n{tip}\n\n{prompt}"


def build_announcement_posts(announcement, max_chars=THREADS_SOFT_CHAR_LIMIT):
    """Build a formal service/release announcement thread (2-3 posts, <= 500 chars each)."""
    title = str((announcement or {}).get("title") or "").strip()
    summary = str((announcement or {}).get("summary") or "").strip()
    highlights = [str(h).strip() for h in ((announcement or {}).get("highlights") or []) if str(h).strip()]
    cta_url = str((announcement or {}).get("cta_url") or SITE_URL).strip()
    as_of = str((announcement or {}).get("as_of") or taipei_today_str()).strip()
    if not title and not summary and not highlights:
        return []

    max_chars = min(int(max_chars), THREADS_HARD_CHAR_LIMIT - 20)
    intro_parts = [f"{_post_prefix('announcement')}｜{as_of}"]
    if title:
        intro_parts.append(title)
    if summary:
        intro_parts.extend(["", summary])
    intro = "\n".join(intro_parts)
    if len(intro) > THREADS_HARD_CHAR_LIMIT:
        intro = intro[: THREADS_HARD_CHAR_LIMIT - 1] + "…"

    body_posts = []
    if highlights:
        lines = [f"• {h}" for h in highlights]
        body_posts = _pack_lines_into_posts("本次更新重點：", lines, max_chars=max_chars, max_posts=MAX_POSTS_PER_RUN - 2)

    outro = (
        f"正式入口與完整說明：{cta_url}\n"
        "若發現資料疏漏或有新獎助來源想補充，歡迎於頁面「提供回饋／提供獎助來源」告知。\n\n"
        "#OpenGSA #服務更新"
    )
    if len(outro) > THREADS_HARD_CHAR_LIMIT:
        outro = outro[: THREADS_HARD_CHAR_LIMIT - 1] + "…"
    return [intro, *body_posts, outro][:MAX_POSTS_PER_RUN]


def build_thread_posts(digest, max_chars=THREADS_SOFT_CHAR_LIMIT, tone=None, announcement=None):
    """Build a 2-4 post Threads thread (casual senior-student tone by default, or formal bulletin)."""
    topic = (digest or {}).get("topic") or "all"
    effective_tone = tone or (digest or {}).get("tone") or TOPIC_CONFIG.get(topic, {}).get("default_tone", "casual")
    if topic == "announcement" or announcement is not None:
        return build_announcement_posts(announcement, max_chars=max_chars)

    max_chars = min(int(max_chars), THREADS_HARD_CHAR_LIMIT - 20)
    featured = list((digest or {}).get("featured") or [])
    if not featured:
        featured = (list((digest or {}).get("expiring") or []) + list((digest or {}).get("new_items") or []))[:5]
    if not featured:
        return []

    tcfg = TOPIC_CONFIG.get(topic, TOPIC_CONFIG["undergrad"])
    if effective_tone == "formal":
        intro = (
            f"{_post_prefix(topic)}｜{digest['as_of']}\n"
            f"整理通過公開來源查證的重點方案（精選 {len(featured)}/{digest.get('total_topic_programmes', len(featured))} 筆）：\n"
            f"主題清單：{tcfg['cta_url']}"
        )
        lines = [_format_formal_item_line(item) for item in featured]
        body_posts = _pack_lines_into_posts("📋 精選方案與站內專頁", lines, max_chars=max_chars, max_posts=MAX_POSTS_PER_RUN - 2)
        outro = (
            "📌 提醒：以上皆整理自公開簡章與公告，申請資格與實際截止日請以主辦單位最新原文為準。\n\n"
            f"全庫互動篩選：{SITE_URL}\n"
            f"{tcfg['hashtags']}"
        )
    else:
        intro = _casual_intro(digest, len(featured))
        lines = [_format_casual_item_line(item, index=idx) for idx, item in enumerate(featured, 1)]
        reply_header = tcfg.get("reply_header", "本期整理項目如下：")
        body_posts = _pack_lines_into_posts(reply_header, lines, max_chars=max_chars, max_posts=MAX_POSTS_PER_RUN - 2)
        outro = _casual_outro(digest, tcfg)

    if len(intro) > THREADS_HARD_CHAR_LIMIT:
        intro = intro[: THREADS_HARD_CHAR_LIMIT - 1] + "…"
    if len(outro) > THREADS_HARD_CHAR_LIMIT:
        outro = outro[: THREADS_HARD_CHAR_LIMIT - 1] + "…"

    posts = [intro, *body_posts, outro][:MAX_POSTS_PER_RUN]
    for idx, text in enumerate(posts):
        if len(text) > THREADS_HARD_CHAR_LIMIT:
            raise ValueError(f"Post {idx + 1} exceeds Threads {THREADS_HARD_CHAR_LIMIT} char limit: {len(text)}")
    return posts


def extract_posts_from_issue_markdown(markdown_text):
    """Extract edited ```text ... ``` post blocks from a HITL review GitHub Issue body."""
    blocks = re.findall(r"```text\r?\n(.*?)\r?\n```", str(markdown_text or ""), flags=re.DOTALL)
    posts = [b.strip() for b in blocks if b.strip()]
    if not posts:
        raise ValueError("Issue body contains no ```text ... ``` blocks")
    if len(posts) > MAX_POSTS_PER_RUN + 1:
        raise ValueError(f"Issue contains too many posts ({len(posts)} > {MAX_POSTS_PER_RUN + 1})")
    for idx, text in enumerate(posts, 1):
        if len(text) > THREADS_HARD_CHAR_LIMIT:
            raise ValueError(f"Post {idx} exceeds Threads {THREADS_HARD_CHAR_LIMIT} char limit ({len(text)})")
    return posts


def extract_topic_tag_from_issue_markdown(markdown_text):
    """Read the reviewer-editable topic tag; older drafts fall back to the topic key."""
    text = str(markdown_text or "")
    tag = re.search(r"^- Threads 主題標籤：`([^`\r\n]+)`", text, flags=re.MULTILINE)
    if tag:
        return sanitize_topic_tag(tag.group(1))
    topic = re.search(r"^- 主題：`([^`\r\n]+)`", text, flags=re.MULTILINE)
    return resolve_topic_tag(topic.group(1)) if topic else ""


def draft_issue_markdown(digest, posts, publish_result=None):
    topic = digest.get("topic", "all")
    topic_label = digest.get("topic_label") or TOPIC_CONFIG.get(topic, {}).get("label", digest.get("period_label", ""))
    tone = digest.get("tone", "casual")
    topic_tag = sanitize_topic_tag(digest.get("topic_tag")) or resolve_topic_tag(topic)
    lines = [
        f"# Threads 草稿審核｜{topic_label}（{digest['as_of']}）",
        "",
        f"- 主題：`{topic}`（{topic_label}）· 語氣：`{tone}` · 基準日：`{digest['as_of']}`",
        *([f"- Threads 主題標籤：`{topic_tag}`"] if topic_tag else []),
        f"- 篩選摘要：主題總收錄 `{digest.get('total_topic_programmes', 0)}` 項 · 近期截止 `{digest.get('expiring_count', 0)}` 項 · 新增／更新 `{digest.get('new_count', 0)}` 項",
        f"- 狀態：{'待審核發布（共 ' + str(len(posts)) + ' 則）' if posts else '本期無符合項目，略過不發'}",
        "- 寫法提示：第 1 則的第一句是鉤子。有自己的經驗（申請過、被拒過、自費過）就加一兩句，比任何句型都有用；沒有就照發。",
        "- 審核操作：可直接編輯下方 ` ```text ` 區塊文字；確認無誤後加上 **`threads-approved`** 標籤即自動送發至 Threads，若不發則直接關閉 Issue。",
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
    topic_tag=None,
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

    clean_tag = sanitize_topic_tag(topic_tag)
    published_ids = []
    parent_id = None
    for idx, text in enumerate(posts):
        create_params = {
            "media_type": "TEXT",
            "text": text,
            "access_token": access_token,
        }
        if clean_tag:
            create_params["topic_tag"] = clean_tag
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
    return {"published": True, "reason": "ok", "post_ids": published_ids, "topic_tag": clean_tag or None}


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
    # 成效彙整要讀貼文觀看數，需要 threads_manage_insights 權限；這裡只讀不寫，讀不到不算驗證失敗。
    insights_req = urllib.request.Request(
        f"{THREADS_GRAPH_BASE}/{user_segment}/threads_insights?"
        + urllib.parse.urlencode({"metric": "views", "access_token": token}),
        headers={"User-Agent": "OpenGSA-Threads/0.1 (+https://github.com/matt-ye/opengsa)"},
        method="GET",
    )
    try:
        with transport(insights_req, timeout=DEFAULT_TIMEOUT_SECONDS) as resp:
            result["insights_access"] = "data" in json.loads(resp.read().decode("utf-8"))
    except Exception:
        result["insights_access"] = False
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--period", choices=tuple(PERIOD_CONFIG), default="weekly")
    parser.add_argument("--topic", choices=("auto", "auto_mon", "auto_wed", "auto_fri", *TOPIC_CONFIG, "all"), default="deadlines")
    parser.add_argument("--allow-deadline-fallback", action="store_true", help="deadlines 為 0 筆時整串自動改發 recent／tools")
    parser.add_argument("--tone", choices=("casual", "formal"), default=None)
    parser.add_argument("--as-of", default=None, help="基準日 YYYY-MM-DD（預設臺北今日）")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--verify-auth", action="store_true", help="只驗證 OPENGSA_THREADS_USER_ID 與 OPENGSA_THREADS_ACCESS_TOKEN 是否有效（不發文）")
    parser.add_argument("--publish", action="store_true", help="使用環境變數憑證發布至 Meta Threads")
    parser.add_argument("--publish-from-issue-file", type=Path, default=None, help="從 HITL 審核通過的 Issue Markdown 檔擷取 ```text 區塊並發布")
    parser.add_argument("--refresh-token", action="store_true", help="刷新 60 天 Threads 長效權杖")
    parser.add_argument("--token-output-file", type=Path, default=None, help="僅供自動化輪換 Secret 時寫入新權杖")
    parser.add_argument("--announcement-title", default="", help="announcement 主題標題")
    parser.add_argument("--announcement-summary", default="", help="announcement 主題摘要")
    parser.add_argument("--announcement-highlight", action="append", default=[], help="announcement 更新重點（可重複傳入）")
    parser.add_argument("--announcement-url", default=SITE_URL, help="announcement 導流網址")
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

    if args.publish_from_issue_file:
        body = Path(args.publish_from_issue_file).read_text(encoding="utf-8")
        posts = extract_posts_from_issue_markdown(body)
        user_id = os.environ.get("OPENGSA_THREADS_USER_ID", "").strip()
        token = os.environ.get("OPENGSA_THREADS_ACCESS_TOKEN", "").strip()
        topic_tag = extract_topic_tag_from_issue_markdown(body)
        publish_result = publish_thread(posts, user_id, token, topic_tag=topic_tag)
        print(json.dumps({"posts": len(posts), **publish_result}, ensure_ascii=False))
        sys.exit(0 if publish_result.get("published") else 1)

    as_of_str = args.as_of or taipei_today_str()
    resolved_topic = resolve_topic(args.topic, as_of=as_of_str) if args.topic in ("auto", "auto_mon", "auto_wed", "auto_fri") else args.topic
    if resolved_topic == "announcement":
        highlights = [h.strip() for h in args.announcement_highlight if str(h).strip()]
        ann = {
            "title": args.announcement_title.strip(),
            "summary": args.announcement_summary.strip(),
            "highlights": highlights,
            "cta_url": args.announcement_url.strip() or SITE_URL,
            "as_of": as_of_str,
        }
        digest = {
            "schema_version": "threads-digest-2",
            "topic": "announcement",
            "topic_label": TOPIC_CONFIG["announcement"]["label"],
            "topic_tag": resolve_topic_tag(resolved_topic),
            "tone": args.tone or "formal",
            "period": args.period,
            "period_label": PERIOD_CONFIG[args.period]["label"],
            "as_of": as_of_str,
            "new_window_days": 0,
            "deadline_window_days": 0,
            "total_verified_programmes": 0,
            "total_topic_programmes": 0,
            "expiring_count": 0,
            "new_count": 0,
            "expiring": [],
            "new_items": [],
            "featured": [],
        }
        posts = build_thread_posts(digest, tone=digest["tone"], announcement=ann)
    else:
        digest = collect_digest_with_fallback(
            period=args.period,
            as_of=as_of_str,
            root=ROOT,
            topic=resolved_topic,
            allow_deadline_fallback=args.allow_deadline_fallback,
        )
        if args.tone:
            digest["tone"] = args.tone
        posts = build_thread_posts(digest, tone=digest["tone"])

    publish_result = {"published": False, "reason": "draft_only", "post_ids": []}
    if args.publish:
        user_id = os.environ.get("OPENGSA_THREADS_USER_ID", "").strip()
        token = os.environ.get("OPENGSA_THREADS_ACCESS_TOKEN", "").strip()
        publish_result = publish_thread(
            posts, user_id, token, topic_tag=digest.get("topic_tag") or resolve_topic_tag(digest["topic"])
        )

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
                "topic": digest["topic"],
                "topic_tag": digest.get("topic_tag") or resolve_topic_tag(digest["topic"]),
                "tone": digest["tone"],
                "period": digest["period"],
                "as_of": digest["as_of"],
                "expiring": digest["expiring_count"],
                "new": digest["new_count"],
                "featured": len(digest.get("featured") or []),
                "posts": len(posts),
                "published": publish_result["published"],
                "reason": publish_result["reason"],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
