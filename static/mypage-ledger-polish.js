/* MyPage portfolio decorations (display only; never changes saved data).
   1. Adds a soft sparkle at the end of the goal bar when the goal is reached.
   2. Adds a small icon to each saved asset row, chosen from its name and category.
   3. Shapes the faint line in the goal card from the saved amounts: each saved asset adds
      one step (bigger amounts make bigger steps, in list order), and the line ends higher
      the closer the total is to the goal. It is a picture of the user's own numbers,
      not a history over time. */
(function () {
  'use strict';
  var doc = document;
  var svgNS = 'http://www.w3.org/2000/svg';
  // Simple line icons drawn on a 24×24 grid.
  var icons = {
    stock: ['M4 18l5-6 4 3 7-9', 'M15 6h5v5'],
    fund: ['M4 9h16l-1.5 10h-13z', 'M8 9l2-4', 'M16 9l-2-4'],
    bond: ['M7 3h10a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z', 'M9 8h6', 'M9 12h6', 'M9 16h4'],
    cash: ['M12 4a8 8 0 1 0 0 16a8 8 0 1 0 0-16z', 'M9 9l3 4 3-4', 'M12 13v4', 'M9.5 14h5'],
    home: ['M4 11l8-7 8 7', 'M6 10v9h12v-9', 'M10 19v-5h4v5'],
    crypto: ['M12 3l8 4.5v9L12 21l-8-4.5v-9z', 'M12 8v8', 'M9 10.5l3-2.5 3 2.5'],
    other: ['M4 8h16v11H4z', 'M4 8l2-3h12l2 3', 'M15 13.5h2']
  };
  var rules = [
    ['crypto', /仮想通貨|暗号資産|ビットコイン|crypto|bitcoin|btc|eth|가상|암호|加密|比特币/i],
    ['fund', /etf|投資信託|投信|ファンド|インデックス|fund|index|펀드|基金/i],
    ['bond', /債券|国債|社債|bond|채권|债券/i],
    ['home', /不動産|reit|リート|real ?estate|property|부동산|房地产|不动产/i],
    ['cash', /現金|預金|貯金|cash|deposit|saving|현금|예금|现金|存款/i],
    ['stock', /株|stock|share|equity|주식|股票/i]
  ];
  function kind(text) {
    for (var i = 0; i < rules.length; i++) if (rules[i][1].test(text)) return rules[i][0];
    return 'other';
  }
  function icon(name) {
    var span = doc.createElement('span');
    span.className = 'kk-asset-icon';
    span.setAttribute('aria-hidden', 'true');
    span.dataset.kind = name;
    var svg = doc.createElementNS(svgNS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    icons[name].forEach(function (d) {
      var path = doc.createElementNS(svgNS, 'path');
      path.setAttribute('d', d);
      svg.appendChild(path);
    });
    span.appendChild(svg);
    return span;
  }
  function decorateRows(list) {
    list.querySelectorAll('.po-asset').forEach(function (button) {
      var main = button.querySelector('.po-asset-main');
      if (!main) return;
      var name = kind(main.textContent || '');
      var current = button.querySelector(':scope > .kk-asset-icon');
      if (current && current.dataset.kind === name) return;
      if (current) current.remove();
      button.insertBefore(icon(name), button.firstChild);
    });
  }
  function decorateGoal(hero) {
    var body = hero.querySelector('#poGoalBody');
    var track = body && body.querySelector('.po-track');
    // The overview sets the progress value to exactly 100 only when the goal is reached.
    var done = !!track && track.getAttribute('aria-valuenow') === '100';
    hero.classList.toggle('kk-goal-done', done);
    if (!body) return;
    var sparks = body.querySelectorAll('.kk-goal-spark');
    if (!done) { sparks.forEach(function (spark) { spark.remove(); }); return; }
    if (sparks.length) return;
    ['a', 'b', 'c'].forEach(function (k) {
      var spark = doc.createElement('span');
      spark.className = 'kk-goal-spark kk-goal-spark-' + k;
      spark.setAttribute('aria-hidden', 'true');
      body.appendChild(spark);
    });
  }
  // ---- Goal line shaped by the saved amounts ----
  var lineKey = '';
  var lineShape = '';                // amounts behind the line currently shown
  var openedAt = Date.now();
  function amountOf(text) {
    var value = parseFloat(String(text || '').replace(/[^0-9.\-]/g, ''));
    return isFinite(value) ? value : 0;
  }
  function bezier(a, b, c, d, t) {
    var u = 1 - t;
    return u * u * u * a + 3 * u * u * t * b + 3 * u * t * t * c + t * t * t * d;
  }
  // The faint line sits behind the whole screen, so its box lives in the MyPage overlay of the parent page
  // when the ledger is shown inside it (the frame is narrower than the screen), otherwise in this page's body.
  function graphBox() {
    var holder = doc.body, hostDoc = doc;
    try {
      if (window.parent !== window && window.parent.document.body.classList.contains('kn-home-a')) {
        var overlay = window.parent.document.getElementById('myPageOv');
        if (overlay) { holder = overlay; hostDoc = window.parent.document; }
      }
    } catch (ignore) {}
    var box = null;
    for (var i = 0; i < holder.children.length; i++) if (holder.children[i].classList && holder.children[i].classList.contains('kk-bg-graph')) box = holder.children[i];
    if (!box) {
      box = hostDoc.createElement('div');
      box.className = 'kk-bg-graph';
      box.setAttribute('aria-hidden', 'true');
      holder.insertBefore(box, holder.firstChild);
    }
    return {box: box, doc: hostDoc};
  }
  function shapeGoalLine(hero, list) {
    var host = graphBox(), box = host.box, hostDoc = host.doc;
    var track = hero.querySelector('#poGoalBody .po-track');
    var amounts = Array.prototype.map.call(list.querySelectorAll('.po-asset-values strong'), function (el) {
      return amountOf(el.textContent);
    });
    var progress = track ? Math.max(0, Math.min(100, parseFloat(track.getAttribute('aria-valuenow')) || 0)) : -1;
    var key = amounts.join(',') + '|' + progress;
    if (key === lineKey) return;
    lineKey = key;
    // Redraw the line only when saved amounts change after the page has settled,
    // not while the page is first loading.
    var shape = amounts.length ? key : '';
    if (shape && lineShape && shape !== lineShape && Date.now() - openedAt > 2500) {
      box.classList.remove('kk-line-redraw');
      void box.offsetWidth;
      box.classList.add('kk-line-redraw');
      setTimeout(function () { box.classList.remove('kk-line-redraw'); }, 2600);
    }
    if (shape) lineShape = shape;
    var style = hostDoc.getElementById('kkGoalLineMotion');
    var total = amounts.reduce(function (sum, value) { return sum + Math.max(0, value); }, 0);
    if (progress < 0 || !amounts.length || !(total > 0)) {
      box.style.removeProperty('--kk-goal-art');
      if (style) style.remove();
      return;
    }
    // Points in a 400 × 110 drawing. The line runs to the right edge of the card (x = END),
    // and the glowing dot climbs all the way to that edge.
    // Height: each saved asset climbs by its share of the total, mixed with an even
    // climb, so the line always rises to the right (no flat stretches).
    var END = 400;
    var top = 0.18 + 0.8 * progress / 100;        // share of the height the line reaches
    var points = [[0, 104]], running = 0, count = amounts.length;
    amounts.forEach(function (value, index) {
      running += Math.max(0, value);
      var share = 0.4 * (index + 1) / count + 0.6 * running / total;
      points.push([END * (index + 1) / count, 104 - 98 * top * share]);
    });
    // Smooth curve through the points (monotone cubic, so it never dips or overshoots).
    var n = points.length, slopes = [], tangents = [];
    for (var i = 0; i < n - 1; i++) slopes.push((points[i + 1][1] - points[i][1]) / (points[i + 1][0] - points[i][0]));
    for (i = 0; i < n; i++) {
      if (i === 0) tangents.push(slopes[0]);
      else if (i === n - 1) tangents.push(slopes[n - 2]);
      else tangents.push(slopes[i - 1] * slopes[i] <= 0 ? 0 : (slopes[i - 1] + slopes[i]) / 2);
    }
    var path = 'M0 104', samples = [];
    for (i = 1; i < n; i++) {
      var a = points[i - 1], b = points[i], h = (b[0] - a[0]) / 3;
      var c1 = [a[0] + h, a[1] + tangents[i - 1] * h], c2 = [b[0] - h, b[1] - tangents[i] * h];
      path += ' C' + c1[0].toFixed(1) + ' ' + c1[1].toFixed(1) + ' ' + c2[0].toFixed(1) + ' ' + c2[1].toFixed(1) + ' ' + b[0].toFixed(1) + ' ' + b[1].toFixed(1);
      for (var k = 0; k <= 24; k++) {
        var t = k / 24;
        samples.push([bezier(a[0], c1[0], c2[0], b[0], t), bezier(a[1], c1[1], c2[1], b[1], t)]);
      }
    }
    var svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 110" preserveAspectRatio="none">' +
      '<path d="' + path + ' L' + END + ' 110 L0 110Z" fill="#000" opacity=".35"/>' +
      '<path d="' + path + '" fill="none" stroke="#000" stroke-width="2.5" stroke-linecap="round" vector-effect="non-scaling-stroke"/></svg>';
    box.style.setProperty('--kk-goal-art', 'url("data:image/svg+xml,' + encodeURIComponent(svg) + '")');
    // The glowing dot follows the same line from its start to its tip (keyframes every 5%).
    var frames = '';
    for (var step = 0; step <= 100; step += 5) {
      var x = END * step / 100, best = samples[0];
      samples.forEach(function (point) { if (Math.abs(point[0] - x) < Math.abs(best[0] - x)) best = point; });
      frames += step + '%{--kk-dx:' + Math.min(98.6, Math.max(1.5, best[0] / 4)).toFixed(1) + '%;--kk-dy:' + (best[1] / 110).toFixed(3) + '}';
    }
    if (!style) {
      style = hostDoc.createElement('style');
      style.id = 'kkGoalLineMotion';
      hostDoc.head.appendChild(style);
    }
    style.textContent = '@keyframes kkDotClimb{' + frames + '}';
  }
  var watching = false;
  function start() {
    var hero = doc.getElementById('poGoalHero');
    var list = doc.getElementById('asset-list-el');
    if (!hero || !list || watching) return;
    watching = true;
    var busy = false;
    var run = function () {
      if (busy) return;
      busy = true;
      try { decorateGoal(hero); decorateRows(list); shapeGoalLine(hero, list); } finally { busy = false; }
    };
    new MutationObserver(run).observe(hero, {childList: true, subtree: true});
    new MutationObserver(run).observe(list, {childList: true, subtree: true});
    run();
  }
  if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', start);
  else start();
})();
