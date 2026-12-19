/* Before and after satellite imagery for the drawing page: the pure helpers, kept in their own file so they can be tested in node
   (tests/test_imagery.py) without a browser. The suggested dates, layers and tile URLs come from the `imagery` block of POST /v1/check
   (deforestation_engine/imagery.py); nothing here knows a layer name or a URL. Tiles are loaded by the browser straight from NASA GIBS. */
(function (root) {
  'use strict';
  var DAY_MS = 86400000;

  function toMs(iso) { return Date.parse(iso + 'T00:00:00Z'); }
  function toIso(ms) { return new Date(ms).toISOString().slice(0, 10); }

  /* The suggested date first, then 1 day before, 1 day after, 2 before ... up to maxOffset days, keeping only dates inside [minIso, maxIso].
     A GIBS layer has data on only some days at any spot, so the page tries these in order and uses the first that has a tile. */
  function candidateDates(iso, maxOffset, minIso, maxIso) {
    var base = toMs(iso), lo = toMs(minIso), hi = toMs(maxIso), out = [];
    for (var k = 0; k <= maxOffset; k++) {
      var offsets = k === 0 ? [0] : [-k, k];
      for (var j = 0; j < offsets.length; j++) {
        var ms = base + offsets[j] * DAY_MS;
        if (ms >= lo && ms <= hi) out.push(toIso(ms));
      }
    }
    return out;
  }

  /* Web Mercator tile (x, y) that holds a point at zoom z, as GIBS GoogleMapsCompatible tiles are numbered. */
  function tileForLatLon(lat, lon, z) {
    var n = Math.pow(2, z);
    var x = Math.floor((lon + 180) / 360 * n);
    var rad = lat * Math.PI / 180;
    var y = Math.floor((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2 * n);
    return { x: Math.max(0, Math.min(n - 1, x)), y: Math.max(0, Math.min(n - 1, y)) };
  }

  function fillTemplate(template, p) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(String(p.date))) throw new Error('imagery date must be YYYY-MM-DD');
    return template.replace('{date}', p.date).replace('{z}', p.z).replace('{x}', p.x).replace('{y}', p.y);
  }

  /* An empty GIBS day is a fully transparent PNG. True when at least `minShare` (default 2 percent) of the pixels are visible. px is RGBA. */
  function hasData(px, minShare) {
    var seen = 0, total = px.length / 4;
    if (!total) return false;
    for (var i = 3; i < px.length; i += 4) if (px[i] > 0) seen++;
    return seen / total >= (minShare === undefined ? 0.02 : minShare);
  }

  /* CSS clip rectangles for two map panes split at `frac` (0 to 1) of the map width. nw and se are the layer points of the map's
     top-left and bottom-right corners (the pane moves with the map, so the clip must be in layer coordinates). */
  function clipRects(nw, se, frac) {
    var x = nw.x + (se.x - nw.x) * Math.max(0, Math.min(1, frac));
    return {
      before: 'rect(' + nw.y + 'px,' + x + 'px,' + se.y + 'px,' + nw.x + 'px)',
      after: 'rect(' + nw.y + 'px,' + se.x + 'px,' + se.y + 'px,' + x + 'px)'
    };
  }

  /* One plain sentence for a period the API says has no imagery. */
  function unavailableText(period, label) {
    return label + ' (' + period.year + '): ' + (period.reason || 'no imagery for this year') + '.';
  }

  /* The list of years the page can offer, from the imagery block (one source of truth: deforestation_engine/imagery.py). */
  function yearList(im) {
    var out = [];
    ((im && im.years) || []).forEach(function (y) { out.push(y.year); });
    return out;
  }

  /* A period object (same shape as imagery.before and imagery.after) for any listed year, built from imagery.years and imagery.layers.
     Returns null for a year with no coverage, so the caller can say so instead of showing an empty map. */
  function periodForYear(im, year) {
    var entry = null;
    ((im && im.years) || []).forEach(function (y) { if (y.year === Number(year)) entry = y; });
    if (!entry) return null;
    var layer = im.layers && im.layers[entry.layer_id];
    if (!layer) return null;
    return {
      year: entry.year, available: true, layer_id: entry.layer_id, layer: layer.layer, name: layer.name, resolution_m: layer.resolution_m,
      max_native_zoom: layer.max_native_zoom, url_template: layer.url_template, attribution: layer.attribution,
      suggested_date: entry.suggested_date, date_is_newest_available: entry.date_is_newest_available,
      coverage_start: layer.coverage_start, search_days: im.search_days
    };
  }

  /* The slider holds positions, not years, so a year missing from the list can never be chosen. */
  function yearAt(years, index) { return years[Math.max(0, Math.min(years.length - 1, index))]; }
  function indexOfYear(years, year) {
    var i = years.indexOf(Number(year));
    if (i >= 0) return i;
    var best = 0;
    years.forEach(function (y, k) { if (Math.abs(y - year) < Math.abs(years[best] - year)) best = k; });
    return best;
  }

  /* Text a screen reader speaks for the slider: the year and, if there is one, the date the page will start from. */
  function yearValueText(year, suggestedDate) {
    return suggestedDate ? year + ', starting from ' + suggestedDate : String(year);
  }

  /* The sentence shown when no tile is found near a date. */
  function noTileText(days, date) {
    return 'no tile found within ' + days + ' days of ' + date + ', try another date.';
  }

  /* ---- compare years side by side ---- */
  var MIN_PANES = 2, MAX_PANES = 4, DEFAULT_PANES = 3;

  /* How many panes: a whole number from 2 to 4, 3 when the input is not a number. */
  function clampPanes(n) {
    var v = Math.round(Number(n));
    if (!isFinite(v)) return DEFAULT_PANES;
    return Math.max(MIN_PANES, Math.min(MAX_PANES, v));
  }

  /* Default years for `count` panes, spread evenly over the listed years from the one nearest `fromYear` to the one nearest `toYear`.
     Works on positions in the list, so a year with no coverage is never picked. */
  function spreadYears(years, count, fromYear, toYear) {
    var n = clampPanes(count), out = [];
    if (!years.length) return out;
    var a = indexOfYear(years, fromYear), b = indexOfYear(years, toYear);
    for (var i = 0; i < n; i++) out.push(years[Math.round(a + (b - a) * i / (n - 1))]);
    return out;
  }

  /* Columns of the pane grid for a panel `widthPx` wide: as many as fit at minPaneWidth, never a lopsided 3 + 1 for four panes. */
  function gridColumns(count, widthPx, minPaneWidth) {
    var n = clampPanes(count), cols = Math.max(1, Math.min(n, Math.floor(widthPx / (minPaneWidth || 300))));
    if (n === 4 && cols === 3) cols = 2;
    return cols;
  }

  /* A date string that is safe to put in a tile URL: exactly YYYY-MM-DD and a real calendar day, otherwise null. */
  function safeDate(iso) {
    if (typeof iso !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(iso)) return null;
    var ms = Date.parse(iso + 'T00:00:00Z');
    return isFinite(ms) && toIso(ms) === iso ? iso : null;
  }

  /* The text in a pane corner. */
  function paneLabel(year, date) { return 'Year ' + year + ': ' + date; }

  /* True when two views differ enough that one pane must follow the other. Stops the panes from calling each other forever. */
  function needsSync(a, b) {
    return a.zoom !== b.zoom || Math.abs(a.lat - b.lat) > 1e-7 || Math.abs(a.lng - b.lng) > 1e-7;
  }

  /* At most `max` calls to fn at once; the rest wait their turn. Keeps four panes from sending a burst of tile probes to GIBS. */
  function makeLimiter(max) {
    var active = 0, queue = [];
    function next() {
      if (active >= max || !queue.length) return;
      var job = queue.shift();
      active++;
      Promise.resolve().then(job.fn).then(job.resolve, job.reject).then(function () { active--; next(); });
    }
    return function (fn) { return new Promise(function (resolve, reject) { queue.push({ fn: fn, resolve: resolve, reject: reject }); next(); }); };
  }

  /* ---- less cloudy days (POST /v1/imagery-dates, NASA CMR scene metadata) ---- */
  var TRUNCATED_NOTE = 'More scenes matched than NASA returned in one search, so this list is partial and closer days may be missing. Try a shorter window (a different date) or a lower cloud limit.';
  var CLOUD_NOTE = 'Cloud percentage is for the whole satellite scene (roughly 110 km square), not for your plot: a listed day can still be cloudy over it. Source: NASA CMR.';

  /* A period object (same shape as imagery.before) for a date on a given layer id, so a day found on the Landsat layer loads from the Landsat tiles
     even when the pane or side was showing Sentinel-2. year is the year to show in labels. Null when the layer is not listed or the date is not real. */
  function periodForLayerId(im, layerId, date, year) {
    var layer = im && im.layers && im.layers[layerId];
    if (!layer || !safeDate(date)) return null;
    return {
      year: Number(year), available: true, layer_id: layerId, layer: layer.layer, name: layer.name, resolution_m: layer.resolution_m,
      max_native_zoom: layer.max_native_zoom, url_template: layer.url_template, attribution: layer.attribution,
      suggested_date: date, date_is_newest_available: false, coverage_start: layer.coverage_start, search_days: im.search_days
    };
  }

  /* 'same day', '2 days before', '1 day after' from days_from_centre. */
  function offsetText(n) {
    var k = Math.abs(Number(n));
    if (!isFinite(k) || k === 0) return 'same day';
    return k + (k === 1 ? ' day ' : ' days ') + (n < 0 ? 'before' : 'after');
  }

  /* One short line for a result row of /v1/imagery-dates. */
  function cloudDayText(row) {
    return row.date + ' \u00b7 ' + row.cloud_cover + '% cloud \u00b7 ' + row.sensor;
  }

  /* Only rows the page can actually show: a real date, a percentage and a layer the imagery block lists. */
  function usableCloudDays(im, rows) {
    return (rows || []).filter(function (r) { return r && safeDate(r.date) && typeof r.cloud_cover === 'number' && periodForLayerId(im, r.layer_id, r.date, r.date.slice(0, 4)); });
  }

  /* The sentence for an answer with no rows. */
  function noCloudDaysText(res) {
    return 'No scene at or below ' + res.max_cloud + '% cloud within ' + res.window_days + ' days of ' + res.centre_date + '. Try allowing more cloud.';
  }

  var api = {
    clampPanes: clampPanes, spreadYears: spreadYears, gridColumns: gridColumns, safeDate: safeDate, paneLabel: paneLabel, needsSync: needsSync, makeLimiter: makeLimiter,
    yearList: yearList, periodForYear: periodForYear, yearAt: yearAt, indexOfYear: indexOfYear, yearValueText: yearValueText, noTileText: noTileText, candidateDates: candidateDates, tileForLatLon: tileForLatLon, fillTemplate: fillTemplate, hasData: hasData, clipRects: clipRects, unavailableText: unavailableText,
    periodForLayerId: periodForLayerId, offsetText: offsetText, cloudDayText: cloudDayText, usableCloudDays: usableCloudDays, noCloudDaysText: noCloudDaysText, CLOUD_NOTE: CLOUD_NOTE, TRUNCATED_NOTE: TRUNCATED_NOTE };
  if (typeof module !== 'undefined' && module.exports) module.exports = api; else root.Imagery = api;
})(typeof window !== 'undefined' ? window : this);
