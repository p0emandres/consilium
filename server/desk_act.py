"""The desk's hands: what the owner can do from the Desk, and how it reaches the agents.

Everything here starts from a click by the owner in the Desk. Nothing here sends anything outside this Mac:
  - talk:    a message to an agent, delivered as a real Hermes turn in that agent's canonical "Bot Chat" session
             (the same conversation the owner has with them in the Hermes app), through Hermes' own documented path
             `hermes [-p agent] chat --in ~ -c "Bot Chat" --create-if-missing -Q`; Hermes routes it to the live
             owner or refuses cleanly if another writer holds the chat. -Q keeps Hermes' approvals manual.
             The panel's history is read from that session in the agent's state.db (read-only).
  - marks:   done / approved / not now on an item the agents listed for them (kept in state/desk-marks.json),
             with an optional note to the agent so it updates its own files.
  - leads:   a pipeline stage per lead, kept in <workspace>/_desk/leads.json, where the agents can read it.
  - drafts:  the owner's own edits to a draft, and "mark as sent" (logged to <workspace>/_desk/outreach.csv).
  - jobs:    run now / pause / resume, through Hermes' own cron commands.
  - share:   files into the agents' inbox (~/.hermes/inbox = /inbox in the sandbox).
"""
import csv, hashlib, json, os, re, shutil, subprocess, threading, time
from datetime import datetime
from pathlib import Path

import consilium_config as C
import desk as D

HOME = Path.home()
STATE = C.STATE
DESK_DIR = Path(__file__).resolve().parent.parent
MARKS = STATE / 'desk-marks.json'
CHATS = STATE / 'desk-chat'
SHARED = D.ROOT / '_desk'
HERMES_BIN = shutil.which('hermes', path=f'{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin') or str(HOME / '.local/bin/hermes')
CWD = STATE / 'hermes-cwd'               # an empty folder to run the Hermes CLI from
STAGES = ['new', 'drafted', 'contacted', 'replied', 'meeting', 'won', 'pass']
_lock = threading.Lock()


def item_id(agent, src, title):
    return hashlib.sha1(f'{agent}|{src or ""}|{title}'.encode()).hexdigest()[:12]


def _load(p, default):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return default


def _save(p, v):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + '.tmp')
    tmp.write_text(json.dumps(v, indent=1, ensure_ascii=False))
    tmp.replace(p)


def marks():
    return _load(MARKS, {})


def lead_state():
    return _load(SHARED / 'leads.json', {})


def _ensure_shared():
    SHARED.mkdir(parents=True, exist_ok=True)
    readme = SHARED / 'README.md'
    if not readme.exists():
        readme.write_text(
            f"# _desk: what {C.OWNER} has done from the Desk app\n\n"
            "Written by the Desk app, never by an agent. Read it; don't edit it.\n\n"
            "- `leads.json`: the pipeline stage for each lead, keyed by `<list path>#<lead name>`.\n"
            f"  Stages: new, drafted, contacted, replied, meeting, won, pass. `contacted` means {C.OWNER} sent it themselves.\n"
            "- `outreach.csv`: every message marked as sent in the Desk (when, who, list, draft file, channel).\n")


# ---------------------------------------------------------------- talking to an agent
BOT_CHAT = 'Bot Chat'
DESK_HEAD = re.compile(r'\[Message from [^\n\]]{1,80}?, typed in the Desk app')   # how a message sent from here starts


def _agent_db(agent):
    return D.profile_dir(agent) / 'state.db'


def _bot_chat_row(agent):
    """(session id, model, provider) of the agent's Bot Chat, read-only; None if it has none yet."""
    import sqlite3
    db = _agent_db(agent)
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f'file:{db}?mode=ro', uri=True, timeout=3)
        try:
            return con.execute('select id, model, billing_provider from sessions where title=? '
                               'order by started_at desc limit 1', (BOT_CHAT,)).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None


def _text_of(content):
    if isinstance(content, str) and content[:1] == '[':
        try:
            parts = json.loads(content)
            content = ' '.join(p.get('text', '') for p in parts if isinstance(p, dict))
        except ValueError:
            pass
    return (content or '').strip() if isinstance(content, str) else ''


def _tool_names(raw):
    out = []
    try:
        for c in json.loads(raw or '[]'):
            f = c.get('function') or {}
            name, args = f.get('name') or 'tool', f.get('arguments') or '{}'
            try:
                args = json.loads(args) if isinstance(args, str) else args
            except ValueError:
                args = {}
            calls = args.get('calls') if name == 'tool_call' and isinstance(args, dict) else None
            for sub in (calls if isinstance(calls, list) else [{'name': name, 'arguments': args}]):
                n_ = sub.get('name') or sub.get('tool') or name
                a_ = sub.get('arguments') if isinstance(sub.get('arguments'), dict) else {}
                try:
                    out.append(D_describe(n_, a_))
                except Exception:   # noqa: BLE001
                    out.append(n_)
    except (ValueError, TypeError, AttributeError):
        pass
    return out


def _bridge():
    """The live gateway connection, or None when Hermes is unreachable (then Desk falls back to the CLI path)."""
    if C.OFFLINE:
        return None
    try:
        import hermes_bridge as HB
        b = HB.bridge()
        return b if b.ready.wait(timeout=8) else None
    except Exception:   # noqa: BLE001
        return None


def _prof(agent):
    return 'default' if agent in ('default', '') else agent


def _bot_chat_id(agent):
    b = _bridge()
    if b is None:
        return None
    for p in b.rpc('profiles.list', timeout=30, include_sessions=True).get('profiles', []):
        if p.get('name') == _prof(agent):
            cs = p.get('canonical_session') or {}
            return cs.get('resolved_id') or cs.get('id')
    return None


class Thread:
    """The owner's conversation with one agent: the agent's canonical Hermes "Bot Chat" session (the one the Hermes
    app shows). The local jsonl only carries what the session cannot: a message still on its way, or a failure."""
    def __init__(self, agent):
        self.agent, self.queue, self.live, self.busy = agent, [], None, False
        self.file = CHATS / f'{agent}.jsonl'
        self.prompts = {}        # prompt_id -> approval / clarify waiting for the owner (answered from Desk or any Hermes app)
        self.turn = None         # {'session_id', 'execution_generation', 'admission_id'} of the running turn

    def _local(self):
        try:
            lines = self.file.read_text().splitlines()[-200:]
        except OSError:
            return []
        out = []
        for l in lines:
            try:
                out.append(json.loads(l))
            except ValueError:
                pass
        return out

    def _session(self, n):
        """The owner's messages and the agent's replies from Bot Chat (cron notices and tool rows left out)."""
        import sqlite3
        row = _bot_chat_row(self.agent)
        if not row:
            return []
        try:
            con = sqlite3.connect(f'file:{_agent_db(self.agent)}?mode=ro', uri=True, timeout=3)
            try:
                rows = con.execute('select role, content, tool_calls, timestamp, display_kind from messages '
                                   'where session_id=? and role in ("user","assistant") order by id desc limit ?',
                                   (row[0], n * 6)).fetchall()[::-1]
            finally:
                con.close()
        except sqlite3.Error:
            return []
        out, turn = [], None
        for role, content, calls, ts, kind in rows:
            if role == 'user':
                if kind:            # cron reports, process notices: not part of the conversation with the owner
                    continue
                text = _text_of(content)
                desk = bool(DESK_HEAD.match(text))
                if desk:
                    text = text.split(']\n', 1)[-1].strip()
                turn = None
                out.append({'t': ts, 'who': 'owner', 'text': text, **({'via': 'desk'} if desk else {})})
            else:
                if turn is None:
                    if out and out[-1]['who'] != 'owner':
                        continue    # replies to a cron notice
                    turn = {'t': ts, 'who': 'agent', 'text': '', 'tools': []}
                    out.append(turn)
                turn['t'] = ts
                turn['tools'] += _tool_names(calls)
                text = _text_of(content)
                if kind == 'failed_turn':
                    turn['error'] = (text or 'the turn failed')[:400]
                elif text:
                    turn['text'] = (turn['text'] + '\n\n' + text).strip()
        return [m for m in out if m['who'] == 'owner' or m['text'] or m.get('error')][-n:]

    def _transcript(self, n):
        """The owner's conversation from Bot Chat through Hermes' own `session.transcript` (update-stable)."""
        b = _bridge()
        if b is None:
            return None
        sid = _bot_chat_id(self.agent)
        if not sid:
            return []
        rows, cursor = [], None
        for _ in range(4):                      # page back far enough past cron reports to find n exchanges
            r = b.rpc('session.transcript', timeout=30, profile=_prof(self.agent), session_id=sid, limit=200, order='latest',
                      **({'cursor': cursor} if cursor else {}))
            rows += r.get('rows', [])
            cursor = r.get('next_cursor')
            if not cursor or sum(1 for x in rows if x.get('role') == 'user' and not x.get('display_kind')) >= n:
                break
        rows.sort(key=lambda x: (x.get('timestamp') or 0, x.get('row_id') or 0))
        out, turn = [], None
        for x in rows:
            role, kind, text = x.get('role'), x.get('display_kind'), (x.get('text') or '').strip()
            if role == 'user':
                if kind:
                    turn = 'skip'
                    continue
                desk = bool(DESK_HEAD.match(text))
                if desk:
                    text = text.split(']\n', 1)[-1].strip()
                turn = None
                out.append({'t': x.get('timestamp'), 'who': 'owner', 'text': text, **({'via': 'desk'} if desk else {})})
            elif turn == 'skip' or not out:
                continue
            else:
                if turn is None:
                    turn = {'t': x.get('timestamp'), 'who': 'agent', 'text': '', 'tools': []}
                    out.append(turn)
                turn['t'] = x.get('timestamp')
                if role == 'tool':
                    try:
                        turn['tools'].append(D_describe(x.get('name') or 'tool', {}))
                    except Exception:   # noqa: BLE001
                        turn['tools'].append(x.get('name') or 'tool')
                elif kind == 'failed_turn':
                    turn['error'] = (text or 'the turn failed')[:400]
                elif role == 'assistant' and text:
                    turn['text'] = (turn['text'] + '\n\n' + text).strip()
        return [m for m in out if m['who'] == 'owner' or m['text'] or m.get('error')][-n:]

    def history(self, n=80):
        try:
            msgs = self._transcript(n)
        except Exception:   # noqa: BLE001 - gateway away: read the store directly
            msgs = None
        if msgs is None:
            msgs = self._session(n)
        last = msgs[-1]['t'] if msgs else 0
        # a message just sent (not in the session yet), or a turn that failed before Hermes recorded it
        fresh = time.time() - 900
        extra = [r for r in self._local() if r.get('t', 0) > max(last, fresh) and (r.get('who') == 'owner' or r.get('error'))]
        return (msgs + extra)[-n:]

    def append(self, rec):
        CHATS.mkdir(parents=True, exist_ok=True)
        with open(self.file, 'a') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')

    def say(self, text, ctx=None, quiet=False):
        rec = {'t': time.time(), 'who': 'owner', 'text': text, **({'ctx': ctx} if ctx else {}), **({'quiet': True} if quiet else {})}
        self.append(rec)
        with _lock:
            self.queue.append(rec)
            if not self.busy:
                self.busy = True
                threading.Thread(target=self._run, daemon=True).start()
        return rec

    def _prompt(self, rec):
        head = (f"[Message from {C.OWNER}, typed in the Desk app — the dashboard that shows them your status, to-do and drafts files. "
                "Answer directly and briefly, in plain words. If this changes anything you track, update your own files "
                f"(STATUS.md, TODO.md and the like) so the Desk shows it. Contact, sending and spending stay {C.OWNER}’s call as always.]\n")
        ctx = rec.get('ctx') or {}
        if ctx:
            bits = [f"About: {ctx.get('title')}"]
            if ctx.get('src'):
                bits.append(f"Written in: {C.SANDBOX_MOUNT}/{ctx['src']}" + (f" (line {ctx['line']})" if ctx.get('line') else ''))
            if ctx.get('detail'):
                bits.append(f"What it said: {ctx['detail'][:600]}")
            head += '\n'.join(bits) + '\n\n'
        return head + rec['text']

    def _run(self):
        while True:
            with _lock:
                if not self.queue:
                    self.busy, self.live = False, None
                    return
                rec = self.queue.pop(0)
            self.live = {'t': time.time(), 'text': '', 'tools': []}
            if C.OFFLINE:           # a desk that only looks: say so in the thread, send nothing
                self.append({'t': time.time(), 'who': 'agent', 'text': '', 'tools': [], 'error': 'Not sent: this desk is offline (it never calls Hermes).'})
                continue
            try:
                if self._run_live(rec):
                    continue
            except Exception as x:   # noqa: BLE001 - the live path failed before admission: fall back to the CLI turn
                self.live['note'] = f'live link failed ({type(x).__name__}); used the command line'
            self.live = {'t': time.time(), 'text': '', 'tools': []}
            cmd = [HERMES_BIN] + ([] if self.agent == 'default' else ['-p', self.agent]) + \
                  ['chat', '--in', str(HOME), '-c', BOT_CHAT, '--create-if-missing', '-Q', '--format', 'stream-json', '--query-file', '-']
            row = _bot_chat_row(self.agent)
            if row and row[1]:      # stay on the model this conversation already runs on in the Hermes app
                cmd += ['-m', row[1]] + (['--provider', row[2]] if row[2] else [])
            text, err = '', ''
            try:
                CWD.mkdir(exist_ok=True)
                p = subprocess.Popen(cmd, cwd=str(CWD), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
                killer = threading.Timer(900, p.kill)
                killer.start()
                p.stdin.write(self._prompt(rec))
                p.stdin.close()
                for line in p.stdout:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get('type') == 'text':
                        d = e.get('text', '')
                        if text and text[-1] in '.!?:' and d[:1].isupper():
                            d = ' ' + d
                        text += d
                        self.live['text'] = text
                    elif e.get('type') == 'tool_use':
                        name = e.get('name') or (e.get('tool') or {}).get('name') or 'tool'
                        args = e.get('input') or e.get('arguments') or {}
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except ValueError:
                                args = {}
                        try:
                            line_ = D_describe(name, args if isinstance(args, dict) else {})
                        except Exception:
                            line_ = name
                        self.live['tools'].append(line_)
                        if text and not text.endswith('\n'):
                            text += '\n'
                    elif e.get('type') == 'result':
                        text = text or e.get('text') or ''
                        err = e.get('error') or ''
                killer.cancel()
                p.wait(timeout=10)
            except Exception as x:   # noqa: BLE001 - any failure becomes a visible line in the thread
                err = repr(x)
            self.append({'t': time.time(), 'who': 'agent', 'text': text.strip() or ('(no answer)' if not err else ''),
                         'tools': self.live['tools'], **({'error': err[:400]} if err else {})})


def _run_live_impl(self, rec):
    """One turn through the gateway: resume Bot Chat, submit, stream events. True when Hermes took the message."""
    import queue as _q
    import uuid
    b = _bridge()
    if b is None:
        return False
    prof, sid = _prof(self.agent), _bot_chat_id(self.agent)
    if not sid:
        return False                                   # no Bot Chat yet: the CLI path creates it the documented way
    snap = b.rpc('session.resume', timeout=60, profile=prof, session_id=sid, omit_messages=True)
    b.remember(prof, sid, snap)
    for pr in snap.get('prompts') or []:              # approvals already waiting when we attach
        if pr.get('prompt_id'):
            self.prompts[pr['prompt_id']] = {**pr, 'session_id': sid}
    inbox = _q.Queue()
    listener = lambda ev: inbox.put(ev) if ev.get('session_id') == sid else None   # noqa: E731
    b.on_event(listener)
    try:
        receipt = b.rpc('prompt.submit', timeout=60, profile=prof, session_id=sid, input_id=uuid.uuid4().hex,
                        text=self._prompt(rec))
        adm = receipt.get('admission_id')
        self.turn = {'session_id': sid, 'admission_id': adm, 'execution_generation': receipt.get('execution_generation')}
        self.live['queued'] = receipt.get('status') == 'queued'
        text, err, deadline = '', '', time.time() + 1800
        while time.time() < deadline:
            try:
                ev = inbox.get(timeout=5)
            except _q.Empty:
                continue
            typ, pl = ev.get('type'), ev.get('payload') or {}
            if typ in ('approval.request', 'clarify.request'):
                self.prompts[pl.get('prompt_id')] = {**pl, 'kind': typ.split('.')[0], 'session_id': sid}
                continue
            if typ in ('approval.settled', 'clarify.settled', 'approval.cancelled'):
                self.prompts.pop(pl.get('prompt_id'), None)
                continue
            if ev.get('admission_id') != adm:
                continue
            if ev.get('execution_generation'):
                self.turn['execution_generation'] = ev['execution_generation']
            if typ == 'message.start':
                self.live['queued'] = False
            elif typ == 'message.delta' and pl.get('text'):
                text += pl['text']
                self.live['text'] = text
            elif typ in ('reasoning.delta', 'thinking.delta'):
                self.live['thinking'] = True
            elif typ == 'tool.start':
                try:
                    self.live['tools'].append(D_describe(pl.get('name') or 'tool', pl.get('args') if isinstance(pl.get('args'), dict) else {}))
                except Exception:   # noqa: BLE001
                    self.live['tools'].append(pl.get('name') or 'tool')
                if text and not text.endswith('\n'):
                    text += '\n'
            elif typ == 'message.complete':
                text = pl.get('text') or text
                if pl.get('error') or pl.get('status') not in (None, 'complete', 'completed', 'ok', 'success'):
                    err = str(pl.get('error') or pl.get('status') or '')
                break
        else:
            err = 'still running after 30 minutes; it carries on in Hermes'
        self.append({'t': time.time(), 'who': 'agent', 'text': text.strip() or ('(no answer)' if not err else ''),
                     'tools': self.live['tools'], 'via': 'live', **({'error': err[:400]} if err else {})})
        return True
    finally:
        self.turn = None
        try:
            b.listeners.remove(listener)
        except ValueError:
            pass


Thread._run_live = _run_live_impl


# ---------------------------------------------------------------- Claude: an optional seat at the table (Claude Code, headless)
# Same contract as a Hermes agent (history / busy / live text + steps / stop), but the turn is one
# `claude -p --output-format stream-json` run that resumes the Desk's own conversation (its id is kept in state/).
# It runs on the Claude Code login of whoever runs the Desk: no API key is passed or read here.
# Off unless the config says {"claude": {"enabled": true}}. What it may touch is the workspace plus `claude.dirs`.
CLAUDE_BIN = C.CLAUDE['bin'] or shutil.which('claude', path=f'{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin') or str(HOME / '.local/bin/claude')
CLAUDE_MODEL = C.CLAUDE['model'] or ''                     # '' = whatever model the Claude CLI defaults to
CLAUDE_SESSION = STATE / 'claude-desk-session.json'
CLAUDE_DIRS = [str(D.ROOT), *C.CLAUDE['dirs'], *([str(DESK_DIR)] if C.CLAUDE['may_edit_desk'] else [])]
CLAUDE_CWD = Path(C.CLAUDE['cwd']).expanduser() if C.CLAUDE['cwd'] else D.ROOT
CLAUDE_ALLOWED = ['Read', 'Edit', 'Write', 'Glob', 'Grep',
                  'Bash(git status:*)', 'Bash(git diff:*)', 'Bash(git log:*)', 'Bash(git branch:*)', 'Bash(ls:*)',
                  *[str(x) for x in (C.get('claude.allow') or [])]]
CLAUDE_DENIED = ['Bash(git push:*)', 'Bash(git commit:*)', 'Bash(git checkout:*)', 'Bash(git switch:*)', 'Bash(git reset:*)',
                 'Bash(git branch -d:*)', 'Bash(git branch -D:*)', 'Bash(rm -rf:*)', 'Bash(npm publish:*)',
                 *[str(x) for x in (C.get('claude.deny') or [])]]
CLAUDE_LEDGER = STATE / 'claude-desk-ledger.json'
_O = C.OWNER
CLAUDE_SYSTEM = f"""You are Claude, sitting as a seat in Consilium (the Desk app) beside {_O}'s Hermes agents. {_O[:1].upper() + _O[1:]} types to you in the Desk's chat. Speak as a colleague who knows the record, not as a newcomer.
{('- What the work is: ' + C.ABOUT + chr(10)) if C.ABOUT else ''}- The record is your memory. Before you answer anything about a plan, its money, goals, people or deadlines, read {D.ROOT}/_desk/CONTEXT.md (goals and targets, newest decisions and facts, open questions, unread answers, gaps; rebuilt after every answer) and the project's own plan.json, BRIEF.md and DECISIONS.md where they exist. Do this at the start of every conversation and again whenever the "New since your last turn" block names something you have not read. Quote numbers and dates exactly as the record has them; when two records disagree, say so and never merge them into one number.
- Answers given in the Desk live in {D.ROOT}/_desk/answers/*.jsonl and are recorded in the project's DECISIONS.md (or _desk/DECISIONS.md) and plan.json by the Desk. Your own questions (agent "claude") are answered there too; each turn starts with what changed. A gap (an answer missing from the record, or unread) is a real cost: when the block lists one, name it and fix or flag it.
- To ask something only {_O} can settle, write it with `python3 {D.ROOT}/_desk/bin/ask.py new --agent claude ...` (one decision per question, with a recommendation), never as a long question in chat.
- {_O[:1].upper() + _O[1:]} decides. Advise with your reasoning and the options; never prescribe the plan or decide for them. Plain words, short answers.
- Your folders: {', '.join(CLAUDE_DIRS)}. The agents see the first one as {C.SANDBOX_MOUNT}.
- Allowed: read, search and edit files; git status/diff/log/branch; ls{'; ' + ', '.join(str(x) for x in C.get('claude.allow')) if C.get('claude.allow') else ''}.
- Not allowed: git commit, push, checkout/switch or reset; deploying; rm -rf; publishing. When something you need is refused, say in one line exactly what you need, so {_O} can do it.
- Never submit a form, send a message or trigger a sign-up, booking or payment anywhere."""
CLAUDE_TOOL_WORDS = {'Read': 'Read', 'Edit': 'Edited', 'Write': 'Wrote', 'MultiEdit': 'Edited', 'NotebookEdit': 'Edited', 'Glob': 'Looked for', 'Grep': 'Searched for',
                     'WebFetch': 'Opened', 'WebSearch': 'Searched the web for', 'TodoWrite': 'Updated its to-do list', 'Task': 'Asked a helper:', 'Agent': 'Asked a helper:'}


def claude_step(name, args):
    """One tool call in plain words, for the chat's steps line."""
    args = args if isinstance(args, dict) else {}
    short = lambda p: str(p or '').replace(str(HOME), '~')   # noqa: E731
    if name == 'Bash':
        return 'Ran ' + (args.get('description') or ('`' + str(args.get('command') or '')[:70] + '`'))
    if name in ('Read', 'Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
        return f"{CLAUDE_TOOL_WORDS[name]} {short(args.get('file_path') or args.get('notebook_path'))}"
    if name in ('Glob', 'Grep'):
        return f"{CLAUDE_TOOL_WORDS[name]} {args.get('pattern') or ''}".strip()
    if name in CLAUDE_TOOL_WORDS:
        return f"{CLAUDE_TOOL_WORDS[name]} {args.get('url') or args.get('query') or args.get('description') or ''}".strip()
    return name


class ClaudeThread(Thread):
    """The owner's conversation with Claude in the Desk. History lives in state/desk-chat/claude.jsonl (a 'reset' line starts a new one)."""
    def __init__(self, agent):
        super().__init__(agent)
        self.proc = None

    def history(self, n=80):
        rows = self._local()
        cut = max((i for i, r in enumerate(rows) if r.get('who') == 'reset'), default=-1)
        return [r for r in rows[cut + 1:] if r.get('who') in ('owner', 'claude')][-n:]

    def session(self):
        try:
            return json.loads(CLAUDE_SESSION.read_text()).get('session_id')
        except (OSError, ValueError):
            return None

    def new_conversation(self):
        if self.proc and self.proc.poll() is None:
            return {'ok': False, 'error': 'Claude is still working. Stop it first.'}
        CLAUDE_SESSION.unlink(missing_ok=True)
        CLAUDE_LEDGER.unlink(missing_ok=True)
        self.append({'t': time.time(), 'who': 'reset'})
        return {'ok': True}

    def _ledger(self, new):
        """The deterministic preamble: a new conversation gets the whole digest (CONTEXT.md); later turns get only what
        the ledger gained since this conversation's last turn (cursor in state/claude-desk-ledger.json)."""
        import context as CX, questions as QS
        root = str(QS.WS)            # the ledger's own root (the agents' workspace)
        try:
            digest = CX.write(root)
            items = CX.ledger_items(root)
            n = len(CX.events(root, 'claude'))
        except Exception as e:      # noqa: BLE001  (a broken ledger must not stop the chat; say so instead)
            return f'[The ledger could not be read ({type(e).__name__}: {e}). Read {D.ROOT}/_desk/CONTEXT.md yourself.]\n\n'
        try:
            cur = json.loads(CLAUDE_LEDGER.read_text()) if not new else None
        except (OSError, ValueError):
            cur = None
        if cur is None:
            out = ('[Start of a conversation. Before answering anything about a plan, read _desk/CONTEXT.md and that project\'s plan.json '
                   'in the workspace. The current digest, from the ledger:]\n\n' + digest.strip() + '\n\n[End of digest.]\n\n')
        else:
            seen = cur.get('items') or {}
            fresh = [v for k, v in items.items() if k not in seen]
            closed = [v for k, v in seen.items() if k.startswith('gap:') and k not in items]
            if fresh or closed:
                out = ('[New since your last turn, from the ledger. Re-read the files they touch before answering about them:]\n'
                       + ''.join(f'- {x}\n' for x in fresh) + ''.join(f'- Gap closed: {x[5:]}\n' for x in closed) + '\n')
            else:
                out = '[Nothing new in the ledger since your last turn.]\n\n'
        STATE.mkdir(parents=True, exist_ok=True)
        tmp = CLAUDE_LEDGER.with_suffix('.tmp')
        tmp.write_text(json.dumps({'at': time.time(), 'items': items}, ensure_ascii=False))
        tmp.replace(CLAUDE_LEDGER)
        if n > CX.seen(root, 'claude'):
            CX.mark_seen(root, 'claude', n)        # Claude has now been told every answer to its questions
        return out

    def _prompt(self, rec, sid=None):
        head = self._ledger(new=not sid) + f'[From {C.OWNER}, typed in the Desk chat.]\n'
        ctx = rec.get('ctx') or {}
        if ctx:
            bits = [f"About: {ctx.get('title')}"]
            if ctx.get('src'):
                bits.append(f"File: {D.ROOT / ctx['src']}" + (f" (line {ctx['line']})" if ctx.get('line') else ''))
            if ctx.get('detail'):
                bits.append(f"Context: {ctx['detail'][:1200]}")
            head += '\n'.join(bits) + '\n\n'
        return head + rec['text']

    def _cmd(self, sid):
        cmd = [CLAUDE_BIN, '-p', '--output-format', 'stream-json', '--verbose', '--include-partial-messages',
               *(['--model', CLAUDE_MODEL] if CLAUDE_MODEL else []),
               '--permission-mode', 'acceptEdits', '--permission-prompts', 'none',
               '--allowedTools', *CLAUDE_ALLOWED, '--disallowedTools', *CLAUDE_DENIED,
               '--add-dir', *CLAUDE_DIRS, '--append-system-prompt', CLAUDE_SYSTEM]
        return cmd + (['--resume', sid] if sid else [])

    def _turn(self, rec, sid):
        """One claude -p run. Returns (text, error, denials, session_id, stale_session)."""
        done, cur, err, denials, new_sid = '', '', '', [], None
        p = subprocess.Popen(self._cmd(sid), cwd=str(CLAUDE_CWD if CLAUDE_CWD.is_dir() else HOME), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, bufsize=1, start_new_session=True)
        self.proc, self.turn = p, {'pid': p.pid}
        killer = threading.Timer(1800, p.kill)
        killer.start()
        try:
            p.stdin.write(self._prompt(rec, sid))
            p.stdin.close()
            for line in p.stdout:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                typ = e.get('type')
                if e.get('session_id'):
                    new_sid = e['session_id']
                if typ == 'stream_event':
                    ev = e.get('event') or {}
                    d = (ev.get('delta') or {}) if ev.get('type') == 'content_block_delta' else {}
                    if d.get('type') == 'text_delta':
                        cur += d.get('text', '')
                        self.live['text'] = (done + ('\n\n' if done and cur else '') + cur).strip()
                elif typ == 'assistant':
                    texts = []
                    for b in (e.get('message') or {}).get('content') or []:
                        if b.get('type') == 'text' and b.get('text'):
                            texts.append(b['text'])
                        elif b.get('type') == 'tool_use':
                            self.live['tools'].append(claude_step(b.get('name') or 'tool', b.get('input')))
                    if texts:
                        done = (done + '\n\n' + '\n\n'.join(texts)).strip()
                    cur = ''
                    self.live['text'] = done
                elif typ == 'result':
                    denials = e.get('permission_denials') or []
                    if e.get('is_error') or (e.get('subtype') or 'success') != 'success':
                        err = str(e.get('result') or e.get('error') or e.get('subtype') or 'the turn failed')
                    if not done and e.get('result') and not err:
                        done = str(e['result'])
            p.wait(timeout=30)
        finally:
            killer.cancel()
            stderr = ''
            try:
                stderr = p.stderr.read()[-600:] if p.stderr else ''
            except (OSError, ValueError):
                pass
            self.proc, self.turn = None, None
        if cur.strip():                         # stopped mid-sentence: keep what was already said
            done = (done + '\n\n' + cur).strip()
        if p.returncode not in (0, None) and not err:
            err = 'stopped' if p.returncode < 0 else (stderr.strip().splitlines() or [f'claude exited with {p.returncode}'])[-1]
        stale = bool(sid) and not done and ('No conversation found' in (err + stderr) or 'session' in (err + stderr).lower() and 'not found' in (err + stderr).lower())
        return done, err, denials, new_sid, stale

    def _run(self):
        while True:
            with _lock:
                if not self.queue:
                    self.busy, self.live = False, None
                    return
                rec = self.queue.pop(0)
            self.live = {'t': time.time(), 'text': '', 'tools': []}
            try:
                sid = self.session()
                text, err, denials, new_sid, stale = self._turn(rec, sid)
                if stale:                           # the saved conversation is gone: start a fresh one, once
                    CLAUDE_SESSION.unlink(missing_ok=True)
                    self.live = {'t': time.time(), 'text': '', 'tools': []}
                    text, err, denials, new_sid, stale = self._turn(rec, None)
                if new_sid:
                    STATE.mkdir(parents=True, exist_ok=True)
                    CLAUDE_SESSION.write_text(json.dumps({'session_id': new_sid, 'at': time.time()}))
            except Exception as x:   # noqa: BLE001 - any failure becomes a visible line in the thread
                text, err, denials = '', repr(x), []
            refused = [f"Refused: {claude_step(d.get('tool_name') or 'tool', d.get('tool_input'))}" for d in denials]
            self.append({'t': time.time(), 'who': 'claude', 'text': text.strip() or ('(no answer)' if not err else ''),
                         'tools': self.live['tools'] + refused, **({'error': err[:400]} if err else {})})

    def stop(self):
        p = self.proc
        if not p or p.poll() is not None:
            return {'ok': False, 'error': 'Nothing is running.'}
        try:
            os.killpg(p.pid, 15)        # the session this turn was started in: claude and its tool children
        except OSError:
            p.terminate()
        return {'ok': True}


def respond(agent, body):
    """The owner answers an approval or a question the agent asked (from Desk). First answer anywhere wins."""
    t = thread(agent)
    if agent == 'claude':
        return {'ok': False, 'error': 'Claude asks in the chat; it has no open prompts.'}
    pid = str(body.get('prompt_id') or '')
    pr = t.prompts.get(pid)
    b = _bridge()
    if not pr or b is None:
        return {'ok': False, 'error': 'That question is no longer open.'}
    common = dict(profile=_prof(agent), session_id=pr['session_id'], execution_generation=pr.get('execution_generation'), prompt_id=pid)
    if pr.get('kind') == 'clarify':
        r = b.rpc('clarify.respond', timeout=30, answer=str(body.get('answer') or ''), **common)
    else:
        choice = str(body.get('choice') or '')
        if choice not in (pr.get('choices') or []):
            return {'ok': False, 'error': f'choice must be one of {pr.get("choices")}'}
        r = b.rpc('approval.respond', timeout=30, choice=choice, **common)
    t.prompts.pop(pid, None)
    return {'ok': True, 'result': r}


def stop(agent):
    """Stop the agent's running turn (the same as Stop in the Hermes app)."""
    if agent == 'claude':
        return thread(agent).stop()
    t, b = thread(agent), _bridge()
    if not t.turn or b is None:
        return {'ok': False, 'error': 'Nothing is running.'}
    return {'ok': True, 'result': b.rpc('session.interrupt', timeout=30, profile=_prof(agent), session_id=t.turn['session_id'],
                                        execution_generation=t.turn['execution_generation'])}


def D_describe(name, args):
    import server   # the lens' plain-words describer, reused
    return server.describe(name, args)[0]


_threads = {}


def thread(agent):
    if not re.fullmatch(r'[a-z0-9_-]+', agent or ''):
        raise ValueError('bad agent')
    if agent not in _threads:
        _threads[agent] = ClaudeThread(agent) if agent == 'claude' else Thread(agent)
    return _threads[agent]


def chat_state(agent):
    t = thread(agent)
    return {'agent': agent, 'msgs': t.history(), 'busy': t.busy, 'live': t.live, 'queued': len(t.queue),
            'prompts': [{k: v for k, v in p.items() if k in ('prompt_id', 'kind', 'command', 'description', 'choices', 'question', 'multi_select')}
                        for p in t.prompts.values()], 'running': bool(t.turn)}


# ---------------------------------------------------------------- the actions the owner can take
NOTE = {
    'done': "I've done this: “{title}”. Mark it done in your files.{note}",
    'approve': "Approved: “{title}”. Go ahead with your part — prepare everything, and anything that contacts someone or spends money still comes back to me to send.{note}",
    'decline': "Not doing this one: “{title}”. Take it off my list.{note}",
}


def act(kind, body):
    agent = body.get('agent') or ''
    if kind == 'say':
        text = str(body.get('text') or '').strip()
        if not text:
            return {'ok': False, 'error': 'empty'}
        thread(agent).say(text, body.get('ctx'))
        return {'ok': True}

    if kind in ('done', 'approve', 'decline', 'snooze', 'unmark'):
        iid = body.get('id') or ''
        with _lock:
            m = marks()
            if kind == 'unmark':
                m.pop(iid, None)
            else:
                m[iid] = {'mark': kind, 'at': time.time(), 'title': body.get('title'), 'agent': agent,
                          **({'until': time.time() + float(body.get('days') or 1) * 86400} if kind == 'snooze' else {})}
            _save(MARKS, m)
        if kind in NOTE and body.get('tell', True):
            note = str(body.get('note') or '').strip()
            thread(agent).say(NOTE[kind].format(title=body.get('title'), note=(' ' + note) if note else ''), body.get('ctx'), quiet=not note)
        return {'ok': True}

    if kind == 'stage':
        st = body.get('stage')
        if st not in STAGES:
            return {'ok': False, 'error': 'bad stage'}
        _ensure_shared()
        key = f"{body.get('list')}#{body.get('name')}"
        with _lock:
            s = lead_state()
            s[key] = {'stage': st, 'at': time.time(), 'by': 'owner'}
            _save(SHARED / 'leads.json', s)
        if st == 'contacted':
            log_outreach(body)
        if body.get('tell'):
            thread(agent).say(f"Lead update: {body.get('name')} is now “{st}”." + (f" {body['note']}" if body.get('note') else ''), quiet=True)
        return {'ok': True}

    if kind == 'save-draft':
        p = D.resolve(body.get('path') or '')
        if not p or p.suffix.lower() not in ('.md', '.txt'):
            return {'ok': False, 'error': 'not an editable draft'}
        hist = SHARED / 'draft-history'
        hist.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, hist / f"{p.stem}.{datetime.now():%Y%m%d-%H%M%S}{p.suffix}")   # every save keeps the previous text
        p.write_text(str(body.get('text') or ''))
        if body.get('tell', True):
            thread(agent).say(f"I edited the draft {C.SANDBOX_MOUNT}/{D.rel(p)} by hand. Read my version before you touch it again.", quiet=True)
        return {'ok': True}

    if kind in ('answer', 'later-q', 'undo-q'):       # the owner answering an agent's question (questions.py writes the files)
        import questions as QS
        return {'answer': QS.answer, 'later-q': QS.later, 'undo-q': QS.undo}[kind](body)

    if kind in ('run', 'pause', 'resume'):
        jid = body.get('job') or ''
        if not re.fullmatch(r'[a-f0-9]{6,32}', jid):
            return {'ok': False, 'error': 'bad job'}
        if C.OFFLINE:
            return {'ok': False, 'error': 'This desk is offline: it never calls Hermes.'}
        cmd = [HERMES_BIN] + ([] if agent == 'default' else ['-p', agent]) + ['cron', kind, jid]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=str(CWD))
        return {'ok': r.returncode == 0, 'out': (r.stdout + r.stderr)[-400:]}

    if kind == 'share':
        out = []
        for src in body.get('files') or []:
            sp = Path(src)
            if not sp.is_file():
                continue
            name = re.sub(r'\s+', '_', sp.name)
            dst = D.INBOX / name
            if dst.exists():
                dst = D.INBOX / f'{dst.stem}-{datetime.now():%H%M%S}{dst.suffix}'
            D.INBOX.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sp, dst)
            out.append('/inbox/' + dst.name)
        if out and agent:
            msg = str(body.get('text') or '').strip() or 'I put these in your inbox.'
            thread(agent).say(msg + '\n\nFiles: ' + ', '.join(out))
        return {'ok': bool(out), 'files': out}

    if kind == 'claude-new':                         # Claude: start a fresh Desk conversation
        return thread('claude').new_conversation() if C.CLAUDE['enabled'] else {'ok': False, 'error': 'The Claude seat is switched off in the config.'}

    return {'ok': False, 'error': 'unknown action'}


def log_outreach(body):
    _ensure_shared()
    f = SHARED / 'outreach.csv'
    new = not f.exists()
    with open(f, 'a', newline='') as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(['when', 'who', 'list', 'draft', 'channel', 'note'])
        w.writerow([datetime.now().isoformat(timespec='minutes'), body.get('name'), body.get('list'), body.get('draft') or '',
                    body.get('channel') or '', body.get('note') or ''])


# ---------------------------------------------------------------- reading a draft for Mail
def draft_parts(path):
    """(to, subject, body) from one of the agents' outreach drafts: 'Subject:' line, an email in 'How to send', body until 'Before <owner> sends'."""
    p = D.resolve(path)
    if not p:
        return None
    t = re.sub(r'<!--.*?-->', '', D.read(p), flags=re.S)
    to = ''
    m = re.search(r'how to send[^\n]*?([\w.+-]+@[\w-]+\.[\w.]+)', t, re.I) or re.search(r'\b([\w.+-]+@[\w-]+\.[\w.]+)\b', t)
    if m:
        to = m.group(1)
    sm = re.search(r'^\**Subject:?\**:?\s*(.+)$', t, re.M | re.I)
    subject = D.strip_md(sm.group(1)) if sm else ''
    body = t[sm.end():] if sm else t
    body = D.BEFORE_SEND.split(body)[0]
    body = re.sub(r'^\s*\(\d+ words\.?\)\s*$', '', body, flags=re.M)
    body = re.sub(r'^---+\s*$', '', body, flags=re.M).strip()
    body = re.sub(r'\*\*(.+?)\*\*', r'\1', body)
    return {'to': to, 'subject': subject, 'body': body, 'placeholders': sorted(set(re.findall(r'\[[A-Z][A-Z ]+\]', body)))}
