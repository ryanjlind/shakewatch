import { fetchEvent, fetchEvents, fetchSummary, fetchUncertainty } from './api.js';
import { clearUncertainty, flyTo, initMap, showEvents, showUncertainty } from './map.js';

const els = {
    window: document.getElementById('window'),
    minmag: document.getElementById('minmag'),
    showUncertainty: document.getElementById('showUncertainty'),
    status: document.getElementById('status'),
    summary: document.getElementById('summary'),
    detail: document.getElementById('detail'),
};

const fmt = new Intl.NumberFormat();
let loadToken = 0;

function filters() {
    return { window: els.window.value, minmag: els.minmag.value };
}

function setText(el, text) {
    el.textContent = text;
}

function row(dl, label, value) {
    const dt = document.createElement('dt');
    const dd = document.createElement('dd');
    dt.textContent = label;
    if (value instanceof Node) dd.append(value); else dd.textContent = value;
    dl.append(dt, dd);
}

function renderSummary(s) {
    els.summary.replaceChildren();
    row(els.summary, 'Events', fmt.format(s.events));
    if (s.largest_id) {
        const link = document.createElement('a');
        link.href = '#';
        link.textContent = `M${s.largest_mag}`;
        link.addEventListener('click', e => { e.preventDefault(); selectEvent(s.largest_id, true); });
        row(els.summary, 'Largest', link);
    }
    row(els.summary, 'Felt reports (DYFI)', fmt.format(s.felt));
    row(els.summary, 'PAGER alerts', fmt.format(s.alerts));
    row(els.summary, 'Tsunami flag', fmt.format(s.tsunami));
    row(els.summary, 'Median horiz. error', s.median_h_err_km == null ? '–' : `${s.median_h_err_km.toFixed(2)} km`);
    row(els.summary, 'Horiz. error ≥ 10 km', fmt.format(s.h_err_10km));
    row(els.summary, 'No horiz. error', fmt.format(s.no_h_err));
}

async function load() {
    const token = ++loadToken;
    const f = filters();
    setText(els.status, 'Loading…');
    try {
        const [events, summary] = await Promise.all([fetchEvents(f), fetchSummary(f)]);
        if (token !== loadToken) return;
        showEvents(events);
        renderSummary(summary);
        setText(els.status, events.truncated
            ? `Showing the largest ${fmt.format(events.id.length)}; raise min magnitude to see all.`
            : '');
        await loadUncertainty(token);
    } catch (err) {
        if (token === loadToken) setText(els.status, `Failed to load: ${err.message}`);
    }
}

async function loadUncertainty(token = loadToken) {
    if (!els.showUncertainty.checked) {
        clearUncertainty();
        return;
    }
    const data = await fetchUncertainty(filters());
    if (token === loadToken) showUncertainty(data);
}

async function selectEvent(id, fly = false) {
    const e = await fetchEvent(id);
    if (fly) flyTo(e.longitude, e.latitude);
    els.detail.replaceChildren();
    const h = document.createElement('h2');
    h.textContent = e.title ?? id;
    const dl = document.createElement('dl');
    dl.className = 'summary';
    row(dl, 'Time (UTC)', new Date(e.time).toISOString().replace('T', ' ').slice(0, 19));
    row(dl, 'Magnitude', `${e.mag} ${e.magType ?? ''}`);
    row(dl, 'Depth', `${e.depth} km`);
    row(dl, 'Type', e.type);
    row(dl, 'Status', e.status);
    row(dl, 'Network', e.net);
    row(dl, 'Significance', e.sig ?? '–');
    row(dl, 'Felt reports', e.felt ?? '–');
    row(dl, 'MMI', e.mmi ?? '–');
    row(dl, 'PAGER alert', e.alert ?? '–');
    row(dl, 'Tsunami flag', e.tsunami ? 'yes' : 'no');
    els.detail.append(h, dl);
    if (e.url && e.url.startsWith('https://')) {
        const a = document.createElement('a');
        a.href = e.url;
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        a.textContent = 'USGS event page';
        els.detail.append(a);
    }
    els.detail.classList.remove('hidden');
}

await initMap(id => selectEvent(id).catch(err => setText(els.status, err.message)));
els.window.addEventListener('change', load);
els.minmag.addEventListener('change', load);
els.showUncertainty.addEventListener('change', () => loadUncertainty().catch(err => setText(els.status, err.message)));
load();
