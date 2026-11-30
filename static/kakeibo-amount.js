/* Kakeibo: amount boxes. Full-width digits typed with a Japanese keyboard (１２３) become normal digits (123)
   so every number on the page looks the same. The value is changed only once the keyboard has finished converting. */
(function () {
  'use strict';
  var map = {'．': '.', '，': ',', '－': '-'};
  function normalize(text) {
    return String(text).replace(/[０-９]/g, function (c) { return String.fromCharCode(c.charCodeAt(0) - 0xFEE0); })
      .replace(/[．，－]/g, function (c) { return map[c]; });
  }
  function fix(input) {
    var before = input.value, after = normalize(before);
    if (before === after) return;
    var pos = input.selectionStart;
    input.value = after;
    try { if (pos != null) input.setSelectionRange(pos, pos); } catch (e) {}
  }
  ['inc-amount', 'exp-amount', 'inv-amount'].forEach(function (id) {
    var input = document.getElementById(id);
    if (!input) return;
    input.addEventListener('input', function (event) { if (!event.isComposing) fix(input); });
    input.addEventListener('compositionend', function () { fix(input); });
  });
})();
