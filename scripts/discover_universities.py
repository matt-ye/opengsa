"""第 2 階段：大專校院獎助入口探索（設計見 docs/UNIVERSITY-DISCOVERY-DESIGN.md）。

- 對象：名冊（docs/audits/university-roster-verification-2026-11-07.json）中目前沒有任何卡片的學校。
- 每校兩條路都跑，抓過的頁面在同一輪共用：
  - 模型版本（ReAct D）：模型看目前頁面的標題與編號連結，回答「打開第 n 個」或「入口頁是第 n 個」。
    只送連結文字、網址與頁面標題，不送內文；每校最多 MAX_STEPS 步。
  - 規則版本：連結文字或網址含獎助關鍵字的，加上學務處頁面上的同類連結。
- 最終採用：模型找到並通過確認的入口頁優先；模型沒找到或失敗時改用規則的。兩條路的結果都記成案例。
- 確認：入口頁要能讀到，而且是「索引頁」（列出多個獎助連結）或可以直接成卡（not_card_reason 為空）。
- 抓取沿用 scan_sources.Fetcher：robots、同站間隔 3 秒、403／429 暫停該站；每輪請求上限另計（預設 100）。
- 可續跑：已完成的學校記在 state，下一輪接著做。

輸出（work/discovery/）：report.json（每校結果與案例）、issue.md（給使用者勾選網域的清單）。
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from bs4 import BeautifulSoup

from scripts.expand_sources import not_card_reason, prepare_response, read, save
from scripts.providers import PROVIDERS, provider_settings
from scripts.run_source_intake import safe_text
from scripts.scan_sources import AGENT, Fetcher, ScanError, digest, node_get

ROSTER = ROOT / "docs/audits/university-roster-verification-2026-11-07.json"
FREE_POLICIES = ("user_reported_free", "zero_price_free_only")
KEYWORDS = re.compile(r"獎學金|獎助|助學|急難|弱勢|學雜費減免|工讀|scholarship|financial\s*aid", re.I)
EXCLUDE = re.compile(r"名單|榜單|得獎|獲獎|成果|新聞稿|花絮|頒獎|表格下載|申請表")
# 單篇公告的標題：旁邊列了相關文章時，內文區的獎助連結也會超過門檻，要另外排除。
NOTICE = re.compile(r"^【|學年度|學期|\d{4}\s*[-－–]\s*\d{4}\s*年度|申請事宜|辦理|轉知|[（(]自送[)）]")
# 臺灣很多大學用同一套網站系統（rpage）：/p/404-… 是單篇文章，/p/403-…、/p/412-… 才是列表頁。
SINGLE_POST = re.compile(r"/p/404-\d+-\d+\.php")
OFFICE = re.compile(r"學務處|學生事務|生活輔導|生輔|課外活動|課指|學生活動|獎助|行政單位|行政組織|student\s*affairs|osa", re.I)
OFFICE_URL = re.compile(r"(?:^|[./_-])(osa|sa|staf|stu|life|affairs|scholarship|assistance)(?:[./_-]|$)", re.I)
PRIMARY_OFFICE = re.compile(r"學務|學生事務|生活輔導|生輔|student\s*affairs|osa|life", re.I)
# 來源類別（intake_source.CATEGORIES 的值），不是卡片類別。學校獎助頁大多是學雜費、生活與急難類；
# 用 living 才會套上這類頁面放寬的標題與申請對象規則（expand_sources.CATEGORY_RESOURCE、semantic_facts.audience_clause）。
CATEGORY = "living"
INDEX_LINKS = 3
MAX_STEPS = 6
MAX_LINKS = 60
PROMPT = ("你在幫一個台灣獎助學金資料網站，找某所大學的「獎助學金入口頁」：列出多個獎學金、助學金、急難救助或弱勢助學方案的頁面，"
          "通常在學務處或生活輔導組。每一步你會看到目前頁面的標題和編號連結。只回答一個 JSON："
          '{"action":"open","n":編號} 打開一個連結看看；{"action":"answer","n":[編號,...]} 這些就是入口頁（最多 3 個）；'
          '{"action":"none"} 找不到。不要回答其他文字。')


def base_domain(host):
    parts = (host or "").split(".")
    return ".".join(parts[-3:]) if host and host.endswith((".edu.tw", ".gov.tw", ".org.tw")) else ".".join(parts[-2:])


def schools_without_cards(root=ROOT):
    rows = read(ROSTER)["rows"]
    covered = {base_domain(urlsplit(c["source_metadata"]["url"]).hostname)
               for path in (root / "data/candidates").glob("*.json") for c in read(path)["candidates"]}
    return [r for r in rows if base_domain(urlsplit(r["url"]).hostname) not in covered]


class SameSite(set):
    """allowed_hosts 的替身：同一所學校網域下的任何子網域都算（學務處常在 osa.、sa. 等子網域，轉址也常跨子網域）。"""

    def __init__(self, base):
        super().__init__()
        self.base = base

    def __contains__(self, host):
        return bool(host) and (host == self.base or host.endswith("." + self.base))


class Browser:
    """同一輪共用的抓取器：只抓同一所學校網域下的 https 網址，頁面在記憶體快取。"""

    def __init__(self, max_requests, transport=node_get, sleeper=time.sleep):
        self.fetcher = Fetcher({"allowed_hosts": SameSite(""), "max_requests": max_requests, "minimum_host_interval_seconds": 3,
                                "max_run_seconds": 3600}, transport=transport, sleeper=sleeper)
        self.pages = {}

    @property
    def used(self):
        return self.fetcher.count

    def open(self, url, base):
        if url in self.pages:
            return self.pages[url]
        hosts = self.fetcher.config["allowed_hosts"] = SameSite(base)
        if urlsplit(url).hostname not in hosts:
            raise ScanError("off_site")
        response = self.fetcher.get(url, {}, 2 * 1024 * 1024)
        final = response["url"]
        if response["status"] != 200 or "html" not in response["headers"].get("content-type", "").lower():
            page = {"url": final, "status": response["status"], "title": "", "links": [], "prepared": None}
        else:
            soup = BeautifulSoup(response["body"], "html.parser")
            links, seen = [], set()
            for a in soup.select("a[href]"):
                label = " ".join(a.get_text(" ", strip=True).split())[:60]
                target = urljoin(final, a["href"]).split("#")[0]
                if label and target.startswith("https://") and urlsplit(target).hostname in hosts and target not in seen:
                    seen.add(target)
                    # 導覽、頁首、頁尾的連結每頁都一樣，判斷索引頁時不算。
                    menu = bool(a.find_parent(["nav", "header", "footer"]) or a.find_parent(attrs={"role": "navigation"}))
                    links.append({"label": label, "url": target, "menu": menu})
            try:
                prepared = prepare_response({**response, "url": final}, {}, hosts, link_limit=None, broad_links=True,
                                            category=CATEGORY)
            except (ScanError, ValueError):
                prepared = None
            page = {"url": final, "status": 200, "title": (soup.title.get_text(" ", strip=True) if soup.title else "")[:80],
                    "links": links, "prepared": prepared}
        self.pages[url] = self.pages[final] = page
        return page


def keyword_links(page):
    return [l for l in page["links"] if (KEYWORDS.search(l["label"]) or KEYWORDS.search(l["url"])) and not EXCLUDE.search(l["label"])]


def verify(browser, url, base):
    """入口頁要讀得到，而且是索引頁或可以直接成卡。回傳 (是否通過, 依據)。"""
    try:
        page = browser.open(url, base)
    except ScanError as error:
        return False, str(error)
    if page["status"] != 200:
        return False, f"http_{page['status']}"
    # 只數內文區的連結：導覽選單每頁都一樣，數進去的話整個網站每頁都像索引頁。
    count = len(keyword_links({"links": [l for l in page["links"] if not l["menu"]]}))
    title = (page["prepared"] or {}).get("title") or page["title"]
    if NOTICE.search(title) or SINGLE_POST.search(urlsplit(page["url"]).path):
        return False, f"單篇公告，不是入口頁（{count} 個獎助連結）"
    if count >= INDEX_LINKS:
        return True, f"索引頁（{count} 個獎助連結）"
    reason = not_card_reason({"url": page["url"], "category": CATEGORY}, page["prepared"], None) if page["prepared"] else "unreadable"
    return (reason is None), ("可直接成卡" if reason is None else f"不是入口頁（{reason}，{count} 個獎助連結）")


def _office_links(page, visited):
    """找出學務／生輔／行政處室與其常用子網域連結，優先度高的排前面。"""
    candidates = [
        l for l in page["links"]
        if l["url"] not in visited
        and (OFFICE.search(l["label"]) or OFFICE_URL.search(urlsplit(l["url"]).netloc + urlsplit(l["url"]).path))
        and not EXCLUDE.search(l["label"])
    ]
    return sorted(
        candidates,
        key=lambda l: (not PRIMARY_OFFICE.search(l["label"] + " " + l["url"]), l.get("menu", False), len(l["url"])),
    )


def rule_find(browser, home, base):
    """規則版本（最多兩跳）：首頁 -> 行政／學務處室（hop-1，最多 3 站）-> 生輔／獎助子單位（hop-2，每站最多 2 站）。"""
    try:
        page = browser.open(home, base)
    except ScanError:
        return []
    found = keyword_links(page)
    visited = {home, page["url"]}
    explored = 0
    for office in _office_links(page, visited)[:3]:
        if explored >= 5 or browser.used >= browser.fetcher.config["max_requests"]:
            break
        visited.add(office["url"])
        explored += 1
        try:
            sub1 = browser.open(office["url"], base)
        except ScanError:
            continue
        found += keyword_links(sub1)
        for sub_office in _office_links(sub1, visited)[:2]:
            if explored >= 5 or browser.used >= browser.fetcher.config["max_requests"]:
                break
            visited.add(sub_office["url"])
            explored += 1
            try:
                sub2 = browser.open(sub_office["url"], base)
                found += keyword_links(sub2)
            except ScanError:
                continue
    ranked, seen = [], set()
    for link in sorted(found, key=lambda l: (not KEYWORDS.search(l["label"]), len(l["url"]))):
        if link["url"] not in seen:
            seen.add(link["url"])
            ranked.append(link)
    return ranked[:6]


def confirmed_free_list(env=None):
    """依 data/model-providers.json 選出目前環境已有金鑰且確認免費的供應商清單。"""
    environ = env if env is not None else os.environ
    return [
        name for name, cfg in PROVIDERS.items()
        if cfg.get("inference_policy") in FREE_POLICIES
        and any(environ.get(k, "").strip() for k in cfg.get("key_envs", []))
    ]


def ask_model(provider, messages, cache):
    base, model, key_env = provider_settings(provider, os.environ)
    key = digest([model, messages])[:24]
    path = (cache / f"{key}.json") if cache is not None else None
    if path is not None and path.exists():
        return read(path), True
    payload = {"model": model, "temperature": 0, "max_tokens": 60, "messages": messages}
    request = urllib.request.Request(base + "/chat/completions", data=json.dumps(payload).encode(), headers={
        "Authorization": "Bearer " + os.environ[key_env], "Content-Type": "application/json", "User-Agent": AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        text = json.loads(response.read())["choices"][0]["message"]["content"].strip()
    match = re.search(r"\{.*\}", text, re.S)
    result = {"model": model, "raw": text[:200], "action": json.loads(match.group(0)) if match else None}
    if path is not None:
        cache.mkdir(parents=True, exist_ok=True)
        save(path, result)
    return result, False


def listing(page):
    """給模型看的連結：獎助與學務處連結排前面，最多 MAX_LINKS 個。只有連結文字與網址。"""
    links = sorted(
        page["links"],
        key=lambda l: (not KEYWORDS.search(l["label"]), not (OFFICE.search(l["label"]) or OFFICE_URL.search(l["url"]))),
    )[:MAX_LINKS]
    return links, f"頁面標題：{page['title']}\n" + "\n".join(f"{i}. {l['label']} | {l['url']}" for i, l in enumerate(links, 1))


def model_find(browser, home, base, school, provider, cache, budget):
    """ReAct D：模型一步一步選要打開的連結，最後回答入口頁。回傳 (入口頁連結, 步驟紀錄)。"""
    page = browser.open(home, base)
    steps, history = [], []
    for _ in range(MAX_STEPS):
        if budget.get("paused"):
            steps.append({"stop": budget["paused"]})
            return [], steps
        if budget["model_calls"] <= 0:
            steps.append({"stop": "model_budget"})
            return [], steps
        links, text = listing(page)
        # 每一步只送目前頁面的連結，之前的步驟只留一行摘要；整段歷史都送的話 token 越滾越多，容易撞到每分鐘上限。
        done = "\n".join(history)
        messages = [{"role": "system", "content": PROMPT},
                    {"role": "user", "content": f"學校：{school}\n" + (f"已經走過：\n{done}\n" if done else "") + text}]
        result, cached = ask_model(provider, messages, cache)
        budget["model_calls"] -= 0 if cached else 1
        if not cached:
            time.sleep(2)
        action = result["action"] or {}
        steps.append({"page": page["url"], "action": action, "raw": result["raw"][:80]})
        if action.get("action") == "open" and isinstance(action.get("n"), int) and 0 < action["n"] <= len(links):
            target = links[action["n"] - 1]
            try:
                page = browser.open(target["url"], base)
                history.append(f"打開了「{target['label']}」 {target['url']}")
            except ScanError as error:
                history.append(f"「{target['label']}」打不開（{error}），請選別的")
            continue
        if action.get("action") == "answer":
            picks = action.get("n") if isinstance(action.get("n"), list) else [action.get("n")]
            return [links[n - 1] for n in picks if isinstance(n, int) and 0 < n <= len(links)][:3], steps
        return [], steps
    steps.append({"stop": "max_steps"})
    return [], steps


def _resolve_providers(provider):
    if not provider:
        return []
    if provider == "auto_pool":
        return confirmed_free_list()
    if isinstance(provider, (list, tuple)):
        return list(provider)
    return [provider]


def discover(school, browser, provider, cache, budget):
    home = school.get("url")
    base = base_domain(urlsplit(home).hostname)
    case = {"id": school["id"], "name": school["name"], "home": home, "base": base}
    try:
        browser.open(home, base)
    except ScanError as error:
        return {**case, "status": f"home_unreachable:{error}", "entries": []}
    candidates = _resolve_providers(provider)
    paused = budget.setdefault("paused_providers", set())
    model_links, steps = ([], [{"stop": "model_disabled"}])
    if candidates:
        active = [p for p in candidates if p not in paused]
        if not active:
            steps = [{"stop": budget.get("paused", "model_paused_after_429")}]
        elif len(candidates) == 1:
            p = active[0]
            try:
                model_links, steps = model_find(browser, home, base, school["name"], p, cache, budget)
            except urllib.error.HTTPError as error:
                # 記下狀態碼與錯誤訊息（不含金鑰）才查得出原因。429 是限速：這一輪後面的學校都不再叫模型，不重試。
                steps = [{"stop": f"model_error:http_{error.code}", "message": error.read()[:300].decode("utf-8", "replace")}]
                if error.code == 429:
                    paused.add(p)
                    budget["paused"] = "model_paused_after_429"
            except Exception as error:  # 其他模型錯誤也改用規則，原因記下來。
                steps = [{"stop": "model_error:" + type(error).__name__}]
        else:
            attempt_steps = []
            for p in active:
                try:
                    model_links, p_steps = model_find(browser, home, base, school["name"], p, cache, budget)
                    attempt_steps.extend({**s, "provider": p} for s in p_steps)
                    break
                except urllib.error.HTTPError as error:
                    attempt_steps.append({"provider": p, "stop": f"model_error:http_{error.code}",
                                          "message": error.read()[:300].decode("utf-8", "replace")})
                    if error.code in (401, 402, 403, 429):
                        paused.add(p)
                except Exception as error:
                    attempt_steps.append({"provider": p, "stop": "model_error:" + type(error).__name__})
            steps = attempt_steps
            if all(p in paused for p in candidates):
                budget["paused"] = "model_paused_after_429"
    try:
        rule_links = rule_find(browser, home, base)
    except ScanError:
        rule_links = []
    checked = {}
    for link in model_links + rule_links:
        if link["url"] not in checked and browser.used < browser.fetcher.config["max_requests"]:
            checked[link["url"]] = verify(browser, link["url"], base)
    model_ok = [{**l, "basis": checked[l["url"]][1]} for l in model_links if checked.get(l["url"], (False,))[0]]
    rule_ok = [{**l, "basis": checked[l["url"]][1]} for l in rule_links if checked.get(l["url"], (False,))[0]]
    entries, source = (model_ok, "model") if model_ok else (rule_ok[:3], "rule") if rule_ok else ([], "none")
    return {**case, "status": "found" if entries else "not_found", "source": source, "entries": entries,
            "model": {"links": model_links, "accepted": len(model_ok), "steps": steps},
            "rule": {"links": rule_links, "accepted": len(rule_ok)}}


def issue_markdown(results):
    lines = ["# 大專校院獎助入口探索結果", "",
             "勾選要加入巡檢的學校後，請 agent 開 PR 把網域加入 `allowed_hosts`、入口頁設為來源（見 docs/UNIVERSITY-DISCOVERY-DESIGN.md）。", "",
             "| 來源 | 意思 |", "|---|---|", "| model | 模型一步步找到，並通過確認 |", "| rule | 模型沒找到，關鍵字規則找到並通過確認 |", ""]
    for r in results:
        if r["status"] != "found":
            continue
        hosts = sorted({urlsplit(e["url"]).hostname for e in r["entries"]})
        lines.append(f"- [ ] {r['id']} {r['name']}（{r['source']}）網域：{'、'.join(hosts)}")
        # 連結文字是外部內容：進 Issue 前去掉提及與 Markdown 語法。
        lines.extend(f"  - {safe_text(e['label'], 40)}：{e['url']}（{e['basis']}）" for e in r["entries"])
    missing = [f"{r['id']} {r['name']}（{r['status']}）" for r in results if r["status"] != "found"]
    if missing:
        lines += ["", "## 沒找到入口頁", ""] + [f"- {m}" for m in missing]
    return "\n".join(lines) + "\n"


def approved_targets(issue_body, results):
    """Issue 裡勾選的學校，換成 run_hand_replacement.py --targets 吃的網址清單 [{url, category}]。"""
    ticked = set(re.findall(r"^- \[[xX]\] ([A-Z]\d+) ", issue_body, re.M))
    return [{"url": e["url"], "category": CATEGORY} for r in results if r["id"] in ticked and r["status"] == "found" for e in r["entries"]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "work/discovery")
    parser.add_argument("--max-requests", type=int, default=100)
    parser.add_argument("--max-model-calls", type=int, default=150)
    parser.add_argument("--provider", default="groq", help="模型供應商；可用 auto_pool 依免費額度故障轉移，空字串只跑規則")
    parser.add_argument("--limit", type=int, help="本輪最多處理幾校")
    parser.add_argument("--retry-not-found", action="store_true", help="重跑前次狀態為 not_found 的學校")
    parser.add_argument("--approved", type=Path, help="Issue 內文檔：只把勾選的學校寫成 approved-targets.json，不抓取")
    args = parser.parse_args()
    if args.approved:
        targets = approved_targets(args.approved.read_text(encoding="utf-8"), read(args.output / "report.json")["schools"])
        save(args.output / "approved-targets.json", targets)
        print(json.dumps({"approved_entries": len(targets)}, ensure_ascii=False))
        return
    provider = args.provider or None
    if provider == "auto_pool":
        if not confirmed_free_list():
            provider = None
    elif provider:
        if PROVIDERS[provider]["inference_policy"] not in FREE_POLICIES:
            sys.exit("只用確認免費的模型")
        if not any(os.environ.get(k, "").strip() for k in PROVIDERS[provider]["key_envs"]):
            provider = None  # 沒有金鑰就只跑規則
    state_path = args.output / "state.json"
    state = read(state_path) if state_path.exists() else {"done": {}}
    browser = Browser(args.max_requests)
    budget = {"model_calls": args.max_model_calls}

    def is_due(school_id):
        prev = state["done"].get(school_id)
        if prev is None:
            return True
        return bool(args.retry_not_found and prev.get("status") == "not_found")

    todo = [s for s in schools_without_cards() if is_due(s["id"])][: args.limit]
    for school in todo:
        if browser.used >= args.max_requests - 6:
            break
        result = discover(school, browser, provider, args.output / "model-cache", budget)
        state["done"][school["id"]] = result
        save(state_path, state)
        print(json.dumps({"id": school["id"], "status": result["status"], "source": result.get("source"),
                          "requests": browser.used}, ensure_ascii=False), flush=True)
    results = list(state["done"].values())
    save(args.output / "report.json", {"schools": results, "requests_this_run": browser.used,
                                        "model_calls_this_run": args.max_model_calls - budget["model_calls"]})
    (args.output / "issue.md").write_text(issue_markdown(results), encoding="utf-8")
    found = sum(r["status"] == "found" for r in results)
    print(json.dumps({"schools_done": len(results), "found": found, "by_source": {
        s: sum(r.get("source") == s for r in results) for s in ("model", "rule")}, "remaining": len(schools_without_cards()) - len(results)},
        ensure_ascii=False))


if __name__ == "__main__":
    main()
