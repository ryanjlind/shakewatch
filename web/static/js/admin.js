// /admin: every check is a trace on a recorder drum. Deflection = rows flagged in that time bucket,
// drawn as alternating up/down strokes so a burst of bad data reads like a quake on the paper.

// API sections (one request each); the drum is grouped by ACTIONS instead.
const SECTIONS = ['errors', 'mismatches', 'uncertainty', 'other'];
const ACTIONS = [
    { key: 'investigate', label: 'Investigate', prefix: 'INV', note: 'flagged rows are probably wrong data: open a strip for the rows' },
    { key: 'pipeline', label: 'Fix pipeline', prefix: 'PIPE', note: 'the loader is behind or the two tables have diverged' },
    { key: 'tune', label: 'Tune thresholds', prefix: 'TUNE', note: 'counts depend on the threshold shown under each title' },
    { key: 'review', label: 'Review and accept', prefix: 'REV', note: 'properties of the USGS data, nothing to fix' },
];
// Fixed strip order inside each group, so strips don't reshuffle as sections arrive.
const ORDER = ['missing_csv', 'missing_geojson', 'range_csv', 'range_geojson', 'unparseable_csv', 'future_csv', 'future_geojson',
    'updated_before_csv', 'updated_before_geojson', 'only_csv', 'only_geojson', 'field_diff',
    'freshness', 'revision_skew', 'reconcile',
    'poor_geometry', 'stale_automatic', 'volume',
    'new_enum_values', 'fixed_depth', 'no_error'];
const STAMP = { pass: 'OK', warn: 'WARN', fail: 'FAIL', info: 'INFO' };
const STEP_MS = { hour: 3600e3, day: 86400e3, week: 7 * 86400e3 };
const STEP_UNIT = { hour: 'per hour', day: 'per day', week: 'per week' };
const fmt = new Intl.NumberFormat();
const $ = id => document.getElementById(id);

const state = { window: '30d', token: 0, data: {}, failed: new Set(), axis: null, open: null };

// ---------------------------------------------------------------- DOM helpers (API text only ever via textContent)

function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
        if (k === 'class') el.className = v; else el.setAttribute(k, v);
    }
    for (const c of children.flat()) if (c != null) el.append(c instanceof Node ? c : String(c));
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
    return h('table', {},
        h('thead', {}, h('tr', {}, columns.map(c => h('th', { title: c }, c)))),
        h('tbody', {}, rows.map(r => h('tr', {}, r.map(v => h('td', { class: typeof v === 'number' ? 'n' : '', title: cellText(v) }, cellText(v)))))));
}

// Wide samples read better as records: one column per event, one row per field.
function sampleTable({ columns, rows }) {
    if (columns.length <= 6) return table(columns, rows);
    const shown = rows.slice(0, 4);
    return table(['field', ...shown.map(r => cellText(r[0]))], columns.slice(1).map((c, j) => [c, ...shown.map(r => r[j + 1])]));
}

// ---------------------------------------------------------------- tooltip

const tip = $('tip');
function showTip(x, y, value, label) {
    tip.replaceChildren(h('strong', {}, value), h('span', {}, label));
    tip.classList.remove('hidden');
    const w = tip.offsetWidth, ht = tip.offsetHeight;
    tip.style.left = `${Math.max(4, Math.min(x + 14, window.innerWidth - w - 8))}px`;
    tip.style.top = `${y - ht - 12 < 4 ? y + 16 : y - ht - 12}px`;
}
const hideTip = () => tip.classList.add('hidden');

function hoverable(el, value, label) {
    el.setAttribute('tabindex', '0');
    el.addEventListener('pointermove', e => showTip(e.clientX, e.clientY, value, label));
    el.addEventListener('focus', () => { const r = el.getBoundingClientRect(); showTip(r.left + r.width / 2, r.top, value, label); });
    el.addEventListener('pointerleave', hideTip);
    el.addEventListener('blur', hideTip);
    return el;
}

// ---------------------------------------------------------------- time

function bucketTime(start, step, i) {
    return new Date(Date.parse(start) + i * STEP_MS[step]);
}

function fmtBucket(d, step) {
    const iso = d.toISOString();
    if (step === 'hour') return `${iso.slice(5, 10)} ${iso.slice(11, 13)}:00Z`;
    if (step === 'day') return iso.slice(0, 10);
    return `wk of ${iso.slice(0, 10)}`;
}

function fmtTick(d, step) {
    const iso = d.toISOString();
    if (step === 'hour') return `${iso.slice(5, 10)} ${iso.slice(11, 13)}h`;
    if (step === 'day') return iso.slice(5, 10);
    return iso.slice(0, 7);
}

function renderAxis(trace) {
    if (trace) state.axis = trace;
    for (const axis of [$('axis'), $('attnAxis')]) {
        axis.replaceChildren();
        if (!trace) continue;
        const n = trace.counts.length;
        for (let k = 0; k <= 6; k += 1) {
            const i = Math.min(n - 1, Math.round(k * n / 6));
            axis.append(h('span', { style: `left:${(100 * k) / 6}%` }, fmtTick(bucketTime(trace.start, trace.step, i), trace.step)));
        }
        axis.append(h('span', { class: 'unit' }, `UTC \u00b7 ${STEP_UNIT[trace.step]}`));
    }
}

// ---------------------------------------------------------------- strips

function status(c) {
    return c.count > 0 ? c.severity : 'pass';
}

function code(prefix, id) {
    return `${prefix}.${id.toUpperCase().replace(/_/g, '.')}`;
}

function traceSvg(trace) {
    const counts = trace.counts, n = counts.length;
    const max = Math.max(1, ...counts);
    const pts = [];
    counts.forEach((c, i) => {
        if (!c) { pts.push(`${i + 0.5},50`); return; }
        // sqrt keeps one stray row visible next to a burst of thousands; min deflection so 1 is never invisible
        const a = 8 + 40 * Math.sqrt(c / max);
        pts.push(`${i + 0.25},${50 - a}`, `${i + 0.75},${50 + a}`);
    });
    const svg = s('svg', { class: 'trace', viewBox: `0 0 ${n} 100`, preserveAspectRatio: 'none', 'aria-hidden': 'true' });
    svg.append(s('line', { class: 'mid', x1: 0, x2: n, y1: 50, y2: 50 }));
    svg.append(s('polyline', { class: 'ink', points: pts.join(' ') }));
    return svg;
}

function noteFor(check) {
    const b = check.breakdown || [];
    if (check.id === 'freshness') {
        return b.map(([t, maxU, age, pending]) => h('span', {}, `${t} `, h('b', {}, `${age ?? '\u2014'} h`), ' old \u00b7 ',
            h('b', {}, pending == null ? '?' : fmt.format(pending)), ' pending'));
    }
    if (check.id === 'reconcile') {
        return [...b.map(([t, n]) => h('span', {}, `${t} `, h('b', {}, fmt.format(n)))),
            h('span', {}, 'USGS ', h('b', {}, b[0]?.[2] == null ? 'unreachable' : fmt.format(b[0][2])))];
    }
    if (check.id === 'volume') {
        const days = check.samples?.rows.map(r => r[0].slice(5)) ?? [];
        return [h('span', {}, days.length ? `anomalous days: ${days.slice(-8).join('  ')}` : 'no anomalous days'),
            h('span', {}, '\u2192 chart at right')];
    }
    return [h('span', {}, check.detail)];
}

// The next step for a flagged check, shown under its title in the attention view.
const TODO = {
    missing: 'Open the rows: does USGS send them without these fields, or does the loader drop them?',
    range: 'Open the rows and compare with the USGS event page; adjust the range if the value is real.',
    unparseable: 'Open the rows: a USGS format change or a CSV quoting problem in the loader.',
    future: 'Open the rows: a bad origin time at USGS or a time zone bug in parsing.',
    updated_before: 'Open the rows: clock or parsing problem on time or updated.',
    only_csv: 'Re-run the GeoJSON load for these days, then check whether USGS returns the ids.',
    only_geojson: 'Re-run the CSV load for these days, then check whether USGS returns the ids.',
    field_diff: 'Open the rows: if updated also differs it is revision skew; otherwise the formats disagree.',
    freshness: 'The daily load is behind USGS: check the last run above.',
    revision_skew: 'One table loaded a newer revision: re-run the daily load for the stale table.',
    reconcile: 'Row count differs from USGS: positive = deleted at USGS, negative = not loaded.',
};
const todo = c => TODO[c.id] ?? TODO[c.id.replace(/_(csv|geojson)$/, '')];

function strip(check, { withTodo = false } = {}) {
    const action = ACTIONS.find(a => a.key === check.action);
    const st = status(check);
    const pct = check.total ? `${(100 * check.count / check.total).toFixed(check.count && check.count * 1000 < check.total ? 3 : 1)}%` : '';
    const plot = h('div', { class: 'plot' });
    if (check.trace?.counts.length) plot.append(traceSvg(check.trace));
    else plot.append(h('div', { class: 'note' }, noteFor(check)));
    const el = h('div', { class: `strip ${st}`, tabindex: '0', role: 'button', 'data-id': check.id,
            'aria-label': `${check.title}: ${STAMP[st]}, ${check.count} flagged` },
        h('div', { class: 'label' },
            h('span', { class: check.threshold ? 'code threshold' : 'code', title: check.threshold ?? '' },
                check.threshold ?? code(action.prefix, check.id)),
            h('span', { class: 'title', title: check.title }, check.title),
            withTodo && todo(check) ? h('span', { class: 'todo', title: todo(check) }, todo(check)) : null),
        plot,
        h('div', { class: 'tail' },
            h('span', { class: 'count' }, fmt.format(check.count), pct ? h('small', {}, pct) : null),
            h('span', { class: `stamp ${st}` }, STAMP[st])));
    el.check = check;
    el.action = action;
    el.addEventListener('click', () => openCheck(el));
    el.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openCheck(el); } });
    return el;
}

function renderGroups() {
    $('strips').replaceChildren(...ACTIONS.map(a => h('div', { style: 'display:contents', id: `g-${a.key}` },
        h('div', { class: 'group' }, a.label, h('span', { class: 'open' }), h('small', {}, a.note)),
        h('div', { class: 'loading' }, 'recording\u2026'))), h('div', { id: 'loadErrors', style: 'display:contents' }));
}

function renderGroupCounts() {
    const done = SECTIONS.every(k => state.data[k] || state.failed?.has(k));
    for (const a of ACTIONS) {
        const g = $(`g-${a.key}`);
        const els = [...g.querySelectorAll('.strip')];
        const open = els.filter(el => el.check.count > 0).length;
        g.querySelector('.open').textContent = els.length ? `${open} of ${els.length} flagged` : '';
        g.querySelector('.open').className = `open ${open && a.key !== 'tune' && a.key !== 'review' ? 'hot' : ''}`;
        if (done) g.querySelector('.loading')?.remove();
    }
}

function renderSection(data) {
    for (const c of data.checks) {
        const g = $(`g-${c.action}`);
        const el = strip(c);
        const after = [...g.querySelectorAll('.strip')].find(x => ORDER.indexOf(x.check.id) > ORDER.indexOf(c.id));
        if (after) g.insertBefore(el, after); else g.insertBefore(el, g.querySelector('.loading'));
    }
    renderGroupCounts();
    renderFocus();
    const t = data.checks.find(c => c.trace)?.trace;
    if (t && (!state.axis || state.axis.start !== t.start || state.axis.counts.length !== t.counts.length)) renderAxis(t);
}

// ---------------------------------------------------------------- attention view

const RANK = { investigate: 0, pipeline: 1 };

function renderFocus() {
    const all = SECTIONS.flatMap(k => state.data[k]?.checks ?? []);
    const done = SECTIONS.every(k => state.data[k] || state.failed.has(k));
    const act = all.filter(c => c.action in RANK && c.count > 0)
        .sort((a, b) => RANK[a.action] - RANK[b.action] || b.count - a.count);
    const list = $('attnStrips');
    const items = [];
    let last = null;
    for (const c of act) {
        if (c.action !== last) {
            const a = ACTIONS.find(x => x.key === c.action);
            items.push(h('div', { class: 'group' }, a.label, h('small', {}, a.note)));
            last = c.action;
        }
        items.push(strip(c, { withTodo: true }));
    }
    if (!act.length) items.push(h('div', { class: done ? 'clear' : 'loading' }, done ? 'Nothing needs action in this window.' : 'recording\u2026'));
    else if (!done) items.push(h('div', { class: 'loading' }, 'still recording\u2026'));
    list.replaceChildren(...items);

    const passing = all.filter(c => c.action in RANK && c.count === 0).length;
    const info = all.filter(c => !(c.action in RANK)).length;
    const toDeck = h('button', { type: 'button', class: 'linkbtn' }, 'All checks \u2192');
    toDeck.addEventListener('click', () => setView('deck'));
    $('rest').replaceChildren(
        h('span', { class: 'stamp pass' }, 'OK'), h('span', {}, `${passing} checks passing`),
        h('span', { class: 'sep' }, '\u00b7'),
        h('span', {}, `${info} threshold and review checks, uncertainty and completeness`),
        toDeck,
        ...[...state.failed].map(k => h('span', { class: 'err' }, `${k} checks failed to run`)));
}

function setView(v) {
    $('view').querySelectorAll('button').forEach(b => b.setAttribute('aria-checked', String(b.dataset.v === v)));
    $('focus').classList.toggle('hidden', v !== 'focus');
    $('deck').classList.toggle('hidden', v !== 'deck');
    closeSheet();
    if (v === 'deck') renderSide();
}
$('view').addEventListener('click', e => { const b = e.target.closest('button[data-v]'); if (b) setView(b.dataset.v); });
$('view').querySelectorAll('button').forEach(b => b.setAttribute('role', 'radio'));

// ---------------------------------------------------------------- daily run

function ago(ms) {
    const h_ = ms / 3600e3;
    return h_ < 1 ? `${Math.round(ms / 60e3)} min ago` : h_ < 48 ? `${Math.round(h_)} h ago` : `${Math.round(h_ / 24)} days ago`;
}

const localFmt = new Intl.DateTimeFormat(undefined, { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });

function renderRun(data) {
    const el = $('run');
    const runs = data.runs ?? [];
    if (!runs.length) { el.replaceChildren(h('div', { class: 'loading' }, 'No daily runs recorded.')); return; }
    const last = runs[0];
    const ok = last.conclusion === 'success';
    const st = last.conclusion == null ? 'info' : ok ? 'pass' : 'fail';
    const when = new Date(last.started);
    const rows = last.rows ? Object.entries(last.rows).map(([t, n]) => h('span', {}, `${t} `, h('b', {}, n == null ? '\u2014' : fmt.format(n)), ' rows')) : [];
    const link = last.url ? h('a', { href: last.url, target: '_blank', rel: 'noopener' }, 'run log \u2197') : null;

    // history: one tick per run, oldest left; failed runs drawn as red crosses
    const hist = runs.slice(0, 30).reverse();
    const W = 300, H = 40, step = W / Math.max(hist.length, 1);
    const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, class: 'runhist', role: 'img', 'aria-label': 'Recent daily runs' });
    svg.append(s('line', { class: 'axisline', x1: 0, x2: W, y1: H - 6, y2: H - 6 }));
    hist.forEach((r, i) => {
        const x = i * step + step / 2;
        const g = s('g', { class: `tick ${r.conclusion === 'success' ? 'ok' : r.conclusion == null ? 'running' : 'bad'}` });
        if (r.conclusion === 'success') g.append(s('line', { x1: x, x2: x, y1: H - 6, y2: 8 }));
        else if (r.conclusion == null) g.append(s('circle', { cx: x, cy: H - 16, r: 3 }));
        else { g.append(s('line', { x1: x - 4, x2: x + 4, y1: H - 20, y2: H - 12 })); g.append(s('line', { x1: x + 4, x2: x - 4, y1: H - 20, y2: H - 12 })); }
        g.append(s('rect', { class: 'hit', x: x - step / 2, y: 0, width: step, height: H }));
        svg.append(hoverable(g, r.conclusion ?? 'in progress', `${localFmt.format(new Date(r.started))}${r.error ? ` \u00b7 ${r.error}` : ''}`));
    });
    const fails = runs.filter(r => r.conclusion && r.conclusion !== 'success').length;

    el.replaceChildren(
        h('div', { class: 'run-main' },
            h('h2', {}, 'Last daily run'),
            h('div', { class: 'run-line' },
                h('span', { class: 'run-when' }, localFmt.format(when)),
                h('span', { class: 'run-ago' }, ago(Date.now() - when)),
                h('span', { class: `stamp big ${st}` }, ok ? 'SUCCEEDED' : last.conclusion == null ? 'RUNNING' : last.conclusion.toUpperCase())),
            last.error ? h('div', { class: 'run-error' }, last.error) : null,
            h('div', { class: 'run-rows' }, rows, link)),
        h('div', { class: 'run-hist' },
            h('h2', {}, `Last ${hist.length} runs `, h('small', {}, fails ? `${fails} failed` : 'all succeeded')),
            svg,
            data.source ? h('div', { class: 'run-src' }, `source: ${data.source}`) : null));
}

async function loadRuns(token) {
    try {
        const resp = await fetch('/api/admin/runs');
        if (!resp.ok) throw new Error(resp.status === 404 ? 'run status source not wired up yet' : `${resp.status} ${resp.statusText}`);
        const data = await resp.json();
        if (token === state.token) renderRun(data);
    } catch (err) {
        if (token === state.token) $('run').replaceChildren(h('div', { class: 'err' }, `Daily run status unavailable: ${err.message}`));
    }
}

function renderTally() {
    const t = { fail: 0, warn: 0, info: 0, pass: 0 };
    document.querySelectorAll('#strips .strip').forEach(el => { t[status(el.check)] += 1; });
    $('tally').replaceChildren(...Object.entries(t).map(([k, n]) => h('span', { class: k }, `${n} ${STAMP[k]}`)));
}

// crosshair across a drum, snapped to the bucket under the pointer
for (const drum of [$('drum'), $('attn')]) {
const cursor = drum.querySelector('.cursor');
drum.addEventListener('pointermove', e => {
    const plot = e.target.closest?.('.strip')?.querySelector('.plot') ?? drum.querySelector('.strip .plot');
    const trace = e.target.closest?.('.strip')?.check?.trace;
    if (!plot || !state.axis) return;
    const r = plot.getBoundingClientRect();
    if (e.clientX < r.left || e.clientX > r.right) { cursor.classList.add('hidden'); hideTip(); return; }
    const n = state.axis.counts.length;
    const i = Math.min(n - 1, Math.floor(((e.clientX - r.left) / r.width) * n));
    const dr = drum.getBoundingClientRect();
    cursor.style.left = `${r.left - dr.left + ((i + 0.5) / n) * r.width}px`;
    cursor.classList.remove('hidden');
    const when = fmtBucket(bucketTime(state.axis.start, state.axis.step, i), state.axis.step);
    if (trace?.counts.length) showTip(e.clientX, e.clientY, `${fmt.format(trace.counts[i])} flagged`, `${when} \u00b7 ${e.target.closest('.strip').check.title}`);
    else showTip(e.clientX, e.clientY, when, '');
});
drum.addEventListener('pointerleave', () => { cursor.classList.add('hidden'); hideTip(); });
}

// ---------------------------------------------------------------- log sheet

const sheet = $('sheet');

function fitRows(container) {
    // Drop sample rows that would overflow, so the page never scrolls; say how many were left out.
    const tbody = container.querySelector('tbody');
    if (!tbody) return;
    let dropped = 0;
    while (tbody.rows.length > 1 && container.scrollHeight > container.clientHeight) {
        tbody.deleteRow(-1);
        dropped += 1;
    }
    if (dropped) container.append(h('div', { class: 'more' }, `+${dropped} more not shown`));
}

function openSheet(title, ...content) {
    $('sheetTitle').textContent = title;
    const body = $('sheetBody');
    body.replaceChildren(...content);
    sheet.classList.remove('hidden');
    body.querySelectorAll('.samples').forEach(fitRows);
}

function closeSheet() {
    sheet.classList.add('hidden');
    document.querySelectorAll('.strip.open').forEach(el => el.classList.remove('open'));
    state.open = null;
}

function openCheck(el) {
    const c = el.check;
    document.querySelectorAll('.strip.open').forEach(x => x.classList.remove('open'));
    el.classList.add('open');
    state.open = c.id;
    const parts = [
        h('div', { class: 'big' }, fmt.format(c.count), c.total ? h('small', {}, ` of ${fmt.format(c.total)} rows`) : null),
        h('p', {}, c.detail),
    ];
    if (c.trace?.counts.length) {
        const peak = c.trace.counts.reduce((best, v, i) => (v > best[0] ? [v, i] : best), [0, 0]);
        if (peak[0]) parts.push(h('p', {}, `Peak ${fmt.format(peak[0])} ${STEP_UNIT[c.trace.step]} at ${fmtBucket(bucketTime(c.trace.start, c.trace.step, peak[1]), c.trace.step)}.`));
    }
    if (c.breakdown?.length) parts.push(table(c.breakdown_cols, c.breakdown));
    if (c.samples?.rows.length) {
        parts.push(h('h2', {}, 'Sample rows'));
        parts.push(h('div', { class: 'samples' }, sampleTable(c.samples)));
    }
    if (c.threshold) parts.splice(2, 0, h('p', {}, `Threshold: ${c.threshold} (constants in web/quality.py).`));
    openSheet(`${code(el.action.prefix, c.id)} \u00b7 ${c.title}`, ...parts);
}

$('sheetClose').addEventListener('click', closeSheet);
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeSheet(); });

document.querySelectorAll('[data-breakdown]').forEach(btn => btn.addEventListener('click', () => {
    const b = state.data.uncertainty?.breakdowns?.[btn.dataset.breakdown];
    if (!b) return;
    closeSheet();
    openSheet(`Uncertainty by ${btn.dataset.breakdown}`, h('p', {}, 'events_csv; error fields in km except magErr.'),
        h('div', { class: 'samples' }, table(b.columns, b.rows)));
}));

// ---------------------------------------------------------------- side charts (drawn in pixels, redrawn on resize)

function size(el) {
    const r = el.getBoundingClientRect();
    return [Math.max(10, r.width), Math.max(10, r.height)];
}

function niceMax(v) {
    if (v <= 0) return 1;
    const p = 10 ** Math.floor(Math.log10(v));
    return [1, 2, 2.5, 5, 10].map(m => m * p).find(m => m >= v);
}

function edge(v) {
    return v >= 10 ? String(Math.round(v)) : String(+v.toPrecision(2));
}

function drawHist(box, hist) {
    const [W, H] = size(box);
    const M = { l: 4, r: 4, t: 4, b: 14 };
    const svg = s('svg', { viewBox: `0 0 ${W} ${H}` });
    const bins = hist.bins;
    if (!bins.length) { box.replaceChildren(svg); return; }
    const max = Math.max(...bins.map(b => b[2]));
    const iw = W - M.l - M.r, ih = H - M.t - M.b, bw = iw / bins.length;
    const y = v => M.t + ih - (ih * v) / max;
    let d = `M${M.l},${M.t + ih}`;
    bins.forEach((b, i) => { d += ` V${y(b[2])} H${M.l + (i + 1) * bw}`; });
    d += ` V${M.t + ih} Z`;
    svg.append(s('path', { class: 'stair', d }));
    svg.append(s('line', { class: 'axisline', x1: M.l, x2: W - M.r, y1: M.t + ih, y2: M.t + ih }));
    bins.forEach(([lo, hi, n], i) => {
        const range = hi == null ? `> ${edge(lo - 0.05)}` : lo === hi ? `= ${lo}` : `${edge(lo)}\u2013${edge(hi)}`;
        svg.append(hoverable(s('rect', { class: 'hit', x: M.l + i * bw, y: M.t, width: bw, height: ih }), fmt.format(n), `${hist.label} ${range}`));
    });
    const first = bins[0], last = bins[bins.length - 1];
    svg.append(s('text', { x: M.l, y: H - 2 }, edge(first[0])));
    svg.append(s('text', { x: W - M.r, y: H - 2, 'text-anchor': 'end' }, last[1] == null ? `>${edge(last[0] - 0.05)}` : edge(last[1])));
    box.replaceChildren(svg);
}

function renderHists() {
    const hists = state.data.uncertainty?.histograms;
    const row = $('histRow');
    if (!hists) return;
    if (row.children.length !== Object.keys(hists).length) {
        row.replaceChildren(...Object.values(hists).map(hh => h('div', { class: 'hist' },
            h('span', { class: 'cap' }, hh.label, hh.log ? ' \u00b7 log bins' : ''), h('div', { class: 'plotbox' }))));
    }
    Object.values(hists).forEach((hh, i) => drawHist(row.children[i].querySelector('.plotbox'), hh));
}

function renderVolume() {
    const vol = state.data.other?.volume;
    const box = $('volume');
    if (!vol) return;
    const rows = vol.rows;
    const [W, H] = size(box);
    const M = { l: 40, r: 6, t: 6, b: 16 };
    const svg = s('svg', { viewBox: `0 0 ${W} ${H}` });
    const max = niceMax(Math.max(1, ...rows.map(r => Math.max(r[1], r[2] ?? 0))));
    const iw = W - M.l - M.r, ih = H - M.t - M.b, step = iw / rows.length;
    const x = i => M.l + i * step;
    const y = v => M.t + ih - (ih * v) / max;
    for (let k = 0; k <= 3; k += 1) {
        const v = (max * k) / 3;
        svg.append(s('line', { class: k ? 'gridline' : 'axisline', x1: M.l, x2: W - M.r, y1: y(v), y2: y(v) }));
        svg.append(s('text', { x: M.l - 4, y: y(v) + 3, 'text-anchor': 'end' }, fmt.format(Math.round(v))));
    }
    const d = rows.map((r, i) => `${i ? 'L' : 'M'}${x(i)},${y(r[1])} L${x(i + 1)},${y(r[1])}`).join(' ');
    svg.append(s('path', { class: 'series', d }));
    const mean = rows.map((r, i) => (r[2] == null ? null : `${x(i + 0.5)},${y(r[2])}`)).filter(Boolean);
    svg.append(s('polyline', { class: 'mean', points: mean.join(' ') }));
    rows.forEach((r, i) => {
        if (r[4]) svg.append(s('circle', { class: 'anom', cx: x(i + 0.5), cy: y(r[1]), r: 3.5 }));
    });
    const every = Math.ceil(rows.length / 6);
    rows.forEach((r, i) => {
        if (i % every === 0) svg.append(s('text', { x: x(i + 0.5), y: H - 3, 'text-anchor': 'middle' }, r[0].slice(5)));
        const label = `${r[0]}${r[2] == null ? '' : ` \u00b7 baseline ${r[2]} \u00b1 ${r[3]}`}${r[4] ? ' \u00b7 ANOMALY' : ''}`;
        svg.append(hoverable(s('rect', { class: 'hit', x: x(i), y: M.t, width: Math.max(1, step), height: ih }), `${fmt.format(r[1])} events`, label));
    });
    box.replaceChildren(svg);
}

function renderMc() {
    const mc = state.data.other?.mc;
    const box = $('mc');
    if (!mc) return;
    if (!mc.rows.length) { box.replaceChildren(h('div', { class: 'loading' }, `no network-month with \u2265 ${mc.min_events} earthquakes`)); return; }
    const months = [...new Set(mc.rows.map(r => r[1]))].sort();
    const nets = [...new Set(mc.rows.map(r => r[0]))].sort();
    const vals = mc.rows.map(r => r[2]);
    const lo = Math.min(...vals), hi = Math.max(...vals);
    const [W, H] = size(box);
    const M = { l: 28, r: 46, t: 2, b: 16 };
    const cw = (W - M.l - M.r) / months.length, ch = (H - M.t - M.b) / nets.length;
    const svg = s('svg', { viewBox: `0 0 ${W} ${H}` });
    const ink = v => 0.08 + 0.82 * (hi === lo ? 0.5 : (v - lo) / (hi - lo));
    nets.forEach((n, j) => svg.append(s('text', { x: M.l - 4, y: M.t + (j + 0.5) * ch + 3, 'text-anchor': 'end' }, n)));
    const gap = cw > 6 ? 1 : 0;
    mc.rows.forEach(([net, month, v, n]) => {
        const i = months.indexOf(month), j = nets.indexOf(net);
        svg.append(hoverable(s('rect', { class: 'cell', x: M.l + i * cw, y: M.t + j * ch, width: Math.max(0.5, cw - gap), height: Math.max(0.5, ch - 1),
            fill: '#1d1b18', 'fill-opacity': ink(v) }), `Mc ${v.toFixed(1)}`, `${net} \u00b7 ${month} \u00b7 ${fmt.format(n)} earthquakes`));
    });
    const every = Math.ceil(months.length / 6);
    months.forEach((m, i) => { if (i % every === 0) svg.append(s('text', { x: M.l + i * cw, y: H - 3 }, m)); });
    // legend: ink density scale
    const lx = W - M.r + 10, lh = H - M.t - M.b;
    for (let k = 0; k < 5; k += 1) {
        svg.append(s('rect', { x: lx, y: M.t + (lh * k) / 5, width: 10, height: lh / 5 - 1, fill: '#1d1b18', 'fill-opacity': ink(hi - ((hi - lo) * k) / 4) }));
    }
    svg.append(s('text', { x: lx + 14, y: M.t + 9 }, hi.toFixed(1)));
    svg.append(s('text', { x: lx + 14, y: M.t + lh }, lo.toFixed(1)));
    box.replaceChildren(svg);
}

function renderSide() {
    if ($('deck').classList.contains('hidden')) return;  // drawn in pixels: wait until it has a size
    renderHists();
    renderVolume();
    renderMc();
}

new ResizeObserver(() => renderSide()).observe($('side'));

// shared hatch pattern for histogram fills
{
    const defs = s('svg', { width: 0, height: 0, style: 'position:absolute', 'aria-hidden': 'true' });
    const p = s('pattern', { id: 'hatch', width: 4, height: 4, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' });
    p.append(s('line', { x1: 0, y1: 0, x2: 0, y2: 4, stroke: '#1d1b18', 'stroke-width': 1, 'stroke-opacity': 0.35 }));
    defs.append(p);
    document.body.append(defs);
}

// ---------------------------------------------------------------- load

async function loadSection(sec, token) {
    try {
        const resp = await fetch(`/api/admin/${sec}?window=${encodeURIComponent(state.window)}`);
        if (!resp.ok) throw new Error(`${resp.status} ${resp.statusText}`);
        const data = await resp.json();
        if (token !== state.token) return;
        state.data[sec] = data;
        renderSection(data);
        renderTally();
        if (sec === 'uncertainty' || sec === 'other') renderSide();
    } catch (err) {
        if (token !== state.token) return;
        state.failed.add(sec);
        $('loadErrors').append(h('div', { class: 'err' }, `${sec} checks failed: ${err.message}`));
        renderGroupCounts();
    }
}

function load() {
    state.token += 1;
    state.data = {};
    state.failed = new Set();
    state.axis = null;
    closeSheet();
    renderAxis(null);
    renderGroups();
    renderTally();
    $('histRow').replaceChildren();
    $('volume').replaceChildren();
    $('mc').replaceChildren();
    renderFocus();
    loadRuns(state.token);
    SECTIONS.forEach(sec => loadSection(sec, state.token));
}

$('window').addEventListener('click', e => {
    const btn = e.target.closest('button[data-w]');
    if (!btn || btn.dataset.w === state.window) return;
    $('window').querySelectorAll('button').forEach(b => b.setAttribute('aria-checked', String(b === btn)));
    state.window = btn.dataset.w;
    load();
});
$('window').querySelectorAll('button').forEach(b => { b.setAttribute('role', 'radio'); if (!b.hasAttribute('aria-checked')) b.setAttribute('aria-checked', 'false'); });

function tick() {
    $('clock').textContent = `REC \u25cf ${new Date().toISOString().slice(0, 16).replace('T', ' ')} UTC`;
}
tick();
setInterval(tick, 30e3);
load();
