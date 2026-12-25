"""Resumable, rules-only source expansion. Writes review artifacts, never publishes."""
import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime,timezone,timedelta
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit
import zipfile
import xml.etree.ElementTree as ET

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from bs4 import BeautifulSoup
from scripts.audit_sources import canonical_url
from scripts.scan_sources import Fetcher,ScanError,node_get,digest,safe_url,html_document,content_roots,pdf_document,SKIP
from scripts.source_chains import document_url,discover_links,publication
from scripts.document_ir import prepare_document,document_manifest,VERSION as IR_VERSION
from jsonschema import ValidationError
from scripts.extract_candidates import extract_from_in_memory_blocks,DisabledModelAdapter,EXTRACTOR_VERSION,announced_deadlines
from scripts.semantic_facts import discover_identity,title_line,NOT_TITLE_LINE,TITLE_LINE

VERSION='expansion-1'
DENIED=re.compile(r'robots_|http_403|http_429|service_retry_after')
RESOURCE=re.compile(r'獎學金|獎助學金|論文獎|著作獎|培育計畫|研究獎勵|人社論文獎勵|撰寫博士論文|補助博士生赴國外研究|出席.*會議.*補助|(?:scholarship|fellowship|travel grant)',re.I)
# 急難救助、家庭補助與學生優惠的頁面不寫「獎學金」。只在這兩類來源放寬，獎學金來源維持原規則，排程掃描不多出雜卡。
# 「學研 GPU 額度」這種學研算力方案不寫學生或教育，靠「學研」或「GPU／算力額度」認。
AI_RESOURCE=re.compile(r'學生|教師|教育|研究人員|研究者|學研|(?:GPU|算力)\s*(?:使用|免費)?額度|students?|educat|academic|campus|scientists?|researchers?|\bAPIs?\b|REST\s*API|Web\s*API|Workers\s*AI|\bNIM\b|Rate\s*Limits?|Usage\s+and\s+rate\s+limits?|Pricing|Developers?',re.I)
GENERIC_DOCS_HEADING=re.compile(r'^(?:pricing|rate\s*limits?|limits?|usage\s+and\s+rate\s+limits?|documentation|api\s*reference|overview|quickstart|authentication)$',re.I)
CATEGORY_RESOURCE={
    'living':re.compile(r'急難|慰助|濟助|慰問金|紓困|助學金|就學(?:金|補助)|學雜費減免|托教補助|扶助|生活津貼|培力計畫|助學計畫|幼兒園|托育|獎學|學金|補助'),
    # 學生優惠與開放研究 API 來源是人工挑的產品／官方文件頁，標題提到學生、教育、研究人員或 API／速率／定價就算。
    'ai':AI_RESOURCE,
    'research_tools':AI_RESOURCE}

def resource_title(title,category=None):
    pattern=CATEGORY_RESOURCE.get(category)
    return bool(RESOURCE.search(title or '') or (pattern and pattern.search(title or '')))

INDEX=re.compile(r'^(?:最新消息|最新公告|獎學金|獎助學金|學生獎學金|學生事務|相關辦法|法規|首頁|(?:校[內外])?獎(?:助)?學金(?:聯合)?(?:申請)?(?:資訊|公告|公告資訊網|申請辦法)|news|scholarships?)$',re.I)
# 「碩博士論文獎助最新公告」這種分類列表頁的標題，結尾是最新公告或最新消息。只用在不成卡的判斷，不影響選標題。
LISTING_SUFFIX=re.compile(r'(?:最新消息|最新公告)$')
# 審查結果與名單公告是已經申請過的結果，不是可以申請的方案。
INFORMATION=re.compile(r'說明會|發放訊息|發放通知|(?:查核|審查|審核)結果|(?:核定|錄取)名單|QA整理|影片.*簡報|(?:Q\s*&\s*A|FAQ)',re.I)
# 全庫擴展的預設界限；提交流程要從入口頁往下走，放寬連結範圍，並把附件也當成可能的方案文件。
DEFAULT_OPTIONS={'follow_roles':('policy',),'max_children':8,'link_limit':8,'broad_links':False,'document_candidates':False,'group_documents':False}
INTAKE_OPTIONS={'follow_roles':('policy','related_call'),'max_children':40,'link_limit':None,'broad_links':True,'document_candidates':True,'group_documents':True,'link_announcements':True}
INDEX_LINK_COUNT=3
# 折行的前半段要像單位名稱（「○○大學醫學院研究生」「○○學系」）；「最新消息」「教務處」這種導覽或處室字不接。
UNIT_PREFIX=re.compile(r'(?:大學|學院|學系|研究所|系|所|中心|基金會|學會|協會|公會|醫院|研究生|大學生)$')

def document_heading(blocks,category=None):
    """辦法類附件的前幾行通常就是正式名稱（「○○獎勵辦法」），比連結文字（「附件1獎勵辦法」）準。
    名稱折成兩行（「○○大學醫學院研究生」「傑出論文獎勵辦法」）時接上前一行；前一行要是沒有數字與標點的短行。"""
    texts=[b['text'].strip() for b in blocks[:5]]
    for i,text in enumerate(texts):
        if not title_line(text):continue
        before=texts[i-1] if i else ''
        if (before and len(before)<=30 and UNIT_PREFIX.search(before) and not text.startswith(before)
                and not re.search(r'[\d０-９【】（）()，,。；;：:、]|通過|發布|修正|修訂',before)
                and not NOT_TITLE_LINE.search(before) and not TITLE_LINE.search(before)):
            text=before+text
        if resource_title(text,category):return text
    return ''

# 「接受捐贈獎學金行政運作及管理作業要點」是學校怎麼收捐款的規定，不是給學生申請的方案。
ADMIN=re.compile(r'教師(?:評審|評鑑|遴選)|院長選任|校長遴選|經費稽核委員會|預算分配委員會|電腦中心設置|接受捐[贈款].{0,20}(?:要點|作業|規定|辦法)')
ACADEMIC_YEAR=re.compile(r'(?<!\d)(\d{3})(?:\s*學年度|-[12](?!\d))')
ROC_DATE=re.compile(r'(?<!\d)(\d{3})\s*年\s*\d{1,2}\s*月')

def today():return datetime.now(timezone(timedelta(hours=8))).date()

def past_year_title(title):
    """標題寫的是往年公告：學年度早兩年以上；或早一年、而且標題裡的申請日期（民國年）也在去年以前。
    早一年的常是「上一學年成績」的獎學金，今年才收件，看不出是往年就照常成卡。八月起算新學年度。"""
    years=[int(y) for y in ACADEMIC_YEAR.findall(title or '')]
    if not years:return False
    day=today();current=day.year-1911-(day.month<8);newest=max(years)
    if newest<current-1:return True
    dates=[int(y) for y in ROC_DATE.findall(title or '')]
    return newest==current-1 and bool(dates) and max(dates)<day.year-1911

def read(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def save(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.new');temp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');temp.replace(path)
def now():return datetime.now(timezone.utc).isoformat(timespec='seconds')
def fingerprint():
    dependencies=['scripts/source_chains.py','scripts/extract_candidates.py','scripts/verify_candidates.py','scripts/semantic_facts.py','schema/candidate.schema.json']
    return digest([Path(__file__).read_text(encoding='utf-8'),VERSION,EXTRACTOR_VERSION,IR_VERSION,
        *[(ROOT/path).read_text(encoding='utf-8') for path in dependencies]])

def office_blocks(raw,kind):
    """Bounded OOXML/ODF conversion in memory; never follows external relationships."""
    with zipfile.ZipFile(BytesIO(raw)) as archive:
        entries=archive.infolist()
        if len(entries)>2048 or sum(e.file_size for e in entries)>32_000_000:raise ScanError('office_archive_too_large')
        name='word/document.xml' if kind=='docx' else 'content.xml'
        info=archive.getinfo(name)
        if info.file_size>8_000_000:raise ScanError('office_xml_too_large')
        xml=archive.read(name)
    if b'<!DOCTYPE' in xml.upper() or b'<!ENTITY' in xml.upper():raise ScanError('office_xml_entities_rejected')
    root=ET.fromstring(xml);blocks=[]
    namespace='http://schemas.openxmlformats.org/wordprocessingml/2006/main' if kind=='docx' else 'urn:oasis:names:tc:opendocument:xmlns:text:1.0'
    for node in root.iter():
        if node.tag not in ('{'+namespace+'}p','{'+namespace+'}h'):continue
        text=''.join(n.text or '' for n in node.iter('{'+namespace+'}t')) if kind=='docx' else ''.join(node.itertext())
        text=re.sub(r'\s+',' ',text).strip()
        if text:blocks.append({'locator':kind.upper()+' paragraph '+str(len(blocks)+1),'text':text,'kind':'paragraph','structure_status':'office_layout_unverified'})
    return blocks

BARE_CATEGORY=re.compile(r'(?:申請)?(?:急難(?:救助|慰助|濟助)|助學金|獎助學金|生活助學金)')
LABELLED_NAME=re.compile(r'(?:法規|福利|計畫|方案|補助|獎助)?名\s*稱\s*[：:]?\s*(.*)')

def labelled_name(soup,category=None):
    """「名稱：X」或「福利名稱：」下一行 X；只收看得出是方案的值。"""
    lines=[line.strip() for line in soup.get_text('\n').splitlines() if line.strip()]
    for i,line in enumerate(lines):
        match=LABELLED_NAME.fullmatch(line)
        if match:
            value=(match.group(1) or (lines[i+1] if i+1<len(lines) else '')).strip()
            if 4<=len(value)<=80 and resource_title(value,category):
                # 短名稱（「申請急難救助」）看不出是誰辦的，附上網站名稱。
                site=soup.title.get_text(' ',strip=True) if soup.title else ''
                return f'{value}（{site}）' if len(value)<=8 and site and site!=value else value
    return ''

BODY_SELECTORS=('article','.article-center','main','[role=main]','#content','.content')

def body_selector(soup):
    """正文容器：依序取第一個找得到的。產品頁的「延伸閱讀」小卡片也是 <article>，
    它整個包在後面的容器（例如 main）裡、字數不到那個容器的一成，就跳過它，不然只會讀到小卡片。"""
    found=[s for s in BODY_SELECTORS if soup.select_one(s)]
    size=lambda nodes:sum(len(n.get_text(' ',strip=True)) for n in nodes)
    for i,s in enumerate(found):
        nodes=soup.select(s)
        teaser=any(all(outer in n.parents for n in nodes) and size(nodes)*10<size([outer])
                   for o in found[i+1:] for outer in [soup.select_one(o)])
        if not teaser:return s
    return 'body'

def prepare_response(response,profile,hosts,link_limit=8,broad_links=False,category=None):
    raw=response['body'];ctype=response['headers'].get('content-type','').lower();url=response['url']
    soup=None;links=[];published=None;title=None
    if raw.startswith(b'%PDF'):
        kind='pdf';blocks=pdf_document(raw)
    elif raw.startswith(b'PK'):
        with zipfile.ZipFile(BytesIO(raw)) as z:
            kind='docx' if 'word/document.xml' in z.namelist() else 'odt' if 'content.xml' in z.namelist() else 'unsupported'
        if kind=='unsupported':raise ScanError('unsupported_archive')
        blocks=office_blocks(raw,kind)
    elif 'text/html' in ctype:
        kind='html';soup=BeautifulSoup(raw,'html.parser')
        if soup.select('input[type=password]'):raise ScanError('login_form_not_processed')
        for form in soup.select('form'):form.unwrap()
        selector=profile.get('body_selector') or body_selector(soup)
        source={'body_selector':selector,'required_markers':profile.get('required_markers',[]),'pdf_include':[],'max_pdfs':0}
        # 提交流程要看短頁：公告可能只有一句話加附件，字數少不代表沒有內容。
        if broad_links:source['min_text_chars']=1
        blocks,_=html_document(str(soup).encode(),source,url,hosts)
        roots=content_roots(soup,selector)
        heading=next((r.select_one('h1') for r in roots if r.select_one('h1')),None)
        meta=soup.select_one('meta[property="og:title"]')
        is_ai=category in ('ai','research_tools')
        heading_text=heading.get_text(' ',strip=True) if heading else ''
        meta_text=meta.get('content','') if meta else ''
        page_title_text=soup.title.get_text(' ',strip=True) if soup.title else ''
        # 開放 API 官方文件頁的 h1 常只是「Pricing」「Rate Limits」「Documentation」，改優先取含產品名稱的 og:title 或 <title>。
        raw_names=(meta_text,page_title_text,heading_text) if (is_ai and GENERIC_DOCS_HEADING.fullmatch(heading_text)) else (heading_text,meta_text,page_title_text)
        # h1、og:title、<title> 依序看：先取看得出是方案的；都看不出就取第一個有字的（有些網站的 h1 是空的 logo）。
        names=[re.sub(r'\s*#+$','',t.strip()) if is_ai else t.strip() for t in raw_names if t and t.strip()]
        title=next((t for t in names if resource_title(t,category) and not INDEX.fullmatch(t)),names[0] if names else '')
        # Generic site headings often hide the actual article title in a lower heading.
        if not resource_title(title,category) or INDEX.fullmatch(title):
            found=[n.get_text(' ',strip=True) for root in roots for n in root.select('.news-title,.article-title,.entry-title,h2,h3')
                if resource_title(n.get_text(' ',strip=True),category) and not INDEX.fullmatch(n.get_text(' ',strip=True)) and len(n.get_text(' ',strip=True))<=200]
            options=list(dict.fromkeys(found))
            # 產品頁會重複放同一個方案小標題，常見問題只出現一次：學生優惠來源取出現最多次的那個。
            if is_ai and len(options)>1:
                ranked=sorted(options,key=found.count,reverse=True)
                if found.count(ranked[0])>found.count(ranked[1]):options=ranked[:1]
            if len(options)==1:
                # 產品頁的小標題常只寫「學生方案」，要接上產品名才看得出是哪個方案。
                title=f'{title} {options[0]}' if is_ai and title and len(options[0])<=8 else options[0]
        # 政府網站常把名稱放在「名稱：…」「福利名稱：…」欄位，網站標題只是系統名稱（「福利補助自己查」）。
        # h1 本身看不出是方案時，名稱欄位比網站標題準。
        if not (heading and resource_title(heading.get_text(' ',strip=True),category)):
            title=labelled_name(soup,category) or title
        # 標題只寫類別（「急難濟助」）時看不出是誰辦的，會被提案當成泛稱擋掉；接上網站名稱
        # （<title> 最後一段，例如「行天宮五大志業網」），真方案才不會被誤擋。
        # 「急難救助 | 逢甲大學-學生事務處」：有校名的那段才看得出是誰辦的，處室名稱看不出。
        parts=re.split(r'\s*[|｜∣\-－–]\s*',soup.title.get_text(' ',strip=True)) if soup.title else ['']
        site=next((p for p in parts if re.search(r'(?:大學|學院)$',p)),parts[-1])
        if BARE_CATEGORY.fullmatch(title.strip()) and site and not BARE_CATEGORY.fullmatch(site) and site not in title:
            title=f'{title.strip()}（{site}）'
        if SKIP.search(title):raise ScanError('private_or_result_title_not_processed')
        links=discover_links(raw,url,hosts,selector,limit=link_limit,broad=broad_links)
        links=[l for l in links if not SKIP.search(l['label']) and not ADMIN.search(l['label'])]
        pub=publication(soup,blocks,url);published=pub if pub[0] else None
    else:raise ScanError('format_parser_deferred')
    # 學生優惠的產品頁把資格放在動態區塊，標題常是唯一寫明對象的地方；只在這類來源把標題當成可引用的區塊。
    # 其他來源不加，否則所有文件的版本雜湊都會變，排程掃描會把每個來源都當成有變動。
    if category in ('ai','research_tools') and title and blocks and not any(b['text']==title for b in blocks):
        blocks=[{'locator':'html title','text':title,'kind':'heading'}]+blocks
    if not blocks or (sum(len(b['text']) for b in blocks)<80 and not broad_links):raise ScanError('insufficient_document_text')
    return {'kind':kind,'blocks':blocks,'links':links,'title':title,'publication':published}

# 頁面讀到了卻不成卡的原因。記在每份文件上並在摘要統計，調規則時直接看卡在哪一關，不用逐頁除錯。
NOT_CARD_REASONS={'index_page':'索引頁（列出多個方案）','category_not_carded':'這個類別不成卡','document_not_html':'不是 HTML 的附件',
    'site_root_page':'網站首頁','listing_title':'列表頁標題','admin_title':'行政公告標題','information_title':'說明會或資訊類標題','past_year_title':'過去學年度的公告',
    'title_not_a_program':'標題看不出是方案','no_eligibility_sentence':'找不到申請資格或申請對象',
    'not_announced_programme':'公告底下的文件，但不是公告點名的方案'}

# 公告點名的方案：辦法名稱去掉「獎勵辦法／要點…」和前面的校院名稱，剩下的方案名稱要出現在公告標題裡。
PROGRAMME_SUFFIX=re.compile(r'(?:獎勵|設置|實施|申請|作業|甄選)?(?:辦法|要點|簡章|須知)$')

def programme_core(title):
    core=PROGRAMME_SUFFIX.sub('',re.sub(r'\s+','',title or ''))
    # 「大學生」「大學部」的「大學」不是校名，不能從那裡切。
    return re.sub(r'^.*(?:大學(?![生部])|學院|學校)','',core)

def announces(announcement_title,title):
    core=programme_core(title)
    return len(core)>=4 and core in re.sub(r'\s+','',announcement_title or '')

def referenced(url,text):
    # 公告正文用純文字寫出的網址。解析器會把查詢參數裡的 &LT 當成舊式實體轉成「<」，兩種寫法都認。
    return any(v in text for v in (url,url.replace('&LT','<'),url.replace('&lt','<')))

def not_card_reason(row,prepared,known,documents=False):
    """回傳不成卡的原因代碼（見 NOT_CARD_REASONS）；會成卡回傳 None。"""
    if known:return None
    title=prepared['title'] or ''
    if row['category'] in ('rights','agency','startup','unclassified'):return 'category_not_carded'
    if prepared['kind']!='html' and not documents:return 'document_not_html'
    if urlsplit(row['url']).path=='/':return 'site_root_page'
    if INDEX.fullmatch(title) or LISTING_SUFFIX.search(title):return 'listing_title'
    if ADMIN.search(title):return 'admin_title'
    if INFORMATION.search(title):return 'information_title'
    if past_year_title(title):return 'past_year_title'
    if not resource_title(title,row['category']):return 'title_not_a_program'
    claim=discover_identity(prepared['blocks'],row['category'])
    if not (claim and claim['kind']=='eligibility_clause'):return 'no_eligibility_sentence'
    return None

def named_candidate(row,prepared,known,documents=False):
    return not_card_reason(row,prepared,known,documents)is None

def clean_title(title):
    """公告標題去掉網站名稱、公告分類與轉知字樣。截止日留著，讀者用得到。"""
    text=re.sub(r'\s+[-－]\s+[^-－]*(?:大學|學院|學務處|事務處|組)[^-－]*$','',(title or '').strip())
    # 表情符號、開頭的檔案編號（01-1、02_）、結尾的日期（115.6.30）都不是方案名稱。
    text=re.sub(r'[\U0001F000-\U0001FAFF☀-➿️]','',text)
    text=re.sub(r'^(?:0\d(?:-\d+)?|\d{2}-\d+|\d{2}_)[_.\s]*(?=\D)','',text)
    text=re.sub(r'\s*\d{2,3}\.\d{1,2}\.\d{1,2}$','',text)
    text=re.sub(r'^【[^】]*(?:公告|訊息|獎學金|獎助學金|組|處|中心|室)】\s*','',text)
    # 「急難救助（學生事務處）」：括號裡的校內處室不是方案名稱。政府、基金會等主辦單位（「嘉義市政府社會處」）留著。
    text=re.sub(r'[（(](?:學生事務處|學務處|生活輔導組|生輔組|校安中心|德育中心|課外活動組|學生輔導中心)[）)]$','',text)
    # 「(申請日期:115/8/7~115/9/21) 115-1學期隆玉獎學金」：開頭的申請日期和緊接的學期代碼不是方案名稱。
    text=re.sub(r'^[(（]\s*(?:申請|收件)(?:日期|期間|時間)\s*[:：][^)）]*[)）]\s*(?:\d{3}-[12]\s*學期\s*)?(?=\S)','',text)
    # 「國立嘉義大學-學生事務處生活輔導組-…」：處室名稱不是方案名稱；校名留著，讀者才知道是哪一校。
    text=re.sub(r'^([^-－\s]*大學)\s*[-－]\s*[^-－\s]*(?:處|組)\s*[-－]\s*',r'\1',text)
    # 法規資料庫的頁面標題帶系統名稱，例如「教育部主管法規共用系統-法規內容-…」。
    text=re.sub(r'^[^-－]*法規[^-－]*[-－]法規內容[-－]\s*','',text)
    # 附件編號與檔名裡的民國日期不是方案名稱；去掉後，同一方案的附件才會被當成同標題去重。
    text=re.sub(r'^附件\s*\d+\s*[：:]\s*','',text)
    text=re.sub(r'(?<=\D)[-_\s]?\d?1\d{6}(?:版)?$','',text)
    text=re.sub(r'^(?:轉知|轉發)\s*(?:[「『]([^」』]+)[」』].*)?',lambda m:m.group(1) or '',text)
    # 警語與「｜某某申請說明」這種尾巴不是方案名稱；截止日照舊保留。
    text=re.sub(r'[⛔️\s]*逾時視同放棄[！!]*$','',text)
    text=re.sub(r'\s*[｜|]\s*[^｜|]*(?:申請說明|說明會?|簡介)$','',text)
    # 法規檔名尾巴（「_111.04.28行政會議通過」「(1120517修訂)」）不是方案名稱。
    text=re.sub(r'[_\s]*\d{2,3}\.\d{1,2}\.\d{1,2}\S{0,8}(?:通過|修正|修訂)$','',text)
    text=re.sub(r'\s*[（(]\d{7}(?:修正|修訂)[）)]$','',text)
    # 「政府「急難紓困實施方案」新修正」：引號裡才是方案名稱。
    text=re.sub(r'^[^「『]{0,6}[「『]([^」』]+)[」』](?:新)?修正$',r'\1',text)
    # 「本校「還願助學金」新增補助…」：異動公告，引號裡才是方案名稱。
    text=re.sub(r'^(?:本校|政府)?[「『]([^」』]+)[」』]新增.*$',r'\1',text)
    # 「宋恭源獎學金，是一份陪伴學生向前走的支持。」：宣傳句，只留逗號前的方案名稱。
    text=re.sub(r'^(\S{2,30}?(?:獎學金|助學金|計畫))[，,]\s*是[^，,]*[。！!]?$',r'\1',text)
    return re.sub(r'^公告\s*[「『]([^」』]+)[」』]$',r'\1',text).strip() or title


def generic_title(title):
    return bool(BARE_CATEGORY.fullmatch(title.strip()) or INDEX.fullmatch(title.strip()))

def profile_for(row,prepared,known):
    if known:
        profile=deepcopy(known)
        # 舊設定的標題只寫類別（「急難濟助」）會被提案當成泛稱擋掉，這張卡就再也更新不了；
        # 這次讀到的標題接上了網站名稱，就改用它。
        # 舊標題是泛稱（「校外獎助學金申請資訊」）或清完只剩類別（「急難救助（學生事務處）」）也一樣。
        fresh=clean_title(prepared['title']) or ''
        cleaned=clean_title(profile.get('title')) or ''
        if fresh and generic_title(cleaned) and not generic_title(fresh):
            profile['title']=fresh
        # 舊設定存的是當時的標題；清理規則改進後也要套上，否則這張卡永遠帶著舊雜訊。清完只剩類別名稱就不動。
        elif profile.get('title') and not generic_title(cleaned):profile['title']=cleaned
        return profile
    category,kind={'award':('outcome_award','award'),'mobility':('international_conference','travel_grant'),
        'living':('living_tuition','scholarship'),'foundation':('living_tuition','scholarship'),'campus':('living_tuition','scholarship'),
        'identity':('living_tuition','scholarship'),'ai':('research_tools','tool_subscription'),
        'research_tools':('research_tools','tool_subscription')}.get(row['category'],('living_tuition','scholarship'))
    # 一般獎學金不能預設成博士：只有標題明說只給博士才算，碩博並列或博士後都不算。
    if kind=='scholarship':
        if re.search(r'急難',prepared['title'] or ''):category='living_emergency'
        elif re.search(r'博士(?!後)|ph\.?d|doctoral',prepared['title'] or '',re.I) and not re.search(r'碩|大學部|學士|master',prepared['title'] or '',re.I):category='phd_research'
    if re.search(r'赴國外研究|境外研究|出國(?:學習|研修|進修|留學|實習)|交換學生|海外研修|留學獎學金',prepared['title'] or ''):category,kind='overseas_research','travel_grant'
    if re.search(r'校長獎|院長獎|論文獎|著作獎',prepared['title'] or ''):category,kind='outcome_award','award'
    # Routing tags are preliminary; unknown degree/year/college remain unknown.
    return {'id':'discovery-'+row['id'].lower(),'title':clean_title(prepared['title']),'url':row['url'],
        'body_selector':'body','required_markers':[],'pdf_include':[],'max_pdfs':0,
        'review_note':'自動發現候選；具名／角色／範圍尚待覆核，不因本站網址推定個人資格。',
        'evidence_mode':'hash_only','category':category,'resource_kind':kind,
        'scope':'ntu' if urlsplit(row['url']).hostname.endswith('.ntu.edu.tw') else 'nationwide'}

def initial_state(inventory,preflight=0):
    if type(preflight) is not int or not 0<=preflight<=1200:raise ValueError('invalid_preflight_budget')
    urls=[r['url'] for r in inventory['rows']]
    if len(urls)!=len(set(urls)):raise ValueError('duplicate_inventory_url')
    return {'version':VERSION,'pipeline_sha256':fingerprint(),'inventory_sha256':digest(inventory),'started_at':now(),
        'http_requests':preflight,'preflight_http_requests':preflight,'batch_requests':{},'records':{},'new_sources':{},'relations':[],
        'host_pauses':{},'candidates':{},'profiles':{},'model_calls':0,'official_data_modified':False}

def run_batch(inventory,state,batch,state_path,config,transport=node_get,progress=print,options=DEFAULT_OPTIONS):
    if state['pipeline_sha256']!=fingerprint() or state['inventory_sha256']!=digest(inventory):raise ValueError('pipeline_or_inventory_changed_use_new_state')
    if batch not in [f'B{i}' for i in range(1,9)]:raise ValueError('unsupported_batch')
    rows=[deepcopy(r) for r in inventory['rows'] if r['batch']==batch]
    known={canonical_url(p['url']):p for p in config['sources']}
    hosts=sorted({urlsplit(r['url']).hostname for r in inventory['rows'] if r['batch'] not in ('H','X') and r['url'].startswith('https://')})
    def known_for(r):return known.get(canonical_url(r['url']))
    # Fresh known primary pages first; then the rest of the finite inventory.
    rows.sort(key=lambda r:(known_for(r) is None,r.get('kind')=='附件／表單',r['id']))
    rows.extend(deepcopy(r) for r in state['new_sources'].values() if r['batch']==batch)
    seen=set();fetcher=None;micro_documents=0
    # 同一方案的公告：原文只放記憶體，不寫進 state（state 會存檔）。中斷續跑時讀不到就照一般流程，不帶截止日。
    announcements={}
    def request(url,headers,limit):
        if state['http_requests']>=1200 or state['batch_requests'].get(batch,0)>=200:raise ScanError('expansion_budget_deferred')
        state['http_requests']+=1;state['batch_requests'][batch]=state['batch_requests'].get(batch,0)+1
        # Reserve attempts before transport so interrupted calls cannot disappear from the budget.
        save(state_path,state)
        return transport(url,headers,limit)
    def finish(r,record):
        state['records'][r['url']]=record;save(state_path,state)
        progress(r['id']+' '+batch+' '+record['status']+' requests='+str(state['http_requests']),flush=True)
    while rows:
        row=rows.pop(0);url=canonical_url(row['url']);row['url']=url
        if url in seen:continue
        seen.add(url)
        old=state['records'].get(url)
        if old and old['status'] not in ('run_budget_exhausted','expansion_budget_deferred'):continue
        p=known_for(row);host=urlsplit(url).hostname
        record={'source_id':row['id'],'url':url,'batch':batch,'observed_at':now(),'depth':row.get('depth',0),
                'evidence_mode':'hash_only','events':[],'links':[],'candidate_ids':[]}
        if row.get('access_gate')=='manual_or_policy_recheck' or (p and not p.get('enabled',True)):
            record.update(status='manual_only',reason=row.get('restrictions',[]) or ['disabled_profile']);finish(row,record);continue
        if host in state['host_pauses']:
            record.update(status='host_paused',reason=state['host_pauses'][host]);finish(row,record);continue
        if state['http_requests']>=1200 or state['batch_requests'].get(batch,0)>=200:
            record.update(status='expansion_budget_deferred');finish(row,record);continue
        if fetcher is None or fetcher.count>=16 or micro_documents>=12 or time.monotonic()-fetcher.started>140:
            old_fetcher=fetcher
            fetcher=Fetcher({'allowed_hosts':hosts,'max_requests':20,'minimum_host_interval_seconds':3,'max_run_seconds':180},transport=request)
            if old_fetcher:
                fetcher.last=old_fetcher.last.copy();fetcher.delays=old_fetcher.delays.copy()
            micro_documents=0
        try:
            safe_url(url,hosts)
            response=fetcher.get(url,{},10*1024*1024)
            if response['status']!=200:raise ScanError('http_'+str(response['status']))
            prepared=prepare_response(response,p or {},hosts,link_limit=options['link_limit'],broad_links=options['broad_links'],category=row.get('category'))
            own_title=bool(prepared['title'])
            if options['document_candidates'] and not prepared['title']:
                # 附件沒有網頁標題：連結文字像方案名稱就用它，否則沿用連到它的公告標題。
                # 連結文字常帶檔名副檔名或「點我下載」，都不是方案名稱的一部分。
                label=re.sub(r'\s*(?:點我下載|\(PDF\)|\.(?:pdf|docx?|odt))\s*$','',row.get('title') or '',flags=re.I)
                own=document_heading(prepared['blocks'],row.get('category')) or (label if resource_title(label,row.get('category')) else '')
                own_title=bool(own)
                prepared['title']=own or row.get('parent_title') or label
            ir=prepare_document(prepared['blocks']);revision=digest([url,digest(response['body']),fingerprint()])
            record.update(status='read',format=prepared['kind'],title=prepared['title'],final_url=response['url'],
                raw_sha256=digest(response['body']),revision_id=revision,document_manifest=document_manifest(ir),links=prepared['links'])
            if prepared['publication']:
                value,ref=prepared['publication'];record['events']=[{'kind':'announcement','value':value,'actor':'announcer','locator':ref['locator'],
                    'block_sha256':digest(ref['text'].encode()),'document_revision':revision,'review_status':'pending'}]
            # 列出多個方案的頁面是索引，要往下走，本身不成卡。
            index_like=options['broad_links'] and sum(bool(RESOURCE.search(l['label'])) for l in prepared['links'])>=INDEX_LINK_COUNT
            # 急難救助、家庭補助與學生優惠的頁面常在導覽列掛著獎學金連結；頁面本身寫了申請對象就是方案頁，不是索引。
            if index_like and row.get('category') in CATEGORY_RESOURCE and discover_identity(prepared['blocks'],row['category']):
                index_like=False
            record['links_found'],record['links_skipped']=len(prepared['links']),0
            reason='index_page' if index_like else not_card_reason(row,prepared,p,documents=options['document_candidates'])
            announcement=announcements.get(row.get('announcement'))
            # 公告底下的文件只有公告點名的方案才成卡；沿用公告標題的附件（例如「函」）不算，否則同一方案會多一張卡。
            if announcement and not reason and not (own_title and announces(announcement['title'],prepared['title'])):
                reason='not_announced_programme'
            # 公告本身寫了收件期限、但沒寫資格（「即日起至…止受理申請」加附件）：記在記憶體，期限帶到它點名的方案。
            if (options.get('link_announcements') and record['depth']==0 and reason=='no_eligibility_sentence' and prepared['kind']=='html'
                    and announced_deadlines(prepared['blocks'])):
                ann_profile=deepcopy(p) if p else {**profile_for(row,prepared,None),'enabled':False,
                    'review_note':'同一方案的公告：只用來佐證辦法卡的截止日，本身不成卡、不排程。'}
                announcements[url]={'title':prepared['title'],'profile':ann_profile,'revision_id':revision,'blocks':prepared['blocks'],
                    'text':re.sub(r'\s+','',' '.join(b['text'] for b in prepared['blocks']))}
                record['announcement']=True
            # 入口頁巡檢：入口頁本身只用來找連結，不成卡（它若是來源，每天的排程會掃；重抽只會換掉卡片代號）。
            if options.get('discovery_only_roots') and record['depth']==0:reason=reason or 'index_page'
            if reason:record['not_card_reason']=reason
            if not reason:
                profile=profile_for(row,prepared,p)
                # Strictest retention for expansion: even existing short_excerpt profiles use hash-only here.
                profile['evidence_mode']='hash_only'
                linked=[{'source':announcement['profile'],'revision_id':announcement['revision_id'],'blocks':announcement['blocks']}] if announcement else None
                candidates=extract_from_in_memory_blocks(profile,prepared['blocks'],revision,record['observed_at'],url=url,
                    as_of=datetime.fromisoformat(record['observed_at']).astimezone(timezone(timedelta(hours=8))).date().isoformat(),
                    model_adapter=DisabledModelAdapter(),extraction_strategy='rules_only',linked_documents=linked)
                state['profiles'][profile['id']]=profile
                if announcement and any(c['source_metadata'].get('linked_revisions') for c in candidates):
                    state['profiles'][announcement['profile']['id']]=announcement['profile']
                for candidate in candidates:
                    # 公告連到的辦法或附件屬於同一方案。只共用方案代號，各文件的欄位不拼接。
                    if row.get('parent_program_key'):candidate['program_key']=row['parent_program_key']
                    state['candidates'][candidate['candidate_id']]=candidate;record['candidate_ids'].append(candidate['candidate_id'])
                    # 截止日來自公告的卡不做時間紀錄：時間紀錄只讀得到辦法本身，會蓋掉卡片上公告的截止日（網站改顯示辦法裡的規則）。
                    if candidate['verification']['status'] in ('passed_automated_checks','passed_with_gaps') and not candidate['source_metadata'].get('linked_revisions'):
                        try:
                            from scripts.temporal_reextract import same_round_record
                            state.setdefault('temporal',{})[candidate['candidate_id']]=same_round_record(candidate,prepared['blocks'],digest(response['body']),profile,record['observed_at'])
                        except (ValueError,KeyError,ValidationError):
                            pass  # 判斷不出時間，卡片照樣能提案。
                record['disposition']='named_candidates_pending'
            else:record['disposition']='source_document_or_discovery_only'
            # Child links get no inherited year, deadline, eligibility or approval.
            for link in prepared['links']:
                child=canonical_url(link['url']);relation={'from_url':url,'to_url':child,'role':link['role'],'label':link['label'],'origin':'observed_link','revision_id':revision}
                # 公告只往下走它自己的附件和正文寫出的網址，導覽列不算；公告底下的頁面只再走附件。
                if url in announcements and not (document_url(child) or referenced(link['url'],announcements[url]['text'])):continue
                if row.get('announcement') and not document_url(child):continue
                if relation not in state['relations']:state['relations'].append(relation)
                # 入口頁巡檢只找新方案：已經是來源的頁面每天的排程會掃，這裡不再跟。
                if options.get('skip_known_children') and child in known:continue
                if (record['depth']<2 and link['role'] in options['follow_roles'] and child not in {r['url'] for r in inventory['rows']}
                        and child not in state['new_sources']):
                    if len([r for r in state['new_sources'].values() if r.get('root_url')==row.get('root_url',url)])>=options['max_children']:
                        record['links_skipped']+=1
                        continue
                    # 連到別的網頁可能是別的方案，只有辦法和附件才算同一方案。
                    same_program=options['group_documents'] and record['candidate_ids'] and (link['role']=='policy' or document_url(child))
                    parent_program=state['candidates'][record['candidate_ids'][0]]['program_key'] if same_program else None
                    new={'id':'D'+digest(child)[:16],'url':child,'batch':batch,'category':row['category'],'title':link['label'],'parent_title':prepared['title'],'parent_program_key':parent_program,
                         'root_url':row.get('root_url',url),'depth':record['depth']+1,'restrictions':[],'access_gate':'fresh_policy_and_profile_check_required',
                         'announcement':url if url in announcements else row.get('announcement')}
                    state['new_sources'][child]=new;rows.append(new)
        except (ScanError,ValueError,KeyError,zipfile.BadZipFile,ET.ParseError,TimeoutError,subprocess.TimeoutExpired) as error:
            reason=str(error) if isinstance(error,ScanError) else type(error).__name__
            record.update(status=reason)
            if DENIED.search(reason) and reason!='robots_denied':state['host_pauses'][host]=reason
        micro_documents+=1
        finish(row,record)
    return state

def export_report(inventory,state,output):
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    config=read(ROOT/'data/scan-sources.json');combined={p['id']:p for p in config['sources']};combined.update(state['profiles'])
    config['sources']=list(combined.values())
    # 停用的來源（手寫卡的來源頁、公告）不巡檢，網域不進 allowed_hosts；既有順序不動，新網域排在後面。
    hosts={urlsplit(p['url']).hostname for p in combined.values() if p.get('enabled',True)}-set(config['allowed_hosts'])
    config['allowed_hosts']=config['allowed_hosts']+sorted(hosts)
    bundle={'schema_version':'1.1.0-candidate','generated_at':now(),'as_of':datetime.now(timezone(timedelta(hours=8))).date().isoformat(),
        'timezone':'Asia/Taipei','model_enabled':False,'model_calls':0,'official_data_modified':False,'candidates':list(state['candidates'].values())}
    from scripts.check_data import validate_candidate_snapshot
    errors=validate_candidate_snapshot(bundle,config)
    if errors:raise ValueError('invalid_expansion_candidates: '+str(errors)[:600])
    save(output/'structured-candidates.json',bundle);save(output/'source-profiles.json',config);save(output/'temporal-records.json',state.get('temporal',{}))
    summary={'version':VERSION,'generated_at':now(),'http_requests':state['http_requests'],'request_count_scope':'attempts reserved before transport, includes robots/retries/preflight; may include interrupted attempts',
        'batch_requests':state['batch_requests'],'model_calls':0,'official_data_modified':False,'human_approvals':0,
        'inventory_urls':len(inventory['rows']),'source_records':len(state['records']),'new_sources':len(state['new_sources']),
        'candidate_count':len(bundle['candidates']),'statuses':dict(Counter(r['status'] for r in state['records'].values())),
        'not_card_reasons':dict(Counter(r['not_card_reason'] for r in state['records'].values() if r.get('not_card_reason'))),
        'remaining':[r['id'] for r in inventory['rows'] if r['batch'] not in ('H','X') and r['url'] not in state['records']]}
    save(output/'summary.json',summary)
    save(output/'source-results.json',{'summary':summary,'records':list(state['records'].values()),'relations':state['relations'],'discovered_sources':list(state['new_sources'].values())})
    return summary

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory',type=Path,default=ROOT/'data/source-inventory.json');parser.add_argument('--batch',choices=[f'B{i}' for i in range(1,9)],required=True)
    parser.add_argument('--state',type=Path,default=ROOT/'work/expansion/state.json');parser.add_argument('--output',type=Path,default=ROOT/'work/expansion/report')
    parser.add_argument('--preflight-requests',type=int,default=0)
    args=parser.parse_args()
    if args.state.resolve().is_relative_to(ROOT/'data') or args.output.resolve().is_relative_to(ROOT/'data'):parser.error('write review artifacts outside data')
    inventory=read(args.inventory);state=read(args.state) if args.state.exists() else initial_state(inventory,args.preflight_requests)
    run_batch(inventory,state,args.batch,args.state,read(ROOT/'data/scan-sources.json'))
    print(json.dumps(export_report(inventory,state,args.output),ensure_ascii=False))

if __name__=='__main__':main()
