// Проверки переходов страницы /access-link без сетевых запросов. Запускает test_access_page.py: аргумент это файл со
// скриптом страницы.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.argv[2], 'utf8');

function setup(hash, {storage = {}, replies = [], agent = 'Mozilla/5.0', noStorage = false} = {}) {
  const calls = [], visits = [], replaced = [], copied = [];
  class Element {
    constructor(tag) { this.tag = tag; this.children = []; this.hidden = true; }
    append(child) { this.children.push(child); }
    replaceChildren() { this.children = []; }
  }
  const elements = Object.fromEntries(
    ['notice', 'domain', 'cards', 'content', 'copy', 'inapp', 'done'].map(id => [id, new Element()])
  );
  const document = {
    getElementById: id => elements[id],
    createElement: tag => new Element(tag),
    querySelectorAll: () => []
  };
  const sessionStorage = {
    getItem: key => storage[key],
    setItem: (key, value) => { if (noStorage) throw Error('quota'); storage[key] = value; },
    removeItem: key => { delete storage[key]; }
  };
  const location = {hash, pathname:'/access-link', origin:'https://api.test', assign: url => visits.push(url)};
  const history = {replaceState: (_, __, url) => replaced.push(url)};
  const navigator = {userAgent: agent, clipboard: {writeText: async text => { copied.push(text); }}};
  const fetch = async (url, options) => {
    calls.push([url, JSON.parse(options.body)]);
    const reply = replies.shift();
    if (!reply) throw Error('network');
    if (typeof reply === 'number') return {ok: false, status: reply};
    return {ok: true, json: async () => reply};
  };
  const window = {addEventListener: () => {}};
  vm.runInNewContext(source, {document, sessionStorage, location, history, navigator, window, fetch, URL});
  const card = index => elements.cards.children[index];
  return {
    storage, calls, visits, replaced, copied, elements,
    text: index => card(index).children.map(c => c.textContent).join(' | '),
    press: (index, label) => card(index).children.find(c => c.tag === 'button' && c.textContent === label).onclick()
  };
}
const settle = () => new Promise(resolve => setImmediate(resolve));
const step = (status, reason = null) => ({status, reason});
const status = {domain:'example.org', yandex:step('pending'), google:step('pending'), google_available:true};
const CREATE = 'Подключить и добавить сайт в Вебмастер', READ = 'Только чтение, ничего не добавлять';

(async () => {
  // Яндекс: разрешение создавать уходит только с кнопки, где об этом сказано
  for (const [label, create] of [[CREATE, true], [READ, false]]) {
    const first = setup('#secret', {replies: [status, {url:'https://oauth.yandex.ru/authorize'}]});
    await settle();
    assert.deepEqual(first.calls, [['/access-link/status', {token:'secret'}]]);
    assert.deepEqual(first.replaced, []); // «Открыть в браузере» из Telegram берет адрес вместе с секретом
    assert.equal(first.elements.domain.textContent, 'example.org');
    assert.equal(first.elements.done.hidden, true);
    await first.press(0, label);
    assert.deepEqual(first.calls[1], ['/access-link/start', {token:'secret', provider:'yandex', create, counter:false}]);
    assert.doesNotMatch(first.text(0), /счетчик/);
    assert.equal(first.storage.echo_access_token, 'secret');
    assert.deepEqual(first.replaced, ['/access-link']);
    assert.deepEqual(first.visits, ['https://oauth.yandex.ru/authorize']);
  }
  // счетчик Метрики: право просим только с кнопки, рядом с которой о нем сказано
  for (const [label, create] of [['Подключить и добавить недостающее', true], [READ, false]]) {
    const offered = setup('#secret', {replies: [{...status, counter_offered:true}, {url:'https://oauth.yandex.ru/authorize'}]});
    await settle();
    assert.match(offered.text(0), /разрешить нам создать счетчик и добавить сайт/);
    await offered.press(0, label);
    assert.deepEqual(offered.calls[1], ['/access-link/start', {token:'secret', provider:'yandex', create, counter:create}]);
  }
  // возврат из Яндекса: ссылка берется из памяти вкладки, Google можно пропустить, затем «Готово»
  const half = {...status, yandex:step('connected')};
  const returned = setup('', {storage: {echo_access_token:'secret'}, replies: [half, {...half, google:step('skipped')}]});
  await settle();
  assert.equal(returned.elements.done.hidden, true);
  assert.equal(returned.text(0), 'Яндекс | Подключено');
  await returned.press(1, 'Пропустить');
  assert.match(returned.text(1), /Пропущено/);
  assert.equal(returned.elements.done.hidden, false);
  // причина отказа словами; Google без ключей на сервере не показывается
  const refused = setup('#secret', {replies: [{...status, yandex:step('failed', 'other_account'), google_available:false}]});
  await settle();
  assert.match(refused.text(0), /Сервис уже подключен/);
  assert.equal(refused.elements.cards.children.length, 1);
  // пустой аккаунт вместо прежнего: причина своя, а не «сайта нет»
  const saved = setup('#secret', {replies: [{...status, yandex:step('missing', 'saved')}]});
  await settle();
  assert.match(saved.text(0), /Раньше сайт был подключен через другой аккаунт/);
  assert.doesNotMatch(saved.text(0), /разрешите нам добавить/);
  // все пропущено: «Готово» не обещаем
  const none = setup('#secret', {replies: [{...status, yandex:step('skipped'), google:step('skipped')}]});
  await settle();
  assert.equal(none.elements.done.hidden, true);
  // чужой адрес входа
  const attack = setup('#secret', {replies: [status, {url:'https://oauth.yandex.ru.evil.test/'}]});
  await settle();
  await attack.press(0, READ);
  assert.deepEqual(attack.visits, []);
  assert.equal(attack.elements.notice.hidden, false);
  // нет памяти вкладки: без нее возврат не узнает ссылку, поэтому в сервис не уводим
  const incognito = setup('#secret', {replies: [status], noStorage: true});
  await settle();
  await incognito.press(1, 'Подключить Google');
  assert.equal(incognito.calls.length, 1);
  assert.match(incognito.elements.notice.textContent, /инкогнито/);
  // погашенная ссылка и пустой адрес
  const gone = setup('#secret', {replies: [410]});
  await settle();
  assert.match(gone.elements.notice.textContent, /больше не действует/);
  assert.equal(gone.elements.content.hidden, true);
  const missing = setup('');
  assert.equal(missing.calls.length, 0);
  assert.equal(missing.elements.notice.hidden, false);
  // встроенный браузер: подсказка и копирование полной ссылки
  const inside = setup('#secret', {replies: [status], agent: 'Mozilla/5.0 (Linux; Android 15; Pixel; wv) Chrome/140'});
  await settle();
  assert.equal(inside.elements.inapp.hidden, false);
  await inside.elements.copy.onclick();
  assert.deepEqual(inside.copied, ['https://api.test/access-link#secret']);
  const outside = setup('#secret', {replies: [status], agent: 'Mozilla/5.0 (Linux; Android 15; Pixel) Chrome/140'});
  await settle();
  assert.equal(outside.elements.inapp.hidden, true);
  console.log('Переходы страницы проверены');
})().catch(error => { console.error(error); process.exitCode = 1; });
