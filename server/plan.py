#!/usr/bin/env python3
"""plan.py: check a project's plan.json, and change it without breaking it.

    python3 /workspace/_desk/bin/plan.py check [--plan shop]     every claim against the files; exit 1 on a failure
    python3 /workspace/_desk/bin/plan.py done G-A3 --evidence shop/REPORTS/x.md [--on 2030-01-15]
    python3 /workspace/_desk/bin/plan.py fact A --what "..." --v "..." --tag Verified --src shop/REPORTS/x.md --q "exact quote"
    python3 /workspace/_desk/bin/plan.py rules                   what `check` enforces, one line each

`done` and `fact` are the only safe way to edit plan.json: they change the one object, keep the file's formatting,
refuse a claim that `check` would fail, and stamp about.updated. Paths are relative to the workspace.
Standard library only (Python 3.8+). The Desk's own copy is server/plan.py; _desk/bin is rewritten from it.
"""
import argparse, json, os, re, sys
from datetime import date

def _setup():
    """Who the owner is and which project folder is the default: the Desk's config when this runs inside the Desk,
    desk.json beside this file when it is the agents' copy in _desk/bin (the Desk writes it)."""
    try:
        import consilium_config as C
        return C.helper_setup()
    except ImportError:
        pass
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'desk.json'), encoding='utf-8') as f:
            v = json.load(f)
            return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


SETUP = _setup()
OWNER = SETUP.get('owner') or 'the owner'                 # how sentences name the person the agents work for
PEOPLE = tuple(SETUP.get('people') or ('owner',))          # ids of the humans in a plan (the owner first)
DEFAULT_PLAN = SETUP.get('default_plan') or ''             # the project folder used when a command names none
MOUNT = SETUP.get('mount') or '/workspace'                 # what the agents call the workspace
TAGS = ('Verified', 'Estimate', 'Quote-needed', 'Decided')
DONE_KEYS = ('status', 'done_on', 'evidence')
FACT_KEYS = ('what', 'v', 'tag', 'checked', 'decided', 'src', 'q')
ONLY_OWNER = re.compile(r'\b(sent|signed|paid|filed|booked|submitted|emailed)\b', re.I)
OWNER_RECORDS = ('_desk/outreach.csv', 'DECISIONS.md', 'STATUS.md', '_desk/answers/')

RULES = (
    ('json', 'plan.json parses, and ids are not used twice'),
    ('tag', f'every tag is one of {", ".join(TAGS)}'),
    ('cite', 'every src file exists and still contains its q (an exact quote)'),
    ('verified', 'a Verified claim carries checked: YYYY-MM-DD'),
    ('decided', 'a Decided claim carries decided: YYYY-MM-DD, and DECISIONS.md has an entry that day'),
    ('done', 'a done step or milestone has evidence files that exist, and done_on: YYYY-MM-DD'),
    ('owner-only', 'a step that belongs to the owner or another person (sent, signed, paid, filed, booked) is done only with evidence from '
                   '_desk/outreach.csv, _desk/answers, DECISIONS.md or STATUS.md'),
    ('decision', 'a decision marked decided carries its date'),
    ('stamp', 'about.updated is a date and about.updated_by says who'),
)

JUDGE = '''What only you can judge:
  1. Say where your work sits: a gate or a stream id. Work that fits nowhere: say so and ask the owner.
  2. Verified means you read it on a first-party page or document. Your own maths is an Estimate; what only a vendor,
     lawyer or agency can say is Quote-needed; Decided is the owner's word, already in DECISIONS.md.
  3. Sent, signed, paid, filed, booked: only the owner does these. Mark them done only on their word. Part done is not done.
  4. Don't call anything live until someone has confirmed what is actually live.
  5. Don't delete history: close it with a status. A date that moved: change due and say why in STATUS.md.
  6. If a report restates the plan for people, keep the two in step: change one, check the other.
'''

def root():
    for c in (os.environ.get('DESK_WORKSPACE'), MOUNT):
        if c and os.path.isdir(os.path.join(c, '_desk')):
            return c
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # <ws>/_desk/bin/plan.py


def norm_path(p):
    p = str(p).strip()
    return p[len(MOUNT) + 1:] if p.startswith(MOUNT + '/') else p.lstrip('/')


def norm(s):
    return re.sub(r'\s+', ' ', re.sub(r'\*\*|__|`|\\', '', str(s or ''))).strip().lower()


def is_date(s):
    try:
        return isinstance(s, str) and bool(date.fromisoformat(s))
    except ValueError:
        return False


_texts = {}


def says(ws, path, q):
    """True when the file holds the quote (markdown marks and spacing ignored), None when the file is missing."""
    if path not in _texts:
        try:
            with open(os.path.join(ws, path), errors='replace') as f:
                _texts[path] = norm(f.read())
        except OSError:
            _texts[path] = None
    t = _texts[path]
    return None if t is None else norm(q) in t


def decision_days(ws, plan):
    """Dates DECISIONS.md has a heading or a dated line for, as ISO strings."""
    out = set()
    mon = {m: i + 1 for i, m in enumerate('jan feb mar apr may jun jul aug sep oct nov dec'.split())}
    try:
        with open(os.path.join(ws, plan, 'DECISIONS.md'), errors='replace') as f:
            text = f.read()
    except OSError:
        return out
    out.update(re.findall(r'\b(20\d\d-\d\d-\d\d)\b', text))
    for d, m, y in re.findall(r'\b(\d{1,2}) ([A-Za-z]{3})[a-z]* (20\d\d)\b', text):
        if m.lower() in mon:
            out.add(f'{int(y):04d}-{mon[m.lower()]:02d}-{int(d):02d}')
    return out


def claim_errors(ws, plan, o, where, ddays=None):
    """What is wrong with one claim (an object carrying tag and/or src+q)."""
    e = []
    tag = o.get('tag')
    if tag is not None and tag not in TAGS:
        e.append(('tag', f'{where}: tag "{tag}" is not one of {", ".join(TAGS)}'))
    if isinstance(o.get('src'), str):
        hit = says(ws, o['src'], o.get('q')) if o.get('q') else os.path.exists(os.path.join(ws, o['src'])) or None
        if hit is None:
            e.append(('cite', f'{where}: cited file is missing: {o["src"]}'))
        elif hit is False:
            e.append(('cite', f'{where}: {o["src"]} does not say "{str(o["q"])[:90]}"'))
    if tag == 'Verified' and 'checked' in o and not is_date(o['checked']):
        e.append(('verified', f'{where}: checked must be YYYY-MM-DD'))
    if tag == 'Decided':
        if 'decided' in o and not is_date(o['decided']):
            e.append(('decided', f'{where}: decided must be YYYY-MM-DD'))
        elif is_date(o.get('decided')) and ddays is not None and o['decided'] not in ddays and not str(o.get('src', '')).startswith('_desk/answers/'):
            e.append(('decided', f'{where}: Decided {o["decided"]}, but {plan}/DECISIONS.md has no entry that day'))
    return e


def done_errors(ws, o, where):
    e = []
    if o.get('status') != 'done':
        return e
    ev = o.get('evidence') or []
    if not ev:
        e.append(('done', f'{where}: marked done with no evidence path'))
    for p in ev:
        if not os.path.exists(os.path.join(ws, p)):
            e.append(('done', f'{where}: evidence is missing: {p}'))
    if 'done_on' in o and not is_date(o['done_on']):
        e.append(('done', f'{where}: done_on must be YYYY-MM-DD'))
    return e


def owner_only(o):
    """A step only a person can finish: theirs by owner, and it is an act out in the world."""
    return str(o.get('owner', '')).lower() in PEOPLE and (o.get('kind') == 'act' or ONLY_OWNER.search(str(o.get('what', ''))))


def check(ws, plan, strict_new=None):
    """(failures, plan dict or None). Each failure is (rule, message)."""
    path = os.path.join(ws, plan, 'plan.json')
    try:
        with open(path) as f:
            P = json.load(f)
    except (OSError, ValueError) as x:
        return [('json', f'{plan}/plan.json could not be read: {x}')], None
    e, ddays = [], decision_days(ws, plan)

    def walk(o, where):
        if isinstance(o, dict):
            here = str(o['id']) if isinstance(o.get('id'), (str, int)) and not isinstance(o.get('id'), bool) else where
            if 'tag' in o or 'src' in o:
                e.extend(claim_errors(ws, plan, o, here, ddays))
            for k, v in o.items():
                walk(v, here)
        elif isinstance(o, list):
            for v in o:
                walk(v, where)
    walk({k: v for k, v in P.items() if k != 'about'}, plan)
    for kind in ('gates', 'milestones', 'decisions', 'conflicts'):
        seen_ids = set()
        for o in P.get(kind, []):
            if o.get('id') in seen_ids:
                e.append(('json', f'{kind}: id {o["id"]} is used twice'))
            seen_ids.add(o.get('id'))
    seen_ids = set()
    for g in P.get('gates', []):
        for s in g.get('steps', []):
            if s.get('id') in seen_ids:
                e.append(('json', f'steps: id {s["id"]} is used twice'))
            seen_ids.add(s.get('id'))
            e.extend(done_errors(ws, s, s.get('id') or g.get('id')))
    for m in P.get('milestones', []):
        e.extend(done_errors(ws, m, m.get('id')))
    for d in P.get('decisions', []):
        if d.get('status') == 'decided' and not is_date(d.get('decided')):
            e.append(('decision', f'{d.get("id")}: decided needs decided: YYYY-MM-DD'))
    a = P.get('about', {})
    if not is_date(a.get('updated')) or not a.get('updated_by'):
        e.append(('stamp', 'about.updated must be a date and about.updated_by must say who'))
    seen, out = set(), []
    for x in e:
        if x not in seen:
            seen.add(x); out.append(x)
    return out, P


# ---------------------------------------------------------------- editing without reformatting
def span_of(text, key, val, same=None):
    """(start, end) of the innermost {...} holding "key": "val". With `same`, the one whose object equals it."""
    hits = [obj_span(text, m.start()) for m in re.finditer(r'"%s"\s*:\s*%s(?=\s*[,}\n])' % (re.escape(key), re.escape(json.dumps(val))), text)]
    if same is not None:
        hits = [h for h in hits if json.loads(text[h[0]:h[1]]) == same]
    if len(hits) != 1:
        raise SystemExit(f'NOT CHANGED: expected exactly one object with "{key}": {json.dumps(val)} in plan.json, found {len(hits)}')
    return hits[0]


def obj_spans(text):
    """Every {...} in the text as (start, end), found by one forward pass that respects strings."""
    out, stack, in_s, i, n = [], [], False, 0, len(text)
    while i < n:
        c = text[i]
        if in_s:
            if c == '\\':
                i += 2; continue
            if c == '"':
                in_s = False
        elif c == '"':
            in_s = True
        elif c == '{':
            stack.append(i)
        elif c == '}' and stack:
            out.append((stack.pop(), i + 1))
        i += 1
    return out


def obj_span(text, pos):
    """The innermost object around a position."""
    return min((sp for sp in obj_spans(text) if sp[0] <= pos < sp[1]), key=lambda sp: sp[1] - sp[0])


def set_keys(text, start, end, new):
    """Rewrite one object's keys in place: existing keys keep their spot, new ones follow the last existing one."""
    body = text[start:end]
    for k, v in new.items():
        val = json.dumps(v, ensure_ascii=False)
        m = re.search(r'"%s"\s*:\s*' % re.escape(k), body)
        if m and _top_level(body, m.start()):
            _, vend = json.JSONDecoder().raw_decode(body, m.end())
            body = body[:m.end()] + val + body[vend:]
        else:
            close = body.rstrip().rfind('}')
            head = body[:close].rstrip()
            body = head + (', ' if not head.endswith('{') else '') + f'"{k}": {val}' + body[len(head):close] + body[close:]
    return text[:start] + body + text[end:]


def _top_level(body, pos):
    depth, in_s, i = 0, False, 0
    while i < pos:
        c = body[i]
        if c == '\\' and in_s:
            i += 2; continue
        if c == '"':
            in_s = not in_s
        elif not in_s:
            depth += c in '{['
            depth -= c in '}]'
        i += 1
    return depth == 1


def stamp(text, who):
    a = re.search(r'"about"\s*:\s*', text)
    s, e = a.end(), json.JSONDecoder().raw_decode(text, a.end())[1]
    return set_keys(text, s, e, {'updated': f'{date.today():%Y-%m-%d}', 'updated_by': who})


def write_checked(ws, plan, old_text, new_text, expect):
    """Write only if the new text is valid JSON equal to `expect` (the old plan with just the intended change)."""
    try:
        got = json.loads(new_text)
    except ValueError as x:
        raise SystemExit(f'NOT CHANGED: the edit would break the JSON ({x})')
    if got != expect:
        raise SystemExit('NOT CHANGED: the edit would have touched more than the one object')
    path = os.path.join(ws, plan, 'plan.json')
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        f.write(new_text)
    os.replace(tmp, path)


def who_am_i(given):
    if given or os.environ.get('DESK_AGENT'):
        return given or os.environ['DESK_AGENT']
    try:      # inside a Hermes sandbox: the profile folders mounted into it name the agent
        found = set(re.findall(r'/\.hermes/profiles/([a-z0-9_-]+)/', open('/proc/self/mountinfo').read()))
        if len(found) == 1:
            return found.pop()
    except OSError:
        pass
    return 'agent'


def cmd_check(a):
    ws = root()
    errs, P = check(ws, a.plan)
    if not errs:
        n = sum(1 for _ in _claims(P))
        print(f'OK: {a.plan}/plan.json holds; {n} cited claims checked.')
        return 0
    print(f'{len(errs)} problem(s) in {a.plan}/plan.json. Fix the file or the claim:', file=sys.stderr)
    for rule, msg in errs:
        print(f'  [{rule}] {msg}', file=sys.stderr)
    return 1


def _claims(o):
    if isinstance(o, dict):
        if 'src' in o:
            yield o
        for v in o.values():
            yield from _claims(v)
    elif isinstance(o, list):
        for v in o:
            yield from _claims(v)


def _load(ws, plan):
    with open(os.path.join(ws, plan, 'plan.json')) as f:
        text = f.read()
    return text, json.loads(text)


def _find(P, oid):
    for g in P.get('gates', []):
        if g.get('id') == oid:
            return g
        for s in g.get('steps', []):
            if s.get('id') == oid:
                return s
    for m in P.get('milestones', []):
        if m.get('id') == oid:
            return m
    for w in P.get('waves', []):
        for s in w.get('streams', []):
            if s.get('id') == oid:
                return s
    return None


def cmd_done(a):
    ws = root()
    text, P = _load(ws, a.plan)
    o = _find(P, a.id)
    if o is None or 'status' not in o:
        raise SystemExit(f'NOT CHANGED: no step or milestone with id {a.id}')
    if o.get('status') == 'done':
        raise SystemExit(f'NOT CHANGED: {a.id} is already done ({o.get("done_on")}; evidence {", ".join(o.get("evidence") or []) or "none"}). History is closed, not rewritten.')
    new = {'status': 'done', 'done_on': a.on or f'{date.today():%Y-%m-%d}', 'evidence': [norm_path(p) for p in a.evidence]}
    a.evidence = new['evidence']
    trial = dict(o, **new)
    errs = done_errors(ws, trial, a.id)
    if owner_only(o) and not any(any(r in p for r in OWNER_RECORDS) for p in a.evidence):
        errs.append(('owner-only', f'{a.id} is {o.get("owner")}\'s to do ("{o.get("what")}"). Mark it done only when they say so, '
                                 f'and cite where that is recorded: {", ".join(OWNER_RECORDS)}'))
    if errs:
        print('NOT CHANGED:', file=sys.stderr)
        for rule, msg in errs:
            print(f'  [{rule}] {msg}', file=sys.stderr)
        return 2
    s, e = span_of(text, 'id', a.id, same=o)
    out = set_keys(text, s, e, new)
    o.update(new)
    who = f'{who_am_i(a.agent)}, {date.today():%-d %b}: {a.id} done'
    out = stamp(out, who)
    P['about'].update(updated=f'{date.today():%Y-%m-%d}', updated_by=who)
    write_checked(ws, a.plan, text, out, P)
    print(f'{a.id} marked done on {new["done_on"]} with {len(a.evidence)} evidence file(s).')
    return 0


def cmd_fact(a):
    ws = root()
    text, P = _load(ws, a.plan)
    o = _find(P, a.id)
    if o is None:
        raise SystemExit(f'NOT CHANGED: no gate or stream with id {a.id}')
    v = a.v
    try:
        v = json.loads(a.v) if re.fullmatch(r'-?\d+(\.\d+)?|true|false|null', a.v) else a.v
    except ValueError:
        pass
    fact = {'what': a.what, 'v': v, 'tag': a.tag}
    if a.tag == 'Verified':
        fact['checked'] = a.checked or f'{date.today():%Y-%m-%d}'
    if a.tag == 'Decided':
        if not a.decided:
            raise SystemExit('NOT CHANGED: a Decided fact needs --decided YYYY-MM-DD (the DECISIONS.md date). A suggestion is not a decision.')
        fact['decided'] = a.decided
    fact.update(src=norm_path(a.src), q=a.q)
    errs = claim_errors(ws, a.plan, fact, a.id, decision_days(ws, a.plan))
    if errs:
        print('NOT ADDED:', file=sys.stderr)
        for rule, msg in errs:
            print(f'  [{rule}] {msg}', file=sys.stderr)
        return 2
    s, e = span_of(text, 'id', a.id, same=o)
    body = text[s:e]
    line = json.dumps(fact, ensure_ascii=False)
    m = re.search(r'"facts"\s*:\s*\[', body)
    if m and _top_level(body, m.start()):
        _, aend = json.JSONDecoder().raw_decode(body, m.end() - 1)
        close = aend - 1                                     # the ]
        inner = body[m.end():close]
        pad = re.search(r'\n[ \t]*(?=\S)', inner)
        sep = (pad.group(0) if pad else ' ')
        tail = inner[len(inner.rstrip()):]
        body = body[:m.end()] + inner.rstrip() + (',' if inner.strip() else '') + sep + line + (tail or '') + body[close:]
        o.setdefault('facts', []).append(fact)
    else:
        close = body.rstrip().rfind('}')
        head = body[:close].rstrip()
        body = head + f', "facts": [{line}]' + body[len(head):]
        o['facts'] = [fact]
    out = text[:s] + body + text[e:]
    who = f'{who_am_i(a.agent)}, {date.today():%-d %b}: fact added to {a.id}'
    out = stamp(out, who)
    P['about'].update(updated=f'{date.today():%Y-%m-%d}', updated_by=who)
    write_checked(ws, a.plan, text, out, P)
    print(f'Fact added to {a.id}: {a.what} = {a.v} ({a.tag}).')
    return 0


def cmd_rules(a):
    print('What `plan.py check` enforces (and `done` / `fact` refuse up front):')
    for k, v in RULES:
        print(f'  {k:9} {v}')
    print('\n' + JUDGE)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='plan.py', description=__doc__.split('\n\n')[0], epilog='Run `plan.py rules` for what check enforces.')
    ap.add_argument('--plan', default=DEFAULT_PLAN or None, help='the project folder holding plan.json' + (f' (default: {DEFAULT_PLAN})' if DEFAULT_PLAN else ''))
    ap.add_argument('--agent', help='who is making the change (found automatically inside a Hermes sandbox)')
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('check', help='check every claim in plan.json against the files'); c.set_defaults(f=cmd_check)
    d = sub.add_parser('done', help='mark a step or milestone done, with its evidence'); d.set_defaults(f=cmd_done)
    d.add_argument('id'); d.add_argument('--evidence', action='append', required=True, help='a workspace path that shows it (repeat)')
    d.add_argument('--on', help='YYYY-MM-DD (default: today)')
    f = sub.add_parser('fact', help='add a fact to a gate or stream'); f.set_defaults(f=cmd_fact)
    f.add_argument('id', help='gate or stream id'); f.add_argument('--what', required=True); f.add_argument('--v', required=True)
    f.add_argument('--tag', required=True, choices=TAGS); f.add_argument('--src', required=True, help='workspace path of the source file')
    f.add_argument('--q', required=True, help='a short exact quote from --src'); f.add_argument('--checked'); f.add_argument('--decided')
    r = sub.add_parser('rules', help='what check enforces'); r.set_defaults(f=cmd_rules)
    for p in (c, d, f, r):
        p.add_argument('--plan', default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.cmd != 'rules' and not getattr(a, 'plan', None):
        only = [d for d in sorted(os.listdir(root())) if os.path.isfile(os.path.join(root(), d, 'plan.json'))]
        if len(only) != 1:
            ap.error('which plan? pass --plan <project folder> (found: ' + (', '.join(only) or 'none') + ')')
        a.plan = only[0]
    return a.f(a)


if __name__ == '__main__':
    sys.exit(main())
