"""More ways to look at a trader's record, for the Book tab (read-only).

GET /desk/bookstats?agent=<id> returns the raw pieces; the page (hud/bookstats.js) does the sums, so the
window picker is instant:
  fills    every fill on the agent's Hyperliquid account (time, market, direction, closed profit, fee), from the
           exchange's public `userFillsByTime` read. One call, then only what is new, at most once a minute and
           only while someone is looking. No key, never an order.
  changes  the moments the strategy changed: `rules_change` rows in the agent's own trading journal (exact time)
           and the dated entries of its strategy changelog (time of day only when the entry states one).
  score    the daily scoreboard notes (journal lessons tagged `scoreboard`).
Nothing here writes to the agent's files or to the exchange.
"""
import json, re, threading, time
from datetime import datetime

import desk as DESK

REFRESH = 60          # seconds between looks at the exchange
PAGE = 2000           # the exchange returns at most this many fills per call
_fills = {}           # agent -> {'rows': [...], 'at': when read, 'error': str|None, 'busy': bool}
_files = {}           # path -> (mtime, size, parsed)
_lock = threading.Lock()


def _addr(aid):
    """The same account the Book already reads: only an agent that has the trading plugin has one."""
    if not (DESK.profile_dir(aid) / 'plugins' / 'hyperliquid').is_dir():
        return ''
    a = DESK._envfile(aid).get('HYPERLIQUID_MAIN_ADDRESS', '').strip()
    return a if re.fullmatch(r'0x[0-9a-fA-F]{40}', a) else ''


def _row(x):
    return {'t': x['time'] / 1000, 'id': x.get('tid'), 'c': str(x.get('coin', '')).replace('xyz:', ''), 'd': x.get('dir') or '',
            'p': float(x.get('closedPnl') or 0), 'f': float(x.get('fee') or 0)}


def _pull(addr, since_ms):
    """Fills from `since_ms` on, oldest first (a handful of calls at most, and only on the first look)."""
    out, seen, start = [], set(), since_ms
    for _ in range(10):
        got = DESK._hl({'type': 'userFillsByTime', 'user': addr, 'startTime': start})
        new = [x for x in got if x.get('tid') not in seen]
        seen.update(x.get('tid') for x in new)
        out += new
        if len(got) < PAGE:
            break
        last = max(x['time'] for x in got)          # fills can share a millisecond: ask again from it, not past it
        start = last if new and last > start else last + 1
    return out


def _refresh(aid, addr):
    st = _fills[aid]
    try:
        rows = st['rows']
        new = [_row(x) for x in _pull(addr, int(rows[-1]['t'] * 1000) if rows else 0)]
        seen = {r['id'] for r in rows[-PAGE:]}
        rows = sorted(rows + [r for r in new if r['id'] not in seen], key=lambda r: r['t'])
        st.update(rows=rows, at=time.time(), error=None)
    except Exception as e:                       # keep the last good reading, and say it is old
        st['error'] = type(e).__name__
        st['tried'] = time.time()
    finally:
        st['busy'] = False


def fills_for(aid, addr):
    """The page never waits on the exchange after the first look: serve the last reading, refresh in the background."""
    with _lock:
        st = _fills.setdefault(aid, {'rows': [], 'at': 0, 'tried': 0, 'error': None, 'busy': False})
        due = time.time() - max(st['at'], st.get('tried', 0)) > REFRESH and not st['busy']
        if due:
            st['busy'] = True
    if due:
        if st['at']:
            threading.Thread(target=_refresh, args=(aid, addr), daemon=True).start()
        else:
            _refresh(aid, addr)
    return st


def _cached(p, parse):
    try:
        s = p.stat()
    except OSError:
        return None
    key = (s.st_mtime, s.st_size)
    hit = _files.get(str(p))
    if not hit or hit[0] != key:
        hit = _files[str(p)] = (key, parse(p))
    return hit[1]


def _clip(t, n):
    t = re.sub(r'\s+', ' ', str(t or '')).strip()
    return t[:n].rstrip() + ('…' if len(t) > n else '')


def _plain(t):
    return re.sub(r'\*\*|`', '', str(t or ''))


def _val(v):
    return 'none' if v is None else ('on' if v else 'off') if isinstance(v, bool) else f'{v:g}' if isinstance(v, (int, float)) else str(v)


def _journal(p):
    """rules_change rows and scoreboard notes from the agent's trading journal (one JSON object per line)."""
    changes, score, notes, rules = [], [], None, {}      # `rules` = the caps as they stood, to show only what moved
    with open(p, errors='replace') as f:
        for line in f:
            if '"rules_change"' not in line and 'scoreboard' not in line:
                continue
            try:
                x = json.loads(line)
            except ValueError:
                continue
            if not isinstance(x, dict) or not isinstance(x.get('t'), (int, float)):
                continue
            if x.get('kind') == 'rules_change':
                ch = {}
                for k in ('applied_now', 'applies_next_utc_day', 'changed'):
                    if isinstance(x.get(k), dict):
                        ch.update(x[k])
                before = {**rules, **(x['before'] if isinstance(x.get('before'), dict) else {})}
                nums = [f"{k.replace('_', ' ')} {_val(before[k]) + ' → ' if k in before else ''}{_val(v)}"
                        for k, v in ch.items() if k != 'notes' and not (k in before and before[k] == v)]
                rules.update({k: v for k, v in ch.items() if k != 'notes'})
                new_notes = ch.get('notes')
                fresh = ''
                if isinstance(new_notes, str):          # what the rule note says now that it did not say before
                    old = set(re.split(r'(?<=[.;:])\s+', notes or ''))
                    fresh = ' '.join(s for s in re.split(r'(?<=[.;:])\s+', new_notes) if s not in old)
                    notes = new_notes
                text = x.get('reason') or fresh or ''
                changes.append({'t': x['t'] / 1000, 'src': 'rules', 'exact': True, 'title': 'Risk rules changed',
                                'what': _clip('; '.join(nums), 400), 'text': _clip(text, 700)})
            elif x.get('kind') == 'lesson' and 'scoreboard' in (x.get('tags') or []):
                t = str(x.get('text') or '')
                m = re.search(r'start equity ([\d.]+).*?end equity ([\d.]+).*?multiple ([\d.]+).*?\b(HIT|MISS)\b', t, re.S)
                d = re.search(r'SCOREBOARD (\d{4}-\d\d-\d\d)', t)
                score.append({'t': x['t'] / 1000, 'day': d[1] if d else x.get('day'), 'text': _clip(t, 500),
                              **({'start': float(m[1]), 'end': float(m[2]), 'mult': float(m[3]), 'hit': m[4] == 'HIT'} if m else {})})
    return {'changes': changes, 'score': score}


def _when(day, head):
    """A changelog entry's moment in this Mac's time. Entries carry a date; the time of day only sometimes."""
    y, mo, d = map(int, day.split('-'))
    m = re.search(r'\b(\d{1,2}):(\d\d)\b', head)
    try:
        if m and int(m[1]) < 24 and int(m[2]) < 60:
            return datetime(y, mo, d, int(m[1]), int(m[2])).timestamp(), None
        if re.search(r'\bnight\b', head, re.I):
            return datetime(y, mo, d, 21, 0).timestamp(), 'night'
        return datetime(y, mo, d, 12, 0).timestamp(), 'day'
    except ValueError:
        return None, None


def _title(rest):
    s = rest.strip()
    if s.startswith('('):                          # "(what happened)" or "(night): what happened (whose call)"
        depth, end = 0, -1
        for i, ch in enumerate(s):
            depth += ch == '('
            depth -= ch == ')'
            if depth == 0:
                end = i
                break
        if end > 0:
            inner, tail = s[1:end], s[end + 1:].strip()
            timeish = re.fullmatch(r'night|\d{1,2}:\d\d(?:\s*PT)?', inner.strip(), re.I)
            s = inner if not tail else tail if timeish else f'{inner} {tail}'
    s = re.sub(r',?\s*\b\d{1,2}:\d\d(?:\s*PT)?', '', s)          # the time is shown beside the title
    s = re.sub(r'\s+([:,])', r'\1', s).strip(' ,:;')
    return _clip(_plain(s[:1].upper() + s[1:]), 140) or 'Strategy note'


def _changelog(p):
    """Dated entries of the strategy changelog: `## YYYY-MM-DD ...` sections and `- YYYY-MM-DD (who): ...` lines."""
    out, cur = [], None

    def close():
        if cur:
            cur['text'] = _clip(_plain(' '.join(cur.pop('body'))), 700)
            out.append(cur)

    for line in DESK.read(p, 2_000_000).splitlines():
        h = re.match(r'##\s+(\d{4}-\d\d-\d\d)\b(.*)$', line)
        b = None if h else re.match(r'-\s+(\d{4}-\d\d-\d\d)\s*(?:\(([^)]*)\))?\s*:\s*(.+)$', line)
        if h or b:
            close(); cur = None
            day, head = (h[1], h[2]) if h else (b[1], b[2] or '')
            t, approx = _when(day, head)
            if t is None:
                continue
            if h:
                cur = {'t': t, 'src': 'log', 'exact': approx is None, 'approx': approx, 'day': day, 'title': _title(h[2]), 'body': []}
            else:
                first, _, more = b[3].partition('. ')
                cur = {'t': t, 'src': 'log', 'exact': approx is None, 'approx': approx, 'day': day, 'title': _clip(_plain(first[:1].upper() + first[1:].rstrip('.')), 140), 'body': [more or b[3]]}
        elif line.startswith('## '):               # an undated section (e.g. "Testing"): not a change
            close(); cur = None
        elif cur is not None and line.strip():
            cur['body'].append(re.sub(r'^\s*[-*]\s+', '', line.strip()))
    close()
    return out


def stats_for(aid):
    addr = _addr(aid)
    if not addr:
        return {'ok': False, 'why': 'no trading account'}
    st = fills_for(aid, addr)
    home = DESK.profile_dir(aid)
    j = _cached(home / 'plugin-data' / 'hyperliquid' / 'journal.jsonl', _journal) or {'changes': [], 'score': []}
    logf = next(iter(sorted((home / 'skills').glob('*/*/references/strategy-changelog.md'))), None)     # a trading skill may keep one
    log = (_cached(logf, _changelog) if logf else None) or []
    return {'ok': bool(st['at']), 'now': time.time(), 'at': st['at'], 'error': st['error'],
            'fills': st['rows'][-20000:], 'changes': sorted(j['changes'] + log, key=lambda c: c['t']), 'score': j['score']}
