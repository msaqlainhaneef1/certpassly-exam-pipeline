#!/usr/bin/env python3
"""Pluggable AI vision hook for OCR-held items. Off by default. No auto-fill."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

import fidelity
from ocr_retry import file_sha256


def _env_bool(name, default=None):
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == '':
        return default
    return str(raw).strip().lower() in ('1', 'true', 'yes', 'on')


def vision_config(ocr_cfg=None):
    cfg = dict((ocr_cfg or {}).get('ai_vision') or {})
    # File defaults stay off. Env can enable a provider in a private runner.
    if _env_bool('CERTPASSLY_AI_VISION_ENABLED') is not None:
        cfg['enabled'] = _env_bool('CERTPASSLY_AI_VISION_ENABLED')
    else:
        cfg.setdefault('enabled', False)
    env_provider = (os.environ.get('CERTPASSLY_AI_VISION_PROVIDER') or '').strip()
    if env_provider:
        cfg['provider'] = env_provider
    else:
        cfg.setdefault('provider', 'none')
    env_model = (os.environ.get('CERTPASSLY_AI_VISION_MODEL') or '').strip()
    if env_model:
        cfg['model'] = env_model
    cfg.setdefault('model', 'qwen/qwen3.8-27b')
    cfg.setdefault('temperature', 0)
    cfg.setdefault('timeout_seconds', 60)
    cfg.setdefault('max_retries', 2)
    cfg.setdefault('max_calls_per_run', 50)
    cfg.setdefault('input_tokens_per_minute', 6000)
    cfg.setdefault('max_rate_limit_wait_seconds', 65)
    cfg.setdefault('max_rate_limit_waits', 2)
    cfg.setdefault('tokens_per_image', 1200)
    cfg.setdefault('api_url', 'https://api.groq.com/openai/v1/chat/completions')
    cfg.setdefault('accept_ocr_word_confidence', 90)
    committed = _env_bool('CERTPASSLY_USE_COMMITTED_AI_READS')
    if committed is not None:
        cfg['use_committed_reads'] = committed
    else:
        cfg.setdefault('use_committed_reads', True)
    return cfg


def find_reads_paths(root, exam, explicit=None, out_dir=None):
    paths = []
    if explicit:
        paths.append(explicit)
    roots = []
    for r in (root, out_dir):
        if r:
            roots.append(r)
    try:
        import paths as P
        if P.root():
            roots.append(P.root())
    except Exception:
        pass
    seen = set()
    out = []
    for r in roots:
        r = os.path.abspath(r)
        if r in seen:
            continue
        seen.add(r)
        for cand in (
            os.path.join(r, 'review', 'ai-reads.json'),
            os.path.join(r, 'exams', exam or '', 'review', 'ai-reads.json'),
        ):
            if cand not in out:
                out.append(cand)
        folder = os.path.join(r, 'review', 'ai-reads')
        if os.path.isdir(folder):
            for name in sorted(os.listdir(folder)):
                if name.endswith('.json'):
                    out.append(os.path.join(folder, name))
        # out_dir is often workspace/out/CODE; also check workspace/review
        parent = os.path.dirname(r)
        if os.path.basename(parent) == 'out':
            out.append(os.path.join(os.path.dirname(parent), 'review', 'ai-reads.json'))
            folder = os.path.join(os.path.dirname(parent), 'review', 'ai-reads')
            if os.path.isdir(folder):
                for name in sorted(os.listdir(folder)):
                    if name.endswith('.json'):
                        out.append(os.path.join(folder, name))
    return out


def _load_json(path):
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding='utf-8') as fh:
        return json.load(fh)


def _rows_from(data, path):
    rows = []
    if isinstance(data, dict):
        if data.get('question_key') or data.get('transcribed_text'):
            rec = dict(data)
            rec['_source_path'] = path
            rows.append(rec)
        for key in ('items', 'reads', 'ai_reads'):
            if isinstance(data.get(key), list):
                for row in data[key]:
                    if isinstance(row, dict):
                        rec = dict(row)
                        rec['_source_path'] = path
                        rows.append(rec)
    elif isinstance(data, list):
        for row in data:
            if isinstance(row, dict):
                rec = dict(row)
                rec['_source_path'] = path
                rows.append(rec)
    return rows


def is_complete_read(row):
    if not isinstance(row, dict):
        return False
    key = str(row.get('question_key') or row.get('id') or '').strip()
    text = str(row.get('transcribed_text') or row.get('text') or '').strip()
    return bool(key and text)


def load_reads(root, exam, explicit=None, out_dir=None) -> dict:
    """Load committed AI reads. Never invents text. Empty files are ignored."""
    out = {}
    for path in find_reads_paths(root, exam, explicit, out_dir):
        data = _load_json(path)
        if data is None:
            continue
        for row in _rows_from(data, path):
            if not is_complete_read(row):
                continue
            key = str(row.get('question_key') or row.get('id'))
            rec = dict(row)
            rec['source'] = rec.get('source') or rec.get('model') or 'ai_vision'
            out[key] = rec
    return out


def high_conf_words_by_pass(ocr_item, min_conf=90, fid_cfg=None):
    """Token sequences of OCR words at or above min_conf, one list per pass id."""
    by_pass = {}
    for im in (ocr_item or {}).get('images') or []:
        if not isinstance(im, dict):
            continue
        passes = im.get('passes') or {}
        if passes:
            for pid, rec in passes.items():
                if not isinstance(rec, dict):
                    continue
                words = rec.get('words')
                seq = by_pass.setdefault(str(pid), [])
                if words:
                    for w in words:
                        try:
                            conf = float(w.get('conf'))
                        except (TypeError, ValueError, AttributeError):
                            continue
                        if conf < min_conf:
                            continue
                        seq.extend(fidelity.tokenize(w.get('text') or '', fid_cfg))
                elif rec.get('text'):
                    # Old extracts may lack per-word lists; cannot apply the
                    # confidence filter, so skip this pass rather than guess.
                    by_pass.setdefault(str(pid), [])
        else:
            seq = by_pass.setdefault('primary', [])
            for w in im.get('words') or []:
                try:
                    conf = float(w.get('conf'))
                except (TypeError, ValueError, AttributeError):
                    continue
                if conf < min_conf:
                    continue
                seq.extend(fidelity.tokenize(w.get('text') or '', fid_cfg))
    return by_pass


def is_subsequence(need, have) -> bool:
    i = 0
    for tok in have:
        if i < len(need) and tok == need[i]:
            i += 1
    return i == len(need)


def accept_ai_text(ai_text, ocr_item, item, fid_cfg=None, deny=None, min_conf=90):
    """Strict acceptance. Does not invent text or lower the fidelity floors.

    High-confidence words are taken from the original dual OCR passes, not from
    a later failed retry that may have invented tokens.
    """
    fid_cfg = fid_cfg or {}
    reasons = []
    ai_tokens = fidelity.tokenize(ai_text or '', fid_cfg)
    by_pass = high_conf_words_by_pass(ocr_item, min_conf=min_conf, fid_cfg=fid_cfg)
    if not by_pass:
        reasons.append('no OCR high-confidence words were available to check')
    for pid, need in by_pass.items():
        if need and not is_subsequence(need, ai_tokens):
            missing = [t for t in need if t not in ai_tokens]
            reasons.append(
                'AI text is missing high-confidence OCR words from pass %s in order%s' % (
                    pid, (': ' + ', '.join(missing[:12])) if missing else ''))
    pdf = fidelity.source_pdf_text(item, fid_cfg, deny=deny)
    pdf_tokens = fidelity.tokenize(pdf, fid_cfg)
    # PDF words may already live in the text-layer stem/options. The image
    # transcription is not required to repeat the stem. Coverage is checked
    # against the AI text plus the extracted text-layer stem and choices.
    layer = ' '.join([
        ai_text or '',
        item.get('stem') or '',
        ' '.join(str(v) for v in (item.get('options') or {}).values()),
        item.get('source_text') or '',
    ])
    covered = fidelity.tokenize(layer, fid_cfg)
    missing_pdf = [t for t in pdf_tokens if t not in set(covered)]
    if missing_pdf:
        reasons.append('PDF text layer words not covered: ' + ', '.join(missing_pdf[:20]))
    ok = not reasons
    return {
        'ok': ok,
        'reasons': reasons,
        'reason': '; '.join(reasons),
        'ai_token_count': len(ai_tokens),
        'pdf_word_count': len(pdf_tokens),
        'passes_checked': sorted(by_pass),
    }


def mark_reviewer_needed(question):
    """Set reviewer_needed on the site answer only. No extra schema-forbidden fields."""
    q = dict(question or {})
    answer = dict(q.get('answer') or {})
    answer['reviewer_needed'] = True
    q['answer'] = answer
    return q


def build_record(item, read, verdict, now=None):
    now = now or datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return {
        'question_key': (item or {}).get('question_key') or read.get('question_key'),
        'accepted': bool(verdict and verdict.get('ok')),
        'source': read.get('source') or 'ai_vision',
        'model': read.get('model') or read.get('source') or 'ai_vision',
        'confidence': read.get('confidence'),
        'image_sha256': read.get('image_sha256') or '',
        'source_path': read.get('_source_path') or '',
        'reason': '' if (verdict or {}).get('ok') else ((verdict or {}).get('reason') or ''),
        'recorded_at': now,
        'request_time': read.get('request_time') or '',
        'duration_ms': read.get('duration_ms'),
        'http_status': read.get('http_status'),
        'provider': read.get('provider') or read.get('source') or '',
        'groq_call_index': read.get('groq_call_index'),
        'skip_reason': read.get('skip_reason') or '',
        'transcribed_text': read.get('transcribed_text') or read.get('text') or '',
        'rate_limit_waits': int(read.get('rate_limit_waits') or 0),
        'pace_waits': int(read.get('pace_waits') or 0),
        'wait_count': int(read.get('wait_count') or 0),
        'wait_ms': int(read.get('wait_ms') or 0),
    }


def write_report(out_dir, exam, records, groq_calls=None):
    export_dir = os.path.join(out_dir, 'export')
    os.makedirs(export_dir, exist_ok=True)
    path = os.path.join(export_dir, 'ai-vision.json')
    accepted = sum(1 for r in records if r.get('accepted'))
    if groq_calls is None:
        groq_calls = 0
        for rec in records:
            if rec.get('groq_call_index'):
                try:
                    groq_calls = max(groq_calls, int(rec['groq_call_index']))
                except (TypeError, ValueError):
                    pass
    payload = {
        'exam': exam,
        'count': len(records),
        'accepted': accepted,
        'rejected': len(records) - accepted,
        'groq_calls': groq_calls,
        'rate_limit_waits': sum(int(r.get('rate_limit_waits') or 0) for r in records),
        'pace_waits': sum(int(r.get('pace_waits') or 0) for r in records),
        'wait_count': sum(int(r.get('wait_count') or 0) for r in records),
        'wait_ms': sum(int(r.get('wait_ms') or 0) for r in records),
        'note': 'AI vision provenance. This file is a raw-exam report, not a site v2 field. The API key is never stored here.',
        'items': records,
    }
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False)
        fh.write('\n')
    return path


def _as_vision_cfg(cfg):
    if isinstance(cfg, dict) and 'ai_vision' in cfg:
        return vision_config(cfg)
    if isinstance(cfg, dict) and ('provider' in cfg or 'model' in cfg or 'enabled' in cfg):
        return vision_config({'ai_vision': cfg})
    return vision_config(cfg)


def _page_region_crop(pr_dir, key, base, safe):
    """Return the 400 dpi crop-* file for this image when it exists."""
    if not pr_dir or not os.path.isdir(pr_dir):
        return None
    suffixes = []
    for part in (base, safe):
        if part and part not in suffixes:
            suffixes.append(part)
    # Also match when the stored name already includes the question key.
    if key and base.startswith('%s-' % key):
        rest = base[len(key) + 1:]
        if rest and rest not in suffixes:
            suffixes.append(rest)
    hits = []
    try:
        names = os.listdir(pr_dir)
    except OSError:
        return None
    for name in names:
        if not name.startswith('crop-') or not name.lower().endswith(('.png', '.jpg', '.jpeg')):
            continue
        if key and ('-%s-' % key) not in ('-' + name) and not name.startswith('crop-%s-' % key) and key not in name:
            # still allow suffix-only matches below
            pass
        for suf in suffixes:
            if name.endswith(suf) or name.endswith('-' + suf):
                hits.append(name)
                break
    if not hits:
        return None
    # Prefer a crop that also contains the question key when several match.
    hits.sort(key=lambda n: (0 if key and key in n else 1, n))
    return os.path.join(pr_dir, hits[0])


def collect_item_image_paths(item, out_dir, ocr_images=None):
    """Prefer 400 dpi page-region crops, then enhance retries, then source images."""
    from ocr_retry import _safe_name
    key = (item or {}).get('question_key') or 'item'
    names = list((item or {}).get('question_images') or [])
    names += [fn for fn in ((item or {}).get('answer_images') or []) if fn not in names]
    if ocr_images:
        for im in ocr_images:
            if isinstance(im, dict):
                fn = im.get('crop') or im.get('file') or im.get('path')
            else:
                fn = im
            if fn and fn not in names:
                names.append(fn)
    def logical(base, key=key):
        name = os.path.basename(str(base))
        prefix = '%s-' % key
        if key and name.startswith(prefix):
            return name[len(prefix):]
        return name

    paths = []
    seen = set()
    seen_logical = set()
    pr_dir = os.path.join(out_dir, 'media', 'page-region') if out_dir else ''
    for fn in names:
        raw = str(fn)
        base = os.path.basename(raw)
        safe = _safe_name(base)
        logi = logical(base)
        if logi in seen_logical or base in seen_logical:
            continue
        cands = []
        crop = _page_region_crop(pr_dir, key, base, safe)
        if crop:
            cands.append(crop)
        if out_dir:
            cands.extend([
                os.path.join(out_dir, 'media', 'page-region', '%s-%s' % (key, safe)),
                os.path.join(out_dir, 'media', 'page-region', '%s-%s' % (key, base)),
                os.path.join(out_dir, 'media', 'page-region', base),
                os.path.join(out_dir, 'media', 'retry', '%s-%s' % (key, safe)),
                os.path.join(out_dir, 'media', 'retry', '%s-%s' % (key, base)),
                os.path.join(out_dir, 'media', 'src', base),
            ])
        if os.path.isfile(raw):
            cands.append(raw)
        for cand in cands:
            if cand and os.path.isfile(cand) and cand not in seen:
                paths.append(cand)
                seen.add(cand)
                seen_logical.add(logi)
                seen_logical.add(base)
                seen_logical.add(safe)
                seen_logical.add(logical(os.path.basename(cand)))
                break
    return paths


def run_provider(item, images, cfg, out_dir=None, budget=None, pace=None):
    """Run the configured vision provider. Returns None when disabled.

    The default provider is none. Groq is used only when enabled and provider
    is groq. The API key is read from GROQ_API_KEY and is never logged.
    A hook_module remains supported for other providers.
    """
    vcfg = _as_vision_cfg(cfg)
    if not vcfg.get('enabled'):
        return None
    provider = str(vcfg.get('provider') or 'none').strip().lower()
    if provider in ('', 'none', 'off', 'disabled'):
        return None
    # Prefer 400 dpi crops from out_dir even when the caller passed source paths.
    paths = collect_item_image_paths(item, out_dir, images)
    if not paths and images and all(isinstance(x, str) for x in images):
        paths = [p for p in images if p and os.path.isfile(p)]
    if provider == 'groq':
        import ai_vision_groq as G
        return G.transcribe_item(item, paths, vcfg, budget=budget, pace=pace)
    hook = vcfg.get('hook_module')
    if not hook:
        return None
    import importlib
    mod = importlib.import_module(hook)
    fn = getattr(mod, 'transcribe_item', None)
    if not callable(fn):
        return None
    return fn(item, paths, vcfg)
