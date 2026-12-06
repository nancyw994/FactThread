"""Offline product-level scope and provenance regressions; synthetic evidence only."""
import copy
import sys
import unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'web'), str(ROOT / 'pipeline')]
import integrated_product as product


def record(rows, unit_sources=None, verdict='supported'):
    direct = unit_sources or [r['source_id'] for r in rows]
    return {'verdict': verdict, 'sufficient_evidence_found': True,
            'integrated': {'outcome': {'status': 'completed', 'label': verdict},
                'verification': {'sources': rows, 'unit_sufficiency': {'U1': {'direct_sources': direct}},
                                 'adjudication': {'label': verdict, 'reasons': []}}}}


def source(name, *, input=False, republished=False, group=None):
    return {'source_id': name, 'is_input': input, 'republishes_original': republished,
            'group': group or name, 'reg_host': name + '.test'}


class ScopeTests(unittest.TestCase):
    def test_article_alone_cannot_satisfy_independent_verification(self):
        for name in ('unsupported-repetition', 'scientific-press-release', 'search-cap-exhausted'):
            with self.subTest(name=name):
                r = record([source(name, input=True)])
                product._apply_article_scope(r, 'independent')
                self.assertEqual(r['verdict'], 'insufficient_evidence')
                self.assertFalse(r['scope_diagnostics']['scope_satisfied'])
                self.assertTrue(r['scope_diagnostics']['input_source_cited'])

    def test_authenticated_official_source_can_remain_sufficient_in_general_scope(self):
        r = record([source('official', input=True)])
        product._apply_article_scope(r, 'general')
        self.assertEqual(r['verdict'], 'supported')
        self.assertEqual(r['scope_diagnostics']['authority_scope'], 'not_established')
        self.assertEqual(r['scope_diagnostics']['independent_groups'], 0)

    def test_republication_is_not_independent_corroboration(self):
        r = record([source('original', input=True), source('mirror1', republished=True), source('mirror2', republished=True)])
        product._apply_article_scope(r, 'independent')
        self.assertEqual(r['verdict'], 'insufficient_evidence')

    def test_copy_grouped_with_input_does_not_count_as_independent(self):
        r = record([source('original', input=True, group='input'), source('copy', group='input')])
        product._apply_article_scope(r, 'independent')
        self.assertEqual(r['verdict'], 'insufficient_evidence')

    def test_independent_support_and_contradiction_preserve_verdict(self):
        for label in ('supported', 'refuted'):
            r = record([source('article', input=True), source('research')], verdict=label)
            product._apply_article_scope(r, 'independent')
            self.assertEqual(r['verdict'], label)
            self.assertTrue(r['scope_diagnostics']['scope_satisfied'])

    def test_source_confirmation_does_not_claim_independent_corroboration(self):
        r = record([source('original', input=True)])
        r['integrated']['verification']['units'] = {'U1': {'material': True, 'relation': 'supported', 'consistency': 'exact'}}
        product._apply_article_scope(r, 'source_confirmation')
        self.assertTrue(r['scope_diagnostics']['input_source_cited'])
        self.assertTrue(r['scope_diagnostics']['scope_satisfied'])
        self.assertEqual(r['scope_diagnostics']['source_statement'], 'supported_by_cited_input')
        self.assertEqual(r['scope_diagnostics']['independent_corroboration'], 'not_established')
        self.assertIn("not the underlying facts", r['explanation'])

    def test_every_component_needs_its_own_independent_source(self):
        r = record([source('article', input=True), source('research')]); r['integrated']['verification']['unit_sufficiency']['U2'] = {'direct_sources': ['article']}
        product._apply_article_scope(r, 'independent')
        self.assertEqual(r['verdict'], 'insufficient_evidence')

    def test_public_assessment_does_not_publish_the_original_model_label(self):
        r = record([source('original', input=True)])
        r['integrated']['label'] = 'supported'
        product._apply_article_scope(r, 'independent')
        assessment = product.assessment(r, {'rule': 'R1'})
        self.assertEqual(assessment['label'], 'insufficient_evidence')

if __name__ == '__main__': unittest.main()
