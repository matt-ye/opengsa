"""有限公開來源掃描；只產生待覆核證據，不改寫網站資料。"""
import argparse
import base64
from copy import deepcopy
import hashlib
import html
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone, timedelta
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
VERSION = "scanner-2"
AGENT = "OpenGSA/0.1 (+https://github.com/matt-ye/opengsa)"
SKIP = re.compile(r"名冊|名單|獲獎|得獎|姓名|學號|身分證|jsessionid|(?<!1)password|token=|login|登入", re.I)
CONTACT = re.compile(r"@|電話|聯絡|承辦|傳真|住址|通訊地址|\b0\d{1,3}[- ]\d{6,}")
KINDS = {
    "deadline_text": r"截止|期限|四週|兩個月|申請時間|受理期間|送達|彙送",
    "eligibility_text": r"資格|年級|在學|候選人|國籍|不得|不含|僅限",
    "amount_text": r"[\d,]+\s*(?:元|萬元)|新[臺台]幣",
    "compatibility_text": r"兼領|重複|分攤|同年度|同性質",
    "version_text": r"修正|修訂|生效|施行|適用",
}


# 待審項目重抓內文保留的請求數（robots＋頁面，約 3 份）。其餘都給掃描。
REFETCH_RESERVE = 6
# 連續失敗的來源輪到時略過幾次：第 1 次失敗不略過，之後 1、3，最多 4。略過不花請求。
MAX_FAILURE_SKIPS = 4
# 重抓這麼多次還抽不到內容就放棄，不再佔佇列和額度；忘掉雜湊，下次輪到會重新當成變更。
MAX_REFETCH_ATTEMPTS = 3
# 重抓內文也需要時間；掃描要留這些秒數給它，否則保留的請求數用不到。
REFETCH_RESERVE_SECONDS = 30
# 連續失敗達這個次數才在報告上提醒；一兩次多半是對方網站暫時的問題。
FAILURE_ALERT_COUNT = 3


class ScanError(Exception):
    pass


def normalized(text):
    return re.sub(r"\s+", " ", text).strip()


def digest(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(value).hexdigest()


def safe_url(url, hosts):
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.hostname not in hosts or parts.username or parts.password
            or parts.port not in (None, 443) or SKIP.search(unquote(url))):
        raise ScanError("url_not_allowed")
    return urlunsplit((parts.scheme, parts.netloc, quote(unquote(parts.path), safe="/()-._~"),
                       quote(unquote(parts.query), safe="=&-._~"), ""))


def robots_policy(text, url):
    """保守子集：適用群組任何Disallow皆禁止，不自動採Allow例外。"""
    applies = False
    agents = []
    in_rules = False
    delay = 0
    target = unquote(urlsplit(url).path + ("?" + urlsplit(url).query if urlsplit(url).query else ""))
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (p.strip() for p in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if in_rules:
                agents = []
                in_rules = False
            agents.append(value.lower())
            applies = any(a == "*" or a in AGENT.lower().split("/", 1)[0] for a in agents if a)
        else:
            in_rules = True
            if not applies:
                continue
            if key == "disallow" and value:
                end = value.endswith("$")
                pattern = re.escape(unquote(value[:-1] if end else value)).replace(r"\*", ".*")
                if re.match(pattern + ("$" if end else ""), target):
                    return False, delay
            if key == "crawl-delay":
                try:
                    seconds = float(value)
                    if 0 <= seconds <= 86400:
                        delay = max(delay, seconds)
                except ValueError:
                    pass
    return True, delay


def pause(seconds):
    """同站間隔的等待。只有在端到端測試把 http_get.cjs 換成讀假網站的版本時才不等；
    兩個條件都要成立（環境變數，加上傳輸程式本身就是讀假網站的），正式執行一律照間隔等。"""
    if os.environ.get("OPENGSA_FIXTURES") and "OPENGSA_FIXTURES" in (ROOT / "scripts/http_get.cjs").read_text(encoding="utf-8"):
        return
    time.sleep(seconds)


def node_get(url, headers, limit):
    try:
        result = subprocess.run(["node", str(ROOT / "scripts/http_get.cjs")],
                                input=json.dumps({"url": url, "headers": headers, "limit": limit}).encode(),
                                capture_output=True, timeout=23)
    except subprocess.TimeoutExpired:
        raise ScanError("transport_timeout")
    if result.returncode:
        timed_out = b"timeout" in (result.stderr or b"").lower()
        raise ScanError("transport_timeout" if timed_out else "transport_error")
    response = json.loads(result.stdout)
    response["body"] = base64.b64decode(response["body"], validate=True)
    return response


class Fetcher:
    def __init__(self, config, transport=node_get, clock=time.monotonic, sleeper=None):
        self.config, self.transport, self.clock, self.sleeper = config, transport, clock, sleeper
        self.started, self.count = clock(), 0
        self.last, self.robots, self.blocked, self.delays, self.robots_checks = {}, {}, {}, {}, {}
        self.in_memory_blocks = {}
        self.in_memory_raw_sha256 = {}
        self.in_memory_semantic_sha256 = {}

    def request(self, url, headers, limit):
        url = safe_url(url, self.config["allowed_hosts"])
        host = urlsplit(url).hostname
        if host in self.blocked:
            raise ScanError(self.blocked[host])
        wait = max(0, self.last.get(host, -1000000) + max(self.config["minimum_host_interval_seconds"], self.delays.get(host, 0)) - self.clock())
        if self.count >= self.config["max_requests"] or self.clock() + wait - self.started >= self.config["max_run_seconds"]:
            raise ScanError("run_budget_exhausted")
        (self.sleeper or pause)(wait)  # 沒指定時用 pause：測試可以整個換掉
        self.count += 1
        self.last[host] = self.clock()
        response = self.transport(url, {"User-Agent": AGENT, "Accept-Encoding": "identity", **headers}, limit)
        if len(response["body"]) > limit:
            raise ScanError("response_too_large")
        if response["status"] in (403, 429):
            reason = f"http_{response['status']}_host_paused"
            self.blocked[host] = reason
            raise ScanError(reason)
        return response

    def permitted(self, url):
        host = urlsplit(url).hostname
        if host not in self.robots:
            robots_url = f"https://{host}/robots.txt"
            response = self.follow(robots_url, {}, 512000, robots=True)
            self.robots_checks[host] = {"status": response["status"], "sha256": digest(response["body"])}
            if response["status"] == 404:
                self.robots[host] = ""  # 404無規則；不是授權重製全文。
            elif response["status"] == 200:
                content = response["body"].decode("utf-8-sig", errors="replace")
                if "<html" in content.lower() or "<!doctype" in content.lower():
                    raise ScanError("robots_not_plain_rules")
                self.robots[host] = content
            else:
                raise ScanError("robots_unavailable")
        allowed, delay = robots_policy(self.robots[host], url)
        self.delays[host] = max(self.delays.get(host, 0), delay)
        if not allowed:
            raise ScanError("robots_denied")

    def follow(self, url, headers, limit, robots=False):
        for _ in range(4):
            url = safe_url(url, self.config["allowed_hosts"])
            if not robots:
                self.permitted(url)
            response = self.request(url, headers, limit)
            if response["status"] in (301, 302, 303, 307, 308):
                url = urljoin(url, response["headers"].get("location", ""))
                continue
            response["url"] = url
            return response
        raise ScanError("redirect_limit")

    def get(self, url, previous, limit):
        headers = {}
        if previous.get("etag"):
            headers["If-None-Match"] = previous["etag"]
        if previous.get("last_modified"):
            headers["If-Modified-Since"] = previous["last_modified"]
        for attempt in range(2):
            try:
                response = self.follow(url, headers, limit)
            except ScanError as error:
                # Same TLS/robots/host budget on retry; never retry access denials or 429.
                if str(error)=="transport_timeout":
                    # 逾時一次就暫停該主機，不重試，免得耗掉時間與請求預算。
                    self.blocked[urlsplit(url).hostname]="transport_timeout_host_paused"
                if str(error)=="transport_error":
                    if attempt==0:continue
                    # 連不上的主機，這一輪其他來源不用再花請求試。
                    self.blocked[urlsplit(url).hostname]="transport_error_host_paused"
                raise
            if response["status"] >= 500 and response["headers"].get("retry-after"):
                self.blocked[urlsplit(url).hostname] = "service_retry_after_deferred"
                raise ScanError("service_retry_after_deferred")
            if response["status"] < 500 or attempt:
                return response
        raise ScanError("unreachable")


def content_roots(soup, selector):
    """選擇器選到的最外層節點。

    格式錯誤的頁面（例如 <body></body></html><html> 之後才是正文）會讓 body 只選到空殼，
    這時改用整份文件；呼叫端要自己排除網頁標題等非正文。
    """
    nodes = soup.select(selector)
    node_ids = {id(node) for node in nodes}
    roots = [node for node in nodes if not any(id(parent) in node_ids for parent in node.parents)]
    if roots and selector == "body" and not any(root.get_text(strip=True) for root in roots):
        return [soup]
    return roots


def html_document(data, source, url, hosts):
    soup = BeautifulSoup(data, "html.parser")
    roots = content_roots(soup, source["body_selector"])
    if not roots:
        raise ScanError("body_selector_changed")
    if roots[0] is soup:
        # 不能整個拿掉 <head>：這類頁面的正文常被解析器塞進沒關閉的 <head> 裡。
        for node in soup.select("title"):
            node.decompose()
    attachments = {}
    attachment_roots = roots + (soup.select(source["attachment_selector"]) if source.get("attachment_selector") else [])
    for root in attachment_roots:
        for anchor in root.select("a[href]"):
            href = urljoin(url, anchor["href"])
            label = normalized(anchor.get_text(" ", strip=True) + " " + unquote(urlsplit(href).path.rsplit("/", 1)[-1]))
            if SKIP.search(label + unquote(href)):
                anchor.decompose()
                continue
            if urlsplit(href).path.lower().endswith(".pdf") and any(term in label for term in source["pdf_include"]):
                try:
                    href = safe_url(href, hosts)
                except ScanError:
                    continue
                attachments[href] = {"url": href, "title": label[:100]}
    for root in roots:
        for node in root.select("script,style,nav,footer,form,noscript"):
            node.decompose()
    lines = []
    structures = []
    from bs4 import NavigableString, Comment, Declaration, Doctype, ProcessingInstruction
    # Join inline markup inside semantic blocks; inserting spaces between DOM text
    # nodes breaks Chinese amounts, negation and dates (e.g. 四<strong>萬</strong>元).
    block_tags={'address','article','aside','blockquote','dd','div','dl','dt','fieldset',
                'figcaption','figure','h1','h2','h3','h4','h5','h6','hr','li','main',
                'ol','p','pre','section','table','tbody','td','th','thead','tfoot','tr','ul'}
    def text_runs(root):
        buffer=[];runs=[]
        def flush(container):
            text=normalized(''.join(buffer));buffer.clear()
            if text:runs.append((text,container))
        def visit(node,container):
            if isinstance(node,(Comment,Declaration,Doctype,ProcessingInstruction)):return
            if isinstance(node,NavigableString):buffer.append(str(node));return
            if node.name=='br':flush(container);return
            boundary=node.name in block_tags
            if boundary:flush(container)
            current=node if boundary else container
            for child in node.children:visit(child,current)
            if boundary:flush(current)
        visit(root,root);flush(root)
        return runs
    tables=soup.find_all('table')
    table_ids={id(table):f'table-{i}' for i,table in enumerate(tables,1)}
    for root in roots:
        section=[]
        for line,parent in text_runs(root):
            heading=parent.find_parent(re.compile('^h[1-6]$')) if not re.match('^h[1-6]$',parent.name or '') else parent
            kind='heading' if heading else 'list_item' if parent.find_parent('li') or parent.name=='li' else 'paragraph'
            if heading:
                level=int(heading.name[1])
                title=normalized(heading.get_text())
                if not section or section[-1]!=(level,title):
                    section=[entry for entry in section if entry[0]<level]+[(level,title)]
            meta={'kind':kind,'section_path':[title for _,title in section]}
            cell=parent if parent.name in ('td','th') else parent.find_parent(['td','th'])
            if cell:
                table=cell.find_parent('table');row=cell.find_parent('tr')
                rows=[r for r in table.find_all('tr') if r.find_parent('table') is table]
                headers=rows[0].find_all(['td','th'],recursive=False) if rows else []
                meta.update(kind='table_cell',table_id=table_ids[id(table)],
                    headers=[normalized(c.get_text()) for c in headers],
                    row_cells=[normalized(c.get_text()) for c in row.find_all(['td','th'],recursive=False)] if row else [],
                    row_index=next((i for i,r in enumerate(rows) if r is row),None),
                    structure_status='complex_spans_require_review' if table.select('[rowspan],[colspan]') else 'preserved')
            lines.append(line);structures.append(meta)
    if source.get("start_marker"):
        marker = source["start_marker"]
        start = next((i for i, line in enumerate(lines) if marker in line), None)
        if start is None:
            raise ScanError("start_marker_changed")
        lines = lines[start:]
        structures = structures[start:]
    text = normalized(" ".join(lines))
    compact = re.sub(r"\s+", "", text)
    # 選到的正文太短跟「讀到正文但找不到標記字」是兩件事，分開回報才不會把讀不懂的頁面當成換了內容。
    if len(text) < source.get("min_text_chars", 80):
        raise ScanError("selected_body_empty")
    if any(re.sub(r"\s+", "", term) not in compact for term in source["required_markers"]):
        raise ScanError("required_marker_missing")
    # 序號是此版萃取正文的定位，非原HTML原始碼行號。
    blocks = [{"locator": f"{source['body_selector']} / text-block {i}", "text": line, **meta}
              for i, (line,meta) in enumerate(zip(lines,structures), 1) if line]
    return blocks, list(attachments.values())[:source["max_pdfs"]]


def pdf_document(data):
    result = subprocess.run([sys.executable, str(ROOT / "scripts/pdf_extract.py")], input=data,
                            capture_output=True, timeout=20)
    if result.returncode:
        raise ScanError("pdf_requires_manual_review")
    pages = json.loads(result.stdout)
    return [{"locator": f"PDF page {page['page']}", "text": normalized(unicodedata.normalize("NFKC",line)),
             "kind":"paragraph","page":page['page'],"structure_status":"pdf_layout_unverified"}
            for page in pages for line in page["text"].splitlines() if normalized(line)]


def office_document(raw, kind):
    """Bounded in-memory OOXML/ODF text extraction; rejects zip bombs and XML entities."""
    try:
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > 2048 or sum(e.file_size for e in entries) > 32_000_000:
                raise ScanError("office_archive_too_large")
            name = "word/document.xml" if kind == "docx" else "content.xml"
            info = archive.getinfo(name)
            if info.file_size > 8_000_000:
                raise ScanError("office_xml_too_large")
            xml = archive.read(name)
    except (zipfile.BadZipFile, KeyError):
        raise ScanError("office_requires_manual_review")
    if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
        raise ScanError("office_xml_entities_rejected")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        raise ScanError("office_requires_manual_review")
    blocks = []
    ns = (
        "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        if kind == "docx"
        else "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
    )
    for node in root.iter():
        if node.tag not in ("{" + ns + "}p", "{" + ns + "}h"):
            continue
        text = "".join(n.text or "" for n in node.iter("{" + ns + "}t")) if kind == "docx" else "".join(node.itertext())
        text = normalized(unicodedata.normalize("NFKC", text))
        if text:
            blocks.append({
                "locator": f"{kind.upper()} paragraph {len(blocks) + 1}",
                "text": text,
                "kind": "paragraph",
                "structure_status": "office_layout_unverified",
            })
    return blocks


def _detect_document_kind(body, content_type):
    ct = (content_type or "").lower()
    head = (body or b"").lstrip(b"\xef\xbb\xbf \t\r\n")[:16]
    if "application/pdf" in ct or head.startswith(b"%PDF-"):
        return "pdf"
    if "wordprocessingml.document" in ct:
        return "docx"
    if "oasis.opendocument.text" in ct:
        return "odt"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(BytesIO(body)) as archive:
                names = set(archive.namelist())
                if "word/document.xml" in names:
                    return "docx"
                if "content.xml" in names:
                    return "odt"
        except zipfile.BadZipFile:
            return None
    return None


def evidence_mentions(blocks, mode="short_excerpt"):
    facts, remaining, seen = [], 120, set()
    for kind, pattern in KINDS.items():
        for block in blocks:
            text = normalized(block["text"])
            if not re.search(pattern, text) or SKIP.search(text) or CONTACT.search(text):
                continue
            match = re.search(pattern, text)
            excerpt = normalized(text[max(0, match.start() - 15):max(0, match.start() - 15) + min(50, remaining)])
            if len(excerpt) < 8 or (kind, excerpt) in seen:
                continue
            facts.append({"field": kind, "normalized_value": None, "evidence": excerpt if mode=="short_excerpt" else None,
                          "evidence_sha256": digest(excerpt), "source_block_sha256": digest(text),
                          "locator": block["locator"], "status": "candidate_requires_human_review"})
            remaining -= len(excerpt)
            seen.add((kind, excerpt))
            break
    return facts


def semantic_digest(blocks, attachments):
    """頁面內文的指紋。計數器、時間戳這類只動原始位元組的變化不算內容改變。"""
    return digest([[normalized(b["text"]) for b in blocks], attachments])


def _initial_kind(source):
    if source.get("format"):
        return source["format"]
    path = urlsplit(source["url"]).path.lower()
    if path.endswith(".pdf"):
        return "pdf"
    if path.endswith(".docx"):
        return "docx"
    if path.endswith(".odt"):
        return "odt"
    return "html"


def scan(config, previous=None, fetcher=None, resolved=None):
    previous = previous or {"documents": {}, "pending": {}}
    state = deepcopy(previous)
    state.update({"version": VERSION, "documents": state.get("documents", {}), "pending": state.get("pending", {}), "failures": state.get("failures", {})})
    fetcher = fetcher or Fetcher(config)
    resolved = resolved or set()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    reports, changed = [], 0
    sources = [s for s in config["sources"] if s.get("enabled", True)]
    start = state.get("next_source_index", 0) % max(1, len(sources))
    ordered = sources[start:] + sources[:start]
    queue = [(source, source["url"], _initial_kind(source), False) for source in ordered]
    deferred_index = None
    while queue:
        source, original_url, kind, is_attachment = queue.pop(0)
        old = previous["documents"].get(original_url, {})
        profile = digest([VERSION, source])
        fetch_previous = old if old.get("profile_sha256") == profile else {}
        report = {"source_id": source["id"], "url": original_url, "kind": kind}
        spent = fetcher.count
        failure = state["failures"].get(original_url)
        try:
            if changed >= config["max_changed_documents"]:
                raise ScanError("changed_document_budget_deferred")
            if failure and failure["skips_left"] > 0:
                failure["skips_left"] -= 1
                raise ScanError("failure_cooldown")
            response = fetcher.get(original_url, fetch_previous, 10 * 1024 * 1024 if kind in ("pdf", "docx", "odt") else 2 * 1024 * 1024)
            status = response["status"]
            if status == 304:
                if not fetch_previous.get("semantic_sha256"):
                    raise ScanError("unexpected_304_without_baseline")
                document = {**old, "last_checked_at": now}
                report["status"] = "unchanged_304"
            elif status == 200:
                content_type = response["headers"].get("content-type", "").lower()
                if kind == "html" and "text/html" not in content_type:
                    detected = _detect_document_kind(response["body"], content_type)
                    if source.get("format") is None and detected in ("pdf", "docx", "odt"):
                        kind = detected
                        report["kind"] = detected
                    else:
                        raise ScanError("unexpected_content_type")
                if kind in ("pdf", "docx", "odt"):
                    blocks = pdf_document(response["body"]) if kind == "pdf" else office_document(response["body"], kind)
                    attachments = []
                    if not is_attachment and source.get("required_markers"):
                        text=re.sub(r"\s+",""," ".join(b["text"] for b in blocks))
                        if any(re.sub(r"\s+","",term) not in text for term in source["required_markers"]):
                            raise ScanError("required_marker_missing")
                else:
                    blocks, attachments = html_document(response["body"], source, response["url"], config["allowed_hosts"])
                if hasattr(fetcher, "in_memory_blocks"):
                    fetcher.in_memory_blocks[original_url] = blocks
                    fetcher.in_memory_raw_sha256[original_url] = digest(response["body"])
                semantic = semantic_digest(blocks, attachments)
                if hasattr(fetcher, "in_memory_semantic_sha256"):
                    fetcher.in_memory_semantic_sha256[original_url] = semantic
                document = {"raw_sha256": digest(response["body"]), "semantic_sha256": semantic,
                            "etag": response["headers"].get("etag"), "last_modified": response["headers"].get("last-modified"),
                            "attachments": attachments, "last_checked_at": now, "final_url": response["url"], "profile_sha256": profile}
                report["status"] = "unchanged" if old.get("semantic_sha256") == semantic and old.get("profile_sha256") == profile else "changed"
                if report["status"] == "changed":
                    revision = digest([original_url, semantic, profile])
                    candidate = {"id": revision, "source_id": source["id"], "url": original_url,
                                 "revision": document, "observed_at": now, "parser": VERSION,
                                 "review_status": "pending", "facts": evidence_mentions(blocks, source.get("evidence_mode", "short_excerpt")),
                                 "extraction_scope": "keyword_evidence_only_not_complete_record",
                                 "evidence_mode": source.get("evidence_mode", "short_excerpt"),
                                 "review_note": source["review_note"]}
                    if revision not in resolved:
                        # 來源已是新版本，舊版本不能再當成待審內容提案。
                        others = {key: item for key, item in state["pending"].items() if item.get("url") != original_url}
                        # 佇列滿只擋新增，其他來源照常檢查。這份文件的雜湊不更新，下一輪仍算變更，不會漏掉。
                        if len(others) >= config["max_pending_candidates"]:
                            raise ScanError("review_backlog_full")
                        state["pending"] = {**others, revision: candidate}
                    changed += 1
            else:
                raise ScanError(f"http_{status}")
            state["documents"][original_url] = document
            state["failures"].pop(original_url, None)
            if kind == "html":
                queue.extend((source, item["url"], "pdf", True) for item in document.get("attachments", []))
        except (ScanError, subprocess.TimeoutExpired) as error:
            report["status"] = str(error) if isinstance(error, ScanError) else "parser_or_request_timeout"
            report["retained_previous"] = bool(old)
            if not is_attachment and deferred_index is None and report["status"] in ("run_budget_exhausted", "changed_document_budget_deferred"):
                deferred_index = sources.index(source)
            # 只有真的花了請求而失敗才算；輪不到、額度用完、被同主機連累、佇列滿都不是來源的問題。
            if fetcher.count > spent and report["status"] not in ("review_backlog_full", "run_budget_exhausted"):
                count = (failure or {}).get("count", 0) + 1
                state["failures"][original_url] = {"count": count, "status": report["status"], "last_failed_at": now,
                                                   "skips_left": min(2 ** (count - 1) - 1, MAX_FAILURE_SKIPS)}
        except Exception as error:
            report["status"] = "unexpected_" + type(error).__name__
            report["retained_previous"] = bool(old)
        reports.append(report)
    state["last_run_at"] = now
    state["next_source_index"] = deferred_index if deferred_index is not None else (start + 1) % max(1, len(sources))
    report = {"version": VERSION, "observed_at": now, "baseline_missing": not bool(previous["documents"]),
              "http_requests": fetcher.count, "changed_documents": changed, "documents": reports,
              "pending_candidates": len(state["pending"]), "model_calls": 0, "official_data_modified": False,
              "robots_checks": getattr(fetcher, "robots_checks", {})}
    return state, report


def markdown_report(state, report):
    def cell(value):
        return html.escape(str(value)).replace("|", "&#124;").replace("`", "&#96;").replace("[", "&#91;").replace("]", "&#93;").replace("\n", " ")
    lines = ["# OpenGSA來源掃描候選報告", "", "僅為待覆核線索；不直接更新正式資料、資格或通知。", "",
             f"HTTP {report['http_requests']}次；變更{report['changed_documents']}份；待覆核{report['pending_candidates']}筆；模型呼叫0次。",
             "", "| 來源 | 類型 | 狀態 |", "|---|---|---|"]
    lines.extend(f"| {cell(d['source_id'])} | {d['kind']} | {cell(d['status'])} |" for d in report["documents"])
    repeated = {url: item for url, item in state.get("failures", {}).items() if item["count"] >= FAILURE_ALERT_COUNT}
    if repeated:
        lines.extend(["", f"## 連續失敗 {FAILURE_ALERT_COUNT} 次以上（來源可能已搬移，請確認）", "", "| 來源URL | 次數 | 最後狀態 |", "|---|---|---|"])
        lines.extend(f"| {cell(url)} | {item['count']} | {cell(item['status'])} |" for url, item in sorted(repeated.items()))
    lines.extend(["", "## 待覆核欄位線索", "", "| 來源URL | 欄位 | 原文短證據 | 定位 |", "|---|---|---|---|"])
    for candidate in state["pending"].values():
        for fact in candidate["facts"]:
            lines.append(f"| {cell(candidate['url'])} | {fact['field']} | {cell(fact['evidence'] or '版權限制：僅保留雜湊，請至來源核對')} | {cell(fact['locator'])} |")
    return "\n".join(lines) + "\n"


def validate_config(config):
    # 請求上限 50 是 2026-11-08 使用者決定的暫時值（原本 20）；主機間隔與 robots 規則不變。
    # 變動文件上限 10、待審上限 60 是 2026-11-09 使用者決定（每週彙整一次資料 PR，一週約 6 輪）。
    if not (0 < config["max_requests"] <= 50 and 0 < config["max_changed_documents"] <= 10
            and 0 < config["max_pending_candidates"] <= 60 and config["minimum_host_interval_seconds"] >= 3
            and 0 < config["max_run_seconds"] <= 180):
        raise ValueError("Configuration exceeds the bounded scan policy")
    active = [s for s in config["sources"] if s.get("enabled", True)]
    if len({s["id"] for s in active}) != len(active) or len({s["url"] for s in active}) != len(active):
        raise ValueError("Duplicate active source ID or URL")
    for source in active:
        safe_url(source["url"], config["allowed_hosts"])
        required = ("title", "body_selector", "required_markers", "pdf_include", "max_pdfs", "review_note", "evidence_mode")
        if any(key not in source for key in required):
            raise ValueError(f"Incomplete source profile: {source['id']}")
        if not isinstance(source["max_pdfs"], int) or not 0 <= source["max_pdfs"] <= 3:
            raise ValueError(f"Invalid attachment budget: {source['id']}")
        if source["evidence_mode"] not in ("hash_only", "short_excerpt"):
            raise ValueError(f"Invalid evidence policy: {source['id']}")
        if source.get("format","html") not in ("html","pdf","docx","odt"):raise ValueError("Unsupported source format")
        known=source.get("known_attachment_urls",[])
        if not isinstance(known,list) or any(not isinstance(url,str) for url in known):raise ValueError("Invalid known attachment list")
        for url in known:
            safe_url(url,config["allowed_hosts"])
            if not urlsplit(url).path.lower().endswith(".pdf"):raise ValueError("Known attachments must be PDF URLs")


def resolved_revisions(reviews_payload, live_bundle):
    """不用再待審的版本：人工在文件層級處置過的，以及已經進資料庫的。"""
    resolved = {card["source_metadata"]["revision_id"] for card in live_bundle["candidates"]}
    for review in reviews_payload["reviews"]:
        if review["action"] == "applied" or review.get("candidate_id"):
            continue  # Per-candidate approval does not resolve every branch of a document.
        resolved.add(review["revision_id"])
    return resolved


def read_any_source(report):
    """這輪有試著讀來源卻全部失敗才算掃描失敗；全部略過或輪不到不算。"""
    tried = [d for d in report["documents"] if d["status"] not in ("failure_cooldown", "run_budget_exhausted", "changed_document_budget_deferred")]
    return not tried or any(d["status"] in ("changed", "unchanged", "unchanged_304", "review_backlog_full") for d in tried)


def same_round_records(candidates, config, fetcher, observed):
    """時間軌用當輪的內文，不多發請求。判斷不出來就不留紀錄，卡片照樣能提案。"""
    from jsonschema import ValidationError
    from scripts.temporal_reextract import same_round_record
    profiles, records = {s["id"]: s for s in config["sources"]}, {}
    for candidate in candidates:
        meta = candidate["source_metadata"]
        blocks, raw = fetcher.in_memory_blocks.get(meta["url"]), fetcher.in_memory_raw_sha256.get(meta["url"])
        if blocks and raw and meta["source_id"] in profiles and candidate["verification"]["status"] in ("passed_automated_checks", "passed_with_gaps"):
            try:
                records[candidate["candidate_id"]] = same_round_record(candidate, blocks, raw, profiles[meta["source_id"]], observed)
            except (ValueError, KeyError, ValidationError):
                continue
    return records


def scan_and_extract(config, previous, fetcher, resolved, reviews_payload, pilot_data, on_scanned=None):
    """掃描後把所有待審項目轉成結構化候選。

    內文只留在當輪記憶體，所以當輪抽到的結果（結構化候選，不是原文）存進 state，下一輪直接沿用。
    還沒抽到的（例如舊 state 留下的）在保留的請求額度內重抓，內容已改就等掃描產生新版本。
    """
    from scripts.extract_candidates import EXTRACTOR_VERSION, refetch_and_extract_candidates
    from scripts.review_candidates import apply_review_ledger, build_review_report
    known = (previous or {}).get("extractions", {})
    waiting = [p for key, p in (previous or {}).get("pending", {}).items() if known.get(key, {}).get("extractor") != EXTRACTOR_VERSION]
    reserve = min(REFETCH_RESERVE, 2 * len(waiting))
    fetcher.config = {**config, "max_requests": config["max_requests"] - reserve,
                      "max_run_seconds": max(config["max_run_seconds"] - REFETCH_RESERVE_SECONDS, 1) if reserve else config["max_run_seconds"]}
    state, report = scan(config, previous, fetcher=fetcher, resolved=resolved)
    fetcher.config = config
    if on_scanned:
        on_scanned(state)
    kept = {key: value for key, value in state.get("extractions", {}).items()
            if key in state["pending"] and value.get("extractor") == EXTRACTOR_VERSION}
    todo = sorted((p for key, p in state["pending"].items() if key not in kept), key=lambda p: p.get("refetch_attempts", 0))
    bundle, refetch_statuses = refetch_and_extract_candidates(
        todo,
        config,
        fetcher=fetcher,
        as_of=datetime.fromisoformat(report["observed_at"]).astimezone(timezone(timedelta(hours=8))).date().isoformat(),
        in_memory_blocks_by_url=fetcher.in_memory_blocks,
    )
    verified_bundle, review_summary, review_md = build_review_report(
        bundle,
        pilot_data,
        scan_report=report,
        reviews_data=reviews_payload,
        refetch_statuses=refetch_statuses,
        in_memory_blocks_by_source=fetcher.in_memory_blocks,
    )
    fresh = {}
    for candidate in verified_bundle["candidates"]:
        if candidate["verification"]["status"] != "needs_context":
            fresh.setdefault(candidate["source_metadata"]["revision_id"], []).append(candidate)
    abandoned = []
    for stub in todo:
        if stub["id"] in fresh:
            continue
        stub["refetch_attempts"] = stub.get("refetch_attempts", 0) + 1
        if stub["refetch_attempts"] >= MAX_REFETCH_ATTEMPTS:
            state["pending"].pop(stub["id"])
            state["documents"].pop(stub["url"], None)
            abandoned.append(stub["url"])
    report["abandoned_pending"] = abandoned
    verified_bundle["candidates"] = [c for c in verified_bundle["candidates"] if c["source_metadata"]["revision_id"] in state["pending"]]
    # 上一輪抽好的卡沒有內文可重驗，但人工處置要照最新台帳。
    reviews_by_revision = {}
    for entry in reviews_payload["reviews"]:
        reviews_by_revision.setdefault(entry["revision_id"], []).append(entry)
    carried = [apply_review_ledger(candidate, reviews_by_revision) for value in kept.values() for candidate in value["candidates"]]
    verified_bundle["candidates"] = verified_bundle["candidates"] + carried
    review_summary["carried_forward_candidates"] = len(carried)
    if carried:
        review_md += f"\n另有 {len(carried)} 筆沿用先前讀到的內容，這輪沒有重新抓取。\n"
    state["extractions"] = {**kept, **{key: {"extractor": EXTRACTOR_VERSION, "candidates": rows, "temporal": same_round_records(rows, config, fetcher, report["observed_at"])}
                                       for key, rows in fresh.items()}}
    report["http_requests"] = fetcher.count
    return state, report, verified_bundle, review_summary, review_md


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "data/scan-sources.json")
    parser.add_argument("--state", type=Path, default=ROOT / "work/scanner/state.json")
    parser.add_argument("--output", type=Path, default=ROOT / "work/scanner/report")
    parser.add_argument("--reviews", type=Path, default=ROOT / "data/scan-reviews.json")
    parser.add_argument("--check-config", action="store_true", help="Offline validation; no requests or files written")
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    from scripts.review_candidates import validate_review_ledger
    try:
        validate_config(config)
        reviews_payload = json.loads(args.reviews.read_text(encoding="utf-8"))
        validate_review_ledger(reviews_payload)
    except (ValueError, KeyError) as error:
        parser.error(str(error))
    if args.check_config:
        print("PASS: source configuration and review ledger (offline)")
        return None
    old = json.loads(args.state.read_text(encoding="utf-8")) if args.state.exists() else None
    if old and old.get("version") != VERSION:
        parser.error("State version differs; preserve it and select a new state path")

    def persist(state):
        args.state.parent.mkdir(parents=True, exist_ok=True)
        temp = args.state.with_suffix(".new.json")
        temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(args.state)

    resolved = resolved_revisions(reviews_payload, json.loads((ROOT / "data/candidates/source-review.json").read_text(encoding="utf-8")))
    if old:
        for revision in resolved:
            old.get("pending", {}).pop(revision, None)
    pilot_data = json.loads((ROOT / "data/pilot.json").read_text(encoding="utf-8"))
    state, report, verified_bundle, review_summary, review_md = scan_and_extract(
        config, old, Fetcher(config), resolved, reviews_payload, pilot_data, on_scanned=persist)
    persist(state)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "candidates.json").write_text(json.dumps(list(state["pending"].values()), ensure_ascii=False, indent=2), encoding="utf-8")
    (args.output / "summary.md").write_text(markdown_report(state, report), encoding="utf-8")
    temporal = {key: record for value in state["extractions"].values() for key, record in value.get("temporal", {}).items()}
    (args.output / "temporal-records.json").write_text(json.dumps(temporal, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.output / "structured-candidates.json").write_text(json.dumps(verified_bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.output / "review-diff.json").write_text(json.dumps(review_summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.output / "model-usage.json").write_text(json.dumps(review_summary.get("model_usage", {}), ensure_ascii=False, indent=2), encoding="utf-8")
    (args.output / "review-summary.md").write_text(review_md, encoding="utf-8")
    report["model_calls"] = review_summary.get("model_calls", 0)
    (args.output / "scan-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: report[key] for key in ["http_requests", "changed_documents", "pending_candidates", "model_calls", "official_data_modified"]}))
    return report


if __name__ == "__main__":
    report = run()
    if report is not None and not read_any_source(report):
        sys.exit(1)
