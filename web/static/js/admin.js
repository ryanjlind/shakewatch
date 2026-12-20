const SECTIONS = ['errors', 'mismatches', 'uncertainty', 'other'];
const STATUS_LABEL = { pass: 'Pass', warn: 'Warning', fail: 'Fail', info: 'Info' };
const fmt = new Intl.NumberFormat();
const windowSel = document.getElementById('window');
const tooltip = document.getElementById('tooltip');
const tally = { pass: 0, warn: 0, fail: 0, info: 0 };
let loadToken = 0;

// DOM helper: children that are strings become text nodes, so API values never reach innerHTML.
function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
        if (k === 'class') el.className = v; else el.setAttribute(k, v);
    }
    for (const c of children.flat()) {
        if (c != null) el.append(c instanceof Node ? c : String(c));
    }
    return el;
}

const SVG_NS = 'http://www.w3.org/2000/svg';
function s(tag, attrs = {}, text) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    if (text != null) el.textContent = text;
    return el;
}

function cellText(v) {
    if (v == null) return '\u2014';
    if (typeof v === 'number') return Number.isInteger(v) ? fmt.format(v) : String(v);
    return String(v);
}

function table(columns, rows) {
    return h('div', { class: 'scroll' }, h('table', {},
        h('thead', {}, h('tr', {}, columns.map(c => h('th', {}, c)))),
        h('tbody', {}, rows.map(r => h('tr', {}, r.map(v => h('td', { class: typeof v === 'number' ? 'n' : '' }, cellText(v))))))));
}

function status(check) {
    return check.count > 0 ? check.severity : 'pass';
}

function renderCheck(check) {
    const st = status(check);
    tally[st] += 1;
    const pct = check.total ? `${(100 * check.count / check.total).toFixed(check.count && check.count < check.total / 1000 ? 3 : 1)}%` : '';
    const body = h('div', { class: 'body' }, h('p', {}, check.detail));
    if (check.total) body.append(h('p', {}, `${fmt.format(check.count)} of ${fmt.format(check.total)} rows.`));
    if (check.breakdown?.length) body.append(table(check.breakdown_cols, check.breakdown));
    if (check.samples?.rows.length) {
        body.append(h('h3', {}, 'Sample rows ', h('span', { class: 'sub' }, `(up to ${check.samples.rows.length})`)));
        body.append(table(check.samples.columns, check.samples.rows));
    }
    return h('details', { class: 'check', id: `check-${check.id}` },
        h('summary', {},
            h('span', { class: `badge ${st}` }, STATUS_LABEL[st]),
            h('span', {}, check.title),
            h('span', { class: 'num' }, fmt.format(check.count)),
            h('span', { class: 'num pct' }, pct)),
        body);
}

function renderTally() {
    const el = document.getElementById('tally');
    el.replaceChildren(...['fail', 'warn', 'info', 'pass'].map(k =>
        h('span', { class: `badge ${k}` }, `${tally[k]} ${STATUS_LABEL[k]}`)));
}

// ---- tooltip

function showTip(evt, value, label) {
    tooltip.replaceChildren(h('strong', {}, value), h('span', {}, label));
    tooltip.classList.remove('hidden');
    const r = evt.target.getBoundingClientRect?.();
    const x = evt.clientX ?? (r.left + r.width / 2);
    const y = evt.clientY ?? r.top;
    tooltip.style.left = `${Math.min(x + 12, window.innerWidth - tooltip.offsetWidth - 8)}px`;
    tooltip.style.top = `${y - tooltip.offsetHeight - 10}px`;
}
const hideTip = () => tooltip.classList.add('hidden');

function hoverable(el, value, label) {
    el.setAttribute('tabindex', '0');
    el.addEventListener('pointermove', e => showTip(e, value, label));
    el.addEventListener('focus', e => showTip(e, value, label));
    el.addEventListener('pointerleave', hideTip);
    el.addEventListener('blur', hideTip);
    return el;
}

// ---- charts

let W = 520, H = 180; const M = { l: 48, r: 8, t: 8, b: 34 };

function niceMax(v) {
    if (v <= 0) return 1;
    const p = 10 ** Math.floor(Math.log10(v));
    return [1, 2, 2.5, 5, 10].map(m => m * p).find(m => m >= v);
}

function axisY(svg, max) {
    const ih = H - M.t - M.b;
    for (let i = 0; i <= 4; i += 1) {
        const v = max * i / 4, y = M.t + ih - ih * i / 4;
        svg.append(s('line', { class: 'grid', x1: M.l, x2: W - M.r, y1: y, y2: y }));
        svg.append(s('text', { x: M.l - 6, y: y + 4, 'text-anchor': 'end' }, fmt.format(v)));
    }
}

function barChart(bars, { labelEvery = 1, baseline = null, width = 520, height = 180 } = {}) {
    W = width; H = height;
    // bars: [{label, value, tip, anomaly}]
    const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, width: '100%', role: 'img' });
    const max = niceMax(Math.max(...bars.map(b => b.value), ...(baseline ?? []).filter(v => v != null)));
    axisY(svg, max);
    const iw = W - M.l - M.r, ih = H - M.t - M.b, step = iw / bars.length;
    const gap = bars.length > 60 ? 0.5 : 2;
    const bw = Math.max(1, step - gap);
    const y = v => M.t + ih - ih * v / max;
    bars.forEach((b, i) => {
        const x = M.l + i * step + gap / 2;
        const top = y(b.value), height = Math.max(0, M.t + ih - top);
        const r = Math.min(4, bw / 2, height);
        // Rounded data-end, square at the baseline.
        const d = `M${x},${M.t + ih} V${top + r} Q${x},${top} ${x + r},${top} H${x + bw - r} Q${x + bw},${top} ${x + bw},${top + r} V${M.t + ih} Z`;
        svg.append(hoverable(s('path', { d, class: `bar${b.anomaly ? ' anomaly' : ''}` }), b.tipValue ?? fmt.format(b.value), b.tip));
        if (i % labelEvery === 0) {
            svg.append(s('text', { x: x + bw / 2, y: H - M.b + 14, 'text-anchor': 'middle' }, b.label));
        }
    });
    if (baseline) {
        const pts = baseline.map((v, i) => v == null ? null : `${M.l + i * step + step / 2},${y(v)}`).filter(Boolean);
        svg.append(s('polyline', { class: 'baseline', points: pts.join(' ') }));
    }
    return svg;
}

function fmtEdge(v) {
    return v >= 10 ? String(Math.round(v)) : String(+v.toPrecision(2));
}

function renderHistograms(el, histograms) {
    el.replaceChildren(h('h3', {}, 'Uncertainty distributions'), h('div', { class: 'charts' },
        Object.values(histograms).map(hist => {
            const bars = hist.bins.map(([lo, hi, n]) => {
                const range = hi == null ? `> ${fmtEdge(lo - 0.05)}` : (lo === hi ? `= ${lo}` : `${fmtEdge(lo)}\u2013${fmtEdge(hi)}`);
                return { label: hi == null ? `>${fmtEdge(lo - 0.05)}` : fmtEdge(lo), value: n, tip: `${hist.label} ${range}` };
            });
            const every = Math.ceil(bars.length / 8);
            return h('div', { class: 'chart' },
                h('h3', {}, hist.label, ' ', h('span', { class: 'sub' }, hist.log ? 'events per bin, log-spaced bins' : 'events per 0.05 bin')),
                bars.length ? barChart(bars, { labelEvery: every }) : h('div', { class: 'loading' }, 'No values'));
        })));
}

function renderBreakdowns(el, breakdowns) {
    el.replaceChildren(
        h('h3', {}, 'By network'), table(breakdowns.net.columns, breakdowns.net.rows),
        h('h3', {}, 'By magnitude type'), table(breakdowns.magType.columns, breakdowns.magType.rows));
}

function renderVolume(el, volume) {
    const rows = volume.rows;
    const bars = rows.map(([day, n, mean, sd, anomaly]) => ({
        label: day.slice(5), value: n, anomaly,
        tip: `${day}${mean == null ? '' : ` \u00b7 baseline ${mean} \u00b1 ${sd}`}${anomaly ? ' \u00b7 anomaly' : ''}`,
    }));
    el.replaceChildren(h('div', { class: 'chart' },
        h('h3', {}, 'Events per UTC day ', h('span', { class: 'sub' }, 'events_geojson')),
        barChart(bars, { labelEvery: Math.ceil(bars.length / 10), baseline: rows.map(r => r[2]), width: 1200, height: 220 }),
        h('div', { class: 'legend' },
            h('span', {}, h('span', { class: 'key', style: 'background: var(--series-1)' }), 'Within baseline'),
            h('span', {}, h('span', { class: 'key', style: 'background: var(--warning)' }), 'Anomaly'),
            h('span', {}, h('span', { class: 'key line' }), 'Trailing mean'))));
}

// Sequential blue: low Mc (complete to small magnitudes) light, high Mc dark.
const RAMP = ['#d6e8fc', '#a9cdf6', '#7ab0ef', '#4f92e6', '#2c74d2', '#1d5aab', '#123f7c'];

function renderMc(el, mc) {
    const months = [...new Set(mc.rows.map(r => r[1]))].sort();
    const nets = [...new Set(mc.rows.map(r => r[0]))].sort();
    const byKey = new Map(mc.rows.map(([net, month, v, n]) => [`${net}|${month}`, [v, n]]));
    const vals = mc.rows.map(r => r[2]);
    const lo = Math.min(...vals), hi = Math.max(...vals);
    const color = v => RAMP[Math.round((RAMP.length - 1) * (hi === lo ? 0 : (v - lo) / (hi - lo)))];
    const tbl = h('table', { class: 'mc' },
        h('thead', {}, h('tr', {}, h('th', {}, 'net'), months.map(m => h('th', {}, m)))),
        h('tbody', {}, nets.map(net => h('tr', {}, h('td', {}, net), months.map(m => {
            const cell = byKey.get(`${net}|${m}`);
            if (!cell) return h('td', { class: 'cell' });
            const [v, n] = cell;
            const idx = RAMP.indexOf(color(v));
            const td = h('td', { class: 'cell', style: `background:${color(v)};color:${idx >= 4 ? '#fff' : '#111'}` }, v.toFixed(1));
            return hoverable(td, `Mc ${v.toFixed(1)}`, `${net} ${m} \u00b7 ${fmt.format(n)} earthquakes`);
        })))));
    el.replaceChildren(
        h('h3', {}, 'Magnitude of completeness by network and month ',
            h('span', { class: 'sub' }, `maximum curvature, earthquakes only, cells with \u2265 ${mc.min_events} events; darker = less complete`)),
        mc.rows.length ? h('div', { class: 'scroll' }, tbl) : h('div', { class: 'loading' }, 'Not enough events in this window'));
}

// ---- load

async function loadSection(name, token) {
    const section = document.getElementById(name);
    const checksEl = section.querySelector('.checks');
    checksEl.replaceChildren(h('div', { class: 'loading' }, 'Running checks\u2026'));
    try {
        const resp = await fetch(`/api/admin/${name}?window=${encodeURIComponent(windowSel.value)}`);
        if (!resp.ok) throw new Error(`${resp.status} ${resp.statusText}`);
        const data = await resp.json();
        if (token !== loadToken) return;
        checksEl.replaceChildren(...data.checks.map(renderCheck));
        if (data.histograms) renderHistograms(section.querySelector('.histograms'), data.histograms);
        if (data.breakdowns) renderBreakdowns(section.querySelector('.breakdowns'), data.breakdowns);
        if (data.volume) renderVolume(section.querySelector('.volume'), data.volume);
        if (data.mc) renderMc(section.querySelector('.mc'), data.mc);
        renderTally();
    } catch (err) {
        if (token === loadToken) checksEl.replaceChildren(h('div', { class: 'err' }, `Failed: ${err.message}`));
    }
}

function load() {
    loadToken += 1;
    Object.keys(tally).forEach(k => { tally[k] = 0; });
    renderTally();
    for (const sel of ['.histograms', '.breakdowns', '.volume', '.mc']) {
        document.querySelectorAll(sel).forEach(el => el.replaceChildren());
    }
    SECTIONS.forEach(name => loadSection(name, loadToken));
}

windowSel.addEventListener('change', load);
load();
