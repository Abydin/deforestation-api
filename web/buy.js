/* Buy credits page: list packs, start a Paystack checkout, and after the buyer returns claim the key once.
   Secrets (claim token, API key) live only in sessionStorage / memory, never in persistent storage, the URL or the browser console, and are
   written to the DOM only through textContent. This file is the page's only script (CSP script-src 'self'). */
(function () {
  'use strict';
  var REF_RE = /^[A-Za-z0-9_.=-]{8,100}$/;
  var STORE_PREFIX = 'dfk_checkout:';
  var POLL_MS = 5000, POLL_LIMIT_MS = 120000;

  function $(id) { return document.getElementById(id); }
  var statusEl = $('status'), form = $('buyform'), result = $('result');
  var held = null; // the plaintext API key while it is on screen, so it can be wiped

  function setStatus(text) { statusEl.textContent = text; statusEl.hidden = !text; }
  function showResult(title, text) {
    form.hidden = true;
    result.hidden = false;
    $('result-title').textContent = title;
    $('result-text').textContent = text;
  }
  function errText(body, fallback) {
    var e = body && body.error;
    var parts = [];
    if (e && e.message) parts.push(e.message);
    else if (body && typeof body.detail === 'string') parts.push(body.detail);
    if (e && e.hint) parts.push(e.hint);
    return parts.length ? parts.join('. ') : fallback;
  }
  function readJson(r) { return r.json().catch(function () { return null; }); }

  function storeGet(ref) {
    try { var raw = sessionStorage.getItem(STORE_PREFIX + ref); return raw ? JSON.parse(raw) : null; } catch (e) { return null; }
  }
  function storeSet(ref, token) {
    try {
      sessionStorage.setItem(STORE_PREFIX + ref, JSON.stringify({ reference: ref, claim_token: token }));
      var back = storeGet(ref);
      return !!back && back.claim_token === token;
    } catch (e) { return false; }
  }
  function storeClear(ref) { try { sessionStorage.removeItem(STORE_PREFIX + ref); } catch (e) { /* nothing to clear */ } }
  function stripQuery() { try { history.replaceState(null, '', location.pathname); } catch (e) { /* keep the URL */ } }

  function money(amount, currency) {
    try { return new Intl.NumberFormat(undefined, { style: 'currency', currency: currency, maximumFractionDigits: 0 }).format(amount); }
    catch (e) { return amount + ' ' + currency; }
  }

  // ---- 1 and 2: packs and the buy form ----
  function renderPacks(info) {
    var box = $('packs');
    box.textContent = '';
    info.packs.forEach(function (p, i) {
      var row = document.createElement('div'), input = document.createElement('input'), label = document.createElement('label');
      var credits = document.createElement('span'), price = document.createElement('span');
      row.className = 'pack';
      input.type = 'radio'; input.name = 'pack'; input.id = 'pack-' + p.id; input.value = p.id; input.checked = i === 0;
      label.htmlFor = input.id;
      credits.textContent = p.credits + ' credits';
      price.className = 'price'; price.textContent = money(p.amount_ngn, info.currency);
      label.append(credits, price);
      row.append(input, label);
      box.append(row);
    });
    form.hidden = false;
    setStatus('');
  }

  function formError(text) { var m = $('formmsg'); m.textContent = text; m.hidden = !text; }

  // ---- 3: checkout, keep the claim token for this tab only, go to Paystack ----
  function onSubmit(ev) {
    ev.preventDefault();
    formError('');
    var email = $('email').value.trim(), pack = form.querySelector('input[name="pack"]:checked'), topup = $('topup').value.trim();
    if (!pack) { formError('Pick a pack.'); return; }
    if (!email || !$('email').checkValidity()) { formError('Enter a valid email address.'); return; }
    var headers = { 'Content-Type': 'application/json', Accept: 'application/json' };
    if (topup) headers['X-API-Key'] = topup;
    var btn = $('buybtn');
    btn.disabled = true;
    fetch('/v1/billing/checkout', { method: 'POST', headers: headers, credentials: 'omit', body: JSON.stringify({ email: email, pack: pack.value }) })
      .then(function (r) { return readJson(r).then(function (b) { return { ok: r.ok, status: r.status, body: b }; }); })
      .then(function (res) {
        var b = res.body;
        if (!res.ok || !b || typeof b.authorization_url !== 'string' || typeof b.reference !== 'string' || typeof b.claim_token !== 'string') {
          throw new Error(errText(b, 'Could not start the payment (HTTP ' + res.status + '). Nothing was charged.'));
        }
        if (!REF_RE.test(b.reference) || b.authorization_url.indexOf('https://') !== 0) throw new Error('The server sent an unusable payment link. Nothing was charged.');
        // Without the token the buyer could pay and never get the key, so refuse to leave if it cannot be kept.
        if (!storeSet(b.reference, b.claim_token)) throw new Error('This browser would not keep the claim token for this tab (private mode or storage blocked), so the payment was not started. Allow site storage and try again.');
        $('topup').value = '';
        location.assign(b.authorization_url);
      })
      .catch(function (e) { btn.disabled = false; formError(e && e.message ? e.message : 'Could not reach the server. Nothing was charged.'); });
  }

  // ---- 4: the buyer is back, claim ----
  function wipeKey() {
    held = null;
    $('keyvalue').textContent = '';
    $('keybox').hidden = true;
    window.removeEventListener('beforeunload', warnLeave);
  }
  function warnLeave(ev) { ev.preventDefault(); ev.returnValue = ''; }

  function showKey(key, credits) {
    held = key;
    $('keyvalue').textContent = key;
    $('keybox').hidden = false;
    $('copymsg').textContent = '';
    showResult('Payment received', 'Your new API key has ' + credits + ' credits. Send it as the X-API-Key header.');
    window.addEventListener('beforeunload', warnLeave);
  }

  function copyKey() {
    var msg = $('copymsg');
    if (held && navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(held).then(function () { msg.textContent = 'Copied. Paste it into your password manager or secrets file now.'; },
        function () { msg.textContent = 'Copy was blocked by the browser. Select the key above and copy it by hand.'; });
    } else {
      msg.textContent = 'Copy is not available here. Select the key above and copy it by hand.';
    }
  }

  function claim(reference) {
    var saved = storeGet(reference);
    if (!saved || typeof saved.claim_token !== 'string') {
      stripQuery();
      showResult('Cannot show your key', 'This browser tab no longer holds the claim token for payment ' + reference + ' (it is kept only for the tab that started the payment). If you paid, contact the operator of this server with that payment reference.');
      return;
    }
    var started = Date.now();
    showResult('Confirming your payment', 'Waiting for Paystack to confirm payment ' + reference + '. This usually takes a few seconds.');
    $('again').hidden = true;

    function finish(title, text) { storeClear(reference); stripQuery(); showResult(title, text); }
    function later() {
      if (Date.now() - started >= POLL_LIMIT_MS) {
        showResult('Still waiting', 'Paystack has not confirmed payment ' + reference + ' yet. If you were charged, wait a minute and press Check again. Your claim token is kept in this tab. Do not close it.');
        $('again').hidden = false;
        return;
      }
      setTimeout(attempt, POLL_MS);
    }
    function attempt() {
      fetch('/v1/billing/claim', { method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, credentials: 'omit',
        body: JSON.stringify({ reference: reference, claim_token: saved.claim_token }) })
        .then(function (r) { return readJson(r).then(function (b) { return { status: r.status, body: b }; }); })
        .then(function (res) {
          var b = res.body || {};
          if (res.status === 202 || b.status === 'pending') return later();
          if (res.status === 200 && b.status === 'claimed' && typeof b.api_key === 'string') {
            storeClear(reference); stripQuery();
            return showKey(b.api_key, b.credits);
          }
          if (res.status === 200 && b.status === 'credited') {
            return finish('Credits added', b.credits_added + ' credits were added to your key. It now has ' + b.credits_remaining + ' credits.');
          }
          if (res.status === 410) {
            return finish('Already claimed', 'The key for payment ' + reference + ' was already shown once and cannot be shown again. If you did not save it, contact the operator of this server with that payment reference.');
          }
          if (res.status === 404) {
            return finish('Payment not found', 'This server has no payment ' + reference + ' that this tab can claim (it was already claimed, or the claim token was lost). If you paid, contact the operator with that payment reference.');
          }
          later(); // 429, 5xx and anything unexpected: try again until the time is up
        })
        .catch(later);
    }
    attempt();
  }

  // ---- 1: start ----
  function start() {
    var ref = new URLSearchParams(location.search).get('reference');
    if (ref !== null && !REF_RE.test(ref)) { stripQuery(); ref = null; }
    fetch('/v1/billing/packs', { headers: { Accept: 'application/json' }, credentials: 'omit' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (info) {
        if (!info || info.configured !== true || !Array.isArray(info.packs) || !info.packs.length || typeof info.currency !== 'string') {
          setStatus('Credits are not sold on this server.');
          return;
        }
        setStatus('');
        if (ref) claim(ref); else renderPacks(info);
      })
      .catch(function () { setStatus('Credits are not sold on this server.'); });
  }

  form.addEventListener('submit', onSubmit);
  $('copybtn').addEventListener('click', copyKey);
  $('hidebtn').addEventListener('click', function () { wipeKey(); $('result-text').textContent = 'The key is hidden. It cannot be shown again.'; });
  $('againbtn').addEventListener('click', function () { var ref = new URLSearchParams(location.search).get('reference'); if (ref && REF_RE.test(ref)) claim(ref); });
  start();
}());
