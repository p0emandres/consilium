"""The desk: one page that says what the agents have done, what they made, and what is waiting on their owner.

Read-only. Everything comes from files the agents already keep:
  - their shared workspace (the folder Hermes mounts at /workspace in the sandbox): documents, lead lists, drafts,
    and the notes they write for their owner (STATUS.md / TODO.md and the like);
  - Hermes' own stores: which folders each agent works in (from the paths in its tool calls), its scheduled jobs,
    and what each scheduled run reported.
Who owns a folder is worked out, not configured, so a new agent or a new project shows up by itself.
"""
import csv, html, io, json, os, re, sqlite3, subprocess, threading, time, urllib.request
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import consilium_config as C

HOME = Path.home()
HERMES = C.HERMES
OW = C.owner_words()          # the owner as the agents' notes name them: "Owner: <name>", "Needs <name>", or just "you"
INBOX = HERMES / 'inbox'
SKIP_TOP = {'.local', '.home', '.xurl', 'bin', 'inbox', 'tmp', '_desk'}
SKIP_DIRS = {'raw', 'scripts', '__pycache__', 'node_modules', '.git', 'cache', '.cache', 'venv', '.venv'}
DOC_EXT = {'.pdf': 'pdf', '.html': 'page', '.htm': 'page', '.md': 'note', '.csv': 'table', '.docx': 'word', '.doc': 'word',
           '.xlsx': 'sheet', '.pptx': 'slides', '.png': 'image', '.jpg': 'image', '.jpeg': 'image', '.txt': 'text'}
MONTHS = {m: i + 1 for i, m in enumerate(['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'])}
WAIT_HEAD = re.compile(rf'waiting on {OW}|needs {OW}|for {OW}\b|{OW}(?:’s|\'s) (?:go|call|decision)|waiting on you|needs you|your (?:call|go|decision)|decisions? for you', re.I)
OWNER_IS = re.compile(rf'\b(?:{OW}|you)\b', re.I)
DONE_HEAD = re.compile(r'\b(done|closed|finished|shipped|complete[d]?)\b', re.I)


def workspace_root():
    """The agents' shared folder: the one named in the config, else the one Hermes mounts in their sandboxes."""
    if C.WORKSPACE:
        return Path(C.WORKSPACE).expanduser()
    for cfg in [HERMES / 'config.yaml', *sorted((HERMES / 'profiles').glob('*/config.yaml'))]:
        try:
            m = re.search(rf'-\s*(\S+):{re.escape(C.SANDBOX_MOUNT)}(?::rw|:ro)?\s*$', cfg.read_text(), re.M)
        except OSError:
            continue
        if m and Path(m.group(1)).is_dir():
            return Path(m.group(1))
    return HOME / 'hermes-workspace'


ROOT = workspace_root()


class Memo:
    def __init__(self, ttl):
        self.ttl, self.at, self.val = ttl, 0.0, None

    def get(self, make):
        if self.val is None or time.time() - self.at > self.ttl:
            self.val, self.at = make(), time.time()
        return self.val


def ro(db):
    return sqlite3.connect(f'file:{db}?mode=ro', uri=True, timeout=1)


def profile_dir(aid):
    return HERMES if aid == 'default' else HERMES / 'profiles' / aid


# ---------------------------------------------------------------- whose folder is whose
_owners = Memo(300)


def owners(agents):
    """{top-level workspace folder: agent id}, from how often each agent's tool calls name a path inside it."""
    def make():
        counts = defaultdict(Counter)
        for a in agents:
            if not a.get('db'):        # a seat without a Hermes store (Claude)
                continue
            try:
                c = ro(a['db'])
                for mount in {C.SANDBOX_MOUNT, str(ROOT)}:      # the path as the sandbox sees it, and as the Mac does
                    for (calls,) in c.execute("select tool_calls from messages where tool_calls like ?", (f'%{mount}/%',)):
                        for top in re.findall(re.escape(mount) + r'/([A-Za-z0-9_][A-Za-z0-9_.-]*?)(?=[/"\\\s.]|$)', calls or ''):
                            counts[top][a['id']] += 1
                c.close()
            except sqlite3.Error:
                pass
        out = {}
        for top, c in counts.items():
            if top in SKIP_TOP or not (ROOT / top).is_dir():
                continue
            aid, n = c.most_common(1)[0]
            if n >= 3 and n >= 0.6 * sum(c.values()):
                out[top] = aid
        ids = {a['id'] for a in agents}
        for top, aid in (C.get('folders') or {}).items():      # {"folder": "agent id"} in the config settles it outright
            if aid in ids and (ROOT / top).is_dir():
                out[top] = aid
        return out
    return _owners.get(make)


# ---------------------------------------------------------------- small readers
def rel(p):
    return str(p.relative_to(ROOT))


def read(p, limit=400_000):
    try:
        return p.read_text(errors='replace')[:limit]
    except OSError:
        return ''


def walk(top):
    for dp, dns, fns in os.walk(top):
        dns[:] = [d for d in dns if not d.startswith('.') and d not in SKIP_DIRS and not d.endswith('.frames')]
        for f in fns:
            if not f.startswith('.'):
                yield Path(dp) / f


def strip_md(s):
    s = re.sub(r'\*\*|__|`', '', s)
    s = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', s)
    return re.sub(r'\s+', ' ', s).strip()


def split_title(s):
    """'**Do the thing.** More words' -> ('Do the thing.', 'More words')."""
    m = re.match(r'\s*\*\*(.+?)\*\*\s*[—–:-]?\s*(.*)', s, re.S)
    if m and len(m.group(1)) < 200:
        return strip_md(m.group(1)), strip_md(m.group(2)).lstrip(',;: ')
    t = strip_md(s)
    cut = re.search(r'(?<=[.!?])\s', t[:180])
    return (t[:cut.start()], t[cut.end():]) if cut else (t[:180], t[180:])


def find_due(text, today):
    """The deadline a line names ('closes 11 December 2026', 'by about 10 Dec', 'by 2026-12-11'), or None."""
    best = None
    pats = [r'(\d{4})-(\d{2})-(\d{2})', r'(\d{1,2})(?:st|nd|rd|th)? (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?:,? (\d{4}))?',
            r'(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? (\d{1,2})(?:st|nd|rd|th)?(?:,? (\d{4}))?']
    for i, pat in enumerate(pats):
        for m in re.finditer(pat, text, re.I):
            before = text[max(0, m.start() - 28):m.start()].lower()
            if not re.search(r'\b(by|closes?|closing|deadline|before|due|until|no later than|opens?|on)\b', before):
                continue
            try:
                g = m.groups()
                if i == 0:
                    d = date(int(g[0]), int(g[1]), int(g[2]))
                elif i == 1:
                    d = date(int(g[2] or today.year), MONTHS[g[1][:3].lower()], int(g[0]))
                else:
                    d = date(int(g[2] or today.year), MONTHS[g[0][:3].lower()], int(g[1]))
            except (ValueError, KeyError):
                continue
            if d < today - timedelta(days=3):
                continue
            best = d if best is None or d < best else best
    return best


def md_items(lines, start, level):
    """Top-level list items under a heading at `level`, until the next heading of that level or higher."""
    items, cur = [], None
    for i in range(start, len(lines)):
        ln = lines[i]
        h = re.match(r'^(#+)\s', ln)
        if h and len(h.group(1)) <= level:
            break
        m = re.match(r'^(?:\d+[.)]|[-*])\s+(.*)', ln)
        if m:
            if cur:
                items.append(cur)
            cur = [i + 1, m.group(1)]
        elif cur and ln.startswith((' ', '\t')) and ln.strip():
            cur[1] += ' ' + ln.strip()
        elif h:
            if cur:
                items.append(cur)
            cur = None
    if cur:
        items.append(cur)
    return items


# ---------------------------------------------------------------- what the notes say
def note_files(top):
    return [p for p in walk(top) if p.suffix == '.md' and p.name.upper().startswith(('STATUS', 'TODO', 'NEXT', 'WAITING', 'INBOX', 'DECISIONS', 'PROGRESS', 'CONFIRM'))]


def scan_notes(aid, top, today, waiting, doing, done):
    for p in note_files(top):
        text = read(p)
        lines = text.splitlines()
        mt = p.stat().st_mtime
        for i, ln in enumerate(lines):
            h = re.match(r'^(#+)\s+(.*)', ln)
            if h and WAIT_HEAD.search(h.group(2)):
                for line_no, body in md_items(lines, i + 1, len(h.group(1))):
                    title, detail = split_title(body)
                    waiting.append({'agent': aid, 'kind': 'decide', 'title': title, 'detail': detail[:600], 'src': rel(p), 'line': line_no,
                                    'group': strip_md(h.group(2)), 'due': (find_due(body, today) or '') and str(find_due(body, today)), 'at': mt})
            elif h and DONE_HEAD.search(h.group(2)) and not WAIT_HEAD.search(h.group(2)) and len(h.group(1)) >= 2:
                items = md_items(lines, i + 1, len(h.group(1)))
                done.append({'agent': aid, 'title': strip_md(h.group(2)), 'detail': ' · '.join(split_title(b)[0] for _, b in items[:4])[:500],
                             'src': rel(p), 'line': i + 1, 'at': mt, 'kind': 'note'})
            c = re.match(r'^\s*[-*]\s+\[([ ?~xX])\]\s+(.*)', ln)
            if not c:
                continue
            mark, body = c.group(1), c.group(2)
            j = i + 1      # fold in the indented lines that belong to this item
            while j < len(lines) and lines[j].startswith(('  ', '\t')) and not re.match(r'^\s*[-*]\s+\[', lines[j]):
                body += ' ' + lines[j].strip()
                j += 1
            title, detail = split_title(body)
            owner = re.search(r'Owner:\s*([^.]+)', body)
            owner = owner.group(1).strip() if owner else ''
            section = next((strip_md(re.sub(r'^#+\s*', '', lines[k])) for k in range(i, -1, -1) if lines[k].startswith('#')), '')
            it = {'agent': aid, 'title': title, 'detail': re.sub(r'Owner:\s*[^.]+\.?\s*', '', detail)[:600], 'owner': owner, 'src': rel(p),
                  'line': i + 1, 'group': section, 'at': mt}
            due = find_due(body, today)
            if due:
                it['due'] = str(due)
            if mark in 'xX':
                done.append({**it, 'kind': 'task'})
            elif mark == '?' or re.match(rf'(?:{OW}|you)\b', owner, re.I):
                waiting.append({**it, 'kind': 'task'})
            elif OWNER_IS.search(owner) or mark == '~':
                doing.append({**it, 'kind': 'handoff' if OWNER_IS.search(owner) else 'task', 'started': mark == '~'})
            elif owner:
                doing.append({**it, 'kind': 'task', 'started': False})


# ---------------------------------------------------------------- scheduled work
def jobs_for(aid):
    try:
        d = json.loads((profile_dir(aid) / 'cron' / 'jobs.json').read_text())
    except (OSError, ValueError):
        return []
    return d.get('jobs', []) if isinstance(d, dict) else d


def ts(s):
    try:
        return datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError):
        return None


def first_para(t, n=420):
    paras = [p.strip() for p in re.split(r'\n\s*\n', t) if p.strip() and not p.strip().startswith(('#', '---', '```'))]
    return strip_md(paras[0])[:n] if paras else ''


def cron_runs(aid, job, days):
    out_dir = profile_dir(aid) / 'cron' / 'output' / job['id']
    try:
        files = sorted(out_dir.glob('*.md'), reverse=True)
    except OSError:
        return []
    runs, cut = [], time.time() - days * 86400
    for f in files[:40]:
        st = f.stat()
        if st.st_mtime < cut:
            break
        if st.st_size == 0:
            continue
        t = read(f, 2_000_000)
        if re.search(r'^\*\*Status:\*\* no_change', t[:600], re.M):
            continue                                   # a watch pass that found nothing new
        failed = '(FAILED)' in t[:200]
        resp = re.search(r'^## Response\s*\n(.*)', t, re.S | re.M)
        if resp:
            t = resp.group(1)
        elif t.startswith('# Cron Job'):
            if not failed:
                continue
            t = ''
        found = re.search(r'\*\*Found:\*\*\s*(.+?)(?=\n\s*\n\*\*|\Z)', t, re.S)
        needs = re.search(rf'\*\*Needs (?:{OW}|you):\*\*\s*(.+?)(?=\n\s*\n\*\*|\Z)', t, re.S | re.I)
        runs.append({'t': st.st_mtime, 'path': str(f), 'failed': failed,
                     'summary': strip_md(found.group(1))[:700] if found else (first_para(t, 700) or ('The run failed.' if failed else '')),
                     'needs': strip_md(needs.group(1))[:600] if needs else '', 'size': st.st_size})
    return runs


def plain_error(e):
    e = str(e or '')
    if 'Insufficient balance' in e or 'recharge' in e.lower():
        return 'The model account it runs on is out of credit (HTTP 429). Top it up or switch its model.'
    if e == 'interrupted':
        return 'The run was cut off before it finished (Hermes was restarted or the run was stopped).'
    if '401' in e or 'auth' in e.lower():
        return 'A login or key it needs was refused.'
    return e[:300]


# ---------------------------------------------------------------- documents and leads
def docs_for(aid, top):
    out = []
    sent = sent_log()
    for p in walk(top):
        kind = DOC_EXT.get(p.suffix.lower())
        if not kind or p.name.lower() in ('readme.txt',) or '.frames' in str(p):
            continue
        if kind == 'text' and p.name.endswith(('.pdf.txt', '.transcript.txt')):
            continue
        st = p.stat()
        title = ''
        if kind == 'note':
            head = read(p, 4000)
            m = re.search(r'^#\s+(.+)$', head, re.M) or re.search(r'\A---\n(?:.*\n)*?title:\s*(.+)\n', head)
            title = strip_md(m.group(1)) if m else ''
        elif kind == 'page':
            m = re.search(r'<title>(.*?)</title>', read(p, 8000), re.I | re.S)
            title = html.unescape(m.group(1).strip()) if m else ''
        peek = ''
        if kind in ('note', 'text'):
            body = re.sub(r'<!--.*?-->', ' ', read(p, 6000), flags=re.S)
            body = re.sub(r'^#.*$|^\s*[-*|>]+\s*|^---+$', ' ', body, flags=re.M)
            peek = strip_md(body)[:260]
        elif kind == 'table':
            first = read(p, 3000).splitlines()[:1]
            peek = ' · '.join(c.strip() for c in (first[0].split(',') if first else [])[:8])
        d = {'agent': aid, 'path': rel(p), 'name': p.name, 'kind': kind, 'title': title[:120], 'size': st.st_size, 'at': st.st_mtime, 'peek': peek,
             'folder': str(p.parent.relative_to(ROOT)), 'draft': '/drafts/' in f'/{rel(p)}/' and p.name.lower() != 'readme.md'}
        if d['draft'] and kind == 'note':
            d.update(draft_meta(read(p, 20000), title))
            if d['path'] in sent:
                d['sent'] = sent[d['path']]
        out.append(d)
    return out


EMAIL = re.compile(r'\b[\w.+-]+@[\w-]+\.[\w.]+\b')


def sent_log():
    """draft path -> when the owner marked it sent (from _desk/outreach.csv)."""
    f = ROOT / '_desk' / 'outreach.csv'
    out = {}
    try:
        for r in csv.DictReader(io.StringIO(read(f, 2_000_000))):
            if r.get('draft'):
                out[r['draft']] = r.get('when', '')
    except Exception:
        pass
    return out


def draft_meta(t, title):
    """What kind of outgoing draft this is, who it goes to, its subject and the opening lines."""
    note = ' '.join(re.findall(r'<!--(.*?)-->', t[:1500], re.S))
    body = re.sub(r'<!--.*?-->', '', t, flags=re.S)
    body = re.sub(r'^---\n.*?\n---\n', '', body, flags=re.S)
    low = (title + ' ' + body[:2500]).lower()
    if 'attorney review' in low or 'for counsel' in low:
        dtype = 'legal'
    elif not re.search(r'^\**Subject', body, re.M | re.I) and re.search(r'\bapplication\b|field by field|apply via', low):
        dtype = 'apply'
    elif re.search(r'booking|appointment|book a call|request an appointment', low):
        dtype = 'book'
    else:
        dtype = 'message'
    to = ''
    for rx in (r'^\**To:?\**:?\s*(.+)$', r'^-\s*\**Partner:?\**:?\s*(.+)$', r'^-\s*\**[^*\n]{0,40}contact[^*\n]{0,20}:?\**:?\s*(.+)$', r'^\**Where:?\**:?\s*(.+)$'):
        m = re.search(rx, body, re.M | re.I)
        if m and not re.match(r'\(?no named', m.group(1).strip(), re.I):
            to = strip_md(m.group(1)); break
    to = '' if dtype == 'legal' else re.sub(r'\s*\(@[^)]*\)', '', to)
    em = EMAIL.search(body)
    sm = re.search(r'^\**Subject:?\**:?\s*(.+)$', body, re.M | re.I)
    subject = strip_md(sm.group(1)) if sm else ''
    text = body[sm.end():] if sm else body
    text = BEFORE_SEND.split(text)[0]
    if sm:
        lines = [l for l in text.splitlines() if l.strip() and not l.startswith(('#', '|', '---', '>'))]
    else:
        lines = [l for l in text.splitlines() if l.strip() and not re.match(r'\s*(#|\||---|>|-\s*\*\*|\*\*\w[^*]{0,30}:\*\*)', l)]
    preview = strip_md(' '.join(lines))[:300]
    who = re.search(rf'(?:{OW}|you) (?:and \w+ )?(sends?|submits?|books?|reach(?:es)? out)|applicant[^.]*submits', note, re.I)
    return {'dtype': dtype, 'to': to[:140], 'email': em.group(0) if em else '', 'subject': subject[:160], 'preview': preview,
            'note': strip_md(note)[:200], 'needs_you': bool(who)}


BEFORE_SEND = re.compile(rf'^#+\s*Before (?:{OW}|you) sends?|^\*\*Before (?:{OW}|you) sends?', re.M | re.I)   # a draft's checklist starts here
LEAD_COLS = re.compile(r'^(name|fund|company|organi[sz]ation|partner_name|contact|person|business|lead|who|firm|investor|grant)$', re.I)


def leads_for(aid, top):
    out = []
    for p in walk(top):
        if p.suffix.lower() != '.csv':
            continue
        try:
            rows = list(csv.reader(io.StringIO(read(p, 3_000_000))))
        except csv.Error:
            continue
        if len(rows) < 3 or not any(LEAD_COLS.match(h.strip()) for h in rows[0]):
            continue
        out.append({'agent': aid, 'path': rel(p), 'name': p.name, 'folder': str(p.parent.relative_to(ROOT)), 'cols': rows[0],
                    'rows': [r for r in rows[1:501] if any(x.strip() for x in r)], 'at': p.stat().st_mtime,
                    'outreach': bool(re.search(r'outreach|sent|contact', p.name, re.I))})
    return out


def slug(s):
    return re.sub(r'[^a-z0-9]+', '-', s.lower()).strip('-')


def link_drafts(leads, docs):
    drafts = [d for d in docs if d['draft'] and d['kind'] == 'note' and d['name'].lower() != 'readme.md']
    for L in leads:
        L['drafts'] = {}
        for i, r in enumerate(L['rows']):
            s = slug(r[0] if r else '')
            for d in drafts:
                ds = re.sub(r'^\d+-', '', Path(d['name']).stem)
                if len(ds) > 3 and (ds in s or (len(s) > 3 and s in ds)) and d['folder'].startswith(L['folder'].split('/')[0]):
                    L['drafts'][i] = d['path']
                    break


# ---------------------------------------------------------------- the plan, checked against the files (read-only)
# A project folder may keep a plan.json (see examples/demo; rules: `plan.py rules`). The desk draws it and checks every
# claim in it against what is on disk: cited files exist and still say what is quoted, "done" has evidence, scheduled
# jobs match what the notes say, dates have not slipped, and the conflicts stay visible until the owner settles them.
STALE_DAYS = 14          # a source the plan leans on that nobody has touched in this many days
VERIFIED_DAYS = 30       # a "Verified" read older than this should be read again
_plan_text = {}          # path -> (mtime, raw text, normalised text)


def _norm(s):
    return re.sub(r'\s+', ' ', re.sub(r'\*\*|__|`|\\', '', str(s or ''))).strip().lower()


def _src_text(path):
    p = ROOT / path
    try:
        mt = p.stat().st_mtime
    except OSError:
        return None
    hit = _plan_text.get(path)
    if not hit or hit[0] != mt:
        raw = read(p, 2_000_000)
        hit = (mt, raw, [_norm(x) for x in raw.splitlines()])
        _plan_text[path] = hit
    return hit


def _quote_line(path, q):
    """1-based line where the quote sits, 0 if it is in the file but spans lines, None if the file no longer says it."""
    t = _src_text(path)
    if t is None or not q:
        return None
    nq = _norm(q)
    for i, ln in enumerate(t[2]):
        if nq in ln:
            return i + 1
    return 0 if nq in ' '.join(t[2]) else None


def _git(repo, *args):
    try:
        r = subprocess.run(['git', '--no-optional-locks', '-C', str(Path(repo).expanduser()), *args], capture_output=True, text=True, timeout=6)
        return r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _d(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def _decision_dates():
    """Dates that have a heading in each project's DECISIONS.md: {'project folder': {date, ...}}."""
    out = {}
    for f in ROOT.glob('*/DECISIONS.md'):
        ds = set()
        for m in re.finditer(r'^#+\s*(\d{1,2}) (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* (\d{4})', read(f), re.I | re.M):
            ds.add(date(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1))))
        out[f.parent.name] = ds
    return out


def _job_health(aid, j, spec, today, now):
    """What a scheduled job's own records say, against what the plan expects of it."""
    out = {'name': spec['name'], 'expect': spec.get('expect'), 'found': bool(j)}
    if not j:
        return {**out, 'level': 'fail', 'say': 'Not found in the schedule.'}
    out.update(enabled=bool(j.get('enabled')), state=j.get('state'), status=j.get('last_status'), last=ts(j.get('last_run_at')), next=ts(j.get('next_run_at')))
    fails, empties = [], []
    try:
        c = ro(profile_dir(aid) / 'cron' / 'executions.db')
        since = (datetime.now() - timedelta(days=7)).isoformat()
        fails = [(r[0][:10], r[1] or 'failed') for r in c.execute("select claimed_at, error from executions where job_id=? and status in ('failed','missed') and claimed_at>? order by claimed_at", (j['id'], since))]
        c.close()
    except sqlite3.Error:
        pass
    od = profile_dir(aid) / 'cron' / 'output' / j['id']
    if od.is_dir():
        empties = [f.name[:10] for f in od.glob('*.md') if f.stat().st_size == 0 and f.stat().st_mtime > now - 7 * 86400]
    out['fails'], out['empties'] = fails, empties
    if spec.get('expect') == 'done':
        if j.get('enabled') and j.get('state') not in ('completed', 'paused'):
            return {**out, 'level': 'warn', 'say': f"The notes call this finished, but it is still scheduled ({j.get('schedule_display') or ''})."}
        return {**out, 'level': 'ok', 'say': 'Finished, as the notes say.'}
    if not j.get('enabled'):
        return {**out, 'level': 'fail', 'say': 'Expected on, but it is switched off.'}
    if j.get('last_status') == 'error':
        return {**out, 'level': 'fail', 'say': 'Its last run failed: ' + plain_error(j.get('last_error'))}
    gap = (now - (out['last'] or 0)) / 86400
    allow = spec.get('every_days', 1) * 1.5 + (2.5 if spec.get('weekdays') else 0)
    if gap > allow:
        return {**out, 'level': 'fail', 'say': f'Last ran {gap:.0f} days ago; it should run every {spec.get("every_days", 1)} day(s).'}
    if fails or empties:
        n = len(fails) or len(empties)
        days = ', '.join(sorted({date.fromisoformat(x).strftime('%-d %b') for x, _ in fails} | {date.fromisoformat(x).strftime('%-d %b') for x in empties}))
        why = '; '.join(sorted({'cut off before it finished' if e == 'interrupted' else plain_error(e) for _, e in fails})) or 'left an empty report'
        later = [f for f in sorted(od.glob('*.md')) if f.stat().st_size > 0][-1:] if od.is_dir() else []
        return {**out, 'level': 'warn', 'short': f"{n} run{'s' if n > 1 else ''} in the last 7 days failed ({days})",
                'say': f"{n} run{'s' if n > 1 else ''} in the last 7 days did not finish ({days}: {why}). The runs since then were fine, so nothing is broken now, but that day's work was not done by this job.",
                'runs': [{'path': str(f), 'label': f.name[:10] + (' (empty)' if f.stat().st_size == 0 else '')} for f in sorted(od.glob('*.md')) if f.name[:10] in {x for x, _ in fails} | set(empties)]
                        + [{'path': str(f), 'label': 'latest run ' + f.name[:10]} for f in later]}
    return {**out, 'level': 'ok', 'say': 'Running on time.'}


def plan_check(key, agents_by_folder, waiting, now):
    """Read <key>/plan.json and check it. Returns the plan with its evidence, or None."""
    path = f'{key}/plan.json'
    try:
        P = json.loads((ROOT / path).read_text())
    except (OSError, ValueError) as e:
        return {'key': key, 'path': path, 'error': f'plan.json could not be read: {e}'[:300]}
    today = date.today()
    checks, tags_all, lines = [], Counter(), 0
    fine = Counter()          # claims that were checked and held up
    seen_src = set()

    def flag(level, kind, title, detail='', files=(), line=None, about=None, runs=()):
        if any(x['kind'] == kind and x['title'] == title for x in checks):
            return
        checks.append({'level': level, 'kind': kind, 'title': title, 'detail': detail, 'files': [f for f in files if f], 'line': line, 'about': about, 'runs': list(runs)})

    # 1. every cited file exists and still says what is quoted
    def walk_cite(o, about):
        nonlocal lines
        if isinstance(o, dict):
            here = o.get('id') or about
            if isinstance(o.get('src'), str):
                s = o['src']; seen_src.add(s)
                if not (ROOT / s).exists():
                    o['line'] = None
                    flag('fail', 'files', f'Cited file is missing: {s.rsplit("/", 1)[-1]}', f'{here}: the plan cites {s}, which is not on disk.', [path], about=here)
                elif o.get('q'):
                    ln = _quote_line(s, o['q']); o['line'] = ln; lines += 1
                    fine['quotes'] += ln is not None
                    if ln is None:
                        flag('warn', 'quote', f'{s.rsplit("/", 1)[-1]} no longer says what the plan quotes', f'{here}: “{o["q"][:120]}”', [s, path], about=here)
            if o.get('tag'):
                tags_all[o['tag']] += 1
            for k, v in o.items():
                if k not in ('about',):
                    walk_cite(v, here)
        elif isinstance(o, list):
            for v in o:
                walk_cite(v, about)
    walk_cite({k: v for k, v in P.items() if k != 'about'}, None)

    # 2. done needs evidence; evidence must exist and not be older than the claim
    def steps():
        for g in P.get('gates', []):
            for s in g.get('steps', []):
                yield g, s
    for g, s in steps():
        ev = s.get('evidence') or []
        s['evidence_ok'] = []
        for e in ev:
            p = ROOT / e
            ok = p.exists()
            s['evidence_ok'].append({'path': e, 'ok': ok, 'at': p.stat().st_mtime if ok else None})
            fine['evidence'] += ok
            if not ok:
                flag('fail', 'evidence', f'Gate {g["id"]}: “{s["what"]}” is marked done, but its evidence is missing', e, [path], about=s['id'])
            elif s.get('done_on') and _d(s['done_on']) and date.fromtimestamp(p.stat().st_mtime) < _d(s['done_on']) - timedelta(days=1):
                flag('warn', 'evidence', f'Gate {g["id"]}: evidence is older than the claim', f'{e} was last changed {date.fromtimestamp(p.stat().st_mtime):%-d %b}, but the step says done {s["done_on"]}.', [e], about=s['id'])
        if s.get('status') == 'done' and not ev:
            flag('fail', 'evidence', f'Gate {g["id"]}: “{s["what"]}” is marked done with no evidence', 'Done needs an evidence path.', [path], about=s['id'])
    for m in P.get('milestones', []):
        for e in m.get('prep', []):
            if not (ROOT / e).exists():
                flag('fail', 'evidence', f'{m["what"]}: the prepared file is missing', e, [path], about=m['id'])
        if m.get('status') == 'done' and not m.get('evidence'):
            flag('fail', 'evidence', f'{m["what"]} is marked done with no evidence', 'Done needs an evidence path.', [path], about=m['id'])

    # 3. tags: what each gate and stream rests on; old Verified reads; Decided needs its date in DECISIONS.md
    ddates = _decision_dates().get(key, set())
    def tally(objs):
        c = Counter()
        for o in objs:
            if isinstance(o, dict) and o.get('tag'):
                c[o['tag']] += 1
        return dict(c)
    for g in P.get('gates', []):
        g['tags'] = tally([*g.get('cost', {}).values(), *g.get('facts', [])])
        done = [s for s in g.get('steps', []) if s.get('status') == 'done']
        g['progress'] = {k: [sum(1 for s in done if s.get('kind') == k), sum(1 for s in g.get('steps', []) if s.get('kind') == k)] for k in ('prep', 'act')}
    for w in P.get('waves', []):
        for s in w.get('streams', []):
            s['tags'] = tally([*s.get('facts', []), {'tag': s['price_tag']} if s.get('price_tag') else None])
    def walk_tags(o):
        if isinstance(o, dict):
            if o.get('tag') == 'Verified' and o.get('checked') and _d(o['checked']) and (today - _d(o['checked'])).days > VERIFIED_DAYS:
                flag('warn', 'stale', f'Verified {(today - _d(o["checked"])).days} days ago: {o.get("what") or o.get("q", "")[:60]}', 'Read the source again before relying on it.', [o.get('src')])
            if o.get('tag') == 'Decided' and _d(o.get('decided')) and _d(o['decided']) not in ddates:
                flag('warn', 'decision', f'Marked Decided {o["decided"]}, but DECISIONS.md has no entry that day', o.get('what') or o.get('q', ''), [f'{key}/DECISIONS.md'])
            for v in o.values():
                walk_tags(v)
        elif isinstance(o, list):
            for v in o:
                walk_tags(v)
    walk_tags(P)

    # 4. dates: late milestones and decisions
    labels = {}
    for g in P.get('gates', []):
        labels[g['id']] = f'Gate {g["id"]}'
    for w in P.get('waves', []):
        for s in w.get('streams', []):
            labels[s['id']] = s['name'].split(':')[0].split(',')[0]
    for m in P.get('milestones', []):
        labels[m['id']] = m['what']
    for d in P.get('decisions', []):
        labels[d['id']] = d['ask']
    for m in P.get('milestones', []):
        dd = _d(m.get('due'))
        m['days'] = (dd - today).days if dd else None
        if dd and dd < today and m.get('status') not in ('done',) and m.get('kind') != 'date':
            flag('fail', 'late', f'Late: {m["what"]}', f'Due {dd:%-d %b}, {(today - dd).days} days ago, and nothing shows it done.', [m.get('src')], m.get('line'), m['id'])
    for d in P.get('decisions', []):
        dd = _d(d.get('due'))
        d['days'] = (dd - today).days if dd else None
        d['blocks_l'] = [labels.get(b, b) for b in d.get('blocks', [])]
        if dd and dd < today and d.get('status', 'open') == 'open':
            flag('fail', 'late', f'Decision overdue: {d["ask"]}', f'Wanted by {dd:%-d %b} ({d.get("due_why", "")}).', [d.get('src')], d.get('line'), d['id'])

    # 5. sources nobody has refreshed
    for s in sorted(seen_src):
        p = ROOT / s
        if p.exists():
            age = (now - p.stat().st_mtime) / 86400
            if age > STALE_DAYS:
                flag('warn', 'stale', f'{s.rsplit("/", 1)[-1]} has not changed in {age:.0f} days', 'The plan still leans on it.', [s])

    # 6. the notes: "last updated" lines, "decided" claims, week-of headings, "not committed" claims, PROGRESS done rows
    for note in ('STATUS.md', 'TODO.md'):
        f = ROOT / key / note
        if not f.exists():
            continue
        text, rp = read(f), f'{key}/{note}'
        for i, ln in enumerate(text.splitlines(), 1):
            m = re.search(r'decided (\d{1,2}) (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*', ln, re.I)
            if m:
                dd = date(today.year if MONTHS[m.group(2).lower()] <= today.month else today.year - 1, MONTHS[m.group(2).lower()], int(m.group(1)))
                if dd not in ddates:
                    flag('warn', 'decision', f'{note} says “decided {m.group(1)} {m.group(2)}”, but DECISIONS.md has no entry that day', '“' + strip_md(ln.lstrip('#').strip())[:200] + '”. A decision only counts once it is in the log.', [rp, f'{key}/DECISIONS.md'], i)
            m = re.search(r'week of (\d{1,2}) (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)', ln, re.I)
            if m and ln.startswith('#'):
                dd = date(today.year if MONTHS[m.group(2).lower()] <= today.month else today.year - 1, MONTHS[m.group(2).lower()], int(m.group(1)))
                if (today - dd).days > 7:
                    flag('warn', 'stale', f'{note}: “{strip_md(ln.lstrip("# "))[:70]}” is more than a week old', '', [rp], i)
            if re.search(r'not committed', ln, re.I) and P.get('site', {}).get('repo'):
                repo = P['site']['repo']
                dirty = _git(repo, 'status', '--porcelain')
                last = _git(repo, 'log', '-1', '--format=%cI%x09%D', '--all')
                if dirty is not None and not dirty.strip() and last:
                    when, refs = last.strip().split('\t', 1) if '\t' in last else (last.strip(), '')
                    flag('warn', 'claim', f'{note} says the site work is “not committed”; git says it is', f'Last commit {when[:10]} ({refs or "no branch"}); nothing uncommitted.', [rp], i)
        m = re.search(r'_Last updated: (\d{1,2}) (\w{3})\w* (\d{4})', text)
        if m and m.group(2).lower() in MONTHS:
            claim = date(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)))
            got = date.fromtimestamp(f.stat().st_mtime)
            if abs((got - claim).days) > 1:
                flag('warn', 'claim', f'{note} says it was updated {claim:%-d %b}; the file was last saved {got:%-d %b}', '', [rp])
    for pf in sorted((ROOT / key).rglob('PROGRESS.md')):
        here = pf.parent
        for i, ln in enumerate(read(pf).splitlines(), 1):
            if not re.search(r'\bDONE\b|^\s*-\s*\[x\]', ln):
                continue
            for ref in re.findall(r'`([^`\s]+\.(?:md|csv|py|html|pdf))`|\b((?:sections|drafts)/[\w./-]+\.(?:md|csv))', ln):
                ref = (ref[0] or ref[1]).strip('/')
                cands = [here / ref, ROOT / key / ref, ROOT / key / 'REPORTS' / ref, ROOT / ref.removeprefix('/workspace/')]
                found = any(c.exists() for c in cands) or bool(list((ROOT / key).rglob(ref.rsplit('/', 1)[-1])))
                fine['done_files'] += found
                if not found:
                    flag('fail', 'evidence', f'{pf.parent.name}/PROGRESS.md marks work done, but its file is missing', ref, [rel(pf)], i)

    # 7. scheduled jobs against the notes
    seats = {}
    for c in P.get('contributors', []):
        if c.get('kind') == 'agent' and c.get('profile'):
            js = {j.get('name'): j for j in jobs_for(c['profile'])}
            c['job_health'] = [_job_health(c['profile'], js.get(s['name']), s, today, now) for s in c.get('jobs', [])]
            fine['jobs'] += sum(h['level'] == 'ok' for h in c['job_health'])
            for h in c['job_health']:
                if h['level'] != 'ok':
                    flag(h['level'], 'cron', f'{c["name"]}’s {jobName(h["name"]).lower()}: {h.get("short") or h["say"].split(". ")[0]}', h['say'], [f'{key}/STATUS.md'], about=c['id'], runs=h.get('runs', []))
            known = {s['name'] for s in c.get('jobs', [])}
            extra = [n for n, j in js.items() if j.get('enabled') and n not in known and n.startswith(f'{key}-')]
            if extra:
                flag('info', 'cron', f'{c["name"]} runs {len(extra)} job(s) the plan does not mention', ', '.join(extra), [path], about=c['id'])
        if c.get('kind') == 'planned' and c.get('jobs_match'):
            hits = [j.get('name') for a in agents_by_folder.values() for j in jobs_for(a) if re.search(c['jobs_match'], j.get('name') or '', re.I)]
            c['built'] = hits
            if hits:
                flag('info', 'claim', f'{c["name"]} is marked planned, but jobs exist: {", ".join(hits)}', 'Update plan.json.', [path], about=c['id'])

    # 8. the site: are the pages the plan says exist on the branch that is live?
    site = P.get('site') or {}
    if site.get('repo') and _git(site['repo'], 'rev-parse', '--git-dir'):
        live, work = site.get('live_ref', 'origin/main'), site.get('work_ref')
        res = []
        for cl in site.get('claims', []):
            on_live = bool((_git(site['repo'], 'ls-tree', '-d', '--name-only', live, '--', cl['path']) or '').strip())
            on_work = bool(work and (_git(site['repo'], 'ls-tree', '-d', '--name-only', work, '--', cl['path']) or '').strip())
            res.append({**cl, 'live': on_live, 'work': on_work})
        site['results'] = res
        lw = (_git(site['repo'], 'log', '-1', '--format=%cs', live) or '').strip()
        ww = (_git(site['repo'], 'log', '-1', '--format=%cs', work) or '').strip() if work else ''
        site['live_at'], site['work_at'] = lw, ww
        only = [r['what'] for r in res if r['work'] and not r['live']]
        if only:
            flag('warn', 'site', f'{len(only)} of {len(res)} pages the plan lists are not on {live}', f'Only on {work} (last commit {ww}): {", ".join(only)}. {live} was last updated {lw} (as of the last fetch). Don\'t call them live until the live branch is confirmed.', [site.get('src')], site.get('line'), site.get('about'))
        for w in P.get('waves', []):
            for s in w.get('streams', []):
                ck = s.get('check') or {}
                if ck.get('grep'):
                    hit = (_git(site['repo'], 'grep', '-il', ck['grep'], work or 'HEAD', '--', ck.get('in', '.')) or '').strip()
                    s['check_result'] = bool(hit)
                    if s.get('status') == 'done' and not hit:
                        flag('fail', 'site', f'{s["name"]} is marked done, but the site code has no {ck["grep"]}', '', [s.get('src')], s.get('line'), s['id'])
                if ck.get('count_dir'):
                    out = _git(site['repo'], 'ls-tree', '-d', '--name-only', f'{work or "HEAD"}:{ck["count_dir"]}') or ''
                    s['check_result'] = len([x for x in out.split() if x])

    # 9. superseded words still in the notes (and in the agents' own souls)
    for sp in P.get('superseded', []):
        dd = _d(sp.get('decided'))
        for f in sp.get('files', []):
            p = ROOT / f
            if not p.exists():
                continue
            hits = [i for i, ln in enumerate(read(p).splitlines(), 1) if re.search(sp['term'], ln)]
            if hits and dd and date.fromtimestamp(p.stat().st_mtime) < dd:
                flag('warn', 'claim', f'{f.rsplit("/", 1)[-1]} predates the {dd:%-d %b} decision and still says “{sp["label"]}”', f'{len(hits)} place{"s" if len(hits) > 1 else ""}. Now: {sp["by"]}.', [f, f'{key}/DECISIONS.md'], hits[0])
        for c in P.get('contributors', []):
            if c.get('profile'):
                soul = profile_dir(c['profile']) / 'SOUL.md'
                hits = [i for i, ln in enumerate(read(soul).splitlines(), 1) if re.search(sp['term'], ln)] if soul.exists() else []
                if hits:
                    flag('warn', 'claim', f'{c["name"]}’s soul still says “{sp["label"]}”', f'{len(hits)} place{"s" if len(hits) > 1 else ""} in ~/.hermes/profiles/{c["profile"]}/SOUL.md (line {hits[0]}). Now: {sp["by"]} (decided {dd:%-d %b}).', [f'{key}/DECISIONS.md'], about=c['id'])

    # 10. conflicts stay on the board until a decision settles them
    for cf in P.get('conflicts', []):
        if cf.get('status') == 'open':
            flag('warn', 'conflict', cf['title'], ' vs '.join(s['says'] for s in cf.get('sides', [])), [s.get('src') for s in cf.get('sides', [])], about=cf['id'])
    for cf in P.get('found', []):
        flag('warn', 'found', cf['title'], ' vs '.join(s['says'] for s in cf.get('sides', [])), [s.get('src') for s in cf.get('sides', [])], about=cf['id'])

    # 11. who is where: each seat, on track or not, and the one next move
    open_ms = [m for m in P.get('milestones', []) if m.get('status') != 'done' and m.get('kind') != 'date']
    open_ds = [d for d in P.get('decisions', []) if d.get('status', 'open') == 'open']
    by_c = {c['id']: c for c in P.get('contributors', [])}
    for c in P.get('contributors', []):
        mine_m = [m for m in open_ms if m.get('owner') == c['id']]
        late = [m for m in mine_m if m['days'] is not None and m['days'] < 0]
        soon = [m for m in mine_m if m['days'] is not None and 0 <= m['days'] <= 14]
        blocked = [m for m in mine_m if m.get('status') == 'blocked']
        seat = {'late': len(late), 'soon': len(soon), 'blocked': len(blocked), 'owns': len(mine_m)}
        if c['id'] == C.OWNER_ID:
            seat['decisions'] = len(open_ds)
            seat['owns'] += len(open_ds)
        firsts = sorted([m for m in mine_m if m.get('status') != 'blocked' and m['days'] is not None], key=lambda m: m['days'])
        if c.get('kind') == 'planned':
            st, why = 'planned', 'Not built yet.' + (' Its jobs exist: ' + ', '.join(c['built']) if c.get('built') else ' Waits on the owner’s setup steps.')
        elif any(x['level'] == 'fail' for x in checks if x.get('about') == c['id']) or late:
            st, why = 'behind', (f'{len(late)} late' if late else 'A check failed')
        elif c.get('unknown') and any(d['id'] in c['unknown'] for d in open_ds):
            st, why = 'unknown', 'Key facts not written down yet.'
        elif mine_m and len(blocked) == len(mine_m):
            st, why = 'waiting', 'Everything near is waiting on you.'
        elif any(x['level'] == 'warn' for x in checks if x.get('about') == c['id']):
            st, why = 'watch', 'Running, with something to look at.'
        else:
            st, why = 'ok', 'On track.'
        seat.update(state=st, why=why, first=(firsts[0]['id'] if firsts else None), blocked_ids=[m['id'] for m in blocked])
        c['seat'] = seat
    def urgency(x):
        return (x['days'] if x.get('days') is not None else 999, -len(x.get('blocks', [])))
    cands = [{'type': 'decision', **d} for d in open_ds] + [{'type': 'milestone', **m} for m in open_ms if m.get('owner') in C.people() and m.get('status') != 'blocked']
    cands.sort(key=urgency)
    P['next'] = cands[:3]
    gates = P.get('gates', [])
    P['position'] = next((g['id'] for g in gates if g['progress']['act'][0] < g['progress']['act'][1]), None)
    P['wave_now'] = next((w['id'] for w in P.get('waves', []) if not all(s.get('status') == 'done' for s in w.get('streams', []))), None)

    # the ledger: every answer the owner gave must reach the record and the agent that asked (context.gaps); each gap fails loudly
    try:
        import context as CX
        for g in CX.gaps(str(ROOT), now if isinstance(now, (int, float)) else None):
            if g.get('plan') in (None, key):
                flag('fail', 'ledger', g['title'], g['detail'], files=g.get('files') or [], about=g.get('id'))
    except Exception as e:      # noqa: BLE001
        flag('fail', 'ledger', 'The answers check could not run', f'{type(e).__name__}: {e}'[:300])

    lv = Counter(x['level'] for x in checks)
    P['_check'] = {'checks': sorted(checks, key=lambda x: ({'fail': 0, 'warn': 1, 'info': 2, 'ok': 3}[x['level']], x['kind'])),
                   'counts': dict(lv), 'fine': dict(fine), 'quotes': lines, 'sources': len(seen_src), 'tags': dict(tags_all), 'today': str(today), 'at': now}
    return {'key': key, 'path': path, 'at': (ROOT / path).stat().st_mtime, 'plan': P}


def feed_waiting(R, owner, waiting):
    """A plan decision joins a Needs-you item that already asks the same thing, or (if due within 14 days and nothing
    asks it yet) becomes one, so nothing is listed twice."""
    P, key, path = R['plan'], R['key'], R['path']
    open_ds = [d for d in P.get('decisions', []) if d.get('status', 'open') == 'open']
    mine_w = [w for w in waiting if (w.get('src') or w.get('run') or '').startswith(f'{key}/') or w.get('agent') == owner]
    for d in open_ds:
        rx = re.compile(d['match'], re.I) if d.get('match') else None
        hits = [w for w in mine_w if rx and rx.search((w.get('title') or '') + ' ' + (w.get('detail') or ''))]
        tag = {'id': d['id'], 'ask': d['ask'], 'blocks': d['blocks_l'], 'plan': path}
        for w in hits:
            w.setdefault('plan', tag)
        d['needs_you'] = [w.get('src') and f"{w['src']}#{w.get('line') or ''}" for w in hits]
        if not hits and owner and d.get('days') is not None and d['days'] <= 14:
            # a to-do with the owner's name on it, not an approval: "go ahead" means nothing for a choice only they can make
            it = {'agent': owner, 'kind': 'task', 'owner': C.OWNER_ID, 'title': d['ask'], 'detail': (('Advice: ' + d['read']) if d.get('read') else 'A decision only you can make. Reply with your answer, or record it in DECISIONS.md.'),
                  'src': d.get('src'), 'line': d.get('line') or None, 'group': 'From the plan', 'at': (ROOT / path).stat().st_mtime, 'plan': tag}
            if d.get('due'):
                it['due'] = d['due']
            waiting.append(it)
            d['needs_you'] = ['added']


def jobName(n):
    n = re.sub(r'^\w+-', '', str(n or '')).replace('-', ' ')
    return n[:1].upper() + n[1:]


_plans = {}


def plans_for(own, waiting, now):
    out = {}
    for f in sorted(ROOT.glob('*/plan.json')):
        k = f.parent.name
        if k in SKIP_TOP:
            continue
        try:
            R = _plans.setdefault(k, Memo(20)).get(lambda: plan_check(k, own, waiting, now))
            if 'plan' in R:
                if R['at'] != f.stat().st_mtime:        # plan.json changed: check it again now
                    _plans[k].at = 0
                    R = _plans[k].get(lambda: plan_check(k, own, waiting, now))
                feed_waiting(R, own.get(k), waiting)
            out[k] = R
        except Exception as e:          # noqa: BLE001  (a broken plan must never take the desk down)
            out[k] = {'key': k, 'path': rel(f), 'error': f'{type(e).__name__}: {e}'[:300]}
    return out


# ---------------------------------------------------------------- the whole desk
_desk = Memo(5)


# ---------------------------------------------------------------- a trader's book, read from the exchanges (read-only, optional)
# An agent has a book only if its Hermes profile carries a plugin folder named `hyperliquid` (with HYPERLIQUID_MAIN_ADDRESS
# in the profile's .env) or `equity` (an Alpaca PAPER account: ALPACA_PAPER=true and its paper keys in that .env).
# Nothing here can place, move or close a trade.
_books = {}


def _envfile(aid):
    out = {}
    try:
        for l in (profile_dir(aid) / '.env').read_text().splitlines():
            m = re.match(r'\s*([A-Z_]+)\s*=\s*"?([^"\n]*?)"?\s*$', l)
            if m:
                out[m[1]] = m[2]
    except OSError:
        pass
    return out


def _hl(body):
    r = urllib.request.Request('https://api.hyperliquid.xyz/info', json.dumps(body).encode(), {'Content-Type': 'application/json'})
    return json.load(urllib.request.urlopen(r, timeout=8))


def _hl_book(addr):
    """The real Hyperliquid account, straight from the exchange's public read endpoints (no key, no orders)."""
    pf = dict(_hl({'type': 'portfolio', 'user': addr}))
    at = pf.get('allTime', {}); day = pf.get('day', {})
    av, pn = at.get('accountValueHistory', []), at.get('pnlHistory', [])
    pos, dexs = [], [''] + [d['name'] for d in _hl({'type': 'perpDexs'}) if d]
    for d in dexs:
        for p in _hl({'type': 'clearinghouseState', 'user': addr, 'dex': d}).get('assetPositions', []):
            q = p['position']; pos.append({'symbol': q['coin'].replace('xyz:', ''), 'size': float(q['szi']), 'entry': float(q['entryPx'] or 0), 'upnl': float(q['unrealizedPnl'] or 0), 'value': float(q.get('positionValue') or 0)})
    fills = _hl({'type': 'userFills', 'user': addr})
    closes = [x for x in fills if float(x.get('closedPnl') or 0) != 0]
    led = _hl({'type': 'userNonFundingLedgerUpdates', 'user': addr, 'startTime': 0})
    me = addr.lower()
    def way(d):
        t = d.get('type')
        if t == 'deposit': return 'in'
        if t == 'withdraw': return 'out'
        src, dst = (d.get('user') or me).lower(), (d.get('destination') or me).lower()
        return 'own' if src == dst else 'out' if src == me else 'in'
    moves = [{'t': u['time'] / 1000, 'way': way(u['delta']), 'token': u['delta'].get('token', 'USDC'), 'usd': round(float(u['delta'].get('usdcValue') or u['delta'].get('usdc') or u['delta'].get('amount') or 0), 2),
              'fee': float(u['delta'].get('fee') or 0)} for u in led if u['delta'].get('type') in ('deposit', 'withdraw', 'send', 'spotTransfer', 'subAccountTransfer')]
    return {'value': float(av[-1][1]) if av else 0.0, 'pnl': float(pn[-1][1]) if pn else 0.0, 'day': float(day.get('pnlHistory', [[0, 0]])[-1][1]) if day.get('pnlHistory') else 0.0,
            'curve': [[p[0] / 1000, round(float(p[1]), 2)] for p in pn], 'positions': pos,
            'fills': [{'t': x['time'] / 1000, 'symbol': x['coin'].replace('xyz:', ''), 'dir': x['dir'], 'size': float(x['sz']), 'px': float(x['px']), 'pnl': round(float(x['closedPnl']) - float(x['fee']), 2)} for x in closes[:60]],
            'closes': len(closes), 'wins': sum(1 for x in closes if float(x['closedPnl']) > 0), 'fees': round(sum(float(x['fee']) for x in fills), 2), 'moves': moves[-20:]}


def _alpaca_book(env):
    """The Alpaca PAPER account: read-only GETs with the agent's own paper keys; never an order."""
    if env.get('ALPACA_PAPER', '').lower() != 'true' or not env.get('ALPACA_API_KEY'):
        return None
    H = {'APCA-API-KEY-ID': env['ALPACA_API_KEY'], 'APCA-API-SECRET-KEY': env.get('ALPACA_SECRET_KEY', ''), 'Accept': 'application/json'}
    get = lambda path: json.load(urllib.request.urlopen(urllib.request.Request('https://paper-api.alpaca.markets' + path, headers=H), timeout=8))
    a, h, pos = get('/v2/account'), get('/v2/account/portfolio/history?period=1A&timeframe=1D'), get('/v2/positions')
    moves = get('/v2/account/activities?activity_types=CSD,CSW,JNLC,JNLS&page_size=100')
    paid_in = sum(float(x.get('net_amount') or 0) for x in moves) or float(h.get('base_value') or 0)   # what was put in, so P&L is real
    eq = float(a['equity'])
    start = ts(str(C.get('book.paper_since', '') or ''))      # optional: the day the agent took the account over (ISO date)
    since = ([e for t, e in zip(h['timestamp'], h['equity']) if e and t < start] or [None])[-1] if start else None
    return {'value': eq, 'day': eq - float(a.get('last_equity') or eq), 'pnl': eq - paid_in, 'paid_in': paid_in, 'since_start': eq - since if since else None,
            'since_day': str(C.get('book.paper_since', '') or ''),
            'curve': [[t, round(e - paid_in, 2)] for t, e in zip(h['timestamp'], h['equity']) if e],
            'positions': [{'symbol': p['symbol'], 'size': float(p['qty']), 'entry': float(p['avg_entry_price']), 'upnl': float(p['unrealized_pl']), 'value': float(p['market_value'])} for p in pos]}


def book_for(aid):
    """A trader's two accounts, read from the exchanges themselves; the paper desk's closed trades from its log."""
    def make():
        # only an agent that has the trading tools has a book; others may carry copies of the keys
        plug = profile_dir(aid) / 'plugins'; hl_on, eq_on = (plug / 'hyperliquid').is_dir(), (plug / 'equity').is_dir()
        env = _envfile(aid); addr = env.get('HYPERLIQUID_MAIN_ADDRESS', '').strip() if hl_on else ''
        if not re.fullmatch(r'0x[0-9a-fA-F]{40}', addr) and not (eq_on and env.get('ALPACA_API_KEY')):
            return None
        old = _books_last.get(aid) or {}
        out = {'at': time.time(), 'errors': []}
        for k, fn in (('hl', lambda: _hl_book(addr) if addr else None), ('paper', lambda: _alpaca_book(env) if eq_on else None)):
            try:
                out[k] = fn()
            except Exception as e:                                       # keep the last good reading, and say it is old
                out[k] = old.get(k); out['errors'].append(f"{'Hyperliquid' if k == 'hl' else 'Alpaca'}: {type(e).__name__}")
                if out[k]: out[k] = {**out[k], 'stale': old.get('at')}
        trades = []
        tp = profile_dir(aid) / 'plugin-data' / 'equity' / 'trades.jsonl'
        for line in read(tp, 2_000_000).splitlines() if tp.exists() else []:
            try:
                x = json.loads(line)
            except ValueError:
                continue
            if 'pnl_usd' in x:
                trades.append({'day': x.get('day'), 'symbol': x.get('symbol'), 'pnl': x['pnl_usd'], 'pct': x.get('pnl_pct'), 'why': x.get('exit_reason') or ''})
        out['trades'] = trades[-60:]
        _books_last[aid] = out
        return out
    # the page never waits on the exchanges: serve the last reading, refresh it in the background
    st = _books.setdefault(aid, {'busy': False})
    if (time.time() - (_books_last.get(aid) or {}).get('at', 0) > 60) and not st['busy']:
        st['busy'] = True
        def go():
            try:
                make()
            finally:
                st['busy'] = False
        if aid in _books_last:
            threading.Thread(target=go, daemon=True).start()
        else:
            go()
    return _books_last.get(aid)


_books_last = {}


# ---------------------------------------------------------------- what an agent is made of (read-only; never keys, logins or .env)
_cores = {}


def core_for(aid):
    def make():
        d = profile_dir(aid); out = {'soul': [], 'memory': [], 'user': [], 'skills': {}, 'plugins': [], 'model': '', 'provider': ''}
        soul = read(d / 'SOUL.md', 200_000) if (d / 'SOUL.md').exists() else ''
        for part in re.split(r'^## ', soul, flags=re.M)[1:]:
            head, _, body = part.partition('\n'); out['soul'].append({'title': head.strip(), 'text': strip_md(body.strip())[:900]})
        if soul and not out['soul']:
            out['soul'].append({'title': 'Who they are', 'text': strip_md(soul)[:900]})
        for key, name in (('memory', 'MEMORY.md'), ('user', 'USER.md')):
            f = d / 'memories' / name
            if f.exists():
                out[key] = [strip_md(x.strip())[:700] for x in read(f, 200_000).split('§') if x.strip()][:60]
        for sk in sorted((d / 'skills').glob('*/*/SKILL.md'))[:200]:
            t = read(sk, 6000); m = re.search(r'^description:\s*"?(.+?)"?\s*$', t, re.M)
            out['skills'].setdefault(sk.parent.parent.name, []).append({'name': sk.parent.name, 'text': m.group(1)[:300] if m else ''})
        out['plugins'] = sorted(p.name for p in (d / 'plugins').iterdir() if p.is_dir() and not p.name.startswith(('.', '_'))) if (d / 'plugins').is_dir() else []
        cfg = read(d / 'config.yaml', 100_000) if (d / 'config.yaml').exists() else ''
        m = re.search(r'^model:\s*\n((?:[ \t]+.*\n)+)', cfg, re.M)
        if m:
            mm = re.search(r'^\s+default:\s*(\S+)', m.group(1), re.M); pv = re.search(r'^\s+provider:\s*(\S+)', m.group(1), re.M)
            out['model'], out['provider'] = (mm.group(1).strip('\'"') if mm else ''), (pv.group(1).strip('\'"') if pv else '')
        return out
    return _cores.setdefault(aid, Memo(120)).get(make)


def desk(agents):
    def make():
        today, now = date.today(), time.time()
        own = owners(agents)
        names = {a['id']: a['name'] for a in agents}
        waiting, doing, done, docs, leads, jobs, problems = [], [], [], [], [], [], []
        per = {a['id']: {'folders': []} for a in agents}
        for top, aid in sorted(own.items()):
            per.setdefault(aid, {'folders': []})['folders'].append(top)
            d = ROOT / top
            scan_notes(aid, d, today, waiting, doing, done)
            docs += docs_for(aid, d)
            leads += leads_for(aid, d)
        link_drafts(leads, docs)

        for a in agents:
            for j in jobs_for(a['id']):
                runs = cron_runs(a['id'], j, 14) if not j.get('no_agent') else []
                sched = j.get('schedule_display') or (j.get('schedule') or {}).get('display') or ''
                row = {'agent': a['id'], 'id': j.get('id'), 'name': j.get('name'), 'schedule': sched, 'enabled': bool(j.get('enabled')),
                       'state': j.get('state'), 'next': ts(j.get('next_run_at')), 'last': ts(j.get('last_run_at')), 'status': j.get('last_status'),
                       'error': plain_error(j.get('last_error')) if j.get('last_status') == 'error' else '', 'runs': len(runs),
                       'streak': j.get('failure_streak') or 0}
                row['_key'] = (j.get('provider') or '', j.get('model') or '', bool(j.get('no_agent')))
                jobs.append(row)
                keep = runs if len(runs) <= 6 else runs[:3]      # chatty minute-by-minute jobs: only their latest
                for r in keep:
                    if r['failed']:
                        continue
                    done.append({'agent': a['id'], 'kind': 'run', 'title': j.get('name'), 'detail': r['summary'], 'at': r['t'], 'run': r['path']})
                if runs and runs[0]['needs'] and now - runs[0]['t'] < 7 * 86400:
                    n = runs[0]['needs']
                    waiting.append({'agent': a['id'], 'kind': 'run', 'title': split_title(n)[0], 'detail': split_title(n)[1], 'group': f"From {j.get('name')}",
                                    'at': runs[0]['t'], 'run': runs[0]['path'], 'due': (find_due(n, today) or '') and str(find_due(n, today))})

        # A failure is only news if nothing has proved it fixed since. A credit or login failure counts as fixed when
        # another job of the same agent on the same model has run fine after it, or (until the next run says) when the
        # agent's settings were changed after it.
        keys = {id(r): r.pop('_key') for r in jobs}
        for row in jobs:
            key = keys[id(row)]
            if not (row['error'] and row['enabled']):
                continue
            fix = 'you' if 'credit' in row['error'] or 'login' in row['error'] else 'retry'
            if fix == 'you':
                tf = row['last'] or 0
                proof = max((o for o in jobs if o is not row and o['agent'] == row['agent'] and keys[id(o)][:2] == key[:2]
                             and not keys[id(o)][2] and o['status'] == 'ok' and (o['last'] or 0) > tf), key=lambda o: o['last'], default=None)
                cfg = profile_dir(row['agent']) / 'config.yaml'
                changed = cfg.exists() and cfg.stat().st_mtime > tf
                if proof or changed:
                    row['status'], row['was'] = 'recovered', row['error']
                    row['error'] = ''
                    row['note'] = (f"Failed before the fix. {proof['name'].split(': ', 1)[-1]} has run fine on the same model since, so it should work on its next run."
                                   if proof else "Failed before its settings were changed. Its next run will confirm the fix.")
                    continue
            problems.append({'agent': row['agent'], 'title': f"{row['name']} failed", 'detail': row['error'], 'at': row['last'], 'job': row['id'], 'fix': fix})

        merged = {}
        for x in problems:
            k = (x['agent'], x['detail'])
            if k in merged:
                m = merged[k]
                m['jobs'].append(x['title'][:-7])
                m['at'] = max(m['at'] or 0, x['at'] or 0)
            else:
                merged[k] = {**x, 'jobs': [x['title'][:-7]]}
        problems = []
        for m in merged.values():
            if len(m['jobs']) > 1:
                m['title'] = f"{len(m['jobs'])} of {names.get(m['agent'], m['agent'])}’s scheduled jobs failed"
            problems.append(m)
        for x in problems:
            if x['fix'] == 'you':
                waiting.insert(0, {'agent': x['agent'], 'kind': 'fix', 'title': x['title'], 'detail': x['detail'] + ' Jobs: ' + ', '.join(x['jobs']),
                                   'group': 'Broken, needs you', 'at': x['at'], 'urgent': True})

        # drafts waiting to be sent
        by_folder = defaultdict(list)
        for d in docs:
            if d['draft'] and d['kind'] in ('note', 'word') and d['name'].lower() != 'readme.md':
                by_folder[(d['agent'], d['folder'])].append(d)
        for (aid, folder), ds in by_folder.items():
            readme = next((x['path'] for x in docs if x['folder'] == folder and x['name'].lower() == 'readme.md'), None)
            waiting.append({'agent': aid, 'kind': 'drafts', 'title': f"{len(ds)} draft{'s' if len(ds) != 1 else ''} to review in {folder}",
                            'detail': 'Written by ' + names.get(aid, aid) + '. Nothing in a drafts folder has been sent; each needs your read and your go.',
                            'src': readme or ds[0]['path'], 'files': [x['path'] for x in sorted(ds, key=lambda x: x['name'])], 'at': max(x['at'] for x in ds)})

        # files the owner handed the agents
        shared = []
        for p in sorted(INBOX.glob('*'), key=lambda p: -p.stat().st_mtime)[:40] if INBOX.is_dir() else []:
            if p.name.startswith('.') or p.name == 'README.txt' or p.name.endswith(('.pdf.txt', '.transcript.txt', '.frames')):
                continue
            shared.append({'name': p.name, 'at': p.stat().st_mtime, 'size': p.stat().st_size, 'path': 'inbox/' + p.name,
                           'kind': DOC_EXT.get(p.suffix.lower(), 'file')})

        # the plan(s): checked against the files, and their open decisions fed into what's waiting
        plans = plans_for(own, waiting, now)

        # questions the agents asked the owner (and the plan's own open decisions), one queue; Needs-you lines they replace leave
        try:
            import questions as QS
            questions = QS.collect(own, today, now)
            waiting[:] = [w for w in waiting if not QS.covered(w, questions)] + [QS.as_waiting(q) for q in questions['queue']]
        except Exception as e:      # noqa: BLE001  (a broken question must never take the desk down)
            questions = {'queue': [], 'later': [], 'answered': [], 'withdrawn': [], 'secs': 0, 'bad': [{'path': '_desk/questions', 'agent': '', 'id': '', 'errors': [f'{type(e).__name__}: {e}'[:300]]}]}

        # the owner's own marks from the Desk: handled items leave the list (and show as done), snoozed ones wait
        import desk_act as A
        mk, handled, snoozed = A.marks(), [], []
        for lst in (waiting, doing):
            for w in lst:
                w['id'] = A.item_id(w['agent'], w.get('src') or w.get('run'), w['title'])
        keep = []
        for w in waiting:
            m = mk.get(w['id'])
            if m and m['mark'] == 'snooze' and m.get('until', 0) > now:
                snoozed.append({**w, 'until': m['until']})
            elif m and m['mark'] in ('done', 'approve', 'decline'):
                handled.append({**w, 'mark': m['mark'], 'marked': m['at']})
                done.append({'agent': w['agent'], 'kind': 'you', 'title': w['title'], 'detail': {'done': 'You did it', 'approve': 'You approved it',
                             'decline': 'You passed on it'}[m['mark']], 'at': m['at'], 'src': w.get('src'), 'line': w.get('line')})
            else:
                keep.append(w)
        waiting = keep
        ls = A.lead_state()
        for L in leads:
            L['stages'] = []
            for i, r in enumerate(L['rows']):
                st = ls.get(f"{L['path']}#{r[0] if r else ''}")
                L['stages'].append(st['stage'] if st else ('drafted' if i in L['drafts'] else 'new'))

        def due_key(w):
            return (0 if w.get('urgent') else 1, 0 if w.get('due') else 1, w.get('due') or '', -(w.get('at') or 0))
        waiting.sort(key=due_key)
        for w in waiting:
            if w.get('due'):
                w['days'] = (date.fromisoformat(w['due']) - today).days
        week = now - 7 * 86400
        for a in agents:
            p = per.setdefault(a['id'], {'folders': []})
            p.update(waiting=sum(w['agent'] == a['id'] for w in waiting), doing=sum(d['agent'] == a['id'] for d in doing),
                     docs=sum(d['agent'] == a['id'] for d in docs), leads=sum(len(L['rows']) for L in leads if L['agent'] == a['id']),
                     jobs=sum(j['agent'] == a['id'] and j['enabled'] for j in jobs), problems=sum(x['agent'] == a['id'] for x in problems),
                     questions=sum(q['agent'] == a['id'] for q in questions['queue']),
                     week=sum(d['agent'] == a['id'] and (d.get('at') or 0) > week for d in done) + sum(d['agent'] == a['id'] and d['at'] > week for d in docs))
        done.sort(key=lambda d: -(d.get('at') or 0))
        docs.sort(key=lambda d: -d['at'])
        # the numbers behind the pictures
        days = [(date.today() - timedelta(days=k)) for k in range(13, -1, -1)]
        activity = {}
        for a in agents:
            row = []
            for dd in days:
                lo = datetime(dd.year, dd.month, dd.day).timestamp()
                row.append(sum(1 for x in done if x['agent'] == a['id'] and x.get('kind') != 'you' and lo <= (x.get('at') or 0) < lo + 86400)
                           + sum(1 for x in docs if x['agent'] == a['id'] and lo <= x['at'] < lo + 86400))
            if any(row):
                activity[a['id']] = row
        funnel = {st: 0 for st in A.STAGES}
        for L in leads:
            for st in L['stages']:
                funnel[st] += 1
        kinds = Counter(d['kind'] for d in docs)
        return {'days': [str(d) for d in days], 'activity': activity, 'funnel': funnel, 'doc_kinds': kinds, 'handled': handled[-40:], 'snoozed': snoozed,
                'now': now, 'root': str(ROOT), 'per': per, 'waiting': waiting, 'doing': doing, 'done': done[:300], 'docs': docs,
                'leads': leads, 'jobs': sorted(jobs, key=lambda j: (j['agent'], not j['enabled'], j['next'] or 9e12)), 'problems': problems, 'shared': shared,
                'books': {a['id']: b for a in agents if (b := book_for(a['id']))}, 'plans': plans, 'questions': questions}
    return _desk.get(make)


# ---------------------------------------------------------------- serving one file, read-only
def resolve(path):
    """A path under the workspace (or 'inbox/...' under the agents' inbox), or None if it tries to leave them."""
    path = path.lstrip('/')
    base, sub = (INBOX, path[6:]) if path.startswith('inbox/') else (ROOT, path)
    try:
        p = (base / sub).resolve()
        p.relative_to(base.resolve())
    except (ValueError, OSError):
        return None
    if any(part.startswith('.') for part in Path(sub).parts) or not p.is_file():
        return None
    return p


def run_output(path):
    """A scheduled run's report; only files inside a Hermes cron output folder."""
    try:
        p = Path(path).resolve()
        p.relative_to(HERMES.resolve())
    except (ValueError, OSError):
        return None
    return p if '/cron/output/' in str(p) and p.suffix == '.md' and p.is_file() else None


def word_to_html(p):
    r = subprocess.run(['/usr/bin/textutil', '-convert', 'html', '-stdout', str(p)], capture_output=True, timeout=20)
    return r.stdout if r.returncode == 0 else None


TYPES = {'.pdf': 'application/pdf', '.html': 'text/html; charset=utf-8', '.htm': 'text/html; charset=utf-8', '.md': 'text/plain; charset=utf-8',
         '.csv': 'text/plain; charset=utf-8', '.txt': 'text/plain; charset=utf-8', '.json': 'application/json', '.png': 'image/png',
         '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.svg': 'image/svg+xml', '.js': 'text/javascript', '.css': 'text/css',
         '.woff2': 'font/woff2', '.gif': 'image/gif', '.webp': 'image/webp', '.mp4': 'video/mp4', '.m4a': 'audio/mp4'}


# ---------------------------------------------------------------- the map: which files mention which
_links = {}
LINK_RX = re.compile(r'[\w\-./]+\.(?:md|pdf|html?|csv|docx?)\b|\]\(([^)\s]+)\)')


def links(paths):
    """Pairs [a, b]: file a mentions file b (by path or by a unique file name). Cached by file times."""
    docs = [(p, ROOT / p) for p in paths if not p.startswith('inbox/')]
    key = tuple((p, f.stat().st_mtime) for p, f in docs if f.exists())
    if _links.get('key') == key:
        return _links['val']
    by_name = {}
    for p, _ in docs:
        by_name.setdefault(p.rsplit('/', 1)[-1].lower(), []).append(p)
    known = set(p for p, _ in docs)
    out = set()
    for p, f in docs:
        if f.suffix.lower() not in ('.md', '.html', '.htm', '.csv', '.txt'):
            continue
        t = read(f, 300_000)
        here = p.rsplit('/', 1)[0] if '/' in p else ''
        for m in LINK_RX.finditer(t):
            ref = (m.group(1) or m.group(0)).split('#')[0].strip('./')
            ref = re.sub(r'^/?workspace/', '', ref)
            cand = None
            for c in (ref, f'{here}/{ref}', os.path.normpath(f'{here}/{ref}')):
                if c in known:
                    cand = c; break
            if not cand:
                hits = [k for k in known if k.endswith('/' + ref)] or by_name.get(ref.rsplit('/', 1)[-1].lower(), [])
                cand = hits[0] if len(hits) == 1 else None
            if cand and cand != p:
                out.add((p, cand))
    val = sorted([a, b] for a, b in out)
    _links.update(key=key, val=val)
    return val
