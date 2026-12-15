/* The About view: one modal <dialog> with a short section nav. Any element with data-about="<section>" opens it at that section.
   The native modal dialog makes the rest of the page inert, closes on Escape and keeps focus inside; this file adds the section
   switching, focus return, a click-outside close, a page scroll lock and a fallback for a browser without <dialog>.showModal. */
(function () {
  'use strict';
  var dlg = document.getElementById('about');
  if (!dlg) return;
  var body = document.getElementById('about-body');
  var navButtons = Array.prototype.slice.call(dlg.querySelectorAll('.about-nav button'));
  var sections = Array.prototype.slice.call(dlg.querySelectorAll('.about-sec'));
  var ids = navButtons.map(function (b) { return b.getAttribute('data-sec'); });
  var layout = document.getElementById('layout');
  var opener = null, current = ids[0], native = typeof dlg.showModal === 'function';

  function show(id) {
    if (ids.indexOf(id) < 0) id = ids[0];
    current = id;
    sections.forEach(function (s) { s.hidden = s.id !== 'about-' + id; });
    navButtons.forEach(function (b) { b.setAttribute('aria-current', b.getAttribute('data-sec') === id ? 'true' : 'false'); });
    body.scrollTop = 0;
  }
  function open(id, from) {
    if (dlg.open) { show(id); return; }
    opener = from || document.activeElement;
    show(id);
    document.documentElement.classList.add('about-open-lock');
    if (native) dlg.showModal(); else { dlg.setAttribute('open', ''); if (layout) layout.inert = true; }
    var active = navButtons.filter(function (b) { return b.getAttribute('data-sec') === current; })[0];
    if (active) { active.focus(); if (active.scrollIntoView) active.scrollIntoView({ block: 'nearest', inline: 'center' }); }
  }
  function close() {
    if (native) { if (dlg.open) dlg.close(); } else if (dlg.open) { dlg.removeAttribute('open'); finish(); }
  }
  function finish() {
    document.documentElement.classList.remove('about-open-lock');
    if (layout) layout.inert = false;
    var back = opener && document.contains(opener) ? opener : null;
    opener = null;
    if (back) back.focus();
  }

  document.addEventListener('click', function (e) {
    var t = e.target.closest ? e.target.closest('[data-about]') : null;
    if (!t) return;
    e.preventDefault();
    open(t.getAttribute('data-about'), t);
  });
  navButtons.forEach(function (b) { b.addEventListener('click', function () { show(b.getAttribute('data-sec')); body.focus({ preventScroll: true }); }); });
  /* Arrow keys move between the section buttons, like a tab list. */
  dlg.querySelector('.about-nav').addEventListener('keydown', function (e) {
    var i = navButtons.indexOf(document.activeElement);
    if (i < 0) return;
    var next = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? i + 1 : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? i - 1 : null;
    if (next === null) return;
    e.preventDefault();
    navButtons[(next + navButtons.length) % navButtons.length].focus();
  });
  document.getElementById('about-close').addEventListener('click', close);
  dlg.addEventListener('close', finish);
  /* A click on the backdrop lands on the <dialog> element itself, outside the shell. */
  dlg.addEventListener('mousedown', function (e) { if (e.target === dlg) close(); });
  /* Escape closes the About view only. Stop it here so the Compare panel under it (which listens on document) stays open. */
  dlg.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape') return;
    e.stopPropagation();
    if (!native) close();
  });
  body.setAttribute('tabindex', '-1');

  /* A link such as /#about or /#about-limits opens the view on load, so a section can be bookmarked for a talk. */
  var m = /^#about(?:-([a-z]+))?$/.exec(location.hash);
  if (m) open(m[1] || ids[0], null);
  window.About = { open: open, close: close };
})();
