/* Tile decoders and map layers for the drawing page. Kept in its own file so the pure functions can be
   tested in node (tests/test_overlays.py) without a browser.

   GFW serves these datasets as PNGs whose colour channels carry data, not a picture:
   - tree cover loss (umd_tree_cover_loss, dynamic tiles): blue = loss year - 2000, alpha > 0 where there is tree cover.
   - alerts (gfw_integrated_alerts, wur_radd_alerts): day = red * 255 + green, days since 2014-12-31 (0 = no alert);
     blue 100..199 = low confidence, 200 and up = high confidence.
   Same decoding as deforestation_engine/gfwalerts.py and GFW's own front end. */
(function (root) {
  'use strict';
  var EPOCH_MS = Date.UTC(2014, 11, 31);
  var DAY_MS = 86400000;

  function dayNumber(isoDate) { return Math.round((Date.parse(isoDate + 'T00:00:00Z') - EPOCH_MS) / DAY_MS); }

  /* Paint loss pixels inside [fromYear + 1, toYear], hide the rest. px is RGBA, modified in place. */
  function decodeLoss(px, opt) {
    var first = opt.fromYear + 1, last = opt.toYear, span = Math.max(1, last - first);
    for (var i = 0; i < px.length; i += 4) {
      var year = px[i + 2] + 2000;
      if (px[i + 3] === 0 || px[i + 2] === 0 || year < first || year > last) { px[i + 3] = 0; continue; }
      var t = (year - first) / span; /* older yellow, newer red */
      px[i] = 255; px[i + 1] = Math.round(220 - 190 * t); px[i + 2] = Math.round(40 * (1 - t)); px[i + 3] = 215;
    }
    return px;
  }

  /* Paint alerts with minDay <= day <= maxDay: high confidence magenta, low confidence orange. */
  function decodeAlerts(px, opt) {
    for (var i = 0; i < px.length; i += 4) {
      var day = px[i] * 255 + px[i + 1], blue = px[i + 2];
      var high = blue >= 200;
      if (px[i + 3] === 0 || day === 0 || day < opt.minDay || day > opt.maxDay || (opt.highOnly && !high)) { px[i + 3] = 0; continue; }
      if (high) { px[i] = 230; px[i + 1] = 0; px[i + 2] = 150; } else { px[i] = 255; px[i + 1] = 150; px[i + 2] = 0; }
      px[i + 3] = 230;
    }
    return px;
  }

  /* A Leaflet layer that loads each GFW tile, decodes it on a canvas and paints it. Needs Leaflet (browser only). */
  function dataLayer(L, urlTemplate, decode, options) {
    var Layer = L.GridLayer.extend({
      createTile: function (coords, done) {
        var canvas = L.DomUtil.create('canvas', 'leaflet-tile');
        var img = new Image();
        img.crossOrigin = 'anonymous';
        img.onload = function () {
          canvas.width = img.naturalWidth; canvas.height = img.naturalHeight;
          var ctx = canvas.getContext('2d');
          ctx.drawImage(img, 0, 0);
          try {
            var data = ctx.getImageData(0, 0, canvas.width, canvas.height);
            decode(data.data);
            ctx.putImageData(data, 0, 0);
          } catch (e) { ctx.clearRect(0, 0, canvas.width, canvas.height); }
          done(null, canvas);
        };
        img.onerror = function () { done(null, canvas); }; /* no tile here (outside coverage): leave it empty */
        img.src = urlTemplate.replace('{z}', coords.z).replace('{x}', coords.x).replace('{y}', coords.y);
        return canvas;
      }
    });
    return new Layer(options);
  }

  var api = { dayNumber: dayNumber, decodeLoss: decodeLoss, decodeAlerts: decodeAlerts, dataLayer: dataLayer };
  if (typeof module !== 'undefined' && module.exports) module.exports = api; else root.Overlays = api;
})(typeof window !== 'undefined' ? window : this);
