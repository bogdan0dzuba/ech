// Проверки переходов страницы без сетевых запросов.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../echo_api/access_page.py'), 'utf8')
  .match(/<script nonce="NONCE">([\s\S]*?)<\/script>/)[1];

function setup(hash, initial = {}, replies = []) {
  const storage = {...initial}, calls = [], visits = [], replaced = [];
  class Element {
    constructor() { this.children = []; this.hidden = true; }
    append(child) { this.children.push(child); }
    replaceChildren() { this.children = []; }
  }
  const elements = Object.fromEntries(
    ['notice', 'domain', 'cards', 'content', 'refresh'].map(id => [id, new Element()])
  );
  const document = {
    getElementById: id => elements[id],
    createElement: () => new Element(),
    querySelectorAll: () => []
  };
  const sessionStorage = {
    getItem: key => storage[key],
    setItem: (key, value) => { storage[key] = value; },
    removeItem: key => { delete storage[key]; }
  };
  const location = {hash, pathname:'/access-link', assign: url => visits.push(url)};
  const history = {replaceState: (_, __, url) => replaced.push(url)};
  const fetch = async (url, options) => {
    calls.push([url, JSON.parse(options.body)]);
    const reply = replies.shift();
    if (!reply) throw Error('network');
    return {ok: true, json: async () => reply};
  };
  vm.runInNewContext(source, {document, sessionStorage, location, history, fetch, URL});
  return {storage, calls, visits, replaced, elements};
}
const settle = () => new Promise(resolve => setImmediate(resolve));
const status = {domain:'example.org', yandex:'pending', google:'connected'};

(async () => {
  const first = setup('#secret', {}, [status, {url:'https://oauth.yandex.ru/authorize'}]);
  await settle();
  assert.deepEqual(first.calls, [['/access-link/status', {token:'secret'}]]);
  assert.equal(first.storage.echo_access_token, undefined);
  assert.deepEqual(first.replaced, ['/access-link']);
  assert.equal(first.elements.cards.children[1].children.length, 2);
  await first.elements.cards.children[0].children[2].onclick();
  assert.equal(first.storage.echo_access_token, 'secret');
  assert.deepEqual(first.visits, ['https://oauth.yandex.ru/authorize']);
  const returned = setup('', first.storage, [status, {...status, yandex:'skipped'}]);
  await settle();
  await returned.elements.cards.children[0].children[3].onclick();
  assert.equal(returned.elements.cards.children[0].children[1].textContent, 'Пропущено');
  const attack = setup('#secret', {}, [status, {url:'https://oauth.yandex.ru.evil.test/'}]);
  await settle();
  await attack.elements.cards.children[0].children[2].onclick();
  assert.deepEqual(attack.visits, []);
  assert.equal(attack.elements.notice.hidden, false);
  const missing = setup('');
  assert.equal(missing.calls.length, 0);
  assert.equal(missing.elements.notice.hidden, false);
  console.log('Переходы страницы проверены');
})().catch(error => { console.error(error); process.exitCode = 1; });
