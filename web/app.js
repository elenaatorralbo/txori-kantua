// Txori Kantua public page: today's detections, live, from the read-only API.
'use strict';

const API = '/api/v1';
const POLL_MS = 3000;
const WEATHER_MS = 30000;
const $ = (id) => document.getElementById(id);

const state = {
  names: {},       // scientific -> {es, en, eu}
  media: {},       // scientific -> {image, text, page, credit}
  events: new Map(), // event_id -> {t, sci, conf}
  day: null,
  loaded: false,
  latestId: null,
};

// --- helpers -------------------------------------------------------------------------

function midnight(date = new Date()) {
  const d = new Date(date); d.setHours(0, 0, 0, 0); return d;
}

// BirdNET's Spanish labels capitalise every word ("Alondra Totovía"); Spanish
// writes "Alondra totovía" but keeps proper names ("Mosquitero de Bonelli").
function spanishCase(name) {
  const words = name.split(' ');
  return words.map((w, i) => {
    if (i === 0) return w;
    const prev = words[i - 1].toLowerCase();
    if ((prev === 'de' || prev === 'del') && /^[A-ZÁÉÍÓÚÜÑ]/.test(w) && i > 1) return w;
    return w.toLowerCase();
  }).join(' ');
}

function commonName(sci) {
  const n = state.names[sci];
  return n && n.es ? spanishCase(n.es) : sci;
}

function level(conf) {
  if (conf >= 0.9) return 'Muy seguro';
  if (conf >= 0.75) return 'Seguro';
  return 'Probable';
}

function ago(t) {
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 10) return 'ahora mismo';
  if (s < 60) return `hace ${s} segundos`;
  const m = Math.round(s / 60);
  if (m < 60) return m === 1 ? 'hace 1 minuto' : `hace ${m} minutos`;
  const h = Math.floor(m / 60);
  return h === 1 ? 'hace 1 hora' : `hace ${h} horas`;
}

const clock = (t) => new Date(t).toLocaleTimeString('es-ES', { hour: '2-digit', minute: '2-digit' });

function shorten(text, max = 320) {
  if (!text || text.length <= max) return text || '';
  const cut = text.slice(0, max);
  const end = cut.lastIndexOf('. ');
  return (end > 120 ? cut.slice(0, end + 1) : cut.replace(/\s+\S*$/, '') + '…');
}

function setImage(img, sci) {
  const m = state.media[sci];
  if (m && m.image) {
    const src = 'species/' + m.image;
    if (img.getAttribute('src') !== src) img.src = src;
    img.alt = commonName(sci);
  } else {
    img.removeAttribute('src');
    img.alt = '';
  }
}

async function getJSON(url) {
  const r = await fetch(url, { cache: 'no-store' });
  if (!r.ok) throw new Error(r.status + ' ' + url);
  return r.json();
}

function setLive(ok, text) {
  $('live').className = 'live ' + (ok ? 'on' : 'off');
  $('live-text').textContent = text;
}

// --- data ----------------------------------------------------------------------------

async function fetchDetections(from, to) {
  let cursor = null, pages = 0, added = [];
  do {
    const q = new URLSearchParams({ from: from.toISOString(), to: to.toISOString(), limit: '500' });
    if (cursor) q.set('cursor', cursor);
    const page = await getJSON(`${API}/detections?${q}`);
    for (const e of page.items) {
      if (state.events.has(e.event_id)) continue;
      const item = { t: Date.parse(e.observed_at), sci: e.species.scientific_name, conf: e.confidence };
      state.events.set(e.event_id, item);
      added.push([e.event_id, item]);
    }
    cursor = page.next_cursor;
  } while (cursor && ++pages < 20);
  return added;
}

async function poll() {
  const now = new Date();
  const today = midnight(now).getTime();
  if (state.day !== today) { state.day = today; state.events.clear(); state.latestId = null; }
  let from = new Date(today);
  if (state.events.size) {
    const last = Math.max(...[...state.events.values()].map((e) => e.t));
    from = new Date(Math.max(today, last - 60000)); // late arrivals
  }
  try {
    const added = await fetchDetections(from, new Date(now.getTime() + 60000));
    setLive(true, 'En directo');
    render(added.length > 0 && state.loaded);
    state.loaded = true;
  } catch (err) {
    console.warn(err);
    setLive(false, 'Sin conexión con la estación');
  }
}

async function weather() {
  const now = Date.now();
  const q = new URLSearchParams({ from: new Date(now - 10 * 60000).toISOString(), to: new Date(now + 60000).toISOString(), limit: '500' });
  try {
    const page = await getJSON(`${API}/environment?${q}`);
    const last = page.items[page.items.length - 1];
    const el = $('weather');
    if (!last) { el.hidden = true; return; }
    const r = last.readings || {};
    const parts = [];
    if (r.temperature && r.temperature.quality === 'ok') parts.push(`🌡️ ${r.temperature.value.toFixed(1).replace('.', ',')} °C`);
    if (r.humidity && r.humidity.quality === 'ok') parts.push(`💧 ${Math.round(r.humidity.value)} %`);
    el.textContent = parts.join('   ');
    el.hidden = parts.length === 0;
  } catch (err) { console.warn(err); }
}

// --- view ----------------------------------------------------------------------------

function render(isNew) {
  const events = [...state.events.entries()].sort((a, b) => b[1].t - a[1].t);
  renderLatest(events[0], isNew);
  renderToday(events, isNew);
}

function renderLatest(entry, isNew) {
  const card = $('latest');
  if (!entry) {
    card.classList.add('empty');
    return;
  }
  const [id, e] = entry;
  card.classList.remove('empty');
  $('latest-name').textContent = commonName(e.sci);
  $('latest-sci').textContent = e.sci;
  $('latest-meta').innerHTML = `<span id="latest-ago">${ago(e.t)}</span> · ${clock(e.t)} <span class="level">${level(e.conf)}</span>`;
  setImage($('latest-img'), e.sci);
  const m = state.media[e.sci] || {};
  $('latest-text').textContent = shorten(m.text);
  const credit = $('latest-credit');
  credit.textContent = '';
  if (m.credit) {
    credit.append('Foto: ' + m.credit.author + (m.credit.license ? ` (${m.credit.license})` : '') + ' · ');
    const a = document.createElement('a'); a.href = m.credit.source; a.rel = 'noopener'; a.textContent = 'Wikimedia Commons';
    credit.append(a);
  }
  if (m.page) {
    credit.append(' · Texto: ');
    const a = document.createElement('a'); a.href = m.page; a.rel = 'noopener'; a.textContent = 'Wikipedia';
    credit.append(a);
  }
  if (isNew && id !== state.latestId) {
    card.classList.remove('flash'); void card.offsetWidth; card.classList.add('flash');
    const badge = $('latest-badge'); badge.hidden = false;
    clearTimeout(renderLatest.timer);
    renderLatest.timer = setTimeout(() => { badge.hidden = true; }, 15000);
  }
  card.dataset.t = e.t;
  state.latestId = id;
}

function renderToday(events, isNew) {
  const bySpecies = new Map();
  for (const [, e] of events) {
    const s = bySpecies.get(e.sci) || { sci: e.sci, count: 0, last: 0 };
    s.count += 1; s.last = Math.max(s.last, e.t);
    bySpecies.set(e.sci, s);
  }
  const list = [...bySpecies.values()].sort((a, b) => b.last - a.last);
  const grid = $('species');
  const n = list.length;
  $('today-summary').textContent = n
    ? `${n} ${n === 1 ? 'especie' : 'especies'} · ${events.length} ${events.length === 1 ? 'canto reconocido' : 'cantos reconocidos'}`
    : '';
  if (!n) {
    grid.innerHTML = '<p class="empty-grid">Aún no hay pájaros hoy. ¡Vuelve en un rato!</p>';
    return;
  }
  const newest = list[0].sci;
  grid.textContent = '';
  for (const s of list) {
    const node = $('card').content.firstElementChild.cloneNode(true);
    node.querySelector('.card-name').textContent = commonName(s.sci);
    node.querySelector('.card-sci').textContent = s.sci;
    node.querySelector('.card-meta').textContent =
      `${s.count} ${s.count === 1 ? 'vez' : 'veces'} · última a las ${clock(s.last)}`;
    setImage(node.querySelector('img'), s.sci);
    if (isNew && s.sci === newest) node.classList.add('new');
    grid.append(node);
  }
}

function tick() {
  const el = $('latest-ago');
  const t = Number($('latest').dataset.t);
  if (el && t) el.textContent = ago(t);
}

// --- start ---------------------------------------------------------------------------

async function start() {
  const [names, media] = await Promise.all([
    getJSON('data/names.json').catch(() => ({})),
    getJSON('species/media.json').catch(() => ({})),
  ]);
  state.names = names; state.media = media;
  await poll();
  weather();
  setInterval(poll, POLL_MS);
  setInterval(weather, WEATHER_MS);
  setInterval(tick, 1000);
  // Photos are downloaded on the station over time: pick up new ones.
  setInterval(async () => {
    try { state.media = await getJSON('species/media.json'); render(false); } catch (err) { console.warn(err); }
  }, 120000);
}

start();
