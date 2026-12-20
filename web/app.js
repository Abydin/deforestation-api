/* The drawing page's own script. Kept out of index.html so the page's Content-Security-Policy can say script-src 'self'. */
const API = location.protocol === 'file:' ? 'http://127.0.0.1:8099' : '';
const $ = (id) => document.getElementById(id);
if (API) document.querySelectorAll('.note a[href^="/"]').forEach((a) => { a.href = API + a.getAttribute('href'); });
const map = L.map('map').setView([5.0, 20.0], 3);

/* The street basemap is chosen by the server (/v1/web-config): OpenStreetMap raster tiles on a local run, the operator's BASEMAP_URL if
   set (raster), and in public mode the OpenFreeMap vector style drawn by MapLibre GL. No tile request is made before that answer
   arrives, and none if it fails or says null. If WebGL or the style fails, the map keeps a plain background and stays usable. */
const layersControl = L.control.layers({}, {}, { collapsed: true }).addTo(map);
const PLAIN_BG = '#e8ece6';
function plainBackground(why) {
  $('map').style.background = PLAIN_BG;
  $('osmcredit').textContent = ''; /* no basemap is drawn, so no basemap credit */
  $('layernote').textContent = why;
}
function webglAvailable() { /* checked first: a layer whose constructor throws inside map.addLayer is left half added and breaks panning */
  try { const c = document.createElement('canvas'); return !!(c.getContext('webgl2') || c.getContext('webgl')); } catch (e) { return false; }
}
function vectorStreetLayer(bm) {
  /* attributionControl.customAttribution is the plugin's way to hand Leaflet's attribution control our credit text at once. */
  const layer = L.maplibreGL({ style: bm.url, attributionControl: { customAttribution: bm.attribution || '' }, interactive: false });
  let loaded = false;
  layer.on('add', () => {
    const gl = layer.getMaplibreMap();
    if (!gl) return;
    loaded = false;
    gl.on('load', () => { loaded = true; });
    gl.on('error', () => { /* a failed style (host down, blocked or discontinued) before first load: drop the layer */
      if (loaded) return;
      layersControl.removeLayer(layer);
      if (map.hasLayer(layer)) map.removeLayer(layer);
      plainBackground('The street basemap could not be loaded (the OpenFreeMap style is unavailable), so the map shows a plain background; your polygon and the overlays are still drawn.');
    });
  });
  return layer;
}
let webCfg = null, overlayCfg = null; /* the server's answers, kept so each Compare pane can offer the same layer choices as the main map */
function applyWebConfig(cfg) {
  webCfg = cfg;
  if (cfg.basemap && cfg.basemap.url) {
    let street = null;
    if (cfg.basemap.type === 'vector') {
      try {
        if (!webglAvailable()) throw new Error('no WebGL');
        street = vectorStreetLayer(cfg.basemap); street.addTo(map);
      } catch (e) { /* no WebGL, or the library is missing */
        street = null;
        plainBackground('The street basemap needs WebGL, which this browser does not offer, so the map shows a plain background; your polygon and the overlays are still drawn.');
      }
    } else {
      street = L.tileLayer(cfg.basemap.url, {
        maxZoom: 19, attribution: cfg.basemap.attribution || '',
        referrerPolicy: 'strict-origin-when-cross-origin' /* OSM's tile policy asks for a Referer; this keeps it even if the page or server sets a stricter policy */
      });
      street.addTo(map);
    }
    if (street) layersControl.addBaseLayer(street, 'Street map');
  } else {
    plainBackground('No street basemap is configured on this server, so the map shows a plain background; your polygon and the overlays are still drawn.');
  }
  /* LARGER_DATASETS_URL comes from the server (checked there: http or https only); the link stays hidden when it is unset. */
  if (typeof cfg.larger_datasets_url === 'string' && /^https?:\/\//.test(cfg.larger_datasets_url)) { const lk = $('largerlink'); lk.href = cfg.larger_datasets_url; lk.hidden = false; }
  if (cfg.public_mode && cfg.max_batch_plots) $('batchcap').textContent = String(cfg.max_batch_plots);
  if (cfg.docs === false) { $('docsitem').hidden = true; document.querySelectorAll('[data-docs-only]').forEach((n) => { n.hidden = true; }); } /* the interactive docs load a CDN script, so public mode does not serve them */
  if (!cfg.layers.gfw) { $('alertdaysrow').hidden = true; } /* no GFW alert or loss tiles on this server */
  if (!cfg.layers.recent_activity) { $('norecentrow').hidden = true; $('norecent').checked = true; $('gfwnote').hidden = false; } /* skip, so the request asks for no recent block */
  if (!cfg.layers.natural_forest) { $('nonfrow').hidden = true; $('nonf').checked = true; /* skip, so the request asks for no block */ }
  if (!cfg.layers.forest_typology) { $('noftyrow').hidden = true; $('nofty').checked = true; }
  if (cfg.public_mode && !$('map').style.background) $('osmcredit').textContent = cfg.basemap && cfg.basemap.attribution ? 'Basemap: ' + cfg.basemap.attribution.replace(/<[^>]*>/g, '') + '.' : '';
}
fetch(API + '/v1/web-config').then((r) => r.json()).then(applyWebConfig).catch(() => {});
const imageryLayers = [];
let lossLayer = null;
const alertLayers = [];
const yesterday = new Date(Date.now() - 864e5).toISOString().slice(0, 10);
$('imgdate').value = yesterday; $('imgdate').max = new Date().toISOString().slice(0, 10);
const drawn = new L.FeatureGroup().addTo(map);
map.addControl(new L.Control.Draw({
  edit: { featureGroup: drawn },
  draw: { polygon: { allowIntersection: false, showArea: false }, rectangle: {}, polyline: false, circle: false, marker: false, circlemarker: false }
}));


/* Satellite imagery, tree cover loss and alert layers. Tile URLs, versions and credit text come from /v1/overlays. */
function currentDate() { return $('imgdate').value || yesterday; }
function lossOpts() { return { fromYear: +$('from').value, toYear: +$('to').value }; }
function alertOpts(cfg) {
  const maxDay = Overlays.dayNumber(cfg.content_date || new Date().toISOString().slice(0, 10));
  return { minDay: maxDay - (+$('alertdays').value || 30), maxDay: maxDay, highOnly: false };
}
/* One place builds each layer, for the main map's layers control and for every Compare pane. A layer is never shared between two maps. */
function makeImageryLayer(i, date) { return L.tileLayer(i.url, { date: date, maxNativeZoom: i.max_native_zoom, maxZoom: 19, attribution: i.attribution, crossOrigin: true }); }
function makeLossLayer(lc) { return Overlays.dataLayer(L, lc.url, (px) => Overlays.decodeLoss(px, lossOpts()), { maxNativeZoom: lc.max_native_zoom, maxZoom: 19, attribution: lc.attribution }); }
function makeAlertLayer(a) { return Overlays.dataLayer(L, a.url, (px) => Overlays.decodeAlerts(px, alertOpts(a)), { maxNativeZoom: a.max_native_zoom, maxZoom: 19, attribution: a.attribution }); }
function alertName(a) { return a.name + (a.content_date ? ` (to ${a.content_date})` : ''); }
function addLayers(cfg) {
  overlayCfg = cfg;
  cfg.imagery.forEach((i) => {
    const l = makeImageryLayer(i, currentDate());
    imageryLayers.push(l);
    layersControl.addBaseLayer(l, i.name);
  });
  const lc = cfg.loss; /* null when the server does not offer GFW tiles (public mode) */
  if (lc) {
    lossLayer = makeLossLayer(lc);
    layersControl.addOverlay(lossLayer, lc.name);
  }
  cfg.alerts.forEach((a) => {
    const l = makeAlertLayer(a);
    alertLayers.push(l);
    layersControl.addOverlay(l, alertName(a));
  });
  $('layernote').textContent += ' ' + cfg.acknowledgement;
}
fetch(API + '/v1/overlays').then((r) => r.json()).then(addLayers).catch(() => {
  $('layernote').textContent = 'Satellite and overlay layers could not be loaded (the layer list is unavailable). The base map still works.';
});
$('imgdate').addEventListener('change', () => imageryLayers.forEach((l) => { l.options.date = currentDate(); l.redraw(); }));
['from', 'to'].forEach((id) => $(id).addEventListener('change', () => { if (lossLayer && map.hasLayer(lossLayer)) lossLayer.redraw(); }));
$('alertdays').addEventListener('change', () => alertLayers.forEach((l) => { if (map.hasLayer(l)) l.redraw(); }));

/* ---- layer choices for a Compare pane ----
   Each pane is its own L.map, and a Leaflet layer can live on one map only, so a pane gets its own layers. To keep memory and tile requests
   small every choice is a lazy layer: nothing is built, and no tile or WebGL context is requested, until the user picks it, and it is torn down again
   when they pick something else. A pane starts on its year's NASA HLS imagery only, with every overlay off. */
function lazyLayer(make) {
  const g = L.layerGroup();
  g.on('add', () => { if (!g.getLayers().length) g.addLayer(make()); });
  g.on('remove', () => g.clearLayers());
  g.rebuild = () => { if (g.getLayers().length) { g.clearLayers(); g.addLayer(make()); } }; /* only when it is showing */
  return g;
}
function paneStreetLayer(bm) {
  if (bm.type === 'vector') {
    if (!webglAvailable()) return null;
    return () => { try { return L.maplibreGL({ style: bm.url, attributionControl: { customAttribution: bm.attribution || '' }, interactive: false }); } catch (e) { return L.layerGroup(); } };
  }
  return () => L.tileLayer(bm.url, { maxZoom: 19, attribution: bm.attribution || '', referrerPolicy: 'strict-origin-when-cross-origin' });
}
/* Adds a layers control to pane p with the same choices as the main map: its own year's imagery (first, selected), Street map, the other satellite
   layers (drawn for the pane's date), then tree cover loss and the alert layers as overlays. p.layer is the pane's own imagery layer; p.bases holds every base. */
function addPaneLayerControl(p) {
  const ctl = L.control.layers({}, {}, { collapsed: true, position: 'topright' }).addTo(p.map);
  p.ctl = ctl; p.bases = []; p.dated = [];
  p.layer = lazyLayer(() => L.tileLayer(p.period.url_template, { date: p.when, maxNativeZoom: p.period.max_native_zoom, maxZoom: 19, crossOrigin: true }));
  p.bases.push(p.layer); ctl.addBaseLayer(p.layer, 'This pane: NASA HLS 30 m for its year');
  const bm = webCfg && webCfg.basemap && webCfg.basemap.url ? paneStreetLayer(webCfg.basemap) : null;
  if (bm) { const g = lazyLayer(bm); p.bases.push(g); ctl.addBaseLayer(g, 'Street map'); }
  if (!overlayCfg) return;
  overlayCfg.imagery.forEach((i) => { const g = lazyLayer(() => makeImageryLayer(i, p.when)); p.bases.push(g); p.dated.push(g); ctl.addBaseLayer(g, i.name); });
  if (overlayCfg.loss) ctl.addOverlay(lazyLayer(() => makeLossLayer(overlayCfg.loss)), overlayCfg.loss.name);
  overlayCfg.alerts.forEach((a) => ctl.addOverlay(lazyLayer(() => makeAlertLayer(a)), alertName(a)));
}

/* ---- less cloudy days (POST /v1/imagery-dates, NASA CMR scene metadata) ----
   The server does the lookup (the page may only talk to this server). One request at a time and a small cache, so four panes do not hammer it. */
const cloudQueue = Imagery.makeLimiter(1);
const cloudCache = new Map();
function fetchCloudDays(geometry, boxKey, date, maxCloud, limit) {
  const key = [boxKey, date, maxCloud, limit].join('|');
  if (cloudCache.has(key)) return Promise.resolve(cloudCache.get(key));
  return cloudQueue(async () => {
    const r = await fetch(API + '/v1/imagery-dates', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ geometry, date, window_days: 45, max_cloud: maxCloud, limit }) });
    const j = await readApi(r);
    if (!r.ok) throw new Error(plainError(j, r.status));
    if (cloudCache.size >= 50) cloudCache.clear();
    cloudCache.set(key, j);
    return j;
  });
}
/* A small block: a "Find less cloudy days" button, a max-cloud choice and the list of days. onPick(row) loads a day. getDate() is the date to look around.
   `compact` is for a Compare pane: days are short buttons in a row instead of a list. */
function cloudPanel(opts) {
  const box = el('div', undefined, opts.compact ? 'cloudbox compact' : 'cloudbox');
  const bar = el('div', undefined, 'cloudbar');
  const btn = el('button', opts.compact ? 'Clearer days' : 'Find less cloudy days near this date', 'secondary'); btn.type = 'button';
  const sel = el('select'); sel.setAttribute('aria-label', (opts.label || '') + ' maximum cloud cover');
  [[10, 'up to 10% cloud'], [30, 'up to 30% cloud'], [50, 'up to 50% cloud']].forEach(([v, t]) => { const o = el('option', t); o.value = String(v); sel.append(o); });
  sel.value = '30';
  const say = el('p', '', 'note cloudsay'); say.setAttribute('role', 'status'); say.setAttribute('aria-live', 'polite');
  const list = el('div', undefined, 'clouddays');
  bar.append(btn, sel); box.append(bar, say, list);
  let token = 0;
  btn.addEventListener('click', async () => {
    const date = Imagery.safeDate(opts.getDate());
    if (!date) { say.textContent = 'Choose a valid date first.'; return; }
    const t = ++token; btn.disabled = true; list.replaceChildren(); say.textContent = 'Asking NASA for scenes near ' + date + '...';
    try {
      const res = await fetchCloudDays(opts.geometry(), opts.boxKey(), date, +sel.value, opts.compact ? 6 : 8);
      if (t !== token) return;
      const rows = Imagery.usableCloudDays(opts.im, res.dates);
      if (!rows.length) { say.textContent = Imagery.noCloudDaysText(res); return; }
      say.textContent = (res.truncated ? Imagery.TRUNCATED_NOTE + ' ' : (opts.compact ? '' : 'Nearest first. ')) + Imagery.CLOUD_NOTE;
      rows.forEach((row) => {
        const b = el('button', Imagery.cloudDayText(row), 'secondary cloudday'); b.type = 'button';
        b.title = `${Imagery.offsetText(row.days_from_centre)} of ${res.centre_date}. Load this day.`;
        b.setAttribute('aria-label', `Load ${row.date}, ${row.cloud_cover} percent cloud over the whole scene, ${row.sensor}, ${Imagery.offsetText(row.days_from_centre)}`);
        b.addEventListener('click', () => opts.onPick(row));
        list.append(b);
      });
    } catch (e) { if (t === token) say.textContent = e instanceof TypeError && /fetch|network|load failed/i.test(e.message) ? 'Could not reach the server. Check your connection and try again.' : e.message; }
    finally { if (t === token) btn.disabled = false; }
  });
  box.reset = () => { token++; list.replaceChildren(); say.textContent = ''; btn.disabled = false; };
  return box;
}

function setGeom(layer) {
  drawn.clearLayers();
  drawn.addLayer(layer);
  $('gj').value = JSON.stringify(layer.toGeoJSON().geometry);
}
map.on(L.Draw.Event.CREATED, (e) => setGeom(e.layer));
map.on(L.Draw.Event.EDITED, () => { drawn.eachLayer((l) => { $('gj').value = JSON.stringify(l.toGeoJSON().geometry); }); });
$('gj').addEventListener('change', () => {
  try {
    let g = JSON.parse($('gj').value);
    if (g.type === 'Feature') g = g.geometry;
    drawn.clearLayers();
    const layer = L.geoJSON(g).getLayers()[0];
    drawn.addLayer(layer);
    map.fitBounds(layer.getBounds());
    $('gj').value = JSON.stringify(g);
    status('');
  } catch (err) { status('That is not valid GeoJSON.', true); }
});
$('clear').onclick = () => { batchImgToken++; baClear(); drawn.clearLayers(); batchLayer.clearLayers(); $('batchresult').replaceChildren(); $('gj').value = ''; $('result').replaceChildren(); status(''); };

/* Read an API reply without ever surfacing a JSON parse error: a 5xx, or any body that is not JSON (a proxy or platform error page,
   plain "Internal Server Error"), becomes one plain-language message with the HTTP status. Returns the parsed body on success. */
async function readApi(r) {
  let j = null;
  try { j = await r.json(); } catch (e) { /* not JSON */ }
  if (j === null || r.status >= 500) {
    const detail = j && j.error && typeof j.error.message === 'string' ? ' (' + j.error.message + ')' : '';
    throw new Error('The server hit a problem checking this plot. Try again, or try a slightly larger area. If it keeps happening, please open an issue. (HTTP ' + r.status + ')' + detail);
  }
  return j;
}
/* What went wrong and what to do, from the API's structured error (message + hint), never a bare status code. */
function plainError(j, httpStatus) {
  const e = j && j.error;
  if (e && e.message) return e.hint && e.hint !== e.message ? e.message + '. ' + e.hint : e.message;
  if (j && typeof j.detail === 'string') return j.detail;
  return 'The request was rejected (HTTP ' + httpStatus + '). Check the years and the polygon.';
}
function status(msg, isErr) { const s = $('status'); s.textContent = msg; s.className = isErr ? 'err' : ''; }
function el(tag, text, cls) { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; }
const fmt = (v) => Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 });

function table(rows) {
  const t = el('table');
  rows.forEach(([k, v]) => { const tr = el('tr'); tr.append(el('td', k), el('td', v, 'n')); t.append(tr); });
  return t;
}

function chart(byYear) {
  const years = Object.keys(byYear).map(Number).sort((a, b) => a - b);
  if (!years.length) return el('p', 'No tree cover loss recorded in this plot.', 'note');
  const max = Math.max(...years.map((y) => byYear[y]));
  const W = 360, H = 130, pad = 22, bw = (W - pad) / years.length;
  const NS = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`); svg.setAttribute('width', '100%');
  svg.setAttribute('role', 'img'); svg.setAttribute('aria-label', 'Tree cover loss by year, hectares');
  years.forEach((y, i) => {
    const h = Math.max(1, (byYear[y] / max) * (H - 36));
    const r = document.createElementNS(NS, 'rect');
    r.setAttribute('x', pad + i * bw + 1); r.setAttribute('y', H - 16 - h);
    r.setAttribute('width', Math.max(1, bw - 2)); r.setAttribute('height', h); r.setAttribute('fill', '#1f6b45');
    const tt = document.createElementNS(NS, 'title'); tt.textContent = `${y}: ${fmt(byYear[y])} ha`; r.append(tt);
    svg.append(r);
    if (years.length <= 12 || i % Math.ceil(years.length / 10) === 0) {
      const t = document.createElementNS(NS, 'text');
      t.setAttribute('x', pad + i * bw + bw / 2); t.setAttribute('y', H - 3); t.setAttribute('text-anchor', 'middle');
      t.textContent = String(y).slice(2); svg.append(t);
    }
  });
  const top = document.createElementNS(NS, 'text'); top.setAttribute('x', 0); top.setAttribute('y', 10);
  top.textContent = fmt(max) + ' ha'; svg.append(top);
  return svg;
}

function alertsSection(c, r) {
  const a = r.alerts, d = r.dist_alert;
  c.append(el('h2', 'Forest alerts'));
  c.append(table([
    ['Alert source used', r.alert_source || 'none returned data'],
    ['Freshest alert date in plot', r.alert_freshest_date || 'none seen'],
  ]));
  if (a && a.available && a.source !== 'opera_dist_alert') {
    c.append(table([
      ['Dataset version (content date)', `${a.dataset_version} (${a.dataset_content_date})`],
      ['Window', `${a.window_start} to ${a.window_end}`],
      ['Alert area in window (ha)', fmt(a.alert_ha_in_window)],
      ['of which high confidence (ha)', fmt(a.alert_ha_high_confidence_in_window)],
      ['Alert area, all dates since archive start (ha)', fmt(a.alert_ha_any_date)],
      ['Newest alert anywhere around the plot (about 150 km)', a.area_freshest_alert_date || 'none'],
      ['Tile pixel size (m)', fmt(a.pixel_size_m)],
    ]));
    c.append(el('p', a.note, 'note'));
  } else if (a && !a.available) {
    c.append(el('p', `No alert source returned data for this area. ${a.reason}`, 'note'));
    c.append(el('p', 'Alerts exist for the tropics only (integrated 30N to 30S, RADD humid tropical forest). No data here is not evidence that nothing was cleared.', 'note'));
  }
  if (d && d.available) {
    c.append(el('h2', 'Vegetation disturbance alerts (DIST-ALERT, last resort)'));
    c.append(table([
      ['Window', `${d.window_start} to ${d.window_end}`],
      ['Alert area in window (ha)', fmt(d.alert_ha_in_window)],
      ['Freshest alert date', d.latest_alert_date || 'none seen'],
      ['Freshest satellite pass', d.latest_granule_date || 'unknown'],
    ]));
    c.append(el('p', d.note, 'note'));
  }
}

function recentBox(r) {
  const c = el('div', undefined, 'box'); c.append(el('h2', 'Recent activity (near real time)'));
  if (r.requested === false) { c.append(el('p', 'Skipped at your request.', 'note')); return c; }
  if (!r.alerts && !r.fires) { c.append(el('p', `Not available: ${r.reason}`, 'note')); }
  else if (!r.available) c.append(el('p', `Not available: ${r.reason}`, 'note'));
  const f = r.fires;
  if (r.alerts) alertsSection(c, r);
  if (f) {
    c.append(el('h2', `Active fires (${f.source})`));
    if (f.available) {
      c.append(table([
        ['Window', `${f.window_start} to ${f.window_end}`],
        ['Fire detections in plot', fmt(f.count)],
        ['Freshest detection date', f.latest_detection_date || 'none in this window'],
      ]));
    } else c.append(el('p', `Not available: ${f.reason}`, 'note'));
    c.append(el('p', f.note, 'note'));
  }
  c.append(el('p', `${r.note} Checked ${r.as_of || 'just now'} (UTC).`, 'note'));
  return c;
}

function render(j) {
  baClear();
  const out = $('result'); out.replaceChildren();
  const a = el('div', undefined, 'box'); a.append(el('h2', `Result, ${j.from_year} to ${j.to_year}`));
  a.append(table([
    ['Plot area (ha)', fmt(j.area_ha)],
    ['Forest in 2000 (ha)', fmt(j.forest_ha_2000)],
    [`Forest at ${j.from_year} (ha)`, fmt(j.forest_ha_at_from_year)],
    [`Tree cover loss ${j.from_year + 1} to ${j.to_year} (ha)`, fmt(j.loss_ha_between)],
  ]));
  out.append(a);
  const b = el('div', undefined, 'box'); b.append(el('h2', 'Loss by year (ha)')); b.append(chart(j.loss_ha_by_year));
  const t = el('table'); Object.keys(j.loss_ha_by_year).sort().forEach((y) => { const tr = el('tr'); tr.append(el('td', y), el('td', fmt(j.loss_ha_by_year[y]), 'n')); t.append(tr); });
  if (t.children.length) b.append(t);
  out.append(b);
  if (j.datasets_disagree) {
    const d = el('div', undefined, 'box warn'); d.append(el('h2', 'Datasets disagree'));
    d.append(el('p', j.disagreement_note, 'note')); out.insertBefore(d, out.firstChild);
  }
  if (j.worldcover2020 && j.worldcover2020.available) {
    const w = j.worldcover2020, c = el('div', undefined, 'box'); c.append(el('h2', 'ESA WorldCover 2020 baseline'));
    c.append(table([
      ['WorldCover forest 2020 (ha)', fmt(w.worldcover_forest_ha_2020)],
      ['Hansen forest 2020 (ha)', fmt(w.hansen_forest_ha_2020)],
      ['Both agree forest (ha)', fmt(w.both_forest_ha_2020)],
      ['Hansen only (ha)', fmt(w.hansen_only_forest_ha_2020)],
      ['WorldCover only (ha)', fmt(w.worldcover_only_forest_ha_2020)],
      ['Hansen loss after 2020 inside WorldCover forest (ha)', fmt(w.loss_ha_after_2020_in_worldcover_forest)],
      ['Hansen loss after 2020 outside WorldCover forest (ha)', fmt(w.loss_ha_after_2020_outside_worldcover_forest)],
    ]));
    c.append(el('p', w.note.loss_after_2020, 'note')); out.append(c);
  } else if (j.worldcover2020) {
    const c = el('div', undefined, 'box'); c.append(el('h2', 'ESA WorldCover 2020 baseline'));
    c.append(el('p', `Not available: ${j.worldcover2020.reason}. The Hansen numbers above are unaffected, but there is no second dataset to compare with.`, 'note')); out.append(c);
  }
  if (j.jrc_gfc2020 && j.jrc_gfc2020.available) {
    const q = j.jrc_gfc2020, c = el('div', undefined, 'box'); c.append(el('h2', 'EU JRC 2020 forest map (EUDR reference map)'));
    c.append(table([
      ['JRC forest 2020 (ha)', fmt(q.jrc_forest_ha_2020)],
      ['Hansen forest 2020 (ha)', fmt(q.hansen_forest_ha_2020)],
      ['Both agree forest (ha)', fmt(q.both_forest_ha_2020)],
      ['Hansen loss after 2020 on JRC forest (ha)', fmt(q.loss_ha_after_2020_on_jrc_forest)],
      ['Hansen loss after 2020 outside JRC forest (ha)', fmt(q.loss_ha_after_2020_outside_jrc_forest)],
    ]));
    if (q.datasets_disagree) c.append(el('p', q.disagreement_note, 'note'));
    c.append(el('p', `${q.note.known_issues} ${q.note.not_legal_proof}`, 'note')); c.append(el('p', q.attribution, 'note')); out.append(c);
  } else if (j.jrc_gfc2020) {
    const c = el('div', undefined, 'box'); c.append(el('h2', 'EU JRC 2020 forest map (EUDR reference map)'));
    c.append(el('p', `Not available: ${j.jrc_gfc2020.reason}. The Hansen numbers above are unaffected.`, 'note')); out.append(c);
  }
  if (j.natural_forest_2020 && j.natural_forest_2020.available) {
    const q = j.natural_forest_2020, c = el('div', undefined, 'box'); c.append(el('h2', 'Natural Forests of the World 2020 (natural forest versus plantation)'));
    c.append(table([
      ['Natural forest 2020 (ha)', fmt(q.natural_forest_ha_2020)],
      ['Hansen forest 2020 (ha)', fmt(q.hansen_forest_ha_2020)],
      ['Hansen forest that is natural forest (ha)', fmt(q.both_forest_ha_2020)],
      ['Hansen forest not natural forest, possible plantation or tree crop (ha)', fmt(q.hansen_forest_not_natural_ha_2020)],
      ['Hansen loss after 2020 on natural forest (ha)', fmt(q.loss_ha_after_2020_on_natural_forest)],
      ['Hansen loss after 2020 outside natural forest (ha)', fmt(q.loss_ha_after_2020_outside_natural_forest)],
    ]));
    c.append(el('p', `Natural forest means probability ${q.threshold} or more. ${q.note.known_issues} ${q.note.not_legal_proof}`, 'note')); c.append(el('p', q.attribution, 'note')); out.append(c);
  } else if (j.natural_forest_2020) {
    const c = el('div', undefined, 'box'); c.append(el('h2', 'Natural Forests of the World 2020 (natural forest versus plantation)'));
    c.append(el('p', `Not available: ${j.natural_forest_2020.reason}. The Hansen numbers above are unaffected.`, 'note')); out.append(c);
  }
  if (j.forest_typology && j.forest_typology.available) {
    const q = j.forest_typology, c = el('div', undefined, 'box warn'); c.append(el('h2', 'Forest Typology v2 beta: forest type by year (BETA, change not validated)'));
    const yrs = Object.keys(q.area_ha_by_year).sort(), t = el('table'), head = el('tr');
    head.append(el('th', 'Class (ha)')); yrs.forEach((y) => head.append(el('th', y, 'n'))); t.append(head);
    [['primary_forest', 'Primary forest'], ['naturally_regenerating_forest', 'Naturally regenerating forest'], ['planted_forest', 'Planted forest'], ['plantation_forest', 'Plantation forest'],
     ['tree_crops_agroforestry', 'Tree crops and agroforestry'], ['other_land', 'Other land'], ['uncertain', 'Uncertain'], ['no_data', 'No data']].forEach(([k, label]) => {
      const tr = el('tr'); tr.append(el('td', label)); yrs.forEach((y) => tr.append(el('td', fmt(q.area_ha_by_year[y][k]), 'n'))); t.append(tr);
    });
    c.append(t);
    const tr = q.transition;
    if (tr) {
      c.append(table([
        [`Natural forest in ${q.years.from_year_used} (ha)`, fmt(tr.natural_forest_ha_at_from_year)],
        [`classed planted, plantation or tree crops in ${q.years.to_year_used} (ha)`, fmt(tr.natural_forest_to_planted_plantation_or_tree_crops_ha)],
        [`classed other land in ${q.years.to_year_used} (ha)`, fmt(tr.natural_forest_to_ha.other_land)],
        ['Regrowth the other way (ha)', fmt(tr.regrowth_to_natural_forest_ha)],
      ]));
    } else if (q.transition_note) c.append(el('p', q.transition_note, 'note'));
    if (q.years_note) c.append(el('p', q.years_note, 'note'));
    c.append(el('p', `${q.note.known_issues} ${q.note.not_legal_proof}`, 'note')); c.append(el('p', q.attribution, 'note')); out.append(c);
  } else if (j.forest_typology) {
    const c = el('div', undefined, 'box'); c.append(el('h2', 'Forest Typology v2 beta (BETA, change not validated)'));
    c.append(el('p', `Not available: ${j.forest_typology.reason}. The Hansen numbers above are unaffected.`, 'note')); out.append(c);
  }
  if (j.recent_activity) out.append(recentBox(j.recent_activity));
  if (j.imagery) out.append(imageryBox(j.imagery, lastBody.geometry));
  const rb = el('div', undefined, 'box'); rb.append(el('h2', 'Report'));
  rb.append(reportButtons(lastBody, status)); out.append(rb);
  const m = el('div', undefined, 'box'); m.append(el('h2', 'Method note'));
  m.append(el('p', `${j.method.dataset}. ${j.method.measures}`, 'note'));
  m.append(el('p', `Forest definition: ${j.method.forest_definition}.`, 'note'));
  m.append(el('p', `Not for: ${j.method.not_for}`, 'note'));
  out.append(m);
}



/* Before and after satellite imagery (NASA GIBS, 30 m). The API suggests a layer and a dry-season date for each year (imagery block of /v1/check);
   a layer has data on some days only, so the page looks for the nearest day that has a tile. Tiles load straight from NASA; the swipe is a CSS clip. */
const ba = { token: 0, layers: {}, frac: 0.5, label: null, cmp: null };
const probeLimit = Imagery.makeLimiter(6); /* at most 6 tile probes at once, however many panes are loading */
function baClear() {
  ba.token++;
  if (ba.cmp) ba.cmp.close();
  Object.keys(ba.layers).forEach((k) => { map.removeLayer(ba.layers[k]); delete ba.layers[k]; });
  if (ba.label) { map.removeControl(ba.label); ba.label = null; }
  map.off('move zoom resize', baClip);
  ['baBefore', 'baAfter'].forEach((n) => { const p = map.getPane(n); if (p) p.style.clip = ''; });
}
function baClip() {
  const b = map.getPane('baBefore'), a = map.getPane('baAfter');
  if (!b || !a) return;
  const both = ba.layers.before && ba.layers.after;
  const size = map.getSize(), r = Imagery.clipRects(map.containerPointToLayerPoint([0, 0]), map.containerPointToLayerPoint(size), ba.frac);
  b.style.clip = both ? r.before : ''; a.style.clip = both ? r.after : '';
}
function baMakeLayer(side, period, date) {
  const pane = side === 'before' ? 'baBefore' : 'baAfter';
  if (!map.getPane(pane)) { map.createPane(pane); map.getPane(pane).style.zIndex = side === 'before' ? 250 : 251; }
  const useDate = Imagery.safeDate(date) || Imagery.safeDate(period.suggested_date);
  if (!useDate) return;
  const l = L.tileLayer(period.url_template, { pane, date: useDate, maxNativeZoom: period.max_native_zoom, maxZoom: 19, attribution: period.attribution, crossOrigin: true });
  if (ba.layers[side]) map.removeLayer(ba.layers[side]);
  ba.layers[side] = l; l.addTo(map);
}
/* Does this layer have an image for the plot on this date? An empty GIBS day is a transparent tile. */
function baProbe(period, date, centre) {
  if (!Imagery.safeDate(date)) return Promise.resolve(false); /* only a real YYYY-MM-DD ever reaches a tile URL */
  const z = Math.min(11, period.max_native_zoom), t = Imagery.tileForLatLon(centre.lat, centre.lng, z);
  return probeLimit(() => new Promise((resolve) => {
    const img = new Image(); img.crossOrigin = 'anonymous';
    const timer = setTimeout(() => { img.onload = img.onerror = null; img.src = ''; resolve(false); }, 8000); /* a stalled request must not hold a probe slot */
    img.onload = () => {
      clearTimeout(timer);
      try {
        const c = document.createElement('canvas'); c.width = 64; c.height = 64;
        const ctx = c.getContext('2d'); ctx.drawImage(img, 0, 0, 64, 64);
        resolve(Imagery.hasData(ctx.getImageData(0, 0, 64, 64).data));
      } catch (e) { resolve(false); }
    };
    img.onerror = () => { clearTimeout(timer); resolve(false); };
    img.src = Imagery.fillTemplate(period.url_template, { date, z, x: t.x, y: t.y });
  }));
}
async function baFindDate(period, centre, token, current) {
  const stale = () => token !== (current ? current() : ba.token);
  const today = new Date().toISOString().slice(0, 10);
  const cutoff = new Date(Date.parse(today + 'T00:00:00Z') - 3 * 864e5).toISOString().slice(0, 10);
  const dates = Imagery.candidateDates(period.suggested_date, period.search_days, period.coverage_start, cutoff);
  for (let i = 0; i < dates.length; i += 8) {
    const batch = dates.slice(i, i + 8), hits = await Promise.all(batch.map((d) => baProbe(period, d, centre)));
    if (stale()) return null;
    const k = hits.indexOf(true);
    if (k >= 0) return batch[k];
  }
  return undefined;
}
function imageryBox(im, geometry) {
  const box = el('div', undefined, 'box'); box.append(el('h2', 'Before and after satellite imagery'));
  const years = Imagery.yearList(im);
  const sides = [['before', 'Before', im.before], ['after', 'After', im.after]];
  const cur = { before: im.before.available ? im.before : null, after: im.after.available ? im.after : null }; /* the period each side shows */
  sides.forEach(([, label, p]) => { if (!p.available) box.append(el('p', Imagery.unavailableText(p, label), 'note bad')); });
  box.append(el('p', 'Single-day images can be cloudy, and each day covers only part of the map, so a blank patch can mean no satellite pass that day. Try another date.', 'note'));
  if (!years.length) { box.append(el('p', im.note, 'note')); return box; }
  const bounds = L.geoJSON(geometry).getBounds(), centre = bounds.getCenter();
  const status2 = el('p', '', 'note'); status2.setAttribute('role', 'status');
  const inputs = {}, selects = {};
  let mode = null; /* 'swipe', 'year' or null (nothing on the map) */
  const today = new Date().toISOString().slice(0, 10);

  function yearSelect(id, value) {
    const sel = el('select'); sel.id = id;
    if (value === null) { const o = el('option', 'choose a year'); o.value = ''; sel.append(o); }
    years.forEach((y) => { const o = el('option', String(y)); o.value = String(y); sel.append(o); });
    sel.value = value === null ? '' : String(value);
    return sel;
  }
  function dateInput(id, period) {
    const inp = el('input'); inp.type = 'date'; inp.id = id; inp.max = today;
    if (period) { inp.value = period.suggested_date; inp.min = period.coverage_start; }
    return inp;
  }
  function baLabel() {
    if (ba.label) { map.removeControl(ba.label); ba.label = null; }
    const parts = mode === 'year' ? [`Year ${ysel.value}: ${inputs.year.value}`] : sides.filter(([side]) => ba.layers[side]).map(([side, label]) => `${label} ${cur[side].year}: ${inputs[side].value}`);
    const C = L.Control.extend({ onAdd() { const d = el('div', undefined, 'ba-label'); d.append(el('span', parts.join('  |  '))); return d; } });
    ba.label = new C({ position: 'bottomleft' }).addTo(map);
  }
  function say(msg) { status2.textContent = msg; }
  /* Find the nearest day with a tile for a period and show it on the given side (side 'year' uses the after pane, unclipped). */
  async function load(side, period, token) {
    const key = side === 'year' ? 'after' : side, input = inputs[side];
    input.min = period.coverage_start;
    const found = await baFindDate(period, centre, token);
    if (found === null) return false; /* a newer request replaced this one */
    let date = found;
    if (found === undefined) { date = period.suggested_date; say(`${period.year}: ${Imagery.noTileText(period.search_days, date)}`); }
    input.value = date;
    baMakeLayer(key, period, date);
    return found !== undefined;
  }
  function stopAll() { baClear(); mode = null; sw.disabled = true; }
  /* A day picked from the less cloudy list: load it on this side, from the layer (Sentinel-2 or Landsat) that scene belongs to. */
  function pickSideDay(side, label, row) {
    const yr = +row.date.slice(0, 4), np = Imagery.periodForLayerId(im, row.layer_id, row.date, yr);
    if (!np) return;
    cur[side] = np; inputs[side].value = row.date; inputs[side].min = np.coverage_start;
    if (years.indexOf(yr) >= 0) selects[side].value = String(yr);
    if (mode === 'swipe') {
      baMakeLayer(side, np, row.date); baLabel(); baClip(); sw.disabled = !(ba.layers.before && ba.layers.after);
      say(`${label}: showing ${row.date} (${row.cloud_cover}% cloud over the whole scene, ${row.sensor}).`);
    } else say(`${label}: ${row.date} chosen (${row.cloud_cover}% cloud over the whole scene). Press "Show before and after on the map" to see it.`);
  }

  /* ---- before and after, each with its own year dropdown and an editable date ---- */
  sides.forEach(([side, label]) => {
    const wrap = el('div'), p = cur[side];
    const sel = yearSelect('ba-year-' + side, p ? p.year : null), inp = dateInput('ba-date-' + side, p);
    const sl = el('label', `${label} year`); sl.htmlFor = sel.id;
    const dl = el('label', `${label} date (fine adjustment)`); dl.htmlFor = inp.id;
    selects[side] = sel; inputs[side] = inp;
    const cp = cloudPanel({ im, label: label, geometry: () => geometry, boxKey: () => bounds.toBBoxString(), getDate: () => inp.value || (cur[side] && cur[side].suggested_date), onPick: (row) => pickSideDay(side, label, row) });
    wrap.append(sl, sel, dl, inp, cp); box.append(wrap);
    sel.addEventListener('change', async () => {
      const np = Imagery.periodForYear(im, sel.value);
      if (!np) return;
      cp.reset();
      cur[side] = np; inp.value = np.suggested_date;
      if (mode === 'swipe') { const t = ++ba.token; say(`Looking for the nearest day with imagery for ${np.year}...`); if (await load(side, np, t) && t === ba.token) say(`${label}: ${inp.value}.`); baLabel(); baClip(); }
    });
    inp.addEventListener('change', () => {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(inp.value) || !ba.layers[side] || mode !== 'swipe') return;
      ba.layers[side].options.date = Imagery.safeDate(inp.value) || ba.layers[side].options.date; ba.layers[side].redraw(); say(`${label}: showing ${inp.value}.`); baLabel();
    });
  });
  const sw = el('input'); sw.type = 'range'; sw.min = 0; sw.max = 100; sw.value = 50; sw.id = 'ba-swipe'; sw.disabled = true;
  const swl = el('label', 'Swipe: before on the left, after on the right'); swl.htmlFor = 'ba-swipe';
  sw.addEventListener('input', () => { ba.frac = sw.value / 100; baClip(); });
  box.append(swl, sw);
  const show = el('button', 'Show before and after on the map'); show.type = 'button';
  const hide = el('button', 'Hide from the map', 'secondary'); hide.type = 'button';
  show.onclick = async () => {
    if (!cur.before && !cur.after) { say('Choose a year for at least one side first.'); return; }
    stopAll(); mode = 'swipe'; const token = ++ba.token; show.disabled = true; say('Looking for the nearest day with imagery for this plot...');
    for (const [side] of sides) { if (!cur[side]) continue; await load(side, cur[side], token); if (token !== ba.token) { show.disabled = false; return; } }
    map.fitBounds(bounds, { maxZoom: 13 }); map.on('move zoom resize', baClip); baClip(); baLabel();
    sw.disabled = !(ba.layers.before && ba.layers.after); show.disabled = false;
    if (!/^\d{4}: no tile/.test(status2.textContent)) say(sides.filter(([side]) => cur[side]).map(([side, label]) => `${label}: ${inputs[side].value}`).join('. ') + '.');
  };
  hide.onclick = () => { stopAll(); say(''); };
  box.append(show, hide);

  /* ---- compare years side by side: 2 to 4 small synced maps in a panel over the page, each with its own year and date ---- */
  const cmpBtn = el('button', 'Compare years side by side', 'secondary'); cmpBtn.type = 'button';
  const cmpCount = el('select'); cmpCount.id = 'ba-panes';
  [2, 3, 4].forEach((n) => { const o = el('option', String(n)); o.value = String(n); cmpCount.append(o); });
  cmpCount.value = String(Imagery.clampPanes());
  const cmpLabel = el('label', 'Panes'); cmpLabel.htmlFor = 'ba-panes';
  box.append(cmpLabel, cmpCount, cmpBtn);
  cmpBtn.onclick = () => openCompare(+cmpCount.value);

  function openCompare(count) {
    stopAll(); say(''); mode = 'compare';
    const panel = el('div', undefined, 'cmp-panel'); panel.id = 'cmp-panel'; panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-label', 'Compare years side by side');
    const bar = el('div', undefined, 'cmp-bar');
    const pl = el('label', 'Panes'); pl.htmlFor = 'cmp-count';
    const csel = el('select'); csel.id = 'cmp-count';
    [2, 3, 4].forEach((n) => { const o = el('option', String(n)); o.value = String(n); csel.append(o); });
    const full = el('button', 'Full width', 'secondary'); full.type = 'button'; full.setAttribute('aria-pressed', 'false');
    const back = el('button', 'Back to swipe'); back.type = 'button';
    const closeBtn = el('button', 'Close', 'secondary'); closeBtn.type = 'button';
    const cstatus = el('span', '', 'note'); cstatus.setAttribute('role', 'status'); cstatus.setAttribute('aria-live', 'polite');
    bar.append(pl, csel, full, back, closeBtn, cstatus);
    const grid = el('div', undefined, 'cmp-grid');
    const foot = el('p', `${im.note} ${im.acknowledgement}`, 'note cmp-foot');
    panel.append(bar, grid, foot); document.body.append(panel);
    let panes = [], syncing = false, closed = false;

    function layout() {
      const aside = document.querySelector('aside').getBoundingClientRect();
      const wide = !panel.classList.contains('full') && window.innerWidth > 800;
      panel.style.left = (wide ? Math.round(aside.right) : 0) + 'px';
      grid.style.gridTemplateColumns = `repeat(${Imagery.gridColumns(panes.length, panel.clientWidth, 320)}, minmax(0, 1fr))`;
      panes.forEach((p) => p.map.invalidateSize());
    }
    function view(m) { const c = m.getCenter(); return { lat: c.lat, lng: c.lng, zoom: m.getZoom() }; }
    function follow(src) { /* every other pane copies the one the user moved; the guard and needsSync stop the panes echoing each other */
      if (syncing) return;
      syncing = true;
      const v = view(src);
      panes.forEach((p) => { if (p.map !== src && Imagery.needsSync(v, view(p.map))) p.map.setView([v.lat, v.lng], v.zoom, { animate: false }); });
      syncing = false;
    }
    function paneLayer(p, period, date) {
      const d = Imagery.safeDate(date) || Imagery.safeDate(period.suggested_date);
      if (!d) return;
      p.period = period; p.when = d;
      p.bases.forEach((b) => { if (b !== p.layer && p.map.hasLayer(b)) p.map.removeLayer(b); }); /* choosing a year or a day shows that pane's own imagery again */
      if (p.map.hasLayer(p.layer)) p.layer.rebuild(); else p.layer.addTo(p.map);
      p.dated.forEach((g) => g.rebuild()); /* any other satellite layer the pane is showing follows the date */
      p.date.value = d; p.tag.textContent = Imagery.paneLabel(period.year, d);
    }
    /* A day picked from a pane's less cloudy list: show it from the layer (Sentinel-2 or Landsat) that scene belongs to. */
    function pickPaneDay(p, i, row) {
      const yr = +row.date.slice(0, 4), period = Imagery.periodForLayerId(im, row.layer_id, row.date, yr);
      if (!period) return;
      p.tok++; p.year = yr; if (years.indexOf(yr) >= 0) p.sel.value = String(yr);
      p.note.textContent = ''; p.date.min = period.coverage_start;
      paneLayer(p, period, row.date);
      cstatus.textContent = `Pane ${i + 1}: showing ${row.date} (${row.cloud_cover}% cloud over the whole scene, ${row.sensor}).`;
    }
    async function loadPane(p) {
      const period = Imagery.periodForYear(im, p.year);
      if (!period) { p.note.textContent = `${p.year}: no 30 m imagery listed for this year.`; return; }
      const t = ++p.tok;
      p.date.min = period.coverage_start; p.date.max = today; p.note.textContent = 'Looking for the nearest day with imagery...';
      const found = await baFindDate(period, centre, t, () => p.tok);
      if (found === null || closed) return;
      if (found === undefined) {
        p.note.textContent = `${p.year}: no tile found within ${period.search_days} days of ${period.suggested_date}, try another date.`;
        cstatus.textContent = p.note.textContent;
      } else p.note.textContent = '';
      paneLayer(p, period, found === undefined ? period.suggested_date : found);
    }
    function build(n) {
      panes.forEach((p) => { p.tok++; p.map.remove(); }); panes = []; grid.replaceChildren();
      const ys = Imagery.spreadYears(years, n, im.before.year, im.after.year);
      ys.forEach((year, i) => {
        const cell = el('div', undefined, 'cmp-pane');
        const head = el('div', undefined, 'cmp-head');
        const sel = yearSelect('cmp-year-' + i, year), sl = el('label', `Pane ${i + 1} year`); sl.htmlFor = sel.id;
        const dt = dateInput('cmp-date-' + i, null), dl = el('label', `Pane ${i + 1} date`); dl.htmlFor = dt.id;
        const note = el('p', '', 'note cmp-note');
        const mapDiv = el('div', undefined, 'cmp-map');
        const cp = cloudPanel({ im, compact: true, label: `Pane ${i + 1}`, geometry: () => geometry, boxKey: () => bounds.toBBoxString(),
          getDate: () => dt.value || (Imagery.periodForYear(im, p.year) || {}).suggested_date, onPick: (row) => pickPaneDay(p, i, row) });
        head.append(sl, sel, dl, dt); cell.append(head, mapDiv, note, cp); grid.append(cell);
        const m = L.map(mapDiv, { attributionControl: true, zoomSnap: 1, scrollWheelZoom: true });
        m.attributionControl.setPrefix(false); /* a layer picked from the pane's layers control brings its own credit (OpenStreetMap, NASA GIBS, GFW) */
        L.geoJSON(geometry, { style: { color: '#ffd400', weight: 2, fill: false } }).addTo(m);
        m.fitBounds(bounds, { maxZoom: 13 });
        const tag = el('span'), C = L.Control.extend({ onAdd() { const d = el('div', undefined, 'ba-label'); d.append(tag); return d; } });
        new C({ position: 'topright' }).addTo(m);
        const p = { year, map: m, layer: null, period: null, when: null, tok: 0, date: dt, note, tag, sel };
        addPaneLayerControl(p);
        tag.textContent = `Year ${year}`;
        m.on('moveend', () => follow(m));
        sel.addEventListener('change', () => { if (!sel.value) return; p.year = +sel.value; cp.reset(); loadPane(p); });
        dt.addEventListener('change', () => {
          const d = Imagery.safeDate(dt.value), period = Imagery.periodForYear(im, p.year);
          if (!d || !p.period || !period) return;
          p.when = d; p.layer.rebuild(); p.dated.forEach((g) => g.rebuild()); p.tag.textContent = Imagery.paneLabel(p.year, d); cstatus.textContent = `Pane ${i + 1}: showing ${d}.`;
        });
        panes.push(p);
      });
      layout();
      cstatus.textContent = 'Looking for the nearest day with imagery for each pane...';
      Promise.all(panes.map(loadPane)).then(() => { if (!closed && !/no tile found/.test(cstatus.textContent)) cstatus.textContent = panes.map((p, i) => `Pane ${i + 1}: ${Imagery.paneLabel(p.year, p.date.value)}`).join('. ') + '.'; });
    }
    function close() {
      if (closed) return;
      closed = true; ba.token++; panes.forEach((p) => { p.tok++; p.map.remove(); }); panes = [];
      window.removeEventListener('resize', layout); document.removeEventListener('keydown', onKey);
      panel.remove(); ba.cmp = null; if (mode === 'compare') mode = null;
    }
    function onKey(e) { if (e.key === 'Escape') { close(); cmpBtn.focus(); } }
    ba.cmp = { close };
    csel.value = String(Imagery.clampPanes(count)); csel.addEventListener('change', () => build(Imagery.clampPanes(csel.value)));
    full.onclick = () => { const on = panel.classList.toggle('full'); full.setAttribute('aria-pressed', String(on)); layout(); };
    closeBtn.onclick = () => { close(); cmpBtn.focus(); };
    back.onclick = () => { close(); show.click(); };
    window.addEventListener('resize', layout); document.addEventListener('keydown', onKey);
    build(Imagery.clampPanes(count)); closeBtn.focus();
  }

  /* ---- any year: a dropdown and a slider that stay in sync ---- */
  const yh = el('h3', 'Step through any year'); yh.style.fontSize = '14px'; box.append(yh);
  const startYear = cur.after ? cur.after.year : years[years.length - 1];
  const ysel = yearSelect('ba-year', startYear), yl = el('label', 'Year'); yl.htmlFor = 'ba-year';
  const slider = el('input'); slider.type = 'range'; slider.id = 'ba-year-slider'; slider.min = 0; slider.max = years.length - 1; slider.step = 1; slider.value = Imagery.indexOfYear(years, startYear);
  const sll = el('label', 'Year slider'); sll.htmlFor = 'ba-year-slider';
  const shown = el('span', '', 'note'); shown.id = 'ba-year-shown';
  inputs.year = dateInput('ba-date-year', Imagery.periodForYear(im, startYear));
  const yd = el('label', 'Date for this year (fine adjustment)'); yd.htmlFor = 'ba-date-year';
  function syncYear(year) {
    const p = Imagery.periodForYear(im, year);
    ysel.value = String(year); slider.value = Imagery.indexOfYear(years, year);
    shown.textContent = `Year: ${year}`;
    slider.setAttribute('aria-valuetext', Imagery.yearValueText(year, p && p.suggested_date));
    if (p) { inputs.year.value = p.suggested_date; inputs.year.min = p.coverage_start; }
    return p;
  }
  async function showYear(year) {
    const p = syncYear(year); if (!p) return;
    stopAll(); mode = 'year'; const token = ++ba.token;
    say(`Looking for the nearest day with imagery for ${year}...`);
    const ok = await load('year', p, token); if (token !== ba.token) return;
    map.fitBounds(bounds, { maxZoom: 13 }); baLabel();
    if (ok) say(`${year}: showing ${inputs.year.value}.`);
  }
  slider.addEventListener('input', () => syncYear(Imagery.yearAt(years, +slider.value)));
  slider.addEventListener('change', () => showYear(Imagery.yearAt(years, +slider.value)));
  ysel.addEventListener('change', () => { if (ysel.value) showYear(+ysel.value); });
  inputs.year.addEventListener('change', () => {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(inputs.year.value) || !ba.layers.after || mode !== 'year') return;
    ba.layers.after.options.date = Imagery.safeDate(inputs.year.value) || ba.layers.after.options.date; ba.layers.after.redraw(); say(`Year ${ysel.value}: showing ${inputs.year.value}.`); baLabel();
  });
  const ycp = cloudPanel({ im, label: 'Year view', geometry: () => geometry, boxKey: () => bounds.toBBoxString(), getDate: () => inputs.year.value, onPick: (row) => pickYearDay(row) });
  function pickYearDay(row) {
    const yr = +row.date.slice(0, 4), np = Imagery.periodForLayerId(im, row.layer_id, row.date, yr);
    if (!np || years.indexOf(yr) < 0) return;
    syncYear(yr); inputs.year.value = row.date; inputs.year.min = np.coverage_start;
    stopAll(); mode = 'year'; ++ba.token;
    baMakeLayer('after', np, row.date); map.fitBounds(bounds, { maxZoom: 13 }); baLabel();
    say(`Year ${yr}: showing ${row.date} (${row.cloud_cover}% cloud over the whole scene, ${row.sensor}).`);
  }
  ysel.addEventListener('change', () => ycp.reset());
  slider.addEventListener('input', () => ycp.reset());
  const yw = el('div'); yw.append(yl, ysel, sll, slider, shown, yd, inputs.year, ycp); box.append(yw);
  syncYear(startYear);
  box.append(status2);
  box.append(el('p', im.note, 'note'), el('p', im.rule, 'note'), el('p', im.acknowledgement, 'note'));
  return box;
}

/* Report buttons: the server re-runs (or reuses, within a few minutes) the same request and returns the report. */
function reportButtons(body, say) {
  const wrap = el('div'); 
  const go = async (format) => {
    const w = format === 'html' ? window.open('', '_blank') : null; /* open now, inside the click, so it is not blocked */
    say('Building the report...');
    try {
      const r = await fetch(API + '/v1/report', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...body, format }) });
      if (!r.ok) { const j = await readApi(r); throw new Error(typeof j.detail === 'string' ? j.detail : 'The report could not be built.'); }
      const text = await r.text();
      if (format === 'html' && w) w.location = URL.createObjectURL(new Blob([text], { type: 'text/html' }));
      else if (format === 'html') download('tree-cover-loss-report.html', text, 'text/html'); /* pop-up blocked: save the file instead */
      else download('tree-cover-loss-report.json', text, 'application/json');
      say('');
    } catch (e) { if (w) w.close(); say(e.message, true); }
  };
  const a = el('button', 'Download report (printable)'); a.type = 'button'; a.onclick = () => go('html');
  const b = el('button', 'Report as JSON', 'secondary'); b.type = 'button'; b.onclick = () => go('json');
  wrap.append(a, b);
  wrap.append(el('p', 'The report opens in a new tab. Use your browser\'s Print command and choose Save as PDF.', 'note'));
  return wrap;
}

/* Many plots: upload, results table, CSV download. */
const batchLayer = new L.FeatureGroup().addTo(map);
let lastBatch = null, lastBatchBody = null, lastBody = null;
function batchStatus(msg, isErr) { const s = $('batchstatus'); s.textContent = msg; s.className = 'note' + (isErr ? ' bad' : ''); }
function download(name, text, type) {
  const a = el('a'); a.href = URL.createObjectURL(new Blob([text], { type })); a.download = name;
  document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
function renderBatch(j) {
  lastBatch = j;
  const out = $('batchresult'); out.replaceChildren();
  const s = j.summary, box = el('div', undefined, 'box'); box.append(el('h2', 'Combined result'));
  box.append(table([
    ['Plots submitted', fmt(s.plots_submitted)], ['Plots checked', fmt(s.plots_checked)], ['Plots that failed', fmt(s.plots_failed)],
    ['Plots with tree cover loss', fmt(s.plots_with_loss)], ['Plots where the datasets disagree', fmt(s.plots_datasets_disagree)],
    ['Total tree cover loss (ha)', fmt(s.total_loss_ha)], ['Area checked (ha)', fmt(s.total_area_ha)],
  ]));
  box.append(el('p', j.summary_text, 'note')); out.append(box);
  const wrap = el('div', undefined, 'scroll'), t = el('table', undefined, 'batch');
  const head = el('tr'); ['Plot', 'Loss (ha)', 'of forest', 'Datasets', 'Alerts up to', 'Imagery'].forEach((h, i) => head.append(el('th', h, i && i < 5 ? 'n' : '')));
  t.append(head);
  batchLayer.clearLayers();
  const plotLayers = new Map(), holder = el('div', undefined, 'batch-imagery');
  j.plots.forEach((p) => {
    const tr = el('tr'), r = p.result;
    if (p.ok) {
      const pct = r.forest_ha_at_from_year > 0 ? `${(100 * r.loss_ha_between / r.forest_ha_at_from_year).toFixed(1)}%` : 'no forest';
      const dis = r.datasets_disagree === true ? 'disagree' : r.datasets_disagree === false ? 'agree' : 'unknown';
      const ra = r.recent_activity || {};
      tr.append(el('td', p.id), el('td', fmt(r.loss_ha_between), 'n'), el('td', pct, 'n'), el('td', dis, dis === 'disagree' ? 'n bad' : 'n'), el('td', ra.alert_freshest_date || '-', 'n'));
    } else {
      const c = el('td', `${p.error.code}: ${p.error.message}`, 'bad'); c.colSpan = 4; tr.append(el('td', p.id), c);
    }
    const cell = el('td');
    if (p.geometry) { const b = el('button', 'Compare imagery', 'secondary'); b.type = 'button'; b.setAttribute('aria-label', `Compare imagery for plot ${p.id}`); b.onclick = () => compareImagery(p, plotLayers, holder, b); cell.append(b); }
    tr.append(cell); t.append(tr);
    if (p.geometry) {
      const color = !p.ok ? '#8a3b12' : r.loss_ha_between > 0 ? '#c0392b' : '#1f6b45';
      const layer = L.geoJSON(p.geometry, { style: { color, weight: 2, fillOpacity: 0.25 } });
      layer.bindTooltip(BatchTools.tooltipNode(document, p.id)); batchLayer.addLayer(layer); plotLayers.set(p.index, { layer, color });
    }
  });
  wrap.append(t); out.append(wrap, holder);
  const dl = el('button', 'Download results (CSV)'); dl.type = 'button';
  dl.onclick = () => download('deforestation-check-results.csv', BatchTools.resultsToCsv(j.plots), 'text/csv');
  out.append(dl);
  out.append(reportButtons(lastBatchBody, batchStatus));
  if (batchLayer.getLayers().length) map.fitBounds(batchLayer.getBounds(), { maxZoom: 14 });
}
/* Imagery for one plot of an uploaded batch. The batch response leaves the imagery block out, so ask the small POST /v1/imagery (no raster reads),
   zoom to the plot, highlight its outline and open the same box as after a single check. Another row replaces the box; Clear removes it. */
let batchImgToken = 0;
async function compareImagery(p, plotLayers, holder, button) {
  const token = ++batchImgToken, body = lastBatchBody || {};
  plotLayers.forEach((v) => v.layer.setStyle({ color: v.color, weight: 2, fillOpacity: 0.25 }));
  const hit = plotLayers.get(p.index);
  if (hit) { hit.layer.setStyle({ color: '#0b5cad', weight: 5, fillOpacity: 0.1 }); hit.layer.bringToFront(); map.fitBounds(hit.layer.getBounds(), { maxZoom: 14 }); }
  baClear(); holder.replaceChildren();
  button.disabled = true; batchStatus(`Loading imagery for plot ${p.id}...`);
  try {
    const r = await fetch(API + '/v1/imagery', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ geometry: p.geometry, from_year: body.from_year || +$('from').value, to_year: body.to_year || +$('to').value }) });
    const j = await readApi(r);
    if (token !== batchImgToken) return;
    if (!r.ok) throw new Error(plainError(j, r.status));
    batchStatus('');
    const heading = el('p', `Imagery for plot ${p.id}`, 'note'); heading.setAttribute('role', 'status');
    holder.replaceChildren(heading, imageryBox(j, p.geometry));
    holder.scrollIntoView({ block: 'nearest' });
  } catch (e) { if (token === batchImgToken) batchStatus(e instanceof TypeError ? 'Could not reach the server. Check your connection and try again.' : e.message, true); }
  finally { button.disabled = false; }
}
$('gobatch').onclick = async () => {
  batchImgToken++; // a late /v1/imagery reply from the previous batch must not land under new results
  const f = $('file').files[0];
  if (!f) return batchStatus('Choose a GeoJSON or CSV file first.', true);
  let upload;
  try { upload = BatchTools.parseUpload(f.name, await f.text()); } catch (e) { return batchStatus(e.message, true); }
  const body = { ...upload, shape: $('shape').value, default_radius_m: +$('radius').value || 100, from_year: +$('from').value, to_year: +$('to').value, min_canopy: +$('canopy').value };
  if ($('nowc').checked) body.baseline = 'none';
  if ($('nojrc').checked) body.jrc_baseline = false;
  if ($('nonf').checked) body.natural_forest_baseline = false;
  if ($('nofty').checked) body.forest_typology_baseline = false;
  if ($('norecent').checked) body.recent_activity = false;
  lastBatchBody = body;
  $('gobatch').disabled = true; $('batchresult').replaceChildren();
  batchStatus('Checking every plot. A big file can take minutes; skipping recent activity makes it much faster.');
  try {
    const r = await fetch(API + '/v1/check-batch', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await readApi(r);
    if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : (j.error && j.error.message) || 'The request was rejected, check the file and years.');
    batchStatus(''); renderBatch(j);
  } catch (e) { batchStatus(e.message, true); }
  finally { $('gobatch').disabled = false; }
};

$('go').onclick = async () => {
  batchImgToken++;
  let geometry;
  try { geometry = JSON.parse($('gj').value); if (geometry.type === 'Feature') geometry = geometry.geometry; }
  catch (e) { return status('Draw a polygon or paste valid GeoJSON first.', true); }
  const body = { geometry, from_year: +$('from').value, to_year: +$('to').value, min_canopy: +$('canopy').value };
  if ($('nowc').checked) body.baseline = 'none';
  if ($('nojrc').checked) body.jrc_baseline = false;
  if ($('nonf').checked) body.natural_forest_baseline = false;
  if ($('nofty').checked) body.forest_typology_baseline = false;
  if ($('norecent').checked) body.recent_activity = false;
  lastBody = body;
  $('go').disabled = true; status('Reading satellite tiles, this can take a while on a cold start...'); $('result').replaceChildren();
  try {
    const r = await fetch(API + '/v1/check', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await readApi(r);
    if (!r.ok) throw new Error(plainError(j, r.status));
    status(''); baClear(); render(j);
  } catch (e) { status(e instanceof TypeError ? 'Could not reach the server. Check your connection and try again.' : e.message, true); }
  finally { $('go').disabled = false; }
};


// Collapsible side panel: hide it to give the map the full width, remembered between visits.
(function () {
  const layout = document.getElementById('layout');
  const btn = document.getElementById('sidetoggle');
  if (!layout || !btn) return;
  const KEY = 'sidepanel-collapsed';
  function apply(collapsed) {
    layout.classList.toggle('side-collapsed', collapsed);
    btn.setAttribute('aria-expanded', String(!collapsed));
    setTimeout(() => map.invalidateSize(), 50);
  }
  let saved = false;
  try { saved = localStorage.getItem(KEY) === '1'; } catch (e) { saved = false; }
  apply(saved);
  btn.addEventListener('click', () => {
    const next = !layout.classList.contains('side-collapsed');
    apply(next);
    try { localStorage.setItem(KEY, next ? '1' : '0'); } catch (e) { /* storage blocked: still works for this visit */ }
  });
})();
