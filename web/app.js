/* SMC Order Block Terminal – front-end. All detection happens server-side in the
   user's original TMFEngine; this file only draws what the server reports. */
(() => {
'use strict';
const $ = (s) => document.querySelector(s);
const FONT = getComputedStyle(document.body).fontFamily;
const BROWSER_TZ = Intl.DateTimeFormat().resolvedOptions().timeZone;

/* ------------------------------------------------------------- settings */
const KEY = 'smc-ob-terminal.v2';      // v2: forget the old saved provider choice
const DEF = { showBull: true, showBear: true, labels: true, mitigated: true,
  bullColor: '#16c784', bearColor: '#ea3943', opacity: 26, maxOB: 10,
  provider: 'yahoo', symbol: '^NSEI', timeframe: '15m', engine: null };
let S;
try { S = { ...DEF, ...JSON.parse(localStorage.getItem(KEY) || '{}') }; } catch { S = { ...DEF }; }
const save = () => { try { localStorage.setItem(KEY, JSON.stringify(S)); } catch { /* private mode */ } };

/* ---------------------------------------------------------------- state */
let config = null, meta = null, zones = [], bars = [], tz = BROWSER_TZ, prec = 2;
let awaiting = true, lastGood = null;

/* ------------------------------------------------------------ formatting */
const dtfCache = {};
const dtf = (k, o) => dtfCache[k + tz] ||= new Intl.DateTimeFormat('en-GB', { timeZone: tz, hourCycle: 'h23', ...o });
const tickMarkFormatter = (t, type) => {
  const d = new Date(t * 1000);
  if (type === 0) return dtf('y', { year: 'numeric' }).format(d);
  if (type === 1) return dtf('m', { month: 'short' }).format(d);
  if (type === 2) return dtf('d', { day: 'numeric', month: 'short' }).format(d);
  return dtf('t', { hour: '2-digit', minute: '2-digit' }).format(d);
};
const timeFormatter = (t) => dtf('f', { day: '2-digit', month: 'short', year: '2-digit', hour: '2-digit', minute: '2-digit' }).format(new Date(t * 1000));
const fmt = (p) => (p == null || !isFinite(p)) ? '—' : p.toLocaleString('en-US', { minimumFractionDigits: prec, maximumFractionDigits: prec });
const precisionFor = (p) => p >= 10 ? 2 : p >= 1 ? 4 : p >= 0.1 ? 5 : p >= 0.01 ? 6 : 8;
const rgba = (hex, a) => { const n = parseInt(hex.slice(1), 16); return `rgba(${n >> 16 & 255},${n >> 8 & 255},${n & 255},${a})`; };
const ago = (s) => { s = Math.max(0, s); return s < 90 ? 'just now' : s < 5400 ? Math.round(s / 60) + 'm ago' : s < 129600 ? Math.round(s / 3600) + 'h ago' : Math.round(s / 86400) + 'd ago'; };
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

/* ---------------------------------------------------------------- chart */
const chart = LightweightCharts.createChart($('#chart'), {
  autoSize: true,
  layout: { background: { type: 'solid', color: '#080b12' }, textColor: '#8b97b3', fontFamily: FONT, fontSize: 12 },
  grid: { vertLines: { color: '#0f1521' }, horzLines: { color: '#0f1521' } },
  crosshair: { mode: LightweightCharts.CrosshairMode.Normal,
    vertLine: { color: '#4a5a7a', labelBackgroundColor: '#2b3a57' }, horzLine: { color: '#4a5a7a', labelBackgroundColor: '#2b3a57' } },
  rightPriceScale: { borderColor: '#1c2638', scaleMargins: { top: 0.08, bottom: 0.08 } },
  timeScale: { borderColor: '#1c2638', timeVisible: true, secondsVisible: false, rightOffset: 8, barSpacing: 9, minBarSpacing: 0.4, tickMarkFormatter },
  localization: { timeFormatter },
});
const series = chart.addCandlestickSeries({
  upColor: '#16c784', downColor: '#ea3943', borderUpColor: '#16c784', borderDownColor: '#ea3943',
  wickUpColor: '#16c784', wickDownColor: '#ea3943', priceLineVisible: true, lastValueVisible: true,
});

/* Order-block rectangles are a series primitive, so they are positioned by the chart's own
   time/price scales and follow every zoom, scroll and resize exactly. */
class OBRenderer {
  constructor(src) { this.src = src; }
  draw(target) {
    target.useBitmapCoordinateSpace(({ context: ctx, horizontalPixelRatio: hr, verticalPixelRatio: vr, mediaSize }) => {
      const { rects, style } = this.src;
      for (const r of rects) {
        const x1 = r.x1, x2 = r.open ? mediaSize.width : r.x2;
        if (x2 <= 0 || x1 >= mediaSize.width || x2 <= x1) continue;
        const top = Math.min(r.y1, r.y2), h = Math.max(1, Math.abs(r.y2 - r.y1));
        const col = r.z.side === 'bull' ? style.bull : style.bear;
        const a = r.open ? style.opacity : style.opacity * 0.5;
        ctx.fillStyle = rgba(col, a);
        ctx.fillRect(x1 * hr, top * vr, (x2 - x1) * hr, h * vr);
        ctx.strokeStyle = rgba(col, Math.min(1, a + 0.5));
        ctx.lineWidth = Math.max(1, Math.round(hr));
        ctx.setLineDash(r.open ? [] : [4 * hr, 3 * hr]);
        ctx.strokeRect(x1 * hr, top * vr, (x2 - x1) * hr, h * vr);
        ctx.setLineDash([]);
        if (style.labels) {
          const lx = (Math.max(x1, 0) + 6) * hr;
          ctx.textBaseline = 'top';
          ctx.font = `600 ${Math.round(11 * vr)}px ${FONT}`;
          ctx.fillStyle = rgba(col, 1);
          const ty = h < 18 ? top - 14 : top + 4;
          const txt = (r.z.side === 'bull' ? 'Bull OB' : 'Bear OB') + (r.open ? '' : ' · mitigated');
          ctx.lineJoin = 'round'; ctx.lineWidth = 3 * hr; ctx.strokeStyle = 'rgba(8,11,18,.85)';
          ctx.strokeText(txt, lx, ty * vr); ctx.fillText(txt, lx, ty * vr);
          if (h >= 36) {
            ctx.font = `${Math.round(10 * vr)}px ${FONT}`;
            ctx.fillStyle = rgba('#d6dbe8', 0.75);
            const lv = `${fmt(r.z.high)} – ${fmt(r.z.low)}`;
            ctx.strokeText(lv, lx, (top + 18) * vr); ctx.fillText(lv, lx, (top + 18) * vr);
          }
        }
      }
    });
  }
}
class OBPaneView {
  constructor(src) { this.r = new OBRenderer(src); }
  zOrder() { return 'bottom'; }          // behind the candles, like a TradingView box
  renderer() { return this.r; }
}
class OBPrimitive {
  constructor() {
    this.zones = []; this.rects = []; this.chart = null; this.series = null; this.requestUpdate = null;
    this.style = { bull: S.bullColor, bear: S.bearColor, opacity: 0.26, labels: true };
    this.views = [new OBPaneView(this)];
  }
  attached({ chart, series, requestUpdate }) { this.chart = chart; this.series = series; this.requestUpdate = requestUpdate; }
  detached() { this.chart = this.series = this.requestUpdate = null; }
  paneViews() { return this.views; }
  updateAllViews() { this.compute(); }
  setData(zs, style) { this.zones = zs; this.style = style; this.compute(); if (this.requestUpdate) this.requestUpdate(); }
  compute() {
    this.rects = [];
    if (!this.chart) return;
    const ts = this.chart.timeScale();
    for (const z of this.zones) {
      const y1 = this.series.priceToCoordinate(z.high), y2 = this.series.priceToCoordinate(z.low);
      const x1 = ts.timeToCoordinate(z.origin_time);
      if (y1 == null || y2 == null || x1 == null) continue;
      const open = z.status === 'active';
      let x2 = null;
      if (!open) { x2 = z.mitigated_time ? ts.timeToCoordinate(z.mitigated_time) : null; if (x2 == null) continue; }
      this.rects.push({ x1, x2, y1, y2, z, open });
    }
  }
}
const obLayer = new OBPrimitive();
series.attachPrimitive(obLayer);

/* ------------------------------------------------------- zone selection */
function visibleZones() {
  const out = [];
  for (const side of ['bull', 'bear']) {
    if (!(side === 'bull' ? S.showBull : S.showBear)) continue;
    const zs = zones.filter((z) => z.side === side && (S.mitigated || z.status === 'active'))
      .sort((a, b) => b.detected_time - a.detected_time || b.id - a.id);
    out.push(...zs.slice(0, Math.max(1, S.maxOB | 0)));
  }
  return out;
}
function redraw() {
  obLayer.setData(visibleZones(), { bull: S.bullColor, bear: S.bearColor, opacity: S.opacity / 100, labels: S.labels });
  renderStats(); renderList();
}

/* ---------------------------------------------------------------- stats */
const sortedZones = () => [...zones].sort((a, b) => b.detected_time - a.detected_time || b.id - a.id);
function renderStats() {
  const c = (side, active) => zones.filter((z) => z.side === side && (!active || z.status === 'active')).length;
  $('#stBull').textContent = c('bull'); $('#stBear').textContent = c('bear');
  $('#stBullA').textContent = c('bull', true); $('#stBearA').textContent = c('bear', true);
  $('#stTf').textContent = meta ? meta.timeframe : '—';
  $('#stN').textContent = meta ? (meta.candles_analysed || 0).toLocaleString() : '0';
  renderLatest();
}
function renderLatest() {
  const el = $('#latest'), z = sortedZones()[0];
  if (!z) { el.className = 'latest'; el.textContent = 'None detected yet'; $('#latestAge').textContent = ''; return; }
  el.className = 'latest ' + z.side;
  el.innerHTML = `<b style="color:${z.side === 'bull' ? S.bullColor : S.bearColor}">${z.kind}</b> · ${fmt(z.high)} – ${fmt(z.low)}<br>` +
    `<span class="muted">${timeFormatter(z.detected_time)} · ${z.status === 'active' ? 'Active' : 'Mitigated'}</span>`;
  $('#latestAge').textContent = ago(Date.now() / 1000 - z.detected_time);
}
function renderList() {
  const ul = $('#obList'), list = sortedZones().slice(0, 60);
  $('#listCount').textContent = zones.length ? `${zones.length} found` : '';
  if (!list.length) { ul.innerHTML = '<li class="empty" style="cursor:default;display:block">No order blocks in the loaded data</li>'; return; }
  ul.innerHTML = list.map((z) => `<li data-t="${z.origin_time}"><span class="tag ${z.side}">${z.side === 'bull' ? 'BULL' : 'BEAR'}</span>` +
    `<span class="lv">${fmt(z.high)} – ${fmt(z.low)}</span><span class="st ${z.status}">${z.status === 'active' ? 'Active' : 'Mitigated'}</span>` +
    `<span class="sub">${esc(timeFormatter(z.origin_time))}</span></li>`).join('');
}
$('#obList').addEventListener('click', (e) => {
  const li = e.target.closest('li[data-t]'); if (!li) return;
  const t = +li.dataset.t; let lo = 0, hi = bars.length - 1;
  while (lo < hi) { const m = (lo + hi) >> 1; if (bars[m].time < t) lo = m + 1; else hi = m; }
  chart.timeScale().setVisibleLogicalRange({ from: lo - 30, to: Math.min(bars.length + 6, lo + 90) });
  $('#panel').classList.remove('open');
});

/* --------------------------------------------------------- price readout */
function readout(c) {
  if (!c) return;
  const up = c.close >= c.open;
  $('#roO').textContent = fmt(c.open); $('#roH').textContent = fmt(c.high);
  $('#roL').textContent = fmt(c.low); $('#roC').textContent = fmt(c.close);
  const chg = $('#roChg'), pct = (c.close - c.open) / c.open * 100;
  chg.textContent = `${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%`; chg.className = 'ro-item ' + (up ? 'ro-up' : 'ro-dn');
}
chart.subscribeCrosshairMove((p) => { const d = p.time ? p.seriesData.get(series) : null; readout(d || bars[bars.length - 1]); });

/* ------------------------------------------------------------ status/UI */
function setStatus(kind, text) { $('#dot').className = 'dot ' + (kind === 'live' ? 'live' : kind === 'err' ? 'err' : ''); $('#statusText').textContent = text; }
function showBanner(msg, isErr) { const b = $('#banner'); b.textContent = msg; b.className = 'banner' + (isErr ? ' error' : ''); }
const hideBanner = () => $('#banner').classList.add('hidden');
function serverState(state, message) {
  if (state === 'live') setStatus('live', 'Live');
  else if (state === 'reconnecting') setStatus('err', 'Reconnecting…' + (message ? ' ' + message.slice(0, 60) : ''));
  else setStatus('', 'Connecting…');
}

/* ------------------------------------------------------------ websocket */
let ws = null, wsTimer = null, wsBackoff = 1;
function connect() {
  ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  ws.onopen = () => { wsBackoff = 1; subscribe(); };
  ws.onmessage = (e) => { try { handle(JSON.parse(e.data)); } catch (err) { console.error(err); } };
  ws.onclose = () => {
    setStatus('err', 'Server disconnected – retrying…');
    clearTimeout(wsTimer); wsTimer = setTimeout(connect, wsBackoff * 1000); wsBackoff = Math.min(wsBackoff * 2, 15);
  };
  ws.onerror = () => ws.close();
}
function subscribe() {
  if (!ws || ws.readyState !== 1 || !config) return;
  const p = config.providers.find((x) => x.id === S.provider);
  if (p && p.id === 'dhan' && !p.configured) { openDhan(); return; }
  awaiting = true; setStatus('', 'Loading…');
  showBanner(`Loading ${S.symbol} ${S.timeframe}…`);
  ws.send(JSON.stringify({ action: 'subscribe', provider: S.provider, symbol: S.symbol, timeframe: S.timeframe, engine: S.engine }));
}
function handle(m) {
  if (m.type === 'snapshot') return applySnapshot(m);
  if (m.type === 'error') return onError(m);
  if (awaiting) return;                                   // stale message from a previous subscription
  if (m.type === 'candle') applyCandle(m.candle);
  else if (m.type === 'zones') { zones = m.zones; if (meta) meta.candles_analysed = m.candles_analysed; redraw(); }
  else if (m.type === 'status') serverState(m.state, m.message);
}
function applySnapshot(m) {
  awaiting = false; meta = m.meta; zones = m.zones;
  lastGood = { provider: meta.provider, symbol: meta.symbol, timeframe: meta.timeframe }; bars = m.candles.slice();
  tz = meta.timezone || BROWSER_TZ;
  if (bars.length) {
    prec = precisionFor(bars[bars.length - 1].close);
    series.applyOptions({ priceFormat: { type: 'price', precision: prec, minMove: 1 / 10 ** prec } });
  }
  series.setData(bars);
  const n = bars.length;
  chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - 140), to: n + 8 });
  $('#roSymbol').textContent = `${meta.symbol} · ${meta.timeframe}`;
  readout(bars[n - 1]);
  syncEngineInputs(meta.engine);
  n ? hideBanner() : showBanner('No candles returned for this symbol/timeframe.', true);
  serverState(m.state, m.message); redraw();
}
function applyCandle(c) {
  const last = bars[bars.length - 1];
  if (last && c.time < last.time) return;
  if (last && last.time === c.time) bars[bars.length - 1] = c; else bars.push(c);
  series.update(c); readout(c);
}
function onError(m) {
  awaiting = false;
  showBanner(m.message, true); setStatus('err', 'Error');
  if (m.code === 'dhan_credentials') openDhan();
}

/* -------------------------------------------------------------- controls */
function buildSelectors() {
  const p = config.providers.find((x) => x.id === S.provider);
  $('#provider').innerHTML = config.providers.map((x) => `<option value="${x.id}">${esc(x.label)}</option>`).join('');
  $('#provider').value = p.id;
  $('#symbolList').innerHTML = p.symbols.map((s) => `<option value="${s}">`).join('');
  $('#symbol').value = S.symbol;
  $('#tfs').innerHTML = p.timeframes.map((t) => `<button data-tf="${t}" class="${t === S.timeframe ? 'on' : ''}">${t}</button>`).join('');
  $('#marketNote').textContent = p.note || '';
  const dh = $('#dhanBtn'); dh.classList.toggle('hidden', p.id !== 'dhan'); dh.textContent = p.configured ? 'Reconnect Dhan' : 'Connect Dhan';
}
function useProvider(id) {
  const p = config.providers.find((x) => x.id === id); if (!p) return;
  S.provider = id;
  if (!p.timeframes.includes(S.timeframe)) S.timeframe = p.timeframes.includes('15m') ? '15m' : p.timeframes[0];
  save(); buildSelectors(); subscribe();
}
$('#provider').addEventListener('change', (e) => {
  const p = config.providers.find((x) => x.id === e.target.value);
  S.symbol = p.id === 'dhan' && p.symbols.includes('RELIANCE') ? 'RELIANCE' : p.symbols[0]; useProvider(p.id);
});
$('#symbol').addEventListener('change', (e) => { S.symbol = e.target.value.trim().toUpperCase(); e.target.value = S.symbol; save(); subscribe(); });
$('#tfs').addEventListener('click', (e) => {
  const b = e.target.closest('button[data-tf]'); if (!b) return;
  S.timeframe = b.dataset.tf; save(); buildSelectors(); subscribe();
});

function bindDisplay() {
  const map = [['#optBull', 'showBull'], ['#optBear', 'showBear'], ['#optLabels', 'labels'], ['#optMit', 'mitigated']];
  for (const [sel, k] of map) { const el = $(sel); el.checked = !!S[k]; el.addEventListener('change', () => { S[k] = el.checked; save(); redraw(); }); }
  for (const [sel, k] of [['#colBull', 'bullColor'], ['#colBear', 'bearColor']]) {
    const el = $(sel); el.value = S[k]; el.addEventListener('input', () => { S[k] = el.value; save(); redraw(); });
  }
  const op = $('#optOpacity'), ov = $('#opVal'); op.value = S.opacity; ov.textContent = S.opacity + '%';
  op.addEventListener('input', () => { S.opacity = +op.value; ov.textContent = S.opacity + '%'; save(); redraw(); });
  const mx = $('#optMax'); mx.value = S.maxOB;
  mx.addEventListener('change', () => { S.maxOB = Math.min(200, Math.max(1, parseInt(mx.value, 10) || 10)); mx.value = S.maxOB; save(); redraw(); });
}
function syncEngineInputs(e) {
  if (!e) return;
  $('#egMax').value = e.max_zones; $('#egThr').value = e.threshold;
}
$('#egApply').addEventListener('click', () => {
  const lim = config.engine_limits, v = { ...S.engine, max_zones: +$('#egMax').value, threshold: +$('#egThr').value };
  for (const k of ['max_zones', 'threshold']) if (!(v[k] >= lim[k][0] && v[k] <= lim[k][1])) { showBanner(`${k} must be between ${lim[k][0]} and ${lim[k][1]}`, true); return; }
  S.engine = v; save(); subscribe();
});

/* chart buttons */
const logical = () => chart.timeScale().getVisibleLogicalRange();
function zoom(f) { const r = logical(); if (!r) return; const span = (r.to - r.from) / f; chart.timeScale().setVisibleLogicalRange({ from: r.to - span, to: r.to }); }
$('#zIn').onclick = () => zoom(1.35); $('#zOut').onclick = () => zoom(1 / 1.35);
$('#zFit').onclick = () => chart.timeScale().fitContent();
$('#zLive').onclick = () => chart.timeScale().scrollToRealTime();
$('#panelBtn').onclick = () => $('#panel').classList.toggle('open');

/* ------------------------------------------------------------ Dhan dialog */
const dlg = $('#dhanDlg');
function openDhan() { $('#dhanErr').classList.add('hidden'); if (!dlg.open) dlg.showModal(); }
$('#dhanBtn').onclick = openDhan;
dlg.addEventListener('close', () => {            // cancelled without connecting: go back to what the chart shows
  const p = config && config.providers.find((x) => x.id === S.provider);
  if (p && p.id === 'dhan' && !p.configured && lastGood) { Object.assign(S, lastGood); save(); buildSelectors(); }
});
$('#dhanForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  if (e.submitter && e.submitter.value === 'cancel') { dlg.close(); return; }
  const btn = $('#dhanGo'), err = $('#dhanErr'); btn.disabled = true; btn.textContent = 'Connecting…'; err.classList.add('hidden');
  try {
    const r = await fetch('/api/dhan/credentials', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ client_id: $('#dhanId').value, access_token: $('#dhanTok').value }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || 'Connection failed');
    $('#dhanTok').value = ''; dlg.close(); await loadConfig(); buildSelectors(); subscribe();
  } catch (ex) { err.textContent = ex.message; err.classList.remove('hidden'); }
  finally { btn.disabled = false; btn.textContent = 'Connect'; }
});

/* ------------------------------------------------------------------ boot */
async function loadConfig() { config = await (await fetch('/api/config')).json(); }
(async function boot() {
  bindDisplay();
  try { await loadConfig(); } catch { showBanner('Cannot reach the server. Is `python run.py` running?', true); return; }
  if (!S.engine) { const d = config.engine_defaults; S.engine = { left: d.left, right: d.right, max_zones: d.max_zones, threshold: d.threshold }; }
  if (!config.providers.some((p) => p.id === S.provider)) { S.provider = config.providers[0].id; S.symbol = config.providers[0].symbols[0]; }
  const p = config.providers.find((x) => x.id === S.provider);
  if (!p.timeframes.includes(S.timeframe)) S.timeframe = p.timeframes[0];
  if (p.id === 'dhan' && !p.symbols.includes(S.symbol)) S.symbol = p.symbols[0];
  syncEngineInputs(S.engine); buildSelectors(); connect();
  setInterval(renderLatest, 30000);
})();
})();
