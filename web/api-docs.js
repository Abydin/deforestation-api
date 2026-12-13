/* API docs page: copy buttons, a "run this request" button and the highlight of the current section in the contents.
   Everything here is an extra. The page is fully usable with this file blocked. Text only, never markup. */
(function () {
  'use strict';
  var live = document.createElement('div');
  live.className = 'sr-only';
  live.setAttribute('role', 'status');
  document.body.appendChild(live);
  function say(text) { live.textContent = text; }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) return navigator.clipboard.writeText(text);
    return new Promise(function (resolve, reject) {
      var t = document.createElement('textarea');
      t.value = text; t.setAttribute('readonly', ''); t.style.position = 'fixed'; t.style.opacity = '0';
      document.body.appendChild(t); t.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      document.body.removeChild(t);
      return ok ? resolve() : reject(new Error('copy not allowed'));
    });
  }

  Array.prototype.forEach.call(document.querySelectorAll('figure.sample'), function (fig) {
    var pre = fig.querySelector('pre'), cap = fig.querySelector('figcaption');
    if (!pre) return;
    var b = document.createElement('button');
    b.type = 'button'; b.className = 'copy'; b.textContent = 'Copy';
    b.setAttribute('aria-label', 'Copy to the clipboard: ' + (cap ? cap.textContent : 'code sample'));
    b.addEventListener('click', function () {
      copyText(pre.textContent).then(function () { b.textContent = 'Copied'; say('Copied to the clipboard'); },
        function () { b.textContent = 'Press Ctrl+C'; say('Copy was blocked, select the text and copy it yourself'); pre.focus(); });
      setTimeout(function () { b.textContent = 'Copy'; }, 2000);
    });
    fig.appendChild(b);
  });

  var box = document.getElementById('try-run');
  if (box) {
    var run = document.createElement('button');
    run.type = 'button'; run.className = 'run'; run.textContent = 'Run this request';
    var out = document.createElement('div'); out.className = 'runout';
    var st = document.createElement('p'); st.className = 'status'; st.setAttribute('role', 'status');
    var res = document.createElement('pre'); res.tabIndex = 0; res.hidden = true;
    out.appendChild(st); out.appendChild(res); box.appendChild(run); box.appendChild(out);
    var show = function (msg, bad) { st.textContent = msg; st.className = 'status' + (bad ? ' bad' : ''); };
    run.addEventListener('click', function () {
      var body;
      try { body = JSON.parse(document.getElementById(box.getAttribute('data-body')).textContent); }
      catch (e) { show('The sample body is not valid JSON.', true); return; }
      run.disabled = true; res.hidden = true;
      show('Reading satellite tiles. A cold start can take up to a minute...', false);
      fetch(box.getAttribute('data-endpoint'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
        .then(function (r) {
          return r.json().then(function (j) { return { r: r, j: j }; }, function () { return { r: r, j: null }; });
        })
        .then(function (x) {
          if (x.r.ok) { show('HTTP ' + x.r.status + ' OK. This is the real response from this server:', false); }
          else {
            var e = x.j && x.j.error, wait = x.r.headers.get('Retry-After');
            show('HTTP ' + x.r.status + (e ? ', ' + e.code + ': ' + e.message + '. ' + e.hint : '. The server did not return the usual error body.') + (wait ? ' Try again in ' + wait + ' seconds.' : ''), true);
          }
          res.textContent = x.j ? JSON.stringify(x.j, null, 2) : '(no JSON body)'; res.hidden = false;
        })
        .catch(function () { show('Could not reach the server. Check your connection and try again.', true); })
        .then(function () { run.disabled = false; });
    });
  }

  var links = Array.prototype.slice.call(document.querySelectorAll('.toc a[href^="#"]'));
  var targets = links.map(function (a) { return document.getElementById(a.getAttribute('href').slice(1)); });
  var pending = false;
  function mark() {
    pending = false;
    var current = 0;
    targets.forEach(function (t, i) { if (t && t.getBoundingClientRect().top <= 110) current = i; });
    links.forEach(function (a, i) { if (i === current) a.setAttribute('aria-current', 'location'); else a.removeAttribute('aria-current'); });
  }
  window.addEventListener('scroll', function () { if (!pending) { pending = true; window.requestAnimationFrame(mark); } }, { passive: true });
  mark();
})();
