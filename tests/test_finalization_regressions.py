"""Offline regressions for product explanation and request-scoped URL identity."""
import sys
import unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'pipeline'), str(ROOT / 'web'), str(ROOT / 'scripts')]
import integrated_verification_candidate as candidate
import integrated_product as product
import article_report
import unified_input
import external_search
import tempfile
import alpha_guard
import json
from types import SimpleNamespace
from unittest import mock
import os

class FinalizationTests(unittest.TestCase):
    def test_acceptance_stops_when_citations_fail_validation(self):
        rd = {'spans': [{'evidence_id': 'ev_test'}], 'bodies': {}, 'page_meta': {}}
        failed = {'validation_status': 'validation_failed', 'judge_requests': [{'validation_errors': ['unknown evidence id']}]}
        with mock.patch.dict(os.environ, {'FACTTHREAD_ACCEPTANCE_FAIL_CLOSED': '1'}), \
             mock.patch.object(candidate.er, '_row', return_value={}), \
             mock.patch.object(candidate.evidence_ids, 'judge_with_ids', return_value=failed):
            with self.assertRaisesRegex(RuntimeError, 'citation validation'):
                candidate.judge('synthetic', 'claim', rd, lambda *_: '', '')

    def test_incomplete_scheduler_state_fails_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'cerebras__gpt-oss-120b.json'
            state = {'version': 'call-scheduler-1', 'provider': 'cerebras', 'model': 'gpt-oss-120b',
                     'requests_sent': 109, 'tokens_charged': 531779, 'ledger': {}}
            for key in ('requests_sent', 'tokens_charged', 'ledger'):
                broken = dict(state)
                broken.pop(key)
                path.write_text(json.dumps(broken))
                with self.subTest(key=key):
                    self.assertTrue(alpha_guard.scheduler_ledger_errors(folder))
            path.write_text(json.dumps(state))  # 109 claims with no entries is also malformed
            self.assertTrue(alpha_guard.scheduler_ledger_errors(folder))

    def test_corrupt_tavily_ledger_does_not_reset_usage(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'ledger.json'
            path.write_text('{invalid', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'refusing to reset'):
                external_search.TavilyLedger(path)
            self.assertEqual(path.read_text(encoding='utf-8'), '{invalid')

    def test_unified_sessions_are_isolated_by_owner(self):
        app = SimpleNamespace(auth=SimpleNamespace(enabled=True),
                              _mine=lambda kind, ident, owner: ident == 'alice-conversation' and owner == 'alice')
        sessions = unified_input.UnifiedSessions(app)
        sessions._session(sessions._key(None, 'alice'))['history'].append({'text': 'private'})
        self.assertEqual(sessions.state(None, owner='bob')['history'], [])
        with self.assertRaises(KeyError):
            sessions.state('alice-conversation', owner='bob')
        self.assertEqual(sessions.state('alice-conversation', owner='alice')['history'], [])

    def test_english_report_preserves_quotations(self):
        quote = '来源：原文，状态。'
        report = {'header': {'detected': 1, 'checked': 1, 'skipped': 0, 'failed': 0,
                             'pending': 0, 'by_verdict': {}}, 'caveats': [],
                  'claims': [{'claim': quote, 'state_label': '已完成', 'source_quote': quote,
                              'citations': [{'url': 'https://example.org', 'quote': quote}], 'followups': []}]}
        result = article_report.markdown(report, english=True)
        self.assertEqual(result.count(quote), 3)
        self.assertIn('- Source quotation:', result)

    def test_url_identity_preserves_request_semantics(self):
        key = candidate.fetch_url_key
        self.assertEqual(key('HTTPS://Example.COM:443/a?x=1#one'), key('https://example.com/a?x=1#two'))
        for different in ('http://example.com/a?x=1', 'https://www.example.com/a?x=1',
                          'https://example.com/a/?x=1', 'https://example.com/a?x=2',
                          'https://example.com/a?x=1&utm_source=a', 'https://example.com/a?b=2&x=1'):
            self.assertNotEqual(key('https://example.com/a?x=1'), key(different))

    def test_partial_support_uses_sufficiency_and_material_units(self):
        record = {'verifier': product.CANDIDATE_VERSION, 'integrated': {
            'label': 'insufficient_evidence', 'outcome': {'status': 'completed'},
            'verification': {'units': {'a': {'text':'A', 'material':True, 'relation':'supported'},
                                       'b': {'text':'B', 'material':True, 'relation':'unverified'}},
                             'unit_sufficiency': {'a': {'sufficient':True}}, 'adjudication': {}}}}
        state = product.ui_state(record, {'verdict':'insufficient_evidence'})
        self.assertEqual(state['explanation_case'], 'partial')
        self.assertIn('Some material components', state['note_en'])
        record['integrated']['verification']['unit_sufficiency']['a']['sufficient'] = False
        self.assertEqual(product.ui_state(record, {'verdict':'insufficient_evidence'})['explanation_case'], 'evidence_insufficient')

    def test_different_component_relations_are_not_automatically_conflict(self):
        record = {'verifier': product.CANDIDATE_VERSION, 'integrated': {'label':'insufficient_evidence',
            'outcome':{'status':'completed'}, 'verification':{'units':{
                'a':{'material':True,'relation':'supported'}, 'b':{'material':True,'relation':'contradicted'}},
                'unit_sufficiency':{'a':{'sufficient':True}}, 'adjudication':{}}}}
        self.assertNotEqual(product.ui_state(record, {'verdict':'insufficient_evidence'}).get('explanation_case'), 'conflict')

    def test_evidence_contradicting_claim_is_not_a_source_conflict(self):
        record = {'verifier': product.CANDIDATE_VERSION, 'integrated': {'label':'insufficient_evidence',
            'outcome':{'status':'completed'}, 'verification':{'units':{
                'a':{'material':True,'relation':'contradicted'}}, 'unit_sufficiency':{'a':{'sufficient':False}},
                'adjudication':{'reasons':[], 'diagnostics':{'source_discrepancies':['E1 conflicts with the claim.']}}}}}
        self.assertNotEqual(product.ui_state(record, {'verdict':'insufficient_evidence'}).get('explanation_case'), 'conflict')
        record['integrated']['verification']['adjudication']['reason_code'] = 'unresolved_conflict'
        self.assertEqual(product.ui_state(record, {'verdict':'insufficient_evidence'}).get('explanation_case'), 'conflict')

if __name__ == '__main__': unittest.main()
