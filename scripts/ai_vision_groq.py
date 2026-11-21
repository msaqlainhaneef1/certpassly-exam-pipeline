#!/usr/bin/env python3
"""Groq vision provider for OCR-held items. The API key is never logged."""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request

DEFAULT_API_URL = 'https://api.groq.com/openai/v1/chat/completions'
DEFAULT_MODEL = 'qwen/qwen3.8-27b'
DEFAULT_USER_AGENT = 'certpassly-exam-pipeline/1.3.0'
MAX_IMAGES_PER_REQUEST = 3
TRANSCRIBE_PROMPT = (
    'Transcribe every visible character in the image(s) exactly as written. '
    'Include line numbers, punctuation, spacing, symbols, and typographic marks as they appear. '
    'Do not correct, complete, translate, or explain the text. '
    'Do not add words that are not visible. '
    'If there are several images, transcribe them in order, separated by a blank line. '
    'Return only the transcription.'
)


def api_key_from_env():
    """Read GROQ_API_KEY from the environment. Never log the value."""
    raw = os.environ.get('GROQ_API_KEY')
    if raw is None:
        return None
    key = str(raw).strip()
    return key or None


class CallBudget:
    """Per-run cap on provider HTTP calls."""

    def __init__(self, max_calls=50):
        try:
            self.max_calls = int(max_calls)
        except (TypeError, ValueError):
            self.max_calls = 50
        if self.max_calls < 0:
            self.max_calls = 0
        self.used = 0

    def remaining(self):
        return max(0, self.max_calls - self.used)

    def allow(self):
        if self.used >= self.max_calls:
            return False
        self.used += 1
        return True


def image_to_data_uri(path):
    if not path or not os.path.isfile(path):
        return None
    ext = os.path.splitext(path)[1].lower()
    mime = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
            '.gif': 'image/gif', '.webp': 'image/webp'}.get(ext, 'image/png')
    with open(path, 'rb') as fh:
        blob = fh.read()
    if not blob:
        return None
    return 'data:%s;base64,%s' % (mime, base64.b64encode(blob).decode('ascii'))


def _as_int(val, default):
    if val is None or val == '':
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _as_float(val, default):
    if val is None or val == '':
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def stitch_images(image_paths, dest):
    """Stack images top to bottom with a short white gap. Returns dest or None."""
    import cv2
    import numpy as np
    loaded = []
    for path in image_paths or []:
        if not path or not os.path.isfile(path):
            continue
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None or img.size == 0:
            continue
        loaded.append(img)
    if not loaded:
        return None
    if len(loaded) == 1:
        ok = cv2.imwrite(dest, loaded[0])
        return dest if ok and os.path.isfile(dest) else None
    width = max(im.shape[1] for im in loaded)
    gap = 16
    parts = []
    for i, im in enumerate(loaded):
        if im.shape[1] != width:
            pad = np.full((im.shape[0], width - im.shape[1], 3), 255, dtype=im.dtype)
            im = np.hstack([im, pad])
        parts.append(im)
        if i < len(loaded) - 1:
            parts.append(np.full((gap, width, 3), 255, dtype=im.dtype))
    stacked = np.vstack(parts)
    os.makedirs(os.path.dirname(dest) or '.', exist_ok=True)
    ok = cv2.imwrite(dest, stacked)
    return dest if ok and os.path.isfile(dest) else None


def prepare_image_paths(image_paths, max_images=MAX_IMAGES_PER_REQUEST, work_dir=None):
    """Return a list of at most max_images paths, stitching when needed."""
    paths = [p for p in (image_paths or []) if p and os.path.isfile(p)]
    if len(paths) <= max_images:
        return paths, False
    dest_dir = work_dir or tempfile_dir()
    dest = os.path.join(dest_dir, 'groq-stitched.png')
    stitched = stitch_images(paths, dest)
    if stitched:
        return [stitched], True
    return paths[:max_images], False


def tempfile_dir():
    import tempfile
    return tempfile.mkdtemp(prefix='certpassly-groq-')


def build_payload(image_paths, cfg=None):
    cfg = cfg or {}
    model = cfg.get('model') or DEFAULT_MODEL
    temperature = _as_float(cfg.get('temperature'), 0.0)
    prompt = cfg.get('prompt') or TRANSCRIBE_PROMPT
    content = [{'type': 'text', 'text': prompt}]
    used = []
    for path in image_paths or []:
        uri = image_to_data_uri(path)
        if not uri:
            continue
        content.append({'type': 'image_url', 'image_url': {'url': uri}})
        used.append(path)
    if len(content) == 1:
        return None, used
    payload = {
        'model': model,
        'temperature': temperature,
        'messages': [{'role': 'user', 'content': content}],
    }
    return payload, used


def post_json(url, headers, payload, timeout):
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers=headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode('utf-8', errors='replace')
            status = getattr(resp, 'status', None) or resp.getcode()
            hdrs = _headers_dict(getattr(resp, 'headers', None))
            return int(status), json.loads(body) if body else {}, hdrs
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode('utf-8', errors='replace') if exc.fp else ''
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {}
        return int(exc.code), parsed, _headers_dict(getattr(exc, 'headers', None))


def _headers_dict(headers):
    if not headers:
        return {}
    try:
        items = headers.items()
    except AttributeError:
        try:
            items = dict(headers).items()
        except Exception:
            return {}
    out = {}
    for key, value in items:
        out[str(key)] = value if isinstance(value, str) else str(value)
    return out


def unpack_post_result(result):
    """Accept (status, body) or (status, body, headers)."""
    if not isinstance(result, tuple) or len(result) < 2:
        raise TypeError('provider post() must return a status and body')
    status, body = result[0], result[1]
    headers = result[2] if len(result) >= 3 and result[2] is not None else {}
    if not isinstance(headers, dict):
        headers = _headers_dict(headers)
    return int(status), body, headers


def _header(headers, *names):
    if not headers:
        return None
    lower = {str(k).lower(): v for k, v in headers.items()}
    for name in names:
        if name.lower() in lower:
            val = lower[name.lower()]
            if val is None or val == '':
                continue
            return str(val).strip()
    return None


def _parse_seconds_token(raw, now=None):
    """Parse Retry-After, reset headers, or a short duration like 6s or 1m5s."""
    import re
    from email.utils import parsedate_to_datetime
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    # HTTP-date
    try:
        dt = parsedate_to_datetime(text)
        if dt is not None:
            stamp = dt.timestamp()
            base = time.time() if now is None else now
            return max(0.0, stamp - base)
    except (TypeError, ValueError, OverflowError):
        pass
    m = re.fullmatch(r'(?:(\d+)h)?\s*(?:(\d+)m)?\s*(?:(\d+(?:\.\d+)?)s)?', text, re.I)
    if m and any(m.groups()):
        hours = float(m.group(1) or 0)
        mins = float(m.group(2) or 0)
        secs = float(m.group(3) or 0)
        return hours * 3600 + mins * 60 + secs
    try:
        val = float(text)
    except (TypeError, ValueError):
        return None
    # Large values are unix timestamps.
    if val > 1000000000:
        base = time.time() if now is None else now
        return max(0.0, val - base)
    return max(0.0, val)


def parse_retry_wait_seconds(status, body, headers=None, max_wait=65.0, now=None):
    """Seconds to wait after HTTP 429. Prefers Retry-After, then reset-tokens, then the message."""
    import re
    try:
        code = int(status)
    except (TypeError, ValueError):
        return None
    if code != 429:
        return None
    cap = _as_float(max_wait, 65.0)
    if cap < 0:
        cap = 0.0
    raw = _header(headers, 'Retry-After', 'retry-after')
    wait = _parse_seconds_token(raw, now=now) if raw else None
    if wait is None:
        raw = _header(headers, 'x-ratelimit-reset-tokens')
        wait = _parse_seconds_token(raw, now=now) if raw else None
    if wait is None and isinstance(body, dict):
        err = body.get('error') or {}
        msg = err.get('message') if isinstance(err, dict) else err
        msg = str(msg or '')
        m = re.search(r'try again in\s+((?:\d+\s*h)?\s*(?:\d+\s*m)?\s*(?:\d+(?:\.\d+)?)\s*s?)', msg, re.I)
        if m:
            wait = _parse_seconds_token(m.group(1).strip(), now=now)
    if wait is None:
        return None
    return min(cap, max(0.0, wait))


def estimate_input_tokens(payload, image_count, tokens_per_image=1200):
    """Estimate prompt tokens without counting base64 image bytes."""
    per = _as_int(tokens_per_image, 1200)
    if per < 0:
        per = 0
    text_chars = 0
    for msg in (payload or {}).get('messages') or []:
        if not isinstance(msg, dict):
            continue
        content = msg.get('content')
        if isinstance(content, str):
            text_chars += len(content)
            continue
        for part in content or []:
            if isinstance(part, dict) and part.get('type') == 'text':
                text_chars += len(part.get('text') or '')
    text_tokens = max(1, (text_chars + 3) // 4)
    return text_tokens + per * max(0, int(image_count or 0))


def prompt_tokens_from_body(body):
    if not isinstance(body, dict):
        return None
    usage = body.get('usage') or {}
    if not isinstance(usage, dict) or usage.get('prompt_tokens') is None:
        return None
    try:
        return int(usage.get('prompt_tokens'))
    except (TypeError, ValueError):
        return None


class TokenPace:
    """Pace Groq calls so estimated input tokens stay under a per-minute budget."""

    def __init__(self, budget_per_minute=6000, max_wait_seconds=65.0, window_seconds=60.0, sleeper=None, clock=None):
        self.budget = max(0, _as_int(budget_per_minute, 6000))
        self.max_wait_seconds = max(0.0, _as_float(max_wait_seconds, 65.0))
        self.window_seconds = max(1.0, _as_float(window_seconds, 60.0))
        self.sleeper = sleeper or time.sleep
        self.clock = clock or time.time
        self.events = []
        self.pace_waits = 0
        self.pace_wait_ms = 0

    def _prune(self, now):
        cutoff = now - self.window_seconds
        self.events = [(ts, tok) for ts, tok in self.events if ts > cutoff]

    def before_call(self, estimated_tokens):
        tokens = max(0, int(estimated_tokens or 0))
        if self.budget <= 0 or tokens <= 0:
            return 0.0
        now = self.clock()
        self._prune(now)
        used = sum(tok for _ts, tok in self.events)
        # A single call may itself exceed the budget; still send it.
        if used == 0 or used + tokens <= self.budget:
            return 0.0
        need = used + tokens - self.budget
        freed = 0
        wait = self.window_seconds
        for ts, tok in self.events:
            freed += tok
            if freed >= need:
                wait = max(0.0, self.window_seconds - (now - ts))
                break
        wait = min(wait, self.max_wait_seconds)
        if wait > 0:
            self.sleeper(wait)
            self.pace_waits += 1
            self.pace_wait_ms += int(wait * 1000)
            self._prune(self.clock())
        return wait

    def record(self, tokens):
        try:
            amount = int(tokens or 0)
        except (TypeError, ValueError):
            amount = 0
        if amount > 0:
            self.events.append((self.clock(), amount))


def _message_text(body):
    if not isinstance(body, dict):
        return ''
    choices = body.get('choices') or []
    if not choices or not isinstance(choices[0], dict):
        return ''
    msg = choices[0].get('message') or {}
    text = msg.get('content')
    if isinstance(text, list):
        parts = []
        for part in text:
            if isinstance(part, dict) and part.get('text'):
                parts.append(part['text'])
            elif isinstance(part, str):
                parts.append(part)
        return '\n'.join(parts).strip()
    return str(text or '').strip()


def _redact(text, key):
    """Drop any accidental copy of the key from a string we might log."""
    if not text or not key:
        return text
    return str(text).replace(key, '[redacted]')


def transcribe_item(item, image_paths, cfg=None, post=None, budget=None, key=None, pace=None, sleeper=None):
    """Call Groq once for an item. Returns a read dict or a skipped/error dict.

    The API key is never included in the return value or in log fields.
    HTTP 429 waits use Retry-After, x-ratelimit-reset-tokens, or a
    'try again in Xs' message, capped per wait, with a max wait count.
    Calls are also paced against an input-tokens-per-minute budget.
    """
    cfg = cfg or {}
    key = key if key is not None else api_key_from_env()
    sleeper = sleeper or time.sleep
    started = time.time()
    request_time = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    model = cfg.get('model') or DEFAULT_MODEL
    out = {
        'question_key': (item or {}).get('question_key'),
        'source': 'groq',
        'provider': 'groq',
        'model': model,
        'request_time': request_time,
        'image_sha256': '',
        'transcribed_text': '',
        'rate_limit_waits': 0,
        'pace_waits': 0,
        'wait_count': 0,
        'wait_ms': 0,
    }
    if not key:
        out['skip_reason'] = 'GROQ_API_KEY is not set'
        out['duration_ms'] = int((time.time() - started) * 1000)
        return out
    if budget is not None and not budget.allow():
        out['skip_reason'] = 'AI vision call cap reached'
        out['duration_ms'] = int((time.time() - started) * 1000)
        return out
    prepared, stitched = prepare_image_paths(image_paths, MAX_IMAGES_PER_REQUEST)
    out['stitched'] = bool(stitched)
    payload, used = build_payload(prepared, cfg)
    if not payload:
        out['skip_reason'] = 'no readable images for Groq'
        out['duration_ms'] = int((time.time() - started) * 1000)
        return out
    from ocr_retry import file_sha256
    used_hash = ' | '.join(
        '%s:%s' % (os.path.basename(p), file_sha256(p) or '') for p in used)
    if stitched:
        src_hash = ' | '.join(
            '%s:%s' % (os.path.basename(p), file_sha256(p) or '') for p in image_paths if p and os.path.isfile(p))
        out['image_sha256'] = 'stitched:%s; sources: %s' % (used_hash, src_hash)
    else:
        out['image_sha256'] = used_hash
    url = cfg.get('api_url') or DEFAULT_API_URL
    timeout = _as_float(cfg.get('timeout_seconds'), 60.0)
    max_retries = _as_int(cfg.get('max_retries'), 2)
    max_wait = _as_float(cfg.get('max_rate_limit_wait_seconds'), 65.0)
    max_rl_waits = _as_int(cfg.get('max_rate_limit_waits'), 2)
    tokens_per_image = _as_int(cfg.get('tokens_per_image'), 1200)
    if pace is None:
        pace = TokenPace(
            budget_per_minute=_as_int(cfg.get('input_tokens_per_minute'), 6000),
            max_wait_seconds=max_wait,
            sleeper=sleeper,
        )
    else:
        # Use the same sleeper when the caller did not bind one on the pacer.
        if getattr(pace, 'sleeper', None) is time.sleep and sleeper is not time.sleep:
            pace.sleeper = sleeper
    headers = {
        'Authorization': 'Bearer ' + key,
        'Content-Type': 'application/json',
        'User-Agent': cfg.get('user_agent') or DEFAULT_USER_AGENT,
    }
    poster = post or post_json
    last_status = None
    last_error = None
    attempts = max(1, max_retries + 1)
    rate_limit_waits = 0
    rate_limit_wait_ms = 0
    pace_waits_before = getattr(pace, 'pace_waits', 0) or 0
    pace_ms_before = getattr(pace, 'pace_wait_ms', 0) or 0
    image_count = len(payload.get('messages', [{}])[0].get('content') or []) - 1
    estimated = estimate_input_tokens(payload, image_count, tokens_per_image)

    def _finish_waits():
        pace_waits = max(0, (getattr(pace, 'pace_waits', 0) or 0) - pace_waits_before)
        pace_ms = max(0, (getattr(pace, 'pace_wait_ms', 0) or 0) - pace_ms_before)
        out['rate_limit_waits'] = rate_limit_waits
        out['pace_waits'] = pace_waits
        out['wait_count'] = rate_limit_waits + pace_waits
        out['wait_ms'] = rate_limit_wait_ms + pace_ms

    for i in range(attempts):
        if pace is not None:
            pace.before_call(estimated)
        try:
            status, body, resp_headers = unpack_post_result(poster(url, headers, payload, timeout))
        except Exception as exc:
            last_error = _redact(str(exc), key)
            last_status = None
            if i + 1 < attempts:
                sleeper(min(2 ** i, 8))
            continue
        last_status = status
        used_tokens = prompt_tokens_from_body(body)
        if pace is not None:
            pace.record(used_tokens if used_tokens is not None else estimated)
        if status == 200:
            text = _message_text(body)
            out['transcribed_text'] = text
            out['http_status'] = status
            out['attempts'] = i + 1
            out['duration_ms'] = int((time.time() - started) * 1000)
            if budget is not None:
                out['groq_call_index'] = budget.used
            if used_tokens is not None:
                out['prompt_tokens'] = used_tokens
            if not text:
                out['skip_reason'] = 'Groq returned an empty transcription'
            _finish_waits()
            return out
        # Retry transient failures only. Do not retry 401/403/400.
        last_error = 'HTTP %s' % status
        if isinstance(body, dict):
            err = body.get('error') or {}
            if isinstance(err, dict) and err.get('message'):
                last_error = 'HTTP %s: %s' % (status, _redact(str(err.get('message')), key)[:200])
        if status in (401, 403, 400, 404, 413, 422):
            break
        if i + 1 >= attempts:
            break
        if status == 429:
            if rate_limit_waits >= max_rl_waits:
                break
            wait = parse_retry_wait_seconds(status, body, resp_headers, max_wait=max_wait)
            if wait is None:
                wait = min(2 ** i, 8)
            wait = min(max_wait, max(0.0, wait))
            sleeper(wait)
            rate_limit_waits += 1
            rate_limit_wait_ms += int(wait * 1000)
            continue
        sleeper(min(2 ** i, 8))
    out['http_status'] = last_status
    out['attempts'] = i + 1 if last_status is not None or last_error else attempts
    out['skip_reason'] = last_error or 'Groq request failed'
    out['duration_ms'] = int((time.time() - started) * 1000)
    if budget is not None:
        out['groq_call_index'] = budget.used
    _finish_waits()
    return out
