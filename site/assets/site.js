// Главная echo-ai.tech: вкладки «Для кого» и форма бесплатного аудита. Без сторонних библиотек.
(function () {
  'use strict';
  document.documentElement.classList.add('js');

  // Вкладки (шаги и роли), каждая группа отдельно. Без скрипта видны все панели подряд.
  Array.prototype.forEach.call(document.querySelectorAll('[role=tablist]'), function (list) {
    var tabs = Array.prototype.slice.call(list.querySelectorAll('[role=tab]'));
    var vertical = list.getAttribute('aria-orientation') === 'vertical';
    function select(tab, focus) {
      tabs.forEach(function (t) {
        var on = t === tab;
        t.setAttribute('aria-selected', on ? 'true' : 'false');
        t.tabIndex = on ? 0 : -1;
        var panel = document.getElementById(t.getAttribute('aria-controls'));
        if (panel) { panel.hidden = !on; panel.removeAttribute('data-later'); }
      });
      if (focus) tab.focus();
    }
    if (!tabs.length) return;
    select(tabs[0], false);

    // Переключатели «Видимость» и «Контент» сами листают экраны, пока человек не нажал или не навел мышь.
    var box = list.closest('[data-auto]');
    var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    var wide = window.matchMedia && window.matchMedia('(min-width: 981px)').matches; // в одну колонку не листаем: страница прыгала бы
    if (box && !reduce && wide) {
      var ms = parseInt(box.getAttribute('data-auto'), 10) || 7000;
      var timer = null, stopped = false, visible = false, hovered = false;
      box.style.setProperty('--auto', ms + 'ms');
      var restart = function () {
        clearTimeout(timer); box.classList.remove('running');
        if (stopped || !visible || hovered) return;
        void box.offsetWidth; box.classList.add('running');
        timer = setTimeout(function () {
          var cur = tabs.findIndex(function (t) { return t.getAttribute('aria-selected') === 'true'; });
          select(tabs[(cur + 1) % tabs.length], false); restart();
        }, ms);
      };
      var stop = function () { stopped = true; clearTimeout(timer); box.classList.remove('running'); };
      box.addEventListener('mouseenter', function () { hovered = true; clearTimeout(timer); box.classList.remove('running'); });
      box.addEventListener('mouseleave', function () { hovered = false; restart(); });
      box.addEventListener('focusin', stop);
      tabs.forEach(function (t) { t.addEventListener('click', stop); });
      if ('IntersectionObserver' in window) {
        new IntersectionObserver(function (es) { visible = es[0].isIntersecting; restart(); }, { threshold: 0.15 }).observe(box);
      } else { visible = true; restart(); }
    }
    tabs.forEach(function (t, i) {
      t.addEventListener('click', function () { select(t, false); });
      t.addEventListener('keydown', function (e) {
        var next = (e.key === (vertical ? 'ArrowDown' : 'ArrowRight')) ? tabs[(i + 1) % tabs.length]
          : (e.key === (vertical ? 'ArrowUp' : 'ArrowLeft')) ? tabs[(i - 1 + tabs.length) % tabs.length]
          : e.key === 'Home' ? tabs[0] : e.key === 'End' ? tabs[tabs.length - 1] : null;
        if (next) { e.preventDefault(); select(next, true); }
      });
    });
  });

  // Карта «Пересечение» рисует потоки, когда попадает на экран.
  // Пути прячутся только после sk-ready: без скрипта карта видна сразу.
  Array.prototype.forEach.call(document.querySelectorAll('.sankey'), function (svg) {
    if (!('IntersectionObserver' in window)) return;
    svg.classList.add('sk-ready');
    var io = new IntersectionObserver(function (es) {
      if (es[0].isIntersecting) { svg.classList.add('in'); io.disconnect(); }
    }, { threshold: 0.25 });
    io.observe(svg);
  });

  // Меню «Отрасли»: закрывать по клику вне меню, по Escape и после выбора ссылки.
  Array.prototype.forEach.call(document.querySelectorAll('.nav-dd'), function (dd) {
    document.addEventListener('click', function (e) {
      if (dd.open && (!dd.contains(e.target) || (e.target.closest && e.target.closest('.mega a')))) dd.open = false;
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && dd.open) { dd.open = false; dd.querySelector('summary').focus(); }
    });
  });

  // Бесплатный аудит по адресу сайта. API сервера: /public/audit (POST), /public/audit/{key} (GET), /lead, /pdf.
  // Данные сервера выводим только через textContent. Ключ отчета храним в localStorage, в адрес страницы не кладем.
  var SITE_RE = /^(https?:\/\/)?(www\.)?([a-z0-9\u0430-\u044f\u0451-]+\.)+([a-z\u0430-\u044f\u0451]{2,24}|xn--[a-z0-9-]{2,59})(:\d+)?(\/\S*)?$/i;
  var STORE = 'echo-audit';
  var dlg = document.getElementById('lead');
  var active = null; // { form, api, key, data }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function plural(n, one, few, many) {
    var m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return one;
    if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
    return many;
  }
  function when(iso) {
    if (!iso) return '';
    var d = new Date(iso);
    if (isNaN(d)) return '';
    function p2(x) { return (x < 10 ? '0' : '') + x; }
    return p2(d.getDate()) + '.' + p2(d.getMonth() + 1) + '.' + d.getFullYear() + ', ' + p2(d.getHours()) + ':' + p2(d.getMinutes());
  }
  function save(key, domain) { try { localStorage.setItem(STORE, JSON.stringify({ key: key, domain: domain })); } catch (e) { /* приватный режим */ } }
  function load() { try { var v = JSON.parse(localStorage.getItem(STORE) || 'null'); return v && typeof v.key === 'string' && /^[A-Za-z0-9_-]{20,100}$/.test(v.key) ? v : null; } catch (e) { return null; } }
  function forget(key) {
    try { var saved = load(); if (saved && saved.key === key) localStorage.removeItem(STORE); } catch (e) { /* нет доступа */ }
  }

  // Откуда пришли к форме: форма на главной, а ведут на нее ссылки с других страниц сайта. Только путь, без параметров.
  function fromPage() {
    try {
      var prev = new URL(document.referrer);
      if (location.pathname === '/' && prev.origin === location.origin) return prev.pathname;
    } catch (e) { /* пришли не со страницы */ }
    return location.pathname;
  }
  function auditPath(state) { return '/public/audit/' + encodeURIComponent(state.key); }
  function fullReport(data) { return data && data.locked === false && data.full; }
  function acceptsLead(state, data) {
    var consent = state.form.getAttribute('data-consent');
    return !!(data && data.status === 'done' && !fullReport(data) && data.lead && data.lead.open &&
      dlg && consent && data.lead.consent_version === consent);
  }
  function consentNotice(state, data) {
    return state.form.getAttribute('data-consent') && data.lead && data.lead.open
      ? 'Текст согласия обновился. Обновите страницу.'
      : 'Заявки на полный отчет сейчас не принимаются.';
  }

  function call(api, method, path, body, signal) {
    var opt = { method: method, credentials: 'omit', headers: {} };
    if (signal) opt.signal = signal;
    if (body) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
    return fetch(api + path, opt).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) { return { status: r.status, body: j || {}, retry: +(r.headers.get('Retry-After') || 0) }; });
    });
  }
  function errText(res, mail) {
    var code = res.body && res.body.error;
    var tail = mail ? ' Или напишите на ' + mail + '.' : '';
    if (code === 'bad_url') return 'Проверьте адрес сайта: нужен вид vash-sait.ru.';
    if (res.status === 429) return 'Слишком много проверок подряд. Попробуйте ' + (res.retry ? 'через ' + Math.max(1, Math.ceil(res.retry / 60)) + ' мин.' : 'позже.');
    if (res.status === 503) return 'Сейчас проверяем много сайтов. Попробуйте через минуту.' + tail;
    if (res.status === 404) return 'Отчет не найден. Запустите проверку заново.';
    return 'Не получилось проверить сайт. Попробуйте позже.' + tail;
  }

  // Значок: проблема окрашивается по важности (error, warning, info), «готовится» и «нет данных» серые.
  function kindOf(c) {
    if (c.status === 'ok') return 'ok';
    if (c.status === 'problem') return c.severity === 'warning' ? 'warn' : c.severity === 'info' ? 'info' : 'problem';
    if (c.status === 'preparing') return 'prep';
    return 'no_data';
  }
  var MARK = { ok: '✓', problem: '!', warn: '!', info: 'i', prep: '…', no_data: '?' };
  var SAY = { ok: 'В порядке', problem: 'Ошибка', warn: 'Предупреждение', info: 'Справка', prep: 'Готовится', no_data: 'Нет данных' };
  function statusIcon(k) {
    var i = el('i', 'ar-ico ar-i-' + k, MARK[k]);
    i.setAttribute('aria-hidden', 'true');
    return i;
  }
  function checkRow(c, withFix, count) {
    var k = kindOf(c);
    var li = el('li', 'ar-row');
    li.appendChild(statusIcon(k));
    var box = el('div');
    var t = el('b', '', c.title || '');
    if (count) t.appendChild(el('span', 'ar-cnt', count));
    box.appendChild(t);
    box.appendChild(el('span', 'sr', ' ' + SAY[k] + '. '));
    if (c.summary) box.appendChild(el('small', '', c.summary));
    if (withFix && c.detail) box.appendChild(el('small', 'ar-detail', c.detail));
    if (withFix && c.fix) box.appendChild(el('small', 'ar-fix', 'Что сделать: ' + c.fix));
    li.appendChild(box);
    return li;
  }
  function section(rep, title, note) {
    var h = el('div', 'arep-sec');
    h.appendChild(el('span', '', title));
    if (note) h.appendChild(el('em', '', note));
    rep.appendChild(h);
  }
  var GROUPS = [['geo', 'GEO: готовность к нейросетям'], ['site', 'Сайт целиком']];
  function num(v) { return typeof v === 'number' && isFinite(v); }
  // Неизвестная группа не теряется: показываем ее в «Сайт целиком».
  function groupOf(c) { return c.group === 'geo' ? 'geo' : 'site'; }

  function render(state) {
    var form = state.form, d = state.data, out = form.querySelector('.audit-out');
    // Отчет перерисовывается при каждом опросе: возвращаем фокус на ту же кнопку.
    var ae = document.activeElement;
    var refocus = ae && out.contains(ae) ? ae.getAttribute('data-act') : null;
    out.textContent = '';
    out.hidden = false;
    var pr = d.progress || null;
    var running = d.status === 'queued' || d.status === 'running';
    var full = fullReport(d);
    var part = full || d.preview;
    if (running && !part && !d.summary) {
      var pg = el('div', 'audit-prog');
      pg.appendChild(el('p', '', 'Проверяем ' + (d.domain || 'сайт') + '...'));
      var bar = el('div', 'audit-bar'); bar.appendChild(el('i')); pg.appendChild(bar);
      out.appendChild(pg);
      return;
    }
    if (d.status === 'failed') {
      out.appendChild(el('p', 'audit-msg err', 'Проверка не завершилась' + (d.error && d.error.code === 'timeout' ? ': сайт отвечал слишком долго.' : '.') + ' Попробуйте еще раз позже.'));
      return;
    }
    if (!part && !d.summary) { out.appendChild(el('p', 'audit-msg err', 'Отчет пока пуст. Попробуйте еще раз.')); return; }
    var t = (part && part.totals) || {};
    var rep = el('div', 'arep');
    var head = el('div', 'arep-h');
    head.appendChild(el('b', '', 'Диагностика SEO и GEO: ' + (d.domain || '')));
    head.appendChild(el('span', '', d.checked_at ? 'Проверено ' + when(d.checked_at) : 'Время проверки: нет данных'));
    rep.appendChild(head);
    if (d.site_status && d.site_status !== 'ok') {
      var why = { unavailable: 'Сайт не открылся у нашего робота.', bot_check: 'Сайт показал роботу проверку «вы не робот», часть данных недоступна.', bad_response: 'Сайт ответил ошибкой.' }[d.site_status];
      if (why) rep.appendChild(el('p', 'arep-warn', why));
    }
    if (running && pr) {
      var line = el('div', 'arep-run');
      var txt = pr.stage === 'pages' && num(pr.pages_checked) ? 'Проверяем страницы: ' + pr.pages_checked + (num(pr.pages_total) ? ' из ' + pr.pages_total : '') : 'Проверяем сайт...';
      line.appendChild(el('span', '', txt));
      var b2 = el('div', 'audit-bar'); b2.appendChild(el('i')); line.appendChild(b2);
      rep.appendChild(line);
    }

    var sm = d.summary;
    if (sm) {
      var sc = el('div', 'arep-scores');
      function card(cls, value, label) {
        var c = el('div', cls);
        c.appendChild(el('b', '', value));
        c.appendChild(el('span', '', label));
        sc.appendChild(c);
        return c;
      }
      var seo = sm.scores && sm.scores.seo, geo = sm.scores && sm.scores.geo;
      card('sc-g', seo && num(seo.value) ? String(seo.value) : 'нет данных', 'Оценка SEO из 100' + (running && seo && seo.basis === 'site' ? ', пока без страниц' : ''));
      card('sc-g', geo && num(geo.value) ? String(geo.value) : 'нет данных', 'Готовность к нейросетям (GEO) из 100');
      var ct = sm.counts || {};
      card('sc-e', num(ct.errors) ? String(ct.errors) : 'нет данных', plural(ct.errors || 0, 'ошибка', 'ошибки', 'ошибок'));
      card('sc-w', num(ct.warnings) ? String(ct.warnings) : 'нет данных', plural(ct.warnings || 0, 'предупреждение', 'предупреждения', 'предупреждений'));
      rep.appendChild(sc);
      var ex = [];
      [['SEO', seo], ['GEO', geo]].forEach(function (x) { if (x[1] && x[1].explain && x[1].explain.length) ex.push(x[0] + ': ' + x[1].explain.join('; ')); });
      if (sm.note || ex.length) {
        var nt = el('details', 'arep-note');
        nt.appendChild(el('summary', '', (sm.note ? String(sm.note).replace(/[.\s]+$/, '') + '.' : 'Из чего сложена оценка') + (running && !sm.final ? ' Уточнится после проверки страниц.' : '')));
        ex.forEach(function (x) { nt.appendChild(el('p', '', x)); });
        rep.appendChild(nt);
      }
      if (sm.top_problems && sm.top_problems.length) {
        var top = el('div', 'arep-top');
        top.appendChild(el('b', '', 'Главное, что мешает'));
        var ol = el('ol');
        sm.top_problems.slice(0, 3).forEach(function (p) {
          // название проверки сайта говорит, как должно быть («Главная не закрыта»), а ее итог, что не так
          var check = part && part.checks ? part.checks.filter(function (c) { return c.id === p.id; })[0] : null;
          ol.appendChild(el('li', '', (check && check.summary) || p.title || ''));
        });
        top.appendChild(ol);
        rep.appendChild(top);
      }
    }

    if (!sm && part && num(t.problems)) {
      var one = el('div', 'arep-top');
      one.appendChild(el('b', '', t.problems + ' ' + plural(t.problems, 'проблема найдена', 'проблемы найдены', 'проблем найдено')));
      rep.appendChild(one);
    }
    // Публикации: вывод виден всем, таблицу площадок сервер отдает только после контакта.
    var pub = d.publications;
    if (pub && pub.title) {
      section(rep, 'Публикации', '');
      var said = el('div', 'arep-pub');
      said.appendChild(el('b', '', pub.title));
      said.appendChild(el('p', '', pub.text || ''));
      if (full && pub.places && pub.places.length) {
        var tb = el('table'), hr = el('tr');
        ['Площадка', 'Сейчас за 30 дней', 'Добавим за 30 дней'].forEach(function (name) { var th = el('th', '', name); th.setAttribute('scope', 'col'); hr.appendChild(th); });
        tb.appendChild(hr);
        pub.places.forEach(function (x) {
          var tr = el('tr');
          [x.name, x.now, x.add].forEach(function (v) { tr.appendChild(el('td', '', v || '')); });
          tb.appendChild(tr);
        });
        said.appendChild(tb);
        if (pub.note) said.appendChild(el('p', '', pub.note));
      }
      rep.appendChild(said);
    }
    var hiddenChecks = 0;
    if (part) {
      var groups = t.groups || {};
      var checks = part.checks || [];
      GROUPS.forEach(function (g) {
        var list = checks.filter(function (c) { return groupOf(c) === g[0]; });
        var pend = full && full.pending ? full.pending.filter(function (c) { return groupOf(c) === g[0]; }) : [];
        var gt = groups[g[0]] || {};
        if (!full && num(gt.checks)) hiddenChecks += Math.max(0, gt.checks - list.length);
        if (!list.length && !pend.length) return;
        var note = !full && num(gt.checks) ? list.length + ' из ' + gt.checks + ' ' + plural(gt.checks, 'проверки', 'проверок', 'проверок') : '';
        section(rep, g[1], note);
        var ul = el('ul', 'arep-list');
        list.forEach(function (c) { ul.appendChild(checkRow(c, !!full)); });
        pend.forEach(function (c) { ul.appendChild(checkRow({ title: c.title, status: 'preparing', summary: 'Готовится, допишем в отчет.' }, false)); });
        rep.appendChild(ul);
      });
      if (!full && !num((groups.geo || {}).checks) && !num((groups.site || {}).checks) && num(t.hidden)) hiddenChecks = t.hidden;
    }

    var pages = d.pages, hiddenPages = 0;
    if (pages) {
      var pnote = num(pages.checked) ? (pages.scope === 'first_10' ? 'первые ' + pages.checked : pages.checked) + (num(pages.total) ? ' из ' + pages.total + ' ' + plural(pages.total, 'страницы', 'страниц', 'страниц') : ' ' + plural(pages.checked, 'страница', 'страницы', 'страниц')) : '';
      section(rep, 'SEO по страницам', pnote);
      var pl = el('ul', 'arep-list');
      (pages.issues || []).forEach(function (is) {
        var row = checkRow({ title: is.title, status: 'problem', severity: is.severity, summary: full && is.pages && is.pages.length ? is.pages.slice(0, 5).join('; ') + (is.pages.length > 5 ? ' и еще ' + (is.pages.length - 5) : '') : '', fix: is.fix }, full,
          num(is.count) ? is.count + ' ' + plural(is.count, 'страница', 'страницы', 'страниц') : '');
        pl.appendChild(row);
      });
      if (!(pages.issues || []).length) pl.appendChild(pages.checked > 0 ? checkRow({ title: 'Проблем на проверенных страницах не найдено', status: 'ok' }, false) : checkRow({ title: 'Страницы: нет данных', status: 'no_data', summary: running ? 'Проверяем...' : 'Страницы проверить не удалось.' }, false));
      rep.appendChild(pl);
      if (pages.scope === 'first_10' && num(pages.total) && num(pages.checked)) hiddenPages = Math.max(0, pages.total - pages.checked);
    }

    if (!full && d.status === 'done') {
      var lock = el('div', 'arep-lock');
      var ghost = el('ul', 'arep-ghost');
      ghost.setAttribute('aria-hidden', 'true');
      for (var g = 0; g < 3; g++) ghost.appendChild(el('li'));
      lock.appendChild(ghost);
      var cardL = el('div', 'arep-lock-c');
      var parts = [];
      if (hiddenChecks) parts.push(hiddenChecks + ' ' + plural(hiddenChecks, 'проверка', 'проверки', 'проверок'));
      if (hiddenPages) parts.push(hiddenPages + ' ' + plural(hiddenPages, 'страница', 'страницы', 'страниц'));
      cardL.appendChild(el('b', '', parts.length ? 'Еще ' + parts.join(' и ') + ', что исправить на сайте' : 'Полный отчет по сайту'));
      if (acceptsLead(state, d)) {
        cardL.appendChild(el('span', '', 'Оставьте телефон или имя в Telegram, чтобы получить полный отчет в PDF.'));
        var get = el('button', 'btn btn-accent', 'Получить полный отчет');
        get.type = 'button';
        get.setAttribute('data-act', 'get-full');
        get.addEventListener('click', function () { openLead(state); });
        cardL.appendChild(get);
      } else if (form.getAttribute('data-consent') && d.lead && d.lead.open) {
        cardL.appendChild(el('span', '', consentNotice(state, d)));
      } else { // сервер контакты не принимает: письмо отправляет сам посетитель
        cardL.appendChild(el('span', '', 'Напишите нам на ' + state.mail + ': пришлем полный отчет бесплатно.'));
        var write = el('a', 'btn btn-accent ym-disable-tracklink', 'Запросить полный отчет');
        write.setAttribute('data-act', 'write');
        write.href = 'mailto:' + state.mail + '?subject=' + encodeURIComponent('Полный отчет по сайту') +
          '&body=' + encodeURIComponent('Пришлите, пожалуйста, полный отчет по сайту: ' + (d.domain || ''));
        cardL.appendChild(write);
      }
      lock.appendChild(cardL);
      rep.appendChild(lock);
    }
    var acts = el('div', 'arep-acts');
    if (d.status === 'done' && d.pdf_url === auditPath(state) + '/pdf') {
      var a = el('button', 'btn btn-ghost ym-disable-tracklink', full ? 'Скачать полный PDF' : 'Скачать предварительный PDF');
      a.setAttribute('data-act', 'pdf');
      a.type = 'button';
      a.disabled = !!state.downloading;
      a.addEventListener('click', function () { downloadPdf(state, a, full ? 'full' : 'preview'); });
      acts.appendChild(a);
    }
    // Привязка отчета к кабинету (Issue #203, #284, docs/CABINET.md раздел 4а): в адрес кабинета уходит не ключ отчета, а
    // одноразовый токен на 10 минут, его сервер выдает по ключу в момент нажатия (POST /public/audit/{key}/claim-token).
    // Токен идет во фрагмент (#audit=): фрагмент браузер не отправляет на сервер и в журналы; кабинет убирает его из адреса
    // сразу. Ключ отчета в адрес не попадает ни до, ни после нажатия. Вкладку открываем сразу по клику (иначе браузер
    // заблокирует окно), адрес ей задаем после ответа сервера; opener обнуляем: кабинет не получает доступа к странице отчета.
    var app = form.getAttribute('data-app') || '', cabNote = null;
    if (!running && d.status === 'done' && /^https:\/\/[a-z0-9.-]+\.[a-z]{2,}$/.test(app) && /^[A-Za-z0-9_-]{43}$/.test(state.key || '')) {
      // ym-disable-tracklink: счетчик Метрики (trackLinks) не должен получить адрес кабинета со значением привязки как внешний переход.
      var cab = el('a', 'btn btn-ghost ym-disable-tracklink', 'Уже есть кабинет? Сохранить отчет в нем');
      cab.setAttribute('data-act', 'cabinet');
      cab.href = app + '/login'; // без JavaScript: просто вход в кабинет, отчет можно привязать там по ссылке или ключу
      cab.rel = 'noopener noreferrer';
      cab.addEventListener('click', function (ev) {
        ev.preventDefault();
        if (cab.getAttribute('aria-disabled') === 'true') return; // двойной клик: второй токен отозвал бы первый
        cab.setAttribute('aria-disabled', 'true');
        var w = null;
        try { w = window.open('about:blank', '_blank'); if (w) w.opener = null; } catch (e) { w = null; }
        cabMsg.textContent = '';
        // срок ожидания 15 секунд: зависший сервер не оставляет кнопку заблокированной до сетевого таймаута браузера
        var ac = typeof AbortController === 'function' ? new AbortController() : null, timer = ac ? setTimeout(function () { ac.abort(); }, 15000) : 0;
        call(state.api, 'POST', '/public/audit/' + encodeURIComponent(state.key) + '/claim-token', null, ac && ac.signal).then(function (res) {
          clearTimeout(timer);
          var t = res.body && res.body.token;
          if (res.status !== 200 || typeof t !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(t)) throw new Error('token');
          var url = app + '/login#audit=' + t;
          if (w && !w.closed) w.location.replace(url); else window.location.assign(url);
          setTimeout(function () { cab.removeAttribute('aria-disabled'); }, 3000); // повторное нажатие позже выдаст новый токен
        }).catch(function () {
          clearTimeout(timer);
          cab.removeAttribute('aria-disabled');
          if (w && !w.closed) w.close();
          cabMsg.textContent = 'Не получилось открыть кабинет. Попробуйте еще раз или привяжите отчет в кабинете по ссылке на отчет.';
        });
      });
      acts.appendChild(cab);
      cabNote = el('p', 'small muted arep-cab-note', 'Бесплатный аудит доступен без кабинета.');
      var cabMsg = el('p', 'audit-msg err'); cabMsg.setAttribute('role', 'status'); cabNote.appendChild(cabMsg);
    }
    if (acts.childNodes.length) rep.appendChild(acts);
    if (cabNote) rep.appendChild(cabNote);
    out.appendChild(rep);
    if (refocus) { var f = out.querySelector('[data-act="' + refocus + '"]'); if (f) f.focus({ preventScroll: true }); }
  }

  function closeLead(state) {
    if (dlg && dlg._state === state && dlg.open) dlg.close();
  }

  function applyReport(state, data) {
    var old = state.data;
    state.data = data;
    state.ready = data.status === 'done';
    if (!acceptsLead(state, data)) closeLead(state);
    if (JSON.stringify(old) !== JSON.stringify(data)) render(state);
    if (fullReport(old) && !fullReport(data)) {
      state.say('Полный отчет больше недоступен. Ниже открытая часть.', 'info');
    } else if (old && !fullReport(old) && fullReport(data)) {
      state.say('Полный PDF доступен для скачивания.', 'ok');
    } else if (acceptsLead(state, old) && !acceptsLead(state, data) && !fullReport(data)) {
      state.say(consentNotice(state, data), 'info');
    }
  }

  function invalidateRefresh(state) {
    state.revision++;
    state.refreshing = null;
  }

  function clearReport(state) {
    invalidateRefresh(state);
    state.data = null;
    closeLead(state);
    var out = state.form.querySelector('.audit-out');
    out.hidden = true;
    out.textContent = '';
  }

  function reportMissing(state) {
    clearReport(state);
    state.ready = false;
    forget(state.key);
    state.say('Отчет больше недоступен. Запустите проверку заново.', 'info');
  }

  function refreshReport(state) {
    if (state !== active || state.submitting) return Promise.resolve(false);
    if (state.refreshing) return state.refreshing;
    var revision = state.revision;
    var ac = typeof AbortController === 'function' ? new AbortController() : null;
    var timer = ac ? setTimeout(function () { ac.abort(); }, 10000) : 0;
    var pending = call(state.api, 'GET', auditPath(state), null, ac && ac.signal).then(function (res) {
      if (state !== active || revision !== state.revision) return false;
      if (res.status === 404) { reportMissing(state); return false; }
      if (res.status !== 200 || res.body.key !== state.key) return false;
      applyReport(state, res.body);
      return true;
    }).catch(function () { return false; }).then(function (ok) {
      clearTimeout(timer);
      if (state.refreshing === pending) state.refreshing = null;
      return ok;
    });
    state.refreshing = pending;
    return pending;
  }

  function downloadPdf(state, button, scope) {
    if (state !== active || state.downloading) return;
    state.downloading = button.disabled = true;
    var revision = state.revision;
    fetch(state.api + auditPath(state) + '/pdf?scope=' + scope, { credentials: 'omit' }).then(function (response) {
      if (state !== active) return;
      if (response.status === 404) { reportMissing(state); return; }
      if (response.status === 409) {
        clearReport(state);
        state.say(scope === 'full' ? 'Полный отчет больше недоступен. Уточняем, какая часть доступна.' :
          'Отчет пока нельзя скачать. Уточняем состояние проверки.', 'info');
        return refreshReport(state).then(function (ok) {
          if (state !== active || !state.ready) return;
          if (!ok) {
            state.say('Не удалось обновить отчет. Попробуйте позже.', 'err');
          } else if (scope === 'full') {
            state.say(fullReport(state.data) ? 'Полный PDF снова доступен для скачивания.' :
              'Полный отчет больше недоступен. Можно скачать предварительный PDF.', 'info');
          }
        });
      }
      if (response.status === 429) { state.say('Слишком много скачиваний. Попробуйте позже.', 'err'); return; }
      if (!response.ok || !/^application\/pdf(?:;|$)/i.test(response.headers.get('Content-Type') || '')) throw new Error('pdf');
      return response.blob().then(function (blob) {
        if (state !== active || revision !== state.revision || !state.data ||
            (scope === 'full' && !fullReport(state.data))) return;
        // Адрес API с ключом не попадает в разметку и не передается счетчику переходов.
        var link = el('a', 'ym-disable-tracklink');
        var file = URL.createObjectURL(blob);
        link.href = file;
        var domain = (state.domain || 'site').replace(/[^a-z0-9.-]/gi, '_');
        link.download = 'echo-ai-audit-' + domain + '-' + scope + '.pdf';
        link.hidden = true;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(function () { URL.revokeObjectURL(file); }, 30000);
      });
    }).catch(function () {
      if (state === active) state.say('Не удалось скачать PDF. Попробуйте позже.', 'err');
    }).then(function () {
      state.downloading = button.disabled = false;
      if (state === active) {
        var current = state.form.querySelector('[data-act=pdf]');
        if (current) current.disabled = false;
      }
    });
  }

  function refreshVisibleReport() {
    if (!document.hidden && active && active.ready) void refreshReport(active);
  }
  document.addEventListener('visibilitychange', refreshVisibleReport);
  window.addEventListener('pageshow', function (event) { if (event.persisted) refreshVisibleReport(); });
  setInterval(refreshVisibleReport, 60000);

  function poll(state, started) {
    call(state.api, 'GET', auditPath(state)).then(function (res) {
      if (state !== active) return;
      if (res.status === 404) { reportMissing(state); state.done(); return; }
      if (res.status !== 200) { state.say(errText(res, state.mail), 'err'); state.done(); return; }
      applyReport(state, res.body);
      if (res.body.status === 'queued' || res.body.status === 'running') {
        if (Date.now() - started > 240000) { state.say('Сайт проверяется дольше обычного. Обновите страницу через минуту, отчет сохранится.', 'info'); state.done(); return; }
        setTimeout(function () { poll(state, started); }, Math.min(Math.max(+res.body.poll_after_ms || 1500, 500), 5000));
      } else { state.say('', ''); state.done(); }
    }).catch(function () { if (state === active) { state.say('Нет связи с сервером. Попробуйте позже.', 'err'); state.done(); } });
  }

  function startState(form, key, domain) {
    var msg = form.querySelector('.audit-msg');
    var btn = form.querySelector('button[type=submit]');
    if (active) {
      closeLead(active);
      if (active.form !== form) active.done();
    }
    var st = {
      form: form, api: form.getAttribute('data-api'), mail: form.getAttribute('data-mail') || '', key: key, domain: domain, data: null,
      revision: 0,
      say: function (text, kind) { msg.textContent = text; msg.className = 'audit-msg' + (kind ? ' ' + kind : ''); },
      done: function () { btn.disabled = false; },
    };
    Array.prototype.forEach.call(document.querySelectorAll('form.audit .audit-out'), function (o) { if (o.parentNode !== form) { o.hidden = true; o.textContent = ''; } });
    active = st;
    return st;
  }

  Array.prototype.forEach.call(document.querySelectorAll('form.audit'), function (form) {
    var input = form.querySelector('input[data-f=url]');
    var msg = form.querySelector('.audit-msg');
    var btn = form.querySelector('button[type=submit]');
    var api = form.getAttribute('data-api') || '';
    var mail = form.getAttribute('data-mail') || '';
    form.noValidate = true;
    function say(text, kind) { msg.textContent = text; msg.className = 'audit-msg' + (kind ? ' ' + kind : ''); }
    input.addEventListener('input', function () { if (msg.className.indexOf('err') !== -1) say('', ''); });

    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var value = input.value.trim();
      if (!SITE_RE.test(value)) { say('Проверьте адрес сайта: нужен вид vash-sait.ru.', 'err'); input.focus(); return; }
      if (!api) {
        // Сервер проверки не подключен: сами ничего не отправляем, письмо отправляет посетитель.
        location.href = 'mailto:' + mail + '?subject=' + encodeURIComponent('Бесплатный аудит сайта') +
          '&body=' + encodeURIComponent('Проверьте, пожалуйста, сайт: ' + value);
        say('Отправьте письмо, которое открылось. Не открылось: напишите адрес сайта на ' + mail + '.', 'info');
        return;
      }
      btn.disabled = true;
      say('Запускаем проверку...', '');
      call(api, 'POST', '/public/audit', { url: value, page: fromPage() }).then(function (res) {
        if ((res.status !== 200 && res.status !== 202) || !res.body.key) { say(errText(res, mail), 'err'); btn.disabled = false; return; }
        save(res.body.key, res.body.domain);
        var st = startState(form, res.body.key, res.body.domain);
        applyReport(st, res.body);
        if (res.body.status === 'done' || res.body.status === 'failed') { say('', ''); btn.disabled = false; }
        else setTimeout(function () { poll(st, Date.now()); }, Math.min(Math.max(+res.body.poll_after_ms || 1500, 500), 5000));
      }).catch(function () { say('Нет связи с сервером. Попробуйте позже.', 'err'); btn.disabled = false; });
    });
  });

  // Прошлый отчет из этого браузера: показываем в первой форме по ссылке, без автоматического запроса.
  (function () {
    var first = document.querySelector('form.audit[data-api]:not([data-api=""])');
    var prev = load();
    if (!first || !prev) return;
    var note = first.querySelector('.audit-note');
    var link = el('button', 'link-btn', 'Показать прошлый отчет' + (prev.domain ? ' по ' + prev.domain : ''));
    link.type = 'button';
    link.addEventListener('click', function () {
      link.remove();
      first.querySelector('button[type=submit]').disabled = true;
      poll(startState(first, prev.key, prev.domain), Date.now());
    });
    note.appendChild(document.createTextNode(' '));
    note.appendChild(link);
  })();

  // Контакт отправляется только после явного согласия (документ /soglasie/).
  function normPhone(value) {
    var digits = value.replace(/[\s().-]/g, '');
    if (/^8\d{10}$/.test(digits)) digits = '+7' + digits.slice(1);
    else if (/^\d{10}$/.test(digits)) digits = '+7' + digits;
    else if (digits.charAt(0) !== '+') digits = '+' + digits;
    if (digits.indexOf('+7') === 0 && digits.length !== 12) return '';
    return /^\+[1-9]\d{9,14}$/.test(digits) ? digits : '';
  }
  // Буква, @ или _: это имя в Telegram, иначе номер. Десять цифр подряд в имени: это номер с опечаткой. Правила те же, что на сервере (audit_service.normalize_contact).
  function readContact(raw) {
    var value = raw.trim();
    if (!/[a-zа-я@_]/i.test(value)) return { kind: 'phone', value: normPhone(value) };
    var name = value.replace(/^(https?:\/\/)?(t\.me|telegram\.me)\//i, '').replace(/^@+/, '').replace(/\/+$/, '');
    return { kind: 'telegram', value: /^[A-Za-z][A-Za-z0-9_]{4,31}$/.test(name) && !/\d{10}/.test(name) ? '@' + name : '' };
  }
  function openLead(state) {
    if (!dlg || typeof dlg.showModal !== 'function' || dlg.open) return;
    void refreshReport(state).then(function (ok) {
      if (state !== active || dlg.open) return;
      if (!ok) {
        if (state.data) state.say('Не удалось проверить, принимаются ли заявки. Попробуйте позже.', 'err');
        return;
      }
      if (!acceptsLead(state, state.data)) return;
      dlg._state = state;
      dlg.querySelector('#lead-h').textContent = 'Полный отчет' + (state.data.domain ? ' по ' + state.data.domain : '');
      dlg.showModal();
    });
  }
  if (dlg) {
    var lf = dlg.querySelector('form');
    var lmsg = lf.querySelector('.audit-msg');
    var contact = lf.querySelector('[data-f=contact]');
    var agree = lf.querySelector('[data-f=consent]');
    var mail = lf.querySelector('[data-f=mail]');
    var news = lf.querySelector('[data-f=news]');
    var send = lf.querySelector('[data-act=send]');
    function lsay(t, k) { lmsg.textContent = t; lmsg.className = 'audit-msg' + (k ? ' ' + k : ''); }
    dlg.addEventListener('close', function () {
      dlg._state = null;
      lf.reset();
      lsay('', '');
    });
    lf.querySelector('[data-act=close]').addEventListener('click', function () { dlg.close(); });
    lf.addEventListener('submit', function (e) {
      e.preventDefault();
      if (send.disabled) return;
      var st = dlg._state;
      if (!st || st !== active || !acceptsLead(st, st.data)) { dlg.close(); return; }
      var lead = readContact(contact.value);
      if (!lead.value) { lsay('Введите полный номер, например +7 999 123-45-67, или имя в Telegram, например @imya.', 'err'); contact.focus(); return; }
      var address = mail.value.trim(), wantsNews = Boolean(address && news.checked);
      if (address && !/^[^\s@,;:<>()]+@[^\s@,;:<>()]+\.[^\s@.,;:<>()]{2,}$/.test(address)) { lsay('Проверьте адрес почты, например imya@sait.ru. Или оставьте поле пустым.', 'err'); mail.focus(); return; }
      if (!agree.checked) { lsay('Отметьте согласие на обработку персональных данных.', 'err'); agree.focus(); return; }
      send.disabled = true;
      st.submitting = true;
      invalidateRefresh(st);
      lsay('Отправляем...', '');
      var body = { contact: lead, consent: { version: st.form.getAttribute('data-consent') } };
      if (address) body.mail = { address: address, news: wantsNews, news_version: wantsNews ? news.getAttribute('data-version') : null };
      call(st.api, 'POST', auditPath(st) + '/lead', body).then(function (res) {
        st.submitting = false;
        if (st !== active) return;
        if (res.status === 404) { reportMissing(st); return; }
        if (res.status === 200 && res.body.key === st.key && fullReport(res.body)) {
          applyReport(st, res.body);
          st.say('Заявка принята. Скачайте полный PDF. ' + (!address ? 'Если нужен другой способ отправки, менеджер уточнит его, когда свяжется с вами.' :
            'Ссылку на него отправим и на почту. Если письмо не придет, отчет можно скачать здесь.' + (wantsNews ? ' Чтобы получать советы и предложения, нажмите в письме «Подтвердить».' : '')), 'ok');
          var out = st.form.querySelector('.audit-out');
          var pdf = out.querySelector('[data-act=pdf]');
          if (pdf) pdf.focus();
          return;
        }
        var code = res.body && res.body.error;
        if (code === 'consent_version_mismatch' || code === 'leads_disabled') {
          applyReport(st, Object.assign({}, st.data, { lead: { open: false } }));
          st.say(code === 'consent_version_mismatch' ? 'Текст согласия обновился. Обновите страницу и отметьте согласие снова.' :
            'Прием заявок временно выключен.', 'info');
          return refreshReport(st);
        }
        if (code === 'already_processed') {
          closeLead(st);
          st.say('Заявка уже принята. Уточняем, какая часть отчета доступна.', 'info');
          return refreshReport(st);
        }
        if (dlg._state === st && dlg.open) lsay(code === 'bad_contact' ? 'Проверьте номер или имя в Telegram.' :
          code === 'bad_mail' ? 'Проверьте адрес почты. Или оставьте поле пустым.' :
          res.status === 429 ? 'Слишком много попыток. Попробуйте позже.' : 'Не получилось отправить. Попробуйте позже.', 'err');
      }).catch(function () {
        if (dlg._state === st && dlg.open) lsay('Нет связи с сервером. Попробуйте позже.', 'err');
      }).then(function () { st.submitting = false; send.disabled = false; });
    });
  }
})();
