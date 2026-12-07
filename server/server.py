#!/usr/bin/env python3
"""Consilium's server: what the Hermes agents are doing, what they made and what waits on their owner.

Serves http://127.0.0.1:4791 (the port is `port` in the config) to the Consilium window; any browser on this Mac
works too, at /hud. The watching half of this file (/state, /trace, /frame) only LOOKS:
  - screens: each agent's desktop inside its sandbox (where its browser runs when it is not headless), and an
    optional shared phone container. Frames are grabbed with `docker exec` from the Mac; no port is opened in the VM.
  - actions: the tool calls each agent really made and how they ended, read read-only from Hermes' own store.
Nothing is grabbed unless a page is asking, and nothing here can tap, type or change anything.
Standard library only, so any python3 runs it.
"""
import gzip, hmac, json, os, re, secrets, shutil, sqlite3, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import consilium_config as C
import desk as DESK
import desk_act as ACT

PORT = C.PORT
HOME = Path.home()
HERMES = C.HERMES
HERE = Path(__file__).resolve().parent
DOCKER = shutil.which('docker', path='/opt/homebrew/bin:/usr/local/bin:/usr/bin') or 'docker'
_COLIMA = HOME / '.colima' / 'default' / 'docker.sock'       # used when no docker_host is set and Colima is what runs Docker
DOCKER_ENV = {**os.environ, 'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin',
              **({'DOCKER_HOST': C.DOCKER_HOST} if C.DOCKER_HOST else {'DOCKER_HOST': f'unix://{_COLIMA}'} if _COLIMA.exists() else {})}
PHONE = str(C.get('phone_container', '') or '')              # name of a container whose `screencap -p` shows a phone; '' = none
SPARE = ['#35c9c4', '#b592ff', '#ffb648', '#7fd66b', '#ff8fa3', '#6fb1ff']
HOSTS = {f'127.0.0.1:{PORT}', f'localhost:{PORT}'}
# The Hermes routes can drive the agents, so they need more than a custom header: a key made fresh at every start and
# handed only to Desk's own page (other sites cannot read that page, so they cannot learn it).
DESK_KEY = secrets.token_urlsafe(32)
HERMES_RPC_BLOCK = re.compile(r'^(bot_relay\.|cron\.(submit|status|cancel|recover)$|worker\.|kanban\.run$|a2a\.forward$)')
HERMES_REST_BLOCK = re.compile(r'^/api/(peer|relay)(/|$)')
OFFLINE_SAYS = 'This desk is offline ("offline" in the config): it shows what is on disk and never calls Hermes.'

# One JPEG of an agent's desktop, taken inside its sandbox as the desktop's own user (Hermes' Bot Desktop
# keeps DISPLAY and the X cookie in /tmp/hermes-bot-desktop/<profile>/env while its launcher is alive).
DESK_ENV = ('set -a; for d in /tmp/hermes-bot-desktop/*/; do kill -0 "$(cat "$d/launcher.pid" 2>/dev/null)" 2>/dev/null '
            '&& . "$d/env" && break; done; [ -n "$DISPLAY" ] || exit 3; ')
GRAB = ('import io, sys\nfrom PIL import ImageGrab\nimg = ImageGrab.grab(xdisplay=sys.argv[1])\n'
        'img.thumbnail((int(sys.argv[2]), int(sys.argv[3])))\nbuf = io.BytesIO()\n'
        'img.convert("RGB").save(buf, "JPEG", quality=int(sys.argv[4]), optimize=True)\nsys.stdout.buffer.write(buf.getvalue())')


def docker(args, timeout=12):
    try:
        return subprocess.run([DOCKER, *args], capture_output=True, timeout=timeout, env=DOCKER_ENV)
    except (subprocess.TimeoutExpired, OSError):
        return subprocess.CompletedProcess(args, 124, b'', b'')


class Cache:
    """Remember a value for a short while; one caller refreshes it, the rest get the last one."""
    def __init__(self, ttl):
        self.ttl, self.at, self.val, self.lock = ttl, 0.0, None, threading.Lock()

    def get(self, make):
        if time.time() - self.at < self.ttl:
            return self.val
        if not self.lock.acquire(blocking=self.val is None):
            return self.val
        try:
            if time.time() - self.at >= self.ttl:
                self.val, self.at = make(), time.time()
        finally:
            self.lock.release()
        return self.val


# ---------------------------------------------------------------- who the agents are
def agents():
    """The default Hermes profile and every named one, found on disk; names and colours may come from the config."""
    out = [{'id': 'default', 'name': C.agent_name('default'), 'db': HERMES / 'state.db'}]
    for p in sorted((HERMES / 'profiles').glob('*/state.db')):
        out.append({'id': p.parent.name, 'name': C.agent_name(p.parent.name), 'db': p})
    spare = iter(SPARE * 6)
    for a in out:
        a['color'] = (C.AGENTS.get(a['id']) or {}).get('color') or next(spare)
    return out


def seats():
    """Everyone at the Desk's table: the Hermes agents, plus Claude (Claude Code, no Hermes store) when it is switched on."""
    return agents() + ([{'id': 'claude', 'name': 'Claude', 'db': None, 'color': '#d97757'}] if C.CLAUDE['enabled'] else [])


# ---------------------------------------------------------------- screens
_containers = Cache(2.5)
_desk_up: dict = {}
_frames: dict = {}


def containers():
    def make():
        if C.OFFLINE:
            return {'ok': False, 'phone': False, 'desks': {}}
        p = docker(['ps', '--format', '{{.Names}}|{{.Label "hermes-profile"}}'], 8)
        rows = [l.split('|', 1) for l in p.stdout.decode(errors='replace').splitlines() if '|' in l]
        return {'ok': p.returncode == 0, 'phone': bool(PHONE) and any(n == PHONE for n, _ in rows), 'desks': {prof: n for n, prof in rows if prof}}
    return _containers.get(make)


def desk_up(profile, name):
    """Is a desktop (a screen the browser can show on) running in this agent's sandbox? Checked every 4 s."""
    c = _desk_up.setdefault(profile, Cache(4))
    return c.get(lambda: docker(['exec', '-u', 'pn', name, 'bash', '-c', DESK_ENV + 'echo up'], 8).stdout.strip() == b'up')


def grab(surface, small=False):
    """JPEG bytes of one screen, or None. Cached a moment so several viewers cost one grab."""
    w, h, q = (640, 640, 60) if small else (1280, 1000, 72)
    c = _frames.setdefault((surface, small), Cache(0.7))

    def make():
        cs = containers()
        if surface == 'phone':
            if not cs['phone']:
                return None
            png = docker(['exec', PHONE, 'screencap', '-p'], 15).stdout
            if not png.startswith(b'\x89PNG'):
                return None
            with tempfile.TemporaryDirectory() as d:
                src, dst = Path(d) / 's.png', Path(d) / 's.jpg'
                src.write_bytes(png)
                r = subprocess.run(['/usr/bin/sips', '-s', 'format', 'jpeg', '-s', 'formatOptions', str(q), '-Z', str(max(w, h)),
                                    str(src), '--out', str(dst)], capture_output=True)
                return dst.read_bytes() if r.returncode == 0 and dst.is_file() else None
        name = cs['desks'].get(surface.removeprefix('desk:'))
        if not name:
            return None
        jpg = docker(['exec', '-u', 'pn', name, 'bash', '-c', DESK_ENV + 'exec python3 -c "$0" "$DISPLAY" "$1" "$2" "$3"', GRAB, str(w), str(h), str(q)], 15).stdout
        return jpg if jpg.startswith(b'\xff\xd8') else None
    return c.get(make)


# ---------------------------------------------------------------- what the agents did
def clip(t, n):
    t = re.sub(r'\s+', ' ', str(t or '')).strip()
    return t[:n] + ('…' if len(t) > n else '')


def host(url):
    m = re.match(r'^[a-z]+://([^/?#]+)', str(url or ''))
    return m.group(1).removeprefix('www.') if m else clip(url, 50)


def describe(tool, a):
    """One plain line for a tool call, and which screen (if any) it happens on."""
    g = lambda *ks: next((a[k] for k in ks if a.get(k) not in (None, '')), '')  # noqa: E731
    if tool.startswith('phone_'):
        s = 'phone'
        if tool == 'phone_screen': return 'looked at the phone', s
        if tool == 'phone_tap': return (f"tapped “{clip(a['text'], 40)}” on the phone" if a.get('text') else f"tapped the phone at {a.get('x')},{a.get('y')}"), s
        if tool == 'phone_swipe': return f"swiped {g('direction') or 'across'} on the phone", s
        if tool == 'phone_type': return f"typed “{clip(a.get('text'), 40)}” on the phone", s
        if tool == 'phone_key': return f"pressed {g('key')} on the phone", s
        act, what = g('action') or 'list', g('package', 'url', 'query', 'apk')
        return {'list': 'listed the phone’s apps', 'open': f'opened {clip(what, 50)} on the phone', 'stop': f'closed {what} on the phone',
                'store': f'opened the Play Store for {clip(what, 40)}', 'install': f'installed {clip(what, 50)} on the phone',
                'uninstall': f'removed {what} from the phone'}.get(act, f'phone app {act}'), s
    if tool.startswith('browser') or tool.startswith('computer'):
        s = 'desk'
        if a.get('url'): return f"browser: opened {host(a['url'])}", s
        act = g('action', 'command') or tool.split('_', 1)[-1]
        detail = g('text', 'query', 'ref', 'selector', 'element', 'key', 'coordinate')
        return f"{'screen' if tool.startswith('computer') else 'browser'}: {act}" + (f' “{clip(detail, 40)}”' if detail else ''), s
    if tool in ('terminal', 'execute_code', 'code_execution'): return 'ran: ' + clip(g('command', 'code'), 70), None
    if tool in ('web_search', 'x_search'): return 'searched: ' + clip(g('query', 'q'), 60), None
    if tool in ('web_extract', 'web_fetch'): return 'read ' + (host(g('url')) if g('url') else clip(', '.join(map(host, a.get('urls') or [])), 60)), None
    if tool in ('read_file', 'write_file', 'patch', 'search_files'): return f"{tool.replace('_', ' ')}: " + clip(g('path', 'pattern', 'file_path'), 60), None
    first = next((f'{k}={clip(v, 40)}' for k, v in a.items() if isinstance(v, (str, int, float)) and v not in ('', None)), '')
    return f"{tool.replace('_', ' ')}" + (f' ({first})' if first else ''), None


def outcome(content):
    """(ok, short error) from a tool's reply."""
    c = str(content or '')
    try:
        j = json.loads(c)
        if isinstance(j, dict):
            if j.get('ok') is False or j.get('success') is False or j.get('error') or j.get('refused'):
                return False, clip(j.get('refused') or j.get('error') or 'failed', 110)
            return True, ''
    except ValueError:
        pass
    low = c[:200].lower()
    return (False, clip(c, 110)) if low.startswith(('error', 'traceback', '{"error')) else (True, '')


def feed_for(agent, since, limit=40):
    try:
        c = sqlite3.connect(f"file:{agent['db']}?mode=ro", uri=True, timeout=1)
        rows = c.execute("""select m.timestamp, m.role, m.content, m.tool_calls, m.tool_call_id, m.tool_name, coalesce(s.source, '')
                            from messages m join sessions s on s.id = m.session_id
                            where m.timestamp > ? and m.role in ('assistant', 'tool') order by m.timestamp desc, m.id desc limit ?""", (since, limit * 3)).fetchall()
        c.close()
    except sqlite3.Error:
        return []
    rows.reverse()
    items, by_id = [], {}
    for t, role, content, calls, call_id, tool_name, source in rows:
        if role == 'assistant':
            try:
                calls = json.loads(calls) if calls else []
            except ValueError:
                calls = []
            for call in calls if isinstance(calls, list) else []:
                fn = call.get('function') or {}
                try:
                    a = json.loads(fn.get('arguments') or '{}')
                except ValueError:
                    a = {}
                text, surf = describe(fn.get('name') or '?', a if isinstance(a, dict) else {})
                it = {'t': t, 'agent': agent['id'], 'kind': 'did', 'text': text, 'state': 'running', 'bg': source == 'cron',
                      'surface': f"desk:{agent['id']}" if surf == 'desk' else surf}
                by_id[call.get('id') or call.get('call_id')] = it
                items.append(it)
            said = clip(content, 150)
            if said and not calls:
                items.append({'t': t, 'agent': agent['id'], 'kind': 'said', 'text': said, 'bg': source == 'cron'})
        elif call_id in by_id:
            ok, err = outcome(content)
            by_id[call_id].update(state='ok' if ok else 'failed', took=round(t - by_id[call_id]['t'], 1), **({'error': err} if err else {}))
    for it in items:   # a call with no reply after 10 minutes is not "running" any more; the turn was cut short
        if it.get('state') == 'running' and time.time() - it['t'] > 600:
            it['state'] = 'unknown'
    return items[-limit:]


# ---------------------------------------------------------------- one task, step by step (the zoomed-in view)
def _unwrap(calls):
    """Hermes sometimes batches several tools inside one `tool_call` wrapper: show the real ones."""
    out = []
    for call in calls if isinstance(calls, list) else []:
        fn = call.get('function') or {}
        try:
            a = json.loads(fn.get('arguments') or '{}')
        except ValueError:
            a = {}
        a = a if isinstance(a, dict) else {}
        cid = call.get('id') or call.get('call_id')
        inner = a.get('calls') if fn.get('name') == 'tool_call' and isinstance(a.get('calls'), list) else None
        if inner:
            for i, c in enumerate(inner):
                args = c.get('arguments') if isinstance(c, dict) else {}
                out.append((cid, i, len(inner), str((c or {}).get('name') or '?'), args if isinstance(args, dict) else {}))
        else:
            out.append((cid, 0, 1, fn.get('name') or '?', a))
    return out


def _body(t, n):
    t = str(t or '').strip()
    return t[:n] + (f'\n… ({len(t) - n:,} more characters)' if len(t) > n else '')


def _job_for(ag, started):
    """Name of the scheduled job whose run began when this session did (read-only)."""
    try:
        home = Path(ag['db']).parent
        names = {j['id']: j.get('name') or '' for j in json.loads((home / 'cron' / 'jobs.json').read_text()).get('jobs', []) if not j.get('no_agent')}
        c = sqlite3.connect(f"file:{home / 'cron' / 'executions.db'}?mode=ro", uri=True, timeout=1)
        rows = c.execute("select job_id, started_at from executions where started_at is not null order by claimed_at desc limit 80").fetchall()
        c.close()
        from datetime import datetime
        best = None
        for jid, st in rows:
            if jid not in names:
                continue
            d = abs(datetime.fromisoformat(st).timestamp() - float(started or 0))
            if d < 45 and (best is None or d < best[0]):
                best = (d, names[jid])
        return best[1] if best else None
    except (OSError, ValueError, sqlite3.Error, TypeError):
        return None


def trace(agent_id, session=None, after=0):
    """The live transcript of one agent's task: its thinking, each tool call with what it sent and got back,
    and what it said. Read-only from Hermes' own store, which is written step by step while the turn runs."""
    ag = next((a for a in agents() if a['id'] == agent_id), None)
    if not ag:
        return None
    now = time.time()
    try:
        c = sqlite3.connect(f"file:{ag['db']}?mode=ro", uri=True, timeout=1)
        live = c.execute("""select m.session_id, max(m.timestamp), count(*), coalesce(s.display_name, s.title, ''), coalesce(s.source, ''),
                                   coalesce(s.model, ''), s.started_at, coalesce(s.input_tokens, 0), coalesce(s.output_tokens, 0)
                            from messages m join sessions s on s.id = m.session_id where m.timestamp > ?
                            group by m.session_id order by max(m.timestamp) desc limit 8""", (now - 1800,)).fetchall()
        sessions = [{'id': r[0], 'last': r[1], 'n': r[2], 'label': re.sub(r'\s*·\s*\w{3} \d\d \d\d:\d\d$', '', r[3]) or ('Scheduled job' if r[4] == 'cron' else 'Conversation'),
                     'source': r[4], 'model': r[5], 'started': r[6], 'tokens_in': r[7], 'tokens_out': r[8], 'active': now - r[1] < 75} for r in live]
        for x in sessions:      # a running job's session has no name until it ends: take it from the scheduler's own run record
            if x['source'] == 'cron' and x['label'] == 'Scheduled job':
                x['label'] = _job_for(ag, x['started']) or x['label']
        sid = session if session and any(x['id'] == session for x in sessions) else (sessions[0]['id'] if sessions else None)
        if session and not sid:      # an older session asked for by id
            sid = session
        cols = "id, timestamp, role, content, tool_calls, tool_call_id, tool_name, coalesce(reasoning, reasoning_content, '')"
        if not sid:
            rows = []
        elif int(after) <= 0:        # first look: the newest stretch of the task, oldest first
            rows = c.execute(f"select {cols} from messages where session_id = ? order by id desc limit 160", (sid,)).fetchall()[::-1]
        else:
            rows = c.execute(f"select {cols} from messages where session_id = ? and id > ? order by id limit 400", (sid, int(after))).fetchall()
        first = c.execute("select min(id) from messages where session_id = ?", (sid,)).fetchone()[0] if sid else None
        c.close()
    except sqlite3.Error as e:
        return {'error': str(e)[:120], 'sessions': [], 'steps': []}
    steps, last_id = [], int(after)
    for mid, t, role, content, calls, call_id, tool_name, reasoning in rows:
        last_id = max(last_id, mid)
        if role == 'user':
            txt = str(content or '')
            m = re.search(r'\n(You are [^\n]{0,400})', txt)          # a job's own brief sits after the loaded skills
            steps.append({'id': mid, 't': t, 'kind': 'brief', 'first': mid == first, 'chars': len(txt),
                          'text': _body(m.group(1) if (m and len(txt) > 3000) else txt, 700)})
        elif role == 'assistant':
            if reasoning.strip():
                steps.append({'id': f'{mid}r', 't': t, 'kind': 'think', 'text': _body(reasoning, 6000)})
            try:
                calls = json.loads(calls) if calls else []
            except ValueError:
                calls = []
            if str(content or '').strip():
                steps.append({'id': f'{mid}s', 't': t, 'kind': 'say', 'text': _body(content, 8000), 'final': not calls})
            for cid, i, n, name, a in _unwrap(calls):
                text, surf = describe(name, a)
                steps.append({'id': f'{mid}c{cid}{i}', 't': t, 'kind': 'call', 'call': cid, 'part': i, 'parts': n, 'tool': name, 'text': text,
                              'args': _body(json.dumps(a, indent=1, ensure_ascii=False), 2500),
                              'surface': (f'desk:{agent_id}' if surf == 'desk' else surf)})
        elif role == 'tool':
            ok, err = outcome(content)
            steps.append({'id': f'{mid}t', 't': t, 'kind': 'result', 'call': call_id, 'tool': tool_name or '', 'ok': ok, 'error': err,
                          'chars': len(str(content or '')), 'text': _body(content, 2500)})
    return {'now': now, 'agent': agent_id, 'session': sid, 'sessions': sessions, 'steps': steps, 'last': last_id, 'earlier': bool(rows) and first is not None and rows[0][0] > first and int(after) <= 0}


_state = Cache(0.9)


def state():
    def make():
        now, ags, cs = time.time(), agents(), containers()
        feed = sorted((it for a in ags for it in feed_for(a, now - 6 * 3600)), key=lambda i: i['t'])[-60:]
        surfaces = [{'id': 'phone', 'label': 'Phone', 'short': 'Phone', 'live': cs['phone'], 'shape': 'tall'}] if PHONE else []
        for a in ags:
            name = cs['desks'].get(a['id'])
            surfaces.append({'id': f"desk:{a['id']}", 'label': f"{a['name']}’s screen", 'short': a['name'], 'agent': a['id'], 'shape': 'wide',
                             'live': bool(name) and bool(desk_up(a['id'], name))})
        last = {}
        for it in feed:
            if it.get('surface'):
                last[it['surface']] = it['t']
        try:    # a phone plugin may note every use, including ones not yet written to the store
            ph = json.loads((HERMES / PHONE / 'state.json').read_text()) if PHONE else {}
            last['phone'] = max(last.get('phone', 0), float(ph.get('at') or 0))
        except (OSError, ValueError):
            pass
        for s in surfaces:
            s['last_used'] = last.get(s['id'])
        live = [s for s in surfaces if s['live']]
        recent = sorted((s for s in live if s['last_used'] and now - s['last_used'] < 900), key=lambda s: -s['last_used'])
        focus = (recent or live or [{'id': None}])[0]['id']
        who = []
        for a in ags:
            mine = [i for i in feed if i['agent'] == a['id']]
            running = [i for i in mine if i.get('state') == 'running']
            who.append({'id': a['id'], 'name': a['name'], 'color': a['color'], 'busy': bool(running) or bool(mine and now - mine[-1]['t'] < 20),
                        'last': mine[-1]['t'] if mine else None})
        if C.CLAUDE['enabled']:
            who.append({'id': 'claude', 'name': 'Claude', 'color': '#d97757', 'busy': bool(ACT.thread('claude').busy), 'last': None})
        return {'now': now, 'sandbox_up': cs['ok'], 'agents': who, 'surfaces': surfaces, 'focus': focus, 'feed': feed[-30:]}
    return _state.get(make)


# ---------------------------------------------------------------- document thumbnails (Quick Look, cached by file and time)
THUMBS = C.STATE / 'thumbs'


def thumb(path):
    p = DESK.resolve(path)
    if not p:
        return None
    key = __import__('hashlib').sha1(f'{p}|{p.stat().st_mtime}'.encode()).hexdigest()[:16]
    out = THUMBS / f'{key}.png'
    if not out.is_file():
        THUMBS.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(['/usr/bin/qlmanage', '-t', '-s', '520', '-o', d, str(p)], capture_output=True, timeout=25)
            got = next(Path(d).glob('*.png'), None)
            if not got:
                return None
            shutil.move(str(got), out)
    return out.read_bytes()


# ---------------------------------------------------------------- http
def plugin_copy(src_agent, dst_agent, name):
    """Copy a hand-built plugin's code folder from one agent's plugins to another's. It only places the files:
    turning it on is a separate step the page takes through Hermes, so Hermes' own checks still apply.
    A plugin that came from Hermes' catalog is not copied; the page installs it through Hermes so it stays updatable."""
    ok = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
    if not (ok.fullmatch(src_agent) and ok.fullmatch(dst_agent) and ok.fullmatch(name)) or src_agent == dst_agent:
        return {'ok': False, 'error': 'bad request'}
    home = lambda a: HERMES if a == 'default' else HERMES / 'profiles' / a   # noqa: E731
    src, dst_home = home(src_agent) / 'plugins' / name, home(dst_agent)
    if not dst_home.is_dir() or src.is_symlink() or not src.is_dir() or not any((src / f).is_file() for f in ('plugin.yaml', 'plugin.json')):
        return {'ok': False, 'error': 'That plugin folder was not found.'}
    try:
        return {'ok': True, 'result': {'catalog_name': str(json.loads((src / '.hermes-catalog.json').read_text())['catalog_name'])}}
    except (OSError, ValueError, KeyError):
        pass
    dst = dst_home / 'plugins' / name
    if dst.exists() or dst.is_symlink():
        return {'ok': False, 'error': f'{dst_agent} already has a plugin folder called {name}.'}
    dst.parent.mkdir(exist_ok=True)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.git'))
    return {'ok': True, 'result': {'copied': True}}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, ctype, body):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        if len(body) > 4096 and ('json' in ctype or 'html' in ctype or 'text' in ctype) and 'gzip' in (self.headers.get('Accept-Encoding') or ''):
            body = gzip.compress(body, 5); self.send_header('Content-Encoding', 'gzip')     # the desk state shrinks several times over
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get('Host') not in HOSTS:     # only pages opened on this Mac, by this address
            return self.send_error(403)
        u = urlparse(self.path)
        try:
            if u.path == '/':
                self.send_response(302); self.send_header('Location', '/hud'); self.send_header('Content-Length', '0'); self.end_headers()
                return
            if u.path == '/state':
                return self._send(200, 'application/json', json.dumps(state()).encode())
            if u.path in ('/hud', '/hud/'):
                return self._send(200, 'text/html; charset=utf-8', self._page(HERE / 'hud' / 'index.html'))
            if u.path.startswith('/hermes/'):
                return self._hermes_get(u)
            if u.path.startswith('/hud/'):
                f = (HERE / 'hud' / u.path[5:]).resolve()
                if f.is_file() and (HERE / 'hud') in f.parents:
                    if f.suffix == '.html':        # Desk's own pages get the per-start key
                        return self._send(200, 'text/html; charset=utf-8', self._page(f))
                    return self._send(200, DESK.TYPES.get(f.suffix, 'application/octet-stream'), f.read_bytes())
                return self.send_error(404)
            if u.path == '/desk/chat':
                return self._send(200, 'application/json', json.dumps(ACT.chat_state(parse_qs(u.query).get('agent', [''])[0])).encode())
            if u.path == '/desk/draft':
                d = ACT.draft_parts(parse_qs(u.query).get('p', [''])[0])
                return self._send(200, 'application/json', json.dumps(d).encode()) if d else self.send_error(404)
            if u.path == '/desk/thumb':
                img = thumb(parse_qs(u.query).get('p', [''])[0])
                return self._send(200, 'image/png', img) if img else self._send(204, 'image/png', b'')
            if u.path == '/desk/state':
                return self._send(200, 'application/json', json.dumps(DESK.desk(seats())).encode())
            if u.path == '/desk/learn/history':      # the "Learned" drawer
                import learn as LEARN
                return self._json(LEARN.history())
            if u.path == '/desk/bookstats':          # the Book tab's windows, timeline and strategy periods (read-only)
                ag = parse_qs(u.query).get('agent', [''])[0]
                if not re.fullmatch(r'[a-z0-9_-]{1,40}', ag):
                    return self.send_error(400)
                import bookstats as BOOKSTATS
                return self._json(BOOKSTATS.stats_for(ag))
            if u.path.startswith('/desk/f/'):
                return self._file(unquote(u.path[8:]), parse_qs(u.query).get('as', [''])[0])
            if u.path == '/desk/core':
                ag = parse_qs(u.query).get('agent', [''])[0]
                if not re.fullmatch(r'[a-z0-9_-]{1,40}', ag):
                    return self.send_error(400)
                return self._send(200, 'application/json', json.dumps(DESK.core_for(ag)).encode())
            if u.path == '/desk/links':
                st = DESK.desk(seats())
                ag = parse_qs(u.query).get('agent', [''])[0]
                return self._send(200, 'application/json', json.dumps(DESK.links([d['path'] for d in st['docs'] if not ag or d.get('agent') == ag])).encode())
            if u.path == '/desk/run':
                p = DESK.run_output(parse_qs(u.query).get('p', [''])[0])
                if not p:
                    return self.send_error(404)
                t = p.read_text(errors='replace')
                m = re.search(r'^## Response\s*\n(.*)', t, re.S | re.M)
                head = '\n'.join(l for l in t.splitlines()[:8] if l.startswith(('# ', '**Run Time', '**Status')))
                return self._send(200, 'text/plain; charset=utf-8', (head + '\n\n' + (m.group(1) if m else '_(no written report in this run)_')).encode())
            if u.path == '/trace':
                q = parse_qs(u.query)
                ag = q.get('agent', [''])[0]
                if not re.fullmatch(r'[a-z0-9_-]{1,40}', ag):
                    return self.send_error(400)
                try:
                    after = int(q.get('after', ['0'])[0])
                except ValueError:
                    after = 0
                t = trace(ag, q.get('session', [None])[0], after)
                return self._send(200, 'application/json', json.dumps(t).encode()) if t is not None else self.send_error(404)
            if u.path == '/frame':
                q = parse_qs(u.query)
                img = grab(q.get('s', [''])[0], small=q.get('small', ['0'])[0] == '1')
                return self._send(200, 'image/jpeg', img) if img else self._send(204, 'image/jpeg', b'')
        except (BrokenPipeError, ConnectionResetError):
            return
        self.send_error(404)

    def do_POST(self):
        # Show a file in Finder. Needs a header a page on another site cannot send without asking first.
        if self.headers.get('Host') not in HOSTS or self.headers.get('X-Desk') != '1':
            return self.send_error(403)
        path = urlparse(self.path).path
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get('Content-Length') or 0), 2_000_000)) or b'{}')
        except ValueError:
            return self.send_error(400)
        if path.startswith('/hermes/'):
            return self._hermes_post(path, body)
        if path in ('/desk/respond', '/desk/stop'):      # answer an agent's approval/question, or stop its turn
            if not self._keyed():
                return self.send_error(403)
            ag = str(body.get('agent') or '')
            if not re.fullmatch(r'[a-z0-9_-]{1,40}', ag):
                return self.send_error(400)
            if C.OFFLINE:
                return self._json({'ok': False, 'error': OFFLINE_SAYS})
            try:
                res = ACT.respond(ag, body) if path == '/desk/respond' else ACT.stop(ag)
            except Exception as e:   # noqa: BLE001
                res = {'ok': False, 'error': str(e)[:300]}
            return self._json(res)
        if path == '/desk/plugin-copy':               # give one agent's hand-built plugin to another agent (Agent setup → Plugins)
            if not self._keyed():
                return self.send_error(403)
            try:
                res = plugin_copy(str(body.get('from') or ''), str(body.get('to') or ''), str(body.get('name') or ''))
            except OSError as e:
                res = {'ok': False, 'error': str(e)[:240]}
            return self._json(res)
        if path == '/desk/learn':                     # "learn this": glossary, cache, or a small model through the Claude CLI (no tools)
            import learn as LEARN
            try:
                res = LEARN.learn(body)
            except Exception as e:   # noqa: BLE001
                res = {'ok': False, 'error': str(e)[:240]}
            return self._json(res)
        if path.startswith('/desk/act/'):
            try:
                res = ACT.act(path[10:], body)
            except (ValueError, OSError, subprocess.SubprocessError) as e:
                res = {'ok': False, 'error': str(e)[:200]}
            DESK._desk.at = 0          # the next look sees the change at once
            return self._send(200, 'application/json', json.dumps(res).encode())
        if path != '/desk/reveal':
            return self.send_error(404)
        p = DESK.resolve(str(body.get('p') or ''))
        if not p:
            return self.send_error(404)
        subprocess.run(['/usr/bin/open', '-R', str(p)], timeout=5)
        self._send(200, 'application/json', b'{"ok":true}')

    def _page(self, f):
        """One of the Desk's own pages, with the per-start key and the setup (owner, seats) it may know."""
        boot = b'<script>window.DESK_KEY=' + json.dumps(DESK_KEY).encode() + b';window.SETUP=' + json.dumps(C.public()).replace('</', '<\\/').encode() + b'</script></head>'
        return f.read_bytes().replace(b'</head>', boot, 1)

    # ------------------------------------------------------------ Hermes (hermes_bridge: the public gateway contract)
    def _keyed(self):
        return hmac.compare_digest(self.headers.get('X-Desk-Key') or '', DESK_KEY)

    def _json(self, obj, code=200):
        return self._send(code, 'application/json', json.dumps(obj, default=str).encode())

    def _hermes_get(self, u):
        if not self._keyed():
            return self.send_error(403)
        if C.OFFLINE:
            return self._json({'ok': False, 'connected': False, 'error': OFFLINE_SAYS, 'events': []})
        import hermes_bridge as HB
        b, q = HB.bridge(), parse_qs(u.query)
        if u.path == '/hermes/status':
            return self._json(b.status())
        if u.path == '/hermes/events':
            return self._json({'events': b.events_since(int(q.get('since', ['0'])[0] or 0))})
        return self.send_error(404)

    def _hermes_post(self, path, body):
        if not self._keyed():
            return self.send_error(403)
        if C.OFFLINE:
            return self._json({'ok': False, 'error': OFFLINE_SAYS})
        import hermes_bridge as HB
        b = HB.bridge()
        try:
            if path == '/hermes/rpc':
                method = str(body.get('method') or '')
                if not re.fullmatch(r'[a-z_][a-z0-9_.]{1,80}', method) or HERMES_RPC_BLOCK.match(method):
                    return self._json({'ok': False, 'error': 'not allowed from Desk'}, 400)
                params = body.get('params') or {}
                if not isinstance(params, dict):
                    return self._json({'ok': False, 'error': 'params must be an object'}, 400)
                return self._json({'ok': True, 'result': b.rpc(method, timeout=min(int(body.get('timeout') or 120), 600), **params)})
            if path == '/hermes/rest':
                method, rpath = str(body.get('method') or 'GET').upper(), str(body.get('path') or '')
                if method not in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE') or not rpath.startswith('/api/') \
                        or HERMES_REST_BLOCK.match(rpath) or '..' in rpath:
                    return self._json({'ok': False, 'error': 'not allowed from Desk'}, 400)
                prof = body.get('profile')
                if prof is not None and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', str(prof)):
                    return self._json({'ok': False, 'error': 'bad profile'}, 400)
                return self._json({'ok': True, 'result': b.rest(method, rpath, prof, body.get('body'), timeout=min(int(body.get('timeout') or 60), 600))})
        except HB.BridgeError as e:
            return self._json({'ok': False, 'error': str(e), 'code': e.code, 'data': e.data})
        except Exception as e:   # noqa: BLE001 - the page shows Hermes' own words
            return self._json({'ok': False, 'error': f'{type(e).__name__}: {e}'[:400]})
        return self.send_error(404)

    def _file(self, path, as_):
        p = DESK.resolve(path)
        if not p:
            return self.send_error(404)
        ext = p.suffix.lower()
        if ext in ('.docx', '.doc') and as_ == 'html':
            body, ctype = DESK.word_to_html(p), 'text/html; charset=utf-8'
            if body is None:
                return self.send_error(500)
        elif p.stat().st_size > 60_000_000:
            return self.send_error(413)
        else:
            body, ctype = p.read_bytes(), DESK.TYPES.get(ext, 'application/octet-stream')
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Access-Control-Allow-Origin', '*')     # sandboxed pages (no origin) may load their own data files
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)


if __name__ == '__main__':
    try:
        srv = ThreadingHTTPServer(('127.0.0.1', PORT), H)
    except OSError:
        sys.exit(0)       # another copy is already serving this port
    srv.daemon_threads = True
    try:                  # the team's digest (_desk/CONTEXT.md) is rebuilt from the ledger at start, then after every change
        import questions as QS
        QS.install_helper()
        QS.refresh_context()
    except Exception:     # noqa: BLE001
        pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
