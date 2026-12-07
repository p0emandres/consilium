"""Questions: the agents ask their owner by writing data; the Desk shows one question at a time and writes the answers.

The contract (agents read it with `ask.py rules` and `ask.py schema`):
  agents write   <ws>/_desk/questions/<agent>/<id>.json   (only through _desk/bin/ask.py; schema desk-question/1)
  the Desk writes <ws>/_desk/answers/<agent>.jsonl        (append-only events: answer, later, undo)
                  the question file's status (answered / later / open again after an undo)
                  and, for a question that settles a plan.json decision: a dated line in <plan>/DECISIONS.md (decisions,
                  not facts) and the decision's status in plan.json, added in place without reformatting the file.
Every open plan.json decision that no question file covers is shown as a question too (asked by "the plan"), so the owner
has one queue. A file that fails the schema is listed with its reasons and never guessed at.
"""
import json, os, re, threading, time
from datetime import date, datetime, timedelta
from pathlib import Path

import ask as A
import consilium_config as C
import desk as D

WS = D.ROOT
STATE = C.STATE
UNDO_DIR = STATE / 'question-undo'
UNDO_SECONDS = 600
HELPER_SRC = Path(__file__).resolve().parent / 'ask.py'
_lock = threading.Lock()
_last_owners = {}
PRIO = {'high': 1.5, 'normal': 0.0, 'low': -1.0}


def qroot():
    return WS / '_desk' / 'questions'


def aroot():
    return WS / '_desk' / 'answers'


def install_helper():
    """Keep the agents' copies of ask.py, context.py and plan.py identical to the Desk's own (an edited copy is put
    back), with desk.json beside them: the owner's name and id, so the helpers speak of the right person."""
    setup = (json.dumps(C.helper_setup(), indent=1, ensure_ascii=False) + '\n').encode()
    for srcp in (HELPER_SRC, HELPER_SRC.with_name('context.py'), HELPER_SRC.with_name('plan.py'), 'desk.json'):
        dst = WS / '_desk' / 'bin' / (srcp if isinstance(srcp, str) else srcp.name)
        try:
            src = setup if isinstance(srcp, str) else srcp.read_bytes()
            if not dst.exists() or dst.read_bytes() != src:
                dst.parent.mkdir(parents=True, exist_ok=True)
                tmp = dst.with_suffix('.tmp')
                tmp.write_bytes(src)
                tmp.chmod(0o755)
                tmp.replace(dst)
        except OSError:
            pass


def _urg(d):
    return 0 if d is None else 1.25 if d < 0 else 1 / (1 + d / 7)


def _days(s, today):
    try:
        return (date.fromisoformat(s) - today).days
    except (TypeError, ValueError):
        return None


def _plans():
    out = {}
    for f in sorted(WS.glob('*/plan.json')):
        if f.parent.name in D.SKIP_TOP:
            continue
        try:
            out[f.parent.name] = json.loads(f.read_text())
        except (OSError, ValueError):
            pass
    return out


def events(agent):
    try:
        lines = (aroot() / f'{agent}.jsonl').read_text().splitlines()
    except OSError:
        return []
    out = []
    for l in lines:
        try:
            out.append(json.loads(l))
        except ValueError:
            pass
    return out


def _fold(evs):
    """{id: [effective events]}: an undo takes back the last answer or later."""
    st = {}
    for e in evs:
        h = st.setdefault(e.get('id'), [])
        if e.get('event') == 'undo':
            if h:
                h.pop()
        elif e.get('event') in ('answer', 'later'):
            h.append(e)
    return st


def _labels(P):
    L = {}
    for g in P.get('gates', []):
        L[g['id']] = {'id': g['id'], 'kind': 'gate', 'label': f"Gate {g['id']} · {g.get('short') or g.get('name')}", 'gate': g['id']}
    for m in P.get('milestones', []):
        L[m['id']] = {'id': m['id'], 'kind': 'milestone', 'label': m.get('what', m['id']), 'gate': m.get('gate'), 'due': m.get('due')}
    for d in P.get('decisions', []):
        L[d['id']] = {'id': d['id'], 'kind': 'decision', 'label': d.get('ask', d['id']), 'due': d.get('due'), 'blocks': d.get('blocks', [])}
    for w in P.get('waves', []):
        for s in w.get('streams', []):
            L[s['id']] = {'id': s['id'], 'kind': 'stream', 'label': s.get('name', s['id']), 'gates': s.get('gates', [])}
    for g in P.get('gates', []):
        for s in g.get('steps', []):
            L.setdefault(s['id'], {'id': s['id'], 'kind': 'step', 'label': s.get('what', s['id']), 'gate': g['id']})
    return L


def _score(q, P, today):
    """The plan's own priority, applied to a question: due soonest, holds up the gate you're in, holds up a lot.
    A stream's gates are what it waits on, not what it holds up, so they don't count here."""
    L = _labels(P) if P else {}
    gates = [g['id'] for g in (P or {}).get('gates', [])]
    pos = gates.index(P['position']) if P and P.get('position') in gates else 0
    days = [_days(q.get('due'), today)]
    hit_gates, seen = set(), set()

    def walk(b, depth=0):
        if b in seen or depth > 3:
            return
        seen.add(b)
        x = L.get(b)
        if not x:
            return
        if x['kind'] == 'gate':
            hit_gates.add(b)
        if x.get('gate'):
            hit_gates.add(x['gate'])
        if x.get('due'):
            days.append(_days(x['due'], today))
        for y in x.get('blocks', []) or []:
            walk(y, depth + 1)
    for b in (q.get('blocks') or []) + ([q['decision']] if q.get('decision') else []):
        walk(b)
    ds = [d for d in days if d is not None]
    soon = min(ds) if ds else None
    order = max([1 / (1 + max(0, gates.index(g) - pos)) for g in hit_gates if g in gates] or [0])
    crit = 1 if gates and gates[pos] in hit_gates else 0
    # the plan's terms (how soon, which gate, how much it holds up); for a question the date weighs most
    s = 6 * _urg(soon) + 1.5 * crit + order + 0.3 * len(q.get('blocks') or []) + PRIO.get(q.get('priority', 'normal'), 0)
    why = []
    if crit:
        why.append(f'holds up Gate {gates[pos]}, the one you are in')
    elif hit_gates & set(gates):
        why.append('holds up ' + ', '.join('Gate ' + g for g in sorted(hit_gates & set(gates))))
    if soon is not None:
        why.append(('due ' + ('today' if soon == 0 else 'tomorrow' if soon == 1 else f'in {soon} days')) if soon >= 0 else f'{-soon} days late')
    if q.get('priority') == 'high':
        why.append('marked high priority')
    return round(s, 3), soon, why, [L[b] for b in q.get('blocks') or [] if b in L]


def collect(owners=None, today=None, now=None):
    today, now = today or date.today(), now or time.time()
    global _last_owners
    if owners:
        _last_owners = owners
    owners = owners or _last_owners
    install_helper()
    plans = _plans()
    qs, bad, ids = [], [], {}
    root = qroot()
    for ad in sorted(root.iterdir()) if root.is_dir() else []:
        if not ad.is_dir() or ad.name.startswith('.'):
            continue
        for f in sorted(ad.glob('*.json')):
            rel = str(f.relative_to(WS))
            try:
                q = json.loads(f.read_text())
            except (OSError, ValueError) as e:
                bad.append({'path': rel, 'agent': ad.name, 'id': f.stem, 'errors': [f'not valid JSON: {e}'[:200]]})
                continue
            errs = A.validate(q, agent=ad.name, fid=f.stem)
            if not errs and q['id'] in ids:
                errs = [f'duplicate id: also {ids[q["id"]]}']
            if not errs and q.get('decision') and q.get('plan') not in plans:
                errs = [f'plan "{q.get("plan")}" has no plan.json']
            if errs:
                bad.append({'path': rel, 'agent': ad.name, 'id': q.get('id') if isinstance(q, dict) else f.stem, 'errors': errs})
                continue
            ids[q['id']] = rel
            qs.append({**q, 'path': rel})
    # the same question asked twice (open, same words): the later one is flagged, not shown twice
    seen_txt = {}
    keep = []
    for q in sorted(qs, key=lambda q: q['asked_at']):
        k = re.sub(r'\W+', ' ', q['question']).strip().lower()
        if q.get('status', 'open') != 'withdrawn' and k in seen_txt:
            bad.append({'path': q['path'], 'agent': q['agent'], 'id': q['id'], 'errors': [f'the same question is already asked: {seen_txt[k]}'], 'dup': True})
            continue
        if q.get('status', 'open') != 'withdrawn':
            seen_txt[k] = q['id']
        keep.append(q)
    qs = keep
    # open plan decisions nobody has asked as a question yet: the plan asks them itself
    covered = {(q.get('plan'), q.get('decision')) for q in qs if q.get('decision') and q.get('status') != 'withdrawn'}
    for key, P in plans.items():
        for d in P.get('decisions', []):
            if d.get('status', 'open') != 'open' or (key, d['id']) in covered:
                continue
            why = []
            bl = _labels(P)
            hold = [bl[b]['label'] for b in d.get('blocks', []) if b in bl]
            if hold:
                why.append('Holds up ' + '; '.join(hold[:3]) + '.')
            if d.get('due_why'):
                why.append(f"Due because of {d['due_why']}.")
            qs.append({'schema': A.SCHEMA, 'id': f"{key}-{d['id'].lower()}", 'agent': owners.get(key) or 'default', 'asker': 'plan',
                       'asked_at': datetime.fromtimestamp((WS / key / 'plan.json').stat().st_mtime).astimezone().isoformat(timespec='seconds'),
                       'due': d.get('due'), 'priority': 'normal', 'question': d['ask'], 'why': ' '.join(why) or 'An open decision in the plan.',
                       'blocks': d.get('blocks', []), 'decision': d['id'], 'plan': key, 'kind': 'decision', 'type': 'text', 'options': [],
                       'recommend': d.get('read') or None, 'reason': "The plan's own read." if d.get('read') else 'The plan has no recommendation: only you can say.',
                       'default': None, 'evidence': [d['src']] if d.get('src') else [], 'answer_format': f'The answer is logged in DECISIONS.md and {key}/plan.json, and the plan moves on.',
                       'path': f'{key}/plan.json', 'virtual': True, 'status': 'open'})
    # where each one stands: the answers log is the record; a withdrawal is the agent's
    folded = {}
    for ag in {q['agent'] for q in qs}:
        folded.update({(ag, k): v for k, v in _fold(events(ag)).items()})
    queue, later, answered, withdrawn = [], [], [], []
    for q in qs:
        P = plans.get(q.get('plan')) if q.get('plan') else (next(iter(plans.values())) if len(plans) == 1 else None)
        q['score'], q['soon'], q['pri_why'], q['blocks_l'] = _score(q, P, today)
        q['days'] = _days(q.get('due'), today)
        q['secs'] = A.SECONDS.get(q['type'], 30)
        q['missing'] = [p for p in q.get('evidence') or [] if not (WS / A.norm_path(p)).exists()]
        q.setdefault('asker', q['agent'])
        h = folded.get((q['agent'], q['id'])) or []
        last = h[-1] if h else None
        if q.get('status') == 'withdrawn':
            withdrawn.append(q)
        elif last and last['event'] == 'answer':
            q['status'], q['answer'] = 'answered', last
            answered.append(q)
        elif last and last['event'] == 'later' and (last.get('until_ts') or 0) > now:
            q['status'], q['later'] = 'later', last
            later.append(q)
        else:
            q['status'] = 'open'
            queue.append(q)
    queue.sort(key=lambda q: (-q['score'], q['days'] if q['days'] is not None else 999, q['asked_at']))
    answered.sort(key=lambda q: q['answer'].get('at', ''), reverse=True)
    _context_if_changed()
    return {'queue': queue, 'later': later, 'answered': answered[:60], 'withdrawn': withdrawn[-20:], 'bad': bad,
            'secs': sum(q['secs'] for q in queue), 'at': now}


def covered(w, Q):
    """A Needs-you line this queue already asks: the plan's own decision reminders, or lines a question says it replaces."""
    qs = Q['queue'] + Q['later'] + Q['answered']
    pid = (w.get('plan') or {}).get('id')
    if pid and w.get('group') == 'From the plan' and any(q.get('decision') == pid for q in qs):
        return True
    text = (w.get('title') or '') + ' ' + (w.get('detail') or '')
    for q in qs:
        if q.get('match'):
            try:
                if re.search(q['match'], text, re.I):
                    return True
            except re.error:
                pass
    return False


def as_waiting(q):
    w = {'agent': q['agent'], 'kind': 'question', 'qid': q['id'], 'title': q['question'], 'detail': q['why'], 'group': 'Questions for you',
         'src': q['path'] if not q.get('virtual') else f"_desk/questions/{q['agent']}/{q['id']}", 'at': _ts(q['asked_at']), 'score': q['score']}
    if q.get('due'):
        w['due'] = q['due']
    return w


def _ts(s):
    try:
        return datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError):
        return None


_ctx_sig = [None]


def _context_if_changed():
    """Rebuild _desk/CONTEXT.md when any ledger file changed (questions, answers, DECISIONS.md, plan.json)."""
    sig = []
    for pat in ('_desk/questions/*/*.json', '_desk/answers/*.jsonl', '_desk/answers/.seen/*', '*/DECISIONS.md', '_desk/DECISIONS.md', '*/plan.json'):
        for f in sorted(WS.glob(pat)):
            try:
                st = f.stat()
                sig.append((str(f), st.st_mtime_ns, st.st_size))
            except OSError:
                pass
    sig.append(int(time.time() // 3600))          # the 48-hour unread check moves with the clock
    if sig != _ctx_sig[0]:
        _ctx_sig[0] = sig
        refresh_context()


# ---------------------------------------------------------------- writing (the Desk only)
def _find(qid):
    Q = collect(_last_owners)
    for q in Q['queue'] + Q['later'] + Q['answered']:
        if q['id'] == qid:
            return q, Q
    return None, Q


def _append(agent, ev):
    aroot().mkdir(parents=True, exist_ok=True)
    readme = WS / '_desk' / 'answers' / 'README.md'
    if not readme.exists():
        readme.write_text(f'# Answers from {C.OWNER}\n\nWritten by the Desk app only, one JSON line per event, never rewritten.\n'
                          'Read yours with `python3 /workspace/_desk/bin/ask.py answers`. Rules: `ask.py rules`.\n')
    with open(aroot() / f'{agent}.jsonl', 'a') as f:
        f.write(json.dumps({'schema': A.ANSWER_SCHEMA, **ev}, ensure_ascii=False) + '\n')


def _set_status(q, **kv):
    if q.get('virtual'):
        return
    p = WS / q['path']
    try:
        x = json.loads(p.read_text())
    except (OSError, ValueError):
        return
    for k, v in kv.items():
        if v is None:
            x.pop(k, None)
        else:
            x[k] = v
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(x, indent=1, ensure_ascii=False) + '\n')
    tmp.replace(p)


def label_of(q, v):
    t = q['type']
    if t in ('choice', 'multi'):
        opts = {o['key']: o for o in q.get('options') or []}
        keys = v if isinstance(v, list) else [v]
        return '; '.join(opts[k]['label'] for k in keys if k in opts)
    if t == 'yes_no':
        return 'Yes' if v == 'yes' else 'No'
    if t == 'money':
        s = f'${v:,.2f}'.replace('.00', '')
        return s + (f" {q['unit']}" if q.get('unit') else '')
    if t == 'number':
        return f'{v:g}' + (f" {q['unit']}" if q.get('unit') else '')
    return str(v).strip()


def _obj_span(text, start):
    """[start, end) of the JSON object whose '{' is at start (strings and escapes respected)."""
    depth, i, n, ins = 0, start, len(text), False
    while i < n:
        c = text[i]
        if ins:
            if c == '\\':
                i += 2
                continue
            if c == '"':
                ins = False
        elif c == '"':
            ins = True
        elif c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return start, i + 1
        i += 1
    return None


def _edit_obj(text, section, oid, add, set_status):
    """Add fields to the object {"id": oid ...} inside "section", in place. Returns new text or None."""
    s = text.find(f'"{section}"')
    if s < 0:
        return None
    m = re.compile(r'\{\s*"id"\s*:\s*' + re.escape(json.dumps(oid)) + r'\s*,').search(text, s)
    if not m:
        return None
    span = _obj_span(text, m.start())
    if not span:
        return None
    obj = text[span[0]:span[1]]
    extra = ''.join(f'{json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}, ' for k, v in add.items())
    st = re.search(r'"status"\s*:\s*"[a-z]+"', obj)
    if st:
        obj = obj[:st.start()] + f'"status": {json.dumps(set_status)}, ' + extra.rstrip(', ') + obj[st.end():]
    else:
        obj = obj[:m.end() - span[0]] + f' "status": {json.dumps(set_status)}, ' + extra + obj[m.end() - span[0]:].lstrip()
    return text[:span[0]] + obj + text[span[1]:]


def _plan_update(key, did, status, day, conflict):
    p = WS / key / 'plan.json'
    before = p.read_text()
    old = json.loads(before)
    add = {status: day, 'answered_in': 'Consilium (_desk/answers)'}
    new = _edit_obj(before, 'decisions', did, add, status)
    if new and conflict:
        c2 = _edit_obj(new, 'conflicts', conflict, {'settled': day, 'settled_by': did}, 'settled')
        new = c2 or new
    if not new:
        return None
    try:
        got = json.loads(new)
    except ValueError:
        return None
    for d in old['decisions']:            # the only change allowed: these fields, on this decision and its conflict
        if d['id'] == did:
            d.update({'status': status, **add})
    for c in old.get('conflicts', []):
        if c['id'] == conflict and f'"settled_by": "{did}"' in new:
            c.update({'status': 'settled', 'settled': day, 'settled_by': did})
    if got != old:
        return None
    tmp = p.with_suffix('.json.tmp')
    tmp.write_text(new)
    tmp.replace(p)
    return before, new


def _backup_once(p):
    b = STATE / f'{p.parent.name}-{p.name}.bak-before-questions'
    if p.exists() and not b.exists():
        STATE.mkdir(parents=True, exist_ok=True)
        b.write_bytes(p.read_bytes())


# ---------------------------------------------------------------- the recorder: every answer reaches the record
# Deterministic, no model. One answer can touch: <plan>/DECISIONS.md (or _desk/DECISIONS.md when it belongs to no plan),
# the plan decision it answers (an "answers" entry, and its status once every question on it is answered), and the
# plan's goal ("targets"). Every piece is idempotent: it is only written when it is not there yet.
ALIASES = {str(k): str(v) for k, v in (C.get('plan_aliases') or {}).items()}   # {"project folder": "regex of other words that mean it"}
MON_RX = re.compile(r'\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? (20\d\d)\b')


def kind_of(q):
    return q.get('kind') or 'decision'


def route(q, note=''):
    """The plan an answer belongs to: its own; else the plan its words or its asker clearly name; else None (shared)."""
    plans = _plans()
    if q.get('plan') in plans:
        return q['plan']
    text = ' '.join(str(x) for x in (q.get('question'), q.get('why'), note, ' '.join(q.get('evidence') or [])))
    hits = []
    for key in plans:
        rx = r'\b' + re.escape(key) + r'\b' + ('|' + ALIASES[key] if key in ALIASES else '')
        owner = _last_owners.get(key)
        if re.search(rx, text, re.I) or (owner and (q.get('agent') == owner or re.search(r'\b' + re.escape(owner) + r'\b', text, re.I))):
            hits.append(key)
    return hits[0] if len(hits) == 1 else None


class _Touch:
    """The first 'before' and last 'after' of every file one answer changes: what undo puts back."""
    def __init__(self):
        self.files = {}

    def done(self, rel, before, after, line=None):
        f = self.files.setdefault(rel, {'path': rel, 'before': before})
        f['after'] = after
        if line:
            f['line'] = line

    def list(self):
        return list(self.files.values())


def _write(p, text):
    tmp = p.with_suffix(p.suffix + '.tmp')
    tmp.write_text(text)
    tmp.replace(p)


def _decisions_line(rel, line, day, qid=None):
    """Add a dated line to a DECISIONS.md (created if it is _desk's own). None if a line for this question is there."""
    p = WS / rel
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f'# Decisions log (shared)\n\nAnswers from {C.OWNER} that belong to no single plan: goals and facts for the whole team. '
                     'Written by the Desk from Consilium answers, newest first. Never record a suggestion here.\n\n')
    before = p.read_text()
    if qid and f'`{qid}`' in before:
        return None
    head = f'## {day.day} {day:%b %Y}'
    lines = before.split('\n')
    at = next((i for i, l in enumerate(lines) if l.strip() == head), None)
    if at is not None:
        lines.insert(at + 1, line)
    else:
        first = next((i for i, l in enumerate(lines) if l.startswith('## ')), len(lines))
        if first == len(lines) and lines and lines[-1] == '':
            lines[first - 1:first - 1] = [head, line]
        else:
            lines[first:first] = [head, line, '']
    new = '\n'.join(lines)
    _write(p, new)
    return before, new


def _arr_span(text, start):
    """[start, end) of the JSON array whose '[' is at start."""
    depth, i, n, ins = 0, start, len(text), False
    while i < n:
        c = text[i]
        if ins:
            if c == '\\':
                i += 2
                continue
            if c == '"':
                ins = False
        elif c == '"':
            ins = True
        elif c in '[{':
            depth += 1
        elif c in ']}':
            depth -= 1
            if depth == 0:
                return start, i + 1
        i += 1
    return None


def _top_keys(obj):
    """{key: offset of its value} for the object text obj (depth 1 only)."""
    out, depth, i, n, ins, keystart, last = {}, 0, 0, len(obj), False, None, ''
    while i < n:
        c = obj[i]
        if ins:
            if c == '\\':
                i += 2
                continue
            if c == '"':
                ins = False
                if keystart is not None:
                    m = re.match(r'\s*:\s*', obj[i + 1:i + 40])
                    if m:
                        out[obj[keystart + 1:i]] = i + 1 + m.end()
                keystart = None
                last = '"'
        elif c == '"':
            ins = True
            keystart = i if depth == 1 and last in '{,' else None
        elif c in '[{':
            depth += 1
            last = c
        elif c in ']}':
            depth -= 1
            last = c
        elif not c.isspace():
            last = c
        i += 1
    return out


def _obj_append(obj, key, item):
    """The object text with item added to its list `key` (made if missing). Formatting elsewhere untouched."""
    ks = _top_keys(obj)
    js = json.dumps(item, ensure_ascii=False)
    if key in ks:
        if obj[ks[key]] != '[':
            return None
        a, b = _arr_span(obj, ks[key])
        head = obj[:b - 1].rstrip()
        return head + (js if head.endswith('[') else ', ' + js) + obj[len(head):]
    end = obj.rstrip().rfind('}')
    head = obj[:end].rstrip()
    return head + ('' if head.endswith('{') else ', ') + json.dumps(key) + ': [' + js + ']' + obj[len(head):]


def _obj_rename(obj, old, new):
    ks = _top_keys(obj)
    if old not in ks:
        return None
    m = list(re.finditer(r'"' + re.escape(old) + r'"\s*:', obj[:ks[old]]))[-1]
    return obj[:m.start()] + json.dumps(new) + obj[m.start() + len(json.dumps(old)):]


def _plan_edit(key, find, change, expect, touch):
    """Edit plan.json in place: find(text) -> span of the object; change(obj_text) -> new obj text; expect(parsed) applies
    the same change to the parsed plan. Written only if the result parses to exactly the expected plan."""
    p = WS / key / 'plan.json'
    before = p.read_text()
    span = find(before)
    if not span:
        return False
    obj = change(before[span[0]:span[1]])
    if obj is None:
        return False
    new = before[:span[0]] + obj + before[span[1]:]
    old = json.loads(before)
    expect(old)
    try:
        if json.loads(new) != old:
            return False
    except ValueError:
        return False
    _backup_once(p)
    _write(p, new)
    touch.done(f'{key}/plan.json', touch.files.get(f'{key}/plan.json', {}).get('before', before), new)
    return True


def _find_decision(did):
    def f(text):
        s = text.find('"decisions"')
        if s < 0:
            return None
        m = re.compile(r'\{\s*"id"\s*:\s*' + re.escape(json.dumps(did)) + r'\s*,').search(text, s)
        return _obj_span(text, m.start()) if m else None
    return f


def _find_goal(text):
    m = re.search(r'"goal"\s*:\s*\{', text)
    if not m:
        return None
    # top level only: the key must sit at depth 1 of the file's object
    if _top_keys(text).get('goal') != m.end() - 1:
        return None
    return _obj_span(text, m.end() - 1)


def _decision_of(P, did):
    return next((x for x in P.get('decisions', []) if x.get('id') == did), None)


def record(q, a, Q, touch, today=None):
    """Write one answer to the record. a = the answer event (answer, label, note, at). Returns [where it is recorded].
    Idempotent: what is already there is listed but not written again."""
    qid, label, note = q['id'], a.get('label') or str(a.get('answer')), (a.get('note') or '').strip()
    day = datetime.fromisoformat(a['at']).date() if a.get('at') else (today or date.today())
    kind, key = kind_of(q), route(q, note)
    asker = 'the plan' if q.get('asker') == 'plan' else q['agent'].capitalize()
    opt = next((o for o in q.get('options') or [] if o['key'] == a.get('answer')), {}) if q['type'] == 'choice' else {}
    decides = opt.get('decides', True)
    logged = []
    # 1. the dated line: DECISIONS.md of its plan, or the shared one
    rel = f'{key}/DECISIONS.md' if key else '_desk/DECISIONS.md'
    tail = (f' {note.rstrip(".")}.' if note else '') + f" _({C.OWNER}, answered in Consilium {day.day} {day:%b}; question `{qid}` from {asker})_"
    if kind == 'decision' and decides:
        line = f"- **{q['question'].rstrip('.')}** {label.rstrip('.')}." + tail
    else:
        tag = {'fact': 'Fact', 'goal': 'Goal'}.get(kind, 'Answer') + ('' if decides else ' (settles nothing yet)')
        line = f"- **{tag}:** {q['question'].rstrip()} **{label.rstrip('.')}.**" + tail
    _backup_once(WS / rel)
    r = _decisions_line(rel, line, day, qid)
    if r:
        touch.done(rel, touch.files.get(rel, {}).get('before', r[0]), r[1], line)
    logged.append(f'{rel} ({day.day} {day:%b %Y})')
    src = f"_desk/answers/{q['agent']}.jsonl"
    # 2. the plan decision it answers: an entry under "answers", and its status once every question on it is answered
    if q.get('decision') and key:
        did = q['decision']
        P = json.loads((WS / key / 'plan.json').read_text())
        d = _decision_of(P, did)
        if d is None:
            logged.append(f'{key}/plan.json has no {did}: not recorded there')
        else:
            if not any(isinstance(x, dict) and x.get('q') == qid for x in d.get('answers') or []):
                item = {'q': qid, 'kind': kind, 'question': q['question'], 'a': label, **({'note': note} if note else {}),
                        'on': str(day), 'tag': 'Decided', 'said_by': C.OWNER_ID,
                        'src': src, **({} if decides else {'decides': False})}
                ok = _plan_edit(key, _find_decision(did), lambda o: _obj_append(o, 'answers', item),
                                lambda P: _decision_of(P, did).setdefault('answers', []).append(item), touch)
                logged.append(f'{key}/plan.json {did} answers' if ok else f'{key}/plan.json not changed (could not add to {did} in place)')
            else:
                logged.append(f'{key}/plan.json {did} answers')
            sibs = [x for x in Q['queue'] + Q['later'] + Q['answered'] if x.get('plan') == key and x.get('decision') == did and x['id'] != qid]
            settled = decides and all(x['status'] == 'answered' and (x.get('answer') or {}).get('answer') not in
                                      [o['key'] for o in x.get('options') or [] if o.get('decides') is False] for x in sibs)
            P = json.loads((WS / key / 'plan.json').read_text())
            d = _decision_of(P, did)
            if settled and d and d.get('status', 'open') == 'open':
                st = 'decided' if kind == 'decision' and all(kind_of(x) == 'decision' for x in sibs) else 'answered'
                before = (WS / key / 'plan.json').read_text()
                _backup_once(WS / key / 'plan.json')
                r2 = _plan_update(key, did, st, str(day), d.get('conflict'))
                if r2:
                    touch.done(f'{key}/plan.json', touch.files.get(f'{key}/plan.json', {}).get('before', before), r2[1])
                    logged.append(f'{key}/plan.json {did} {st}')
                else:
                    logged.append(f'{key}/plan.json not changed (could not edit {did} in place)')
            if settled and d and d.get('open_part'):
                ok = _plan_edit(key, _find_decision(did), lambda o: _obj_rename(o, 'open_part', 'open_part_settled'),
                                lambda P: _decision_of(P, did).__setitem__('open_part_settled', _decision_of(P, did).pop('open_part')), touch)
                if ok:
                    logged.append(f'{key}/plan.json {did} open part settled')
    # 3. a goal: the plan's goal gets a target (a shared goal goes on every plan, marked shared)
    if kind == 'goal' and decides:
        m = MON_RX.search(label) or MON_RX.search(note)
        by = a.get('answer') if q['type'] == 'date' else (f'{m.group(1)} {m.group(2)}' if m else None)
        item = {'q': q['question'], 'v': label, **({'note': note} if note else {}), 'by': by, 'tag': 'Decided', 'decided': str(day),
                'answer': qid, 'src': src, **({} if key else {'scope': 'shared'})}
        for k in ([key] if key else list(_plans())):
            P = json.loads((WS / k / 'plan.json').read_text())
            if any(isinstance(t, dict) and t.get('answer') == qid for t in (P.get('goal') or {}).get('targets') or []):
                logged.append(f'{k}/plan.json goal target')
                continue
            ok = _plan_edit(k, _find_goal, lambda o: _obj_append(o, 'targets', item),
                            lambda P: P['goal'].setdefault('targets', []).append(item), touch)
            logged.append(f'{k}/plan.json goal target' if ok else f'{k}/plan.json not changed (could not add the goal target in place)')
    return logged


def refresh_context():
    try:
        import context as CX
        CX.write(str(WS))
    except Exception:      # noqa: BLE001  (the digest must never stop an answer)
        pass


def answer(body):
    qid, note = str(body.get('id') or ''), str(body.get('note') or '').strip()[:1000]
    with _lock:
        q, Q = _find(qid)
        if not q:
            return {'ok': False, 'error': 'no such question'}
        if q['status'] == 'answered':
            return {'ok': False, 'error': 'already answered'}
        v = body.get('answer')
        if q['type'] in ('number', 'money') and isinstance(v, str):
            try:
                v = float(v.replace('$', '').replace(',', ''))
                v = int(v) if v == int(v) else v
            except ValueError:
                pass
        errs = A.value_errors(q, v, 'answer')
        if errs:
            return {'ok': False, 'error': errs[0]}
        now = time.time()
        label, touch = label_of(q, v), _Touch()
        at = datetime.fromtimestamp(now).astimezone().isoformat(timespec='seconds')
        if body.get('log', True):
            logged = record(q, {'answer': v, 'label': label, 'note': note, 'at': at}, Q, touch)
        else:
            logged = [f"_desk/answers/{q['agent']}.jsonl only (the owner chose not to log it)"]
        key = route(q, note)
        ev = {'event': 'answer', 'id': qid, 'agent': q['agent'], 'question': q['question'], 'answer': v, 'label': label,
              'note': note, 'at': at, 'logged': logged, 'kind': kind_of(q),
              **({'decision': q['decision']} if q.get('decision') else {}), **({'plan': key} if key else {})}
        _append(q['agent'], ev)
        _set_status(q, status='answered', answered_at=ev['at'], status_at=None, later_until=None)
        UNDO_DIR.mkdir(parents=True, exist_ok=True)
        (UNDO_DIR / f'{qid}.json').write_text(json.dumps({'id': qid, 'agent': q['agent'], 'at': now, 'files': touch.list()}, ensure_ascii=False))
        refresh_context()
        return {'ok': True, 'label': label, 'logged': logged}


def backfill(dry=False):
    """Record every standing answer that is missing a piece of the record (the recorder above, run over the log).
    Appends one 'recorded' event per answer it completed. Idempotent: a second run finds nothing to do."""
    import context as CX
    with _lock:
        Q = collect(_last_owners)
        byid = {x['id']: x for x in Q['queue'] + Q['later'] + Q['answered']}
        done = []
        for ag in CX.answer_agents(str(WS)):
            for qid, st in CX.fold(CX.events(str(WS), ag)).items():
                a = st.get('answer')
                q = byid.get(qid)
                if not a or not q:
                    continue
                touch = _Touch()
                if dry:
                    done.append({'id': qid, 'agent': ag})
                    continue
                logged = record(q, a, Q, touch)
                wrote = [f['path'] for f in touch.list()]
                if wrote or not st['logged']:
                    _append(ag, {'event': 'recorded', 'id': qid, 'agent': ag, 'for': a.get('at'), 'logged': logged, 'wrote': wrote,
                                 'by': 'ledger backfill', 'at': datetime.now().astimezone().isoformat(timespec='seconds')})
                    done.append({'id': qid, 'agent': ag, 'logged': logged, 'wrote': wrote})
        refresh_context()
        return done


def later(body):
    qid = str(body.get('id') or '')
    with _lock:
        q, _ = _find(qid)
        if not q or q['status'] != 'open':
            return {'ok': False, 'error': 'not open'}
        days = max(0.01, min(30.0, float(body.get('days') or 1)))
        until = time.time() + days * 86400
        at = datetime.now().astimezone()
        _append(q['agent'], {'event': 'later', 'id': qid, 'agent': q['agent'], 'at': at.isoformat(timespec='seconds'),
                             'until': datetime.fromtimestamp(until).astimezone().isoformat(timespec='minutes'), 'until_ts': until})
        _set_status(q, status='later', later_until=datetime.fromtimestamp(until).astimezone().isoformat(timespec='minutes'))
        UNDO_DIR.mkdir(parents=True, exist_ok=True)
        (UNDO_DIR / f'{qid}.json').write_text(json.dumps({'id': qid, 'agent': q['agent'], 'at': time.time(), 'files': []}))
        refresh_context()
        return {'ok': True}


def undo(body):
    qid = str(body.get('id') or '')
    with _lock:
        q, _ = _find(qid)
        if not q or q['status'] not in ('answered', 'later'):
            return {'ok': False, 'error': 'nothing to undo'}
        try:
            u = json.loads((UNDO_DIR / f'{qid}.json').read_text())
        except (OSError, ValueError):
            return {'ok': False, 'error': 'too late to undo here'}
        if time.time() - u['at'] > UNDO_SECONDS:
            return {'ok': False, 'error': 'too late to undo here'}
        notes = []
        for f in reversed(u['files']):
            p = WS / f['path']
            cur = p.read_text()
            if cur == f['after']:
                new = f['before']
            elif f.get('line') and cur.count(f['line'] + '\n') == 1:
                new = cur.replace(f['line'] + '\n', '', 1)
            else:
                notes.append(f"{f['path']} changed since; left as it is")
                continue
            tmp = p.with_suffix(p.suffix + '.tmp')
            tmp.write_text(new)
            tmp.replace(p)
        _append(q['agent'], {'event': 'undo', 'id': qid, 'agent': q['agent'], 'at': datetime.now().astimezone().isoformat(timespec='seconds')})
        _set_status(q, status='open', answered_at=None, later_until=None)
        (UNDO_DIR / f'{qid}.json').unlink(missing_ok=True)
        refresh_context()
        return {'ok': True, 'notes': notes}
