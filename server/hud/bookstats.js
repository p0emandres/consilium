// Book tab, more ways to look at a trader's record (added 4 Dec 2026; read-only).
// The page calls BKX.html(agent) at the end of the Book's right-hand column. Data: GET /desk/bookstats?agent=
// (watch/bookstats.py): every fill, the moments the strategy changed, the daily scoreboard notes. All sums are
// done here so the window picker is instant. Counting matches the Book's own line and the agent's own review:
// one closing fill = one result; it wins when its closed profit is above zero (before fees);
// net = closed profit − every fee paid in the window (opening fills too).
(() => {
  const WINS = [['24h', '24h', 1], ['3d', '3 days', 3], ['7d', '7 days', 7], ['30d', '30 days', 30], ['all', 'All', 0]];
  const mem = (() => { try { return JSON.parse(localStorage.getItem('consilium.bkx') || '{}'); } catch { return {}; } })();
  const B = window.BKX = {d: {}, tried: {}, miss: false, win: WINS.some(w => w[0] === mem.win) ? mem.win : '24h', sel: null, more: false};

  const dayOf = t => { const d = new Date(t * 1000); return d.getFullYear() + '-' + (d.getMonth() + 1) + '-' + d.getDate(); };
  const dlab = t => new Date(t * 1000).toLocaleDateString(undefined, {day: 'numeric', month: 'short'});
  const hm = t => { const d = new Date(t * 1000); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); };
  const cls = v => v < -.004 ? 'dn' : v > .004 ? 'up' : '';
  const pct = (w, n) => n ? Math.round(w / n * 100) + '%' : '–';

  // one closing fill = one result (same as the Book's "% won" and the agent's own review)
  function tally(F, t0, t1) {
    let n = 0, w = 0, gross = 0, fees = 0; const by = {};
    for (const x of F) { if (x.t < t0 || x.t >= t1) continue;
      const c = by[x.c] ||= {c: x.c, n: 0, w: 0, gross: 0, fees: 0};
      fees += x.f; gross += x.p; c.fees += x.f; c.gross += x.p;
      if (x.p) { n++; c.n++; if (x.p > 0) { w++; c.w++; } } }
    return {n, w, l: n - w, gross, fees, net: gross - fees, by: Object.values(by).map(c => ({...c, net: c.gross - c.fees})).sort((a, b) => Math.abs(b.net) - Math.abs(a.net))};
  }

  // everything that does not depend on the clock, worked out once per reading
  function model(d) {
    if (d._m) return d._m;
    const F = d.fills || [], steps = [], seen = {};
    for (const c of d.changes || []) {      // changes made on the same day are one step
      const k = dayOf(c.t); let s = seen[k];
      if (!s) { s = seen[k] = {key: k, t: c.t, exact: !!c.exact, list: []}; steps.push(s); }
      if (c.t < s.t) { s.t = c.t; s.exact = !!c.exact; }
      s.list.push(c);
    }
    steps.sort((a, b) => a.t - b.t);
    steps.forEach((s, i) => { s.i = i; s.t1 = steps[i + 1]?.t ?? Infinity; s.label = dlab(s.t); s.at = s.label + (s.exact ? ' ' + hm(s.t) : ''); s.st = tally(F, s.t, s.t1);
      s.titles = s.list.map(c => c.title).filter((x, j, a) => a.indexOf(x) === j); });
    const first = F.length ? F[0].t : (steps[0]?.t ?? d.now), pre = steps.length && F.length && F[0].t < steps[0].t ? tally(F, -Infinity, steps[0].t) : null;
    let cum = 0, lo = 0, hi = 0; const pts = [];
    for (const x of F) { if (!x.p && !x.f) continue; cum += x.p - x.f; pts.push([x.t, cum]); lo = Math.min(lo, cum); hi = Math.max(hi, cum); }
    return d._m = {F, steps, pre, T0: Math.min(first, steps[0]?.t ?? first), pts, cum, lo, hi};
  }

  function chart(M, now, winDays) {
    const W = 480, H = 196, L = 40, R = 12, T = 18, Bm = 22, T0 = M.T0, T1 = Math.max(now, T0 + 60);
    const x = t => L + (Math.min(Math.max(t, T0), T1) - T0) / (T1 - T0) * (W - L - R), span = (M.hi - M.lo) || 1, lo = M.lo - span * .08, hi = M.hi + span * .08;
    const y = v => T + (hi - v) / (hi - lo) * (H - T - Bm), f1 = v => v.toFixed(1);
    let p = `M${f1(x(T0))} ${f1(y(0))}`; for (const [t, v] of M.pts) p += `H${f1(x(t))}V${f1(y(v))}`; p += `H${f1(x(T1))}`;
    const sel = M.steps.find(s => s.key === B.sel);
    let lastLab = -99; const marks = M.steps.map(s => { const X = x(s.t), on = s.key === B.sel, lab = X - lastLab > 46 && X < W - R - 44; if (lab) lastLab = X;
      return `<g class="mk ${on ? 'on' : ''}" data-bkx="step:${s.key}"><title>${esc(s.at + (s.exact ? '' : ' (time of day not written down)') + ' · ' + s.list.length + (s.list.length > 1 ? ' changes' : ' change') + '\n' + s.titles.slice(0, 6).join('\n') + (s.titles.length > 6 ? '\n…' : '') + '\nClick to see what changed')}</title><line x1="${f1(X)}" x2="${f1(X)}" y1="${T - 4}" y2="${H - Bm}"/><path d="M${f1(X)} ${T - 11}l4.5 4.5l-4.5 4.5l-4.5 -4.5z"/><rect x="${f1(X - 8)}" y="0" width="16" height="${H - Bm}"/>${lab ? `<text x="${f1(X)}" y="${H - 7}" text-anchor="middle">${esc(s.label)}</text>` : ''}</g>`; }).join('');
    const w0 = winDays ? now - winDays * 86400 : T0;
    return `<svg class="bkx-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Profit banked over time, with strategy changes marked">
      ${sel ? `<rect class="span" x="${f1(x(sel.t))}" y="${T - 4}" width="${f1(Math.max(2, x(sel.t1) - x(sel.t)))}" height="${H - Bm - T + 4}"/>` : ''}
      <line class="zero" x1="${L}" x2="${W - R}" y1="${f1(y(0))}" y2="${f1(y(0))}"/>
      <path class="ar" d="${p}V${f1(y(0))}Z"/><path class="ln" d="${p}"/>
      <text x="${L - 6}" y="${f1(y(0) + 3)}" text-anchor="end">$0</text>
      ${M.hi > span * .18 ? `<text x="${L - 6}" y="${f1(y(M.hi) + 3)}" text-anchor="end">${esc(money(M.hi, 1).replace(/\.\d+$/, ''))}</text>` : ''}
      ${M.lo < -span * .18 ? `<text x="${L - 6}" y="${f1(y(M.lo) + 3)}" text-anchor="end">${esc(money(M.lo, 1).replace(/\.\d+$/, ''))}</text>` : ''}
      <line class="win" x1="${f1(x(w0))}" x2="${f1(x(T1))}" y1="${H - Bm + 3}" y2="${H - Bm + 3}"><title>The window picked above</title></line>
      ${marks}
      <text x="${W - R}" y="${H - 7}" text-anchor="end">now</text></svg>`;
  }

  const stLine = st => st.n ? `${pct(st.w, st.n)} won of ${st.n} · <span class="${cls(st.net)}">${money(st.net, 1)}</span>` : 'no closing fills';

  function detail(M, s) {
    const prev = s.i ? M.steps[s.i - 1].st : M.pre, till = s.t1 === Infinity ? 'so far' : 'until ' + M.steps[s.i + 1].at;
    return `<div class="bkx-det"><div class="bkx-deth"><b>${esc(s.at)}</b><span>${s.list.length} ${s.list.length > 1 ? 'changes' : 'change'}${s.exact ? '' : ' · time of day not written down, shown at midday'}</span><button data-bkx="step:" title="Close">×</button></div>
      <div class="bkx-ba"><div><small>Before${s.i ? ' · from ' + esc(M.steps[s.i - 1].at) : ''}</small>${prev ? stLine(prev) : 'no trades yet'}</div><div><small>After · ${esc(till)}</small>${stLine(s.st)}</div></div>
      ${s.list.map(c => `<div class="bkx-ch"><time>${c.exact ? hm(c.t) : c.approx === 'night' ? 'night' : '–'}</time><div><b>${esc(c.title)}</b>${c.what ? `<code>${esc(c.what)}</code>` : ''}${c.text ? `<p title="${esc(c.text)}">${esc(c.text)}</p>` : ''}</div></div>`).join('')}</div>`;
  }

  function body(id, d) {
    const M = model(d), F = M.F, now = Date.now() / 1000, name = esc(typeof nameOf === 'function' ? nameOf(id) : id);
    const tl = Object.fromEntries(WINS.map(([k, , days]) => [k, tally(F, days ? now - days * 86400 : -Infinity, Infinity)]));
    const [wk, wl, wd] = WINS.find(w => w[0] === B.win), st = tl[wk], coins = st.by.filter(c => c.n || Math.abs(c.net) > .004), show = B.more ? coins : coins.slice(0, 5);
    const sel = M.steps.find(s => s.key === B.sel);
    return `<h4>Win rate by window · Hyperliquid</h4>
      <div class="bkx-pan"><div class="bkx-seg">${WINS.map(([k, l]) => `<button class="${k === wk ? 'on' : ''}" data-bkx="win:${k}" title="${tl[k].w} of ${tl[k].n} closing fills won">${l}<b>${pct(tl[k].w, tl[k].n)}</b></button>`).join('')}</div>
        <div class="bkx-big"><b>${pct(st.w, st.n)}</b><span>${st.n ? `won · <b>${st.w}</b> of ${st.n} closing fill${st.n > 1 ? 's' : ''} · <b>${st.l}</b> lost` : 'No closing fills'} ${wd ? 'in the last ' + wl : 'in all'}</span></div>
        <div class="bkx-bar ${st.n ? '' : 'none'}"><i style="width:${st.n ? st.w / st.n * 100 : 0}%"></i></div>
        <div class="bkx-3"><span><small>Closed profit</small><span class="${cls(st.gross)}">${money(st.gross, 1)}</span></span><span><small>Fees</small>${st.fees > .004 ? '−' : ''}${money(st.fees)}</span><span class="net"><small>Net</small><span class="${cls(st.net)}">${money(st.net, 1)}</span></span></div>
        ${show.length ? `<div class="bkx-coins">${show.map(c => `<div class="bkrow"><b>${esc(c.c)}</b><span class="muted">${c.n ? `${pct(c.w, c.n)} won · ${c.n} closing fill${c.n > 1 ? 's' : ''}` : 'fees only'}</span><span class="m ${cls(c.net)}">${money(c.net, 1)}</span></div>`).join('')}
          ${coins.length > 5 ? `<button class="bkx-more" data-bkx="more:">${B.more ? 'Show fewer' : `Show ${coins.length - 5} more market${coins.length - 5 > 1 ? 's' : ''}`}</button>` : ''}</div>` : ''}</div>
      <h4>Timeline · profit banked, strategy changes marked</h4>
      <div class="bkx-pan">${F.length ? chart(M, now, wd) : '<p class="muted small m0">No fills yet.</p>'}
        <div class="bkx-key"><span><i class="k1"></i>banked so far <b class="${cls(M.cum)}">${money(M.cum, 1)}</b></span><span><i class="k2"></i>strategy change · click</span><span><i class="k3"></i>window picked</span></div>
        ${sel ? detail(M, sel) : ''}</div>
      <h4>Between strategy changes</h4>
      ${M.steps.length ? M.steps.slice().reverse().map(s => `<button class="bkx-per ${s.key === B.sel ? 'on' : ''}" data-bkx="step:${s.key}" title="${esc(s.titles.join('\n'))}"><b>${esc(s.at)} → ${s.t1 === Infinity ? 'now' : esc(M.steps[s.i + 1].at)}${s.t1 === Infinity ? '<em>CURRENT</em>' : ''}</b><span class="wr">${s.st.n ? `${pct(s.st.w, s.st.n)} <small>won of ${s.st.n}</small>` : '<small>no closing fills</small>'}</span><span class="m ${cls(s.st.net)}">${s.st.n || Math.abs(s.st.net) > .004 ? money(s.st.net, 1) : '–'}</span><span class="why">${s.list.length > 1 ? s.list.length + ' changes: ' : ''}${esc(s.titles.join(' · '))}</span></button>`).join('') : '<p class="muted small">No strategy changes logged yet.</p>'}
      ${d.score?.length ? `<h4>Daily 2x scoreboard · ${name}'s own notes</h4>${d.score.slice().reverse().slice(0, 14).map(s => `<div class="bkx-sc" title="${esc(s.text)}"><b>${esc(dlab(s.t))}</b>${s.mult != null ? `<span>${money(s.start)} → ${money(s.end)}</span><span>×${s.mult.toFixed(2)}</span><i class="${s.hit ? 'hit' : 'miss'}">${s.hit ? 'HIT' : 'MISS'}</i>` : `<span class="muted">${esc(s.text.slice(0, 90))}</span>`}</div>`).join('')}` : ''}
      <p class="note">Counted per closing fill, the same way as the line at the top and ${name}'s own review: a fill wins when its closed profit is above zero, before fees. Net is closed profit minus every fee paid in the window. Funding and open positions are not in these sums. Changes come from ${name}'s strategy changelog and rule journal; same-day changes are grouped. Fills read ${typeof ago === 'function' ? ago(d.at) || 'just now' : ''}${d.error ? ` <b class="dn">Couldn't reach Hyperliquid; showing the last reading.</b>` : '.'}</p>`;
  }

  function want(id) {
    if (document.hidden) return;
    const now = Date.now();
    if (B.miss || now - (B.tried[id] || 0) < 60000) return;                // at most one look a minute, only while the Book is showing; an old server is asked once
    B.tried[id] = now;
    fetch('/desk/bookstats?agent=' + encodeURIComponent(id)).then(r => r.ok ? r.json() : Promise.reject(r.status))
      .then(j => { B.miss = false; B.d[id] = j; paint(); })
      .catch(s => { if (s === 404) { B.miss = true; paint(); } });
  }
  function paint() { const el = document.getElementById('bkx'); if (el) el.outerHTML = B.html(el.dataset.agent); }

  B.html = id => {
    let inner = '';
    try {
      want(id);
      const d = B.d[id];
      if (d && !d.ok && d.why) return '';                                   // no Hyperliquid account: nothing to add
      inner = d && d.ok ? body(id, d)
        : `<h4>Stats over time · Hyperliquid</h4><p class="muted small">${B.miss ? 'Win rate by window, the timeline and strategy periods appear here once the Desk’s helper (the small server behind this window) has been restarted.' : d ? 'Couldn’t reach Hyperliquid yet; trying again in a minute.' : 'Reading the fills…'}</p>`;
    } catch (e) { console.warn('bookstats', e); inner = ''; }                // never let this panel break the Book
    return `<div class="bkx" id="bkx" data-agent="${esc(id)}">${inner}</div>`;
  };

  document.addEventListener('click', e => {
    const t = e.target.closest?.('[data-bkx]'); if (!t) return;
    const i = t.dataset.bkx.indexOf(':'), k = t.dataset.bkx.slice(0, i), v = t.dataset.bkx.slice(i + 1);
    if (k === 'win') { B.win = v; try { localStorage.setItem('consilium.bkx', JSON.stringify({win: v})); } catch { } }
    if (k === 'step') B.sel = !v || B.sel === v ? null : v;
    if (k === 'more') B.more = !B.more;
    paint();
  });
})();
