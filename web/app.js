// Txori Kantua public page: today's detections, live, from the read-only API.
'use strict';

const API = '/api/v1';
const POLL_MS = 3000;
const WEATHER_MS = 30000;
const LANGS = ['es', 'eu', 'en'];
const $ = (id) => document.getElementById(id);

const T = {
  es: {
    tagline: 'Escuchamos los pájaros en directo', live: 'En directo', offline: 'Sin conexión con la estación',
    latestTitle: 'Último pájaro escuchado', todayTitle: 'Hoy hemos escuchado', new: '¡Nuevo!',
    emptyName: 'Todavía no hemos oído ningún pájaro hoy',
    emptyMeta: 'Cuando la estación reconozca un canto, aparecerá aquí al momento.',
    emptyGrid: 'Aún no hay pájaros hoy. ¡Vuelve en un rato!',
    levels: ['Probable', 'Seguro', 'Muy seguro'],
    now: 'ahora mismo', sec: (n) => `hace ${n} s`, min: (n) => `hace ${n} min`, hour: (n) => `hace ${n} h`,
    summary: (s, n) => `${s} ${s === 1 ? 'especie' : 'especies'} · ${n} ${n === 1 ? 'canto' : 'cantos'}`,
    times: (n, t) => `${n} ${n === 1 ? 'vez' : 'veces'} · última ${t}`,
    photo: 'Foto', text: 'Texto',
    step1: 'Un micrófono escucha el entorno todo el día.',
    step2: 'La inteligencia artificial BirdNET reconoce cada canto.',
    step3: 'Lo ves aquí al instante, con la temperatura y la humedad.',
    privacy: 'No se graba ni se guarda ningún sonido: se analiza y se borra.',
    credits: 'Reconocimiento: <a href="https://birdnet.cornell.edu/" rel="noopener">BirdNET</a> (Cornell Lab of Ornithology y TU Chemnitz) · Fotos: <a href="https://commons.wikimedia.org/" rel="noopener">Wikimedia Commons</a> · Textos y nombres: Wikipedia y Wikidata, con su autor y licencia.',
  },
  eu: {
    tagline: 'Txoriak zuzenean entzuten', live: 'Zuzenean', offline: 'Estaziorekin konexiorik ez',
    latestTitle: 'Entzundako azken txoria', todayTitle: 'Gaur entzun ditugunak', new: 'Berria!',
    emptyName: 'Gaur ez dugu txoririk entzun oraindik',
    emptyMeta: 'Estazioak kantu bat ezagutzen duenean, hemen agertuko da berehala.',
    emptyGrid: 'Gaur ez dago txoririk oraindik. Itzuli pixka bat barru!',
    levels: ['Litekeena', 'Segurua', 'Oso segurua'],
    now: 'oraintxe', sec: (n) => `orain dela ${n} s`, min: (n) => `orain dela ${n} min`, hour: (n) => `orain dela ${n} h`,
    summary: (s, n) => `${s} espezie · ${n} kantu`,
    times: (n, t) => `${n} aldiz · azkena ${t}`,
    photo: 'Argazkia', text: 'Testua',
    step1: 'Mikrofono batek ingurua entzuten du egun osoan.',
    step2: 'BirdNET adimen artifizialak kantu bakoitza ezagutzen du.',
    step3: 'Hemen ikusten duzu berehala, tenperatura eta hezetasunarekin.',
    privacy: 'Ez da soinurik grabatzen ez gordetzen: aztertu eta ezabatu egiten da.',
    credits: 'Ezagutza: <a href="https://birdnet.cornell.edu/" rel="noopener">BirdNET</a> (Cornell Lab of Ornithology eta TU Chemnitz) · Argazkiak: <a href="https://commons.wikimedia.org/" rel="noopener">Wikimedia Commons</a> · Testuak eta izenak: Wikipedia eta Wikidata, egile eta lizentziarekin.',
  },
  en: {
    tagline: 'Listening to birds, live', live: 'Live', offline: 'No connection to the station',
    latestTitle: 'Last bird heard', todayTitle: 'Heard today', new: 'New!',
    emptyName: 'No birds heard yet today',
    emptyMeta: 'As soon as the station recognises a song, it will appear here.',
    emptyGrid: 'No birds yet today. Come back in a while!',
    levels: ['Likely', 'Sure', 'Very sure'],
    now: 'just now', sec: (n) => `${n} s ago`, min: (n) => `${n} min ago`, hour: (n) => `${n} h ago`,
    summary: (s, n) => `${s} species · ${n} ${n === 1 ? 'song' : 'songs'}`,
    times: (n, t) => `${n} ${n === 1 ? 'time' : 'times'} · last ${t}`,
    photo: 'Photo', text: 'Text',
    step1: 'A microphone listens to the surroundings all day.',
    step2: 'The BirdNET artificial intelligence recognises each song.',
    step3: 'You see it here instantly, with temperature and humidity.',
    privacy: 'No sound is ever recorded or stored: it is analysed and deleted.',
    credits: 'Recognition: <a href="https://birdnet.cornell.edu/" rel="noopener">BirdNET</a> (Cornell Lab of Ornithology and TU Chemnitz) · Photos: <a href="https://commons.wikimedia.org/" rel="noopener">Wikimedia Commons</a> · Texts and names: Wikipedia and Wikidata, with their author and licence.',
  },
};

const state = {
  lang: 'es', names: {}, media: {}, events: new Map(), day: null, loaded: false, latestId: null, online: false,
};

// --- language ------------------------------------------------------------------------

function pickLang() {
  const q = new URLSearchParams(location.search).get('lang');
  if (LANGS.includes(q)) return q;
  try { const s = localStorage.getItem('txori-lang'); if (LANGS.includes(s)) return s; } catch (e) { /* private mode */ }
  const nav = (navigator.language || 'es').slice(0, 2);
  return LANGS.includes(nav) ? nav : 'es';
}

function setLang(lang, remember) {
  state.lang = lang;
  document.documentElement.lang = lang;
  if (remember) { try { localStorage.setItem('txori-lang', lang); } catch (e) { /* ignore */ } }
  const t = T[lang];
  document.querySelectorAll('[data-i18n]').forEach((el) => { el.textContent = t[el.dataset.i18n]; });
  document.querySelectorAll('[data-i18n-html]').forEach((el) => { el.innerHTML = t[el.dataset.i18nHtml]; });
  document.querySelectorAll('.langs button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.lang === lang)));
  setLive(state.online);
  render(false);
}

// --- helpers -------------------------------------------------------------------------

const midnight = (d = new Date()) => { const m = new Date(d); m.setHours(0, 0, 0, 0); return m; };
const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);

// BirdNET's Spanish labels capitalise every word ("Alondra Totovía"); Spanish
// writes "Alondra totovía" but keeps proper names ("Mosquitero de Bonelli").
function spanishCase(name) {
  const words = name.split(' ');
  return words.map((w, i) => {
    if (i === 0) return w;
    const prev = words[i - 1].toLowerCase();
    if (i > 1 && (prev === 'de' || prev === 'del') && /^[A-ZÁÉÍÓÚÜÑ]/.test(w)) return w;
    return w.toLowerCase();
  }).join(' ');
}

// Reviewed names first, then BirdNET labels (es/en), then Wikidata (eu and gaps).
function commonName(sci, lang = state.lang) {
  const n = state.names[sci] || {};
  const m = (state.media[sci] || {}).names || {};
  if (lang === 'es') return n.es ? spanishCase(n.es) : cap(m.es) || sci;
  if (lang === 'eu') return n.eu || cap(m.eu) || sci;
  return n.en || cap(m.en) || sci;
}

function mediaText(sci) {
  const m = state.media[sci] || {};
  if (typeof m.text === 'string') return state.lang === 'es' ? { text: m.text, page: m.page } : {};
  const text = (m.text || {})[state.lang];
  return text ? { text, page: (m.page || {})[state.lang] } : {};
}

function level(conf) {
  const l = T[state.lang].levels;
  return conf >= 0.9 ? l[2] : conf >= 0.75 ? l[1] : l[0];
}

function ago(t) {
  const tt = T[state.lang];
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 10) return tt.now;
  if (s < 60) return tt.sec(s);
  const m = Math.round(s / 60);
  return m < 60 ? tt.min(m) : tt.hour(Math.floor(m / 60));
}

const clock = (t) => new Date(t).toLocaleTimeString('es-ES', { hour: '2-digit', minute: '2-digit' });

function setImage(img, sci) {
  const m = state.media[sci];
  if (m && m.image) {
    const src = 'species/' + m.image;
    if (img.getAttribute('src') !== src) img.src = src;
    img.alt = commonName(sci);
  } else {
    img.removeAttribute('src'); img.alt = '';
  }
}

async function getJSON(url) {
  const r = await fetch(url, { cache: 'no-store' });
  if (!r.ok) throw new Error(r.status + ' ' + url);
  return r.json();
}

function setLive(ok) {
  state.online = ok;
  $('live').className = 'pill live ' + (ok ? 'on' : 'off');
  $('live-text').textContent = ok ? T[state.lang].live : T[state.lang].offline;
}

// --- data ----------------------------------------------------------------------------

async function fetchDetections(from, to) {
  let cursor = null, pages = 0, added = 0;
  do {
    const q = new URLSearchParams({ from: from.toISOString(), to: to.toISOString(), limit: '500' });
    if (cursor) q.set('cursor', cursor);
    const page = await getJSON(`${API}/detections?${q}`);
    for (const e of page.items) {
      if (state.events.has(e.event_id)) continue;
      state.events.set(e.event_id, { t: Date.parse(e.observed_at), sci: e.species.scientific_name, conf: e.confidence });
      added += 1;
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
    let last = 0; for (const e of state.events.values()) last = Math.max(last, e.t);
    from = new Date(Math.max(today, last - 60000)); // late arrivals
  }
  try {
    const added = await fetchDetections(from, new Date(now.getTime() + 60000));
    setLive(true);
    render(added > 0 && state.loaded);
    state.loaded = true;
  } catch (err) {
    console.warn(err);
    setLive(false);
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
    el.textContent = parts.join('  ');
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
  const t = T[state.lang];
  if (!entry) {
    card.classList.add('empty');
    $('latest-name').textContent = t.emptyName;
    $('latest-meta').textContent = t.emptyMeta;
    return;
  }
  const [id, e] = entry;
  card.classList.remove('empty');
  $('latest-name').textContent = commonName(e.sci);
  $('latest-sci').textContent = e.sci;
  $('latest-meta').innerHTML = '<span id="latest-ago"></span> · <span class="clock"></span> <span class="level"></span>';
  $('latest-ago').textContent = ago(e.t);
  $('latest-meta').querySelector('.clock').textContent = clock(e.t);
  $('latest-meta').querySelector('.level').textContent = level(e.conf);
  setImage($('latest-img'), e.sci);
  const m = state.media[e.sci] || {};
  const txt = mediaText(e.sci);
  $('latest-text').textContent = txt.text || '';
  const credit = $('latest-credit');
  credit.textContent = '';
  if (m.credit) {
    credit.append(`${t.photo}: ${m.credit.author}${m.credit.license ? ` (${m.credit.license})` : ''} · `);
    const a = document.createElement('a'); a.href = m.credit.source; a.rel = 'noopener'; a.textContent = 'Wikimedia Commons';
    credit.append(a);
  }
  if (txt.page) {
    credit.append(` · ${t.text}: `);
    const a = document.createElement('a'); a.href = txt.page; a.rel = 'noopener'; a.textContent = 'Wikipedia';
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
  const t = T[state.lang];
  const bySpecies = new Map();
  for (const [, e] of events) {
    const s = bySpecies.get(e.sci) || { sci: e.sci, count: 0, last: 0 };
    s.count += 1; s.last = Math.max(s.last, e.t);
    bySpecies.set(e.sci, s);
  }
  const list = [...bySpecies.values()].sort((a, b) => b.last - a.last);
  const grid = $('species');
  $('today-summary').textContent = list.length ? t.summary(list.length, events.length) : '';
  grid.textContent = '';
  if (!list.length) {
    const p = document.createElement('p'); p.className = 'empty-grid'; p.textContent = t.emptyGrid; grid.append(p);
    return;
  }
  for (const s of list) {
    const node = $('card').content.firstElementChild.cloneNode(true);
    node.querySelector('.card-name').textContent = commonName(s.sci);
    node.querySelector('.card-sci').textContent = s.sci;
    node.querySelector('.card-meta').textContent = t.times(s.count, clock(s.last));
    setImage(node.querySelector('img'), s.sci);
    if (isNew && s.sci === list[0].sci) node.classList.add('new');
    grid.append(node);
  }
}

function tick() {
  const el = $('latest-ago');
  const t = Number($('latest').dataset.t);
  if (el && t) el.textContent = ago(t);
}

// --- start ---------------------------------------------------------------------------

async function loadMedia() {
  try { state.media = await getJSON('species/media.json'); } catch (err) { console.warn(err); }
}

async function start() {
  document.querySelectorAll('.langs button').forEach((b) => b.addEventListener('click', () => setLang(b.dataset.lang, true)));
  state.names = await getJSON('data/names.json').catch(() => ({}));
  await loadMedia();
  setLang(pickLang(), false);
  await poll();
  weather();
  setInterval(poll, POLL_MS);
  setInterval(weather, WEATHER_MS);
  setInterval(tick, 1000);
  // Photos are downloaded on the station over time: pick up new ones.
  setInterval(async () => { await loadMedia(); render(false); }, 120000);
  // Public screens: ?rotate=20 cycles ES -> EU -> EN every 20 s.
  const rotate = Number(new URLSearchParams(location.search).get('rotate'));
  if (rotate >= 5) setInterval(() => setLang(LANGS[(LANGS.indexOf(state.lang) + 1) % LANGS.length], false), rotate * 1000);
}

start();
