#!/usr/bin/env python3
r"""ask.py: the one way an agent asks its owner a question, and reads the answers.

    python3 /workspace/_desk/bin/ask.py new --type choice --question "..." --why "..." \
        --option "Monthly | Bills every month; simpler to cancel" \
        --option "Yearly | One payment; two months free" \
        --recommend a --reason "..." --answer-format "..." --blocks D1 A --decision D1 --plan shop \
        --due 2030-01-15 --evidence shop/REPORTS/pricing/monthly-vs-yearly.md
    python3 /workspace/_desk/bin/ask.py new --json question.json      (the same fields, as one JSON object)
    python3 /workspace/_desk/bin/ask.py answers            new answers since you last looked (then marks them read)
    python3 /workspace/_desk/bin/ask.py answers --all      every answer, newest state per question
    python3 /workspace/_desk/bin/ask.py list               your questions and where each one stands
    python3 /workspace/_desk/bin/ask.py context            the team's shared picture (_desk/CONTEXT.md): goals, newest decisions, gaps
    python3 /workspace/_desk/bin/ask.py withdraw <id> --reason "..."
    python3 /workspace/_desk/bin/ask.py check <file.json>  validate without writing
    python3 /workspace/_desk/bin/ask.py term new <term.json>   add or improve a glossary term (rules: ask.py rules)
    python3 /workspace/_desk/bin/ask.py term check <term.json> / term list

Agents write only through this script: one JSON file per question in _desk/questions/<agent>/<id>.json.
The owner answers in Consilium. The Desk appends answers to _desk/answers/<agent>.jsonl and never edits a
question except its status. `ask.py rules` and `ask.py schema` are the contract. Standard library only (Python 3.8+).

This file is also the Desk's own validator (server/ask.py); the copy in _desk/bin is rewritten from it.
"""
import argparse, json, os, re, sys, time
from datetime import date, datetime, timezone

SCHEMA = 'desk-question/1'
ANSWER_SCHEMA = 'desk-answer/1'
TYPES = ('choice', 'multi', 'yes_no', 'number', 'money', 'date', 'text', 'file')
PRIORITIES = ('high', 'normal', 'low')
KINDS = ('decision', 'fact', 'goal')
STATUSES = ('open', 'answered', 'later', 'withdrawn')
FIELDS = {'schema', 'id', 'agent', 'asked_at', 'due', 'priority', 'question', 'why', 'blocks', 'decision', 'plan', 'kind',
          'type', 'options', 'recommend', 'reason', 'default', 'evidence', 'answer_format', 'match', 'min', 'max', 'unit',
          'currency', 'status', 'status_at', 'withdrawn_reason', 'answered_at', 'later_until'}
OPTION_FIELDS = {'key', 'label', 'effect', 'recommended', 'decides'}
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
ID_RX = re.compile(r'^[a-z0-9][a-z0-9-]{2,90}$')
AGENT_RX = re.compile(r'^[a-z0-9_-]{1,40}$')
DATE_RX = re.compile(r'^\d{4}-\d{2}-\d{2}$')
SECONDS = {'yes_no': 8, 'choice': 15, 'multi': 25, 'number': 20, 'money': 20, 'date': 20, 'text': 60, 'file': 60}


def _date_ok(s):
    if not isinstance(s, str) or not DATE_RX.match(s):
        return False
    try:
        date.fromisoformat(s)
        return True
    except ValueError:
        return False


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def value_errors(q, v, what):
    """Is v a well-formed value for this question's type? (used for recommend, default and answers)"""
    t, keys = q.get('type'), [o.get('key') for o in q.get('options') or [] if isinstance(o, dict)]
    if t == 'choice':
        return [] if v in keys else [f'{what} must be one of the option keys {keys}']
    if t == 'multi':
        return [] if isinstance(v, list) and v and all(x in keys for x in v) and len(set(v)) == len(v) else [f'{what} must be a list of option keys {keys}']
    if t == 'yes_no':
        return [] if v in ('yes', 'no') else [f'{what} must be "yes" or "no"']
    if t in ('number', 'money'):
        if not _num(v):
            return [f'{what} must be a number']
        if _num(q.get('min')) and v < q['min'] or _num(q.get('max')) and v > q['max']:
            return [f'{what} is outside min/max']
        return []
    if t == 'date':
        return [] if _date_ok(v) else [f'{what} must be a date YYYY-MM-DD']
    if t in ('text', 'file'):
        return [] if isinstance(v, str) and v.strip() else [f'{what} must be non-empty text']
    return []


def validate(q, agent=None, fid=None):
    """Every reason this question can't be read, in plain words. Empty list = valid. Deterministic: no guessing."""
    if not isinstance(q, dict):
        return ['the file is not a JSON object']
    e = []
    extra = sorted(k for k in q if k not in FIELDS and not k.startswith('x_'))
    if extra:
        e.append('unknown fields: ' + ', '.join(extra) + ' (put your own notes in fields starting with x_)')
    if q.get('schema') != SCHEMA:
        e.append(f'schema must be "{SCHEMA}"')
    if not isinstance(q.get('id'), str) or not ID_RX.match(q['id']):
        e.append('id must be lowercase letters, digits and dashes (3-91 characters)')
    elif fid is not None and q['id'] != fid:
        e.append(f'id "{q["id"]}" does not match the file name "{fid}.json"')
    if not isinstance(q.get('agent'), str) or not AGENT_RX.match(q['agent']):
        e.append('agent must be the asking agent\'s id')
    elif agent is not None and q['agent'] != agent:
        e.append(f'agent "{q["agent"]}" does not match its folder "{agent}"')
    try:
        datetime.fromisoformat(str(q.get('asked_at')))
    except ValueError:
        e.append('asked_at must be an ISO date-time')
    if q.get('due') is not None and not _date_ok(q['due']):
        e.append('due must be YYYY-MM-DD or null')
    if q.get('priority', 'normal') not in PRIORITIES:
        e.append(f'priority must be one of {PRIORITIES}')
    for k, lo, hi in (('question', 8, 300), ('why', 8, 600), ('answer_format', 8, 600), ('reason', 4, 600)):
        v = q.get(k)
        if not isinstance(v, str) or not (lo <= len(v.strip()) <= hi):
            e.append(f'{k} must be text, {lo}-{hi} characters')
    if isinstance(q.get('question'), str) and '\n' in q['question']:
        e.append('question must be one line: one decision per question')
    if not isinstance(q.get('blocks', []), list) or not all(isinstance(x, str) and x for x in q.get('blocks', [])):
        e.append('blocks must be a list of plan ids (gates, decisions, milestones, streams)')
    if q.get('decision') is not None:
        if not isinstance(q['decision'], str) or not q['decision']:
            e.append('decision must be a plan decision id like "D1", or null')
        if not isinstance(q.get('plan'), str) or not re.match(r'^[A-Za-z0-9_.-]+$', q.get('plan') or ''):
            e.append('plan (the project folder holding plan.json, e.g. "shop") is required with decision')
    if q.get('kind', 'decision') not in KINDS:
        e.append(f'kind must be one of {KINDS}')
    t = q.get('type')
    if t not in TYPES:
        e.append(f'type must be one of {TYPES}')
    opts = q.get('options')
    if t in ('choice', 'multi'):
        if not isinstance(opts, list) or not 2 <= len(opts) <= 9:
            e.append('choice and multi need 2-9 options')
        else:
            seen = set()
            for i, o in enumerate(opts):
                if not isinstance(o, dict):
                    e.append(f'option {i + 1} must be an object'); continue
                bad = sorted(k for k in o if k not in OPTION_FIELDS)
                if bad:
                    e.append(f'option {i + 1} has unknown fields: {", ".join(bad)}')
                if not isinstance(o.get('key'), str) or not re.match(r'^[a-z0-9_-]{1,24}$', o.get('key') or ''):
                    e.append(f'option {i + 1} needs a key (lowercase, e.g. "a")')
                elif o['key'] in seen:
                    e.append(f'option key "{o["key"]}" is used twice')
                else:
                    seen.add(o['key'])
                if not isinstance(o.get('label'), str) or not 1 <= len(o['label'].strip()) <= 120:
                    e.append(f'option {i + 1} needs a label (1-120 characters)')
                if o.get('effect') is not None and not isinstance(o.get('effect'), str):
                    e.append(f'option {i + 1} effect must be text')
                if o.get('decides') is not None and not isinstance(o.get('decides'), bool):
                    e.append(f'option {i + 1} decides must be true or false')
    elif opts not in (None, []):
        e.append(f'options only belong to choice and multi questions, not {t}')
    if 'recommend' not in q:
        e.append('recommend is required: your recommended answer, or null when only the owner can know (say why in reason)')
    elif q['recommend'] is not None and t in TYPES:
        e += value_errors(q, q['recommend'], 'recommend')
    if q.get('default') is not None and t in TYPES:
        e += value_errors(q, q['default'], 'default')
    for k in ('min', 'max'):
        if q.get(k) is not None and (not _num(q[k]) or t not in ('number', 'money')):
            e.append(f'{k} only belongs to number and money questions, as a number')
    if q.get('unit') is not None and not isinstance(q['unit'], str):
        e.append('unit must be text')
    ev = q.get('evidence', [])
    if not isinstance(ev, list) or not all(isinstance(x, str) and x and '..' not in x.split('/') for x in ev):
        e.append('evidence must be a list of workspace paths (e.g. "shop/REPORTS/x.md")')
    if q.get('match') is not None:
        try:
            re.compile(q['match'])
        except (re.error, TypeError):
            e.append('match must be a valid regular expression')
    if q.get('status', 'open') not in STATUSES:
        e.append(f'status must be one of {STATUSES}')
    return e


def norm_path(p):
    p = str(p).strip()
    return p[len(MOUNT) + 1:] if p.startswith(MOUNT + '/') else p.lstrip('/')


# ---------------------------------------------------------------- the command line (agents)
def _root():
    for c in (os.environ.get('DESK_WORKSPACE'), MOUNT):
        if c and os.path.isdir(os.path.join(c, '_desk')):
            return c
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # <ws>/_desk/bin/ask.py
    return here


def _only_plan():
    """The project folder to assume when a question names none: the only one that holds a plan.json."""
    r = _root()
    found = [d for d in sorted(os.listdir(r)) if os.path.isfile(os.path.join(r, d, 'plan.json'))]
    return found[0] if len(found) == 1 else None


def _whoami(given):
    if given:
        return given
    if os.environ.get('DESK_AGENT'):
        return os.environ['DESK_AGENT']
    try:      # inside a Hermes sandbox: the profile folders mounted into it name the agent
        found = set(re.findall(r'/\.hermes/profiles/([a-z0-9_-]+)/', open('/proc/self/mountinfo').read()))
        if len(found) == 1:
            return found.pop()
    except OSError:
        pass
    sys.exit('ask.py: who is asking? Pass --agent <your id> (for example --agent research).')


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')


def _slug(s):
    s = re.sub(r'[^a-z0-9]+', '-', s.lower()).strip('-')
    return '-'.join(s.split('-')[:6])[:48].strip('-') or 'q'


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=1, ensure_ascii=False)
        f.write('\n')
    os.replace(tmp, path)


def _qdir(root, agent):
    return os.path.join(root, '_desk', 'questions', agent)


def _all_questions(root):
    out = {}
    base = os.path.join(root, '_desk', 'questions')
    for ag in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        d = os.path.join(base, ag)
        for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if f.endswith('.json'):
                try:
                    out[f[:-5]] = (ag, json.load(open(os.path.join(d, f))))
                except (OSError, ValueError):
                    pass
    return out


def _parse_value(q, s):
    """A command-line string as the question's value type."""
    if s is None:
        return None
    t = q.get('type')
    if t == 'multi':
        return [x.strip() for x in s.split(',') if x.strip()]
    if t in ('number', 'money'):
        try:
            return float(s) if '.' in s else int(s)
        except ValueError:
            return s
    if t == 'yes_no':
        return s.strip().lower()
    return s


def cmd_new(a):
    root = _root()
    if a.json:
        q = json.load(sys.stdin if a.json == '-' else open(a.json))
        if a.agent:
            q['agent'] = a.agent
        if not q.get('agent'):
            q['agent'] = _whoami(None)
    else:
        q = {'type': a.type, 'question': a.question, 'why': a.why, 'answer_format': a.answer_format, 'reason': a.reason,
             'blocks': [b for x in a.blocks or [] for b in x.split(',') if b], 'evidence': a.evidence or [],
             'priority': a.priority, 'due': a.due, 'agent': _whoami(a.agent)}
        if a.decision:
            q['decision'], q['plan'] = a.decision, a.plan or DEFAULT_PLAN or _only_plan()
        elif a.plan:
            q['plan'] = a.plan
        if a.kind:
            q['kind'] = a.kind
        if a.match:
            q['match'] = a.match
        for k in ('min', 'max'):
            if getattr(a, k) is not None:
                q[k] = getattr(a, k)
        if a.unit:
            q['unit'] = a.unit
        if a.option:
            q['options'] = []
            for i, o in enumerate(a.option):
                label, _, effect = o.partition('|')
                q['options'].append({'key': 'abcdefghi'[i], 'label': label.strip(), **({'effect': effect.strip()} if effect.strip() else {})})
        q['recommend'] = _parse_value(q, a.recommend)
        if a.default is not None:
            q['default'] = _parse_value(q, a.default)
        if q.get('type') in ('choice', 'multi') and q['recommend'] is not None:
            rec = q['recommend'] if isinstance(q['recommend'], list) else [q['recommend']]
            for o in q.get('options', []):
                if o['key'] in rec:
                    o['recommended'] = True
    q['schema'] = SCHEMA
    q.setdefault('asked_at', _now())
    q.setdefault('priority', 'normal')
    q.setdefault('blocks', [])
    q.setdefault('evidence', [])
    q.setdefault('due', None)
    q['evidence'] = [norm_path(p) for p in q.get('evidence') or []]
    q['status'] = 'open'
    agent = q.get('agent')
    if not q.get('id') and isinstance(q.get('question'), str) and agent:
        base = f"{agent}-{date.today():%Y%m%d}-{_slug(q['question'])}"
        q['id'], n = base, 2
        while q['id'] in _all_questions(root):
            q['id'], n = f'{base}-{n}', n + 1
    errs = validate(q, fid=q.get('id'))
    if not errs and q['id'] in _all_questions(root):
        errs.append(f'id "{q["id"]}" is already used')
    if not errs:
        same = [i for i, (ag, x) in _all_questions(root).items() if x.get('status', 'open') == 'open'
                and re.sub(r'\W+', ' ', str(x.get('question', ''))).strip().lower() == re.sub(r'\W+', ' ', q['question']).strip().lower()]
        if same:
            errs.append(f'the same question is already open: {same[0]}')
    missing = [p for p in q['evidence'] if not os.path.exists(os.path.join(root, p))]
    errs += [f'evidence not found in the workspace: {p}' for p in missing]
    if not errs:
        errs += ask_errors(root, q)
    if errs:
        print('NOT WRITTEN. Fix these and run it again:', file=sys.stderr)
        for x in errs:
            print('  - ' + x, file=sys.stderr)
        sys.exit(2)
    if a.dry_run:
        print(json.dumps(q, indent=1, ensure_ascii=False))
        return
    _write_json(os.path.join(_qdir(root, agent), q['id'] + '.json'), q)
    print(q['id'])


def unread(root, agent):
    """How many answer events this agent has not read yet."""
    seen = 0
    for f in (os.path.join(root, '_desk', 'answers', '.seen', agent), os.path.join(_qdir(root, agent), '.seen')):
        try:
            seen = int(open(f).read().strip() or 0)
            break
        except (OSError, ValueError):
            continue
    return max(0, len(_events(root, agent)) - seen)


def ask_errors(root, q):
    """Reasons not to put this question in the owner's queue that the file alone can't show (the rules in `ask.py rules`)."""
    e = []
    n = unread(root, q['agent'])
    if n:
        e.append(f'you have {n} unread answer(s): run `ask.py answers` first, then ask only what is still open')
    if q.get('recommend') is not None and not q['evidence'] and q.get('kind', 'decision') == 'decision':
        e.append('a recommendation needs the evidence it rests on: add --evidence <workspace path> (or recommend nothing and say why only the owner can know)')
    if q.get('decision'):
        try:
            with open(os.path.join(root, q['plan'], 'plan.json')) as f:
                ds = {d.get('id'): d for d in json.load(f).get('decisions', [])}
        except (OSError, ValueError):
            ds = None
        if ds is not None and q['decision'] not in ds:
            e.append(f'{q["plan"]}/plan.json has no decision {q["decision"]} (it has {", ".join(sorted(map(str, ds)))})')
        elif ds and ds[q['decision']].get('status') == 'decided':
            e.append(f'{q["decision"]} was decided on {ds[q["decision"]].get("decided")}: read {q["plan"]}/DECISIONS.md instead of asking again')
    return e


RULES = '''What ask.py refuses by itself (so you don't have to remember it):
  a question with unread answers waiting, an unknown or already-decided --decision, a recommendation with no
  evidence, evidence paths that don't exist, a duplicate of an open question, anything outside the schema.

What only you can judge:
  1. One decision per question. Two things to decide are two questions (several may share one --decision).
  2. Recommend the answer you would pick, with a one-line reason from your reports. Recommend nothing only
     when the owner alone can know (a fact about them), and say so in --reason.
  3. Don't ask what the files already answer (STATUS, DECISIONS, plan.json), and don't invent options your
     reports don't support. Unsure what the options are: --type text.
  4. Withdraw a question the moment it is moot.
  5. An UNDONE line in `ask.py answers` means the owner took an answer back: treat the question as open.
  6. The owner's answer to a plan decision is logged in DECISIONS.md and plan.json by the Desk. Never write an
     answer, DECISIONS entry or plan status for them; do update STATUS and the rest of the plan.

Glossary terms (`ask.py term new term.json`; the owner highlights a word in Consilium and learns it):
  `term check` refuses a number or quote that is not in the source files, and anything outside the schema.
  Yours to judge: teach, don't define (a question that makes them think, a hint, then 2-6 short
  first-principles steps); say why it matters to us and link the plan ids; plain words; when a report
  changes a fact, improve the term under the same id.
'''

FIELD_NOTES = {
    'id': 'lowercase, digits, dashes; equals the file name (picked for you)', 'agent': 'who asks', 'asked_at': 'ISO date-time (set for you)',
    'due': 'YYYY-MM-DD the answer is needed by, or null', 'priority': ' / '.join(PRIORITIES) + ' (high only for a real deadline or a blocker)',
    'question': 'one line', 'why': 'what it unblocks', 'blocks': 'plan.json ids it holds up: gates, decisions, milestones, streams',
    'decision': 'the plan.json decision it settles (D1)', 'plan': 'the project folder that holds plan.json', 'kind': ' / '.join(KINDS) + ' (fact and goal are not logged as decisions)',
    'type': ' / '.join(TYPES), 'options': 'choice/multi only: [{key, label, effect, recommended?, decides?}]; decides: false for an option that is not a decision',
    'recommend': 'choice: an option key; multi: keys; yes_no: yes/no; number/money: a number; date: YYYY-MM-DD; text: the words; or null',
    'reason': 'one line: why you recommend it', 'default': "what you'll assume if no answer comes, or null", 'evidence': 'workspace paths (must exist)',
    'answer_format': "what you'll do with each answer", 'match': 'regex: Needs-you lines this question replaces', 'min': 'number/money only',
    'max': 'number/money only', 'unit': 'number/money only', 'status': ' / '.join(STATUSES) + ' (the Desk sets all but withdrawn)',
}


def cmd_rules(a):
    print(RULES)


def cmd_schema(a):
    print(f'{SCHEMA}: one JSON object per question. Fields starting with x_ are your own notes; anything else is rejected.')
    for k in sorted(FIELDS - {'schema', 'status_at', 'withdrawn_reason', 'answered_at', 'later_until', 'currency'}, key=lambda k: list(FIELD_NOTES).index(k) if k in FIELD_NOTES else 99):
        print(f'  {k:14} {FIELD_NOTES.get(k, "")}')
    print(f'\n{ANSWER_SCHEMA} (written by the Desk only, append-only, _desk/answers/<agent>.jsonl):')
    print('  {event: answer | later | undo, id, agent, question, answer, label, note, at, logged}')
    print(f'\n{TERM_SCHEMA} (a glossary term): ' + ', '.join(sorted(TERM_FIELDS)))
    print('  sources: [{path, line, q: exact quote, tag: ' + ' | '.join(TAGS) + '}]; check: {q, a}; plan: ids like A, D3, M07, stream:<id>')


def _events(root, agent):
    try:
        lines = open(os.path.join(root, '_desk', 'answers', agent + '.jsonl')).read().splitlines()
    except OSError:
        return []
    out = []
    for l in lines:
        try:
            out.append(json.loads(l))
        except ValueError:
            out.append(None)          # keep line numbers stable
    return out


def _show_event(e, qs):
    ag, q = qs.get(e.get('id'), (None, {}))
    when = e.get('at', '')
    if e.get('event') == 'undo':
        return f"UNDONE {e['id']}  ({when})\n  The owner took that back. The question is open again; do not act on an earlier answer to it.\n"
    if e.get('event') == 'recorded':
        return f"RECORDED {e['id']}  ({when})\n  The owner's earlier answer is now also in: {'; '.join(e.get('logged') or [])}\n"
    if e.get('event') == 'later':
        return f"LATER {e['id']}  ({when})\n  The owner put it off until {e.get('until', 'later')}. It is still open.\n"
    lines = [f"ANSWER {e['id']}  ({when})", f"  Q: {e.get('question') or q.get('question', '')}", f"  A: {e.get('label') or json.dumps(e.get('answer'), ensure_ascii=False)}"]
    if e.get('note'):
        lines.append(f"  Note from the owner: {e['note']}")
    if e.get('logged'):
        lines.append(f"  Recorded: {'; '.join(e['logged'])}")
    if q.get('answer_format'):
        lines.append(f"  You said you would: {q['answer_format']}")
    return '\n'.join(lines) + '\n'


def cmd_answers(a):
    root, agent = _root(), _whoami(a.agent)
    ev, qs = _events(root, agent), _all_questions(root)
    seen_f = os.path.join(root, '_desk', 'answers', '.seen', agent)       # the gap check reads this: unread for 48h is a gap
    seen = 0
    for f in (seen_f, os.path.join(_qdir(root, agent), '.seen')):
        try:
            seen = int(open(f).read().strip() or 0)
            break
        except (OSError, ValueError):
            continue
    if not a.json:
        print(FIRST + '\n')
    if a.all:
        last = {}
        for e in ev:
            if e and e.get('event') in ('answer', 'later', 'undo'):
                last[e['id']] = e
        pick = [e for e in last.values() if e.get('event') == 'answer']
    else:
        pick = [e for e in ev[seen:] if e]
    if a.since:
        pick = [e for e in pick if str(e.get('at', '')) >= a.since]
    if a.json:
        print(json.dumps(pick, indent=1, ensure_ascii=False))
    elif not pick:
        print('No new answers.' if not a.all else 'No answers yet.')
    else:
        for e in pick:
            print(_show_event(e, qs))
    if not a.all and not a.peek and len(ev) > seen:
        os.makedirs(os.path.dirname(seen_f), exist_ok=True)
        with open(seen_f + '.tmp', 'w') as f:
            f.write(str(len(ev)))
        os.replace(seen_f + '.tmp', seen_f)


FIRST = (f'Before you act on any answer: read {MOUNT}/_desk/CONTEXT.md and your project\'s BRIEF.md if it has one (goals, newest decisions, '
         'open questions, gaps). Run `ask.py context` to rebuild CONTEXT.md from the record. The record wins over memory.')


def cmd_context(a):
    root = _root()
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        import context as CX
    except ImportError:
        sys.exit('ask.py: context.py is missing beside ask.py; read _desk/CONTEXT.md in the workspace instead.')
    print(CX.write(root))
    g = CX.gaps(root)
    if g:
        print(f'{len(g)} GAP(S): fix or flag them today (see "Gaps" above).', file=sys.stderr)
        sys.exit(1)


def cmd_list(a):
    root, agent = _root(), _whoami(a.agent)
    rows = [(i, q) for i, (ag, q) in _all_questions(root).items() if ag == agent]
    if not rows:
        print('You have no questions.')
    for i, q in sorted(rows, key=lambda r: r[1].get('asked_at', '')):
        st = q.get('status', 'open')
        if a.open and st not in ('open', 'later'):
            continue
        print(f"{st:9} {i}  {q.get('question', '')}")


def cmd_withdraw(a):
    root, agent = _root(), _whoami(a.agent)
    p = os.path.join(_qdir(root, agent), a.id + '.json')
    try:
        q = json.load(open(p))
    except (OSError, ValueError):
        sys.exit(f'ask.py: no question {a.id} of yours')
    q['status'], q['status_at'] = 'withdrawn', _now()
    if a.reason:
        q['withdrawn_reason'] = a.reason
    _write_json(p, q)
    print(f'withdrawn {a.id}')


def cmd_check(a):
    q = json.load(sys.stdin if a.file == '-' else open(a.file))
    errs = validate(q)
    print('valid' if not errs else '\n'.join('  - ' + x for x in errs))
    sys.exit(0 if not errs else 2)


# ---------------------------------------------------------------- glossary terms (the "learn this" helper)
TERM_SCHEMA = 'desk-term/1'
TERM_FIELDS = {'schema', 'id', 'term', 'aliases', 'plain', 'question', 'hint', 'answer', 'simpler', 'deeper', 'why', 'plan',
               'check', 'sources', 'added_by', 'added_at', 'updated_at'}
TAGS = ('Verified', 'Estimate', 'Quote-needed', 'Inferred', 'Decided')
PLAN_REF_RX = re.compile(r'^([A-F]|D\d{1,2}|M\d{2}|C\d{1,2}|E\d|stream:[a-z0-9-]{2,40})$')
NUM_RX = re.compile(r'(?<![A-Za-z\d.,])\d[\d,]*(?:\.\d+)?')   # not ids like M07 or D12


def squash(t):
    """Whitespace, quotes, dashes and markdown emphasis flattened, so a quote matches the file it came from."""
    t = str(t).replace('’', "'").replace('‘', "'").replace('“', '"').replace('”', '"')
    t = t.replace('–', '-').replace('—', '-').replace(' ', ' ').replace('**', '').replace('`', '')
    return re.sub(r'\s+', ' ', t).strip().lower()


def numbers_in(text):
    """The numbers a reader would check: two digits or more (single digits are steps and counts)."""
    out = []
    for m in NUM_RX.findall(str(text)):
        n = m.replace(',', '').rstrip('.')
        if len(n.replace('.', '')) >= 2 and n not in out:
            out.append(n)
    return out


def numbers_missing(text, context):
    have = set(numbers_in(context)) | {x.split('.')[0] for x in numbers_in(context)}
    return [n for n in numbers_in(text) if n not in have and n.rstrip('0').rstrip('.') not in have]


def steps_errors(t, where='explanation'):
    """The Socratic steps, shared by glossary terms and generated explanations."""
    e = []
    def txt(k, lim, req=True):
        v = t.get(k)
        if v in (None, '') and not req:
            return
        if not isinstance(v, str) or not v.strip():
            e.append(f'"{k}" is required: {where}')
        elif len(v) > lim:
            e.append(f'"{k}" is too long ({len(v)} characters, at most {lim}); keep each step short')
    txt('question', 260); txt('hint', 280); txt('simpler', 360); txt('why', 480)
    for k, lo, hi in (('answer', 2, 6), ('deeper', 1, 4)):
        v = t.get(k)
        if not isinstance(v, list) or not (lo <= len(v) <= hi) or not all(isinstance(x, str) and x.strip() and len(x) <= 320 for x in v):
            e.append(f'"{k}" must be a list of {lo} to {hi} short steps (each at most 320 characters)')
    c = t.get('check')
    if not isinstance(c, dict) or not str(c.get('q', '')).strip() or not str(c.get('a', '')).strip():
        e.append('"check" must be {"q": a short question, "a": its answer}')
    elif len(c['q']) > 260 or len(c['a']) > 360:
        e.append('"check" is too long')
    if '?' not in str(t.get('question', '')):
        e.append('"question" must be a question that makes the reader think (end it with ?)')
    pl = t.get('plan', [])
    if not isinstance(pl, list) or any(not isinstance(x, str) or not PLAN_REF_RX.match(x) for x in pl):
        e.append('"plan" must be a list of plan ids: a gate A-F, a decision D1, a milestone M07, a conflict C1, or stream:<id>')
    return e


def _file_text(root, path):
    try:
        return open(os.path.join(root, norm_path(path)), encoding='utf-8', errors='replace').read()
    except OSError:
        return None


def validate_term(t, root=None, fid=None):
    """Plain-language errors for one glossary file. Quotes must be in their files; numbers must be in the sources."""
    root = root or _root()
    if not isinstance(t, dict):
        return ['The file is not a JSON object.']
    e = []
    if t.get('schema') != TERM_SCHEMA:
        e.append(f'"schema" must be "{TERM_SCHEMA}"')
    extra = [k for k in t if k not in TERM_FIELDS and not k.startswith('x_')]
    if extra:
        e.append('Unknown fields: ' + ', '.join(extra) + ' (custom fields start with x_)')
    if not isinstance(t.get('id'), str) or not ID_RX.match(t['id']):
        e.append('"id" must be lowercase letters, digits and dashes')
    elif fid and fid != t['id']:
        e.append(f'The file name ({fid}.json) must match the id ({t["id"]})')
    if not isinstance(t.get('term'), str) or not (1 <= len(t['term'].strip()) <= 80):
        e.append('"term" is required (at most 80 characters)')
    al = t.get('aliases', [])
    if not isinstance(al, list) or any(not isinstance(x, str) or not x.strip() or len(x) > 80 for x in al):
        e.append('"aliases" must be a list of short strings')
    if not isinstance(t.get('plain'), str) or not t['plain'].strip() or len(t['plain']) > 240:
        e.append('"plain" is required: one sentence, at most 240 characters')
    e += steps_errors(t, 'a glossary term')
    src = t.get('sources')
    ctx = []
    if not isinstance(src, list) or not src:
        e.append('"sources" needs at least one {path, line, q, tag}: where the reports say this')
    else:
        for i, s in enumerate(src, 1):
            if not isinstance(s, dict) or not s.get('path') or not s.get('q'):
                e.append(f'source {i}: needs "path" and "q" (an exact quote from that file)'); continue
            if s.get('tag') not in TAGS:
                e.append(f'source {i}: "tag" must be one of ' + ', '.join(TAGS))
            if '..' in str(s['path']).split('/'):
                e.append(f'source {i}: the path may not contain ..'); continue
            body = _file_text(root, s['path'])
            if body is None:
                e.append(f'source {i}: {s["path"]} does not exist'); continue
            ctx.append(body)
            if squash(s['q']) not in squash(body):
                e.append(f'source {i}: the quote is not in {s["path"]} (copy it exactly)')
            if s.get('line') is not None and (not isinstance(s['line'], int) or s['line'] < 1):
                e.append(f'source {i}: "line" must be a line number')
    if ctx:
        said = ' '.join(str(t.get(k, '')) for k in ('plain', 'question', 'hint', 'simpler', 'why'))
        said += ' ' + ' '.join(t.get('answer') or []) + ' ' + ' '.join(t.get('deeper') or []) + ' ' + json.dumps(t.get('check', {}))
        miss = numbers_missing(said, '\n'.join(ctx) + ' ' + t.get('term', '') + ' ' + ' '.join(al if isinstance(al, list) else []))
        if miss:
            e.append('These numbers are not in the source files: ' + ', '.join(miss) + ' (never invent numbers; quote the file that has them)')
    return e


def _glossary(root):
    out = {}
    d = os.path.join(root, '_desk', 'glossary')
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if f.endswith('.json'):
            try:
                out[f[:-5]] = json.load(open(os.path.join(d, f)))
            except (OSError, ValueError):
                pass
    return out


def cmd_term(a):
    root = _root()
    if a.action == 'list':
        for k, t in _glossary(root).items():
            print(f'{k:28} {t.get("term", "")}' + (f'  (also: {", ".join(t.get("aliases", []))})' if t.get('aliases') else ''))
        return
    if not a.file:
        sys.exit('ask.py term ' + a.action + ': give a JSON file (or - for stdin)')
    t = json.load(sys.stdin if a.file == '-' else open(a.file))
    if isinstance(t, dict):
        t.setdefault('schema', TERM_SCHEMA)
        if not t.get('id') and t.get('term'):
            t['id'] = _slug(t['term'])
        if a.action == 'new':
            t.setdefault('added_by', _whoami(a.agent)); t.setdefault('added_at', date.today().isoformat())
    errs = validate_term(t, root)
    if isinstance(t, dict) and not errs:
        names = {squash(x) for x in [t['term']] + list(t.get('aliases', []))}
        for k, o in _glossary(root).items():
            if k != t['id'] and names & {squash(x) for x in [o.get('term', '')] + list(o.get('aliases', []))}:
                errs.append(f'"{o.get("term")}" ({k}) already uses one of these names; improve that file instead (same id)')
    if errs:
        print('Not written. Fix these:\n' + '\n'.join('  - ' + x for x in errs)); sys.exit(2)
    if a.action == 'check':
        print('valid'); return
    path = os.path.join(root, '_desk', 'glossary', t['id'] + '.json')
    if os.path.exists(path):
        t['updated_at'] = date.today().isoformat()
    _write_json(path, t)
    print('written: _desk/glossary/' + t['id'] + '.json')


def main(argv=None):
    p = argparse.ArgumentParser(prog='ask.py', formatter_class=argparse.RawDescriptionHelpFormatter,
                                description='Ask your owner a question through Consilium, and read the answers.\n\n' + __doc__.split('\n\n')[1],
                                epilog='`ask.py rules`: what makes a good question. `ask.py schema`: every field.')
    p.add_argument('--agent', help='your agent id (found automatically inside a Hermes sandbox)')
    sub = p.add_subparsers(dest='cmd', required=True)
    n = sub.add_parser('new', help='ask a question')
    n.add_argument('--json', help='a JSON file (or - for stdin) holding the whole question')
    n.add_argument('--type', choices=TYPES)
    n.add_argument('--question'); n.add_argument('--why'); n.add_argument('--answer-format', dest='answer_format')
    n.add_argument('--option', action='append', help='"Label | what happens if the owner picks it" (keys a, b, c... in order)')
    n.add_argument('--recommend', help='your recommended answer: an option key (a), keys a,c for multi, yes/no, a number, a date, or text')
    n.add_argument('--reason', help='one line: why you recommend it (or why only the owner can know)')
    n.add_argument('--default', help='what you will assume if no answer comes')
    n.add_argument('--blocks', nargs='*', help='plan ids this holds up: D1 A M07 ...')
    n.add_argument('--decision', help='the plan.json decision this settles (D1...)'); n.add_argument('--plan', help='the project folder holding plan.json (required with --decision unless the Desk sets a default)')
    n.add_argument('--kind', choices=KINDS, help='decision (default), fact (something only the owner knows) or goal (a target the owner sets)')
    n.add_argument('--due', help='YYYY-MM-DD'); n.add_argument('--priority', choices=PRIORITIES, default='normal')
    n.add_argument('--evidence', action='append', help='a workspace path backing it (repeat)')
    n.add_argument('--match', help='regex: Needs-you lines this question replaces')
    n.add_argument('--min', type=float); n.add_argument('--max', type=float); n.add_argument('--unit')
    n.add_argument('--dry-run', action='store_true')
    n.add_argument('--agent', dest='agent_n', help=argparse.SUPPRESS)
    s = sub.add_parser('answers', help='new answers (since you last looked)')
    s.add_argument('--all', action='store_true'); s.add_argument('--since'); s.add_argument('--json', action='store_true')
    s.add_argument('--peek', action='store_true', help='show without marking as read')
    s.add_argument('--agent', dest='agent_n', help=argparse.SUPPRESS)
    l = sub.add_parser('list', help='your questions'); l.add_argument('--open', action='store_true'); l.add_argument('--agent', dest='agent_n', help=argparse.SUPPRESS)
    w = sub.add_parser('withdraw', help='take a question back when it no longer matters'); w.add_argument('id'); w.add_argument('--reason')
    w.add_argument('--agent', dest='agent_n', help=argparse.SUPPRESS)
    c = sub.add_parser('check', help='validate a question file without writing it'); c.add_argument('file')
    sub.add_parser('context', help="rebuild and print the team's shared picture (_desk/CONTEXT.md)")
    sub.add_parser('rules', help='what makes a good question (what the script cannot check for you)')
    sub.add_parser('schema', help='every field of a question, and the shape of an answer')
    t = sub.add_parser('term', help='add or improve a glossary term for the "learn this" helper (rules: ask.py rules)')
    t.add_argument('action', choices=('new', 'check', 'list')); t.add_argument('file', nargs='?')
    t.add_argument('--agent', dest='agent_n', help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    a.agent = getattr(a, 'agent_n', None) or a.agent
    {'new': cmd_new, 'answers': cmd_answers, 'list': cmd_list, 'withdraw': cmd_withdraw, 'check': cmd_check, 'term': cmd_term, 'context': cmd_context,
     'rules': cmd_rules, 'schema': cmd_schema}[a.cmd](a)


if __name__ == '__main__':
    main()
