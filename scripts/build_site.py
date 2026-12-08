"""建立公開網站（GitHub Pages＋自訂網域）；只輸出明列的網站成品。"""
import argparse
from pathlib import Path
import shutil
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from export_wireframes import export
from scripts.build_review_workspace import candidate_preview_data
from scripts.build_feed import SITE_URL, build_feeds
from scripts.build_pages import (
    DEGREE_LABELS,
    TOPIC_HUBS,
    author_and_date_meta_html,
    card_future_deadlines,
    icon_links_html,
    index_section,
    match_topic_hubs,
    not_found_html,
    page_titles,
    programme_groups,
    programme_slugs,
    programme_sources,
    render_programme,
    render_topic_hub,
    llms_txt,
    robots_txt,
    seo_page_titles,
    sitemap_xml,
    social_image_meta_html,
    website_jsonld,
)
from scripts.check_data import validate_candidate_snapshot
from scripts.radar_metadata import known_hand_authored, pending_extractor, radar_metadata
from scripts.review_candidates import dismissed_candidate_ids
from scripts.source_chains import timeline_metadata

URL = SITE_URL
# Cloudflare Web Analytics 的公開 site token（本來就會出現在頁面原始碼，不是密鑰）。
CF_ANALYTICS_TOKEN = "842cdb275d8b43219c0c0a2a55063852"
# GA4 評估 ID（公開，串流「OpenGSA」，資源「個人網站流量」）。
GA4_MEASUREMENT_ID = "G-GEFSZXE0RE"
FEEDBACK = "https://github.com/matt-ye/opengsa/issues/new?template=preview-feedback.yml"
# 首頁與方案頁共用的統計碼。
ANALYTICS_HEAD = f'''<script type="module" src="https://static.cloudflareinsights.com/beacon.min.js" data-cf-beacon='{{"token":"{CF_ANALYTICS_TOKEN}","spa":false}}'></script>
<script async src="https://www.googletagmanager.com/gtag/js?id={GA4_MEASUREMENT_ID}"></script>
<script>
window.dataLayer=window.dataLayer||[];function gtag(){{dataLayer.push(arguments);}}
gtag('js',new Date());
// 網址查詢參數含搜尋與篩選條件。第一筆page_view不受下面的設定影響（2026-11-07攔截實測），
// 真正擋住它的是GA4串流的「遮蓋資料」（見docs/DEPLOYMENT.md）；這裡處理其餘事件。
var cleanUrl=function(u){{return u.split(/[?#]/)[0];}};
var gaPage={{page_location:cleanUrl(location.href),page_referrer:cleanUrl(document.referrer)}};
gtag('set',gaPage);
gtag('config','{GA4_MEASUREMENT_ID}',gaPage);
document.addEventListener('click',function(e){{
  var a=e.target.closest&&e.target.closest('a[href^="http"]');
  if(a&&a.host!==location.host)gtag('event','click',{{link_url:cleanUrl(a.href),link_domain:a.hostname,outbound:true}});
}},true);
</script>'''


def load_full_library(root=ROOT):
    """Loads all candidates across the 8 candidate bundles and combined observations."""
    read = lambda name: json.loads((Path(root) / "data" / name).read_text(encoding="utf-8"))
    bundle_files = [
        "candidates/source-review.json",
        "candidates/k12-scholarships.json",
        "candidates/student-perks.json",
        "candidates/enterprise-scholarships.json",
        "candidates/medical-scholarships.json",
        "candidates/university-scholarships.json",
        "candidates/topology-discovered-scholarships.json",
        "candidates/emergency-relief-aid.json",
    ]
    obs_files = [
        "temporal-observations.json",
        "k12-temporal-observations.json",
        "perks-temporal-observations.json",
        "enterprise-temporal-observations.json",
        "medical-temporal-observations.json",
        "university-temporal-observations.json",
        "topology-discovered-temporal-observations.json",
        "emergency-relief-temporal-observations.json",
    ]
    all_cands = []
    # 快照日跟著資料走：寫死的話，任何比它新的候選都會讓建置失敗。
    as_of = ""
    for bf in bundle_files:
        bundle = read(bf)
        all_cands.extend(bundle["candidates"])
        as_of = max(as_of, bundle["as_of"])

    # 未審的卡照常上網站；駁回的卡下架。下架只看台帳，卡片留在候選檔供日後改進萃取。
    ledger = Path(root) / "data/scan-reviews.json"
    gone = dismissed_candidate_ids(all_cands, json.loads(ledger.read_text(encoding="utf-8"))) if ledger.exists() else set()
    all_cands = [card for card in all_cands if card["candidate_id"] not in gone]

    combined_records = {}
    combined_batches = []
    total_http = 0
    for of in obs_files:
        o_data = read(of)
        combined_records.update(o_data["records"])
        combined_batches.extend(o_data.get("batches", []))
        total_http += o_data.get("http_requests", 0)

    combined_bundle = {
        "schema_version": "1.1.0-candidate",
        "generated_at": f"{as_of}T00:00:00Z",
        "as_of": as_of,
        "timezone": "Asia/Taipei",
        "model_enabled": False,
        "model_calls": 0,
        "official_data_modified": False,
        "candidates": all_cands,
    }
    combined_obs = {
        "version": "temporal-replay-1",
        "observed_at": f"{as_of}T00:00:00Z",
        "http_requests": total_http,
        "model_calls": 0,
        "published": False,
        "batches": combined_batches,
        "records": combined_records,
    }
    return combined_bundle, combined_obs


def build(output):
    if output.exists() and any(output.iterdir()):
        raise ValueError("Output directory must be empty; existing files are preserved")
    read = lambda name: json.loads((ROOT / "data" / name).read_text(encoding="utf-8"))
    candidates, observations = load_full_library(ROOT)
    pilot, config = read("pilot.json"), read("scan-sources.json")
    errors = validate_candidate_snapshot(candidates, config)
    if errors:
        raise ValueError("Invalid radar source snapshot: " + str(errors))
    # Read-only discovery view. This does not confer human approval or modify
    # the complete-data pilot/ledger; unknown fields remain explicit in the UI.
    homepage = candidate_preview_data(candidates, pilot, config)
    # 首頁程式不讀每個欄位的出處紀錄（field_evidence，約 500 KB）；方案頁 p/ 由候選檔另外產生，不受影響。
    for item in homepage["opportunities"]:
        item.pop("field_evidence", None)
    export(
        output / "index.html",
        pilot_data=homepage,
        radar_view=True,
        radar_data=radar_metadata(candidates, observations),
        chain_data=timeline_metadata(read("source-chains.json"), candidates),
    )
    page = output / "index.html"
    html = page.read_text(encoding="utf-8")

    def replace_once(old, new):
        nonlocal html
        if html.count(old) != 1:
            raise ValueError("Preview template changed; review publication markers")
        html = html.replace(old, new, 1)

    as_of = candidates["as_of"]
    description = "把時間留給研究，把獎助檢索交給 OpenGSA。整理臺灣碩博士、大專與各級學校獎助學金、出國補助與學生權益摘要，未明資訊請查對官方來源。"
    og_description = "把時間留給研究，把獎助檢索交給 OpenGSA。本開源獎助雷達整理臺灣碩博士、大專校院與各級學校之獎助學金、出國研討會補助、學生數位工具優惠與研究生勞動權益摘要，提供時間軸檢索與 RSS 訂閱；未明資訊請以官方來源為準，篩選不代表資格核定。"
    replace_once('<link rel="icon" href="data:,"/>', icon_links_html(URL))
    # 將說明與 Open Graph 標籤放在 <style>（約 58 KB）之前，確保社群爬蟲於前幾 KB 內即可讀到縮圖與摘要；
    # 搜尋摘要 description 維持 ≤ 90 CJK 字元，og:description ≥ 100 字元以兼顧 LinkedIn Post Inspector 要求。
    replace_once("<title>OpenGSA｜四頁線框審閱稿</title>", f'''<title>OpenGSA｜臺灣碩博士獎助與研究生權益</title>
<meta name="description" content="{description}">
{author_and_date_meta_html(as_of)}
<link rel="canonical" href="{URL}">
<link rel="alternate" type="application/rss+xml" title="OpenGSA 獎助雷達最新動態" href="{URL}feed.xml">
<link rel="alternate" type="application/rss+xml" title="OpenGSA 獎助截止倒數提醒" href="{URL}feed-deadlines.xml">
<meta property="og:type" content="website">
<meta property="og:locale" content="zh_TW">
<meta property="og:title" content="OpenGSA｜臺灣碩博士獎助與研究生權益">
<meta property="og:description" content="{og_description}">
<meta property="og:url" content="{URL}">
{social_image_meta_html(URL)}
<script type="application/ld+json">{website_jsonld(URL, description, as_of=as_of)}</script>''')
    replace_once("</head>", f'''{ANALYTICS_HEAD}
</head>''')
    footer_html = f'''<p class="footer-links"><span>作者 <a href="https://mattye.dev/">Matt Ye</a></span><a href="https://github.com/matt-ye">GitHub</a><a href="https://github.com/matt-ye/opengsa">原始碼與資料說明</a><a href="{FEEDBACK}">回報問題</a><a href="{URL}feed.xml">全庫 RSS</a><a href="{URL}feed-deadlines.xml">截止倒數 RSS</a></p>
<p>OpenGSA 0.9：自動整理的來源摘要，非資格核定，請以官方公告為準。目前有{len(known_hand_authored())}筆標示「未經來源查證」的資料尚未從來源萃取，內容可能有誤。</p>
<p>個人條件與研討會輸入只留本次瀏覽。以 Cloudflare Web Analytics 與 Google Analytics 統計瀏覽量及外連點擊：<a href="https://policies.google.com/privacy">Google Analytics</a> 會使用 Cookie 辨識回訪瀏覽器；兩者皆不記錄你輸入的搜尋與篩選內容。GitHub Pages 託管與 Cloudflare 可能保留連線紀錄（<a href="https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement">GitHub 隱私聲明</a>、<a href="https://www.cloudflare.com/privacypolicy/">Cloudflare 隱私政策</a>）。回報內容公開，請勿提交個資或私人申訴。原創內容依專案授權，官方文件保留原權利。</p>'''
    footer_html = footer_html.replace('</a><a ', '</a> <a ').replace('</span><a ', '</span> <a ')
    replace_once("設計審閱稿 · 四分頁互動線框 · 資料快照 2026.10.28 · 所有獎助資料待獨立覆核，非申請建議", '獎助雷達 · 來源摘要，非即時資格核定 · ⚠ 不明，請見來源')
    replace_once("互動原型 · 不進行個人資格核定", "來源摘要 · 不進行個人資格核定")
    replace_once("OpenGSA · MVP介面基礎審閱稿 0.8 · 無外部字型、無追蹤、無個資送出。<br/>原創線框內容依專案授權；官方文件各保留原權利。自動擷取及正式發布尚待驗證。", footer_html)
    preview = candidate_preview_data(candidates, pilot, config)
    opportunity_ids = {c["candidate_id"]: c.get("opportunity_id") or c["candidate_id"] for c in candidates["candidates"]}
    programmes = [dict(o, opportunity_id=opportunity_ids[o["id"]]) for o in preview["opportunities"]]
    slugs = programme_slugs(programmes)
    groups = programme_groups(programmes, slugs)
    unverified = known_hand_authored() | pending_extractor()
    sources_by_id = {src["id"]: src for src in preview["sources"]}
    titles = page_titles(groups, sources_by_id)
    seo_titles = seo_page_titles(titles)
    replace_once("</main>", index_section(groups, titles, unverified, TOPIC_HUBS) + "</main>")
    page.write_text(html, encoding="utf-8")

    as_of = preview["as_of"]
    hub_by_id = {hub["id"]: hub for hub in TOPIC_HUBS}
    hub_entries = {hub["id"]: [] for hub in TOPIC_HUBS}
    by_category = {}
    programme_sources_map = {}
    for slug, cards in groups.items():
        sources, seen = [], set()
        for card in cards:
            for src in programme_sources(card, sources_by_id):
                if src["id"] not in seen:
                    seen.add(src["id"])
                    sources.append(src)
        programme_sources_map[slug] = sources
        by_category.setdefault(cards[0].get("category"), []).append({"slug": slug, "title": titles[slug]})
    for cat in by_category:
        by_category[cat].sort(key=lambda item: (item["title"], item["slug"]))

    for slug, cards in groups.items():
        sources = programme_sources_map[slug]
        cat = cards[0].get("category")
        related = [item for item in by_category.get(cat, []) if item["slug"] != slug][:5]
        matched_ids = sorted({hid for c in cards for hid in match_topic_hubs(c, as_of)})
        topic_links = [hub for hub in TOPIC_HUBS if hub["id"] in matched_ids]
        target = output / "p" / slug / "index.html"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_programme(
            cards, slug, sources, unverified, URL, ANALYTICS_HEAD, footer_html, as_of, titles[slug],
            sources_by_id,
            seo_title=seo_titles[slug],
            related_links=related,
            topic_links=topic_links,
        ), encoding="utf-8")

        all_degrees = {d for c in cards for d in (c.get("eligibility") or {}).get("degrees") or []}
        ordered_degrees = [d for d in DEGREE_LABELS if d in all_degrees]
        future_deadlines = sorted({d for c in cards for d in card_future_deadlines(c, as_of)})
        identity_text = ((cards[0].get("eligibility") or {}).get("identity") or {}).get("text") or ""
        reason_text = (cards[0].get("application") or {}).get("reason") or ""
        entry = {
            "slug": slug,
            "title": titles[slug],
            "category": cat,
            "degrees": ordered_degrees,
            "identity": identity_text,
            "reason": reason_text,
            "future_deadlines": future_deadlines,
            "source_url": sources[0]["url"] if sources else "",
            "unverified": any(c["id"] in unverified for c in cards),
        }
        for hid in matched_ids:
            if hid in hub_by_id:
                hub_entries[hid].append(entry)

    hub_paths = []
    for hub in TOPIC_HUBS:
        entries = hub_entries[hub["id"]]
        if hub["id"] == "upcoming":
            entries.sort(key=lambda e: (e["future_deadlines"][0], e["title"], e["slug"]))
        else:
            entries.sort(key=lambda e: (
                0 if e["future_deadlines"] else 1,
                e["future_deadlines"][0] if e["future_deadlines"] else "9999-99-99",
                e["title"],
                e["slug"],
            ))
        hub_dir = output / hub["path"]
        hub_dir.mkdir(parents=True, exist_ok=True)
        (hub_dir / "index.html").write_text(
            render_topic_hub(hub, entries, URL, ANALYTICS_HEAD, footer_html, as_of, len(groups)),
            encoding="utf-8",
        )
        hub_paths.append(hub["path"])

    (output / "sitemap.xml").write_text(sitemap_xml(URL, slugs, extra_paths=hub_paths), encoding="utf-8")
    (output / "robots.txt").write_text(robots_txt(URL), encoding="utf-8")
    (output / "llms.txt").write_text(llms_txt(URL, len(groups), TOPIC_HUBS, as_of), encoding="utf-8")
    (output / "404.html").write_text(not_found_html(URL), encoding="utf-8")
    assets = output / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "docs/assets/opengsa-social-preview.jpg", assets / "opengsa-social-preview.jpg")
    shutil.copy2(ROOT / "docs/assets/favicon.svg", assets / "favicon.svg")
    shutil.copy2(ROOT / "docs/assets/apple-touch-icon.png", assets / "apple-touch-icon.png")
    shutil.copy2(ROOT / "docs/assets/BingSiteAuth.xml", output / "BingSiteAuth.xml")
    build_feeds(output, candidates["candidates"], observations)
    (output / ".nojekyll").touch()
    print(f"Built public site: index.html, {len(groups)} programme pages, {len(hub_paths)} topic hubs, sitemap.xml, robots.txt, llms.txt, BingSiteAuth.xml, feeds, assets, .nojekyll")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
