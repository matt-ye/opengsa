"""Read-only visibility; mutations below are synthetic, no GET or approval."""
from copy import deepcopy
import json
from pathlib import Path
import unittest
from scripts.radar_metadata import radar_metadata,programme_source
from scripts.build_review_workspace import candidate_preview_data

ROOT=Path(__file__).resolve().parents[1]
read=lambda name:json.loads((ROOT/'data'/name).read_text(encoding='utf-8'))


class RadarMetadataTests(unittest.TestCase):
    def test_source_classification_uses_named_programme_not_forwarding_host(self):
        def source(title,orgs={}):return programme_source({'title':title},orgs)
        self.assertEqual(source('臺大115學年度國科會博士生獎學金')['type'],'government')
        self.assertEqual(source('元大文教基金會獎學金－國立中山大學轉知')['type'],'foundation')
        self.assertEqual(source('Google PhD fellowship')['type'],'enterprise')
        self.assertEqual(source('SYNTH 未具名獎助')['type'],'unknown')
        self.assertEqual(source('教育部與基金會共同補助')['type'],'unknown')
        self.assertEqual(source('非由教育部提供的SYNTH獎助')['type'],'unknown')
        self.assertEqual(source('中央研究院博士候選人培育計畫')['type'],'research_institute')
        known=source('SYNTH 計畫',{'funder':'國家科學及技術委員會'})
        self.assertEqual(known['basis'],'evidenced_funder')

    def test_all_records_keep_exact_urls_and_snapshot_without_approval(self):
        bundle=read('candidates/source-review.json');before=deepcopy(bundle)
        metadata=radar_metadata(bundle)
        preview=candidate_preview_data(bundle,read('pilot.json'),read('scan-sources.json'))
        sources={s['id']:s for s in preview['sources']}
        self.assertEqual(set(metadata['records']),{c['candidate_id'] for c in bundle['candidates']})
        self.assertEqual(len(preview['opportunities']),len(bundle['candidates']))
        for item,cand in zip(preview['opportunities'],bundle['candidates']):
            self.assertEqual(item['title'],cand['title'])
            record=metadata['records'][item['id']]
            self.assertEqual(record['url'],cand['source_metadata']['url'])
            refs=item['eligibility']['identity']['refs']
            self.assertTrue(refs)
            self.assertEqual(sources[refs[0]['source']]['url'],record['url'])
            self.assertEqual(item['review']['status'],'draft')
        self.assertEqual(bundle,before)

    def test_source_linked_roles_and_verified_multilayer_times_are_retained(self):
        records=radar_metadata(read('candidates/source-review.json'))['records']
        self.assertGreaterEqual(sum('receiver' in r['organizations'] for r in records.values()),16)
        self.assertGreaterEqual(sum(bool(r['time_steps']) for r in records.values()),8)
        self.assertGreaterEqual(sum(r['known']['audience'] for r in records.values()),19)
        self.assertGreaterEqual(sum(r['audience_kind']=='program_descriptor' for r in records.values()),2)
        national=next(r for cid,r in records.items() if 'nstc-conference-rule' in cid)
        self.assertFalse(national['known']['deadline'])
        self.assertNotIn('臺大',national['organizations']['receiver'])
        self.assertEqual([s['actor'] for s in national['time_steps']],['institution','supplement'])
        self.assertTrue(all(s['deadline']['kind']=='relative' for s in national['time_steps']))
        bad=read('candidates/source-review.json')
        target=next(c for c in bad['candidates'] if 'nstc-conference-rule' in c['candidate_id'])
        target['organizations']['receiver']['text']='學生先送臺大校內程序'
        isolated=radar_metadata(bad)['records'][target['candidate_id']]
        self.assertNotIn('receiver',isolated['organizations'])
        self.assertIn('organizations.receiver_scope_mismatch',isolated['unknown_reasons'])
        bundle=read('candidates/source-review.json');bundle['candidates'][0]['verification']['checks']['evidence_supported']=False
        unsafe=radar_metadata(bundle)['records'][bundle['candidates'][0]['candidate_id']]
        self.assertEqual(unsafe['organizations'],{});self.assertEqual(unsafe['time_steps'],[])

    def test_gaps_allow_other_evidence_but_failed_checks_hide_claims(self):
        bundle=read('candidates/source-review.json');candidate=deepcopy(bundle['candidates'][0])
        def record(c):return radar_metadata({'candidates':[c]})['records'][c['candidate_id']]
        self.assertTrue(record(candidate)['known']['audience'])
        candidate['verification']['checks']['coverage_ok']=False
        self.assertTrue(record(candidate)['known']['audience'])
        candidate['verification']['checks']['evidence_supported']=False
        unsafe=record(candidate)
        self.assertTrue(unsafe['unsafe']);self.assertFalse(any(unsafe['known'].values()))
        self.assertEqual(unsafe['url'],candidate['source_metadata']['url'])
        candidate=deepcopy(bundle['candidates'][0]);candidate['field_evidence']=[]
        self.assertFalse(any(record(candidate)['known'].values()))

    def test_own_document_timeline_requires_the_same_url_and_revision(self):
        from scripts.scan_sources import digest
        from scripts.source_chains import timeline_metadata
        base_cand = deepcopy(read('candidates/source-review.json')['candidates'][0])
        url = 'https://example.test/synth-own-timeline'
        rev = 'a' * 64
        doc_id = 'doc-' + digest(url)[:24]
        base_cand['candidate_id'] = 'SYNTH-own-timeline'
        base_cand['program_key'] = 'synth-own-binding'
        base_cand['source_metadata']['url'] = url
        base_cand['source_metadata']['revision_id'] = rev
        for e in base_cand.get('field_evidence', []):
            if 'revision_id' in e:
                e['revision_id'] = rev
        bundle = {'candidates': [base_cand]}
        event = {
            'program_key': 'synth-own-doc',
            'scope': 'general',
            'cycle': '115',
            'phase': 'round1',
            'kind': 'student_deadline',
            'value': '2026-12-20',
            'document_id': doc_id,
            'revision_id': rev,
            'locator': 'body / text-block 1',
            'basis': 'explicit',
            'certainty': 'announced',
            'review_status': 'pending',
            'application_year': 2026,
            'block_sha256': 'c' * 64,
            'timezone': 'Asia/Taipei',
        }
        event['id'] = 'event-' + digest(event)[:24]
        chain = {
            'schema_version': 'source-chain-1',
            'generated_at': '2026-11-01T00:00:00+00:00',
            'model_calls': 0,
            'official_data_modified': False,
            'scopes': [{'id': 'general', 'label': '通用'}],
            'relations': [],
            'http_requests': 0,
            'reports': [],
            'documents': [{
                'id': doc_id,
                'url': url,
                'format': 'html',
                'status': 'unchanged',
                'evidence_mode': 'hash_only',
                'observed_at': '2026-11-01T00:00:00+00:00',
                'revision_id': rev,
                'links': [],
                'candidate_ids': ['SYNTH-own-timeline'],
                'events': [event],
            }],
            'candidate_bindings': [{
                'candidate_id': 'SYNTH-own-timeline',
                'program_key': 'synth-own-binding',
                'phase': 'all',
                'historical_baseline_allowed': False,
            }],
        }
        contexts = timeline_metadata(chain, bundle)['records'][base_cand['candidate_id']]['contexts']
        self.assertTrue(any(v['events'] or v['baselines'] for v in contexts))
        changed = deepcopy(bundle)
        changed['candidates'][0]['source_metadata']['revision_id'] = '0' * 64
        self.assertFalse(timeline_metadata(chain, changed)['records'][base_cand['candidate_id']]['contexts'])


if __name__=='__main__':unittest.main()
