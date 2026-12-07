#!/usr/bin/env python3
"""context.py: the team's shared picture, read from the ledger and nothing else (no model, no guessing).

    python3 context.py [<workspace>]          write <ws>/_desk/CONTEXT.md and print it
    python3 /workspace/_desk/bin/ask.py context   the same, from an agent's sandbox

The ledger is: the answers log (_desk/answers/<agent>.jsonl), the question files (_desk/questions/<agent>/*.json),
every <plan>/DECISIONS.md and _desk/DECISIONS.md, and every <plan>/plan.json. CONTEXT.md is rebuilt from them after
every answer, undo and question change, and when the Desk starts. gaps() is the check that fails loudly when an answer
did not reach the record, or was never read by the agent that asked.

Standard library only (Python 3.8+): the Desk imports it, and a copy sits beside ask.py in _desk/bin for the agents.
"""
import hashlib, json, os, re, sys, time
from datetime import date, datetime

UNREAD_HOURS = 48
NEWEST = 15
SKIP_TOP = {'.local', '.home', '.xurl', 'bin', 'inbox', 'tmp', '_desk'}
DEC_RX = re.compile(r'^([\w./-]*DECISIONS\.md)\b')
HEAD_RX = re.compile(r'^## (\d{1,2}) ([A-Z][a-z]{2}) (\d{4})\s*$')
MONTHS = {m: i + 1 for i, m in enumerate(('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'))}


# ---------------------------------------------------------------- reading the ledger
def _read(p):
    try:
        with open(p, encoding='utf-8') as f:
            return f.read()
    except OSError:
        return None


def plans(root):
    out = {}
    for name in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        if name in SKIP_TOP or name.startswith('.'):
            continue
        t = _read(os.path.join(root, name, 'plan.json'))
        if t is None:
            continue
        try:
            out[name] = json.loads(t)
        except ValueError:
            pass
    return out


def questions(root):
    """{id: question} for every readable question file (status as the file says)."""
    out = {}
    base = os.path.join(root, '_desk', 'questions')
    for ag in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        d = os.path.join(base, ag)
        if ag.startswith('.') or not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if f.endswith('.json'):
                try:
                    q = json.loads(_read(os.path.join(d, f)) or '')
                except ValueError:
                    continue
                if isinstance(q, dict) and q.get('id'):
                    q.setdefault('agent', ag)
                    out[q['id']] = q
    return out


def events(root, agent):
    t = _read(os.path.join(root, '_desk', 'answers', agent + '.jsonl')) or ''
    out = []
    for l in t.splitlines():
        try:
            out.append(json.loads(l))
        except ValueError:
            out.append(None)          # keep line numbers stable
    return out


def answer_agents(root):
    d = os.path.join(root, '_desk', 'answers')
    return sorted(f[:-6] for f in os.listdir(d) if f.endswith('.jsonl')) if os.path.isdir(d) else []


def fold(evs):
    """{id: {'answer': event or None, 'logged': [...], 'later': event or None}}: an undo takes back the last answer or
    later; a 'recorded' event (written after the fact, e.g. by the backfill) adds to the answer it follows."""
    st = {}
    for e in evs:
        if not e:
            continue
        h = st.setdefault(e.get('id'), {'stack': [], 'extra': {}})
        ev = e.get('event')
        if ev == 'undo':
            if h['stack']:
                h['stack'].pop()
        elif ev in ('answer', 'later'):
            h['stack'].append(e)
        elif ev == 'recorded' and h['stack'] and h['stack'][-1].get('event') == 'answer':
            h['extra'].setdefault(id(h['stack'][-1]), []).extend(e.get('logged') or [])
    out = {}
    for qid, h in st.items():
        last = h['stack'][-1] if h['stack'] else None
        if last and last.get('event') == 'answer':
            out[qid] = {'answer': last, 'logged': list(last.get('logged') or []) + h['extra'].get(id(last), [])}
        elif last:
            out[qid] = {'answer': None, 'later': last, 'logged': []}
    return out


def seen_file(root, agent):
    return os.path.join(root, '_desk', 'answers', '.seen', agent)


def seen(root, agent):
    """How many lines of the agent's answers log the agent has read (ask.py answers moves it; so does Claude's turn)."""
    for p in (seen_file(root, agent), os.path.join(root, '_desk', 'questions', agent, '.seen')):
        try:
            return int((_read(p) or '').strip() or 0)
        except ValueError:
            continue
    return 0


def mark_seen(root, agent, n):
    p = seen_file(root, agent)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + '.tmp'
    with open(tmp, 'w') as f:
        f.write(str(int(n)))
    os.replace(tmp, p)


def _ts(s):
    try:
        return datetime.fromisoformat(str(s)).timestamp()
    except ValueError:
        return None


def _day(s):
    try:
        d = datetime.fromisoformat(str(s)).date()
    except ValueError:
        return str(s or '')[:10]
    return f'{d.day} {d:%b %Y}'


def decision_lines(root):
    """[(date, source file, line)] for every '- ' line under a '## d Mon yyyy' heading, newest heading first."""
    out = []
    files = [(k, os.path.join(k, 'DECISIONS.md')) for k in plans(root)] + [('_desk', os.path.join('_desk', 'DECISIONS.md'))]
    for key, rel in files:
        t = _read(os.path.join(root, rel))
        if t is None:
            continue
        day = None
        for l in t.split('\n'):
            m = HEAD_RX.match(l)
            if m:
                day = date(int(m.group(3)), MONTHS.get(m.group(2), 1), int(m.group(1)))
            elif l.startswith('## '):
                day = None
            elif day and l.startswith('- '):
                out.append((day, rel, l))
    # newest date first; within a date, the order the file has (newest on top)
    order = {id(x): i for i, x in enumerate(out)}
    out.sort(key=lambda x: (-x[0].toordinal(), order[id(x)]))
    return out


def tag_of(line):
    m = re.match(r'^- \*\*(Fact|Goal|Answer)[^*]*:\*\*', line)
    return m.group(1) if m else 'Decision'


# ---------------------------------------------------------------- the gap check
def gaps(root, now=None):
    """Every way an answer failed to reach the record or the agent. Deterministic; each gap has a stable key."""
    now = now or time.time()
    P, Q, out = plans(root), questions(root), []
    for ag in answer_agents(root):
        evs = events(root, ag)
        F = fold(evs)
        for qid, st in F.items():
            a = st.get('answer')
            if not a:
                continue
            q = Q.get(qid) or {}
            short = (a.get('question') or q.get('question') or qid)[:90]
            if not st['logged']:
                out.append({'kind': 'unlogged', 'key': f'unlogged:{qid}', 'agent': ag, 'id': qid, 'plan': a.get('plan'),
                            'title': f'Answer recorded nowhere: {short}',
                            'detail': f'The owner answered `{qid}` ({_day(a.get("at"))}) but it reached no DECISIONS.md or plan.json.',
                            'files': [f'_desk/answers/{ag}.jsonl']})
            for lg in st['logged']:
                m = DEC_RX.match(lg)
                if m:
                    t = _read(os.path.join(root, m.group(1)))
                    if t is None or f'`{qid}`' not in t:
                        out.append({'kind': 'missing-line', 'key': f'missing-line:{qid}:{m.group(1)}', 'agent': ag, 'id': qid, 'plan': a.get('plan'),
                                    'title': f'Logged answer missing from {m.group(1)}: {short}',
                                    'detail': f'The answers log says `{qid}` was written to {m.group(1)}, but the file has no line for it.',
                                    'files': [m.group(1), f'_desk/answers/{ag}.jsonl']})
            key, did = a.get('plan'), a.get('decision')
            if key and did and key in P:
                d = next((x for x in P[key].get('decisions', []) if x.get('id') == did), None)
                if d is None:
                    out.append({'kind': 'not-in-plan', 'key': f'no-decision:{qid}', 'agent': ag, 'id': qid, 'plan': key,
                                'title': f'{did} is not in {key}/plan.json any more', 'detail': f'`{qid}` answered {did}, which the plan no longer has.',
                                'files': [f'{key}/plan.json']})
                elif not any(isinstance(x, dict) and x.get('q') == qid for x in d.get('answers') or []):
                    out.append({'kind': 'not-in-plan', 'key': f'not-in-plan:{qid}', 'agent': ag, 'id': qid, 'plan': key,
                                'title': f'Answer not on {did} in plan.json: {short}',
                                'detail': f'The owner answered `{qid}` for {did}; {key}/plan.json does not list it under {did} "answers".',
                                'files': [f'{key}/plan.json', f'_desk/answers/{ag}.jsonl']})
        # read by the agent that asked?
        n = seen(root, ag)
        for i, e in enumerate(evs):
            if i < n or not e or e.get('event') != 'answer':
                continue
            st = F.get(e.get('id')) or {}
            if st.get('answer') is not e:
                continue
            t = _ts(e.get('at'))
            if t and now - t > UNREAD_HOURS * 3600:
                out.append({'kind': 'unread', 'key': f'unread:{ag}:{e["id"]}', 'agent': ag, 'id': e['id'], 'plan': e.get('plan'),
                            'title': f'{ag.capitalize()} has not read the owner\'s answer for {int((now - t) // 3600)} hours: {(e.get("question") or e["id"])[:80]}',
                            'detail': f'Answered {_day(e.get("at"))}. {ag.capitalize()} reads answers with `ask.py answers`; nobody has run it since.',
                            'files': [f'_desk/answers/{ag}.jsonl']})
    # a plan decision whose questions are all answered, still open (or still naming an open part)
    folded = {}
    for ag in answer_agents(root):
        folded.update(fold(events(root, ag)))
    for key, PL in P.items():
        for d in PL.get('decisions', []):
            qs = [q for q in Q.values() if q.get('plan') == key and q.get('decision') == d.get('id') and q.get('status') != 'withdrawn']
            if not qs or not all((folded.get(q['id']) or {}).get('answer') for q in qs):
                continue
            if d.get('status', 'open') == 'open':
                out.append({'kind': 'still-open', 'key': f'still-open:{key}:{d["id"]}', 'plan': key, 'id': d['id'], 'agent': None,
                            'title': f'{d["id"]} is answered but still open in plan.json',
                            'detail': f'Every question on {d["id"]} is answered ({", ".join(q["id"] for q in qs)}), but {key}/plan.json still says open.',
                            'files': [f'{key}/plan.json']})
            elif d.get('open_part'):
                out.append({'kind': 'still-open', 'key': f'open-part:{key}:{d["id"]}', 'plan': key, 'id': d['id'], 'agent': None,
                            'title': f'{d["id"]} still names an open part that is answered',
                            'detail': f'plan.json says "{d["open_part"]}", but every question on {d["id"]} is answered.',
                            'files': [f'{key}/plan.json']})
    return out


# ---------------------------------------------------------------- the digest
def _open_virtual(P, Q):
    """Open plan decisions that no question file asks (the plan asks them itself)."""
    out = []
    for key, PL in P.items():
        cov = {q.get('decision') for q in Q.values() if q.get('plan') == key and q.get('decision') and q.get('status') != 'withdrawn'}
        for d in PL.get('decisions', []):
            if d.get('status', 'open') == 'open' and d.get('id') not in cov:
                out.append((key, d))
    return out


def render(root, now=None):
    now = now or time.time()
    P, Q, G = plans(root), questions(root), gaps(root, now)
    L = []
    w = L.append
    w('# Team context: read this first')
    w('')
    w('Rebuilt by the Desk from the ledger after every answer, undo and question change. Do not edit it: change the '
      'record (Consilium answers, DECISIONS.md, plan.json) and it follows. The story behind a project: its own `BRIEF.md`.')
    w('Sources: `_desk/answers/*.jsonl`, `_desk/questions/`, `*/DECISIONS.md`, `_desk/DECISIONS.md`, `*/plan.json`.')
    w('')
    w(f'## Gaps ({len(G)})')
    if G:
        w('A gap is an answer that did not reach the record, or was not read. Fix it or flag it today.')
        for g in G:
            w(f'- **{g["title"]}** {g["detail"]}')
    else:
        w('None: every answer is recorded and read.')
    w('')
    w('## Goals and targets')
    for key, PL in P.items():
        g = PL.get('goal') or {}
        if g.get('text'):
            w(f'- **{key} goal** ({g.get("tag", "untagged")}{", " + g["decided"] if g.get("decided") else ""}): {g["text"]}')
        for t in g.get('targets') or []:
            if not isinstance(t, dict):
                continue
            by = f' · by {t["by"]}' if t.get('by') else ''
            note = f' · the owner\'s note: "{t["note"]}"' if t.get('note') else ''
            w(f'- **Target{" (shared)" if t.get("scope") == "shared" else ""}:** {t.get("q", "")} → **{t.get("v", "")}**{by}{note} '
              f'({t.get("tag", "Decided")} {t.get("decided", "")}, `{t.get("answer", "")}`)')
    w('')
    w(f'## Newest decisions, facts and goals ({NEWEST})')
    for day, rel, line in decision_lines(root)[:NEWEST]:
        txt = line[2:]
        w(f'- {day.day} {day:%b %Y} · `{rel}` · {txt[:420] + ("…" if len(txt) > 420 else "")}')
    w('')
    w('## Open questions to the owner, by agent')
    by = {}
    for q in Q.values():
        if q.get('status', 'open') in ('open', 'later'):
            by.setdefault(q['agent'], []).append(q)
    if not by and not _open_virtual(P, Q):
        w('None.')
    for ag in sorted(by):
        w(f'### {ag} ({len(by[ag])})')
        for q in sorted(by[ag], key=lambda q: (q.get('due') or '9999', q.get('asked_at', ''))):
            tail = ' · '.join(x for x in (f'due {q["due"]}' if q.get('due') else '', f'{q["plan"]} {q["decision"]}' if q.get('decision') else '',
                                           'put off' if q.get('status') == 'later' else '') if x)
            w(f'- `{q["id"]}` {q.get("question", "")}' + (f' ({tail})' if tail else ''))
    virt = _open_virtual(P, Q)
    if virt:
        w(f'### the plan: open decisions no question asks yet ({len(virt)})')
        for key, d in virt:
            w(f'- {key} {d["id"]}: {d.get("ask", "")}' + (f' (due {d["due"]})' if d.get('due') else ''))
    w('')
    w('## The owner\'s answers each agent has not read yet')
    any_unread = False
    for ag in answer_agents(root):
        evs, n = events(root, ag), seen(root, ag)
        F = fold(evs)
        rows = [e for i, e in enumerate(evs) if i >= n and e and e.get('event') == 'answer' and (F.get(e.get('id')) or {}).get('answer') is e]
        if not rows:
            continue
        any_unread = True
        w(f'### {ag} ({len(rows)}) — run `python3 /workspace/_desk/bin/ask.py answers --agent {ag}`')
        for e in rows[-10:]:
            note = f' Note: "{e["note"]}"' if e.get('note') else ''
            w(f'- {_day(e.get("at"))} `{e["id"]}`: {e.get("question", "")} → **{e.get("label") or e.get("answer")}**.{note}')
    if not any_unread:
        w('None: every agent has read its answers.')
    w('')
    return '\n'.join(L)


def write(root, now=None):
    """Rewrite <ws>/_desk/CONTEXT.md when its content changed. Returns the text."""
    body = render(root, now)
    p = os.path.join(root, '_desk', 'CONTEXT.md')
    old = _read(p)
    stamp = f'_Updated {datetime.now().astimezone():%Y-%m-%d %H:%M %Z}._\n'
    if old is None or old.split('\n', 1)[-1] != body:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(stamp + body)
        os.replace(tmp, p)
        return stamp + body
    return old


def ledger_items(root, now=None):
    """{stable key: one line} for everything a reader should hear about once: answer-log events, decision lines, gaps."""
    items, Q = {}, questions(root)
    for ag in answer_agents(root):
        for i, e in enumerate(events(root, ag)):
            if not e:
                continue
            mine = ' (your question)' if ag == 'claude' else ''
            ev, qid = e.get('event'), e.get('id')
            if ev == 'answer':
                note = f' Note: "{e["note"]}"' if e.get('note') else ''
                rec = f' Recorded: {"; ".join(e["logged"])}.' if e.get('logged') else ''
                items[f'ans:{ag}:{i}'] = f'The owner answered {ag}\'s `{qid}`{mine}: {e.get("question", "")} → **{e.get("label") or e.get("answer")}**.{note}{rec}'
            elif ev == 'undo':
                items[f'ans:{ag}:{i}'] = f'The owner took back the answer to {ag}\'s `{qid}`{mine}. It is open again; do not act on the earlier answer.'
            elif ev == 'recorded':
                items[f'ans:{ag}:{i}'] = f'The answer to {ag}\'s `{qid}` was recorded in: {"; ".join(e.get("logged") or [])}.'
            elif ev == 'later':
                items[f'ans:{ag}:{i}'] = f'The owner put off {ag}\'s `{qid}` until {e.get("until", "later")}.'
    for day, rel, line in decision_lines(root):
        h = hashlib.sha1(line.encode()).hexdigest()[:12]
        items[f'dec:{rel}:{h}'] = f'{day.day} {day:%b %Y} `{rel}`: {line[2:][:400]}'
    for q in Q.values():
        if q.get('status', 'open') == 'open':
            items[f'q:{q["id"]}'] = f'New open question from {q["agent"]}: `{q["id"]}` {q.get("question", "")}'
    for g in gaps(root, now):
        items[f'gap:{g["key"]}'] = f'GAP: {g["title"]}. {g["detail"]}'
    return items


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    root = argv[0] if argv else (os.environ.get('DESK_WORKSPACE') or ('/workspace' if os.path.isdir('/workspace/_desk') else
                                 os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))
    if not os.path.isdir(os.path.join(root, '_desk')):          # run from the Desk's own folder: ask the Desk where the workspace is
        try:
            import desk
            root = str(desk.ROOT)
        except ImportError:
            sys.exit('context.py: no workspace found. Pass its path, or set DESK_WORKSPACE.')
    print(write(root))
    return 1 if gaps(root) else 0


if __name__ == '__main__':
    sys.exit(main())
