"""Detectors and builders for the four staging site types. No AI."""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
import text_structures as TS
import qtypes
import fidelity
import build_technical_export as B
import export_question_v2 as E
import validate_question_v2 as V


def item(stem, answer, options=None, key='q001', source=None):
    rec = {
        'question_key': key,
        'stem': stem,
        'answer_raw': answer,
        'options': options or {},
        'source_text': source or (stem + '\nCorrect Answer: ' + answer),
        'source_number': 1,
    }
    return rec


class ParserTests(unittest.TestCase):
    def test_text_cloze_reads_every_blank(self):
        st, why = TS.parse_text_cloze(item(
            'Type the missing word in each blank. A ______ stores objects in buckets. A ______ forwards packets.',
            '1. object 2. router'))
        self.assertIsNone(why)
        self.assertEqual(st['type'], 'text_cloze')
        self.assertEqual(st['key'], {'blank1': 'object', 'blank2': 'router'})
        self.assertEqual(st['intro'], 'Type the missing word in each blank.')
        self.assertEqual([b['kind'] for b in st['blanks']], ['text', 'text'])

    def test_text_cloze_holds_when_a_blank_has_no_answer(self):
        st, why = TS.parse_text_cloze(item(
            'Type the missing word in each blank. A ______ stores objects. A ______ forwards packets.',
            '1. object'))
        self.assertIsNone(st)
        self.assertIn('every blank', why)

    def test_short_text_reads_accepted_list(self):
        st, why = TS.parse_short_text(item(
            'Type a short answer in the box. What protocol assigns addresses automatically?',
            'DHCP (also accept: Dynamic Host Configuration Protocol)'))
        self.assertIsNone(why)
        self.assertEqual(st['key']['accepted'], ['DHCP', 'Dynamic Host Configuration Protocol'])
        self.assertEqual(st['key']['match'], 'text')

    def test_short_text_holds_without_an_answer(self):
        st, why = TS.parse_short_text(item(
            'Type a short answer in the box. What is the name of the protocol?', ''))
        self.assertIsNone(st)
        self.assertIn('no answer', why)

    def test_numeric_reads_value_unit_and_tolerance(self):
        st, why = TS.parse_numeric(item(
            'Enter the number. The accepted tolerance is 0.5. The unit is ms. What is the delay?',
            '10 ms'))
        self.assertIsNone(why)
        self.assertEqual(st['key']['value'], '10')
        self.assertEqual(st['key']['unit'], 'ms')
        self.assertEqual(st['key']['tolerance'], '0.5')
        self.assertEqual(st['key']['tolerance_type'], 'absolute')

    def test_numeric_holds_non_number_answer(self):
        st, why = TS.parse_numeric(item(
            'Enter the number. What is the delay?', 'about ten'))
        self.assertIsNone(st)
        self.assertIn('no number', why)

    def test_does_not_steal_lettered_items(self):
        rec = item('Type a short answer in the box. Which protocol is this?', 'A',
                   options={'A': 'DHCP', 'B': 'DNS'})
        st, why = TS.parse_short_text(rec)
        self.assertIsNone(st)
        self.assertIn('lettered', why)


class RuleTests(unittest.TestCase):
    def test_each_staging_type_matches_exactly_one_rule(self):
        cases = [
            ('text_cloze', item(
                'Type the missing word in each blank. A ______ stores objects.',
                'object')),
            ('short_text', item(
                'Type a short answer in the box. Name the protocol.',
                'DHCP')),
            ('numeric', item(
                'Enter the number. What is 2 plus 2?', '4')),
        ]
        for typ, rec in cases:
            rec = B.with_structure(rec)
            r = qtypes.classify_detailed(rec, None)
            self.assertEqual((typ, r.get('held'), len(r.get('matched_rules') or [])),
                             (r.get('type'), False, 1), msg=r)
            self.assertEqual(r['type'], typ)

    def test_multi_select_matrix_is_not_single_choice_matrix(self):
        vis = {
            'kind': 'matrix', 'type': 'matrix', 'multi_cell': True,
            'rows': [{'id': 'r1', 'text': 'Run a job'}, {'id': 'r2', 'text': 'Store a file'}],
            'columns': [{'id': 'c1', 'text': 'Compute'}, {'id': 'c2', 'text': 'Storage'}],
            'key': {'r1': ['c1', 'c2'], 'r2': ['c2']},
        }
        rec = item('HOTSPOT - For each requirement, select all services that apply.', '')
        r = qtypes.classify_detailed(rec, vis)
        self.assertEqual(r['type'], 'multi_select_matrix')
        self.assertFalse(r['held'])
        self.assertEqual(r['matched_rules'], ['multi_select_matrix'])

    def test_single_choice_matrix_unchanged_without_multi_marks(self):
        vis = {
            'kind': 'matrix', 'type': 'matrix',
            'rows': [{'id': 'r1', 'text': 'Run a job'}, {'id': 'r2', 'text': 'Store a file'}],
            'columns': [{'id': 'c1', 'text': 'Compute'}, {'id': 'c2', 'text': 'Storage'}],
            'key': {'r1': 'c1', 'r2': 'c2'},
        }
        rec = item('HOTSPOT - For each requirement, select the service to use.', '')
        r = qtypes.classify_detailed(rec, vis)
        self.assertEqual(r['type'], 'single_choice_matrix')
        self.assertFalse(r['held'])
        self.assertEqual(r['matched_rules'], ['single_choice_matrix'])

    def test_existing_choice_types_are_not_reclassified(self):
        rec = item('Which service stores files as objects in buckets?', 'B',
                   options={'A': 'Block storage', 'B': 'Object storage', 'C': 'A queue'})
        r = qtypes.classify_detailed(rec, None)
        self.assertEqual(r['type'], 'single_choice')
        self.assertFalse(r['held'])


class ExportTests(unittest.TestCase):
    def _export(self, typ, rec, visual=None):
        rec = B.with_structure(rec)
        q, hold, result, gate = B.export_one(rec, visual, None, 'QTYPE-FIXTURE', 'Unassigned', None)
        return q, hold, result, gate

    def test_text_cloze_exports_and_is_tagged_draft_only(self):
        rec = item('Type the missing word in each blank. A ______ stores objects in buckets.',
                   'object')
        q, hold, result, gate = self._export('text_cloze', rec)
        self.assertIsNone(hold, msg=hold)
        self.assertEqual(q['type'], 'text_cloze')
        self.assertEqual(q['tags'], [B.STAGING_TAG])
        self.assertFalse(B.type_is_publishable('text_cloze'))
        self.assertEqual(q['answer']['answer_key'], {'blank1': 'object'})
        cloze = q['learner']['interaction']['cloze']
        self.assertEqual(cloze['blanks'][0]['kind'], 'text')
        self.assertEqual(B.schema_errors_for_question(q, 'QTYPE-FIXTURE'), [])
        self.assertTrue(B.type_is_publishable('single_choice'))

    def test_short_text_and_numeric_export_exact_keys(self):
        q, hold, _, _ = self._export('short_text', item(
            'Type a short answer in the box. Name the protocol.',
            'DHCP (also accept: Dynamic Host Configuration Protocol)'))
        self.assertIsNone(hold, msg=hold)
        self.assertEqual(q['type'], 'short_text')
        self.assertEqual(q['answer']['answer_key']['accepted'][0], 'DHCP')
        self.assertEqual(q['tags'], [B.STAGING_TAG])

        q, hold, _, _ = self._export('numeric', item(
            'Enter the number. The accepted tolerance is 0.5. The unit is ms. What is the delay?',
            '10 ms'))
        self.assertIsNone(hold, msg=hold)
        self.assertEqual(q['type'], 'numeric')
        key = q['answer']['answer_key']
        self.assertEqual(key['value'], '10')
        self.assertEqual(key['unit'], 'ms')
        self.assertEqual(key['tolerance'], '0.5')

    def test_multi_select_matrix_key_is_lists(self):
        vis = {
            'kind': 'matrix', 'type': 'matrix', 'multi_cell': True,
            'rows': [{'id': 'r1', 'text': 'Run a job'}, {'id': 'r2', 'text': 'Store a file'}],
            'columns': [{'id': 'c1', 'text': 'Compute'}, {'id': 'c2', 'text': 'Storage'}],
            'key': {'r1': ['c1', 'c2'], 'r2': ['c2']},
        }
        rec = item('HOTSPOT - For each requirement, select all services that apply.', '')
        q, hold, _, _ = self._export('multi_select_matrix', rec, vis)
        self.assertIsNone(hold, msg=hold)
        self.assertEqual(q['type'], 'multi_select_matrix')
        self.assertEqual(q['answer']['answer_key'], {'r1': ['c1', 'c2'], 'r2': ['c2']})
        self.assertEqual(q['tags'], [B.STAGING_TAG])

    def test_near_miss_holds_are_not_exported(self):
        q, hold, result, _ = self._export('text_cloze', item(
            'Type the missing word in each blank. A ______ stores objects. A ______ forwards packets.',
            '1. object'))
        self.assertTrue(hold)
        self.assertIn('blank', (hold.get('reason') or result.get('reason') or '').lower())

    def test_staging_report_lists_only_non_publishable(self):
        qs = [
            {'question_key': 'q001', 'type': 'single_choice', 'tags': []},
            {'question_key': 'q002', 'type': 'numeric', 'tags': [B.STAGING_TAG]},
        ]
        rows = B.staging_questions(qs)
        self.assertEqual([r['question_key'] for r in rows], ['q002'])
        self.assertEqual(rows[0]['publication'], 'draft_only')


class SchemaTests(unittest.TestCase):
    def test_exported_staging_questions_pass_site_schema(self):
        recs = [
            (item('Type the missing word in each blank. A ______ stores objects in buckets.', 'object'), None),
            (item('Type a short answer in the box. Name the protocol.', 'DHCP'), None),
            (item('Enter the number. The accepted tolerance is 0.5. The unit is ms. What is the delay?', '10 ms'), None),
        ]
        for rec, vis in recs:
            rec = B.with_structure(rec)
            q, hold, _, _ = B.export_one(rec, vis, None, 'QTYPE-FIXTURE', 'Unassigned', None)
            self.assertIsNone(hold, msg=hold)
            errs = B.schema_errors_for_question(q, 'QTYPE-FIXTURE')
            self.assertEqual(errs, [], msg='%s %s' % (q['type'], errs))


if __name__ == '__main__':
    unittest.main()
