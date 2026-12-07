"""learn.py: the "learn this" helper behind Consilium's highlight icon.

The owner highlights text; the Desk teaches it Socratically (a thinking question, a hint, the answer from first principles,
why it matters to us, a check, the source). Order of truth:
  1. the glossary (_desk/glossary/*.json, desk-term/1, written by agents through ask.py term): exact or alias match,
     instant and identical every time;
  2. the cache (_desk/learn/cache/<hash>.json): hash of (selection, source file, its mtime), so the same highlight gives
     the same answer until the source changes;
  3. a small model through `claude -p` (the Claude Code login of whoever runs the Desk: no API key, no tools,
     never an agent turn; switch it off with {"teacher": {"enabled": false}}), given only the selection, its
     paragraph, the source file around it and the plan slice. The answer is validated; quotes not in the context become
     "Inferred"; numbers not in the context are listed and flagged.
History of what the owner explored: state/learn-history.jsonl (theirs, not the agents').
"""
import hashlib, json, os, re, shutil, subprocess, threading, time
from datetime import datetime
from pathlib import Path

import ask as A
import consilium_config as C
import desk as D

WS = D.ROOT
HERE = Path(__file__).resolve().parent
STATE = C.STATE
HISTORY = STATE / 'learn-history.jsonl'
CWD = STATE / 'teacher-cwd'            # an empty folder to run the model from
VERSION = 'learn/1'


def plan_keys():
    """Project folders that hold a plan.json: where an unknown selection is looked for."""
    return [f.parent.name for f in sorted(WS.glob('*/plan.json')) if f.parent.name not in D.SKIP_TOP]


def plan_key(path=None):
    """The plan a file belongs to: the project folder it sits in, else the default plan, else the only one."""
    keys = plan_keys()
    top = str(path or '').lstrip('/').split('/', 1)[0]
    return top if top in keys else C.DEFAULT_PLAN if C.DEFAULT_PLAN in keys else keys[0] if len(keys) == 1 else None


EXTS = ('.md', '.json', '.csv', '.txt')
_lock = threading.Lock()
_inflight = {}
_gloss = {'key': None, 'terms': {}, 'names': {}, 'bad': []}


# ---------------------------------------------------------------- glossary
def _norm(t):
    return re.sub(r'^[\W_]+|[\W_]+$', '', A.squash(t))


def glossary():
    d = WS / '_desk' / 'glossary'
    files = sorted(d.glob('*.json')) if d.is_dir() else []
    key = tuple((f.name, f.stat().st_mtime) for f in files)
    if _gloss['key'] == key:
        return _gloss
    terms, names, bad = {}, {}, []
    for f in files:
        try:
            t = json.loads(f.read_text())
        except (OSError, ValueError) as e:
            bad.append({'path': str(f.relative_to(WS)), 'errors': [f'not valid JSON ({e})']}); continue
        errs = A.validate_term(t, str(WS), f.stem)
        if errs:
            bad.append({'path': str(f.relative_to(WS)), 'errors': errs}); continue
        terms[t['id']] = t
        for n in [t['term']] + t.get('aliases', []):
            names.setdefault(_norm(n), t['id'])
    _gloss.update(key=key, terms=terms, names=names, bad=bad)
    return _gloss


def match(sel):
    """Exact or alias match; or a short selection (6 words or fewer) naming exactly one term."""
    G, s = glossary(), _norm(sel)
    if s in G['names']:
        return G['names'][s], 'exact'
    if len(s.split()) <= 6:
        hit = {G['names'][n] for n in G['names'] if n and re.search(r'(?<!\w)' + re.escape(n) + r'(?!\w)', s)}
        if len(hit) == 1:
            return hit.pop(), 'contains'
    return None, None


def related(text, skip=None):
    G, s = glossary(), A.squash(text)
    out = []
    for n, i in G['names'].items():
        if i != skip and i not in out and len(n) >= 3 and re.search(r'(?<!\w)' + re.escape(n) + r'(?!\w)', s):
            out.append(i)
    return [{'id': i, 'term': G['terms'][i]['term']} for i in out[:6]]


# ---------------------------------------------------------------- where the selection lives
def _safe(path):
    if not path:
        return None
    p = (WS / A.norm_path(path)).resolve()
    try:
        p.relative_to(WS.resolve())
    except ValueError:
        return None
    return p if p.is_file() and p.suffix.lower() in EXTS else None


def _find_line(lines, sel):
    s = A.squash(sel)
    probe = s[:60]
    for i, ln in enumerate(lines):          # the selection sits on one line
        if probe and probe in A.squash(ln):
            return i + 1
    flat, starts = '', []                   # or runs across lines
    for i, ln in enumerate(lines):
        starts.append((len(flat), i)); flat += A.squash(ln) + ' '
    k = flat.find(probe)
    if k < 0:
        return None
    return max(i for st, i in starts if st <= k) + 1


def locate(sel, path=None):
    """(relative path, line) of the selection: the given file first, then the project folders that hold a plan, in name order."""
    cands = []
    p = _safe(path)
    if p:
        cands.append(p)
    for root in plan_keys():
        base = WS / root
        if base.is_dir():
            cands += sorted(f for f in base.rglob('*') if f.suffix.lower() in EXTS and f.is_file() and '/raw/' not in str(f) and f.stat().st_size < 1_500_000)
    for f in cands:
        try:
            lines = f.read_text(errors='replace').splitlines()
        except OSError:
            continue
        ln = _find_line(lines, sel)
        if ln:
            return str(f.relative_to(WS)), ln, lines
    if p:
        return str(p.relative_to(WS)), None, p.read_text(errors='replace').splitlines()
    return None, None, None


def _window(lines, ln, chars=7000):
    """The section around the line: back to the nearest heading, forward until the budget runs out."""
    if not lines:
        return ''
    i = (ln or 1) - 1
    start = i
    while start > 0 and i - start < 40 and not lines[start].startswith('#'):
        start -= 1
    out, n = [], 0
    for j in range(start, len(lines)):
        t = f'{j + 1}: {lines[j]}'
        if n + len(t) > chars and j > i:
            break
        out.append(t); n += len(t) + 1
    return '\n'.join(out)


def plan_slice(text, path):
    """The plan.json entries this is about: those whose source is this file or that share its key words."""
    try:
        P = json.loads((WS / plan_key(path) / 'plan.json').read_text())
    except (OSError, ValueError, TypeError):
        return '', []
    words = {w for w in re.findall(r'[a-z][a-z0-9&()-]{3,}', A.squash(text)) if w not in STOP}
    items = []
    for g in P.get('gates', []):
        items.append((g['id'], 'gate', {k: g.get(k) for k in ('id', 'name', 'unlocks', 'status')}, g))
    for d in P.get('decisions', []):
        items.append((d['id'], 'decision', {k: d.get(k) for k in ('id', 'ask', 'due', 'read', 'blocks')}, d))
    for m in P.get('milestones', []):
        items.append((m.get('id'), 'milestone', {k: m.get(k) for k in ('id', 'what', 'due', 'gate')}, m))
    for w in P.get('waves', []):
        for s in w.get('streams', []):
            items.append(('stream:' + s['id'], 'stream', {k: s.get(k) for k in ('id', 'name', 'price', 'gates', 'needs')}, s))
    for c in P.get('conflicts', []):
        items.append((c.get('id'), 'conflict', {k: c.get(k) for k in ('id', 'about', 'status')}, c))
    scored = []
    for ref, kind, small, full in items:
        blob = A.squash(json.dumps(full))
        sc = (5 if path and path in json.dumps(full) else 0) + sum(1 for w in words if w in blob)
        if sc >= 2:
            scored.append((sc, ref, kind, small))
    scored.sort(key=lambda x: -x[0])
    keep = scored[:8]
    return '\n'.join(f'[{ref}] {kind}: {json.dumps(small, ensure_ascii=False)}' for _, ref, kind, small in keep), [r for _, r, _, _ in keep]


STOP = set('this that with from have will what when where which their there they them then than been were your into over also only just more most some such must each other about after before because while could would should these those does done make made need needs every first'.split())


# ---------------------------------------------------------------- the model
SYSTEM = f"""You are the teaching helper inside Consilium, the desk where {C.OWNER} works with their AI agents.{(' What the work is: ' + C.ABOUT) if C.ABOUT else ''} They highlighted some text and want to understand it, not just read it. Teach it the Socratic way.

Truth rules (these matter more than anything else):
- Use ONLY the CONTEXT you are given plus general first principles (how money, law, insurance and businesses work in general).
- Never invent a number, a date, a price, a law, a rule or a fact about the work. Every number you write must appear in the CONTEXT. If a number isn't there, explain without it.
- Anything that comes from general knowledge rather than the CONTEXT goes into "inferred" (one short line each), and its source tag is "Inferred".
- If the CONTEXT doesn't explain the highlighted text, say so plainly in "plain" ("Not in our files: ...") and set "not_in_files": true; still teach the general idea, marked inferred.
- Quotes in "sources" must be copied exactly from the CONTEXT (no line-number prefix). Use the tag the file itself gives (Verified, Estimate, Quote-needed, Decided); otherwise "Inferred".

Teaching rules:
- "question": a thinking question that leads them toward the idea, never a definition. Concrete, about their own work when possible. End with ?
- "hint": a nudge, not the answer.
- "answer": 2 to 5 short steps that build the answer from first principles, each one sentence or two.
- "simpler": the whole idea for a twelve-year-old, 1 to 2 sentences.
- "deeper": 1 to 3 short steps for going further.
- "why": why it matters to the work right now, 1 to 2 sentences.
- "plan": plan ids from the PLAN lines that this touches, exactly as written in the brackets (e.g. "A", "D3", "stream:launch"). Empty if none.
- "check": a short question to test that it landed, and its answer.
- Plain words, short sentences, no jargon left unexplained, no flattery, no emojis.

Reply with ONE JSON object and nothing else:
{{"term": "a 2-6 word title for what is being explained", "plain": "one sentence", "question": "...?", "hint": "...", "answer": ["...", "..."], "simpler": "...", "deeper": ["..."], "why": "...", "plan": ["..."], "check": {{"q": "...", "a": "..."}}, "sources": [{{"path": "...", "line": 12, "q": "exact quote", "tag": "Verified"}}], "inferred": ["..."], "not_in_files": false}}"""


def _claude():
    return shutil.which('claude') or next((p for p in (os.path.expanduser('~/.local/bin/claude'), '/opt/homebrew/bin/claude', '/usr/local/bin/claude') if os.path.exists(p)), 'claude')


def _ask_model(prompt, timeout=120):
    if not C.TEACHER['enabled']:
        raise RuntimeError('the teacher is switched off in the config; only glossary terms are explained')
    cmd = [_claude(), '-p', '--model', str(C.TEACHER['model']), '--output-format', 'json', '--system-prompt', SYSTEM, '--tools', '',
           '--strict-mcp-config', '--setting-sources', '', '--no-session-persistence']
    CWD.mkdir(exist_ok=True)
    env = dict(os.environ); env['PATH'] = os.path.expanduser('~/.local/bin') + ':/opt/homebrew/bin:/usr/bin:/bin:' + env.get('PATH', '')
    r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout, cwd=str(CWD), env=env)
    try:
        out = json.loads(r.stdout)
    except ValueError:
        raise RuntimeError('the model gave no answer' + (f' ({r.stderr.strip()[:160]})' if r.stderr.strip() else ''))
    if out.get('is_error'):
        raise RuntimeError(str(out.get('result') or 'the model reported an error')[:200])
    return out.get('result') or ''


def _parse(text):
    t = text.strip()
    t = re.sub(r'^```(?:json)?\s*|\s*```$', '', t)
    i, j = t.find('{'), t.rfind('}')
    if i < 0 or j < i:
        raise ValueError('no JSON object in the reply')
    return json.loads(t[i:j + 1])


def _clean(x, ctx_text, plan_refs):
    """Validate a generated explanation against the context; never pass on what it can't back."""
    if not isinstance(x, dict):
        raise ValueError('not an object')
    for k in ('answer', 'deeper', 'inferred', 'plan', 'sources'):
        if isinstance(x.get(k), str):
            x[k] = [x[k]]
    x['answer'] = [a for a in (x.get('answer') or []) if isinstance(a, str) and a.strip()][:6]
    x['deeper'] = [a for a in (x.get('deeper') or []) if isinstance(a, str) and a.strip()][:4]
    x['plan'] = [p for p in (x.get('plan') or []) if isinstance(p, str) and A.PLAN_REF_RX.match(p) and p in plan_refs]
    errs = [e for e in A.steps_errors(x) if 'too long' not in e]
    if errs:
        raise ValueError('; '.join(errs))
    sq = A.squash(ctx_text)
    srcs = []
    for s in x.get('sources') or []:
        if not isinstance(s, dict) or not s.get('q'):
            continue
        s = {'path': str(s.get('path') or ''), 'line': s.get('line') if isinstance(s.get('line'), int) else None, 'q': str(s['q'])[:300], 'tag': s.get('tag')}
        s['q'] = re.sub(r'^\d+:\s*', '', s['q'])
        if A.squash(s['q']) not in sq:
            s['tag'], s['unverified'] = 'Inferred', True
        elif s['tag'] not in A.TAGS:
            s['tag'] = 'Inferred'
        srcs.append(s)
    x['sources'] = srcs[:4]
    x['inferred'] = [str(i)[:240] for i in (x.get('inferred') or []) if str(i).strip()][:5]
    x['not_in_files'] = bool(x.get('not_in_files'))
    said = ' '.join(str(x.get(k, '')) for k in ('plain', 'question', 'hint', 'simpler', 'why')) + ' ' + ' '.join(x['answer'] + x['deeper']) + ' ' + json.dumps(x.get('check', {}))
    x['numbers_missing'] = A.numbers_missing(said, ctx_text)
    keep = ('term', 'plain', 'question', 'hint', 'answer', 'simpler', 'deeper', 'why', 'plan', 'check', 'sources', 'inferred', 'not_in_files', 'numbers_missing')
    return {k: x.get(k) for k in keep}


def _cache_key(sel, path):
    mt = ''
    if path:
        try:
            mt = str(int((WS / path).stat().st_mtime))
        except OSError:
            pass
    return hashlib.sha256(json.dumps([VERSION, _norm(sel), path or '', mt]).encode()).hexdigest()[:24]


def _cache_dir():
    d = WS / '_desk' / 'learn' / 'cache'
    d.mkdir(parents=True, exist_ok=True)
    return d


def generate(sel, para, path, line):
    rel, ln, lines = locate(sel, path)
    if not ln and line and lines:
        ln = int(line)
    ctx_file = _window(lines, ln) if lines else ''
    plan_txt, plan_refs = plan_slice(sel + ' ' + (para or '') + ' ' + ctx_file[:2500], rel)
    rel_terms = related(sel + ' ' + (para or ''))
    gl = ''.join(f'\n[{t["id"]}] {glossary()["terms"][t["id"]]["term"]}: {glossary()["terms"][t["id"]]["plain"]}' for t in rel_terms)
    ctx = (f'HIGHLIGHTED: {sel}\n\nPARAGRAPH IT SITS IN: {(para or "")[:1500]}\n\n'
           + (f'SOURCE FILE {rel} (line numbers first):\n{ctx_file}\n\n' if ctx_file else 'SOURCE FILE: unknown\n\n')
           + (f'PLAN ({plan_key(rel)}/plan.json, ids in brackets):\n{plan_txt}\n\n' if plan_txt else '')
           + (f'GLOSSARY TERMS IT MENTIONS:{gl}\n\n' if gl else ''))
    bare = re.sub(r'(?m)^\d+: ', '', ctx)        # numbers are checked without the line-number prefixes
    prompt = f'CONTEXT\n=======\n{ctx}=======\nTeach what the highlighted text means: "{sel}"'
    last = None
    for attempt in range(2):
        try:
            x = _clean(_parse(_ask_model(prompt)), bare, plan_refs)
            if x['numbers_missing'] and attempt == 0:
                last = x
                prompt += f'\n\nYour last answer used numbers that are not in the CONTEXT: {", ".join(x["numbers_missing"])}. Remove them or use only numbers from the CONTEXT.'
                continue
            break
        except (ValueError, RuntimeError, subprocess.TimeoutExpired) as e:
            if attempt == 1:
                if last:
                    x = last; break
                raise RuntimeError(f'Couldn’t build an explanation ({str(e)[:160]}).')
            prompt += '\n\nReply with the JSON object only, every field filled.'
    x.update(path=rel, line=ln, via='generated', related=rel_terms)
    return x


# ---------------------------------------------------------------- the endpoint
def _from_term(t, via):
    x = {k: t.get(k) for k in ('term', 'plain', 'question', 'hint', 'answer', 'simpler', 'deeper', 'why', 'plan', 'check', 'sources')}
    src = (t.get('sources') or [{}])[0]
    x.update(id=t['id'], via='glossary', match=via, path=src.get('path'), line=src.get('line'), inferred=[], numbers_missing=[],
             added_by=t.get('added_by'), related=related(' '.join([t.get('plain', '')] + t.get('answer', [])), skip=t['id']))
    return x


def _history(entry):
    STATE.mkdir(exist_ok=True)
    with open(HISTORY, 'a') as f:
        f.write(json.dumps(entry, ensure_ascii=False) + '\n')


def history():
    seen, out = set(), []
    try:
        rows = [json.loads(l) for l in HISTORY.read_text().splitlines() if l.strip()]
    except (OSError, ValueError):
        rows = []
    gone = {r['key'] for r in rows if r.get('forget')}
    for r in reversed(rows):
        if r.get('forget') or r['key'] in seen or r['key'] in gone:
            continue
        seen.add(r['key']); out.append(r)
    return {'items': out[:200], 'glossary': len(glossary()['terms']), 'bad': glossary()['bad']}


def learn(body):
    """POST /desk/learn {sel, para, path, line} or {key} (reopen) or {forget: key} or {term: id}."""
    if body.get('forget'):
        _history({'key': str(body['forget'])[:80], 'forget': True, 'at': datetime.now().isoformat(timespec='seconds')})
        return {'ok': True}
    t0 = time.time()
    key = str(body.get('key') or '')
    if key.startswith('term:') or body.get('term'):
        tid = body.get('term') or key[5:]
        t = glossary()['terms'].get(tid)
        if not t:
            return {'ok': False, 'error': 'That term is no longer in the glossary.'}
        x = _from_term(t, 'link'); key = 'term:' + tid
    elif key:
        f = _cache_dir() / (re.sub(r'[^a-f0-9]', '', key) + '.json')
        if not f.exists():
            return {'ok': False, 'error': 'That explanation is no longer cached (its source changed). Highlight it again.'}
        x = json.loads(f.read_text()); x['via'] = 'cache'
    else:
        sel = re.sub(r'\s+', ' ', str(body.get('sel') or '')).strip()
        if not (2 <= len(sel) <= 600):
            return {'ok': False, 'error': 'Highlight a word, a phrase or a sentence or two (up to 600 characters).'}
        tid, via = match(sel)
        if tid:
            x = _from_term(glossary()['terms'][tid], via); key = 'term:' + tid
        else:
            path = A.norm_path(body['path']) if body.get('path') and _safe(body['path']) else None
            rel, _, _ = locate(sel, path)
            key = _cache_key(sel, rel)
            f = _cache_dir() / (key + '.json')
            if f.exists():
                x = json.loads(f.read_text()); x['via'] = 'cache'
            else:
                with _lock:
                    ev = _inflight.get(key)
                    mine = ev is None
                    if mine:
                        ev = _inflight[key] = threading.Event()
                if not mine:
                    ev.wait(150)
                    if not f.exists():
                        return {'ok': False, 'error': 'Couldn’t build an explanation. Try again.'}
                    x = json.loads(f.read_text()); x['via'] = 'cache'
                else:
                    try:
                        x = generate(sel, body.get('para'), path, body.get('line'))
                        x.update(sel=sel, key=key, made=datetime.now().isoformat(timespec='seconds'), model=str(C.TEACHER['model']))
                        tmp = f.with_suffix('.tmp'); tmp.write_text(json.dumps(x, ensure_ascii=False, indent=1)); os.replace(tmp, f)
                    except Exception as e:   # noqa: BLE001
                        return {'ok': False, 'error': str(e)[:240]}
                    finally:
                        with _lock:
                            _inflight.pop(key, None)
                        ev.set()
        if not body.get('nolog'):
            _history({'key': key, 'sel': sel[:200], 'title': x.get('term') or sel[:60], 'path': x.get('path'), 'line': x.get('line'),
                      'via': x.get('via'), 'at': datetime.now().isoformat(timespec='seconds')})
    x['key'] = key
    return {'ok': True, 'x': x, 'ms': int((time.time() - t0) * 1000)}
