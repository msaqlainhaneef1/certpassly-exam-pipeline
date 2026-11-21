#!/usr/bin/env python3
"""Build the site v2 exam file from a technical PDF extract. No AI, no web.

Usage:
  build_technical_export.py --exam CODE --out-dir DIR [--catalog FILE] [--root DIR]

Reads extracted/split.json, extracted/visual_draft.json, extracted/ocr.json
and catalog.csv. Writes:
  {exam}.site-format.v2.json
  export/technical_report.json
  export/cannot-convert.json
  export/fidelity.json
  export/fidelity.md
  export/ocr-retry.json
  export/review-sheet.json, .md, .html
  export/owner-checked.json
  export/ai-vision.json
  questions.json  (minimal technical bank for a later research pass)

Exam header comes from the catalog only. Explanation is omitted. Items with
no owner key are exported as answer_not_found (scoring_excluded, reviewer_needed).
Items the type rules cannot represent exactly are held in cannot-convert.
OCR confidence is recorded per item in the report.
"""
from __future__ import annotations
import argparse, csv, json, os, re, sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
import paths
import qtypes
import export_question_v2 as E
import vision_util as V
import fidelity
import ocr_extract as O
import ocr_retry
import text_structures as TS
import owner_corrections as OC
import review_sheet
import ai_vision as AI

DEFAULT_DOMAIN = 'Unassigned'


def _load_json(path, default=None):
    if not path or not os.path.isfile(path):
        return default
    with open(path, encoding='utf-8') as fh:
        return json.load(fh)


def catalog_row(catalog_path, exam):
    if not catalog_path or not os.path.isfile(catalog_path):
        return {}
    with open(catalog_path, encoding='utf-8', newline='') as fh:
        for row in csv.DictReader(fh):
            if (row.get('exam_code') or '') == exam or (row.get('sheet_label') or '') == exam:
                return row
    return {}


def exam_header(row, exam, question_count):
    label = (row.get('sheet_label') or row.get('exam_code') or exam or '').strip() or exam
    vendor = (row.get('vendor') or '').strip() or 'Vendor'
    cert = (row.get('certification') or '').strip() or label
    name = (row.get('exam_name') or '').strip() or label
    return {
        'vendor': vendor,
        'certification': cert,
        'exam_code': (row.get('exam_code') or exam or label).strip(),
        'name': name,
        'question_count': int(question_count),
    }


def option_keys(opts):
    return sorted((opts or {}), key=lambda k: k.lower())


def letter_indexes(answer_raw, n_options):
    letters = re.findall(r'[A-H]', (answer_raw or '').upper())
    out = []
    for L in letters:
        i = ord(L) - ord('A')
        if 0 <= i < n_options and i not in out:
            out.append(i)
    return out


def alt_for(item, ocr_item, fname):
    """Alt text must come from OCR words only. Never invent a caption."""
    lines = []
    words = []
    for im in (ocr_item or {}).get('images') or []:
        if im.get('file') == fname:
            lines = [ln.get('t') for ln in (im.get('lines') or []) if (ln.get('t') or '').strip()]
            words = [w.get('text') for w in (im.get('words') or []) if (w.get('text') or '').strip()]
            if im.get('text'):
                words = words or [im.get('text')]
            break
    text = ' '.join(words).strip() or ' '.join(lines).strip()
    return text or None


def media_list(item, exam_code, ocr_item):
    out = []
    for fn in item.get('question_images') or []:
        url = E.site_media_url(f'{exam_code}/media/{os.path.basename(fn)}')
        if not url:
            continue
        alt = alt_for(item, ocr_item, fn)
        if not alt:
            # Invented captions would fail the extra-word coverage check.
            continue
        out.append({'url': url, 'alt': alt})
    return out


def table_block(table):
    if not table or not isinstance(table, list):
        return None
    width = max((len(r) for r in table), default=0)
    if width < 2 or len(table) < 2:
        return None
    rows = [list(r) + [''] * (width - len(r)) for r in table]
    columns = [E.plain_to_rich(c or ' ') for c in rows[0]]
    body = rows[1:]
    row_labels = [E.plain_to_rich(r[0] or ' ') for r in body]
    cells = [[E.plain_to_rich(c or ' ') for c in r] for r in body]
    return {'type': 'table', 'columns': columns, 'rows': row_labels, 'cells': cells}


def empty_key(typ):
    if typ in ('single_choice', 'true_false', 'image_based_choice', 'multiple_select', 'hotspot_multi',
               'ordering', 'scenario_standalone', 'case_study_group'):
        return []
    return {}


STAGING_TAG = 'staging_draft_only'


def type_is_publishable(typ):
    """True only when the site registry marks the type publishable."""
    types, _aliases = qtypes.registry()
    rec = types.get(typ) if isinstance(types, dict) else None
    if not isinstance(rec, dict):
        return False
    return bool(rec.get('publishable'))


def staging_questions(questions):
    """Question keys that must stay draft (site type is not publishable yet)."""
    out = []
    for q in questions or []:
        typ = q.get('type')
        tags = q.get('tags') or []
        if typ and (STAGING_TAG in tags or not type_is_publishable(typ)):
            out.append({'question_key': q.get('question_key'), 'type': typ, 'publication': 'draft_only'})
    return out


def write_staging_report(out, exam, questions):
    rows = staging_questions(questions)
    path = os.path.join(out, 'export', 'staging-types.json')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    doc = {
        'exam': exam,
        'note': 'These types are enabled on the site but not publishable. Import them as drafts only. Do not publish until the site flag is on.',
        'count': len(rows),
        'items': rows,
    }
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write('\n')
    return doc


def build_learner(typ, item, visual, ocr_item, exam_code):
    struct = item.get('_structure') or {}
    stem_text = item.get('stem') or ' '
    if typ in ('matching', 'categorization') or (typ == 'drag_drop' and struct.get('type') == 'drag_drop'):
        stem_text = struct.get('intro') or ' '
    elif typ == 'scenario_standalone':
        stem_text = struct.get('question') or ' '
    elif typ == 'case_study_group':
        stem_text = struct.get('question') or ' '
    elif typ == 'text_cloze':
        stem_text = struct.get('intro') or ' '
    elif typ in ('single_choice_matrix', 'hotspot_single', 'hotspot_multi') and not (item.get('stem') or '').strip():
        stem_text = ' '
    learner = {'stem': E.plain_to_rich(stem_text)}
    opts = item.get('options') or {}
    keys = option_keys(opts)
    if typ in ('single_choice', 'true_false', 'image_based_choice', 'multiple_select',
               'scenario_standalone', 'case_study_group') and keys:
        learner['choices'] = [E.plain_to_rich(opts[k] or ' ') for k in keys]
    if typ in ('categorization',) or (typ == 'drag_drop' and struct.get('type') == 'drag_drop'):
        learner['choices'] = [E.plain_to_rich(t or ' ') for t in struct.get('items') or []]
    media = media_list(item, exam_code, ocr_item)
    area_img = (visual or {}).get('qimg') if (visual or {}).get('area') else None
    if area_img and typ in ('yes_no_matrix', 'single_choice_matrix', 'multi_select_matrix', 'inline_dropdown', 'multi_blank_dropdown'):
        # The answer area itself is rebuilt as the interaction; only separate exhibits stay as media.
        media = [m for m in media if not m['url'].endswith('/' + os.path.basename(area_img))]
    if typ in ('image_based_choice', 'active_screen', 'hotspot_single', 'hotspot_multi') or media:
        if typ in ('yes_no_matrix', 'inline_dropdown', 'multi_blank_dropdown') or media:
            if media:
                learner['media'] = media
    elif media:
        learner['media'] = media
    blocks = []
    table = item.get('ocr_table') or (ocr_item or {}).get('table')
    # An answer area read by layout is rebuilt as the interaction; an OCR table of
    # the same image would repeat it (with control glyphs), so it is not added.
    if table and typ not in ('yes_no_matrix',) and not (visual or {}).get('area'):
        blk = table_block(table)
        if blk:
            blocks.append(blk)
    if typ == 'scenario_standalone':
        blocks.insert(0, {'type': 'case_study', 'content': E.plain_to_rich(struct.get('scenario') or ' ')})
    if typ == 'case_study_group':
        case = struct.get('case') or {}
        paras = [p for p in (case.get('title'), case.get('text')) if p]
        content = []
        for p in paras:
            content.extend(E.plain_to_rich(p))
        blocks.insert(0, {'type': 'case_study', 'content': content or E.plain_to_rich(' ')})
    if blocks:
        learner['content_blocks'] = blocks
    interaction = {}
    if typ == 'ordering':
        interaction['ordering'] = list(struct.get('items') or [])
    if typ == 'matching':
        interaction['matching_pairs'] = [list(p) for p in struct.get('pairs') or []]
    if typ == 'categorization' or (typ == 'drag_drop' and struct.get('type') == 'drag_drop'):
        interaction['drag_slots'] = list(struct.get('slots') or [])
    if typ in ('single_choice_matrix', 'multi_select_matrix'):
        interaction['matrix'] = {
            'rows': [{'id': r['id'], 'text': E.plain_to_rich(r.get('text') or ' ')} for r in (visual or {}).get('rows') or []],
            'columns': [{'id': c['id'], 'text': c.get('text') or ' '} for c in (visual or {}).get('columns') or []],
        }
    if typ == 'multiple_select':
        n = E.choose_n_from_text(item.get('stem') or '')
        if n:
            interaction['choose_n'] = n
    if typ == 'yes_no_matrix':
        rows = []
        for r in (visual or {}).get('rows') or []:
            rows.append({'id': r['id'], 'text': E.plain_to_rich(r.get('text') or ' ')})
        interaction['matrix'] = {
            'rows': rows,
            'columns': [
                {'id': 'yes', 'text': 'Yes'},
                {'id': 'no', 'text': 'No'},
            ],
        }
    if typ in ('inline_dropdown', 'multi_blank_dropdown'):
        content = {'blanks': []}
        texts = (visual or {}).get('text_lines') or []
        prompt = ' '.join(t.get('t') or t.get('text') or '' for t in texts).strip()
        segs = []
        layout_segs = (visual or {}).get('segments') if (visual or {}).get('area') else None
        if not layout_segs and prompt:
            segs.append({'text': prompt + ' '})
        for b in (visual or {}).get('blanks') or []:
            bid = b['id']
            choices = b.get('choices') or []
            options = []
            seen = set()
            for i, ch in enumerate(choices):
                text = ch if isinstance(ch, str) else (ch.get('text') or '')
                oid = '%s_o%s' % (bid, i + 1)
                if oid in seen:
                    continue
                seen.add(oid)
                options.append({'id': oid, 'text': text or ' '})
            if len(options) < 2:
                return learner, interaction, 'drop-down blank %s has fewer than two options' % bid
            content['blanks'].append({'id': bid, 'choices': options, 'label': bid, 'selected': b.get('selected')})
            if not layout_segs:
                segs.append({'blank': bid})
        if layout_segs:
            # reading order from the answer-area layout: text and blanks interleaved
            buf = []
            for sg in layout_segs:
                if 'blank' in sg:
                    if buf:
                        lead = ' ' if segs and 'blank' in segs[-1] else ''
                        segs.append({'text': lead + ' '.join(buf) + ' '})
                        buf = []
                    segs.append({'blank': sg['blank']})
                elif (sg.get('text') or '').strip():
                    buf.append(sg['text'].strip())
            if buf:
                segs.append({'text': ' ' + ' '.join(buf)})
        if not segs:
            segs = [{'blank': b['id']} for b in content['blanks']] or [{'text': ' '}]
        content['prompt_template'] = ''
        cloze = E.cloze_interaction(content, typ)
        cloze.pop('_option_id_map', None)
        # rebuild with unique option ids already set above; use our options directly
        cloze = {'cloze': {'segments': segs, 'blanks': [
            {'id': b['id'], 'label': b.get('label') or b['id'], 'kind': 'dropdown', 'options': b['choices']}
            for b in content['blanks']
        ]}}
        interaction.update(cloze)
        # stash option map for the key
        learner['_dropdown_options'] = {b['id']: b['choices'] for b in content['blanks']}
        learner['_dropdown_selected'] = {b['id']: b.get('selected') for b in content['blanks']}
    if typ == 'text_cloze':
        segs = list(struct.get('segments') or [])
        blanks = list(struct.get('blanks') or [])
        if not segs or not blanks:
            return learner, interaction, 'text cloze segments or blanks were not read exactly'
        if any(b.get('kind') != 'text' for b in blanks):
            return learner, interaction, 'text cloze blanks must be typed blanks'
        interaction['cloze'] = {'segments': segs, 'blanks': blanks}
    if typ in ('hotspot_single', 'hotspot_multi', 'active_screen'):
        regions = E.hotspot_regions(visual or {})
        if regions:
            interaction['hotspot_regions'] = regions
        elif typ != 'active_screen':
            return learner, interaction, 'hotspot regions were not read reliably'
    if typ == 'drag_drop' and struct.get('type') != 'drag_drop':
        pairs = (visual or {}).get('pairs') or (visual or {}).get('matching_pairs') or []
        if pairs:
            interaction['matching_pairs'] = pairs
        else:
            return learner, interaction, 'drag and drop pairs were not read reliably'
    if typ == 'active_screen' and not interaction:
        # active_screen still needs something representable; keep media only
        pass
    if interaction:
        learner['interaction'] = {k: v for k, v in interaction.items() if not k.startswith('_')}
    return learner, interaction, None


def build_answer_key(typ, item, visual, learner):
    raw = item.get('answer_raw') or ''
    opts = item.get('options') or {}
    keys = option_keys(opts)
    struct = item.get('_structure') or {}
    if typ in ('ordering', 'matching', 'categorization') or (typ == 'drag_drop' and struct.get('type') == 'drag_drop'):
        key = struct.get('key')
        if key in (None, [], {}):
            return empty_key(typ), False
        return (list(key) if isinstance(key, list) else dict(key)), True
    if typ == 'single_choice_matrix':
        key = dict((visual or {}).get('key') or {})
        rows = [r['id'] for r in (visual or {}).get('rows') or []]
        if not key or set(key) != set(rows):
            return key or {}, False
        return key, True
    if typ == 'multi_select_matrix':
        key = dict((visual or {}).get('key') or {})
        rows = [r['id'] for r in (visual or {}).get('rows') or []]
        cols = {c['id'] for c in (visual or {}).get('columns') or []}
        out = {}
        for rid in rows:
            val = key.get(rid)
            if isinstance(val, str):
                val = [val]
            if not isinstance(val, (list, tuple)) or not val:
                return key or {}, False
            vals = [str(v) for v in val]
            if any(v not in cols for v in vals):
                return key or {}, False
            # unique, keep first-seen order
            seen = set()
            uniq = []
            for v in vals:
                if v not in seen:
                    seen.add(v)
                    uniq.append(v)
            out[rid] = uniq
        if set(out) != set(rows) or not out:
            return out, False
        return out, True
    if typ in ('text_cloze', 'short_text', 'numeric') and struct.get('type') == typ:
        key = struct.get('key')
        if typ == 'text_cloze':
            blanks = [b['id'] for b in struct.get('blanks') or []]
            if not isinstance(key, dict) or set(key) != set(blanks) or any(not str(v).strip() for v in key.values()):
                return key or {}, False
            return dict(key), True
        if typ == 'short_text':
            acc = (key or {}).get('accepted') if isinstance(key, dict) else None
            if not acc or not all(isinstance(a, str) and a.strip() for a in acc):
                return key or {}, False
            return dict(key), True
        if typ == 'numeric':
            if not isinstance(key, dict) or not (('value' in key) or ('range' in key)):
                return key or {}, False
            return dict(key), True
    if typ in ('single_choice', 'true_false', 'image_based_choice', 'scenario_standalone', 'case_study_group'):
        idx = letter_indexes(raw, len(keys))
        if not idx:
            return empty_key(typ), False
        return [idx[0]], True
    if typ == 'multiple_select':
        idx = letter_indexes(raw, len(keys))
        if not idx:
            return empty_key(typ), False
        return idx, True
    if typ == 'yes_no_matrix':
        key = dict((visual or {}).get('key') or {})
        rows = [r['id'] for r in (visual or {}).get('rows') or []]
        if not key or set(key) != set(rows):
            return key or {}, False
        return key, True
    if typ in ('inline_dropdown', 'multi_blank_dropdown'):
        selected = learner.get('_dropdown_selected') or {}
        options = learner.get('_dropdown_options') or {}
        key = {}
        complete = True
        for bid, sel in selected.items():
            opts_b = options.get(bid) or []
            match = None
            for o in opts_b:
                if o['text'] == sel or o['id'] == sel:
                    match = o['id']
                    break
            if match is None:
                complete = False
            else:
                key[bid] = match
        blanks = [b['id'] for b in ((learner.get('interaction') or {}).get('cloze') or {}).get('blanks') or []]
        if set(key) != set(blanks) or not key:
            complete = False
        return key, complete
    if typ == 'hotspot_single':
        key = (visual or {}).get('key')
        if isinstance(key, list) and key:
            return key[0], True
        if isinstance(key, str) and key:
            return key, True
        return {}, False
    if typ == 'hotspot_multi':
        key = (visual or {}).get('key')
        if isinstance(key, list) and key:
            return key, True
        return [], False
    if typ == 'drag_drop':
        key = (visual or {}).get('key')
        if isinstance(key, dict) and key:
            return key, True
        return {}, False
    if typ == 'active_screen':
        key = (visual or {}).get('key')
        if key:
            return key, True
        return {}, False
    return empty_key(typ), False


def strip_private(learner):
    learner = dict(learner)
    learner.pop('_dropdown_options', None)
    learner.pop('_dropdown_selected', None)
    if 'interaction' in learner:
        inter = {k: v for k, v in learner['interaction'].items() if not k.startswith('_')}
        if inter:
            learner['interaction'] = inter
        else:
            learner.pop('interaction', None)
    return learner


STRUCT_PREFIXES = {
    'matching': [r'^\d{1,2}[.)]\s+'],
    'categorization': [r'^\d{1,2}[.)]\s+'],
    'drag_drop': [r'^\d{1,2}[.)]\s+'],
    'scenario': [r'^Scenario\s*:\s*', r'^Question\s*:\s*'],
    'case_study': [r'^Case\s+Study(?:\s+\d+)?\s*[:.-]?\s*', r'^Question\s*:\s*'],
}


def with_structure(item):
    """Attach a text structure (text_structures.py) to a split item, or a hold reason."""
    item = dict(item)
    for k in ('_structure', '_structure_hold', '_source_prefixes', '_extra_source'):
        item.pop(k, None)
    if item.get('_case_conflict'):
        item['_structure_hold'] = 'case study: ' + item['_case_conflict']
        return item
    st, why, strong = TS.detect(item)
    if st:
        item['_structure'] = st
        item['_source_prefixes'] = STRUCT_PREFIXES.get(st['type'], [])
        if st['type'] == 'case_study' and not item.get('_case_own_text'):
            case = st.get('case') or {}
            item['_extra_source'] = case.get('text') or ''
    elif strong and why:
        item['_structure_hold'] = why
    return item


def site_question_key(exam_code, key):
    """Exam-scoped question key for the site file: <exam code>-<pdf key>."""
    prefix = re.sub(r'[^A-Za-z0-9._-]+', '-', str(exam_code or '').strip()).strip('-') or 'exam'
    key = str(key)
    return key if key.startswith(prefix + '-') else '%s-%s' % (prefix, key)


BLANK_MARK = '____'


def site_inline_dropdown(q):
    """Site shape for a one-blank inline_dropdown.

    The site renders inline_dropdown with its single-select dropdown component
    (learner.choices, response {value: index}) and grades it as one value, so a
    cloze interaction shows an empty select. The sentence goes into the stem
    with a blank mark, the blank's options become the choices and the key is
    the chosen option index.
    """
    if q.get('type') != 'inline_dropdown':
        return q
    learner = dict(q.get('learner') or {})
    inter = dict(learner.get('interaction') or {})
    cz = inter.get('cloze') or {}
    blanks = cz.get('blanks') or []
    key = (q.get('answer') or {}).get('answer_key')
    if len(blanks) != 1 or not isinstance(key, dict) or len(key) != 1:
        return q
    blank = blanks[0]
    ids = [o['id'] for o in blank.get('options') or []]
    want = key.get(blank['id'])
    if want not in ids:
        return q
    sentence = ''.join(s.get('text') if 'blank' not in s else BLANK_MARK for s in cz.get('segments') or [])
    sentence = re.sub(r'\s+', ' ', sentence).strip()
    stem = list(learner.get('stem') or [])
    if sentence:
        stem.append({'type': 'paragraph', 'content': [{'text': sentence}]})
    learner['stem'] = stem
    learner['choices'] = [[{'type': 'paragraph', 'content': [{'text': o.get('text') or ' '}]}]
                          for o in blank.get('options') or []]
    inter.pop('cloze', None)
    if inter:
        learner['interaction'] = inter
    else:
        learner.pop('interaction', None)
    answer = dict(q['answer'], answer_key=[ids.index(want)])
    return dict(q, learner=learner, answer=answer)


def _only_reading_reasons(hold):
    """True when every hold reason is about reading words (OCR quality or word
    coverage), never about the type, the layout or the answer key."""
    reason = str((hold or {}).get('reason') or '')
    ok = ('missing words', 'extra words', 'ocr words below', 'ocr overall confidence',
          'ocr passes disagree', 'ocr minimum word', 'ocr word confidence')
    bad = ('answer key', 'type rule', 'no type', 'pixel', 'key ', 'matrix', 'cloze', 'blank')
    low = reason.lower()
    if not low or any(b in low.split('ocr words below')[0] for b in bad):
        return False
    return low.startswith(ok)


def export_one(item, visual, ocr_item, exam_code, domain, min_conf, fid_cfg=None, deny=None):
    result = qtypes.classify_detailed(item, visual, ocr=ocr_item, min_confidence=min_conf)
    if item.get('_structure_hold'):
        # The text clearly has an ordering, matching, categorization, drag and
        # drop, scenario or case-study layout that could not be read exactly.
        result = dict(result, type=None, held=True, reason=item['_structure_hold'],
                      matched_rules=[], rule_id=None)
    hold = {
        'question_key': item.get('question_key'),
        'reason': result['reason'],
        'ocr_confidence': (ocr_item or {}).get('confidence'),
        'ocr_min_confidence': (ocr_item or {}).get('min_confidence'),
        'rule_id': result.get('rule_id'),
        'markers': result.get('markers') or [],
        'suggested_type': result.get('type'),
        'matched_rules': result.get('matched_rules') or [],
    }
    q = None
    if not (result['held'] or not result['type']):
        typ = result['type']
        learner, interaction, err = build_learner(typ, item, visual, ocr_item, exam_code)
        if err:
            hold['reason'] = err
        else:
            key, complete = build_answer_key(typ, item, visual, learner)
            learner = strip_private(learner)
            has_owner_key = bool((item.get('answer_raw') or '').strip()) or complete
            visual_types = ('yes_no_matrix', 'single_choice_matrix', 'multi_select_matrix', 'inline_dropdown',
                            'multi_blank_dropdown', 'hotspot_single', 'hotspot_multi', 'drag_drop', 'ordering',
                            'matching', 'categorization', 'text_cloze', 'short_text', 'numeric')
            if typ in visual_types:
                has_owner_key = complete
            if typ in ('yes_no_matrix', 'single_choice_matrix', 'multi_select_matrix', 'inline_dropdown', 'multi_blank_dropdown') and not complete:
                hold['reason'] = 'answer marks in the image were not reliable enough to set a key'
            elif typ in ('text_cloze', 'short_text', 'numeric') and not complete:
                hold['reason'] = 'the %s answer could not be read exactly from the PDF' % typ
            else:
                status = 'owner_key' if has_owner_key else 'answer_not_found'
                if not has_owner_key:
                    key = empty_key(typ)
                answer = {
                    'answer_key': key,
                    'status': status,
                }
                if status == 'answer_not_found':
                    answer['scoring_excluded'] = True
                    answer['reviewer_needed'] = True
                else:
                    answer['scoring_excluded'] = False
                    answer['reviewer_needed'] = False
                q = {
                    'question_key': item['question_key'],
                    'version': 1,
                    'type': typ,
                    'domain': domain,
                    'learner': learner,
                    'answer': answer,
                }
                if typ and not type_is_publishable(typ):
                    q['tags'] = [STAGING_TAG]

    gate = None
    if fid_cfg and fid_cfg.get('enabled', True):
        gate = fidelity.evaluate(item, q, result, ocr_item, visual, fid_cfg, deny=deny)
        hold['fidelity'] = gate
        if not gate['ok']:
            hold['reason'] = gate['reason'] or hold['reason']
            if gate.get('rule_id') == 'answer_count_mismatch' or str(hold.get('reason') or '').startswith('answer_count_mismatch'):
                hold['rule_id'] = 'answer_count_mismatch'
            if item.get('_structure_hold'):
                hold['reason'] = item['_structure_hold'] + '; ' + hold['reason']
                gate['reason'] = hold['reason']
            # Keep the built question so a later owner-correction path can
            # export it after type and schema checks. The caller still treats
            # a non-None hold as held unless it chooses otherwise.
            return q, hold, result, gate
        return q, None, result, gate

    if q is None:
        return None, hold, result, None
    return q, None, result, None


def technical_question_record(item, typ, result, ocr_item, answer, held):
    rec = {
        'question_key': item.get('question_key'),
        'stem': item.get('stem') or '',
        'options': item.get('options') or {},
        'answer_raw': item.get('answer_raw') or '',
        'question_type': typ or 'cannot_convert',
        'type_reason': result.get('reason'),
        'type_rule_id': result.get('rule_id'),
        'ocr_confidence': (ocr_item or {}).get('confidence'),
        'ocr_min_confidence': (ocr_item or {}).get('min_confidence'),
        'held': bool(held),
        'pages': item.get('pages') or [],
        'question_images': item.get('question_images') or [],
        'answer_images': item.get('answer_images') or [],
    }
    if answer:
        rec['answer_key'] = answer.get('answer_key')
        rec['answer_key_status'] = answer.get('status')
        rec['scoring_excluded'] = answer.get('scoring_excluded', False)
        rec['reviewer_needed'] = answer.get('reviewer_needed', False)
    return rec



def schema_errors_for_question(question, exam_code='EXAM'):
    """Return schema or importer-rule errors for one site v2 question."""
    try:
        import validate_question_v2 as V2
        schema = V2.load_schema()
        registry = V2.load_registry()
        allow = V2.load_allowlist()
        exam = {
            'vendor': 'Vendor',
            'certification': exam_code,
            'exam_code': exam_code,
            'name': exam_code,
            'question_count': 1,
        }
        doc = E.wrap_exam(exam, [question])
        return V2.validate_doc(doc, schema, registry, allow)
    except Exception as exc:
        return [str(exc)]


def main(argv=None):
    ap = argparse.ArgumentParser(description='Build a site v2 exam file from a PDF extract (no AI).')
    ap.add_argument('--exam', required=True)
    ap.add_argument('--out-dir', required=True, help='Exam output folder (out/CODE).')
    ap.add_argument('--catalog', help='catalog.csv (defaults to workspace catalog.csv).')
    ap.add_argument('--root', help='Workspace root.')
    ap.add_argument('--corrections', help='Path to owner-corrections.json')
    ap.add_argument('--ai-reads', help='Path to ai-reads.json')
    ap.add_argument('--ignore-committed-ai-reads', action='store_true',
                    help='Do not load review/ai-reads.json; call the live provider instead.')
    args = ap.parse_args(argv)
    if args.root:
        paths.set_root(args.root)
    out = args.out_dir
    exam = args.exam
    split = _load_json(os.path.join(out, 'extracted', 'split.json'))
    if not isinstance(split, dict) or not split:
        print('build_technical_export: missing or empty extracted/split.json', file=sys.stderr)
        return 2
    visual = _load_json(os.path.join(out, 'extracted', 'visual_draft.json'), {}) or {}
    ocr = _load_json(os.path.join(out, 'extracted', 'ocr.json'), {}) or {}
    ocr_items = ocr.get('items') or {}
    catalog = args.catalog or os.path.join(paths.root(), 'catalog.csv')
    row = catalog_row(catalog, exam)
    rules = qtypes.load_rules()
    domain = (rules.get('default_domain') or DEFAULT_DOMAIN)
    min_conf = (V.load_ocr_config() or {}).get('hold_below_confidence')
    try:
        min_conf = float(min_conf) if min_conf is not None else None
    except (TypeError, ValueError):
        min_conf = 40.0
    try:
        fid_cfg = fidelity.load_fidelity_config()
    except FileNotFoundError:
        fid_cfg = None
    deny = fidelity.make_deny(fid_cfg) if fid_cfg else None

    corrections = OC.load_corrections(args.root, exam, args.corrections)
    ocr_cfg = V.load_ocr_config() or {}
    vision_cfg = AI.vision_config(ocr_cfg)
    use_committed = bool(vision_cfg.get('use_committed_reads', True))
    if getattr(args, 'ignore_committed_ai_reads', False):
        use_committed = False
    if use_committed:
        ai_reads = AI.load_reads(args.root, exam, getattr(args, 'ai_reads', None), out_dir=out)
    else:
        ai_reads = {}
    retry_cfg = ocr_retry.retry_config(ocr_cfg)
    pdf = O.find_pdf(out)
    retry_logs = []
    owner_records = []
    ai_records = []
    ai_by_key = {}
    import ai_vision_groq as G
    ai_budget = G.CallBudget(vision_cfg.get('max_calls_per_run') or 50)
    ai_pace = G.TokenPace(
        budget_per_minute=vision_cfg.get('input_tokens_per_minute') or 6000,
        max_wait_seconds=vision_cfg.get('max_rate_limit_wait_seconds') or 65,
    )

    questions = []
    held = []
    bank_qs = []
    by_type = {}
    fid_rows = []
    structure_notes = TS.attach_case_studies(split)
    for key in list(split):
        split[key] = with_structure(split[key])
    for key in sorted(split, key=lambda k: (split[k].get('source_number') or 0, k)):
        item = split[key]
        vis = visual.get(key)
        ocr_item = ocr_items.get(key) or {}
        ocr_original = ocr_item
        correction = corrections.get(key)
        owner_applied = False
        if correction:
            item = OC.apply_correction(item, correction)
            split[key] = item
            owner_applied = True
        q, hold, result, gate = export_one(item, vis, ocr_item, exam, domain, min_conf, fid_cfg=fid_cfg, deny=deny)
        alt_sets = (ocr_item or {}).get('answer_area_ocr_sets') or (
            [ocr_item['answer_area_ocr']] if (ocr_item or {}).get('answer_area_ocr') else [])
        vis_alt = (vis or {}).get('alt_read')
        vis_def = vis if (vis or {}).get('area') else None
        for n_set, area_alt in enumerate(alt_sets):
            if not hold:
                break
            # set 1 is read with the 4x area pass layout; later sets with the default layout
            vis_try = (vis_alt or vis_def) if n_set == 0 else (vis_def or vis_alt)
            if vis and not vis_try:
                break
            if not (_only_reading_reasons(hold) or (vis_alt and not (vis or {}).get('area'))):
                break
            # A second, sharper read of a layout-read answer area or an exhibit
            # (fidelity.answer_area_passes and answer_area_extra_pass_sets).
            alt_item = dict(ocr_original)
            alt_item.update({k: area_alt.get(k) for k in ('images', 'confidence', 'min_confidence', 'agree')})
            alt_item.pop('answer_area_ocr', None)
            alt_item.pop('answer_area_ocr_sets', None)
            alt_item['answer_area_read'] = area_alt.get('passes')
            # Words the default read saw with confidence must still be in the export,
            # so a sharper read that skips a line cannot hide it.
            alt_item['coverage_images'] = list((ocr_original or {}).get('images') or [])
            q2, hold2, result2, gate2 = export_one(item, vis_try or vis, alt_item, exam, domain, min_conf, fid_cfg=fid_cfg, deny=deny)
            if hold2 is None and q2 is not None:
                q, hold, result, gate = q2, hold2, result2, gate2
                ocr_item = alt_item
                ocr_items[key] = alt_item
                vis = vis_try or vis
        if owner_applied:
            rec = OC.build_record(item, correction, out)
            if q is not None and (hold is None or OC.only_ocr_or_coverage_reasons(hold, gate)):
                marked = OC.mark_question(q, rec)
                errs = schema_errors_for_question(marked, exam)
                if errs:
                    owner_records.append(dict(rec, owner_checked=False,
                                              rejected_reason='; '.join(errs)))
                    if not hold:
                        hold = {'question_key': key, 'reason': '; '.join(errs)}
                    else:
                        hold = dict(hold, reason=(hold.get('reason') or '') + '; schema: ' + '; '.join(errs))
                else:
                    q = marked
                    hold = None
                    owner_records.append(rec)
            else:
                owner_records.append(dict(rec, owner_checked=False,
                                          rejected_reason=(hold or {}).get('reason') or 'type or schema failed'))
        elif hold and ocr_retry.is_ocr_hold(hold, gate):
            if retry_cfg.get('enabled', True):
                new_ocr, retry_log = ocr_retry.retry_item(item, ocr_item, out, pdf, ocr_cfg)
                q2, hold2, result2, gate2 = export_one(item, vis, new_ocr, exam, domain, min_conf, fid_cfg=fid_cfg, deny=deny)
                if hold2 is None and q2 is not None:
                    retry_log['outcome'] = 'recovered'
                    retry_log['gate_ok'] = True
                    q, hold, result, gate = q2, hold2, result2, gate2
                    ocr_item = new_ocr
                    ocr_items[key] = new_ocr
                else:
                    retry_log['outcome'] = 'still_held'
                    retry_log['gate_ok'] = False
                    retry_log['after_reason'] = (hold2 or {}).get('reason') or ((gate2 or {}).get('reason') or '')
                    if gate2:
                        gate = gate2
                        hold = hold2 or hold
                        result = result2 or result
                    if new_ocr is not None:
                        ocr_item = new_ocr
                        ocr_items[key] = new_ocr
                retry_logs.append(retry_log)
            region_cfg = (retry_cfg.get('page_region') or {})
            if hold and ocr_retry.is_ocr_hold(hold, gate) and region_cfg.get('enabled', True):
                new_ocr, region_log = ocr_retry.retry_page_region(item, ocr_item, out, pdf, ocr_cfg)
                q2, hold2, result2, gate2 = export_one(item, vis, new_ocr, exam, domain, min_conf, fid_cfg=fid_cfg, deny=deny)
                if hold2 is None and q2 is not None:
                    region_log['outcome'] = 'recovered'
                    region_log['gate_ok'] = True
                    q, hold, result, gate = q2, hold2, result2, gate2
                    ocr_item = new_ocr
                    ocr_items[key] = new_ocr
                else:
                    region_log['outcome'] = 'still_held'
                    region_log['gate_ok'] = False
                    region_log['after_reason'] = (hold2 or {}).get('reason') or ((gate2 or {}).get('reason') or '')
                    if gate2:
                        gate = gate2
                        hold = hold2 or hold
                        result = result2 or result
                    if new_ocr is not None:
                        ocr_item = new_ocr
                        ocr_items[key] = new_ocr
                retry_logs.append(region_log)
            if hold and ocr_retry.is_ocr_hold(hold, gate):
                read = ai_reads.get(key)
                if not read:
                    hook = AI.run_provider(
                        item, (ocr_item or {}).get('images') or [], ocr_cfg,
                        out_dir=out, budget=ai_budget, pace=ai_pace)
                    if isinstance(hook, dict):
                        hook = dict(hook)
                        hook.setdefault('question_key', key)
                        if AI.is_complete_read(hook):
                            read = hook
                        else:
                            # Provider ran but produced no usable text. Keep a report row.
                            rec = AI.build_record(item, hook, {'ok': False, 'reason': hook.get('skip_reason') or 'no transcription'})
                            rec['accepted'] = False
                            ai_records.append(rec)
                            ai_by_key[key] = dict(hook, verdict={'ok': False, 'reason': rec['reason']})
                if read:
                    verdict = AI.accept_ai_text(
                        read.get('transcribed_text') or read.get('text') or '',
                        ocr_original, item, fid_cfg=fid_cfg, deny=deny,
                        min_conf=float((AI.vision_config(ocr_cfg) or {}).get('accept_ocr_word_confidence') or 90),
                    )
                    rec = AI.build_record(item, read, verdict)
                    ai_by_key[key] = dict(read, verdict=verdict)
                    if verdict.get('ok') and q is not None:
                        schema_q = AI.mark_reviewer_needed(q)
                        errs = schema_errors_for_question(schema_q, exam)
                        # Type and key already produced q; schema must still pass.
                        type_ok = bool(result.get('type')) and not result.get('held')
                        if errs or not type_ok:
                            rec['accepted'] = False
                            rec['reason'] = rec.get('reason') or ''
                            extra = ('; '.join(errs) if errs else 'type or key rules failed')
                            rec['reason'] = (rec['reason'] + '; ' + extra).strip('; ')
                            ai_records.append(rec)
                        else:
                            q = schema_q
                            hold = None
                            rec['accepted'] = True
                            rec['reason'] = ''
                            ai_records.append(rec)
                    else:
                        if q is None and verdict.get('ok'):
                            rec['accepted'] = False
                            rec['reason'] = (rec.get('reason') or '') + '; type or key rules failed'
                            rec['reason'] = rec['reason'].strip('; ')
                        ai_records.append(rec)
        fid_row = {
            'question_key': key,
            'status': 'exported' if q and not hold else 'held',
            'coverage_percent': None if not gate else gate.get('coverage_percent'),
            'ocr_min_word_confidence': None if not gate else gate.get('ocr_min_word_confidence'),
            'type_rule': None if not gate else gate.get('type_rule'),
            'key_source': None if not gate else gate.get('key_source'),
            'reason': '' if not gate else (gate.get('reason') or ''),
            'type': (q or {}).get('type') or result.get('type'),
        }
        if gate:
            fid_row.update({k: gate.get(k) for k in (
                'missing_words', 'extra_words', 'ocr_overall_confidence',
                'ocr_agree', 'type_rules')})
        if owner_applied and q and not hold:
            fid_row['owner_checked'] = True
        if key in ai_by_key:
            fid_row['ai_vision'] = True
            fid_row['ai_vision_accepted'] = bool(q and not hold and any(
                r.get('accepted') and r.get('question_key')==key for r in ai_records))
        if hold:
            if not fid_row['reason']:
                fid_row['reason'] = hold.get('reason') or ''
            if not fid_row['type_rule']:
                fid_row['type_rule'] = hold.get('rule_id')
            held.append(hold)
            bank_qs.append(technical_question_record(item, result.get('type'), result, ocr_item, None, True))
            fid_rows.append(fid_row)
            continue
        questions.append(q)
        by_type[q['type']] = by_type.get(q['type'], 0) + 1
        bank_qs.append(technical_question_record(item, q['type'], result, ocr_item, q['answer'], False))
        fid_rows.append(fid_row)

    exam_sec = exam_header(row, exam, len(questions))
    # The site keeps question_key unique across every exam, so the site file
    # carries an exam-scoped key (EXAMCODE-q001). Reports keep the PDF key.
    # inline_dropdown uses the site's single-select dropdown component.
    doc = E.wrap_exam(exam_sec, [dict(site_inline_dropdown(q), question_key=site_question_key(exam_sec.get('exam_code') or exam, q['question_key']))
                                 for q in questions])
    os.makedirs(os.path.join(out, 'export'), exist_ok=True)
    dest = os.path.join(out, f'{exam}.site-format.v2.json')
    with open(dest, 'w', encoding='utf-8') as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write('\n')
    cannot_path = os.path.join(out, 'export', 'cannot-convert.json')
    with open(cannot_path, 'w', encoding='utf-8') as fh:
        json.dump(held, fh, indent=2, ensure_ascii=False)
        fh.write('\n')
    report = {
        'exam': exam,
        'detected': len(questions),
        'held': len(held),
        'total': len(split),
        'by_type': by_type,
        'fidelity_items': fid_rows,
        'site_file': dest,
        'tesseract': ocr.get('tesseract') or '',
        'tesseract_note': ocr.get('tesseract_note'),
        'items': [
            {
                'question_key': r['question_key'],
                'type': r['question_type'],
                'held': r['held'],
                'reason': r.get('type_reason'),
                'ocr_confidence': r.get('ocr_confidence'),
                'ocr_min_confidence': r.get('ocr_min_confidence'),
                'answer_key_status': r.get('answer_key_status'),
            }
            for r in bank_qs
        ],
    }
    with open(os.path.join(out, 'export', 'technical_report.json'), 'w', encoding='utf-8') as fh:
        json.dump(report, fh, indent=2, ensure_ascii=False)
        fh.write('\n')
    bank = {
        'exam_key': exam,
        'exam_code': exam_sec['exam_code'],
        'questions': bank_qs,
        'cannot_convert': held,
        'counts': {'detected': len(questions), 'held': len(held), 'total': len(split)},
        'scoring_excluded_question_keys': [r['question_key'] for r in bank_qs if r.get('scoring_excluded')],
    }
    with open(os.path.join(out, 'questions.json'), 'w', encoding='utf-8') as fh:
        json.dump(bank, fh, indent=2, ensure_ascii=False)
        fh.write('\n')
    write_staging_report(out, exam, questions)
    if fid_cfg and fid_cfg.get('enabled', True):
        fidelity.write_reports(out, exam, fid_rows)
    if retry_logs:
        ocr_retry.write_retry_log(out, retry_logs, exam=exam)
    review_sheet.write_review_sheet(out, exam, split, held, ocr_items, ai_by_key=ai_by_key)
    if owner_records:
        OC.write_records(out, exam, owner_records)
    if ai_records:
        AI.write_report(out, exam, ai_records, groq_calls=ai_budget.used)
    print('technical export: %s detected=%s held=%s types=%s file=%s' % (
        exam, len(questions), len(held), by_type, dest))
    return 0


if __name__ == '__main__':
    sys.exit(main())
