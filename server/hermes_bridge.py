"""Desk's connection to the Hermes gateway, through Hermes' public client contract only.

Why this file exists
- Desk is a third client of the same Hermes backend the Hermes Desktop app and the Webapp use, so nothing is copied out
  of Hermes and `hermes update` keeps working: Desk never edits the Hermes repo or reads its private internals.
- Contract used: `hermes gateway tickets --serve --json` for single-use 30 s tickets,
  the `hermes-gateway-v1` JSON-RPC WebSocket at /api/ws (one host-scoped socket reaches every profile), and the REST
  API /api/* with an `X-Hermes-Gateway-Ticket` header per request.

Shape
- One background asyncio thread owns the ticket server process and the socket (heartbeat, reconnect with backoff,
  re-reading the endpoint every dial because the port changes on restart, re-subscribing sessions after a reconnect).
- `rpc(method, **params)` and `rest(method, path, profile, body)` are blocking calls for Desk's threaded HTTP server.
- Events fan out to listeners (`on_event(fn)`), and a ring of recent events is kept for the page to poll.
Tickets are credentials: they are never logged or written anywhere.
"""
from __future__ import annotations

import asyncio, collections, itertools, json, os, re, shutil, subprocess, threading, time, urllib.error, urllib.request

HOME = os.path.expanduser('~')
HERMES = shutil.which('hermes', path=f'{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin') or f'{HOME}/.local/bin/hermes'
PING_S, DEAD_S = 15, 45


class BridgeError(Exception):
    def __init__(self, message, code=None, data=None):
        super().__init__(message)
        self.code, self.data = code, data


class _Tickets:
    """One long-lived `hermes gateway tickets --serve --json`; restarted when it dies or says ticket_unavailable."""
    def __init__(self):
        self.p, self.endpoint, self.lock, self.n = None, None, threading.Lock(), itertools.count(1)

    def _start(self):
        self.close()
        p = subprocess.Popen([HERMES, 'gateway', 'tickets', '--serve', '--json'], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        line = p.stdout.readline()
        try:
            hello = json.loads(line)
        except ValueError:
            p.kill()
            raise BridgeError('Hermes gateway did not answer (is it running?)', 'no_gateway')
        if hello.get('type') != 'hello':
            p.kill()
            err = hello.get('error') or {}
            raise BridgeError(err.get('message') or 'Hermes gateway is not ready', err.get('reason_code') or 'not_ready')
        self.p, self.endpoint = p, hello['endpoint']

    def get(self, purpose, profile=None):
        with self.lock:
            for attempt in (1, 2):
                if self.p is None or self.p.poll() is not None:
                    self._start()
                req = {'id': next(self.n), 'purpose': purpose, **({'profile': profile} if profile else {})}
                try:
                    self.p.stdin.write(json.dumps(req) + '\n')
                    self.p.stdin.flush()
                    r = json.loads(self.p.stdout.readline() or '{}')
                except (OSError, ValueError):
                    r = {'ok': False, 'error': {'code': 'ticket_unavailable'}}
                if r.get('ok'):
                    return r['ticket']
                code = (r.get('error') or {}).get('code')
                if code in ('ticket_unavailable', None) and attempt == 1:
                    self.p = None          # gateway restarted or updated: reopen and try once more
                    continue
                raise BridgeError((r.get('error') or {}).get('message') or str(code), code)

    def close(self):
        if self.p and self.p.poll() is None:
            try:
                self.p.stdin.close()
                self.p.wait(timeout=3)
            except Exception:   # noqa: BLE001
                self.p.kill()
        self.p = None


class Bridge:
    def __init__(self):
        self.tickets = _Tickets()
        self.loop = asyncio.new_event_loop()
        self.ws, self.ready, self.state = None, threading.Event(), {'connected': False, 'error': None, 'since': None}
        self.describe, self.pending, self.ids = None, {}, itertools.count(1)
        self.listeners, self.recent, self.seq = [], collections.deque(maxlen=800), itertools.count(1)
        self.subscriptions = {}    # (profile, session_id) -> {'last_sequence', 'replay_epoch'}
        self.srq_handler = None    # fn(frame) -> result dict, or None to decline
        threading.Thread(target=self._run, name='hermes-bridge', daemon=True).start()

    # ------------------------------------------------------------ public, blocking
    def rpc(self, method, timeout=120, **params):
        if not self.ready.wait(timeout=15):
            raise BridgeError(self.state.get('error') or 'Not connected to the Hermes gateway', 'not_connected')
        fut = asyncio.run_coroutine_threadsafe(self._rpc(method, params, timeout), self.loop)
        return fut.result(timeout + 5)

    def rest(self, method, path, profile=None, body=None, timeout=60):
        """Call the gateway's REST API with a fresh native-http ticket (the same route Hermes Desktop uses)."""
        m = re.fullmatch(r'/api/profiles/([A-Za-z0-9][A-Za-z0-9_-]{0,63})', path.split('?')[0])
        if method == 'POST' and path.split('?')[0] == '/api/profiles':
            ticket = self.tickets.get('native-profile-create')          # creating an agent has its own pass
        elif method in ('PATCH', 'DELETE') and m:
            ticket = self.tickets.get('native-profile-registry', m.group(1))   # renaming / removing one agent
            profile = None
        else:
            ticket = self.tickets.get('native-http', profile if profile and profile != 'default' else None)
        origin = self.tickets.endpoint['api_origin']
        if profile and 'profile=' not in path and not path.startswith('/api/profiles/'):
            path += ('&' if '?' in path else '?') + 'profile=' + profile
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(origin + path, data=data, method=method,
                                     headers={'X-Hermes-Gateway-Ticket': ticket, 'Accept': 'application/json',
                                              **({'Content-Type': 'application/json'} if data is not None else {})})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # loopback only, never a proxy
        try:
            with opener.open(req, timeout=timeout) as r:
                raw = r.read()
                return json.loads(raw) if raw and r.headers.get_content_type() == 'application/json' else raw.decode(errors='replace')
        except urllib.error.HTTPError as e:
            raw = e.read().decode(errors='replace')
            try:
                detail = json.loads(raw)
            except ValueError:
                detail = raw[:400]
            raise BridgeError(f'HTTP {e.code}', e.code, detail)

    def on_event(self, fn):
        self.listeners.append(fn)

    def events_since(self, n):
        return [e for e in list(self.recent) if e['n'] > n]

    def status(self):
        ep = self.tickets.endpoint or {}
        return {**self.state, 'endpoint': {k: ep.get(k) for k in ('api_origin', 'instance_id', 'authority_epoch', 'code_sha')},
                'capabilities': (self.describe or {}).get('capabilities'), 'subscriptions': len(self.subscriptions)}

    def remember(self, profile, session_id, snapshot):
        """Keep a session subscribed across reconnects (call after session.resume)."""
        self.subscriptions[(profile, session_id)] = {'last_sequence': snapshot.get('last_sequence'),
                                                    'replay_epoch': snapshot.get('replay_epoch')}

    # ------------------------------------------------------------ internals
    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._forever())

    async def _forever(self):
        from websockets.asyncio.client import connect
        backoff = 1
        while True:
            try:
                ticket = await asyncio.to_thread(self.tickets.get, 'interactive')
                url = self.tickets.endpoint['api_origin'].replace('http://', 'ws://') + '/api/ws'
                async with connect(url, subprotocols=['hermes-gateway-v1', 'hermes-gateway-ticket.' + ticket],
                                   proxy=None, max_size=64 << 20, open_timeout=10, ping_interval=None) as ws:
                    if ws.subprotocol != 'hermes-gateway-v1':
                        raise BridgeError('gateway refused the protocol')
                    self.ws, self.last_in = ws, time.time()
                    reader = asyncio.create_task(self._reader(ws))
                    self.describe = await self._rpc('runtime.describe', {}, 30)
                    self.state.update(connected=True, error=None, since=time.time())
                    self.ready.set()
                    backoff = 1
                    await self._resubscribe()
                    while not reader.done():
                        await asyncio.sleep(PING_S)
                        if time.time() - self.last_in > DEAD_S:
                            await ws.close()
                            break
                        try:
                            await self._rpc('gateway.ping', {}, 20)
                        except Exception:   # noqa: BLE001
                            pass
                    reader.cancel()
            except Exception as e:   # noqa: BLE001 - every failure becomes a reconnect, visible in status()
                self.state.update(connected=False, error=f'{type(e).__name__}: {e}'[:300])
            self.ready.clear()
            self.ws = None
            for fut in list(self.pending.values()):
                if not fut.done():
                    fut.set_exception(BridgeError('connection to the gateway was lost', 'disconnected'))
            self.pending.clear()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    async def _resubscribe(self):
        for (profile, sid), mark in list(self.subscriptions.items()):
            try:
                snap = await self._rpc('session.resume', {'profile': profile, 'session_id': sid, 'omit_messages': True}, 60)
                self.remember(profile, sid, snap)
                self._emit({'type': 'desk.resubscribed', 'profile': profile, 'session_id': sid})
            except Exception:   # noqa: BLE001
                self.subscriptions.pop((profile, sid), None)

    async def _rpc(self, method, params, timeout):
        ws = self.ws
        if ws is None:
            raise BridgeError('Not connected to the Hermes gateway', 'not_connected')
        rid = next(self.ids)
        fut = self.loop.create_future()
        self.pending[rid] = fut
        await ws.send(json.dumps({'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params}))
        try:
            frame = await asyncio.wait_for(fut, timeout)
        finally:
            self.pending.pop(rid, None)
        if 'error' in frame:
            err = frame['error'] or {}
            raise BridgeError(err.get('message') or 'error', err.get('code'), err.get('data'))
        return frame.get('result')

    async def _reader(self, ws):
        async for raw in ws:
            self.last_in = time.time()
            try:
                f = json.loads(raw)
            except ValueError:
                continue
            if f.get('method') == 'event':
                self._emit(f.get('params') or {})
            elif 'method' not in f and f.get('id') in self.pending:
                fut = self.pending.get(f['id'])
                if fut and not fut.done():
                    fut.set_result(f)
            elif isinstance(f.get('id'), str) and f['id'].startswith('srq-'):
                result = None
                if self.srq_handler:
                    try:
                        result = await asyncio.to_thread(self.srq_handler, f)
                    except Exception:   # noqa: BLE001
                        result = None
                reply = ({'jsonrpc': '2.0', 'id': f['id'], 'result': result} if result is not None else
                         {'jsonrpc': '2.0', 'id': f['id'], 'error': {'code': -32601, 'message': 'unsupported'}})
                await ws.send(json.dumps(reply))

    def _emit(self, ev):
        key = (ev.get('profile') or '', ev.get('session_id'))
        for (p, sid), mark in self.subscriptions.items():
            if sid == ev.get('session_id') and ev.get('seq') is not None:
                mark['last_sequence'], mark['replay_epoch'] = ev.get('seq'), ev.get('replay_epoch') or mark['replay_epoch']
        rec = {'n': next(self.seq), 't': time.time(), **ev}
        self.recent.append(rec)
        for fn in list(self.listeners):
            try:
                fn(rec)
            except Exception:   # noqa: BLE001
                pass
        del key


_bridge = None
_lock = threading.Lock()


def bridge():
    global _bridge
    with _lock:
        if _bridge is None:
            _bridge = Bridge()
        return _bridge
