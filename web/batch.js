/* Pure helpers for the batch upload on the drawing page, kept apart so node can test them (tests/test_batch_web.py). */
(function (root) {
  'use strict';

  /* A file's text to the request fields the API wants: {csv} or {geojson}. Throws a plain Error with a message for the user. */
  function parseUpload(name, text) {
    var t = String(text || '').replace(/^﻿/, '').trim();
    if (!t) throw new Error('The file is empty.');
    var looksJson = t[0] === '{' || t[0] === '[';
    if (/\.csv$/i.test(name || '') || !looksJson) return { csv: t };
    var g;
    try { g = JSON.parse(t); } catch (e) { throw new Error('That file is not valid JSON or CSV.'); }
    if (g.type === 'FeatureCollection') return { geojson: g };
    if (g.type === 'Feature') return { geojson: { type: 'FeatureCollection', features: [g] } };
    if (g.type === 'Polygon' || g.type === 'MultiPolygon' || g.type === 'Point') {
      return { geojson: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {}, geometry: g }] } };
    }
    throw new Error('GeoJSON must be a FeatureCollection, a Feature or a Polygon.');
  }

  /* One CSV cell. Quotes when needed, and defuses spreadsheet formulas (a cell starting with = + - @ would run as a formula). */
  function csvCell(v) {
    if (v === null || v === undefined) return '';
    var s = String(v);
    if (/^[=+\-@\t\r]/.test(s) && !/^-?\d+(\.\d+)?$/.test(s)) s = "'" + s;
    return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }

  var COLUMNS = ['id', 'status', 'area_ha', 'forest_ha_at_from_year', 'loss_ha_between', 'loss_pct_of_forest', 'datasets_disagree',
    'alert_source', 'alert_freshest_date', 'error_code', 'error_message'];

  function rowValues(p) {
    if (!p.ok) return [p.id, 'failed', '', '', '', '', '', '', '', p.error.code, p.error.message];
    var r = p.result, ra = r.recent_activity || {};
    var pct = r.forest_ha_at_from_year > 0 ? (100 * r.loss_ha_between / r.forest_ha_at_from_year).toFixed(1) : '';
    var dis = r.datasets_disagree === true ? 'yes' : r.datasets_disagree === false ? 'no' : 'unknown';
    return [p.id, 'ok', r.area_ha, r.forest_ha_at_from_year, r.loss_ha_between, pct, dis, ra.alert_source || '', ra.alert_freshest_date || '', '', ''];
  }

  function resultsToCsv(plots) {
    return [COLUMNS].concat(plots.map(rowValues)).map(function (row) { return row.map(csvCell).join(','); }).join('\r\n') + '\r\n';
  }

  /* The tooltip for a plot on the map, as a DOM node whose text is set with textContent. Leaflet puts a STRING through innerHTML, so a
     plot id from an uploaded file such as <img src=x onerror=...> would run script on the page; a text node cannot. */
  function tooltipNode(doc, text) {
    var n = doc.createElement('div');
    n.textContent = text === null || text === undefined ? '' : String(text);
    return n;
  }

  var api = { tooltipNode: tooltipNode, parseUpload: parseUpload, csvCell: csvCell, resultsToCsv: resultsToCsv, rowValues: rowValues, COLUMNS: COLUMNS };
  if (typeof module !== 'undefined' && module.exports) module.exports = api; else root.BatchTools = api;
})(typeof window !== 'undefined' ? window : this);
