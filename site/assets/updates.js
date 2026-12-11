// Фильтры справочника обновлений (/obnovleniya/<площадка>/). Без JavaScript видны все события и ссылки по годам.
(function () {
  var form = document.querySelector('.upd-filters');
  if (!form) return;
  var cards = [].slice.call(document.querySelectorAll('.upd'));
  var years = [].slice.call(document.querySelectorAll('.upd-year'));
  var count = form.querySelector('.upd-count');
  var empty = document.querySelector('.upd-empty');
  var selects = [].slice.call(form.querySelectorAll('select'));
  var total = cards.length;

  function word(n) {
    var a = n % 10, b = n % 100;
    return a === 1 && b !== 11 ? 'событие' : a >= 2 && a <= 4 && (b < 12 || b > 14) ? 'события' : 'событий';
  }

  function apply(updateUrl) {
    var want = {};
    selects.forEach(function (s) { if (s.value) want[s.name] = s.value; });
    var shown = 0;
    cards.forEach(function (c) {
      var ok = Object.keys(want).every(function (k) { return c.getAttribute('data-' + k) === want[k]; });
      c.hidden = !ok;
      if (ok) shown++;
    });
    years.forEach(function (y) { y.hidden = !y.querySelector('.upd:not([hidden])'); });
    count.textContent = shown === total ? 'Показаны все ' + total + ' ' + word(total) : 'Показано ' + shown + ' из ' + total;
    empty.hidden = shown !== 0;
    if (updateUrl && window.history && history.replaceState) {
      var q = new URLSearchParams(want).toString();
      history.replaceState(null, '', location.pathname + (q ? '?' + q : '') + location.hash);
    }
  }

  var params = new URLSearchParams(location.search);
  selects.forEach(function (s) {
    var v = params.get(s.name);
    if (v && s.querySelector('option[value="' + v.replace(/[^a-z0-9_-]/gi, '') + '"]')) s.value = v;
    s.addEventListener('change', function () { apply(true); });
  });
  form.addEventListener('reset', function () { setTimeout(function () { apply(true); }, 0); });
  form.addEventListener('submit', function (e) { e.preventDefault(); });
  empty.querySelector('[data-reset]').addEventListener('click', function () { form.reset(); });
  form.hidden = false;
  apply(false);

  // Переход по якорю на событие, скрытое фильтром: снимаем фильтры, чтобы ссылка не вела в пустоту.
  function reveal() {
    var id = decodeURIComponent(location.hash.slice(1));
    var el = id && document.getElementById(id);
    if (el && el.classList.contains('upd') && el.hidden) { form.reset(); setTimeout(function () { el.scrollIntoView(); }, 0); }
  }
  window.addEventListener('hashchange', reveal);
  reveal();
})();
