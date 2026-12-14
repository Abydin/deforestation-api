/* Before and after satellite imagery for the drawing page: the pure helpers, kept in their own file so they can be tested in node
   (tests/test_imagery.py) without a browser. The suggested dates, layers and tile URLs come from the `imagery` block of POST /v1/check
   (app/imagery.py); nothing here knows a layer name or a URL. Tiles are loaded by the browser straight from NASA GIBS. */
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

  var api = { candidateDates: candidateDates, tileForLatLon: tileForLatLon, fillTemplate: fillTemplate, hasData: hasData, clipRects: clipRects, unavailableText: unavailableText };
  if (typeof module !== 'undefined' && module.exports) module.exports = api; else root.Imagery = api;
})(typeof window !== 'undefined' ? window : this);
