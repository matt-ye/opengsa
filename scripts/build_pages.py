"""方案實體頁、方案索引、sitemap 與 robots.txt。

首頁的方案清單由 JS 從內嵌 JSON 畫出來，不執行 JS 的爬蟲讀不到任何一筆方案。
這裡替每個方案輸出一張實體 HTML，首頁另輸出一份純 HTML 索引連到它們。
頁面只呈現資料裡已有的內容，每頁都列出官方來源；未經來源查證的方案照樣上架，但要標示。
"""
from collections import Counter
from html import escape
import json
import re
from urllib.parse import urlparse

CATEGORY_LABELS = {
    "living_tuition": "生活／學費",
    "living_emergency": "急難支持",
    "phd_research": "博士研究",
    "outcome_award": "成果獎",
    "international_conference": "國際會議",
    "overseas_research": "境外研究",
    "indirect_support": "聘任入口",
    "research_tools": "研究工具／算力",
}
DEGREE_LABELS = {
    "phd": "博士生",
    "master": "碩士生",
    "undergraduate": "大學部／大專",
    "senior_high": "高中職／五專",
    "junior_high": "國中",
    "elementary": "國小",
    "preschool": "幼兒",
    "bachelor": "大學生",
    "k12": "中小學生",
}
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
K12_DEGREES = {"preschool", "elementary", "junior_high", "senior_high", "k12"}
K12_KEYWORDS_RE = re.compile(r"幼兒園|教保|國小|國民小學|國中|國民中學|高中|高職|高級中等|五專|中小學|學產基金")

TOPIC_HUBS = (
    {
        "id": "phd",
        "path": "topics/phd",
        "label": "博士研究與成果獎助",
        "title": "博士研究與成果獎助總覽",
        "description": "彙整臺灣博士班研究獎助、論文撰寫獎勵、博士候選人培育及研究成果獎，附官方來源連結。",
    },
    {
        "id": "ai-student-tools",
        "path": "topics/ai-student-tools",
        "label": "AI 學術算力與學生工具",
        "title": "AI 學術算力與學生工具總覽",
        "description": "彙整學生與研究人員可用的免費 AI 開發工具、雲端研究算力配額、校園授權與青年 AI 補助。",
    },
    {
        "id": "overseas-grants",
        "path": "topics/overseas-grants",
        "label": "出國研究與國際會議",
        "title": "出國研究與國際會議獎助總覽",
        "description": "彙整博士生赴國外研究、千里馬計畫、國際研討會差旅補助與海外交流獎助方案與官方來源。",
    },
    {
        "id": "k12",
        "path": "topics/k12",
        "label": "K-12 國中小與高中職獎助",
        "title": "K-12 國中小與高中職獎助總覽",
        "description": "彙整幼兒園、國小、國中、高中職與五專學生可申請的法定補助、學產基金及民間公益獎助學金。",
    },
    {
        "id": "emergency-aid",
        "path": "topics/emergency-aid",
        "label": "急難救助與生活扶助",
        "title": "急難救助與生活扶助方案總覽",
        "description": "彙整各部會、縣市政府與大專校院學生急難慰助、學產基金急難補助及弱勢生活扶助方案。",
    },
    {
        "id": "upcoming",
        "path": "deadlines/upcoming",
        "label": "近期申請截止獎助",
        "title": "近期申請截止獎助清單",
        "description": "依已知官方日期排序目前尚未截止的各級獎助學金、研究補助與工具方案，申請前請查對來源。",
    },
)


def programme_slugs(opportunities):
    """方案網址代號。candidate_id 帶來源版本雜湊，來源一改版就會換，不能當網址；
    opportunity_id 是方案的語意代號。同一個 opportunity_id 的卡（例如同一方案的法規與網頁、
    或兩條申請路徑）共用一頁，2026-11-18 使用者決定。"""
    slugs, owner = {}, {}
    for o in opportunities:
        slug = re.sub(r"[^a-z0-9-]+", "-", o["opportunity_id"].lower()).strip("-")
        if not SLUG_RE.match(slug):
            raise ValueError(f"Unusable programme slug: {o['id']}")
        if owner.setdefault(slug, o["opportunity_id"]) != o["opportunity_id"]:
            raise ValueError(f"Different opportunity_ids map to one slug: {slug}")
        slugs[o["id"]] = slug
    return slugs


def group_title(cards):
    """一頁多卡時的方案名稱：標題都相同就用它；不同就取共同前綴，太短才退回第一張。"""
    names = [c["title"] for c in cards]
    if len(set(names)) == 1:
        return names[0]
    prefix = names[0]
    for n in names[1:]:
        while not n.startswith(prefix):
            prefix = prefix[:-1]
    prefix = prefix.rstrip("（(｜|-－ 　")
    return prefix if len(prefix) >= 6 else names[0]


def programme_groups(opportunities, slugs):
    """slug → 該頁的卡，依 candidate_id 排序，順序穩定。"""
    groups = {}
    for o in sorted(opportunities, key=lambda x: x["id"]):
        groups.setdefault(slugs[o["id"]], []).append(o)
    return groups


def _refs(value):
    """Collects every {"source": ...} reference inside a record, in reading order."""
    found = []
    if isinstance(value, dict):
        if isinstance(value.get("source"), str):
            found.append(value["source"])
        for v in value.values():
            found.extend(_refs(v))
    elif isinstance(value, list):
        for v in value:
            found.extend(_refs(v))
    return found


def first_source(opportunity):
    refs = _refs(opportunity)
    return refs[0] if refs else None


def programme_sources(opportunity, sources_by_id):
    seen, out = set(), []
    for sid in _refs(opportunity):
        src = sources_by_id.get(sid)
        if sid in seen or not src or not str(src.get("url", "")).startswith(("https://", "http://")):
            continue
        seen.add(sid)
        out.append(src)
    return out


def _text(field):
    return (field or {}).get("text") if isinstance(field, dict) else None


def _row(label, value):
    return f"<dt>{escape(label)}</dt><dd>{escape(value)}</dd>" if value else ""


def page_description(o, title=None):
    category = CATEGORY_LABELS.get(o.get("category"), "獎助")
    who = _text(o.get("eligibility", {}).get("identity")) or ""
    text = f"{title or o['title']}（{category}）。{who}"
    suffix = "請以官方來源為準。"
    if len(text) + len(suffix) > 90:
        text = text[:89 - len(suffix)] + "…"
    return text + suffix


def _cjk_ratio(text):
    if not text:
        return 0.0
    cjk = sum(1 for ch in text if "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff")
    return cjk / len(text)


def _dedupe_title_segments(segments):
    cleaned = [re.sub(r"\s+", " ", s).strip() for s in segments]
    cleaned = [
        s for s in cleaned
        if s and s not in ("OpenGSA", "法規內容", "國家科學及技術委員會主管法規共用系統")
    ]
    kept = []
    for i, seg in enumerate(cleaned):
        if len(seg) >= 3 and any(j != i and len(other) >= len(seg) and seg in other and not (len(other) == len(seg) and j > i) for j, other in enumerate(cleaned)):
            continue
        if seg not in kept:
            kept.append(seg)
    return kept


def _fit_title_core(text, max_len):
    if len(text) <= max_len:
        return text
    cut = text[: max_len - 1].rstrip(" 　·|｜—–-－:：,，、/（(")
    return (cut or text[: max_len - 1]) + "…"


def seo_title_core(raw_title):
    """精簡 <title> 資訊核心：去重複段與過長後綴，確保 SERP 與 SEO 檢核不超長、不重複。"""
    text = re.sub(r"\s+", " ", (raw_title or "")).strip()
    text = re.sub(r"^國家科學及技術委員會主管法規共用系統\s*-\s*法規內容\s*-\s*", "", text)
    text = re.sub(r"\s+-\s+國立[^-]*College of Management,\s*NSYSU$", "", text)
    segs = re.split(r"\s*[·|｜—–]\s*", text)
    kept = _dedupe_title_segments(segs)
    joined = " · ".join(kept) if kept else text
    max_len = 36 if _cjk_ratio(joined) > 0.3 else 54
    res = _fit_title_core(joined, max_len)
    # 截斷後若中文字比例提高跨過 0.3 門檻，須再以中文上限收斂。
    final_limit = 36 if _cjk_ratio(res) > 0.3 else 54
    if len(res) > final_limit:
        res = _fit_title_core(res.rstrip("…"), final_limit)
    # 再次確認分隔段落之間無包含重複。
    post_segs = _dedupe_title_segments(re.split(r"\s*[·|｜—–]\s*", res))
    return " · ".join(post_segs) if post_segs else res


def seo_page_titles(titles):
    """依 page_titles 產生唯一且符合 SEO 長度限制的 <title> 核心。"""
    raw_cores = {slug: seo_title_core(title) for slug, title in sorted(titles.items())}
    counts = Counter(raw_cores.values())
    seen_index = {}
    out = {}
    for slug in sorted(titles):
        base = raw_cores[slug]
        if counts[base] == 1:
            out[slug] = base
            continue
        idx = seen_index.get(base, 0) + 1
        seen_index[base] = idx
        suffix = f"（{idx}）"
        max_len = (38 if _cjk_ratio(base) > 0.3 else 58) - len(suffix)
        trimmed = _fit_title_core(base, max_len) if len(base) > max_len else base
        out[slug] = f"{trimmed}{suffix}"
    return out


def page_titles(groups, sources_by_id):
    """slug → 頁面標題。同名方案（不同學校轉發、不同梯次）在標題後加上區分，避免多頁共用同一個 <title>。
    依序試公告單位、梯次、來源標題、來源網域，取第一個能讓同名方案彼此不同的。"""
    from urllib.parse import urlparse

    def source(o):
        return sources_by_id.get(first_source(o) or "") or {}

    hints = [
        lambda o: _text((o.get("organizations") or {}).get("announcer")),
        lambda o: (o.get("cycle") or {}).get("label"),
        lambda o: source(o).get("title"),
        lambda o: urlparse(source(o).get("url") or "").hostname,
    ]
    leads = {slug: dict(cards[0], title=group_title(cards)) for slug, cards in groups.items()}
    by_title = {}
    for slug, o in sorted(leads.items()):
        by_title.setdefault(o["title"], []).append((slug, o))
    titles = {}
    for title, pairs in by_title.items():
        group = [o for _, o in pairs]
        chosen = None
        if len(group) > 1:
            for hint in hints:
                values = [hint(o) for o in group]
                if all(values) and len(set(values)) == len(values) and not any(v in title for v in values):
                    chosen = values
                    break
        if len(group) > 1 and not chosen:
            # 同名、同網域又沒有其他欄位可分：多半是同一方案被收成兩張卡，資料端應合併。
            # 先編號讓標題不重複，網址代號本身不受影響。
            chosen = [f"公告 {i + 1}" for i in range(len(group))]
        for i, (slug, _) in enumerate(pairs):
            titles[slug] = f"{title}（{chosen[i]}）" if chosen else title
    return titles


def _card_body(o, heading):
    """一張卡的重點、步驟與待確認事項。heading 為該卡小標（單卡頁不需要）。"""
    category = CATEGORY_LABELS.get(o.get("category"), "獎助")
    elig = o.get("eligibility") or {}
    degrees = "、".join(DEGREE_LABELS.get(d, d) for d in elig.get("degrees") or [])
    orgs = o.get("organizations") or {}
    app = o.get("application") or {}
    rows = "".join([
        _row("類別", category),
        _row("適用學歷", degrees),
        _row("身分資格", _text(elig.get("identity"))),
        _row("補助內容", _text(o.get("benefit"))),
        _row("出資單位", _text(orgs.get("funder"))),
        _row("公告單位", _text(orgs.get("announcer"))),
        _row("收件單位", _text(orgs.get("receiver"))),
        _row("受理狀態", app.get("reason")),
    ])
    steps = "".join(
        f"<li>{escape(s.get('action') or '')}"
        + (f"（{escape(s['deadline']['value'])}）" if (s.get("deadline") or {}).get("value") else "")
        + (f"<br><small>{escape(s['deadline']['note'])}</small>" if (s.get("deadline") or {}).get("note") else "")
        + "</li>"
        for s in o.get("steps") or [] if s.get("action")
    )
    questions = "".join(f"<li>{escape(q)}</li>" for q in o.get("open_questions") or [])
    h = "h3" if heading else "h2"
    return (
        (f"<section><h2>{escape(heading)}</h2>" if heading else "")
        + (f"<section><{h}>重點</{h}><dl>{rows}</dl></section>" if not heading else f"<{h}>重點</{h}><dl>{rows}</dl>")
        + (f"<{h}>申請步驟</{h}><ol>{steps}</ol>" if steps else "")
        + (f"<{h}>尚待確認</{h}><ul>{questions}</ul>" if questions else "")
        + ("</section>" if heading else "")
    )


def icon_links_html(site_url):
    """Returns favicon and Apple Touch Icon link tags for public HTML pages."""
    return (
        f'<link rel="icon" type="image/svg+xml" href="{site_url}assets/favicon.svg">\n'
        f'<link rel="apple-touch-icon" sizes="180x180" href="{site_url}assets/apple-touch-icon.png">'
    )


def social_image_meta_html(site_url):
    """Returns shared Open Graph image and Twitter card meta tags."""
    return (
        f'<meta property="og:image" content="{site_url}assets/opengsa-social-preview.jpg">\n'
        f'<meta property="og:image:width" content="1280">\n'
        f'<meta property="og:image:height" content="640">\n'
        f'<meta property="og:image:alt" content="OpenGSA：把時間留給研究，把獎助檢索交給 OpenGSA。">\n'
        f'<meta name="twitter:card" content="summary_large_image">'
    )


def author_and_date_meta_html(published_date, modified_date=None):
    """Returns author and publish/modified date metadata tags for search and social crawlers."""
    mod = modified_date or published_date
    pub_iso = f"{escape(published_date)}T00:00:00+08:00"
    mod_iso = f"{escape(mod)}T00:00:00+08:00"
    return (
        '<meta name="author" content="Matt Ye">\n'
        f'<meta name="publish_date" property="og:publish_date" content="{pub_iso}">\n'
        f'<meta property="article:published_time" content="{pub_iso}">\n'
        f'<meta property="article:modified_time" content="{mod_iso}">'
    )


def render_programme(cards, slug, sources, unverified_ids, site_url, head_extra, footer_html, as_of, title,
                     sources_by_id=None, seo_title=None, related_links=None, topic_links=None, date_modified=None):
    o = cards[0]
    # 卡片標題相同時，小標改用各自的來源名稱，否則頁內兩段看起來一模一樣。
    headings = [c["title"] for c in cards]
    if len(set(headings)) < len(headings):
        srcs = [((sources_by_id or {}).get(first_source(c) or "") or {}) for c in cards]
        headings = [src.get("title") or c["title"] for c, src in zip(cards, srcs)]
        if len(set(headings)) < len(headings):
            # 同一份文件的網頁版與 PDF 版，連來源標題都相同，只能用來源類型區分。
            kind = lambda src: "PDF 文件" if (src.get("url") or "").lower().split("?")[0].endswith(".pdf") else "網頁"
            headings = [f"{h}（{kind(src)}）" for h, src in zip(headings, srcs)]
    url = f"{site_url}p/{slug}/"
    if len(cards) == 1:
        body = _card_body(o, None)
    else:
        body = (f"<p>這個方案有 {len(cards)} 筆來源摘要（例如法規與公告，或不同申請路徑），分列如下。</p>"
                + "".join(_card_body(c, h) for c, h in zip(cards, headings)))
    source_items = "".join(
        f'<li><a href="{escape(s["url"])}" rel="noopener">{escape(s.get("title") or s["url"])}</a>'
        + (f"<br><small>最後核對 {escape(s['checked_on'])}</small>" if s.get("checked_on") else "")
        + "</li>"
        for s in sources
    )
    warning = (
        '<p class="warn">⚠ 未經來源查證：這頁有資料不是由來源萃取流程產生，內容可能有誤，請以下方官方來源為準。</p>'
        if any(c["id"] in unverified_ids for c in cards) else ""
    )
    links = "、".join(
        f'<a href="{site_url}?tab=detail&amp;id={escape(c["id"])}">{"開啟互動詳情" if len(cards) == 1 else escape(h)}</a>'
        for c, h in zip(cards, headings)
    )
    category_label = CATEGORY_LABELS.get(o.get("category"), "獎助")
    degrees = "、".join(DEGREE_LABELS.get(d, d) for d in (o.get("eligibility") or {}).get("degrees") or [])
    future_dates = sorted(
        s["deadline"]["value"][:10]
        for c in cards for s in (c.get("schedule") or c).get("steps", [])
        if isinstance((s.get("deadline") or {}).get("value"), str)
        and re.match(r"^\d{4}-\d{2}-\d{2}", s["deadline"]["value"])
        and s["deadline"]["value"][:10] >= as_of
    )
    lead_parts = [f"本頁整理《{title}》（{category_label}）之公開來源摘要"]
    if degrees:
        lead_parts.append(f"適用學歷涵蓋{degrees}")
    if future_dates:
        lead_parts.append(f"目前已載明之最近截止／步驟日期為 {future_dates[0]}")
    else:
        lead_parts.append("實際申請資格與期限請以官方最新公告為準")
    lead_summary = "，".join(lead_parts) + "。"

    related_html = ""
    if topic_links or related_links:
        topic_list = "、".join(f'<a href="{site_url}{escape(t["path"])}/">{escape(t["label"])}</a>' for t in (topic_links or []))
        peer_items = "".join(f'<li><a href="{site_url}p/{escape(r["slug"])}/">{escape(r["title"])}</a></li>' for r in (related_links or []))
        related_html = (
            "<section><h2>主題專區與相關方案</h2>"
            + (f"<p>所屬專區：{topic_list}</p>" if topic_list else "")
            + (f"<ul>{peer_items}</ul>" if peer_items else "")
            + "</section>"
        )

    page_title = seo_title or title
    description = page_description(o, title)
    modified = date_modified or max((s.get("checked_on") or "" for s in sources), default="") or as_of
    ld = {
        "@context": "https://schema.org",
        "@graph": [
            {"@type": "WebPage", "@id": url, "url": url, "name": title, "description": description,
             "dateModified": modified, "inLanguage": "zh-Hant", "isPartOf": {"@id": f"{site_url}#website"}},
            {"@type": "BreadcrumbList", "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "OpenGSA", "item": site_url},
                {"@type": "ListItem", "position": 2, "name": title, "item": url},
            ]},
        ],
    }
    return f"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(page_title)}｜OpenGSA</title>
{icon_links_html(site_url)}
<meta name="description" content="{escape(description)}">
{author_and_date_meta_html(modified)}
<link rel="canonical" href="{url}">
<meta property="og:type" content="article">
<meta property="og:locale" content="zh_TW">
<meta property="og:title" content="{escape(page_title)}｜OpenGSA">
<meta property="og:description" content="{escape(description)}">
<meta property="og:url" content="{url}">
{social_image_meta_html(site_url)}
<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>
<style>
:root{{--bg:#F8FAFC;--card:#FFFFFF;--fg:#0F172A;--muted:#475569;--line:#E2E8F0;--accent:#1D4ED8;--warn:#92400E}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0F172A;--card:#1E293B;--fg:#F8FAFC;--muted:#94A3B8;--line:#334155;--accent:#60A5FA;--warn:#FBBF24}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:16px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans TC","Microsoft JhengHei",sans-serif}}
main,header,footer{{max-width:780px;margin:0 auto;padding:0 16px}}
header{{padding-top:20px}} a{{color:var(--accent)}}
main{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:24px 28px;margin-top:16px;box-shadow:0 1px 2px rgba(15,23,42,.04)}}
h1{{font-size:1.6rem;line-height:1.35;margin:.2em 0 .6em}}
dl{{display:grid;grid-template-columns:7em 1fr;gap:6px 12px;margin:0}} dt{{color:var(--muted);font-weight:600}} dd{{margin:0}}
section{{border-top:1px solid var(--line);margin-top:20px;padding-top:14px}}
.warn{{color:var(--warn);font-weight:600}} small{{color:var(--muted)}}
footer{{color:var(--muted);font-size:.85rem;padding-bottom:32px;margin-top:28px}}
@media (max-width:520px){{main{{padding:18px 16px}}dl{{grid-template-columns:1fr}}dt{{margin-top:8px}}}}
</style>
{head_extra}
</head>
<body>
<header><a href="{site_url}">← OpenGSA 臺灣碩博士獎助與研究生權益</a></header>
<main>
<h1>{escape(title)}</h1>
{warning}
<p>{escape(lead_summary)}</p>
<p>OpenGSA 整理的來源摘要，非資格核定；申請前請以官方來源為準。資料快照 {escape(as_of)}。</p>
{body}
<section><h2>官方來源</h2>{f'<ul>{source_items}</ul>' if source_items else '<p>尚無可公開的來源連結。</p>'}</section>
<section><h2>在 OpenGSA 中比較與安排</h2><p>{links}：與其他方案並排比較、加入我的時間軸。</p></section>
{related_html}
</main>
<footer>{footer_html}</footer>
</body>
</html>
"""


def card_future_deadlines(card, as_of):
    """回傳某張卡在 as_of（含）之後的官方 ISO 步驟截止日（升冪）。"""
    found = []
    for step in card.get("steps") or []:
        val = (step.get("deadline") or {}).get("value")
        if isinstance(val, str) and re.match(r"^\d{4}-\d{2}-\d{2}", val) and val[:10] >= as_of:
            found.append(val[:10])
    return sorted(set(found))


def match_topic_hubs(card, as_of):
    """回傳此卡應納入的主題與近期截止專區 id 列表。"""
    cat = card.get("category")
    elig = card.get("eligibility") or {}
    degrees = set(elig.get("degrees") or [])
    text = f"{card.get('title', '')} {_text(elig.get('identity')) or ''}"
    matched = []
    if cat in ("phd_research", "outcome_award") or "phd" in degrees:
        matched.append("phd")
    if cat == "research_tools":
        matched.append("ai-student-tools")
    if cat in ("overseas_research", "international_conference"):
        matched.append("overseas-grants")
    if (degrees & K12_DEGREES) or K12_KEYWORDS_RE.search(text):
        matched.append("k12")
    if cat == "living_emergency":
        matched.append("emergency-aid")
    if card_future_deadlines(card, as_of):
        matched.append("upcoming")
    return matched


def render_topic_hub(hub, entries, site_url, head_extra, footer_html, as_of, total_programmes):
    """輸出靜態 SSR 主題或近期截止彙整頁（含統計摘要、語意 table 與來源出處）。"""
    url = f"{site_url}{hub['path']}/"
    nav_links = " · ".join(
        f'<a href="{site_url}{escape(h["path"])}/">{escape(h["label"])}</a>'
        for h in TOPIC_HUBS
    )
    if hub["id"] == "upcoming":
        summary = (
            f"截至 {as_of}，全庫 {total_programmes} 項方案中共有 {len(entries)} 項具備明確未來官方截止日；"
            "其餘由各校系／單位另行公告期限者請查閱各主題專區或首頁雷達。"
        )
        rss_note = f'<p>可透過 <a href="{site_url}feed-deadlines.xml">截止倒數 RSS</a> 追蹤即將截止之方案。</p>'
    else:
        with_dl = sum(1 for e in entries if e["future_deadlines"])
        summary = (
            f"截至 {as_of}，本專區共收錄 {len(entries)} 項「{hub['label']}」相關公開來源摘要"
            f"（其中 {with_dl} 項載明未來有效截止日），每列均附站內方案頁與官方來源連結。"
        )
        rss_note = ""

    rows_html = []
    for entry in entries:
        cat_label = CATEGORY_LABELS.get(entry["category"], "獎助")
        deg_label = "、".join(DEGREE_LABELS.get(d, d) for d in entry["degrees"]) or "依來源公告"
        identity_text = entry["identity"] or "依來源公告"
        if len(identity_text) > 48:
            identity_text = identity_text[:47] + "…"
        if entry["future_deadlines"]:
            dl_text = f"近期截止 {entry['future_deadlines'][0]}"
        elif entry["reason"]:
            dl_text = entry["reason"]
        else:
            dl_text = "見官方來源"
        if entry["source_url"]:
            src_cell = f'<a href="{escape(entry["source_url"])}" rel="noopener">官方來源 ↗</a>'
        else:
            src_cell = "待補連結"
        warn_badge = " <small>⚠ 未經來源查證</small>" if entry["unverified"] else ""
        rows_html.append(
            "<tr>"
            f'<td><a href="{site_url}p/{escape(entry["slug"])}/">{escape(entry["title"])}</a>{warn_badge}</td>'
            f"<td>{escape(cat_label)}</td>"
            f"<td>{escape(deg_label)}</td>"
            f"<td>{escape(identity_text)}</td>"
            f"<td>{escape(dl_text)}</td>"
            f"<td>{src_cell}</td>"
            "</tr>"
        )
    table_html = (
        '<table class="hub-table">'
        f"<caption>{escape(hub['title'])}（共 {len(entries)} 項，快照 {escape(as_of)}）</caption>"
        '<thead><tr><th scope="col">方案名稱</th><th scope="col">類別</th><th scope="col">適用學歷</th>'
        '<th scope="col">資格摘要</th><th scope="col">期限與受理狀態</th><th scope="col">官方來源</th></tr></thead>'
        f"<tbody>{''.join(rows_html)}</tbody>"
        "</table>"
        if rows_html
        else "<p>目前尚無符合條件之公開來源摘要。</p>"
    )
    ld = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "CollectionPage",
                "@id": url,
                "url": url,
                "name": hub["title"],
                "description": hub["description"],
                "dateModified": as_of,
                "numberOfItems": len(entries),
                "inLanguage": "zh-Hant",
                "isPartOf": {"@id": f"{site_url}#website"},
            },
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "OpenGSA", "item": site_url},
                    {"@type": "ListItem", "position": 2, "name": hub["label"], "item": url},
                ],
            },
        ],
    }
    return f"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(hub["title"])}｜OpenGSA</title>
{icon_links_html(site_url)}
<meta name="description" content="{escape(hub["description"])}">
{author_and_date_meta_html(as_of)}
<link rel="canonical" href="{url}">
<meta property="og:type" content="website">
<meta property="og:locale" content="zh_TW">
<meta property="og:title" content="{escape(hub["title"])}｜OpenGSA">
<meta property="og:description" content="{escape(hub["description"])}">
<meta property="og:url" content="{url}">
{social_image_meta_html(site_url)}
<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>
<style>
:root{{--bg:#F8FAFC;--fg:#0F172A;--muted:#475569;--line:#E2E8F0;--accent:#1D4ED8;--card:#FFFFFF}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0F172A;--fg:#F8FAFC;--muted:#94A3B8;--line:#334155;--accent:#60A5FA;--card:#1E293B}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:16px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans TC","Microsoft JhengHei",sans-serif}}
main,header,footer{{max-width:1100px;margin:0 auto;padding:0 16px}}
header{{padding-top:20px}} a{{color:var(--accent)}}
.topic-nav{{margin-top:8px;font-size:.92rem;color:var(--muted)}}
h1{{font-size:1.6rem;line-height:1.35;margin:.5em 0}}
.hub-summary{{font-weight:500}}
.table-wrap{{overflow-x:auto;border:1px solid var(--line);border-radius:12px;background:var(--card);box-shadow:0 1px 2px rgba(15,23,42,.04)}}
.hub-table{{width:100%;border-collapse:collapse;font-size:.92rem;font-variant-numeric:tabular-nums}}
.hub-table caption{{text-align:left;padding:12px 14px;color:var(--muted);font-size:.85rem}}
.hub-table th,.hub-table td{{padding:10px 14px;border-top:1px solid var(--line);text-align:left;vertical-align:top}}
.hub-table td:last-child a{{white-space:nowrap}}
.hub-table thead th{{border-top:0;background:#F8FAFC;color:var(--muted);font-weight:700;white-space:nowrap}}
@media (prefers-color-scheme:dark){{.hub-table thead th{{background:#0F172A}}}}
small{{color:var(--muted)}}
footer{{color:var(--muted);font-size:.85rem;padding-bottom:32px;margin-top:28px}}
</style>
{head_extra}
</head>
<body>
<header>
  <a href="{site_url}">← 回 OpenGSA 首頁（全庫互動檢索與甘特圖）</a>
  <nav class="topic-nav" aria-label="主題與截止專區">專區切換：{nav_links}</nav>
</header>
<main>
  <h1>{escape(hub["title"])}</h1>
  <p class="hub-summary">{escape(summary)}</p>
  {rss_note}
  <div class="table-wrap">{table_html}</div>
</main>
<footer>{footer_html}</footer>
</body>
</html>
"""


def index_section(groups, titles, unverified_ids, topic_hubs=TOPIC_HUBS):
    """首頁的純 HTML 方案索引：不執行 JS 也讀得到每一個方案頁與主題專區。"""
    by_cat = {}
    for slug, cards in sorted(groups.items(), key=lambda kv: titles[kv[0]]):
        by_cat.setdefault(cards[0].get("category"), []).append((slug, cards))
    blocks = []
    for cat in CATEGORY_LABELS:
        items = by_cat.get(cat)
        if not items:
            continue
        lis = "".join(
            f'<li><a href="p/{slug}/">{escape(titles[slug])}</a>'
            + (f" <small>（{len(cards)} 筆來源摘要）</small>" if len(cards) > 1 else "")
            + (" <small>⚠ 未經來源查證</small>" if any(c["id"] in unverified_ids for c in cards) else "") + "</li>"
            for slug, cards in items
        )
        blocks.append(f"<h3>{escape(CATEGORY_LABELS[cat])}（{len(items)}）</h3><ul>{lis}</ul>")
    hub_links = " · ".join(
        f'<a href="{escape(h["path"])}/">{escape(h["label"])}</a>'
        for h in (topic_hubs or ())
    )
    hub_nav = f'<nav aria-label="主題與截止專區"><p>依主題與截止日瀏覽：{hub_links}</p></nav>' if hub_links else ""
    return (
        '<section id="programme-index" class="programme-index" aria-labelledby="programme-index-title">'
        f'<h2 id="programme-index-title">收錄方案一覽（{len(groups)} 個）</h2>'
        "<p>每個方案都有獨立頁面，附官方來源連結。</p>"
        f"{hub_nav}"
        f'<details><summary>展開全部方案</summary>{"".join(blocks)}</details></section>'
    )


def sitemap_xml(site_url, slugs, extra_paths=()):
    extras = [f"{site_url}{p.strip('/')}/" for p in extra_paths]
    urls = [site_url] + extras + [f"{site_url}p/{s}/" for s in sorted(set(slugs.values()))]
    body = "".join(f"<url><loc>{escape(u)}</loc></url>" for u in urls)
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>\n'


def robots_txt(site_url):
    # 線上的 robots.txt 由 Cloudflare 代管規則產生（屬 mattye.dev 整個 zone）；這份只補 Sitemap 位置。
    return f"User-agent: *\nAllow: /\n\nSitemap: {site_url}sitemap.xml\n"


def llms_txt(site_url, groups_count, hubs=TOPIC_HUBS, as_of=None):
    """依 llmstxt.org 格式輸出網站內容地圖，方便 AI 系統與編碼代理檢索公開入口與主題專頁。"""
    hub_lines = "\n".join(
        f"- [{h['title']}]({site_url}{h['path'].strip('/')}/)：{h['description']}"
        for h in (hubs or ())
    )
    updated_line = f"- 目前資料快照日期：{as_of}\n" if as_of else ""
    return (
        "# OpenGSA｜臺灣碩博士獎助與研究生權益\n\n"
        "> 開源獎助雷達（OpenGSA），自動整理臺灣碩博士、大專校院與各級學校獎助學金、出國研討會補助、學生數位工具優惠與研究生勞動權益之公開來源摘要。所有條目均保留未明欄位並附官方來源連結，篩選與摘要不代表個人資格核定。\n\n"
        "## 主要入口\n\n"
        f"- [OpenGSA 首頁（全庫互動檢索與甘特圖）]({site_url})：瀏覽全部收錄方案、截止時間軸、條件篩選與研討會試算。\n"
        f"- [全部方案網址清單（sitemap.xml）]({site_url}sitemap.xml)：收錄首頁、{len(hubs or ())} 個主題專頁與 {groups_count} 個靜態方案實體頁（`{site_url}p/<slug>/`）。\n"
        f"- [全庫最新動態（RSS）]({site_url}feed.xml)：訂閱最新收錄或更新的獎助與工具方案摘要。\n"
        f"- [近期截止倒數提醒（RSS）]({site_url}feed-deadlines.xml)：追蹤近期即將截止的已知官方申請期限。\n"
        "- [GitHub 原始碼與資料說明](https://github.com/matt-ye/opengsa)：檢視萃取架構、資料驗證腳本、授權與文件。\n\n"
        "## 主題與截止專頁\n\n"
        f"{hub_lines}\n\n"
        "## 資料規模與引用原則\n\n"
        f"{updated_line}"
        f"- 靜態方案總數：{groups_count} 個獨立方案頁面，每頁皆附對應官方來源網址與系統查證／未經來源查證標示。\n"
        "- 公開專案作者：Matt Ye（[mattye.dev](https://mattye.dev/)）。\n"
        "- 引用本網站內容時，請導向對應的 `/p/<slug>/` 頁面與原始官方公告，勿將未明或待查欄位推論為「符合申請資格」。\n"
    )


def website_jsonld(site_url, description, as_of=None):
    data = {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "@id": f"{site_url}#website",
        "url": site_url,
        "name": "OpenGSA",
        "alternateName": "OpenGSA 臺灣碩博士獎助與研究生權益",
        "description": description,
        "inLanguage": "zh-Hant",
        "author": {"@type": "Person", "name": "Matt Ye", "url": "https://mattye.dev/"},
        "publisher": {"@type": "Person", "name": "Matt Ye", "url": "https://mattye.dev/"},
    }
    if as_of:
        data["dateModified"] = as_of
    return json.dumps(data, ensure_ascii=False)


def not_found_html(site_url):
    """GitHub Pages 對不存在的路徑回這頁（HTTP 404）。方案代號隨來源網址改變時，舊網址會落到這裡。"""
    return f"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>找不到這個頁面｜OpenGSA</title>
{icon_links_html(site_url)}
<meta name="robots" content="noindex">
<meta property="og:title" content="找不到這個頁面｜OpenGSA">
<meta property="og:description" content="這個方案可能已下架或換了網址，請回 OpenGSA 首頁搜尋。">
{social_image_meta_html(site_url)}
<style>body{{margin:0;padding:40px 16px;font:16px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans TC","Microsoft JhengHei",sans-serif;background:#F8FAFC;color:#0F172A}}a{{color:#1D4ED8}}
@media (prefers-color-scheme:dark){{body{{background:#0F172A;color:#F8FAFC}}a{{color:#60A5FA}}}}main{{max-width:640px;margin:0 auto}}</style>
</head>
<body><main>
<h1>找不到這個頁面</h1>
<p>這個方案可能已下架，或因為來源網址變動而換了網址。</p>
<p><a href="{site_url}">回 OpenGSA 首頁搜尋方案</a> · <a href="{site_url}sitemap.xml">全部方案清單（sitemap）</a></p>
</main></body>
</html>
"""
