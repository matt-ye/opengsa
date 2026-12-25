"""Prepare a review-only radar update and preview, without editing the checkout or approving data."""
import argparse
from collections import defaultdict
from copy import deepcopy
import difflib
import json
from pathlib import Path
import re
import sys

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from scripts.scan_sources import digest
from scripts.check_data import validate_candidate_snapshot
from scripts.review_candidates import candidate_fingerprint
from scripts.time_policy import validate_temporal_snapshot
from scripts.source_chains import candidate_bindings,candidate_documents,timeline_metadata
from scripts.export_source_chain_graph import load_graph,export as export_graph
from scripts.expand_sources import read,save,now
from scripts.audit_sources import canonical_url
from urllib.parse import unquote,urlsplit

ACCEPT={'passed_automated_checks','passed_with_gaps'}
HAND_BASELINE='data/known-hand-authored-candidates.json'

def same_program(left,right):
    """標題互相包含才算同一方案；太短的通稱（例如「獎學金」）不算。"""
    left,right=(re.sub(r'\W+','',title).casefold() for title in (left,right))
    return min(len(left),len(right))>=6 and (left in right or right in left)

# 通用泛稱：很多單位各自辦同名方案，不能只憑名稱判定重複（discover_web_sources 也用）。
GENERIC_TITLE_STEMS=frozenset(('獎助學金','急難救助','急難慰助','急難慰問金','清寒優秀學生獎學金','清寒學生獎學金','優秀學生獎學金',
    '研究生獎學金','研究生獎助學金','低收入戶助學金','低收入戶學生助學金','新住民子女獎學金','原住民學生獎學金',
    'scholarship','financialaid','travelgrant','studentscholarship'))
# 民國年要接「年／學年」或學期代碼才算，西元年排除金額；中文字也算 \w，所以不用 \b。
TITLE_YEAR=re.compile(r'(?<!\d)(1[01]\d)(?=\s*(?:學)?年|-[12](?!\d)|[12](?!\w))|(?<!\d)(20\d{2})(?![\d元萬名])')

def title_year(title):
    """標題裡的明確年度；沒有就回空字串。"""
    match=TITLE_YEAR.search(title)
    return (match.group(1) or match.group(2)) if match else ''

def _cross_site_stem(title):
    """跨站比對用的專有詞幹：去掉公告標記、開頭年度學期、單位尾綴和文件尾詞。"""
    title=re.sub(r'^(?:\s|【[^】]*】|\[[^\]]*\]|轉知|轉發|函轉|\d{2,4}\s*(?:學)?年度?|第\s*[12一二]\s*學期|[上下]學期)+','',title)
    title=re.split(r'[｜|]|\s+[-—–]\s+',title)[0]
    title=re.sub(r'申請公告|訊息公告|申請辦法|實施要點|設置要點|作業要點|甄選簡章|簡章','',title)
    return re.sub(r'\W+','',title).casefold()

def retire_hand_cards(good,replaced_urls=()):
    """新卡取代同方案的手寫卡，不論舊卡的網址（舊網址常是錯的）。同網址不代表同方案（同校首頁可能有急難金和獎學金），認不出來就不刪，交給人判斷。"""
    baseline=read(ROOT/HAND_BASELINE);known=set(baseline['candidate_ids'])
    targets={canonical_url(c['source_metadata']['url']) for c in good}|({canonical_url(u) for u in replaced_urls} if good else set())
    bundles={};retired,manual,files=[],[],{}
    for path in sorted((ROOT/'data/candidates').glob('*.json')):
        bundle=read(path);rel='data/candidates/'+path.name;bundles[rel]=bundle
        for card in bundle['candidates']:
            if card['candidate_id'] not in known:continue
            url=canonical_url(card['source_metadata']['url'])
            row={'url':url,'candidate_id':card['candidate_id'],'title':card['title']}
            if any(same_program(card['title'],new['title']) for new in good):retired.append({**row,'bundle':rel})
            elif url in targets:manual.append(row)
    gone={row['candidate_id'] for row in retired}
    for rel in {row['bundle'] for row in retired}:
        files[rel]={**bundles[rel],'candidates':[c for c in bundles[rel]['candidates'] if c['candidate_id'] not in gone]}
    if gone:files[HAND_BASELINE]=without_cards(baseline,gone)
    return files,retired,manual

def without_cards(baseline,gone):
    """撤掉的卡要從手寫基準的每份清單移除，包括「萃取方式待補」，否則清單會指向不存在的卡。"""
    return {**baseline,**{key:[i for i in baseline[key] if i not in gone] for key in ('candidate_ids','pending_extractor') if key in baseline}}

def merge_temporal(merged,good,temporal,observed):
    """當輪的時間紀錄和卡片一起進提案。只收同一版本內容讀到的；已被取代的卡，舊紀錄一併移除。"""
    records={}
    for card in good:
        record=(temporal or {}).get(card['candidate_id'])
        if record and record.get('card_revision_id')==card['source_metadata']['revision_id']:
            records[card['candidate_id']]={**record,'candidate_sha256':candidate_fingerprint(card)}
    base=read(ROOT/'data/temporal-observations.json');alive={c['candidate_id'] for c in merged['candidates']}
    stale=[k for k in base['records'] if k not in alive]
    # 被取代的卡這輪沒有新紀錄時（例如截止日來自公告的卡），舊紀錄也要移除，不能留下指向不存在的卡。
    if not records and not stale:return None,0
    batches=base['batches']+([{'http_requests':0,'kind':'same_round','attempted_urls':sorted({r['url'] for r in records.values()}),'observed_at':observed}] if records else [])
    result={**base,'batches':batches,'records':{**{k:v for k,v in base['records'].items() if k in alive},**records}}
    errors=validate_temporal_snapshot(merged,result)
    if errors:raise ValueError('invalid_temporal_records: '+str(errors)[:300])
    return result,len(records)

# 標題只是頁面或專區名稱，看不出是哪個方案（附件沒有自己的標題時會沿用列表頁的）。
# 條文片段、心得與得獎名單也不是方案名稱。
GENERIC_TITLE=re.compile(r'一覽表?|資訊網|專區|相關辦法|獎助學金與補助|各項獎(?:助)?學金|站台-|獎(?:助)?學金資訊$|^其他獎|感言|[得獲]獎名單'
    r'|^[一二三四五六七八九十]+、|^(?:::: )?(?:校內外|校內|校外|研究生|申請)?獎(?:助)?學金(?:資訊|公告)?(?:\s|$|[-－|｜])|[|｜]\s*獎助學金公告|^└|(?:救助|補助|扶助)資源$'
    # 只寫類別、看不出是誰辦的方案（例如網站分類頁「急難救助」）。
    r'|^(?:申請)?(?:急難(?:救助|慰助|濟助)|助學金|獎助學金|生活助學金)$'
    # 學校網站的分類頁（「校內(校友)獎學金」「校外獎學金(統一辦理)」「學務處獎(助)學金」「勞僱型工讀助學金」），列的是多個方案。
    r'|^(?:校內外|校內|校外|學務處)(?:[(（][^)）]{1,8}[)）])?獎(?:[(（]?助[)）]?)?學金(?:[(（][^)）]{1,8}[)）])?$|^(?:勞僱型|學習型)?工讀助學金$'
    # 講整併或要先到系統登錄的行政公告不是方案名稱；系所之間分配經費的要點學生不能申請。
    # 不能用「以句號結尾」判斷：很多學校公告整句當標題，裡面是真的方案。
    r'|將整併於|需先至.{0,20}(?:登錄|登入|註冊)|分配作業要點')
# 申請表、報告書、同意書、流程圖、修正對照表都只是附件，不是方案說明；「獎助學金申請相關表單」這種表單下載頁也是。
FORM_DOCUMENT=re.compile(r'申請[表書]|表單(?![／/]?辦法)|報名表|推薦表|報告書|對照表|流程|附表|說明表|標準表|檢核表|切結書|同意書|應繳文件|應計列|Q\s*&?\s*A\b|shinsehyo|houkokusho|application[-_ ]?form',re.I)

def _source_priority(card):
    """官方層級優先（政府、法人、學校、其他），同層級網頁優先於附件（內容通常比表格完整）。"""
    parts=urlsplit(card['source_metadata']['url']);host=parts.hostname or ''
    tier=0 if host.endswith('.gov.tw') else 1 if host.endswith(('.org.tw','.org')) else 2 if host.endswith('.edu.tw') else 3
    return tier,bool(re.search(r'\.(?:pdf|docx?|odt)$',parts.path,re.I))

def _duplicate_reason(card,others):
    """和已留下或已在庫的卡比對；兩邊都有明確年度且不同，就是不同梯次。回傳（原因, 對方卡片）。"""
    # 比對時忽略開頭的年度：「115年單親培力計畫」附件和「單親培力計畫」網頁是同一方案。
    plain=lambda title:re.sub(r'\W+','',re.sub(r'^\d{2,4}\s*(?:學)?年度?','',title.strip())).casefold()
    host=urlsplit(card['source_metadata']['url']).hostname;year=title_year(card['title'])
    peers=[o for o in others if not year or title_year(o['title']) in ('',year)]
    same_site=[o for o in peers if urlsplit(o['source_metadata']['url']).hostname==host]
    for other in same_site:
        if plain(other['title'])==plain(card['title']):return 'same_title_same_site',other
    # 同站一個標題包含另一個（「不利處境學生助學金」與「…不利處境學生助學金申請簡介」）是同一方案的不同文件。
    for other in same_site:
        if same_program(other['title'],card['title']):return 'same_program_same_site',other
    # 跨站只認完全相同的長專有詞幹，寧可多留給人審。
    stem=_cross_site_stem(card['title'])
    if len(stem)>=10 and stem not in GENERIC_TITLE_STEMS:
        for other in peers:
            if urlsplit(other['source_metadata']['url']).hostname!=host and _cross_site_stem(other['title'])==stem:
                return 'same_program_cross_site',other
    return None,None

def distinct_named_cards(cards,existing=()):
    """同一份文件只留一張（同一 PDF 可能從多個入口讀到），同方案也只留一張（常是申請表、報告表或轉貼公告）；
    標題看不出方案的不成卡。existing 是已在庫的卡，只用來比對、不會回傳。都列在提案摘要，不是靜默丟棄。"""
    kept,seen,dropped=[],set(),[]
    known={c['candidate_id'] for c in existing}
    for card in sorted(cards,key=_source_priority):
        meta=card['source_metadata'];url=canonical_url(meta['url']);other=None
        reason=('generic_title' if GENERIC_TITLE.search(card['title']) else
                'form_document' if FORM_DOCUMENT.search(card['title']+unquote(urlsplit(meta['url']).path)) else
                'same_document' if url in seen else None)
        if not reason:reason,other=_duplicate_reason(card,[*kept,*existing])
        if reason:
            row={'candidate_id':card['candidate_id'],'title':card['title'],'url':meta['url'],'reason':reason}
            if other and (reason=='same_program_cross_site' or other['candidate_id'] in known):row['duplicate_of']=other['candidate_id']
            dropped.append(row)
            continue
        seen.add(url)
        kept.append(card)
    return kept,dropped

def split_site_ready(cards,incoming,config):
    """一張卡不符合網站資料規格，不能讓整批提案和網站建置一起失敗；扣下來並列出原因。"""
    from scripts.build_review_workspace import candidate_preview_data
    pilot=read(ROOT/'data/pilot.json');ready,withheld=[],[]
    for card in cards:
        try:
            candidate_preview_data({**incoming,'candidates':[card]},pilot,config)
            ready.append(card)
        except (ValueError,KeyError) as error:
            withheld.append({'candidate_id':card['candidate_id'],'title':card['title'],'url':card['source_metadata']['url'],'error':str(error)[:300]})
    return ready,withheld

def prepare(incoming,config,observations=None,replaced_urls=(),temporal=None):
    errors=validate_candidate_snapshot(incoming,config)
    if errors:raise ValueError('invalid_incoming_candidates: '+str(errors)[:300])
    base=read(ROOT/'data/candidates/source-review.json')
    good=[deepcopy(c) for c in incoming['candidates'] if c['verification']['status'] in ACCEPT]
    good,dropped=distinct_named_cards(good)
    if good:
        # 再和在庫的流程卡比對。手寫卡和它們的網址要排除，否則新卡進不來、retire_hand_cards 無法取代舊卡；
        # 同網址或同代號的舊卡是被更新的對象，也不算重複。
        hand=set(read(ROOT/HAND_BASELINE)['candidate_ids'])
        skip_urls={canonical_url(c['source_metadata']['url']) for c in good}|{canonical_url(u) for u in replaced_urls}
        skip_urls|={canonical_url(c['source_metadata']['url']) for path in sorted((ROOT/'data/candidates').glob('*.json'))
                    for c in read(path)['candidates'] if c['candidate_id'] in hand}
        skip_ids=hand|{c['candidate_id'] for c in good}
        existing=[c for c in base['candidates'] if c['candidate_id'] not in skip_ids
                  and canonical_url(c['source_metadata']['url']) not in skip_urls]
        good,dropped_existing=distinct_named_cards(good,existing=existing)
        dropped+=dropped_existing
    good,withheld_contract=split_site_ready(good,incoming,config)
    if any(c['review']['promotion_ready'] or c['review'].get('independent_reviewer') for c in good):raise ValueError('automatic_approval_not_allowed')
    urls={c['source_metadata']['url'] for c in good}
    fresh_ids={c['candidate_id'] for c in good}
    canon_urls={canonical_url(c['source_metadata']['url']) for c in good}
    keep=[c for c in base['candidates'] if canonical_url(c['source_metadata']['url']) not in canon_urls and c['candidate_id'] not in fresh_ids]
    merged={**base,'generated_at':base['generated_at'] if incoming['as_of']<base['as_of'] else incoming['generated_at'],'as_of':max(base['as_of'],incoming['as_of']),
        'model_enabled':incoming['model_enabled'],'model_calls':incoming['model_calls'],'candidates':keep+good}
    merged.pop('model_usage',None) # No stale usage claims from an unrelated scan.
    if 'model_usage' in incoming:merged['model_usage']=deepcopy(incoming['model_usage'])
    errors=validate_candidate_snapshot(merged,config)
    if errors:raise ValueError('invalid_merged_candidates: '+str(errors)[:300])
    files={'data/candidates/source-review.json':merged}
    observed,temporal_count=merge_temporal(merged,good,temporal,incoming['generated_at'])
    if observed:files['data/temporal-observations.json']=observed
    retired_files,retired,manual=retire_hand_cards(good,replaced_urls)
    files.update(retired_files)
    oldconfig=read(ROOT/'data/scan-sources.json');profiles={p['id']:p for p in oldconfig['sources']}
    needed={c['source_metadata']['source_id'] for c in merged['candidates']}
    # 只用來佐證截止日的公告也要登記成來源，但不排程：排程掃它只會產生沒有資格的公告卡。
    announcements={r['source_id'] for c in merged['candidates'] for r in c['source_metadata'].get('linked_revisions',[])}-needed
    needed|=announcements
    # 2026-11-08 使用者決定網站上的卡要持續巡檢：已核可網域上的新來源直接排入巡檢。
    # 新網域（例如民眾提交）維持停用，等維護者加進 allowed_hosts；同一網址已在巡檢就不重複。
    trusted=set(oldconfig['allowed_hosts']);active={p['url'] for p in oldconfig['sources'] if p.get('enabled',True)}
    for p in config['sources']:
        if p['id'] not in profiles and p['id'] in needed:
            scan=(urlsplit(p['url']).hostname in trusted and p['url'] not in active and p.get('automation')!='not_enabled'
                  and p['id'] not in announcements)
            profiles[p['id']]={**p,'enabled':scan}
            if scan:active.add(p['url'])
    # allowed_hosts 既有順序不動，新網域排在後面：提案的差異只會是新增的網域。
    newconfig={**oldconfig,'sources':list(profiles.values()),'allowed_hosts':oldconfig['allowed_hosts']+sorted(set(config['allowed_hosts'])-set(oldconfig['allowed_hosts']))}
    files['data/scan-sources.json']=newconfig
    index=read(ROOT/'data/source-chain-index.json')
    index.update(candidate_sha256=digest(merged),as_of=merged['as_of'])
    # A fresh candidate revision must not silently inherit older timeline claims/rules.
    invalid_docs=set();rebound={};observed={r['url']:r for r in (observations or {}).get('records',[]) if r.get('content_verified')}
    for path in index['bundles']:
        bundle=read(ROOT/path)
        for doc in bundle['documents']:
            if doc['url'] in urls and doc['status'] in ('candidate_snapshot','discovered_not_read'):
                revisions={c['source_metadata']['revision_id'] for c in good if c['source_metadata']['url']==doc['url']}
                if len(revisions)==1:
                    doc.update(revision_id=next(iter(revisions)),events=[],candidate_ids=[c['candidate_id'] for c in good if c['source_metadata']['url']==doc['url']])
                continue
            if doc['url'] in urls and doc.get('revision_id') not in {c['source_metadata']['revision_id'] for c in good if c['source_metadata']['url']==doc['url']}:
                revisions={c['source_metadata']['revision_id'] for c in good if c['source_metadata']['url']==doc['url']}
                observation=observed.get(doc['url'],{})
                if (len(revisions)==1 and observation.get('revision_id') in revisions and doc.get('raw_sha256')
                        and doc['raw_sha256']==observation.get('raw_sha256')):
                    old_revision=doc['revision_id'];revision=next(iter(revisions));rebound[(doc['id'],old_revision)]=revision
                    doc.update(revision_id=revision,status='unchanged',candidate_ids=[c['candidate_id'] for c in good if c['source_metadata']['url']==doc['url']])
                    for event in doc['events']:
                        event['revision_id']=revision;event['id']='event-'+digest({k:v for k,v in event.items() if k!='id'})[:24]
                else:
                    doc['status']='newer_candidate_requires_chain_recheck';doc['events']=[];invalid_docs.add(doc['id'])
        if path=='data/source-chains.json':
            bundle['candidate_bindings']=candidate_bindings(merged['candidates'],read(ROOT/'data/source-chain-sources.json'))
        files[path]=bundle
    # Bundles can contain a baseline snapshot and a later actual read of the same URL.
    # Apply the same precedence as the graph loader before deciding which rules to withdraw.
    effective={}
    for path in index['bundles']:
        for doc in files[path]['documents']:
            if doc['id'] in effective and doc['status'] in ('candidate_snapshot','discovered_not_read'):continue
            effective[doc['id']]=doc
    invalid_docs={key for key,doc in effective.items() if doc['status']=='newer_candidate_requires_chain_recheck'}
    byprogram=defaultdict(list)
    for c in merged['candidates']:byprogram[c['program_key']].append(c)
    for p in index['programs']:
        p['candidate_ids']=[c['candidate_id'] for c in byprogram.pop(p['key'],[])]
        for rule in p['rules']:
            for ref in rule['evidence_refs']:
                if (ref['document_id'],ref['revision_id']) in rebound:ref['revision_id']=rebound[(ref['document_id'],ref['revision_id'])]
        rejected={r['id'] for r in p['rules'] if any(ref['document_id'] in invalid_docs for ref in r['evidence_refs'])}
        while True:
            extra={r['id'] for r in p['rules'] if r['value'].get('anchor_rule_id') in rejected}
            if extra<=rejected:break
            rejected|=extra
        if rejected:
            p['rules']=[r for r in p['rules'] if r['id'] not in rejected]
            p['gaps'].append('本批候選來源已有新版本，舊規則先撤下待重核：'+','.join(sorted(rejected)))
    index['programs']=[p for p in index['programs'] if p['candidate_ids']]
    for key,cs in byprogram.items():
        index['programs'].append({'key':key,'title':cs[0]['title'],'candidate_ids':[c['candidate_id'] for c in cs],
            'audit_status':'baseline_pending','source_contexts':[],'gaps':['新發現雷達候選；資訊鏈與方案別名尚待核對，不代表完整閉合。'],'rules':[],'audited_batch':None})
    snapshots={'schema_version':'source-chain-1','generated_at':incoming['generated_at'],'model_calls':0,'official_data_modified':False,
        'documents':list(candidate_documents(merged).values()),'relations':[],'scopes':[],'candidate_bindings':[],'http_requests':0,'reports':[]}
    path='data/source-chain-batches/radar-proposal-snapshots.json'
    files[path]=snapshots
    if path not in index['bundles']:index['bundles'].append(path)
    index['notes'].append('本提案僅產生待審雷達快照；新來源未啟用排程，人工核准仍為0。')
    files['data/source-chain-index.json']=index
    # Validate the entire proposed reference graph without temporarily writing production data.
    original=lambda path:read(ROOT/path)
    load_graph(index,reader=lambda path:files[path] if path in files else original(path))
    timeline_metadata(files['data/source-chains.json'],merged)
    summary={'incoming':len(incoming['candidates']),'accepted_for_radar_proposal':len(good),
        'withheld_failed_checks':len(incoming['candidates'])-len(good)-len(withheld_contract)-len(dropped),'dropped_not_distinct':dropped,'withheld_site_contract':withheld_contract,'retained_old_candidates':len(keep),
        'proposed_candidates':len(merged['candidates']),'replaced_urls':sorted(urls),'invalidated_timeline_documents':sorted(invalid_docs),
        'byte_identical_rebound_documents':sorted({key[0] for key in rebound}-invalid_docs),
        'retired_hand_cards':retired,'needs_manual_retire':manual,'temporal_records':temporal_count,
        'human_approvals':0,'published':False,'scheduled_sources_enabled':0,
        # 資料 PR 說明列出每張卡的代號，審查時才能用 /reject 指定要駁回哪一張。
        'accepted_cards':[{'candidate_id':c['candidate_id'],'title':c['title'],'url':c['source_metadata']['url']} for c in good]}
    return files,summary

def write_proposal(incoming,config,output,preview=True,observations=None,replaced_urls=(),temporal=None):
    output=Path(output)
    if output.exists() and any(output.iterdir()):raise ValueError('proposal_output_must_be_empty')
    files,summary=prepare(incoming,config,observations,replaced_urls,temporal);output.mkdir(parents=True,exist_ok=True);patches=[]
    for path,value in files.items():
        text=json.dumps(value,ensure_ascii=False,indent=2)+'\n'
        old=(ROOT/path).read_text(encoding='utf-8') if (ROOT/path).exists() else ''
        if old and json.loads(old)==value:continue
        save(output/'repo'/path,value)
        patches.extend(difflib.unified_diff(old.splitlines(True),text.splitlines(True),fromfile='a/'+path,tofile='b/'+path))
    # 已提交的資訊鏈圖要和資料一致（CI會比對），所以跟著提案一起更新。
    diagrams=output/'repo/docs/source-chains'
    export_graph(diagrams,files['data/source-chain-index.json'],reader=lambda path:files[path] if path in files else read(ROOT/path))
    for file in sorted(diagrams.iterdir()):
        path='docs/source-chains/'+file.name
        old=(ROOT/path).read_text(encoding='utf-8') if (ROOT/path).exists() else ''
        patches.extend(difflib.unified_diff(old.splitlines(True),file.read_text(encoding='utf-8').splitlines(True),fromfile='a/'+path,tofile='b/'+path))
    (output/'data-pr.patch').write_text(''.join(patches),encoding='utf-8')
    save(output/'summary.json',summary)
    save(output/'snapshot-base.json',{'files':{p:digest((ROOT/p).read_bytes()) if (ROOT/p).exists() else None for p in files},'generated_at':now()})
    if preview:
        from scripts.build_review_workspace import build_workspace
        # Only proposed profiles are needed; unused discovery aliases must not become active targets.
        chain=timeline_metadata(files['data/source-chains.json'],files['data/candidates/source-review.json'])
        build_workspace(files['data/candidates/source-review.json'],read(ROOT/'data/pilot.json'),files['data/scan-sources.json'],output/'preview',chain_data=chain)
    (output/'PR-DRAFT.md').write_text('# 待審雷達資料更新\n\n'+json.dumps(summary,ensure_ascii=False,indent=2)+'\n\n此提案未修改checkout、正式pilot或核准台帳。新掃描來源預設停用；未知欄位仍未知，舊版本時程不自動沿用。核可後請從同一base套用repo/內的JSON、執行check_data／測試／建置，提交資料PR。\n',encoding='utf-8')
    return summary

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--candidates',type=Path,required=True);p.add_argument('--config',type=Path,default=ROOT/'data/scan-sources.json');p.add_argument('--output',type=Path,required=True);p.add_argument('--no-preview',action='store_true');p.add_argument('--observations',type=Path);p.add_argument('--temporal',type=Path,help='掃描當輪產出的時間紀錄');args=p.parse_args()
    if args.output.resolve().is_relative_to(ROOT/'data'):p.error('proposal must remain outside data')
    print(json.dumps(write_proposal(read(args.candidates),read(args.config),args.output,not args.no_preview,read(args.observations) if args.observations else None,temporal=read(args.temporal) if args.temporal and args.temporal.exists() else None),ensure_ascii=False))

if __name__=='__main__':main()
