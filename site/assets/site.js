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

  // Бесплатные почтовые домены: по ним сайт компании не определить, спрашиваем адрес сайта.
  var FREE = ['gmail.com', 'googlemail.com', 'yandex.ru', 'yandex.com', 'yandex.by', 'yandex.kz', 'ya.ru', 'mail.ru', 'bk.ru', 'inbox.ru', 'list.ru', 'internet.ru', 'rambler.ru', 'lenta.ru', 'autorambler.ru', 'myrambler.ru', 'ro.ru', 'icloud.com', 'me.com', 'mac.com', 'outlook.com', 'hotmail.com', 'live.com', 'msn.com', 'yahoo.com', 'proton.me', 'protonmail.com', 'gmx.com', 'gmx.de', 'aol.com', 'zoho.com', 'tut.by', 'ukr.net', 'qip.ru', 'pm.me'];
  // Домен: латиница, кириллица (.рф) или punycode (xn--).
  var EMAIL = /^[^\s@<>"']{1,64}@([a-z0-9\u0430-\u044f\u0451-]+\.)+([a-z\u0430-\u044f\u0451]{2,24}|xn--[a-z0-9-]{2,59})$/i;
  var SITE = /^(https?:\/\/)?([a-z0-9а-я\u0451-]+\.)+[a-zа-я\u04510-9-]{2,24}(\/\S*)?$/i;

  function hostOf(site) {
    return site.replace(/^https?:\/\//i, '').split('/')[0].toLowerCase();
  }

  Array.prototype.forEach.call(document.querySelectorAll('form.audit'), function (form) {
    var email = form.querySelector('input[data-f=email]');
    var siteBox = form.querySelector('.audit-site');
    var site = form.querySelector('input[data-f=site]');
    var consent = form.querySelector('input[data-f=consent]');
    var msg = form.querySelector('.audit-msg');
    var btn = form.querySelector('button[type=submit]');
    var endpoint = form.getAttribute('data-endpoint') || '';
    var mail = form.getAttribute('data-mail') || '';
    form.noValidate = true; // проверяем сами, с понятными сообщениями

    function say(text, kind) { msg.textContent = text; msg.className = 'audit-msg' + (kind ? ' ' + kind : ''); }
    function domainOf(v) { var m = EMAIL.exec(v); return m ? v.split('@')[1].toLowerCase() : ''; }
    function isFree(d) { return FREE.indexOf(d) !== -1; }

    email.addEventListener('input', function () {
      var d = domainOf(email.value.trim());
      var free = !!d && isFree(d);
      siteBox.hidden = !free;
      site.required = free;
      if (msg.className.indexOf('err') !== -1) say('', '');
    });

    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var value = email.value.trim();
      var d = domainOf(value);
      if (!d) { say('Проверьте почту: нужен адрес вида anna@vash-sait.ru.', 'err'); email.focus(); return; }
      var target = d;
      if (isFree(d)) {
        var s = site.value.trim();
        if (!SITE.test(s)) { siteBox.hidden = false; say('Это личная почта. Укажите адрес сайта, который проверить.', 'err'); site.focus(); return; }
        target = hostOf(s);
      }
      if (!consent.checked) { say('Отметьте согласие на обработку почты.', 'err'); consent.focus(); return; }

      if (!endpoint) {
        // Прием заявок на сервере еще не подключен: ничего не отправляем и честно говорим об этом.
        if (mail) {
          say('Прием заявок через сайт откроется в ближайшее время. Пока напишите нам, письмо уже заполнено.', 'info');
          var a = document.createElement('a');
          a.href = 'mailto:' + mail + '?subject=' + encodeURIComponent('Бесплатный аудит: ' + target) + '&body=' + encodeURIComponent('Сайт: ' + target + '\nПочта для аудита: ' + value);
          a.textContent = ' Написать на ' + mail;
          msg.appendChild(a);
        } else {
          say('Прием заявок через сайт откроется в ближайшее время. Сейчас мы ничего не отправили и не сохранили.', 'info');
        }
        return;
      }

      btn.disabled = true;
      say('Отправляем...', '');
      fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: value, site: target, consent: true, page: location.pathname }),
        credentials: 'omit',
      }).then(function (r) {
        if (r.ok) { form.reset(); siteBox.hidden = true; say('Заявка принята. Аудит придет на ' + value + '.', 'ok'); }
        else if (r.status === 429) say('Слишком много заявок с этого адреса. Попробуйте через час.', 'err');
        else say('Не получилось отправить заявку. Попробуйте позже' + (mail ? ' или напишите на ' + mail : '') + '.', 'err');
      }).catch(function () {
        say('Нет связи с сервером. Попробуйте позже' + (mail ? ' или напишите на ' + mail : '') + '.', 'err');
      }).then(function () { btn.disabled = false; });
    });
  });
})();
