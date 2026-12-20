async function getJson(path, params = {}) {
    const query = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '' && v != null));
    const response = await fetch(`${path}?${query}`);
    if (!response.ok) {
        throw new Error(`${path} returned ${response.status}`);
    }
    return response.json();
}

export const fetchEvents = filters => getJson('/api/events', filters);
export const fetchUncertainty = filters => getJson('/api/uncertainty', filters);
export const fetchSummary = filters => getJson('/api/summary', filters);
export const fetchEvent = id => getJson(`/api/event/${encodeURIComponent(id)}`);
