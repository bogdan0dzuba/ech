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
  function forget() { try { localStorage.removeItem(STORE); } catch (e) { /* нет доступа */ } }

  function call(api, method, path, body) {
    var opt = { method: method, credentials: 'omit', headers: {} };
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

  function statusIcon(st) {
    var i = el('i', 'ar-ico ar-i-' + st, st === 'ok' ? '✓' : st === 'problem' ? '!' : '?');
    i.setAttribute('aria-hidden', 'true');
    return i;
  }
  function checkRow(c, withFix) {
    var li = el('li', 'ar-row ar-' + c.status);
    li.appendChild(statusIcon(c.status));
    var box = el('div');
    box.appendChild(el('b', '', c.title || ''));
    var label = c.status === 'ok' ? 'В порядке' : c.status === 'problem' ? 'Проблема' : 'Нет данных';
    box.appendChild(el('span', 'sr', ' ' + label + '. '));
    if (c.summary) box.appendChild(el('small', '', c.summary));
    if (withFix && c.detail) box.appendChild(el('small', 'ar-detail', c.detail));
    if (withFix && c.fix) box.appendChild(el('small', 'ar-fix', 'Что сделать: ' + c.fix));
    li.appendChild(box);
    return li;
  }

  function render(state) {
    var form = state.form, d = state.data, out = form.querySelector('.audit-out');
    out.textContent = '';
    out.hidden = false;
    if (d.status === 'queued' || d.status === 'running') {
      var pr = el('div', 'audit-prog');
      pr.appendChild(el('p', '', 'Проверяем ' + (d.domain || 'сайт') + '...'));
      var bar = el('div', 'audit-bar'); bar.appendChild(el('i')); pr.appendChild(bar);
      out.appendChild(pr);
      return;
    }
    if (d.status === 'failed') {
      out.appendChild(el('p', 'audit-msg err', 'Проверка не завершилась' + (d.error && d.error.code === 'timeout' ? ': сайт отвечал слишком долго.' : '.') + ' Попробуйте еще раз позже.'));
      return;
    }
    var full = d.full && !d.locked ? d.full : null;
    var part = full || d.preview;
    if (!part) { out.appendChild(el('p', 'audit-msg err', 'Отчет пока пуст. Попробуйте еще раз.')); return; }
    var t = part.totals || {};
    var rep = el('div', 'arep');
    var head = el('div', 'arep-h');
    head.appendChild(el('b', '', 'Аудит ' + (d.domain || '')));
    head.appendChild(el('span', '', d.checked_at ? 'Проверено ' + when(d.checked_at) : 'Время проверки: нет данных'));
    rep.appendChild(head);
    if (d.site_status && d.site_status !== 'ok') {
      var why = { unavailable: 'Сайт не открылся у нашего робота.', bot_check: 'Сайт показал роботу проверку «вы не робот», часть данных недоступна.', bad_response: 'Сайт ответил ошибкой.' }[d.site_status];
      if (why) rep.appendChild(el('p', 'arep-warn', why));
    }
    if (typeof t.problems === 'number') {
      var sc = el('div', 'arep-score');
      sc.appendChild(el('b', '', String(t.problems)));
      var more = !full && t.hidden ? (typeof t.shown === 'number' ? ' Ниже ' + t.shown + ' ' + plural(t.shown, 'проверка', 'проверки', 'проверок') + ',' : '') + ' еще ' + t.hidden + ' в полном отчете.' : '';
      sc.appendChild(el('p', '', plural(t.problems, 'проблема найдена.', 'проблемы найдены.', 'проблем найдено.') + more));
      rep.appendChild(sc);
    }
    var ul = el('ul', 'arep-list');
    (part.checks || []).forEach(function (c) { ul.appendChild(checkRow(c, !!full)); });
    rep.appendChild(ul);

    var api = form.getAttribute('data-api');
    var consent = form.getAttribute('data-consent') || '';
    var leadOpen = !!(d.lead && d.lead.open && dlg && consent && d.lead.consent_version === consent);
    if (!full && t.hidden) {
      var lock = el('div', 'arep-lock');
      var ghost = el('ul', 'arep-ghost');
      ghost.setAttribute('aria-hidden', 'true');
      for (var g = 0; g < 3; g++) ghost.appendChild(el('li'));
      lock.appendChild(ghost);
      var card = el('div', 'arep-lock-c');
      card.appendChild(el('b', '', 'Еще ' + t.hidden + ' ' + plural(t.hidden, 'проверка', 'проверки', 'проверок') + ' и что исправить'));
      if (leadOpen) {
        card.appendChild(el('span', '', 'Оставьте Telegram или телефон, пришлем полный отчет.'));
        var get = el('button', 'btn btn-accent', 'Получить полный отчет');
        get.type = 'button';
        get.addEventListener('click', function () { openLead(state); });
        card.appendChild(get);
      } else {
        var mail = form.getAttribute('data-mail');
        card.appendChild(el('span', '', 'Полный отчет можно будет получить здесь в ближайшее время.' + (mail ? ' Пока напишите на ' + mail + ', пришлем вручную.' : '')));
      }
      lock.appendChild(card);
      rep.appendChild(lock);
    }
    var acts = el('div', 'arep-acts');
    if (d.pdf_url && /^\/public\/audit\/[A-Za-z0-9_-]+\/pdf$/.test(d.pdf_url)) {
      var a = el('a', 'btn btn-ghost', full ? 'Скачать полный отчет PDF' : 'Скачать эту часть PDF');
      a.href = api + d.pdf_url;
      a.setAttribute('download', '');
      a.target = '_blank'; // другой домен: download может не сработать, страница с отчетом не должна закрываться
      a.rel = 'noopener';
      if (!full && leadOpen) a.addEventListener('click', function () { setTimeout(function () { openLead(state); }, 600); });
      acts.appendChild(a);
    }
    rep.appendChild(acts);
    out.appendChild(rep);
  }

  function poll(state, started) {
    call(state.api, 'GET', '/public/audit/' + encodeURIComponent(state.key)).then(function (res) {
      if (state !== active) return;
      if (res.status !== 200) { if (res.status === 404) forget(); state.say(errText(res, state.mail), 'err'); state.done(); return; }
      state.data = res.body;
      render(state);
      if (res.body.status === 'queued' || res.body.status === 'running') {
        if (Date.now() - started > 40000) { state.say('Сайт проверяется дольше обычного. Обновите страницу через минуту, отчет сохранится.', 'info'); state.done(); return; }
        setTimeout(function () { poll(state, started); }, Math.min(Math.max(+res.body.poll_after_ms || 1500, 500), 5000));
      } else { state.say('', ''); state.done(); }
    }).catch(function () { if (state === active) { state.say('Нет связи с сервером. Попробуйте позже.', 'err'); state.done(); } });
  }

  function startState(form, key, domain) {
    var msg = form.querySelector('.audit-msg');
    var btn = form.querySelector('button[type=submit]');
    if (active && active.form !== form) active.done();
    var st = {
      form: form, api: form.getAttribute('data-api'), mail: form.getAttribute('data-mail') || '', key: key, domain: domain, data: null,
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
        // Сервер проверки еще не подключен: ничего не отправляем и честно говорим об этом.
        say('Проверка сайта прямо на странице откроется в ближайшее время. Сейчас мы ничего не отправили.' + (mail ? ' Можно написать на ' + mail + ', проверим вручную.' : ''), 'info');
        return;
      }
      btn.disabled = true;
      say('Запускаем проверку...', '');
      call(api, 'POST', '/public/audit', { url: value }).then(function (res) {
        if ((res.status !== 200 && res.status !== 202) || !res.body.key) { say(errText(res, mail), 'err'); btn.disabled = false; return; }
        save(res.body.key, res.body.domain);
        var st = startState(form, res.body.key, res.body.domain);
        st.data = res.body;
        render(st);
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

  // Окно «Полный отчет»: Telegram или телефон + согласие (отдельный документ /soglasie/).
  function normContact(kind, v) {
    v = v.trim();
    if (kind === 'telegram') {
      var m = /^(?:https?:\/\/)?(?:t\.me\/|telegram\.me\/)?@?([A-Za-z][A-Za-z0-9_]{4,31})\/?$/.exec(v);
      return m ? '@' + m[1] : '';
    }
    var digits = v.replace(/[\s()\-]/g, '');
    if (/^8\d{10}$/.test(digits)) digits = '+7' + digits.slice(1);
    if (/^7\d{10}$/.test(digits)) digits = '+' + digits;
    return /^\+\d{10,15}$/.test(digits) ? digits : '';
  }
  function openLead(state) {
    if (!dlg || typeof dlg.showModal !== 'function' || dlg.open) return;
    dlg._state = state;
    dlg.querySelector('#lead-h').textContent = 'Полный отчет' + (state.data && state.data.domain ? ' по ' + state.data.domain : '');
    dlg.showModal();
  }
  if (dlg) {
    var lf = dlg.querySelector('form');
    var lmsg = lf.querySelector('.audit-msg');
    var contact = lf.querySelector('[data-f=contact]');
    var agree = lf.querySelector('[data-f=consent]');
    var send = lf.querySelector('[data-act=send]');
    function lsay(t, k) { lmsg.textContent = t; lmsg.className = 'audit-msg' + (k ? ' ' + k : ''); }
    function kind() { var r = lf.querySelector('[data-f=kind]:checked'); return r ? r.value : 'telegram'; }
    function hints() {
      contact.placeholder = kind() === 'phone' ? '+7 999 123-45-67' : '@username или ссылка на Telegram';
      contact.setAttribute('inputmode', kind() === 'phone' ? 'tel' : 'text');
    }
    Array.prototype.forEach.call(lf.querySelectorAll('[data-f=kind]'), function (r) {
      r.name = 'lead-kind'; // группа переключателя; поле в форме method=dialog, в сеть не уходит
      r.addEventListener('change', function () { hints(); lsay('', ''); });
    });
    lf.querySelector('[data-act=close]').addEventListener('click', function () { dlg.close(); });
    lf.addEventListener('submit', function (e) {
      e.preventDefault();
      var st = dlg._state;
      if (!st) { dlg.close(); return; }
      var value = normContact(kind(), contact.value);
      if (!value) { lsay(kind() === 'phone' ? 'Проверьте номер: нужен вид +7 999 123-45-67.' : 'Проверьте Telegram: нужен вид @username.', 'err'); contact.focus(); return; }
      if (!agree.checked) { lsay('Отметьте согласие на обработку персональных данных.', 'err'); agree.focus(); return; }
      send.disabled = true;
      lsay('Отправляем...', '');
      call(st.api, 'POST', '/public/audit/' + encodeURIComponent(st.key) + '/lead', { contact: { kind: kind(), value: value }, consent: { version: st.form.getAttribute('data-consent') } }).then(function (res) {
        if (res.status === 200 && res.body && res.body.key) {
          st.data = res.body;
          lf.reset();
          hints();
          lsay('', '');
          dlg.close();
          render(st);
          st.say('Готово: полный отчет открыт ниже, PDF можно скачать.', 'ok');
          st.form.querySelector('.audit-out').scrollIntoView({ block: 'start' });
          return;
        }
        var code = res.body && res.body.error;
        lsay(code === 'bad_contact' ? 'Проверьте контакт.' : code === 'consent_version_mismatch' ? 'Текст согласия обновился. Обновите страницу и отметьте согласие снова.' : code === 'leads_disabled' ? 'Прием контактов временно выключен. Попробуйте позже.' : res.status === 429 ? 'Слишком много попыток. Попробуйте позже.' : 'Не получилось отправить. Попробуйте позже.', 'err');
      }).catch(function () { lsay('Нет связи с сервером. Попробуйте позже.', 'err'); }).then(function () { send.disabled = false; });
    });
  }
})();
