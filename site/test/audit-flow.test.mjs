import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const script = readFileSync(new URL('../assets/site.js', import.meta.url), 'utf8');
const key = 'x'.repeat(43);
const api = 'https://api.audit.test';
const reportPath = '/public/audit/' + key;
const consentVersion = '2026-12-10';
const phone = '+79990000001';
const preview = { checks: [{ title: 'Открытые сведения', status: 'ok' }], totals: {} };
const full = { checks: [...preview.checks, { title: 'Закрытые сведения', status: 'problem' }], totals: {} };

function report(opened = false, lead = { open: true, consent_version: consentVersion }) {
  return {
    key, domain: 'example.com', status: 'done', pdf_url: reportPath + '/pdf',
    preview, lead, locked: !opened, full: opened ? full : null,
  };
}

// Достаточная для формы часть браузера. Все запросы проходят через имитацию API.
class Element extends EventTarget {
  constructor(tag, attrs = {}) {
    super();
    this.tag = tag;
    this.attrs = attrs;
    this.childNodes = [];
    this.checked = false;
    this.value = '';
    this.text = '';
  }

  get className() { return this.attrs.class || ''; }
  set className(value) { this.attrs.class = value; }
  get type() { return this.getAttribute('type'); }
  set type(value) { this.setAttribute('type', value); }
  get textContent() { return this.text + this.childNodes.map((child) => child.textContent).join(''); }
  set textContent(value) { this.text = value; this.childNodes = []; }
  getAttribute(name) { return this.attrs[name] ?? null; }
  setAttribute(name, value) { this.attrs[name] = value; }
  appendChild(child) { this.childNodes.push(child); child.parentNode = this; }
  remove() { this.parentNode.childNodes = this.parentNode.childNodes.filter((child) => child !== this); }
  contains(child) { return this.childNodes.some((item) => item === child || item.contains(child)); }

  querySelector(selector) {
    const attr = /^(\w+)?\[([a-z-]+)=("?)([^"\]]+)\3\]$/.exec(selector);
    for (const child of this.childNodes) {
      if (attr && (!attr[1] || child.tag === attr[1]) && child.attrs[attr[2]] === attr[4]) return child;
      if (selector.startsWith('#') && child.attrs.id === selector.slice(1)) return child;
      if (selector.startsWith('.') && child.className.split(' ').includes(selector.slice(1))) return child;
      if (child.tag === selector) return child;
      const nested = child.querySelector(selector);
      if (nested) return nested;
    }
    return null;
  }

  focus() {}
  click() { if (!this.disabled) this.dispatchEvent(new Event('click')); }
  showModal() { this.open = true; }
  close() { this.open = false; this.dispatchEvent(new Event('close')); }
  reset() {
    for (const child of this.childNodes) { child.value = ''; child.checked = false; }
  }
}

function visit(initial = report(), { serverApi = api, consent = consentVersion } = {}) {
  const requests = [];
  const downloads = [];
  const files = new Map();
  const storage = new Map();
  const browser = { report: initial, requests, downloads, storage };
  const body = new Element('body');
  function add(parent, tag, attrs) {
    const element = new Element(tag, attrs);
    parent.appendChild(element);
    return element;
  }
  const form = add(body, 'form', { class: 'audit', 'data-api': serverApi, 'data-mail': 'audit@example.com', 'data-consent': consent });
  const website = add(form, 'input', { 'data-f': 'url' });
  add(form, 'button', { type: 'submit' });
  add(form, 'p', { class: 'audit-note' });
  const notice = add(form, 'p', { class: 'audit-msg' });
  const out = add(form, 'div', { class: 'audit-out' });
  const dialog = add(body, 'dialog', { id: 'lead' });
  const leadForm = add(dialog, 'form');
  add(leadForm, 'h3', { id: 'lead-h' });
  add(leadForm, 'p', { class: 'audit-msg' });
  const input = add(leadForm, 'input', { 'data-f': 'contact' });
  const mail = add(leadForm, 'input', { 'data-f': 'mail' });
  const news = add(leadForm, 'input', { 'data-f': 'news', 'data-version': '2026-12-11' });
  const agree = add(leadForm, 'input', { 'data-f': 'consent' });
  add(leadForm, 'button', { 'data-act': 'send' });
  add(leadForm, 'button', { 'data-act': 'close' });
  const document = Object.assign(new EventTarget(), {
    body, hidden: false,
    documentElement: { classList: { add() {} } },
    getElementById: (id) => body.querySelector('#' + id),
    querySelector: (sel) => sel.startsWith('form.audit') ? form : body.querySelector(sel),
    querySelectorAll: (sel) => sel === 'form.audit' ? [form] : sel === 'form.audit .audit-out' ? [out] : [],
    createTextNode: (text) => Object.assign(new Element('#text'), { textContent: text }),
    createElement(tag) {
      const el = new Element(tag);
      if (tag === 'a') el.addEventListener('click', () => {
        downloads.push({ href: el.href, name: el.download, blob: files.get(el.href), className: el.className });
      });
      return el;
    },
  });
  const window = new EventTarget();
  const location = { href: '' };
  Object.assign(browser, { location, form, website, notice });
  let interval;
  runInNewContext(script, {
    document, window, location, AbortController,
    localStorage: {
      getItem: (name) => storage.get(name), setItem: (name, value) => storage.set(name, value),
      removeItem: (name) => storage.delete(name),
    },
    URL: class extends URL {
      static createObjectURL(blob) { const href = 'blob:audit-test-' + files.size; files.set(href, blob); return href; }
      static revokeObjectURL(href) { files.delete(href); }
    },
    setTimeout() { return 1; }, clearTimeout() {},
    setInterval(callback) { interval = callback; },
    async fetch(inputUrl, options) {
      const url = new URL(inputUrl);
      assert.equal(url.origin, api);
      requests.push({ path: url.pathname, scope: url.searchParams.get('scope'), ...options });
      if (url.pathname === '/public/audit') return Response.json(browser.report);
      if (url.pathname === reportPath && browser.nextRead) {
        const next = browser.nextRead;
        browser.nextRead = null;
        return next;
      }
      if (!browser.report) return Response.json({ error: 'not_found' }, { status: 404 });
      if (url.pathname === reportPath) return Response.json(browser.report);
      if (url.pathname.endsWith('/pdf')) {
        if (browser.nextPdf) {
          const next = browser.nextPdf;
          browser.nextPdf = null;
          return next;
        }
        const scope = url.searchParams.get('scope');
        if (scope === 'full' && browser.report.locked) {
          return Response.json({ error: 'report_locked' }, { status: 409 });
        }
        return new Response('%PDF-' + scope, { headers: { 'Content-Type': 'application/pdf' } });
      }
      assert.equal(url.pathname, reportPath + '/lead');
      const body = JSON.parse(options.body);
      if (browser.refuse) return Response.json({ error: browser.refuse }, { status: 422 });
      if (body.consent.version !== browser.report.lead.consent_version) {
        return Response.json({ error: 'consent_version_mismatch' }, { status: 409 });
      }
      browser.report = report(true);
      return Response.json(browser.report);
    },
  });
  website.value = 'example.com';
  return Object.assign(browser, {
    notice, out, dialog, input, mail, news, agree, document,
    start: () => form.dispatchEvent(new Event('submit', { cancelable: true })),
    tick: () => interval(),
    button: (act) => out.querySelector('[data-act=' + act + ']'),
    submit(contact = phone) {
      input.value = contact;
      agree.checked = true;
      leadForm.dispatchEvent(new Event('submit', { cancelable: true }));
    },
  });
}

const flush = () => new Promise((resolve) => setImmediate(resolve));

async function openForm(browser) {
  browser.start();
  await flush();
  browser.button('get-full').click();
  await flush();
  assert.equal(browser.dialog.open, true);
}

test('с адресом сайта уходит страница, с которой пришли к форме: только путь и только свой сайт', async () => {
  const own = 'https://echo-ai.tech';
  for (const [pathname, referrer, page] of [
    ['/', own + '/prodvizhenie-b2b/?utm_source=x#top', '/prodvizhenie-b2b/'],
    ['/', '', '/'],
    ['/', 'https://yandex.ru/search/?text=x', '/'],
    ['/', 'https://echo-ai.tech.evil.ru/x/', '/'],
    ['/seo-pod-klyuch/', own + '/blog/x/', '/seo-pod-klyuch/'], // форма стоит на самой странице
  ]) {
    const browser = visit();
    Object.assign(browser.location, { origin: own, pathname, search: '?utm_source=y' });
    browser.document.referrer = referrer;
    browser.start();
    await flush();
    const sent = JSON.parse(browser.requests.find((r) => r.path === '/public/audit').body);
    assert.deepEqual([Object.keys(sent), sent.page], [['url', 'page'], page], pathname + ' ' + referrer);
  }
});

test('предварительный и полный файлы запрашиваются отдельно и скачиваются без ключа в ссылке', async () => {
  const browser = visit();
  await openForm(browser);
  browser.dialog.close();
  assert.match(browser.button('pdf').textContent, /предварительный/);
  // В соседней вкладке PDF стал доступен целиком, но эта кнопка запрашивает открытую часть.
  browser.report = report(true);
  browser.button('pdf').click();
  await flush();
  assert.match(browser.downloads[0].name, /-preview\.pdf$/);
  assert.equal(await browser.downloads[0].blob.text(), '%PDF-preview');
  browser.tick();
  await flush();
  assert.match(browser.button('pdf').textContent, /полный/);
  browser.button('pdf').click();
  await flush();
  assert.match(browser.downloads[1].name, /-full\.pdf$/);
  assert.equal(await browser.downloads[1].blob.text(), '%PDF-full');
  for (const download of browser.downloads) {
    assert.match(download.href, /^blob:/);
    assert.ok(!download.href.includes(key));
    assert.match(download.className, /ym-disable-tracklink/);
  }
  assert.deepEqual(browser.requests.filter((item) => item.scope).map(({ scope, credentials }) => [scope, credentials]),
                   [['preview', 'omit'], ['full', 'omit']]);
});

test('после отказа в полном PDF вкладка показывает предварительный отчет', async () => {
  const browser = visit(report(true));
  browser.start();
  await flush();
  browser.report = report();
  browser.button('pdf').click();
  await flush();
  assert.equal(browser.downloads.length, 0);
  assert.match(browser.notice.textContent, /больше недоступен/);
  assert.doesNotMatch(browser.out.textContent, /Закрытые сведения/);
  assert.match(browser.button('pdf').textContent, /предварительный/);
});

test('запоздавший файл не скачивается после подтвержденной потери доступа', async () => {
  const browser = visit(report(true));
  browser.start();
  await flush();
  const pending = Promise.withResolvers();
  browser.nextPdf = { ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/pdf' }),
    blob: () => pending.promise };
  browser.button('pdf').click();
  await flush();
  browser.report = report();
  browser.tick();
  await flush();
  pending.resolve(new Blob(['%PDF-full']));
  await flush();
  assert.equal(browser.downloads.length, 0);
  assert.match(browser.button('pdf').textContent, /предварительный/);
  assert.equal(browser.button('pdf').disabled, false);
});

test('после отзыва на открытой вкладке удаляются отчет и ключ отсутствующего отчета', async () => {
  const browser = visit(report(true));
  browser.start();
  await flush();
  const count = browser.requests.length;
  browser.document.hidden = true;
  browser.tick();
  await flush();
  assert.equal(browser.requests.length, count);
  browser.report = null;
  browser.document.hidden = false;
  browser.document.dispatchEvent(new Event('visibilitychange'));
  await flush();
  assert.equal(browser.out.textContent, '');
  assert.equal(browser.button('pdf'), null);
  assert.equal(browser.storage.has('echo-audit'), false);
  assert.match(browser.notice.textContent, /больше недоступен/);
});

test('изменение версии проверяется до открытия формы и сбрасывает данные открытой формы', async () => {
  const changed = report(false, { open: true, consent_version: '2026-12-11' });
  const browser = visit();
  browser.start();
  await flush();
  browser.report = changed;
  browser.button('get-full').click();
  await flush();
  assert.ok(!browser.dialog.open);
  assert.equal(browser.button('get-full'), null);
  assert.match(browser.notice.textContent, /Текст согласия обновился/);

  const opened = visit();
  await openForm(opened);
  opened.input.value = phone;
  opened.agree.checked = true;
  opened.report = changed;
  opened.tick();
  await flush();
  assert.equal(opened.dialog.open, false);
  assert.equal(opened.input.value, '');
  assert.equal(opened.agree.checked, false);
  assert.ok(!opened.requests.some((request) => request.path.endsWith('/lead')));
});

test('отказ при отправке устаревшего согласия сбрасывает форму до новой загрузки страницы', async () => {
  const browser = visit();
  await openForm(browser);
  browser.report = report(false, { open: true, consent_version: '2026-12-11' });
  browser.submit();
  await flush();
  assert.equal(browser.dialog.open, false);
  assert.equal(browser.input.value, '');
  assert.equal(browser.agree.checked, false);
  assert.equal(browser.button('get-full'), null);
  assert.equal(browser.requests.filter((request) => request.path.endsWith('/lead')).length, 1);
  assert.match(browser.notice.textContent, /Обновите страницу/);
});

test('после принятия заявки старый ответ отбрасывается, новая проверка убирает закрытый отчет', async () => {
  const browser = visit();
  await openForm(browser);
  const old = Promise.withResolvers();
  browser.nextRead = old.promise;
  browser.tick();
  browser.submit();
  await flush();
  assert.match(browser.notice.textContent, /Заявка принята/);
  assert.match(browser.notice.textContent, /менеджер уточнит/);
  old.resolve(Response.json(report()));
  await flush();
  assert.match(browser.out.textContent, /Закрытые сведения/);
  browser.report = report();
  browser.tick();
  await flush();
  assert.doesNotMatch(browser.notice.textContent, /менеджер|Заявка принята/);
  assert.doesNotMatch(browser.out.textContent, /Закрытые сведения/);
  assert.match(browser.button('pdf').textContent, /предварительный/);
});

test('имя в Telegram уходит как Telegram, опечатка до сервера не доходит', async () => {
  const browser = visit();
  await openForm(browser);
  const sent = () => browser.requests.filter((r) => r.path.endsWith('/lead'));
  for (const bad of ['@iva', '@иван_петров', 'ivan petrov', '@1ivan', 'tel89990000000', '', '12345']) {
    browser.submit(bad);
    await flush();
    assert.equal(sent().length, 0, bad);
  }
  browser.submit(' https://t.me/Ivan_Seo/ ');
  await flush();
  assert.deepEqual(JSON.parse(sent()[0].body).contact, { kind: 'telegram', value: '@Ivan_Seo' });
});

test('почта необязательна: без нее в заявке ее нет, опечатка до сервера не доходит', async () => {
  const browser = visit();
  await openForm(browser);
  const sent = () => browser.requests.filter((r) => r.path.endsWith('/lead'));
  for (const bad of ['ivan', 'ivan@', 'ivan@site', 'a b@site.ru', 'a@b.ru, c@d.ru', 'a@@b.ru']) {
    browser.mail.value = bad;
    browser.submit();
    await flush();
    assert.equal(sent().length, 0, bad);
    assert.match(browser.dialog.textContent, /оставьте поле пустым/);
  }
  browser.mail.value = '  ';
  browser.news.checked = true; // отметка без почты ничего не значит
  browser.submit();
  await flush();
  assert.ok(!('mail' in JSON.parse(sent()[0].body)));
  assert.match(browser.notice.textContent, /менеджер уточнит/);
});

for (const news of [false, true]) test(`почта с отчетом ${news ? 'и согласием' : 'без согласия'} на советы и предложения`, async () => {
  const browser = visit();
  await openForm(browser);
  browser.mail.value = ' Ivan@Pochta.example ';
  browser.news.checked = news;
  browser.submit();
  await flush();
  const { mail } = JSON.parse(browser.requests.find((r) => r.path.endsWith('/lead')).body);
  assert.deepEqual(mail, { address: 'Ivan@Pochta.example', news, news_version: news ? '2026-12-11' : null });
  assert.match(browser.notice.textContent, /отправим и на почту\. Если письмо не придет, отчет можно скачать здесь\./);
  assert.equal(/нажмите в письме «Подтвердить»/.test(browser.notice.textContent), news);
});

test('сервер не принял почту: окно остается с объяснением', async () => {
  const browser = visit();
  await openForm(browser);
  browser.refuse = 'bad_mail';
  browser.mail.value = 'ivan@pochta.example';
  browser.submit();
  await flush();
  assert.ok(browser.dialog.open);
  assert.match(browser.dialog.textContent, /Проверьте адрес почты/);
});

for (const consent of ['', consentVersion]) test(`контакты сервер не принимает${consent && ', хотя согласие на сайте есть'}: полный отчет предлагаем запросить письмом, телефон не спрашиваем`, async () => {
  const page = visit(report(false, { open: false, consent_version: null }), { consent });
  page.start();
  await flush();
  const text = page.out.textContent;
  assert.match(text, /Напишите нам на audit@example\.com: пришлем полный отчет бесплатно/);
  assert.doesNotMatch(text, /номер телефона|не принимаются/);
  assert.equal(page.button('get-full'), null);
  assert.equal(page.button('write').href, `mailto:audit@example.com?subject=${encodeURIComponent('Полный отчет по сайту')}&body=${encodeURIComponent('Пришлите, пожалуйста, полный отчет по сайту: ' + page.report.domain)}`);
});

test('«Главное, что мешает» говорит, что не так, а не как должно быть', async () => {
  const item = { id: 'noindex', title: 'Главная не закрыта от индексации' };
  const page = visit({ ...report(), summary: { scores: {}, counts: {}, top_problems: [item, { id: 'page_title', title: 'Нет title' }] },
    preview: { totals: {}, checks: [{ ...item, group: 'site', status: 'problem', summary: 'Главная закрыта от индексации' }] } });
  page.start();
  await flush();
  const top = page.out.querySelector('.arep-top').textContent;
  assert.match(top, /Главная закрыта от индексации/);
  assert.match(top, /Нет title/);
  assert.doesNotMatch(top, /не закрыта/);
});

test('публикации: вывод виден сразу, таблица площадок только в открытом отчете', async () => {
  const publications = { title: 'Мы нашли немного ваших публикаций', text: 'Пояснение вывода.', places: null };
  const closed = visit({ ...report(), publications });
  closed.start();
  await flush();
  const box = closed.out.querySelector('.arep-pub');
  assert.match(box.textContent, /Мы нашли немного ваших публикаций.*Пояснение вывода\./);
  assert.equal(box.querySelector('table'), null);

  const places = [{ name: 'Дзен', now: 'На главной не нашли', add: 'Обсудим отдельно' }];
  const open = visit({ ...report(true), publications: { ...publications, places, note: 'Число для тарифа.' } });
  open.start();
  await flush();
  assert.match(open.out.querySelector('.arep-pub').querySelector('table').textContent, /Дзен.*На главной не нашли.*Обсудим отдельно/);
  assert.match(open.out.querySelector('.arep-pub').textContent, /Обсудим отдельно\s*Число для тарифа\./);

  // отчет до этой правки: публикаций в ответе нет
  const old = visit(report(true));
  old.start();
  await flush();
  assert.equal(old.out.querySelector('.arep-pub'), null);
});

test('сервер проверки не подключен: форма открывает письмо с адресом сайта и ничего не отправляет сама', () => {
  const page = visit(null, { serverApi: '' });
  page.website.value = 'не адрес';
  page.form.dispatchEvent(new Event('submit', { cancelable: true }));
  assert.equal(page.location.href, '');
  page.website.value = 'vash-sait.ru';
  page.form.dispatchEvent(new Event('submit', { cancelable: true }));
  assert.equal(page.location.href, `mailto:audit@example.com?subject=${encodeURIComponent('Бесплатный аудит сайта')}&body=${encodeURIComponent('Проверьте, пожалуйста, сайт: vash-sait.ru')}`);
  assert.match(page.notice.textContent, /audit@example\.com/);
  assert.equal(page.requests.length, 0);
});
