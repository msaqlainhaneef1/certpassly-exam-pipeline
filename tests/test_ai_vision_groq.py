#!/usr/bin/env python3
"""Groq AI vision provider tests. HTTP is mocked. No live calls and no real keys."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import ai_vision as AI
import ai_vision_groq as G


def _png(path, w=40, h=20):
    img = np.full((h, w, 3), 240, dtype=np.uint8)
    cv2.imwrite(str(path), img)


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers, payload, timeout):
        rec = {
            'url': url,
            'header_names': sorted(headers.keys()),
            'has_authorization': 'Authorization' in headers,
            'authorization_prefix': (headers.get('Authorization') or '')[:6],
            'user_agent': headers.get('User-Agent'),
            'model': (payload or {}).get('model'),
            'temperature': (payload or {}).get('temperature'),
            'timeout': timeout,
            'n_images': 0,
        }
        for msg in (payload or {}).get('messages') or []:
            for part in msg.get('content') or []:
                if isinstance(part, dict) and part.get('type') == 'image_url':
                    rec['n_images'] += 1
                    uri = ((part.get('image_url') or {}).get('url') or '')
                    rec['data_uri_prefix'] = uri[:22]
        # Never keep the raw Authorization value in the call log.
        self.calls.append(rec)
        if not self.responses:
            return 500, {}
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class VisionConfigTests(unittest.TestCase):
    def test_defaults_stay_off(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            for name in (
                'CERTPASSLY_AI_VISION_ENABLED', 'CERTPASSLY_AI_VISION_PROVIDER',
                'CERTPASSLY_AI_VISION_MODEL', 'CERTPASSLY_USE_COMMITTED_AI_READS',
            ):
                os.environ.pop(name, None)
            cfg = AI.vision_config({'ai_vision': {}})
        self.assertFalse(cfg['enabled'])
        self.assertEqual(cfg['provider'], 'none')
        self.assertEqual(cfg['model'], 'qwen/qwen3.8-27b')
        self.assertEqual(cfg['temperature'], 0)
        self.assertEqual(cfg['max_calls_per_run'], 50)
        self.assertTrue(cfg['use_committed_reads'])

    def test_env_enables_groq_and_ignores_committed_reads(self):
        env = {
            'CERTPASSLY_AI_VISION_ENABLED': 'true',
            'CERTPASSLY_AI_VISION_PROVIDER': 'groq',
            'CERTPASSLY_AI_VISION_MODEL': 'qwen/qwen3.8-27b',
            'CERTPASSLY_USE_COMMITTED_AI_READS': 'false',
        }
        with mock.patch.dict(os.environ, env, clear=False):
            cfg = AI.vision_config({'ai_vision': {'enabled': False, 'provider': 'none'}})
        self.assertTrue(cfg['enabled'])
        self.assertEqual(cfg['provider'], 'groq')
        self.assertFalse(cfg['use_committed_reads'])


class GroqProviderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.img = self.dir / 'crop.png'
        _png(self.img)
        self.item = {'question_key': 'q003', 'question_images': ['q003-1.png']}

    def tearDown(self):
        self.tmp.cleanup()

    def test_successful_transcription_uses_data_uri_and_user_agent(self):
        body = {'choices': [{'message': {'content': 'visible text from the crop'}}]}
        http = FakeHttp([(200, body)])
        out = G.transcribe_item(
            self.item, [str(self.img)],
            {'model': 'qwen/qwen3.8-27b', 'temperature': 0, 'timeout_seconds': 15, 'max_retries': 0},
            post=http, budget=G.CallBudget(50), key='test-key-not-real')
        self.assertEqual(out['transcribed_text'], 'visible text from the crop')
        self.assertEqual(out['model'], 'qwen/qwen3.8-27b')
        self.assertEqual(out['provider'], 'groq')
        self.assertEqual(out['http_status'], 200)
        self.assertTrue(out['request_time'])
        self.assertTrue(out['image_sha256'])
        self.assertIn('crop.png:', out['image_sha256'])
        self.assertEqual(len(http.calls), 1)
        call = http.calls[0]
        self.assertEqual(call['model'], 'qwen/qwen3.8-27b')
        self.assertEqual(call['temperature'], 0)
        self.assertEqual(call['user_agent'], G.DEFAULT_USER_AGENT)
        self.assertEqual(call['n_images'], 1)
        self.assertTrue(call['data_uri_prefix'].startswith('data:image/png;base64,'))
        self.assertEqual(call['authorization_prefix'], 'Bearer')
        blob = json.dumps(out)
        self.assertNotIn('test-key-not-real', blob)
        self.assertNotIn('test-key-not-real', json.dumps(http.calls))

    def test_retries_on_429_then_succeeds(self):
        body = {'choices': [{'message': {'content': 'ok after retry'}}]}
        http = FakeHttp([(429, {'error': {'message': 'rate'}}), (200, body)])
        with mock.patch('ai_vision_groq.time.sleep', return_value=None):
            out = G.transcribe_item(
                self.item, [str(self.img)],
                {'max_retries': 2, 'timeout_seconds': 5},
                post=http, budget=G.CallBudget(5), key='k')
        self.assertEqual(out['transcribed_text'], 'ok after retry')
        self.assertEqual(out['attempts'], 2)
        self.assertEqual(len(http.calls), 2)

    def test_does_not_retry_unauthorized(self):
        http = FakeHttp([(401, {'error': {'message': 'no'}})])
        out = G.transcribe_item(
            self.item, [str(self.img)],
            {'max_retries': 3}, post=http, budget=G.CallBudget(5), key='k')
        self.assertEqual(out['http_status'], 401)
        self.assertFalse(out['transcribed_text'])
        self.assertIn('HTTP 401', out['skip_reason'])
        self.assertEqual(len(http.calls), 1)

    def test_missing_key_does_not_call_http(self):
        http = FakeHttp([(200, {})])
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('GROQ_API_KEY', None)
            out = G.transcribe_item(self.item, [str(self.img)], {}, post=http, budget=G.CallBudget(5))
        self.assertEqual(out['skip_reason'], 'GROQ_API_KEY is not set')
        self.assertEqual(http.calls, [])

    def test_call_cap_blocks_after_limit(self):
        body = {'choices': [{'message': {'content': 'one'}}]}
        http = FakeHttp([(200, body), (200, body)])
        budget = G.CallBudget(1)
        first = G.transcribe_item(self.item, [str(self.img)], {'max_retries': 0}, post=http, budget=budget, key='k')
        second = G.transcribe_item(self.item, [str(self.img)], {'max_retries': 0}, post=http, budget=budget, key='k')
        self.assertEqual(first['transcribed_text'], 'one')
        self.assertEqual(second['skip_reason'], 'AI vision call cap reached')
        self.assertEqual(len(http.calls), 1)
        self.assertEqual(budget.used, 1)

    def test_run_provider_dispatches_groq_when_enabled(self):
        body = {'choices': [{'message': {'content': 'from provider'}}]}
        http = FakeHttp([(200, body)])
        cfg = {
            'ai_vision': {
                'enabled': True,
                'provider': 'groq',
                'model': 'qwen/qwen3.8-27b',
                'temperature': 0,
                'max_retries': 0,
            }
        }
        with mock.patch('ai_vision_groq.post_json', http):
            out = AI.run_provider(self.item, [str(self.img)], cfg, budget=G.CallBudget(5))
        # run_provider uses env key; patch transcribe to inject key via G.api_key
        # If GROQ_API_KEY is set in this environment, this would make a mocked post only.
        # If not set, skip. Force the key for this test by calling with patched env.
        if out is None or out.get('skip_reason') == 'GROQ_API_KEY is not set':
            with mock.patch.dict(os.environ, {'GROQ_API_KEY': 'k'}, clear=False):
                with mock.patch('ai_vision_groq.post_json', http):
                    out = AI.run_provider(self.item, [str(self.img)], cfg, budget=G.CallBudget(5))
        self.assertEqual(out['transcribed_text'], 'from provider')
        self.assertEqual(out['provider'], 'groq')

    def test_run_provider_stays_off_by_default(self):
        http = FakeHttp([(200, {'choices': [{'message': {'content': 'no'}}]})])
        with mock.patch.dict(os.environ, {}, clear=False):
            for name in ('CERTPASSLY_AI_VISION_ENABLED', 'CERTPASSLY_AI_VISION_PROVIDER'):
                os.environ.pop(name, None)
            with mock.patch('ai_vision_groq.post_json', http):
                out = AI.run_provider(self.item, [str(self.img)], {'ai_vision': {}})
        self.assertIsNone(out)
        self.assertEqual(http.calls, [])

    def test_report_includes_model_time_hash_not_key(self):
        rec = AI.build_record(
            self.item,
            {
                'source': 'groq',
                'provider': 'groq',
                'model': 'qwen/qwen3.8-27b',
                'confidence': 0.0,
                'request_time': '2026-11-21T12:00:00Z',
                'duration_ms': 120,
                'image_sha256': 'crop.png:abcd',
                'transcribed_text': 'hello',
                'groq_call_index': 1,
            },
            {'ok': True, 'reason': 'accepted'},
        )
        path = AI.write_report(str(self.dir), 'DEMO', [rec], groq_calls=1)
        payload = json.loads(Path(path).read_text())
        self.assertEqual(payload['groq_calls'], 1)
        item = payload['items'][0]
        self.assertEqual(item['model'], 'qwen/qwen3.8-27b')
        self.assertEqual(item['request_time'], '2026-11-21T12:00:00Z')
        self.assertEqual(item['image_sha256'], 'crop.png:abcd')
        dumped = Path(path).read_text()
        self.assertNotIn('GROQ_API_KEY', dumped)
        self.assertNotIn('Bearer ', dumped)

    def test_multiple_images_one_call(self):
        img2 = self.dir / 'crop2.png'
        _png(img2)
        body = {'choices': [{'message': {'content': 'a\n\nb'}}]}
        http = FakeHttp([(200, body)])
        out = G.transcribe_item(
            self.item, [str(self.img), str(img2)],
            {'max_retries': 0}, post=http, budget=G.CallBudget(5), key='k')
        self.assertEqual(out['transcribed_text'], 'a\n\nb')
        self.assertEqual(http.calls[0]['n_images'], 2)
        self.assertEqual(len(http.calls), 1)

    def test_max_retries_zero_does_not_retry(self):
        http = FakeHttp([(429, {'error': {'message': 'rate'}})])
        with mock.patch('ai_vision_groq.time.sleep', return_value=None):
            out = G.transcribe_item(
                self.item, [str(self.img)],
                {'max_retries': 0}, post=http, budget=G.CallBudget(5), key='k')
        self.assertEqual(len(http.calls), 1)
        self.assertIn('HTTP 429', out['skip_reason'])

    def test_http_400_includes_sanitized_message(self):
        http = FakeHttp([(400, {'error': {'message': 'Too many images provided. This model supports up to 3 images'}})])
        out = G.transcribe_item(
            self.item, [str(self.img)],
            {'max_retries': 2}, post=http, budget=G.CallBudget(5), key='test-key-not-real')
        self.assertEqual(out['http_status'], 400)
        self.assertIn('Too many images', out['skip_reason'])
        self.assertEqual(len(http.calls), 1)
        self.assertNotIn('test-key-not-real', json.dumps(out))

    def test_more_than_three_images_are_stitched_into_one_call(self):
        imgs = [self.img]
        for i in range(3):
            p = self.dir / ('extra%s.png' % i)
            _png(p)
            imgs.append(p)
        body = {'choices': [{'message': {'content': 'stitched ok'}}]}
        http = FakeHttp([(200, body)])
        out = G.transcribe_item(
            self.item, [str(p) for p in imgs],
            {'max_retries': 0}, post=http, budget=G.CallBudget(5), key='k')
        self.assertEqual(out['transcribed_text'], 'stitched ok')
        self.assertTrue(out['stitched'])
        self.assertEqual(len(http.calls), 1)
        self.assertEqual(http.calls[0]['n_images'], 1)
        self.assertIn('stitched:', out['image_sha256'])
        self.assertIn('sources:', out['image_sha256'])


    def test_429_honors_retry_after_header(self):
        body = {'choices': [{'message': {'content': 'ok after wait'}}]}
        http = FakeHttp([
            (429, {'error': {'message': 'rate'}}, {'Retry-After': '3'}),
            (200, body),
        ])
        slept = []
        out = G.transcribe_item(
            self.item, [str(self.img)],
            {'max_retries': 2, 'input_tokens_per_minute': 100000},
            post=http, budget=G.CallBudget(5), key='test-key-not-real', sleeper=slept.append)
        self.assertEqual(out['transcribed_text'], 'ok after wait')
        self.assertEqual(out['rate_limit_waits'], 1)
        self.assertEqual(out['wait_count'], 1)
        self.assertEqual(slept, [3.0])
        self.assertGreaterEqual(out['wait_ms'], 3000)
        self.assertNotIn('test-key-not-real', json.dumps(out))

    def test_429_honors_reset_tokens_header(self):
        body = {'choices': [{'message': {'content': 'ok'}}]}
        http = FakeHttp([
            (429, {}, {'x-ratelimit-reset-tokens': '2.5'}),
            (200, body),
        ])
        slept = []
        out = G.transcribe_item(
            self.item, [str(self.img)],
            {'max_retries': 2, 'input_tokens_per_minute': 100000},
            post=http, budget=G.CallBudget(5), key='k', sleeper=slept.append)
        self.assertEqual(out['http_status'], 200)
        self.assertEqual(slept, [2.5])
        self.assertEqual(out['rate_limit_waits'], 1)

    def test_429_honors_try_again_message(self):
        body = {'choices': [{'message': {'content': 'ok'}}]}
        err = {'error': {'message': 'Rate limit reached for model. Limit 7000 TPM used 7000 requested 800. Please try again in 6s. Need 800 more?'}}
        http = FakeHttp([(429, err), (200, body)])
        slept = []
        out = G.transcribe_item(
            self.item, [str(self.img)],
            {'max_retries': 2, 'input_tokens_per_minute': 100000},
            post=http, budget=G.CallBudget(5), key='k', sleeper=slept.append)
        self.assertEqual(out['http_status'], 200)
        self.assertEqual(slept, [6.0])
        self.assertEqual(out['rate_limit_waits'], 1)

    def test_429_wait_is_capped_and_max_two_waits(self):
        err = {'error': {'message': 'Please try again in 1m10s.'}}
        http = FakeHttp([(429, err), (429, err), (429, err), (200, {'choices': [{'message': {'content': 'late'}}]})])
        slept = []
        out = G.transcribe_item(
            self.item, [str(self.img)],
            {'max_retries': 5, 'max_rate_limit_wait_seconds': 65, 'max_rate_limit_waits': 2, 'input_tokens_per_minute': 100000},
            post=http, budget=G.CallBudget(5), key='k', sleeper=slept.append)
        self.assertEqual(out['http_status'], 429)
        self.assertIn('HTTP 429', out['skip_reason'])
        self.assertEqual(out['rate_limit_waits'], 2)
        self.assertEqual(slept, [65.0, 65.0])
        self.assertEqual(len(http.calls), 3)
        self.assertFalse(out['transcribed_text'])

    def test_itpm_pacer_waits_before_later_calls(self):
        clock = {'now': 1000.0}
        slept = []

        def now():
            return clock['now']

        def sleep(sec):
            slept.append(sec)
            clock['now'] += sec

        pace = G.TokenPace(budget_per_minute=1000, max_wait_seconds=65, sleeper=sleep, clock=now)
        pace.record(900)
        clock['now'] = 1010.0
        wait = pace.before_call(200)
        self.assertAlmostEqual(wait, 50.0)
        self.assertEqual(slept, [50.0])
        self.assertEqual(pace.pace_waits, 1)
        self.assertGreaterEqual(pace.pace_wait_ms, 50000)

        # Shared pacer across two items: first records 900 tokens, second must wait.
        slept.clear()
        clock['now'] = 2000.0
        pace2 = G.TokenPace(budget_per_minute=1000, max_wait_seconds=65, sleeper=sleep, clock=now)
        body1 = {'choices': [{'message': {'content': 'one'}}], 'usage': {'prompt_tokens': 900}}
        body2 = {'choices': [{'message': {'content': 'two'}}], 'usage': {'prompt_tokens': 200}}
        http = FakeHttp([(200, body1), (200, body2)])
        first = G.transcribe_item(
            self.item, [str(self.img)],
            {'max_retries': 0, 'input_tokens_per_minute': 1000},
            post=http, budget=G.CallBudget(5), key='k', pace=pace2, sleeper=sleep)
        second = G.transcribe_item(
            self.item, [str(self.img)],
            {'max_retries': 0, 'input_tokens_per_minute': 1000},
            post=http, budget=G.CallBudget(5), key='k', pace=pace2, sleeper=sleep)
        self.assertEqual(first['transcribed_text'], 'one')
        self.assertEqual(first['pace_waits'], 0)
        self.assertEqual(second['transcribed_text'], 'two')
        self.assertEqual(second['pace_waits'], 1)
        self.assertEqual(len(slept), 1)
        self.assertGreater(slept[0], 0)
        self.assertLessEqual(slept[0], 65)

    def test_report_sums_wait_counts(self):
        records = [
            {'question_key': 'q001', 'accepted': True, 'rate_limit_waits': 1, 'pace_waits': 0, 'wait_count': 1, 'wait_ms': 3000, 'transcribed_text': 'a', 'groq_call_index': 1},
            {'question_key': 'q002', 'accepted': False, 'rate_limit_waits': 0, 'pace_waits': 1, 'wait_count': 1, 'wait_ms': 4000, 'transcribed_text': 'b', 'groq_call_index': 2},
        ]
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = AI.write_report(tmp.name, 'DEMO', records, groq_calls=2)
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        self.assertEqual(data['rate_limit_waits'], 1)
        self.assertEqual(data['pace_waits'], 1)
        self.assertEqual(data['wait_count'], 2)
        self.assertEqual(data['wait_ms'], 7000)
        self.assertEqual(data['groq_calls'], 2)

    def test_defaults_include_itpm_budget(self):
        with mock.patch.dict(__import__('os').environ, {}, clear=False):
            for name in (
                'CERTPASSLY_AI_VISION_ENABLED', 'CERTPASSLY_AI_VISION_PROVIDER',
                'CERTPASSLY_AI_VISION_MODEL', 'CERTPASSLY_USE_COMMITTED_AI_READS',
            ):
                __import__('os').environ.pop(name, None)
            cfg = AI.vision_config({'ai_vision': {}})
        self.assertEqual(cfg['input_tokens_per_minute'], 6000)
        self.assertEqual(cfg['max_rate_limit_wait_seconds'], 65)
        self.assertEqual(cfg['max_rate_limit_waits'], 2)


class CollectImageTests(unittest.TestCase):
    def test_prefers_page_region_crop_over_source_path(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'media' / 'src').mkdir(parents=True)
        (root / 'media' / 'page-region').mkdir(parents=True)
        src = root / 'media' / 'src' / 'p-2_1.png'
        crop = root / 'media' / 'page-region' / 'crop-q003-p2-p-2_1.png'
        dest = root / 'media' / 'page-region' / 'q003-p-2_1.png'
        _png(src); _png(crop); _png(dest)
        item = {'question_key': 'q003', 'question_images': ['p-2_1.png']}
        paths = AI.collect_item_image_paths(item, str(root), [str(src)])
        self.assertEqual(paths, [str(crop)])


if __name__ == '__main__':
    unittest.main()
