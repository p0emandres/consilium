// Agent setup inside Desk: every Hermes setting, through Desk's own link to Hermes (hermes_bridge.py → Hermes' public API).
// Styled only with Desk's own theme (its colours, fonts, buttons and sidebar), so it follows light/dark and each agent's colour.
const DESK_NAME = typeof nameOf === 'function' ? nameOf : null, DESK_AVATAR = typeof avatar === 'function' ? avatar : null;
(() => {

// Agent setup: every Hermes setting, through Desk's own connection to Hermes (hermes_bridge.py → Hermes' public API).
// Nothing here is copied from Hermes: the lists and the settings come from Hermes itself, so new ones appear after updates.
const $ = s => document.querySelector(s), esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const KEY = window.DESK_KEY || '';
const S = {agent: localStorage.agentSetupAgent || 'default', page: localStorage.agentSetupPage || 'home', profiles: []};
const NAMES = {default: 'Hermes'};
const nameOf = p => (DESK_NAME && DESK_NAME(p)) || NAMES[p] || (S.profiles.find(x => x.name === p)?.display_name) || p;

async function call(url, body) {
  const r = await fetch(url, {method: 'POST', headers: {'X-Desk': '1', 'X-Desk-Key': KEY, 'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  if (r.status === 403) throw new Error('Desk refused (reload this page)');
  const j = await r.json();
  if (!j.ok) { const d = j.data?.detail ?? j.data; throw new Error((typeof d === 'string' ? d : d ? JSON.stringify(d) : '') || j.error || 'failed'); }
  return j.result;
}
const api = (method, path, body, profile = S.agent, timeout = 120) => call('/hermes/rest', {method, path, body, profile, timeout});
const get = (path, profile) => api('GET', path, undefined, profile);
const rpc = (method, params = {}) => call('/hermes/rpc', {method, params});

function note(t, bad) { window.toast((bad ? '⚠ ' : '') + t); }
async function doing(fn, okText) { try { const r = await fn(); if (okText) note(okText); return r; } catch (e) { note(e.message, true); throw e; } }
function modal(html, onOk, okLabel = 'OK', warn) {
  $('#suDlgBox').innerHTML = html + `<div class="row end mt"><button class="btn sm" id="mNo">Cancel</button><button class="btn ${warn ? 'sm su-danger' : 'prime sm'}" id="mOk">${esc(okLabel)}</button></div>`;
  $('#suDlg').style.display = 'flex';
  $('#mNo').onclick = () => $('#suDlg').style.display = 'none';
  $('#mOk').onclick = async () => { try { await onOk(); $('#suDlg').style.display = 'none'; } catch (e) {} };
}
const sw = (on, attrs = '') => `<label class="sw"><input type="checkbox" ${on ? 'checked' : ''} ${attrs}><i></i></label>`;
const avatarOf = id => { try { return DESK_AVATAR ? DESK_AVATAR(id) : ''; } catch (e) { return ''; } };
const ago = t => { if (!t) return ''; const s = (Date.now() - new Date(typeof t === 'number' ? t * 1000 : t)) / 1000; return s < 90 ? 'just now' : s < 5400 ? Math.round(s / 60) + ' min ago' : s < 129600 ? Math.round(s / 3600) + ' h ago' : Math.round(s / 86400) + ' days ago'; };

const PAGES = [
  ['home', 'Overview'], ['who', 'Personality'], ['model', 'Brain (models)'], ['keys', 'Keys & accounts'],
  ['tools', 'Tools'], ['skills', 'Skills'], ['mcp', 'Connected services'], ['memory', 'Memory'], ['-'],
  ['cron', 'Schedules'], ['channels', 'Chat channels'], ['hooks', 'Webhooks & pairing'], ['-'],
  ['plugins', 'Plugins'], ['all', 'Every setting'], ['-'],
  ['usage', 'Usage & cost'], ['logs', 'Logs'], ['health', 'Health checks'], ['team', 'Agents'], ['hermes', 'Hermes itself'],
];
function drawNav() {
  $('#suNav').innerHTML = PAGES.map(([id, t]) => id === '-' ? '<div class="su-sep"></div>' : `<button data-p="${id}" class="nav ${S.page === id ? 'on' : ''}">${esc(t)}</button>`).join('');
  $('#suNav').querySelectorAll('button').forEach(b => b.onclick = () => go(b.dataset.p));
  $('#suAgents').innerHTML = S.profiles.map(p => `<button class="nav agent ${p.name === S.agent ? 'on' : ''}" data-a="${esc(p.name)}" style="--c:var(--acc)">${avatarOf(p.name)}<span class="who2"><b>${esc(nameOf(p.name))}</b><small>${esc(p.model || '')}</small></span></button>`).join('');
  $('#suAgents').querySelectorAll('button').forEach(b => b.onclick = () => { S.agent = b.dataset.a; localStorage.agentSetupAgent = S.agent; go(S.page); });
  document.documentElement.dataset.agent = S.agent;
}
let saveFn = null;
function dirty(n, fn, undo) { saveFn = fn; if (!$('#suSave')) return; $('#suSave').classList.toggle('on', n > 0); $('#suSaveTxt').textContent = `${n} unsaved change${n === 1 ? '' : 's'}`; $('#suSaveUndo').onclick = undo; }
async function go(page) {
  S.page = page; localStorage.agentSetupPage = page; dirty(0); drawNav();
  const m = $('#suMain'); m.innerHTML = '<div class="empty">Loading…</div>';
  try { await R[page](m); } catch (e) { m.innerHTML = `<div class="card"><b>Couldn’t load this.</b><div class="dim">${esc(e.message)}</div></div>`; }
}

// ------------------------------------------------------------------ pages
const R = {};

R.home = async m => {
  const [st, mi, ss, prof] = await Promise.all([get('/api/status'), get('/api/model/info'), get('/api/sessions/stats').catch(() => null), get('/api/profiles')]);
  const p = prof.profiles.find(x => x.name === S.agent) || {};
  m.innerHTML = `<h2>${esc(nameOf(S.agent))}</h2><p class="sub">${esc(p.description || 'No description yet.')}</p>
  <div class="grid2">
    <div class="card"><div class="dim small">Brain</div><b>${esc(mi.model)}</b><div class="dim">${esc(mi.provider)} · remembers ${Math.round((mi.effective_context_length || 0) / 1000)}k tokens</div></div>
    <div class="card"><div class="dim small">Skills</div><b>${p.skill_count ?? '–'}</b><div class="dim">installed</div></div>
    <div class="card"><div class="dim small">Conversations</div><b>${ss?.total ?? '–'}</b><div class="dim">${ss ? ss.messages + ' messages' : ''}</div></div>
    <div class="card"><div class="dim small">Hermes</div><b>v${esc(st.version)}</b><div class="dim">${st.gateway_running ? 'running' : 'stopped'}${st.gateway_state && st.gateway_state !== 'running' ? ' · ' + esc(st.gateway_state) : ''}</div></div>
  </div>
  <h3>Shortcuts</h3><div class="row">${[['model', 'Change the brain'], ['keys', 'Add a key'], ['cron', 'Schedules'], ['skills', 'Skills'], ['all', 'Every setting']].map(([p, t]) => `<button class="btn sm" data-go="${p}">${t}</button>`).join('')}</div>`;
  m.querySelectorAll('[data-go]').forEach(b => b.onclick = () => go(b.dataset.go));
};

R.who = async m => {
  const prof = (await get('/api/profiles')).profiles.find(x => x.name === S.agent) || {};
  const soul = await api('GET', `/api/profiles/${S.agent}/soul`);
  const text = typeof soul === 'string' ? soul : (soul.content ?? '');
  m.innerHTML = `<h2>Personality</h2><p class="sub">Who ${esc(nameOf(S.agent))} is: read at the start of every conversation.</p>
  <h3>Short description</h3><div class="row"><input type="text" id="desc" class="grow" value="${esc(prof.description || '')}"><button class="btn sm" id="descSave">Save</button></div>
  <h3>Character sheet</h3><textarea id="soul" rows="26">${esc(text)}</textarea>
  <div class="row mt"><button class="btn prime sm" id="soulSave">Save character sheet</button><span class="dim small">${text.length} characters</span></div>`;
  $('#descSave').onclick = () => doing(() => api('PUT', `/api/profiles/${S.agent}/description`, {description: $('#desc').value}), 'Saved');
  $('#soulSave').onclick = () => doing(() => api('PUT', `/api/profiles/${S.agent}/soul`, {content: $('#soul').value}), 'Saved. New conversations use it.');
};

R.model = async m => {
  const [opt, aux, info] = await Promise.all([get('/api/model/options'), get('/api/model/auxiliary'), get('/api/model/info')]);
  const provs = opt.providers || [];
  const modelsOf = slug => { const p = provs.find(x => x.slug === slug); return (p?.models || []).map(x => typeof x === 'string' ? x : x.id || x.name); };
  const picker = (id, prov, model) => `<select id="${id}P">${provs.map(p => `<option value="${esc(p.slug)}" ${p.slug === prov ? 'selected' : ''}>${esc(p.name)}${p.authenticated === false ? ' (not signed in)' : ''}</option>`).join('')}</select>
     <input type="text" id="${id}M" list="${id}L" value="${esc(model || '')}" class="w3"><datalist id="${id}L">${modelsOf(prov).map(x => `<option value="${esc(x)}">`).join('')}</datalist>`;
  m.innerHTML = `<h2>Brain (models)</h2><p class="sub">Which AI model ${esc(nameOf(S.agent))} thinks with. Changes apply to new conversations.</p>
  <h3>Main brain</h3><div class="card"><div class="row">${picker('main', opt.provider, opt.model)}<button class="btn prime sm" id="mainSave">Use this</button></div>
   <div class="dim small mt">Now: ${esc(info.model)} on ${esc(info.provider)}</div></div>
  <h3>Helper jobs</h3><p class="dim">Smaller jobs (reading images, summarising old chat, naming chats…) can use a cheaper model. Leave on “auto” to use the main brain.</p>
  ${aux.tasks.map((t, i) => `<div class="card row"><div class="w2"><b>${esc(t.task.replace(/_/g, ' '))}</b></div>${picker('a' + i, t.provider || 'auto', t.model)}<button class="btn sm" data-aux="${i}">Save</button></div>`).join('')}
  <div class="row"><button class="btn sm su-danger" id="auxReset">Put every helper back on auto</button></div>
  <h3>More</h3><p class="dim">Backup models, sub-agent routing and “several models answer together” are under <a href="#" id="toAll" class="c-acc">Every setting</a>.</p>`;
  const wire = id => { $(`#${id}P`).onchange = e => { $(`#${id}L`).innerHTML = modelsOf(e.target.value).map(x => `<option value="${esc(x)}">`).join(''); $(`#${id}M`).value = ''; }; };
  wire('main'); aux.tasks.forEach((_, i) => wire('a' + i));
  $('#mainSave').onclick = () => doing(() => api('POST', '/api/model/set', {scope: 'main', provider: $('#mainP').value, model: $('#mainM').value.trim()}), 'Brain changed').then(() => go('model'));
  m.querySelectorAll('[data-aux]').forEach(b => b.onclick = () => { const i = b.dataset.aux;
    doing(() => api('POST', '/api/model/set', {scope: 'auxiliary', task: aux.tasks[i].task, provider: $(`#a${i}P`).value, model: $(`#a${i}M`).value.trim()}), 'Saved'); });
  $('#auxReset').onclick = () => modal('<b>Put every helper job back on auto?</b>', () => doing(() => api('POST', '/api/model/set', {scope: 'auxiliary', task: '__reset__', provider: 'auto', model: ''}), 'Reset').then(() => go('model')), 'Reset', true);
  $('#toAll').onclick = e => { e.preventDefault(); go('all'); };
};

R.keys = async m => {
  const [env, oauth, pool] = await Promise.all([get('/api/env'), get('/api/providers/oauth').catch(() => ({providers: []})), get('/api/credentials/pool').catch(() => ({providers: []}))]);
  const rows = Object.entries(env).map(([k, v]) => ({k, ...v}));
  const draw = () => {
    const q = ($('#kq')?.value || '').toLowerCase(), onlySet = $('#kset')?.checked, adv = $('#kadv')?.checked;
    const vis = rows.filter(r => (!q || (r.k + ' ' + r.description + ' ' + (r.provider_label || '')).toLowerCase().includes(q)) && (!onlySet || r.is_set) && (adv || !r.advanced || r.is_set));
    const groups = {}; vis.forEach(r => (groups[r.provider_label || r.category || 'Other'] ||= []).push(r));
    $('#klist').innerHTML = Object.entries(groups).sort().map(([g, rs]) => `<h3>${esc(g)}</h3>` + rs.map(r => `<div class="card"><div class="row">
      <div class="grow"><span class="k">${esc(r.k)}</span> ${r.is_set ? '<span class="tag ok">set</span>' : '<span class="tag">empty</span>'} ${r.channel_managed ? '<span class="tag">from a chat channel</span>' : ''}
      <div class="dim small">${esc(r.description || '')} ${r.url ? `<a href="${esc(r.url)}" class="c-acc">get one</a>` : ''}</div></div>
      <input type="${r.is_password ? 'password' : 'text'}" data-k="${esc(r.k)}" placeholder="${r.is_set ? 'replace…' : 'paste here'}" class="w3" autocomplete="off">
      <button class="btn sm" data-set="${esc(r.k)}">Save</button>${r.is_set && !r.channel_managed ? `<button class="btn sm su-danger" data-del="${esc(r.k)}">Remove</button>` : ''}</div></div>`).join('')).join('') || '<div class="empty">Nothing matches.</div>';
    $('#klist').querySelectorAll('[data-set]').forEach(b => b.onclick = () => { const k = b.dataset.set, v = $(`input[data-k="${k}"]`).value.trim(); if (!v) return note('Paste a value first', true);
      doing(() => api('PUT', '/api/env', {key: k, value: v}), 'Saved').then(() => { rows.find(r => r.k === k).is_set = true; draw(); }); });
    $('#klist').querySelectorAll('[data-del]').forEach(b => b.onclick = () => modal(`<b>Remove ${esc(b.dataset.del)}?</b><p class="dim">${esc(nameOf(S.agent))} loses whatever this key unlocks.</p>`,
      () => doing(() => api('DELETE', '/api/env', {key: b.dataset.del}), 'Removed').then(() => { rows.find(r => r.k === b.dataset.del).is_set = false; draw(); }), 'Remove', true));
  };
  m.innerHTML = `<h2>Keys & accounts</h2><p class="sub">Passwords and keys ${esc(nameOf(S.agent))} uses. Saved values are never shown again.</p>
  <h3>Signed-in accounts</h3>${oauth.providers.map(p => `<div class="card row"><div class="grow"><b>${esc(p.name)}</b> <span class="tag ${p.status?.logged_in || p.status?.authenticated ? 'ok' : ''}">${p.status?.logged_in || p.status?.authenticated ? 'signed in' : 'not signed in'}</span>
     <div class="dim small">To sign in, run in Terminal: <span class="k">${esc(p.cli_command || '')}</span></div></div></div>`).join('')}
  ${pool.providers.length ? `<h3>Key rotation</h3>${pool.providers.map(p => `<div class="card"><b>${esc(p.provider)}</b> <span class="dim">${p.entries.length} key${p.entries.length === 1 ? '' : 's'} take turns</span></div>`).join('')}` : ''}
  <h3>Keys</h3><div class="toolbar"><input type="text" id="kq" placeholder="Search keys…" class="w3"><label><input type="checkbox" id="kset"> only ones that are set</label><label><input type="checkbox" id="kadv"> show rarely used</label></div>
  <div id="klist"></div>`;
  ['kq', 'kset', 'kadv'].forEach(id => $('#' + id).oninput = draw); draw();
};

R.tools = async m => {
  const ts = await get('/api/tools/toolsets');
  m.innerHTML = `<h2>Tools</h2><p class="sub">Groups of abilities. Off means ${esc(nameOf(S.agent))} can’t use them in new conversations.</p>
  <div class="toolbar"><input type="text" id="tq" placeholder="Search…" class="w3"></div><div id="tlist"></div>`;
  const draw = () => { const q = $('#tq').value.toLowerCase();
    $('#tlist').innerHTML = ts.filter(t => !q || JSON.stringify(t).toLowerCase().includes(q)).map(t => `<div class="card row">${sw(t.enabled, `data-t="${esc(t.name)}"`)}
      <div class="grow"><b>${esc(t.label || t.name)}</b> ${t.platform && t.platform !== 'cli' ? `<span class="tag">only on ${esc(t.platform_label)}</span>` : ''} ${t.available === false ? '<span class="tag bad">not available here</span>' : ''} ${t.configured === false ? '<span class="tag">needs setup</span>' : ''}
      <div class="dim small">${esc(t.description || '')}</div>${(t.tools || []).length ? `<div class="k small">${esc((t.tools || []).map(x => x.name || x).join(' · '))}</div>` : ''}</div></div>`).join('');
    $('#tlist').querySelectorAll('[data-t]').forEach(c => c.onchange = () => doing(() => api('PUT', `/api/tools/toolsets/${encodeURIComponent(c.dataset.t)}`, {enabled: c.checked}), c.checked ? 'Turned on' : 'Turned off').catch(() => { c.checked = !c.checked; })); };
  $('#tq').oninput = draw; draw();
};

R.skills = async m => {
  const sk = await get('/api/skills');
  m.innerHTML = `<h2>Skills</h2><p class="sub">Know-how ${esc(nameOf(S.agent))} can pull up when needed. ${sk.length} installed.</p>
  <div class="toolbar"><input type="text" id="sq" placeholder="Search…" class="w3"><button class="btn sm" id="hub">Find more skills</button></div><div id="slist"></div>`;
  const draw = () => { const q = $('#sq').value.toLowerCase(), by = {};
    sk.filter(s => !q || (s.name + s.description + s.category).toLowerCase().includes(q)).forEach(s => (by[s.category || 'general'] ||= []).push(s));
    $('#slist').innerHTML = Object.entries(by).sort().map(([c, ss]) => `<h3>${esc(c)}</h3>` + ss.map(s => `<div class="card row">${sw(s.enabled, `data-s="${esc(s.name)}"`)}
      <div class="grow"><b>${esc(s.name)}</b> ${s.locked ? '<span class="tag">locked</span>' : ''} <span class="dim small">${esc(s.provenance?.source || s.provenance || '')}</span><div class="dim small">${esc(s.description || '')}</div></div>
      <button class="btn sm" data-open="${esc(s.name)}">Read / edit</button></div>`).join('')).join('');
    $('#slist').querySelectorAll('[data-s]').forEach(c => c.onchange = () => doing(() => api('PUT', '/api/skills/toggle', {name: c.dataset.s, enabled: c.checked}), 'Saved').catch(() => { c.checked = !c.checked; }));
    $('#slist').querySelectorAll('[data-open]').forEach(b => b.onclick = async () => { const n = b.dataset.open;
      const c = await doing(() => get('/api/skills/content?name=' + encodeURIComponent(n))); const txt = typeof c === 'string' ? c : c.content ?? '';
      modal(`<h2>${esc(n)}</h2><textarea id="skc" rows="24">${esc(txt)}</textarea>`, () => doing(() => api('PUT', '/api/skills/content', {name: n, content: $('#skc').value}), 'Skill saved'), 'Save'); }); };
  $('#sq').oninput = draw; draw();
  $('#hub').onclick = () => go('skillhub');
};
R.skillhub = async m => {
  m.innerHTML = `<h2>Find more skills</h2><p class="sub">Search the public skill libraries Hermes knows about.</p>
  <div class="toolbar"><input type="text" id="hq" placeholder="What should it know how to do?" class="w4"><button class="btn prime sm" id="hgo">Search</button><button class="btn sm" id="hupd">Check installed skills for updates</button></div><div id="hres"></div>`;
  const show = (list) => { $('#hres').innerHTML = (list || []).map(s => `<div class="card row"><div class="grow"><b>${esc(s.name || s.identifier)}</b> <span class="dim small">${esc(s.source || '')}</span><div class="dim small">${esc(s.description || '')}</div></div>
      <button class="btn sm" data-inst="${esc(s.identifier || s.id || s.name)}">Install</button></div>`).join('') || '<div class="empty">Nothing found.</div>';
    $('#hres').querySelectorAll('[data-inst]').forEach(b => b.onclick = () => modal(`<b>Install “${esc(b.dataset.inst)}” for ${esc(nameOf(S.agent))}?</b><p class="dim">Hermes scans it for risky content before installing.</p>`,
      () => doing(() => api('POST', '/api/skills/hub/install', {identifier: b.dataset.inst}), 'Installed'), 'Install')); };
  $('#hgo').onclick = async () => { $('#hres').innerHTML = '<div class="empty">Searching…</div>'; const r = await doing(() => get('/api/skills/hub/search?q=' + encodeURIComponent($('#hq').value))); show(r.results || r.skills || r); };
  $('#hupd').onclick = async () => { const r = await doing(() => get('/api/skills/hub/updates')); $('#hres').innerHTML = `<pre class="out">${esc(JSON.stringify(r, null, 2))}</pre>`; };
  try { const r = await get('/api/skills/hub/official'); show(r.results || r.skills || r); } catch (e) {}
};

R.mcp = async m => {
  const r = await get('/api/mcp/servers');
  m.innerHTML = `<h2>Connected services</h2><p class="sub">Outside services that give ${esc(nameOf(S.agent))} extra tools (MCP servers).</p>
  ${r.servers.map(s => `<div class="card"><div class="row">${sw(s.enabled !== false, `data-m="${esc(s.name)}" ${s.plugin ? 'disabled' : ''}`)}<div class="grow"><b>${esc(s.name)}</b> <span class="dim small">${esc(s.transport || '')} ${esc(s.url || s.command || '')}</span> ${s.plugin ? `<span class="tag">from plugin ${esc(s.plugin)}</span>` : ''}
    <div class="k small">${esc((Array.isArray(s.tools) ? s.tools.map(t => t.name || t) : s.tools?.include || []).join(' · '))}</div></div>
    <button class="btn sm" data-test="${esc(s.name)}">Test</button>${s.plugin ? '' : `<button class="btn sm su-danger" data-rm="${esc(s.name)}">Remove</button>`}</div><pre class="out" id="mo-${esc(s.name)}" style="display:none"></pre></div>`).join('') || '<div class="empty">None yet.</div>'}
  <h3>Add one</h3><div class="card"><div class="row"><input type="text" id="mn" placeholder="name"><input type="text" id="mu" placeholder="web address, or a command to run" class="grow"><button class="btn prime sm" id="madd">Add</button></div>
  <div class="dim small">Or browse the catalog below.</div></div><div id="mcat"></div>`;
  m.querySelectorAll('[data-m]').forEach(c => c.onchange = () => doing(() => api('PUT', `/api/mcp/servers/${encodeURIComponent(c.dataset.m)}/enabled`, {enabled: c.checked}), 'Saved. Applies to new conversations.'));
  m.querySelectorAll('[data-test]').forEach(b => b.onclick = async () => { const o = $('#mo-' + CSS.escape(b.dataset.test)); o.style.display = 'block'; o.textContent = 'Testing…';
    try { o.textContent = JSON.stringify(await api('POST', `/api/mcp/servers/${encodeURIComponent(b.dataset.test)}/test`, {}), null, 2); } catch (e) { o.textContent = e.message; } });
  m.querySelectorAll('[data-rm]').forEach(b => b.onclick = () => modal(`<b>Remove ${esc(b.dataset.rm)}?</b>`, () => doing(() => api('DELETE', `/api/mcp/servers/${encodeURIComponent(b.dataset.rm)}`), 'Removed').then(() => go('mcp')), 'Remove', true));
  $('#madd').onclick = () => { const n = $('#mn').value.trim(), u = $('#mu').value.trim(); if (!n || !u) return note('Name and address needed', true);
    const body = /^https?:/.test(u) ? {name: n, url: u} : {name: n, command: u.split(/\s+/)[0], args: u.split(/\s+/).slice(1)};
    doing(() => api('POST', '/api/mcp/servers', body), 'Added').then(() => go('mcp')); };
  try { const cat = await get('/api/mcp/catalog'); const items = cat.servers || cat.entries || cat.items || cat;
    if (Array.isArray(items) && items.length) $('#mcat').innerHTML = '<h3>Catalog</h3>' + items.slice(0, 80).map(x => `<div class="card row"><div class="grow"><b>${esc(x.name || x.id)}</b><div class="dim small">${esc(x.description || '')}</div></div><button class="btn sm" data-ci="${esc(x.id || x.name)}">Install</button></div>`).join('');
    m.querySelectorAll('[data-ci]').forEach(b => b.onclick = () => doing(() => api('POST', '/api/mcp/catalog/install', {id: b.dataset.ci, name: b.dataset.ci}), 'Installed').then(() => go('mcp')));
  } catch (e) {}
};

R.memory = async m => {
  const r = await get('/api/memory');
  m.innerHTML = `<h2>Memory</h2><p class="sub">What ${esc(nameOf(S.agent))} remembers between conversations.</p>
  <h3>Built-in notes</h3>${Object.entries(r.builtin_files || {}).map(([k, v]) => `<div class="card"><b>${esc(k)}</b> <span class="dim small">${esc(typeof v === 'object' ? (v.chars ?? v.size ?? '') + ' characters' : v)}</span></div>`).join('')}
  <h3>Extra memory service</h3><div class="card row"><select id="mp"><option value="">Built-in only</option>${r.providers.map(p => `<option value="${esc(p.name)}" ${p.name === r.active ? 'selected' : ''} ${p.available === false ? 'disabled' : ''}>${esc(p.name)}${p.configured ? '' : ' (needs setup)'}</option>`).join('')}</select><button class="btn sm" id="mpSave">Use this</button></div>
  ${r.providers.map(p => `<div class="card"><b>${esc(p.name)}</b> <span class="tag ${p.configured ? 'ok' : ''}">${esc(p.status || (p.configured ? 'ready' : 'not set up'))}</span><div class="dim small">${esc(p.description || '')}</div></div>`).join('')}
  <h3>Start fresh</h3><div class="card row"><div class="grow dim">Wipe what ${esc(nameOf(S.agent))} remembers. This can’t be undone.</div><button class="btn sm su-danger" id="mreset">Forget everything…</button></div>`;
  $('#mpSave').onclick = () => doing(() => api('PUT', '/api/memory/provider', {provider: $('#mp').value}), 'Saved');
  $('#mreset').onclick = () => modal(`<b>Wipe ${esc(nameOf(S.agent))}’s memory?</b><p>Type the agent’s name to confirm.</p><input type="text" id="mconf">`,
    () => { if ($('#mconf').value.trim().toLowerCase() !== S.agent && $('#mconf').value.trim().toLowerCase() !== nameOf(S.agent).toLowerCase()) { note('Name didn’t match', true); throw 0; }
      return doing(() => api('POST', '/api/memory/reset', {target: 'all'}), 'Memory wiped'); }, 'Wipe', true);
};

R.cron = async m => {
  const [jobs, tg] = await Promise.all([get('/api/cron/jobs'), get('/api/cron/delivery-targets').catch(() => [])]);
  const targets = (Array.isArray(tg) ? tg : tg.targets || []).map(t => t.id || t.value || t.name || t);
  m.innerHTML = `<h2>Schedules</h2><p class="sub">Jobs ${esc(nameOf(S.agent))} runs on its own. ${jobs.length} total.</p>
  <div class="toolbar"><button class="btn prime sm" id="cnew">＋ New schedule</button></div>
  ${jobs.map(j => `<div class="card"><div class="row"><div class="grow"><b>${esc(j.name || j.id)}</b> <span class="tag ${j.enabled && !j.paused_at ? 'ok' : ''}">${j.paused_at ? 'paused' : j.enabled ? (j.state || 'on') : 'off'}</span>
     <div class="dim small">${esc(j.schedule_display || j.schedule?.display || JSON.stringify(j.schedule))} · last ran ${esc(ago(j.last_run_at) || 'never')} ${j.last_status ? '· ' + esc(j.last_status) : ''} ${j.next_run_at ? '· next ' + esc(new Date(j.next_run_at).toLocaleString()) : ''}</div></div>
     <button class="btn sm" data-run="${j.id}">Run now</button><button class="btn sm" data-pz="${j.id}" data-on="${j.paused_at ? 1 : 0}">${j.paused_at ? 'Resume' : 'Pause'}</button><button class="btn sm" data-ed="${j.id}">Edit</button><button class="btn sm" data-hist="${j.id}">History</button><button class="btn sm su-danger" data-rm="${j.id}">Delete</button></div>
     <div id="ch-${j.id}"></div></div>`).join('')}`;
  const J = id => jobs.find(j => j.id === id);
  m.querySelectorAll('[data-run]').forEach(b => b.onclick = () => doing(() => api('POST', `/api/cron/jobs/${b.dataset.run}/trigger`, {}), 'Started'));
  m.querySelectorAll('[data-pz]').forEach(b => b.onclick = () => doing(() => api('POST', `/api/cron/jobs/${b.dataset.pz}/${b.dataset.on === '1' ? 'resume' : 'pause'}`, {}), 'Done').then(() => go('cron')));
  m.querySelectorAll('[data-rm]').forEach(b => b.onclick = () => modal(`<b>Delete “${esc(J(b.dataset.rm).name)}”?</b>`, () => doing(() => api('DELETE', `/api/cron/jobs/${b.dataset.rm}`), 'Deleted').then(() => go('cron')), 'Delete', true));
  m.querySelectorAll('[data-hist]').forEach(b => b.onclick = async () => { const r = await doing(() => get(`/api/cron/jobs/${b.dataset.hist}/runs`)); const runs = r.runs || r;
    $('#ch-' + b.dataset.hist).innerHTML = `<table><tr><th>When</th><th>Result</th><th>Took</th></tr>${(runs || []).slice(0, 15).map(x => `<tr><td>${esc(x.started_at || x.ran_at || x.time || '')}</td><td>${esc(x.status || x.result || '')}</td><td>${esc(x.duration_s ? Math.round(x.duration_s) + ' s' : '')}</td></tr>`).join('')}</table>`; });
  const form = (j = {}) => `<h2>${j.id ? 'Edit schedule' : 'New schedule'}</h2>
    <p class="dim small">When: “every 15m”, “0 9 * * 1-5” (weekdays 9am), “2h”, or a date.</p>
    <div class="row"><input type="text" id="fn" placeholder="Name" value="${esc(j.name || '')}" class="grow"><input type="text" id="fs" placeholder="When" value="${esc(typeof j.schedule === 'string' ? j.schedule : j.schedule?.expr || j.schedule?.display || j.schedule_display || '')}"></div>
    <p class="dim small mt">What to do</p><textarea id="fp" rows="10">${esc(j.prompt || '')}</textarea>
    <div class="row mt"><span class="dim small">Send result to</span><select id="fd">${['local', ...targets].map(t => `<option ${t === (j.deliver || 'local') ? 'selected' : ''}>${esc(t)}</option>`).join('')}</select>
    <input type="text" id="fsk" placeholder="skills (comma separated)" value="${esc((j.skills || []).join(', '))}" class="grow"></div>`;
  const vals = () => ({name: $('#fn').value.trim(), schedule: $('#fs').value.trim(), prompt: $('#fp').value, deliver: $('#fd').value, skills: $('#fsk').value.split(',').map(x => x.trim()).filter(Boolean)});
  $('#cnew').onclick = () => modal(form(), () => doing(() => api('POST', '/api/cron/jobs', vals()), 'Created').then(() => go('cron')), 'Create');
  m.querySelectorAll('[data-ed]').forEach(b => b.onclick = () => modal(form(J(b.dataset.ed)), () => doing(() => api('PUT', `/api/cron/jobs/${b.dataset.ed}`, {updates: vals()}), 'Saved').then(() => go('cron')), 'Save'));
};

R.channels = async m => {
  const r = await get('/api/messaging/platforms');
  const ps = r.platforms.sort((a, b) => (b.enabled - a.enabled) || (b.configured - a.configured) || a.name.localeCompare(b.name));
  m.innerHTML = `<h2>Chat channels</h2><p class="sub">Where people can message ${esc(nameOf(S.agent))}: Discord, Telegram, Slack, email and more.</p>
  ${ps.map(p => `<div class="card"><div class="row">${sw(p.enabled, `data-p="${esc(p.id)}"`)}<div class="grow"><b>${esc(p.name)}</b> <span class="tag ${p.state === 'connected' || p.state === 'running' ? 'ok' : p.error_message ? 'bad' : ''}">${esc(p.state || (p.configured ? 'set up' : 'not set up'))}</span>
    <div class="dim small">${esc(p.description || '')} ${p.error_message ? `<span class="c-red">${esc(p.error_message)}</span>` : ''}</div></div>
    <button class="btn sm" data-cfg="${esc(p.id)}">Set up</button><button class="btn sm" data-tst="${esc(p.id)}">Test</button></div></div>`).join('')}`;
  const P = id => ps.find(p => p.id === id);
  m.querySelectorAll('[data-p]').forEach(c => c.onchange = () => doing(() => api('PUT', `/api/messaging/platforms/${c.dataset.p}`, {enabled: c.checked}), 'Saved. Applies when Hermes next restarts its channels.').catch(() => { c.checked = !c.checked; }));
  m.querySelectorAll('[data-tst]').forEach(b => b.onclick = async () => { const res = await doing(() => api('POST', `/api/messaging/platforms/${b.dataset.tst}/test`, {})); modal(`<pre class="out">${esc(JSON.stringify(res, null, 2))}</pre>`, () => {}, 'Close'); });
  m.querySelectorAll('[data-cfg]').forEach(b => b.onclick = () => { const p = P(b.dataset.cfg), vars = p.env_vars || [];
    modal(`<h2>${esc(p.name)}</h2>${p.docs_url ? `<p><a href="${esc(p.docs_url)}" class="c-acc">How to set it up</a></p>` : ''}
      ${vars.map(v => { const k = v.key || v.name || v; return `<div class="field"><div><span class="k">${esc(k)}</span> ${v.is_set ? '<span class="tag ok">set</span>' : ''}${v.required ? ' <span class="tag">needed</span>' : ''}<div class="dim small">${esc(v.description || v.prompt || '')}</div></div>
        <input type="${v.is_password || v.password || /TOKEN|SECRET|KEY|PASSWORD/.test(k) ? 'password' : 'text'}" data-env="${esc(k)}" placeholder="${v.is_set ? 'leave empty to keep' : ''}" autocomplete="off"></div>`; }).join('') || '<p class="dim">Nothing to fill in.</p>'}`,
      () => { const env = {}; document.querySelectorAll('[data-env]').forEach(i => { if (i.value.trim()) env[i.dataset.env] = i.value.trim(); });
        return doing(() => api('PUT', `/api/messaging/platforms/${p.id}`, {env}), 'Saved').then(() => go('channels')); }, 'Save'); });
};

R.hooks = async m => {
  const [wh, pr, hk] = await Promise.all([get('/api/webhooks'), get('/api/pairing'), get('/api/ops/hooks').catch(() => ({hooks: [], valid_events: []}))]);
  m.innerHTML = `<h2>Webhooks & pairing</h2>
  <h3>Webhooks</h3><p class="dim">Let other apps (GitHub, payment tools…) wake ${esc(nameOf(S.agent))} up. Address: <span class="k">${esc(wh.base_url || '')}</span></p>
  <div class="card row">${sw(wh.enabled, 'id="whOn"')}<div class="grow">Accept webhooks</div><button class="btn sm" id="whNew">＋ New webhook</button></div>
  ${(wh.subscriptions || []).map(s => `<div class="card row">${sw(s.enabled !== false, `data-wh="${esc(s.name)}"`)}<div class="grow"><b>${esc(s.name)}</b><div class="dim small">${esc(s.description || '')} ${esc((s.events || []).join(', '))}</div></div><button class="btn sm su-danger" data-whrm="${esc(s.name)}">Delete</button></div>`).join('')}
  <h3>People waiting to be let in</h3><p class="dim">When someone new messages ${esc(nameOf(S.agent))} on a chat channel, they ask to pair first.</p>
  ${(pr.pending || []).map(x => `<div class="card row"><div class="grow"><b>${esc(x.user_name || x.user_id)}</b> <span class="dim">${esc(x.platform)} · code ${esc(x.code || '')}</span></div><button class="btn prime sm" data-ok='${esc(JSON.stringify({platform: x.platform, code: x.code || '', request_id: x.request_id || ''}))}'>Let in</button></div>`).join('') || '<div class="dim">Nobody waiting.</div>'}
  <h3>Already let in</h3>${(pr.approved || []).map(x => `<div class="card row"><div class="grow"><b>${esc(x.user_name || x.user_id)}</b> <span class="dim">${esc(x.platform)}</span></div><button class="btn sm su-danger" data-rv='${esc(JSON.stringify({platform: x.platform, user_id: x.user_id}))}'>Remove</button></div>`).join('') || '<div class="dim">Nobody yet.</div>'}
  <h3>Event hooks</h3><p class="dim">Scripts Hermes runs on events. ${hk.hooks.length} set.</p>${hk.hooks.map(h => `<div class="card"><span class="k">${esc(h.event || '')}</span> ${esc(h.command || h.name || JSON.stringify(h))}</div>`).join('')}`;
  $('#whOn').onchange = e => doing(() => e.target.checked ? api('POST', '/api/webhooks/enable', {}) : api('PUT', '/api/messaging/platforms/webhook', {enabled: false}), e.target.checked ? 'Webhooks on' : 'Webhooks off. Applies when Hermes next restarts its channels.').catch(() => { e.target.checked = !e.target.checked; });
  m.querySelectorAll('[data-wh]').forEach(c => c.onchange = () => doing(() => api('PUT', `/api/webhooks/${encodeURIComponent(c.dataset.wh)}/enabled`, {enabled: c.checked}), 'Saved'));
  m.querySelectorAll('[data-whrm]').forEach(b => b.onclick = () => modal(`<b>Delete webhook ${esc(b.dataset.whrm)}?</b>`, () => doing(() => api('DELETE', `/api/webhooks/${encodeURIComponent(b.dataset.whrm)}`), 'Deleted').then(() => go('hooks')), 'Delete', true));
  m.querySelectorAll('[data-ok]').forEach(b => b.onclick = () => doing(() => api('POST', '/api/pairing/approve', {...JSON.parse(b.dataset.ok), profile: S.agent}), 'Let in').then(() => go('hooks')));
  m.querySelectorAll('[data-rv]').forEach(b => b.onclick = () => doing(() => api('POST', '/api/pairing/revoke', {...JSON.parse(b.dataset.rv), profile: S.agent}), 'Removed').then(() => go('hooks')));
  $('#whNew').onclick = () => modal(`<h2>New webhook</h2><input type="text" id="wn" placeholder="name" class="wf"><p class="dim small">What should happen when it fires?</p><textarea id="wp" rows="6"></textarea>`,
    () => doing(() => api('POST', '/api/webhooks', {name: $('#wn').value.trim(), prompt: $('#wp').value}), 'Created').then(() => go('hooks')), 'Create');
};

// Plugins: what this agent has, what the other agents could lend it, Hermes' catalog, and the ones built in.
// The catalog is about 10 MB from Hermes, so it is fetched once in the background and kept trimmed (PL.entries);
// only the small "does this agent have it" part (PL.state) is kept per agent.
const PL = {entries: null, state: {}, q: '', tier: 'top', kind: ''};
const plPath = n => String(n).split('/').map(encodeURIComponent).join('/');
const PL_GROUPS = {'': 'Optional extras', platforms: 'Chat channels', web: 'Web search and reading', browser: 'Web browsers', image_gen: 'Picture makers', video_gen: 'Video makers',
  delegation: 'Hand-offs to other agents', cron_providers: 'Schedulers', dashboard_auth: 'Sign-in for Hermes’ own web page'};
const PL_KEEP = ['name', 'title', 'description', 'tier', 'category', 'maintainer', 'repo', 'sha_short', 'docs_url', 'version', 'capabilities', 'known_issues', 'requires_hermes'];
const later = fn => setTimeout(fn, 40);       // a dialog opened from inside another dialog's button waits for the first to close

R.plugins = async m => {
  const agent = S.agent, who = nameOf(agent), others = S.profiles.map(p => p.name).filter(n => n !== agent);
  const [hub, au, ...oh] = await Promise.all([get('/api/dashboard/plugins/hub'), get('/api/dashboard/plugins/auto-update').catch(() => null),
    ...others.map(o => get('/api/dashboard/plugins/hub', o).catch(() => ({plugins: []})))]);
  const rows = hub.plugins || [], mine = rows.filter(p => p.source !== 'bundled'), built = rows.filter(p => p.source === 'bundled');
  const seen = {}; rows.forEach(p => seen[p.name] = (seen[p.name] || 0) + 1);
  const keyOf = p => seen[p.name] > 1 ? p.path.split('/plugins/').pop() : p.name;      // two built-ins can share a short name
  const have = new Set(mine.map(p => p.name)), lend = {};
  others.forEach((o, i) => (oh[i].plugins || []).filter(p => p.source !== 'bundled' && !have.has(p.name)).forEach(p => (lend[p.name] ||= {p, from: []}).from.push(o)));
  const groups = {}; built.forEach(p => { const rel = p.path.split('/plugins/').pop().split('/'); (groups[rel.length > 1 ? rel[0] : ''] ||= []).push(p); });
  const isOn = p => p.runtime_status === 'enabled';
  const clip = t => `<div class="dim small su-clip" title="Click to read it all">${esc(t || '')}</div>`;
  const row = (p, own) => `<div class="card"><div class="row">${sw(isOn(p), `data-pl="${esc(keyOf(p))}"`)}
    <div class="grow"><b>${esc(p.name)}</b> <span class="dim small">${p.version ? 'v' + esc(p.version) : ''}</span>
      ${!isOn(p) && p.runtime_status !== 'inactive' ? `<span class="tag bad">${esc(p.runtime_status)}</span>` : ''}
      ${p.removed_reason ? '<span class="tag bad">recalled by Hermes</span>' : ''} ${p.auth_required ? '<span class="tag">needs sign-in</span>' : ''} <span data-ups="${esc(p.name)}"></span>
      ${clip(p.description)}${p.removed_reason ? `<div class="small c-red">${esc(p.removed_reason)}</div>` : ''}
      ${p.auth_required && p.auth_command ? `<div class="dim small">To sign in, run in Terminal: <span class="k">${esc(p.auth_command)}</span></div>` : ''}</div>
    ${own && p.can_update_git ? `<button class="btn sm" data-upd="${esc(p.name)}">Update</button>` : ''}${own && p.can_remove ? `<button class="btn sm su-danger" data-rm="${esc(p.name)}">Remove</button>` : ''}</div></div>`;
  const grp = (k, open) => !groups[k] ? '' : `<details class="su-grp" ${open ? 'open' : ''}><summary>${esc(PL_GROUPS[k] || k.replace(/_/g, ' '))} <span class="dim small">${groups[k].filter(isOn).length} of ${groups[k].length} on</span></summary>${groups[k].map(p => row(p)).join('')}</details>`;
  m.innerHTML = `<h2>Plugins</h2><p class="sub">Add-ons that give ${esc(who)} new tools, chat channels or memory. Each agent has its own set.</p>
  <h3>${esc(who)}’s plugins</h3>${mine.map(p => row(p, true)).join('') || `<div class="card dim">None yet. Add one from the lists below.</div>`}
  ${Object.keys(lend).length ? `<h3>From your other agents</h3>${Object.values(lend).map(({p, from}) => `<div class="card"><div class="row"><div class="grow"><b>${esc(p.name)}</b> <span class="dim small">${from.map(nameOf).map(esc).join(', ')} ${from.length > 1 ? 'have' : 'has'} it</span>${clip(p.description)}</div>
     <button class="btn prime sm" data-lend="${esc(p.name)}" data-from="${esc(from[0])}">Add to ${esc(who)}</button></div></div>`).join('')}` : ''}
  <h3>Hermes catalog</h3><div class="toolbar"><input type="text" id="plQ" placeholder="Search the catalog…" class="w3" value="${esc(PL.q)}">
    <select id="plTier"><option value="top">Official and verified</option><option value="all" ${PL.tier === 'all' ? 'selected' : ''}>Community too</option></select><select id="plKind"><option value="">Every kind</option></select><span class="dim small" id="plN"></span></div>
  <div id="plCat"><div class="empty">Loading the catalog…</div></div>
  <h3>From a git address</h3><div class="card row"><input type="text" id="purl" class="grow" placeholder="https://github.com/someone/their-plugin"><button class="btn sm" id="pinst">Install</button></div>
  <h3>Built into Hermes</h3><p class="dim">These ship with Hermes. On means ${esc(who)} can use it; channels and tools still need their own setup on their pages.</p>
  ${grp('', true)}${Object.keys(groups).filter(k => k).sort((a, b) => (PL_GROUPS[a] || a).localeCompare(PL_GROUPS[b] || b)).map(k => grp(k)).join('')}
  <h3>Upkeep</h3><div class="card row">${au ? sw(au.auto_apply, 'id="plAuto"') + `<div class="grow">Keep plugins up to date on their own <span class="dim small">checks every ${Math.round(au.check_hours || 24)} h</span></div>` : '<div class="grow"></div>'}
    <button class="btn sm" id="pupd">Update all now</button><button class="btn sm" id="pscan">Look for new plugin folders</button></div>`;

  const here = () => S.agent === agent && S.page === 'plugins' && document.body.contains(m);
  const reload = () => { delete PL.state[agent]; if (here()) go('plugins'); };
  const busy = t => { const b = $('#mOk'); if (b) { b.textContent = t; b.disabled = true; } };
  const act = (verb, name, body = {}, method = 'POST') => api(method, `/api/dashboard/agent-plugins/${plPath(name)}${verb ? '/' + verb : ''}`, body, agent, 600);
  const added = r => { reload();
    const bits = [r.missing_env?.length ? `<p><b>It still needs:</b> <span class="k">${esc(r.missing_env.join(', '))}</span></p>` : '', r.known_issues?.length ? `<p class="small"><b>Known issues:</b> ${r.known_issues.map(x => esc(x.summary || x.title || x)).join('; ')}</p>` : '',
      r.restart_required ? '<p class="dim">It starts working after Hermes restarts (Hermes itself → Restart).</p>' : ''].filter(Boolean);
    if (!bits.length) return note(`${r.plugin_name || 'Plugin'} is on for ${who}`);
    later(() => modal(`<h2>${esc(r.plugin_name || 'Plugin')} added to ${esc(who)}</h2>${bits.join('')}`, async () => { if (r.missing_env?.length) go('keys'); }, r.missing_env?.length ? 'Add them now' : 'OK')); };
  const install = (body, title, detail) => modal(`<h2>Add ${esc(title)} to ${esc(who)}?</h2>${detail}<p class="dim small">A plugin runs code on your Mac with ${esc(who)}’s access. Hermes scans it before turning it on.</p>`,
    () => { busy('Installing…'); return doing(() => api('POST', '/api/dashboard/agent-plugins/install', {identifier: '', enable: true, ...body}, agent, 600)).then(added); }, 'Install');
  const update = (name, extra = {}) => doing(() => act('update', name, extra)).then(r => {
    if (r.consent_required) return later(() => modal(`<h2>${esc(name)} asks for more access</h2><p class="dim">${esc(r.error || '')}</p><pre class="out">${esc(JSON.stringify(r.delta ?? {}, null, 2))}</pre>`, () => update(name, {accept_capabilities: true}), 'Allow and update', true));
    if (r.scan_blocked) return later(() => modal(`<h2>Hermes’ safety scan flagged this update</h2><p class="dim">${esc(r.error || '')}</p><pre class="out">${esc(JSON.stringify(r.scan_findings ?? [], null, 2))}</pre>`, () => update(name, {force: true}), 'Update anyway', true));
    note(r.unchanged || r.up_to_date ? `${name} is already up to date` : `${name} updated` + (r.restart_required ? '. Restart Hermes to finish.' : '')); reload(); }, () => {});

  const wire = root => {
    root.querySelectorAll('.su-clip').forEach(d => d.onclick = () => d.classList.toggle('open'));
    root.querySelectorAll('[data-pl]').forEach(c => c.onchange = () => doing(() => act(c.checked ? 'enable' : 'disable', c.dataset.pl)).then(
      r => note(r.restart_required ? `Saved. ${c.checked ? 'It starts' : 'It stops'} for ${who} after Hermes restarts (Hermes itself → Restart).` : c.checked ? `On for ${who}` : `Off for ${who}`), () => { c.checked = !c.checked; }));
    root.querySelectorAll('[data-upd]').forEach(b => b.onclick = () => update(b.dataset.upd));
    root.querySelectorAll('[data-rm]').forEach(b => b.onclick = () => modal(`<h2>Remove ${esc(b.dataset.rm)} from ${esc(who)}?</h2><p class="dim">Its files are deleted from ${esc(who)}. Other agents keep their own copy.</p>`,
      () => doing(() => act('', b.dataset.rm, undefined, 'DELETE'), 'Removed').then(reload), 'Remove', true));
  };
  wire(m);
  m.querySelectorAll('[data-lend]').forEach(b => b.onclick = () => { const name = b.dataset.lend, from = b.dataset.from, p = lend[name].p;
    modal(`<h2>Add ${esc(name)} to ${esc(who)}?</h2><p class="dim">${esc(p.description || '')}</p><p>${esc(who)} gets everything this plugin can do, the same as ${esc(nameOf(from))}. If it needs keys, ${esc(who)} needs its own under Keys &amp; accounts.</p>`,
      async () => { busy('Adding…');
        const r = await doing(() => call('/desk/plugin-copy', {from, to: agent, name}));
        if (r.catalog_name) return added(await doing(() => api('POST', '/api/dashboard/agent-plugins/install', {identifier: '', catalog_name: r.catalog_name, enable: true}, agent, 600)));
        await get('/api/dashboard/plugins/rescan', agent).catch(() => {});
        try { const e = await act('enable', name); note(e.restart_required ? `Added. It starts for ${who} after Hermes restarts.` : `${name} is on for ${who}`); }
        catch (e) { note(`Copied, but Hermes would not turn it on: ${e.message}`, true); }
        reload(); }, 'Add'); });
  $('#pinst').onclick = () => { const u = $('#purl').value.trim(); if (!u) return note('Paste the address first', true);
    install({identifier: u}, 'this plugin', `<p class="k">${esc(u)}</p><p class="c-red">Not from the Hermes catalog, so nobody has reviewed it. Only install code you trust.</p>`); };
  if ($('#plAuto')) $('#plAuto').onchange = e => doing(() => api('PUT', '/api/dashboard/plugins/auto-update', {enabled: e.target.checked}), e.target.checked ? 'Plugins will update on their own' : 'Plugins update only when you ask').catch(() => { e.target.checked = !e.target.checked; });
  $('#pupd').onclick = async () => { note('Checking every plugin…'); const r = await doing(() => api('POST', '/api/dashboard/agent-plugins/update-all', {}, agent, 600));
    const res = r.results || []; reload();
    later(() => modal(`<h2>Plugin updates</h2>${res.map(x => `<div class="field"><b>${esc(x.name)}</b><span>${esc(String(x.status).replace(/_/g, ' '))} <span class="dim small">${esc(x.detail || '')}</span></span></div>`).join('') || '<p class="dim">Nothing to update.</p>'}`, async () => {}, 'OK')); };
  $('#pscan').onclick = () => doing(() => get('/api/dashboard/plugins/rescan', agent), 'Looked again').then(reload);

  // ---- catalog (arrives after the rest of the page)
  const drawCat = () => { if (!here() || !$('#plCat')) return; const st = PL.state[agent];
    if (!PL.entries || !st) return;
    if (st.error) return $('#plCat').innerHTML = `<div class="card"><b>Couldn’t load the catalog.</b><div class="dim">${esc(st.error)}</div></div>`;
    const q = PL.q.toLowerCase(), rank = {official: 0, verified: 1};
    const pool = PL.entries.filter(e => (PL.tier === 'all' || e.tier !== 'community') && (!PL.kind || e.category === PL.kind));
    const hit = pool.filter(e => !q || (e.name + ' ' + (e.title || '') + ' ' + e.description + ' ' + e.maintainer).toLowerCase().includes(q))
      .sort((a, b) => (rank[a.tier] ?? 2) - (rank[b.tier] ?? 2) || a.name.localeCompare(b.name));
    const more = q && PL.tier !== 'all' ? PL.entries.filter(e => e.tier === 'community' && (e.name + ' ' + e.description).toLowerCase().includes(q)).length : 0;
    $('#plN').textContent = `${hit.length.toLocaleString()} of ${PL.entries.length.toLocaleString()}` + (hit.length > 60 ? ', showing the first 60' : '');
    $('#plCat').innerHTML = hit.slice(0, 60).map(e => { const s = st.map[e.name];
      return `<div class="card"><div class="row"><div class="grow"><b>${esc(e.title || e.name)}</b> <span class="tag ${e.tier === 'community' ? '' : 'ok'}">${esc(e.tier)}</span> <span class="tag">${esc(e.category)}</span> ${s ? '<span class="tag ok">' + esc(who) + ' has it</span>' : ''}
        <span class="dim small">by ${esc(e.maintainer || 'unknown')}</span>${clip(e.description)}</div>
        ${s ? (s.update ? `<button class="btn sm" data-upd="${esc(e.name)}">Update</button>` : '') : `<button class="btn prime sm" data-cat="${esc(e.name)}">Add</button>`}</div></div>`; }).join('')
      || `<div class="empty">Nothing matches.</div>`;
    if (more) $('#plCat').insertAdjacentHTML('beforeend', `<div class="card row"><div class="grow dim">${more.toLocaleString()} community plugin${more === 1 ? '' : 's'} also match${more === 1 ? 'es' : ''}.</div><button class="btn sm" id="plMore">Show them</button></div>`);
    if ($('#plMore')) $('#plMore').onclick = () => { PL.tier = 'all'; $('#plTier').value = 'all'; drawCat(); };
    wire($('#plCat'));
    $('#plCat').querySelectorAll('[data-cat]').forEach(b => b.onclick = () => { const e = PL.entries.find(x => x.name === b.dataset.cat), c = e.capabilities || {};
      install({catalog_name: e.name}, e.title || e.name, `<p class="dim">${esc(e.description)}</p>
        ${c.provides_tools?.length ? `<p class="small"><b>New tools (${c.provides_tools.length}):</b> <span class="k">${esc(c.provides_tools.slice(0, 14).join(' · '))}${c.provides_tools.length > 14 ? ' …' : ''}</span></p>` : ''}
        ${c.requires_env?.length ? `<p class="small"><b>Needs these keys:</b> <span class="k">${esc(c.requires_env.join(', '))}</span></p>` : ''}
        ${e.known_issues?.length ? `<p class="small c-red"><b>Known issues:</b> ${e.known_issues.map(x => esc(x.summary || x.title || (typeof x === 'string' ? x : JSON.stringify(x)))).join('; ')}</p>` : ''}
        <p class="small dim">${e.tier === 'community' ? 'Community plugin: listed in the catalog, not reviewed by the Hermes team.' : e.tier === 'official' ? 'Official: made by the Hermes team.' : 'Verified: reviewed by the Hermes team.'}
          ${e.repo ? `<br><span class="k">${esc(e.repo)} @ ${esc(e.sha_short || '')}</span>` : ''}</p>`); }); };
  const fillUps = () => { const st = PL.state[agent]; if (!here() || !st?.map) return;
    m.querySelectorAll('[data-ups]').forEach(s => { const x = st.map[s.dataset.ups]; if (!x?.update) return;
      s.innerHTML = `<span class="tag ok">update ready</span>`; const r = s.closest('.row');
      if (!r.querySelector('[data-upd]')) { r.querySelector('[data-rm]')?.insertAdjacentHTML('beforebegin', `<button class="btn sm" data-upd="${esc(s.dataset.ups)}">Update</button>`); r.querySelector('[data-upd]').onclick = () => update(s.dataset.ups); } }); };
  const kinds = () => { if (!PL.entries || !here()) return; $('#plKind').innerHTML = '<option value="">Every kind</option>' + [...new Set(PL.entries.map(e => e.category))].sort().map(k => `<option ${k === PL.kind ? 'selected' : ''}>${esc(k)}</option>`).join(''); };
  $('#plQ').oninput = e => { PL.q = e.target.value; drawCat(); };
  $('#plTier').onchange = e => { PL.tier = e.target.value; drawCat(); };
  $('#plKind').onchange = e => { PL.kind = e.target.value; drawCat(); };
  if (PL.entries && PL.state[agent]) { kinds(); drawCat(); fillUps(); }
  else get('/api/dashboard/plugins/catalog', agent).then(c => {
    const map = {}; (c.entries || []).forEach(e => { if (e.installed) map[e.name] = {update: !!e.update_available}; });
    PL.entries = (c.entries || []).map(e => Object.fromEntries(PL_KEEP.map(k => [k, e[k]]))); PL.state[agent] = {map};
  }, e => { PL.entries ||= []; PL.state[agent] = {map: {}, error: e.message}; }).then(() => { kinds(); drawCat(); fillUps(); });
};

R.all = async m => {
  const [sch, cfg] = await Promise.all([get('/api/config/schema'), get('/api/config')]);
  const getv = k => k.split('.').reduce((o, p) => o == null ? undefined : o[p], cfg);
  const changes = {};
  const cats = [...sch.category_order, ...new Set(Object.values(sch.fields).map(f => f.category).filter(c => !sch.category_order.includes(c)))];
  const label = k => k.split('.').pop().replace(/_/g, ' ');
  const input = (k, f, v) => {
    const cur = changes[k] !== undefined ? changes[k] : v;
    if (f.type === 'boolean') return sw(!!cur, `data-f="${esc(k)}"`);
    if (f.type === 'select') return `<select data-f="${esc(k)}">${(f.options || []).map(o => `<option value="${esc(o)}" ${String(o) === String(cur ?? '') ? 'selected' : ''}>${esc(o === '' ? '(default)' : o)}</option>`).join('')}</select>`;
    if (f.type === 'list') return `<textarea data-f="${esc(k)}" data-list="1" rows="${Math.min(8, 1 + JSON.stringify(cur ?? []).length / 50 | 0)}">${esc(JSON.stringify(cur ?? [], null, 1))}</textarea>`;
    if (f.type === 'number') return `<input type="number" step="any" data-f="${esc(k)}" value="${esc(cur ?? '')}">`;
    const secret = /key|token|secret|password/i.test(k) && typeof cur === 'string' && cur;
    return `<input type="${secret ? 'password' : 'text'}" data-f="${esc(k)}" value="${esc(typeof cur === 'object' && cur !== null ? JSON.stringify(cur) : cur ?? '')}">`;
  };
  m.innerHTML = `<h2>Every setting</h2><p class="sub">All ${Object.keys(sch.fields).length} of Hermes’ settings for ${esc(nameOf(S.agent))}, straight from Hermes. New ones show up here after Hermes updates.</p>
  <div class="toolbar"><input type="text" id="aq" placeholder="Search settings…" class="w4"><select id="ac"><option value="">All areas</option>${cats.map(c => `<option>${esc(c)}</option>`).join('')}</select>
   <button class="btn sm" id="raw">Edit the settings file directly</button></div><div id="alist"></div>`;
  const draw = () => {
    const q = $('#aq').value.toLowerCase(), c = $('#ac').value;
    let html = '', n = 0;
    for (const cat of cats) {
      if (c && cat !== c) continue;
      const fs = Object.entries(sch.fields).filter(([k, f]) => f.category === cat && (!q || (k + ' ' + f.description).toLowerCase().includes(q)));
      if (!fs.length) continue;
      html += `<h3>${esc(cat)}</h3>`;
      for (const [k, f] of fs) { if (++n > 400) break;
        html += `<div class="field ${changes[k] !== undefined ? 'changed' : ''}"><div><b>${esc(label(k))}</b> <span class="k small">${esc(k)}</span><div class="dim small">${esc(f.description || '')}</div></div><div>${input(k, f, getv(k))}</div></div>`; }
    }
    $('#alist').innerHTML = html + (n > 400 ? '<div class="empty">Showing the first 400. Search to narrow down.</div>' : '') || '<div class="empty">Nothing matches.</div>';
    $('#alist').querySelectorAll('[data-f]').forEach(el => el.onchange = () => {
      const k = el.dataset.f, f = sch.fields[k]; let v;
      if (el.type === 'checkbox') v = el.checked;
      else if (el.dataset.list) { try { v = JSON.parse(el.value); } catch (e) { return note('That list isn’t valid. Keep the [ ] and quotes.', true); } }
      else if (f.type === 'number') v = el.value === '' ? null : Number(el.value);
      else v = el.value;
      if (JSON.stringify(v) === JSON.stringify(getv(k))) delete changes[k]; else changes[k] = v;
      el.closest('.field').classList.toggle('changed', changes[k] !== undefined);
      dirty(Object.keys(changes).length, save, () => { for (const k in changes) delete changes[k]; dirty(0); draw(); });
    });
  };
  const save = () => {
    const nested = {}; for (const [k, v] of Object.entries(changes)) { const ps = k.split('.'); let o = nested; ps.slice(0, -1).forEach(p => o = o[p] ||= {}); o[ps.at(-1)] = v; }
    modal(`<b>Save ${Object.keys(changes).length} change(s)?</b><pre class="out">${esc(Object.entries(changes).map(([k, v]) => k + ' → ' + JSON.stringify(v)).join('\n'))}</pre><p class="dim small">Most changes apply to new conversations.</p>`,
      () => doing(() => api('PUT', '/api/config', {config: nested}), 'Saved').then(() => go('all')), 'Save');
  };
  $('#aq').oninput = draw; $('#ac').onchange = draw; draw();
  $('#raw').onclick = async () => { const r = await doing(() => get('/api/config/raw')); const y = typeof r === 'string' ? r : r.yaml ?? r.content ?? '';
    modal(`<h2>Settings file</h2><p class="dim small">For experts. Hermes checks it before saving.</p><textarea id="rawy" rows="28">${esc(y)}</textarea>`,
      () => doing(() => api('PUT', '/api/config/raw', {yaml_text: $('#rawy').value, yaml: $('#rawy').value}), 'Saved').then(() => go('all')), 'Save', true); };
};

R.usage = async m => {
  const u = await get('/api/analytics/usage?days=30');
  const t = u.totals || {}, money = x => x == null ? '–' : '$' + Number(x).toFixed(2);
  const max = Math.max(1, ...u.daily.map(d => d.estimated_cost || 0));
  m.innerHTML = `<h2>Usage & cost</h2><p class="sub">Last ${u.period_days} days for ${esc(nameOf(S.agent))}.</p>
  <div class="grid2"><div class="card"><div class="dim small">Estimated cost</div><b>${money(t.estimated_cost)}</b></div><div class="card"><div class="dim small">Conversations</div><b>${t.sessions ?? '–'}</b></div>
   <div class="card"><div class="dim small">Calls to the AI</div><b>${t.api_calls ?? '–'}</b></div><div class="card"><div class="dim small">Words in / out (tokens)</div><b>${(t.input_tokens || 0).toLocaleString()} / ${(t.output_tokens || 0).toLocaleString()}</b></div></div>
  <h3>Per day</h3><div class="card">${u.daily.map(d => `<div class="row small"><span class="dim w1">${esc(d.day)}</span><div style="height:9px;background:var(--acc);opacity:.7;border-radius:4px;width:${(d.estimated_cost || 0) / max * 60}%"></div><span>${money(d.estimated_cost)}</span></div>`).join('')}</div>
  <h3>By model</h3><table><tr><th>Model</th><th>Cost</th><th>Calls</th></tr>${u.by_model.map(x => `<tr><td>${esc(x.model)}</td><td>${money(x.estimated_cost)}</td><td>${x.api_calls ?? ''}</td></tr>`).join('')}</table>
  <h3>Most used tools</h3><table><tr><th>Tool</th><th>Times</th></tr>${(u.tools || []).slice(0, 20).map(x => `<tr><td>${esc(x.name || x.tool)}</td><td>${x.count ?? x.calls ?? ''}</td></tr>`).join('')}</table>`;
};

R.logs = async m => {
  m.innerHTML = `<h2>Logs</h2><p class="sub">What Hermes wrote down while working.</p>
  <div class="toolbar"><select id="lf"><option value="agent">Agent</option><option value="errors">Errors only</option><option value="gateway">Hermes service</option><option value="update">Updates</option></select>
   <input type="text" id="ls" placeholder="Search…"><button class="btn sm" id="lgo">Refresh</button></div><pre class="out" id="lo">Loading…</pre>`;
  const load = async () => { const r = await doing(() => get(`/api/logs?file=${$('#lf').value}&lines=400${$('#ls').value ? '&search=' + encodeURIComponent($('#ls').value) : ''}`));
    if (!$('#lo')) return; $('#lo').textContent = (r.lines || []).join('\n') || '(empty)'; $('#lo').scrollTop = 1e9; };
  $('#lgo').onclick = load; $('#lf').onchange = load; load();
};

R.health = async m => {
  m.innerHTML = `<h2>Health checks</h2><p class="sub">Ask Hermes to check itself.</p>
  <div class="row"><button class="btn prime sm" data-a="doctor">Check everything is working</button><button class="btn sm" data-a="security-audit">Security check</button><button class="btn sm" id="cps">Saved file snapshots</button></div><pre class="out mt" id="ho">Pick a check.</pre>`;
  m.querySelectorAll('[data-a]').forEach(b => b.onclick = async () => { const a = b.dataset.a; $('#ho').textContent = 'Running…';
    await doing(() => api('POST', `/api/ops/${a}`, {}));
    for (let i = 0; i < 120; i++) { await new Promise(r => setTimeout(r, 1500)); const s = await get(`/api/actions/${a}/status`).catch(() => null); if (!$('#ho')) break; if (!s) continue;
      $('#ho').textContent = (s.lines || s.tail || []).join ? (s.lines || s.tail).join('\n') : JSON.stringify(s, null, 2); if (s.running === false) break; } });
  $('#cps').onclick = async () => { const r = await doing(() => get('/api/ops/checkpoints')); $('#ho').textContent = JSON.stringify(r, null, 2); };
};

R.team = async m => {
  const ps = (await get('/api/profiles')).profiles;
  m.innerHTML = `<h2>Agents</h2><p class="sub">Each agent has its own personality, brain, keys, skills and schedules.</p>
  ${ps.map(p => `<div class="card row"><div class="grow"><b>${esc(nameOf(p.name))}</b> <span class="k small">${esc(p.name)}</span> ${p.is_default ? '<span class="tag">main</span>' : ''}
    <div class="dim small">${esc(p.model || '')} · ${p.skill_count} skills ${p.description ? '· ' + esc(p.description) : ''}</div></div>
    <button class="btn sm" data-sel="${esc(p.name)}">Set up</button>${p.is_default ? '' : `<button class="btn sm" data-ren="${esc(p.name)}">Rename</button><button class="btn sm su-danger" data-del="${esc(p.name)}">Delete</button>`}</div>`).join('')}
  <h3>New agent</h3><div class="card"><div class="row"><input type="text" id="nn" placeholder="short name (letters, no spaces)"><select id="nc"><option value="">Start blank</option>${ps.map(p => `<option value="${esc(p.name)}">Copy settings from ${esc(nameOf(p.name))}</option>`).join('')}</select>
   <label><input type="checkbox" id="nall"> copy everything (memory, skills, history)</label></div>
   <input type="text" id="nd" placeholder="What is this agent for?" class="wf mt"><div class="row mt"><button class="btn prime sm" id="ngo">Create</button></div></div>`;
  m.querySelectorAll('[data-sel]').forEach(b => b.onclick = () => { S.agent = b.dataset.sel; localStorage.agentSetupAgent = S.agent; go('home'); });
  m.querySelectorAll('[data-ren]').forEach(b => b.onclick = () => modal(`<b>New name for ${esc(b.dataset.ren)}</b><input type="text" id="rn" class="wf">`,
    () => doing(() => api('PATCH', `/api/profiles/${b.dataset.ren}`, {new_name: $('#rn').value.trim()}, b.dataset.ren), 'Renamed').then(boot), 'Rename'));
  m.querySelectorAll('[data-del]').forEach(b => b.onclick = () => modal(`<b>Delete ${esc(nameOf(b.dataset.del))} for good?</b><p>Its memory, history, keys and schedules go too. Type <span class="k">${esc(b.dataset.del)}</span> to confirm.</p><input type="text" id="dc">`,
    () => { if ($('#dc').value.trim() !== b.dataset.del) { note('Name didn’t match', true); throw 0; } return doing(() => api('DELETE', `/api/profiles/${b.dataset.del}`, undefined, b.dataset.del), 'Deleted').then(boot); }, 'Delete', true));
  $('#ngo').onclick = () => { const n = $('#nn').value.trim(); if (!/^[a-z0-9][a-z0-9_-]{0,40}$/.test(n)) return note('Use lowercase letters, numbers, - or _', true);
    doing(() => api('POST', '/api/profiles', {name: n, description: $('#nd').value.trim() || null, clone_from: $('#nc').value || null, clone_all: $('#nall').checked}, null), 'Created ' + n).then(boot); };
};

R.hermes = async m => {
  const [st, up] = await Promise.all([get('/api/status'), get('/api/hermes/update/check').catch(e => ({message: e.message}))]);
  m.innerHTML = `<h2>Hermes itself</h2><p class="sub">The engine all your agents run on.</p>
  <div class="grid2"><div class="card"><div class="dim small">Version</div><b>v${esc(st.version)}</b><div class="dim small">${esc(st.release_date || '')} · ${esc(up.channel || '')} channel</div></div>
   <div class="card"><div class="dim small">Service</div><b>${st.gateway_running ? 'Running' : 'Stopped'}</b><div class="dim small">${esc(st.gateway_state || '')}</div></div>
   <div class="card"><div class="dim small">Settings format</div><b>${st.config_version}${st.config_version < st.latest_config_version ? ' → ' + st.latest_config_version : ''}</b><div class="dim small">${st.config_version < st.latest_config_version ? 'can be upgraded' : 'up to date'}</div></div></div>
  <h3>Updates</h3><div class="card">${up.update_available ? `<b>A new version is ready</b> <span class="dim">(${up.behind} change${up.behind === 1 ? '' : 's'} behind)</span>` : `<b>Up to date</b> ${up.message ? '<span class="dim">' + esc(up.message) + '</span>' : ''}`}
   <div class="dim small mt">${(up.commits || []).slice(0, 12).map(c => '· ' + esc(c.subject || c.message || c)).join('<br>')}</div>
   <div class="row"><button class="btn ${up.update_available ? 'prime sm' : 'sm'}" id="upgo" ${up.can_apply ? '' : 'disabled'}>Update Hermes</button><button class="btn sm" id="upchk">Check again</button></div></div>
  <h3>Service</h3><div class="card row"><div class="grow dim">Restarting stops anything your agents are doing right now, then starts them again.</div><button class="btn sm su-danger" id="rst">Restart Hermes now…</button></div>
  <pre class="out" id="uo" style="display:none"></pre>`;
  $('#upchk').onclick = () => go('hermes');
  $('#upgo').onclick = () => modal(`<b>Update Hermes now?</b><p>Your agents pause while it updates, then come back.</p>
     <p class="c-red"><b>Heads up:</b> the Discord call-voice changes on this Mac were made inside Hermes’ own code. Updating sets them aside and call voice will stop working until they’re moved into a plugin.</p>`,
    async () => { await doing(() => api('POST', '/api/hermes/update', {}), 'Update started'); $('#uo').style.display = 'block';
      for (let i = 0; i < 400; i++) { await new Promise(r => setTimeout(r, 2000)); const s = await get('/api/actions/hermes-update/status').catch(() => null); if (!s) continue; $('#uo').textContent = (s.lines || []).join('\n'); if (s.running === false) break; } }, 'Update anyway', true);
  $('#rst').onclick = () => modal('<b>Restart Hermes now?</b><p>Anything running stops: chats mid-answer, schedules mid-run.</p>', () => doing(() => api('POST', '/api/gateway/restart', {}), 'Restarting…'), 'Restart', true);
};

// ------------------------------------------------------------------ start
async function boot() {
  try { const s = await (await fetch('/hermes/status', {headers: {'X-Desk-Key': KEY}})).json();
    $('#suConn').textContent = s.connected ? `Hermes connected · v${(s.endpoint?.code_sha || '').slice(0, 7)}` : 'Hermes not connected: ' + (s.error || 'starting…'); $('#suConn').className = s.connected ? '' : 'bad'; } catch (e) {}
  try { S.profiles = (await get('/api/profiles', 'default')).profiles; } catch (e) { $('#suMain').innerHTML = `<div class="card"><b>Can’t reach Hermes.</b><div class="dim">${esc(e.message)}</div></div>`; return; }
  if (!S.profiles.some(p => p.name === S.agent)) S.agent = S.profiles[0]?.name || 'default';
  const h = location.hash.match(/^#setup\/(\w+)(?:\/(\w+))?/); if (h && R[h[1]]) { S.page = h[1]; if (h[2]) S.agent = h[2]; }
  if (!R[S.page]) S.page = 'home';
  go(S.page);
}
document.addEventListener('keydown', e => { if (e.key === 'Escape' && $('#suDlg')) $('#suDlg').style.display = 'none'; });

  window.SETUP = {mount(el) {
    if (!document.getElementById('suDlg')) document.body.insertAdjacentHTML('beforeend',
      '<div class="su-dlg" id="suDlg"><div class="box" id="suDlgBox"></div></div><div class="su-save" id="suSave"><span id="suSaveTxt"></span><button class="btn quiet sm" id="suSaveUndo">Undo</button><button class="btn prime sm" id="suSaveGo">Save</button></div>');
    $('#suSaveGo').onclick = () => saveFn && saveFn();
    el.innerHTML = `<div class="page-h"><div><h1>Agent setup</h1><p>Everything Hermes can do, set up for each agent.</p></div><div class="r"><span class="muted small" id="suConn">connecting…</span></div></div>
      <div class="su-agents" id="suAgents"></div>
      <div class="setup"><div class="su-side" id="suNav"></div><div id="suMain"><div class="empty">Loading…</div></div></div>`;
    boot();
  }, leave() { dirty(0); const d = $('#suDlg'); if (d) d.style.display = 'none'; }};
})();
// If Desk opened straight onto Agent setup (or with #setup in the address), draw it now that this file has loaded.
try { if (location.hash.startsWith('#setup')) { ui.page = 'setup'; save(); } if (ui.page === 'setup' && S) { render.key = ''; render(); } } catch (e) {}
