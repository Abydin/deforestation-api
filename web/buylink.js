/* Shows the "Buy credits" link on the map page only when this server sells credits (GET /v1/billing/packs says configured: true).
   No key or payment data is touched here. */
(function () {
  'use strict';
  var link = document.getElementById('buylink');
  if (!link || typeof fetch !== 'function') return;
  fetch('/v1/billing/packs', { headers: { Accept: 'application/json' }, credentials: 'omit' })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (j) { if (j && j.configured === true) link.hidden = false; })
    .catch(function () { /* billing off or unreachable: the link stays hidden */ });
}());
