#!/usr/bin/env python3
"""Draft structure + key for visual items from images. Scripted (Tesseract + marker boxes). Usage: analyze_visual.py <out_dir>"""
import json, re, sys, os
sys.path.insert(0, os.path.dirname(__file__)); import vision_util as V
import answer_area as A

def kind_of(stem):
    s = stem.lower()
    if 'select yes if the statement is true' in s: return 'yes_no'
    if 'completes the sentence' in s or 'drop-down' in s or 'answer area' in s: return 'dropdown'
    return 'unknown'

def groups(lines):
    gs = []
    for l in sorted(lines, key=lambda l: l['y']):
        lh = l['y1'] - l['y']
        if gs and l['y'] - gs[-1][-1]['y1'] < 0.6 * lh: gs[-1].append(l)
        else: gs.append([l])
    return gs


def _collect_method_marks(media, images, cfg):
    """Marks grouped by pixel method: marker_box, highlight, checked_box."""
    methods = {'marker_box': [], 'highlight': [], 'checked_box': []}
    for a in images or []:
        ap = os.path.join(media, a)
        if not os.path.isfile(ap):
            continue
        boxes = V.marker_boxes(ap)
        if isinstance(boxes, tuple):
            boxes = boxes[0]
        for b in boxes or []:
            rec = dict(b); rec['img'] = a
            methods['marker_box'].append(rec)
        for h in V.highlight_marks(ap, cfg):
            rec = dict(h); rec['img'] = a
            methods['highlight'].append(rec)
        for c in V.checked_boxes(ap, cfg):
            rec = dict(c); rec['img'] = a
            methods['checked_box'].append(rec)
    return methods


def key_yes_no(L, boxes):
    yes = [l for l in L if l['text'].strip(' .') == 'Yes']; no = [l for l in L if l['text'].strip(' .') == 'No']
    if not (yes and no):
        return {}, [], 'Yes/No headers not found by OCR'
    yx = (yes[0]['x'] + yes[0]['x1']) / 2; nx = (no[0]['x'] + no[0]['x1']) / 2; hy = yes[0]['y1']
    st = [l for l in L if l['y'] > hy - 0.005 and l['x1'] < yx - 0.02 and l['text'].strip() not in ('Statements', 'Statement')]
    gs = groups(st); rows = [dict(id=f'r{i+1}', text=' '.join(x['text'] for x in g), yc=(g[0]['y'] + g[-1]['y1']) / 2, minconf=min(x['minconf'] for x in g)) for i, g in enumerate(gs)]
    key = {}
    for b in boxes:
        cx, cy = b['x'] + b['w'] / 2, b['y'] + b['h'] / 2
        row = min(rows, key=lambda rr: abs(rr['yc'] - cy)) if rows else None
        if row: key.setdefault(row['id'], []).append('yes' if abs(cx - yx) < abs(cx - nx) else 'no')
    row_out = [dict(id=x['id'], text=x['text'], minconf=int(x['minconf'])) for x in rows]
    final = {rid: v[0] for rid, v in key.items() if len(v) == 1}
    note = None
    if len(final) != len(rows) or any(len(v) != 1 for v in key.values()):
        note = f'key rows {len(final)} of {len(rows)}'
    return final, row_out, note


def key_dropdown(L, boxes):
    blanks = []
    notes = []
    for b in boxes:
        cx, cy = b['x'] + b['w'] / 2, b['y'] + b['h'] / 2
        hit = [l for l in L if l['x'] - .01 <= cx <= l['x1'] + .02 and l['y'] - .03 <= cy <= l['y1'] + .03]
        if not hit:
            notes.append(f'box at {cx:.2f},{cy:.2f} has no text')
            continue
        sel = min(hit, key=lambda l: abs((l['y'] + l['y1']) / 2 - cy))
        col = sorted([l for l in L if abs(l['x'] - sel['x']) < .02], key=lambda l: l['y'])
        i = col.index(sel); lh = sel['y1'] - sel['y']; run = [sel]
        j = i - 1
        while j >= 0 and run[0]['y'] - col[j]['y1'] < 1.6 * lh: run.insert(0, col[j]); j -= 1
        j = i + 1
        while j < len(col) and col[j]['y'] - run[-1]['y1'] < 1.6 * lh: run.append(col[j]); j += 1
        blanks.append(dict(sel=sel['text'], choices=[x['text'] for x in run], top=run[0]['y'], x=run[0]['x'], minconf=int(min(x['minconf'] for x in run))))
    blanks.sort(key=lambda b: (round(b['top'], 2), b['x']))
    used = {c for b in blanks for c in b['choices']}
    other = [l for l in L if l['text'] not in used and l['text'] != 'Answer Area']
    blank_out = [dict(id=f'blank{i+1}', choices=b['choices'], selected=b['sel'], minconf=b['minconf']) for i, b in enumerate(blanks)]
    key = {b['id']: b['selected'] for b in blank_out}
    return key, blank_out, other, notes



def _marks_every_cell(key_m, layout):
    """True when a method marked every column in every row (not a real key)."""
    cols = set((layout or {}).get('columns') or [])
    if not key_m or not cols:
        return False
    return all(set(v or []) == cols for v in key_m.values())


def _agreed(key_by_method, want=2):
    """Key shared by methods from at least `want` pixel families, and no method disagrees."""
    present = {n: v for n, v in key_by_method.items() if v}
    groups = {}
    for n, v in present.items():
        groups.setdefault(json.dumps(v, sort_keys=True), []).append(n)
    if len(groups) != 1:
        return None, sorted(present)
    sig, names = next(iter(groups.items()))
    if len({A.METHOD_FAMILY.get(n, n) for n in names}) < want:
        return None, sorted(present)
    return json.loads(sig), sorted(names)


HOTSPOT_RX = re.compile(r'^\s*HOTSPOT\b')
DROPDOWN_WORDS = ('completes the sentence', 'drop-down', 'dropdown')


def _candidate_layouts(d, L, img_path, W, H, stem, acfg):
    """Every answer-area layout that fits. Yes/No keeps its own reader; the others
    are tried together so that exactly one layout must fit."""
    if d['kind'] == 'yes_no':
        layout, why = A.yes_no_layout(L, img_path, W, H, acfg)
        return ([('yes_no', layout)] if layout else []), [why] if why else []
    fits, whys = [], []
    tries = []
    if d['kind'] == 'dropdown':
        tries.append('dropdown')
    if d['kind'] == 'dropdown' or HOTSPOT_RX.search(stem or ''):
        tries.append('matrix')
    for name in tries:
        if name == 'dropdown':
            layout, why = A.dropdown_layout(L, img_path, acfg)
        else:
            layout, why = A.matrix_layout(L, img_path, W, H, acfg)
            if layout and layout.get('yes_no_headers'):
                layout, why = None, 'grid headers are Yes and No but the stem has no Yes/No instruction'
        if layout:
            fits.append((name, layout))
        else:
            whys.append('%s: %s' % (name, why))
    low = (stem or '').lower()
    if not fits and HOTSPOT_RX.search(stem or '') and not any(w in low for w in DROPDOWN_WORDS):
        layout, why = A.hotspot_layout(L, img_path, W, H, acfg)
        if layout:
            fits.append(('hotspot', layout))
        else:
            whys.append('hotspot: %s' % why)
    return fits, whys


def read_answer_area(d, L, img_path, media, aimgs, methods, W, H, cfg, stem=''):
    """Layout-scoped answer-area reading (see answer_area.py)."""
    acfg = A.config(cfg)
    if len(aimgs) != 1:
        d['notes'].append('answer area needs exactly one answer image (found %s)' % len(aimgs))
        return
    apath = os.path.join(media, aimgs[0])
    fits, whys = _candidate_layouts(d, L, img_path, W, H, stem, acfg)
    if not fits:
        d['notes'].append('answer area: ' + '; '.join(w for w in whys if w))
        return
    if len(fits) > 1:
        d['notes'].append('answer area: more than one layout fits (%s); not guessed' % ', '.join(n for n, _ in fits))
        return
    name, layout = fits[0]
    marks = {
        'marker_box': methods.get('marker_box') or [],
        'checked_box': methods.get('checked_box') or [],
        'ring_loop': A.ring_marks(apath),
    }
    diff, info = A.diff_marks(img_path, apath, acfg)
    marks['image_diff'] = diff
    d['answer_diff'] = info
    d['area'] = layout
    detail = {}
    if name in ('yes_no', 'matrix'):
        if name == 'matrix':
            d['kind'] = 'matrix'
            d['columns'] = layout['column_headers']
        d['rows'] = [dict(id=x['id'], text=x['text'], minconf=x['minconf']) for x in layout['rows']]
        for mname, mk in marks.items():
            key_m, det_m = A.grid_key_multi(mk, layout)
            key_s, det_s = A.grid_key(mk, layout)
            # Prefer a single-cell key when that method really has one mark
            # per row. A multi key is used only when it is selective. A method
            # that marks every column in every row (often empty-box contours)
            # does not vote, so it cannot veto methods that already agree.
            if key_s:
                d['key_by_method'][mname] = key_s
                detail[mname] = det_s
            elif key_m and any(len(v) >= 2 for v in key_m.values()) and not _marks_every_cell(key_m, layout):
                d['key_by_method'][mname] = key_m
                detail[mname] = det_m
            else:
                detail[mname] = det_m or det_s
    elif name == 'dropdown':
        d['blanks'] = [dict(id=b['id'], choices=b['choices'], minconf=b['minconf']) for b in layout['blanks']]
        d['segments'] = layout['segments']
        d['text_lines'] = [dict(t=t) for t in layout['prompt_lines']]
        for mname, mk in marks.items():
            key, det = A.dropdown_key(mk, layout)
            detail[mname] = det
            if key:
                d['key_by_method'][mname] = key
    else:
        d['kind'] = 'hotspot'
        d['regions'] = [dict(r) for r in layout['regions']]
        d['text_lines'] = [dict(t=t) for t in layout['other_lines']]
        for mname, mk in marks.items():
            if mname in ('checked_box',):
                continue
            key, det = A.hotspot_key(mk, layout)
            detail[mname] = det
            if key:
                d['key_by_method'][mname] = key
    d['method_detail'] = detail
    agreed, names = _agreed(d['key_by_method'], int(acfg.get('min_agreeing_methods', 2)))
    d['key'] = agreed if agreed else ({} if name != 'hotspot' else [])
    d['key_methods'] = names if agreed else []
    if agreed and isinstance(agreed, dict) and any(isinstance(v, list) and len(v) >= 2 for v in agreed.values()):
        d['multi_cell'] = True
    if name == 'dropdown' and agreed:
        for b in d['blanks']:
            b['selected'] = agreed.get(b['id'])
    # The answer image is a copy of the question image plus marks: its words add nothing.
    agreed_marks = []
    for mname in names if agreed else []:
        agreed_marks.extend(marks.get(mname) or [])
    dup, dinfo = A.is_duplicate_answer_image(img_path, apath, agreed_marks + diff, acfg) if agreed else (False, {})
    d['answer_image_duplicate'] = bool(dup)
    d['answer_duplicate_check'] = dinfo


def area_primary_pass(cfg):
    """First answer-area OCR pass from config/ocr.json (fidelity.answer_area_passes), or None."""
    passes = ((cfg or {}).get('fidelity') or {}).get('answer_area_passes') or []
    return passes[0] if passes else None


def _layout_lines(img_path, kind, cfg):
    """Answer-area layouts read the same OCR pass the fidelity gate checks, so row and
    blank text is built from exactly the words that were scored."""
    spec = area_primary_pass(cfg) if kind in ('yes_no', 'dropdown', 'hotspot_candidate') else None
    if not spec:
        return V.ocr_lines(img_path)
    lines, size, _ = V.ocr_lines_configured(img_path, cfg, psm=spec.get('psm'),
                                            preprocess=spec.get('preprocess'), scale=spec.get('scale'))
    if size == (0, 0):
        return V.ocr_lines(img_path)
    return lines, size


def analyze_item(r, M, cfg, read='default'):
    """One visual item. read='default' uses the default OCR read for the layout;
    read='area' uses the first fidelity.answer_area_passes pass."""
    stem = r.get('stem') or ''
    qimg = r['question_images'][-1]
    d = dict(kind=kind_of(stem), qimg=qimg, exhibits=r['question_images'][:-1], aimg=r.get('answer_images') or [], notes=[])
    img_path = f'{M}/{qimg}'
    if not os.path.isfile(img_path):
        d['notes'].append('question image missing')
        d['ocr'] = []
        return d
    wants_area = d['kind'] in ('yes_no', 'dropdown') or bool(HOTSPOT_RX.search(stem))
    if read == 'area' and wants_area:
        L, (W, H) = _layout_lines(img_path, 'yes_no', cfg)
        d['read'] = 'answer_area_passes'
    else:
        L, (W, H) = V.ocr_lines(img_path)
        d['read'] = 'default'
    d['ocr'] = [dict(t=l['text'], x=round(l['x'], 3), y=round(l['y'], 3), c=int(l['minconf'])) for l in L]
    if L:
        d['ocr_confidence'] = round(sum(float(l['minconf']) for l in L) / len(L), 1)
        d['ocr_min_confidence'] = round(min(float(l['minconf']) for l in L), 1)
    else:
        d['ocr_confidence'] = None
        d['ocr_min_confidence'] = None
    methods = _collect_method_marks(M, r.get('answer_images') or [], cfg)
    boxes = methods['marker_box']
    d['boxes'] = [dict(x=round(b['x'], 4), y=round(b['y'], 4), w=round(b['w'], 4), h=round(b['h'], 4), img=b['img']) for b in boxes]
    if not r.get('answer_images'): d['notes'].append('no answer image in file')
    if len(r.get('answer_images') or []) > 1: d['notes'].append('several answer images; box coordinates mixed, needs review')
    d['key_by_method'] = {}
    aimgs = r.get('answer_images') or []
    if wants_area:
        read_answer_area(d, L, img_path, M, aimgs, methods, W, H, cfg, stem=stem)
    return d


def run(out, split=None):
    if split is None:
        split = json.load(open(f'{out}/extracted/split.json'))
    M = f'{out}/media/src'
    cfg = V.load_ocr_config()
    res = {}
    for k, r in split.items():
        if r.get('options') or not r.get('question_images'): continue
        d = analyze_item(r, M, cfg, 'default')
        if area_primary_pass(cfg) and (d['kind'] in ('yes_no', 'dropdown') or HOTSPOT_RX.search(r.get('stem') or '')):
            # A second, sharper read of the same answer area. The export tries it
            # only when the default read is held for reading reasons.
            alt = analyze_item(r, M, cfg, 'area')
            if alt.get('area'):
                d['alt_read'] = alt
        res[k] = d
    os.makedirs(f'{out}/extracted', exist_ok=True)
    json.dump(res, open(f'{out}/extracted/visual_draft.json', 'w'), indent=1, ensure_ascii=False)
    import collections
    print(collections.Counter(v['kind'] for v in res.values()), sum(1 for v in res.values() if v['notes']), 'with notes')
    return res

def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    if len(argv) < 2:
        print('Usage: analyze_visual.py <out_dir>', file=sys.stderr)
        return 2
    run(argv[1])
    return 0

if __name__ == '__main__':
    sys.exit(main())
