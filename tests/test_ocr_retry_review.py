#!/usr/bin/env python3
"""OCR retry, review sheet, and owner corrections. No AI, no web."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / 'scripts'))

import ocr_retry
import owner_corrections as OC
import review_sheet


def _write_gray(path, w=80, h=40, text=True):
    img = np.full((h, w), 240, dtype=np.uint8)
    if text:
        cv2.putText(img, 'AB', (8, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.9, 0, 2, cv2.LINE_AA)
    cv2.imwrite(str(path), img)


class OcrHoldTests(unittest.TestCase):
    def test_detects_ocr_reasons_only(self):
        self.assertTrue(ocr_retry.is_ocr_hold(
            {'reason': 'OCR words below 90: foo (12.0); OCR overall confidence 70.0 is below 95'}))
        self.assertTrue(ocr_retry.is_ocr_hold(
            {'reason': 'extra words: x', 'fidelity': {'ocr_agree': False, 'reason': 'OCR passes disagree on: item'}}))
        self.assertTrue(ocr_retry.is_ocr_hold(None, {'ocr_overall_confidence': 69.6, 'reason': 'OCR overall confidence 69.6 is below 95'}))
        self.assertFalse(ocr_retry.is_ocr_hold({'reason': 'stem asks for 2 choices but the key has 1'}))
        self.assertFalse(ocr_retry.is_ocr_hold({'reason': 'no type rule matched'}))


class EnhanceTests(unittest.TestCase):
    def test_enhance_writes_larger_grayscale(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'src.png'
            dest = Path(tmp) / 'out.png'
            _write_gray(src, 40, 20)
            written = ocr_retry.enhance_image(str(src), str(dest), {
                'scale': 3, 'grayscale': True, 'sharpen': True, 'contrast': 1.5,
                'clahe': True, 'binarize': False, 'brightness': 0,
            })
            self.assertEqual(written, str(dest))
            img = cv2.imread(str(dest), cv2.IMREAD_UNCHANGED)
            self.assertIsNotNone(img)
            self.assertEqual(len(img.shape), 2)
            self.assertGreaterEqual(img.shape[1], 100)
            self.assertGreaterEqual(img.shape[0], 50)


class ReviewSheetTests(unittest.TestCase):
    def test_writes_json_md_html_with_empty_owner_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            split = {'q003': {'question_key': 'q003', 'source_text': 'PDF TEXT', 'question_images': ['p-1.png']}}
            held = [{'question_key': 'q003', 'reason': 'OCR overall confidence 70 is below 95'}]
            ocr = {'q003': {'images': [{'text': 'OCR TEXT', 'file': 'p-1.png'}]}}
            result = review_sheet.write_review_sheet(tmp, 'DEMO', split, held, ocr)
            self.assertEqual(result['held_count'], 1)
            data = json.loads((Path(tmp) / 'export' / 'review-sheet.json').read_text())
            row = data['items'][0]
            self.assertEqual(row['question_key'], 'q003')
            self.assertEqual(row['pdf_text'], 'PDF TEXT')
            self.assertEqual(row['ocr_text'], 'OCR TEXT')
            self.assertEqual(row['hold_reason'], 'OCR overall confidence 70 is below 95')
            self.assertEqual(row['owner_text'], '')
            self.assertEqual(row['owner_decision'], '')
            md = (Path(tmp) / 'export' / 'review-sheet.md').read_text()
            html = (Path(tmp) / 'export' / 'review-sheet.html').read_text()
            self.assertIn('q003', md)
            self.assertIn('owner_text', md)
            self.assertIn('q003', html)


class OwnerCorrectionTests(unittest.TestCase):
    def test_empty_review_row_is_not_applied(self):
        self.assertFalse(OC.is_complete({'question_key': 'q003', 'owner_text': '', 'owner_decision': ''}))
        self.assertFalse(OC.is_complete({'question_key': 'q003', 'stem': 'A stem', 'owner_decision': ''}))
        self.assertFalse(OC.is_complete({'question_key': 'q003', 'owner_decision': 'use_owner_text', 'stem': ''}))
        self.assertTrue(OC.is_complete({
            'question_key': 'q003', 'owner_decision': 'use_owner_text', 'stem': 'Corrected stem',
        }))

    def test_load_ignores_incomplete_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'review' / 'owner-corrections.json'
            path.parent.mkdir()
            path.write_text(json.dumps({
                'schema_version': 1,
                'exam_code': 'DEMO',
                'corrections': [
                    {'question_key': 'q001', 'owner_decision': '', 'stem': ''},
                    {'question_key': 'q002', 'owner_decision': 'use_owner_text',
                     'stem': 'Fixed stem', 'options': {'a': 'One', 'b': 'Two'},
                     'answer_raw': 'A', 'corrected_by': 'Owner', 'corrected_at': '2026-11-21T12:00:00Z'},
                ],
            }), encoding='utf-8')
            loaded = OC.load_corrections(tmp, 'DEMO')
            self.assertNotIn('q001', loaded)
            self.assertIn('q002', loaded)

    def test_apply_and_mark_keeps_schema_safe_fields(self):
        item = {'question_key': 'q002', 'stem': 'Old', 'options': {'a': 'x'}, 'answer_raw': 'B'}
        corr = {
            'question_key': 'q002', 'owner_decision': 'use_owner_text',
            'stem': 'Fixed stem', 'options': {'a': 'One', 'b': 'Two'},
            'answer_raw': 'A', 'corrected_by': 'Owner', 'corrected_at': '2026-11-21T12:00:00Z',
        }
        out = OC.apply_correction(item, corr)
        self.assertEqual(out['stem'], 'Fixed stem')
        self.assertEqual(out['options']['a'], 'One')
        self.assertEqual(out['answer_raw'], 'A')
        rec = OC.build_record(out, corr, '/tmp', now='2026-11-21T12:00:00Z')
        q = OC.mark_question({
            'question_key': 'q002', 'version': 1, 'type': 'single_choice',
            'domain': 'Unassigned', 'learner': {'stem': 'Fixed stem'},
            'answer': {'answer_key': {'choice_ids': ['a']}, 'status': 'owner_key',
                       'scoring_excluded': False, 'reviewer_needed': False},
        }, rec)
        self.assertIn('owner_checked', q['tags'])
        self.assertIn('owner_checked', q['answer']['source'])
        self.assertIn('by=Owner', q['answer']['source'])

    def test_only_ocr_or_coverage_reasons(self):
        self.assertTrue(OC.only_ocr_or_coverage_reasons(
            {'reason': 'OCR overall confidence 70 is below 95; extra words: foo'}))
        self.assertFalse(OC.only_ocr_or_coverage_reasons(
            {'reason': 'stem asks for 2 choices but the key has 1'}))
        self.assertFalse(OC.only_ocr_or_coverage_reasons(
            {'reason': 'OCR words below 90: x; no type rule matched'}))


class ExportRetryHookTests(unittest.TestCase):
    def test_retry_log_and_review_sheet_from_export_loop(self):
        # Functional check that a still-held OCR item is retried when possible
        # and always lands on the review sheet. Uses a missing image so retry
        # logs no_retry_image, which is deterministic without Tesseract text.
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / 'extracted').mkdir()
            (out / 'media' / 'src').mkdir(parents=True)
            item = {
                'question_key': 'q001', 'source_number': 1,
                'stem': 'What is two plus two?',
                'options': {'a': '3', 'b': '4', 'c': '5', 'd': '6'},
                'answer_raw': 'B',
                'source_text': 'What is two plus two?\nA. 3\nB. 4\nC. 5\nD. 6',
                'question_images': ['missing.png'],
                'pages': [1],
            }
            (out / 'extracted' / 'split.json').write_text(json.dumps({'q001': item}), encoding='utf-8')
            (out / 'extracted' / 'ocr.json').write_text(json.dumps({
                'items': {'q001': {
                    'question_key': 'q001',
                    'confidence': 40.0,
                    'min_confidence': 20.0,
                    'agree': False,
                    'images': [{'file': 'missing.png', 'text': 'blur', 'mean_confidence': 40.0,
                                'min_confidence': 20.0, 'agree': False, 'words': [
                                    {'text': 'blur', 'conf': 20.0}
                                ]}],
                    'notes': ['OCR passes disagree'],
                }}
            }), encoding='utf-8')
            (out / 'catalog.csv').write_text('exam_code,vendor,name\nDEMO,demo,Demo\n', encoding='utf-8')
            # Isolate config? The export loads repo fidelity/ocr. That is fine.
            import build_technical_export as B
            rc = B.main(['--exam', 'DEMO', '--out-dir', str(out), '--catalog', str(out / 'catalog.csv')])
            self.assertEqual(rc, 0)
            retry = json.loads((out / 'export' / 'ocr-retry.json').read_text())
            self.assertGreaterEqual(retry['attempted'], 1)
            self.assertEqual(retry['items'][0]['question_key'], 'q001')
            sheet = json.loads((out / 'export' / 'review-sheet.json').read_text())
            # The item may still be held (missing image, low OCR). Sheet must exist.
            self.assertTrue((out / 'export' / 'review-sheet.md').is_file())
            self.assertTrue((out / 'export' / 'review-sheet.html').is_file())
            self.assertEqual(sheet['exam_code'], 'DEMO')



    def test_complete_owner_correction_exports_and_skips_ocr_hold(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / 'extracted').mkdir()
            (out / 'media' / 'src').mkdir(parents=True)
            (out / 'review').mkdir()
            item = {
                'question_key': 'q003', 'source_number': 3,
                'stem': 'Old blurry stem',
                'options': {'a': '3', 'b': '4', 'c': '5', 'd': '6'},
                'answer_raw': 'B',
                'source_text': 'Old blurry stem\nA. 3\nB. 4\nC. 5\nD. 6',
                'question_images': ['missing.png'],
            }
            (out / 'extracted' / 'split.json').write_text(json.dumps({'q003': item}), encoding='utf-8')
            (out / 'extracted' / 'ocr.json').write_text(json.dumps({
                'items': {'q003': {
                    'question_key': 'q003', 'confidence': 40.0, 'min_confidence': 20.0,
                    'agree': False, 'images': [{'file': 'missing.png', 'text': 'blur',
                                                'mean_confidence': 40.0, 'min_confidence': 20.0,
                                                'agree': False, 'words': [{'text': 'blur', 'conf': 20.0}]}],
                }}
            }), encoding='utf-8')
            (out / 'catalog.csv').write_text('exam_code,vendor,name\nDEMO,demo,Demo\n', encoding='utf-8')
            corr = {
                'schema_version': 1, 'exam_code': 'DEMO',
                'corrections': [{
                    'question_key': 'q003',
                    'owner_decision': 'use_owner_text',
                    'stem': 'What is two plus two?',
                    'options': {'a': '3', 'b': '4', 'c': '5', 'd': '6'},
                    'answer_raw': 'B',
                    'corrected_by': 'Owner',
                    'corrected_at': '2026-11-21T12:00:00Z',
                }],
            }
            cpath = out / 'review' / 'owner-corrections.json'
            cpath.write_text(json.dumps(corr), encoding='utf-8')
            import build_technical_export as B
            rc = B.main(['--exam', 'DEMO', '--out-dir', str(out), '--catalog', str(out / 'catalog.csv'),
                         '--corrections', str(cpath)])
            self.assertEqual(rc, 0)
            site = json.loads((out / 'DEMO.site-format.v2.json').read_text())
            self.assertEqual(len(site['questions']), 1)
            q = site['questions'][0]
            self.assertIn('owner_checked', q['tags'])
            self.assertIn('owner_checked', q['answer']['source'])
            self.assertIn('What is two plus two?', json.dumps(q['learner']))
            records = json.loads((out / 'export' / 'owner-checked.json').read_text())
            self.assertEqual(records['count'], 1)
            self.assertTrue(records['items'][0]['owner_checked'])
            cannot = json.loads((out / 'export' / 'cannot-convert.json').read_text())
            self.assertEqual(cannot, [])




class PageRegionTests(unittest.TestCase):
    def test_xml_box_maps_to_raster_pixels(self):
        box = {'left': 100, 'top': 50, 'width': 200, 'height': 80,
               'page_width': 1000, 'page_height': 2000}
        # raster twice the xml size, padding 10
        rect = ocr_retry.xml_box_to_pixels(box, 2000, 4000, padding=10)
        self.assertEqual(rect, (190, 90, 610, 270))

    def test_parse_pdftohtml_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            xml = Path(tmp) / 'raw.xml'
            xml.write_text(
                '<?xml version="1.0"?><pdf2xml>'
                '<page number="2" position="absolute" top="0" left="0" height="1188" width="918">'
                '<image top="739" left="92" width="250" height="293" src="/tmp/media/src/p-2_1.png"/>'
                '</page></pdf2xml>',
                encoding='utf-8',
            )
            boxes = ocr_retry.parse_pdftohtml_images(str(xml))
            self.assertEqual(boxes['p-2_1.png']['page'], 2)
            self.assertEqual(boxes['p-2_1.png']['left'], 92)
            self.assertEqual(boxes['p-2_1.png']['page_width'], 918)


class AiVisionAcceptTests(unittest.TestCase):
    def test_requires_high_conf_words_in_order_and_covers_pdf(self):
        import ai_vision as AI
        item = {
            'question_key': 'q001',
            'stem': 'What is two plus two?',
            'options': {'a': '3', 'b': '4'},
            'source_text': 'What is two plus two?\nA. 3\nB. 4',
        }
        ocr_item = {'images': [{'passes': {
            'psm3': {'words': [
                {'text': 'publish', 'conf': 96.0},
                {'text': 'output', 'conf': 40.0},
                {'text': 'RTT', 'conf': 93.0},
            ]},
            'psm6': {'words': [
                {'text': 'publish', 'conf': 94.0},
                {'text': 'RTT', 'conf': 91.0},
            ]},
        }}]}
        good = 'publish ONLY the RTT value'
        verdict = AI.accept_ai_text(good, ocr_item, item, min_conf=90)
        self.assertTrue(verdict['ok'], verdict)
        # high-conf word order broken
        bad_order = 'RTT then later publish'
        verdict = AI.accept_ai_text(bad_order, ocr_item, item, min_conf=90)
        self.assertFalse(verdict['ok'])
        # empty AI text
        verdict = AI.accept_ai_text('', ocr_item, item, min_conf=90)
        self.assertFalse(verdict['ok'])

    def test_incomplete_reads_are_ignored(self):
        import ai_vision as AI
        self.assertFalse(AI.is_complete_read({'question_key': 'q001', 'transcribed_text': ''}))
        self.assertTrue(AI.is_complete_read({'question_key': 'q001', 'transcribed_text': 'hello'}))

    def test_accept_ignores_later_retry_garbage_when_given_original_ocr(self):
        import ai_vision as AI
        item = {
            'question_key': 'q001',
            'stem': 'What is two plus two?',
            'options': {'a': '3', 'b': '4'},
            'source_text': 'What is two plus two?\nA. 3\nB. 4',
        }
        original = {'images': [{'passes': {
            'psm3': {'words': [{'text': 'publish', 'conf': 96.0}, {'text': 'RTT', 'conf': 93.0}]},
            'psm6': {'words': [{'text': 'publish', 'conf': 94.0}, {'text': 'RTT', 'conf': 91.0}]},
        }}]}
        retry_garbage = {'images': [{'passes': {
            'psm3': {'words': [{'text': 'niv', 'conf': 96.0}, {'text': 'ction', 'conf': 94.0}]},
            'psm6': {'words': [{'text': 't', 'conf': 97.0}]},
        }}]}
        text = 'publish ONLY the RTT value'
        self.assertTrue(AI.accept_ai_text(text, original, item, min_conf=90)['ok'])
        self.assertFalse(AI.accept_ai_text(text, retry_garbage, item, min_conf=90)['ok'])

    def test_hook_disabled_returns_none(self):
        import ai_vision as AI
        self.assertIsNone(AI.run_provider({'question_key': 'q001'}, [], {
            'enabled': False, 'provider': 'none',
        }))


if __name__ == '__main__':
    unittest.main()
