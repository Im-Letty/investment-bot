/* Kakeibo: calendar for the entry date box.
   The real <input type="date"> stays on the page (it holds the value and all the existing checks);
   this file only replaces the browser's own calendar with one that matches the page.
   It lists only days of the month being shown, like the input's min / max already do. */
(function () {
  'use strict';
  var input = document.getElementById('kkEntryDate');
  if (!input) return;
  var form = input.closest('.kk-monthly-form');
  if (!form) return;
  var pop = null, pending = '';
  // The browser's own picker must not open.
  input.readOnly = true;

  function T(key, fallback) {
    try { var v = window.kkT && window.kkT(key); if (v && v !== key) return v; } catch (e) {}
    return fallback;
  }
  function locale() {
    var l = String(window.KK_LANG || document.documentElement.lang || 'ja').toLowerCase();
    return l === 'zh' ? 'zh-CN' : l;
  }
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function fmt(options, date) {
    try { return new Intl.DateTimeFormat(locale(), options).format(date); } catch (e) { return ''; }
  }
  function monthOf() {
    var m = /^(\d{4})-(\d{2})-\d{2}$/.exec(input.getAttribute('min') || '');
    if (m) return {y: Number(m[1]), m: Number(m[2])};
    var d = new Date();
    return {y: d.getFullYear(), m: d.getMonth() + 1};
  }
  function marks(y, m) {
    var found = {}, prefix = y + '-' + pad(m) + '-';
    try {
      var rows = typeof window.getData === 'function' ? window.getData(y, m) : [];
      (rows || []).forEach(function (row) {
        if (row && typeof row.date === 'string' && row.date.indexOf(prefix) === 0) found[Number(row.date.slice(8, 10))] = true;
      });
    } catch (e) {}
    return found;
  }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function close(focus) {
    if (!pop) return;
    pop.remove();
    pop = null;
    input.setAttribute('aria-expanded', 'false');
    if (focus) input.focus();
  }
  function commit() {
    if (pending) {
      input.value = pending;
      input.dispatchEvent(new Event('input', {bubbles: true}));
      input.dispatchEvent(new Event('change', {bubbles: true}));
    }
    close(true);
  }
  function mark(day) {
    pending = day.y + '-' + pad(day.m) + '-' + pad(day.d);
    Array.prototype.forEach.call(pop.querySelectorAll('.kk-cal-day'), function (b) {
      b.setAttribute('aria-pressed', String(b.getAttribute('data-day') === pending));
    });
  }
  function open() {
    if (pop) { close(true); return; }
    var month = monthOf(), y = month.y, m = month.m;
    var days = new Date(y, m, 0).getDate(), first = new Date(y, m - 1, 1).getDay();
    var chosen = /^\d{4}-\d{2}-\d{2}$/.test(input.value) && input.value.slice(0, 7) === y + '-' + pad(m) ? input.value : '';
    pending = chosen;
    var dots = marks(y, m);
    pop = el('div', 'kk-cal');
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('aria-label', T('kk_entry_date', '日付'));
    pop.appendChild(el('div', 'kk-cal-title', fmt({year: 'numeric', month: 'long'}, new Date(y, m - 1, 1))));
    var grid = el('div', 'kk-cal-grid');
    for (var w = 0; w < 7; w++) grid.appendChild(el('div', 'kk-cal-week', fmt({weekday: 'narrow'}, new Date(2023, 0, 1 + w))));
    for (var b = 0; b < first; b++) grid.appendChild(el('div', 'kk-cal-blank'));
    for (var d = 1; d <= days; d++) {
      var key = y + '-' + pad(m) + '-' + pad(d);
      var cell = el('div', 'kk-cal-cell');
      var btn = el('button', 'kk-cal-day', String(d));
      btn.type = 'button';
      btn.setAttribute('data-day', key);
      btn.setAttribute('aria-label', fmt({dateStyle: 'long'}, new Date(y, m - 1, d)));
      btn.setAttribute('aria-pressed', String(key === chosen));
      if (dots[d]) btn.classList.add('kk-cal-has');
      (function (day) { btn.addEventListener('click', function () { mark(day); }); })({y: y, m: m, d: d});
      cell.appendChild(btn);
      grid.appendChild(cell);
    }
    pop.appendChild(grid);
    var today = new Date(), todayBtn = el('button', 'kk-cal-today', T('kk_cal_today', '今日'));
    todayBtn.type = 'button';
    if (today.getFullYear() === y && today.getMonth() + 1 === m) {
      todayBtn.addEventListener('click', function () { mark({y: y, m: m, d: today.getDate()}); });
    } else {
      todayBtn.disabled = true;
    }
    var todayRow = el('div', 'kk-cal-today-row');
    todayRow.appendChild(todayBtn);
    pop.appendChild(todayRow);
    var actions = el('div', 'kk-cal-actions');
    var cancel = el('button', 'kk-cal-cancel', T('kk_cal_cancel', 'キャンセル')), ok = el('button', 'kk-cal-ok', T('kk_cal_ok', '決定'));
    cancel.type = 'button'; ok.type = 'button';
    cancel.addEventListener('click', function () { close(true); });
    ok.addEventListener('click', commit);
    actions.appendChild(cancel); actions.appendChild(ok);
    pop.appendChild(actions);
    pop.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') { event.preventDefault(); close(true); return; }
      var current = document.activeElement;
      if (!current || !current.classList.contains('kk-cal-day')) return;
      var step = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7}[event.key];
      if (!step) return;
      var all = Array.prototype.slice.call(pop.querySelectorAll('.kk-cal-day'));
      var next = all[all.indexOf(current) + step];
      if (next) { event.preventDefault(); next.focus(); }
    });
    form.appendChild(pop);
    var box = input.getBoundingClientRect(), base = form.getBoundingClientRect();
    pop.style.top = Math.round(box.bottom - base.top + 8) + 'px';
    input.setAttribute('aria-expanded', 'true');
    var focus = pop.querySelector('.kk-cal-day[aria-pressed="true"]') || pop.querySelector('.kk-cal-day');
    if (focus) focus.focus();
  }
  input.setAttribute('aria-haspopup', 'dialog');
  input.setAttribute('aria-expanded', 'false');
  input.addEventListener('click', function (event) { event.preventDefault(); open(); });
  input.addEventListener('keydown', function (event) {
    if (event.key === 'Enter' || event.key === ' ' || event.key === 'ArrowDown') { event.preventDefault(); open(); }
  });
  document.addEventListener('pointerdown', function (event) {
    if (pop && !pop.contains(event.target) && event.target !== input) close(false);
  });
})();
