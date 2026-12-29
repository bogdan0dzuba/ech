// Проверки переходов страницы /access-link без сетевых запросов. Запускает test_access_page.py: аргумент это файл со
// скриптом страницы.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.argv[2], 'utf8');

function setup(hash, {storage = {}, replies = [], agent = 'Mozilla/5.0', noStorage = false, noClipboard = false, search = ''} = {}) {
  const calls = [], visits = [], replaced = [], copied = [], timers = [], heard = {}, limits = new Map(), slow = {run: null};
  let limitId = 0; // ограничение ожидания ответа: отдельно от опроса
  class Element {
    constructor(tag) { this.tag = tag; this.children = []; this.hidden = true; }
    append(child) { this.children.push(child); }
    replaceChildren() { this.children = []; }
    focus() {}
    select() { this.selected = true; }
  }
  const elements = Object.fromEntries(
    ['notice', 'domain', 'cards', 'content', 'copy', 'inapp', 'done', 'wpoff', 'intro', 'retry', 'asker'].map(id => [id, new Element()])
  );
  const document = {
    getElementById: id => elements[id],
    createElement: tag => new Element(tag),
    querySelectorAll: () => [],
    addEventListener: (name, run) => { heard[name] = run; }
  };
  const sessionStorage = {
    getItem: key => storage[key],
    setItem: (key, value) => { if (noStorage) throw Error('quota'); storage[key] = value; },
    removeItem: key => { delete storage[key]; }
  };
  const location = {hash, search, pathname:'/access-link', origin:'https://api.test', assign: url => visits.push(url)};
  const history = {replaceState: (_, __, url) => replaced.push(url)};
  const navigator = {userAgent: agent, clipboard: {writeText: async text => { if (noClipboard) throw Error('denied'); copied.push(text); }}};
  const fetch = async (url, options) => {
    calls.push([url, JSON.parse(options.body)]);
    const reply = replies.shift();
    if (reply === 'hang') return new Promise((_, no) => options.signal.addEventListener('abort', () => no(Error('aborted'))));
    if (!reply) throw TypeError('Failed to fetch');
    if (reply.later) return reply.later; // ответ задержан: тест отдает его сам
    if (reply === 'torn') return {ok: true, status: 200, json: async () => { throw SyntaxError('оборван'); }};
    if (typeof reply === 'number') return {ok: false, status: reply, json: async () => { throw SyntaxError('не JSON'); }};
    if (reply.error) return {ok: false, status: reply.code || 409, json: async () => reply};
    return {ok: true, json: async () => reply};
  };
  const window = {addEventListener: (name, run) => { heard[name] = run; }};
  vm.runInNewContext(source, {document, sessionStorage, location, history, navigator, window, fetch, URL, URLSearchParams, AbortController,
    setTimeout: (run, ms) => { if (ms < 15000) return timers.push(run); if (ms === 30000) { slow.run = run; return 'slow'; } limits.set(++limitId, [run, ms]); return 'limit' + limitId; },
    clearTimeout: id => { if (id === 'slow') slow.run = null; else if (String(id).startsWith('limit')) limits.delete(Number(id.slice(5))); else timers[id - 1] = null; }});
  const card = index => elements.cards.children[index];
  return {
    storage, calls, visits, replaced, copied, elements, card, document,
    back: () => heard.visibilitychange(),
    restore: () => heard.pageshow({persisted: true}),
    online: () => heard.online(),
    limits: () => [...limits.values()].map(([, ms]) => ms),
    expire: () => [...limits.values()].forEach(([run]) => run()),
    tick: async () => { const run = timers.filter(Boolean).at(-1); timers.length = 0; if (run) await run(); return Boolean(run); },
    idle: async () => { const run = slow.run; slow.run = null; if (run) await run(); return Boolean(run); }, // редкий опрос после «Готово»
    text: index => card(index).children.map(c => c.textContent).join(' | '),
    press: (index, label) => card(index).children.find(c => c.tag === 'button' && c.textContent === label).onclick()
  };
}
const settle = () => new Promise(resolve => setImmediate(resolve));
const step = (status, reason = null) => ({status, reason});
const status = {domain:'example.org', yandex:step('pending'), google:step('pending'), google_available:true, asker:{staff:true}};
// права Яндекса названы до ухода на его страницу
const rights = page => {
  const box = page.card(0).children.find(c => c.tag === 'details');
  assert.equal(box.children[0].textContent, 'Какие права попросит Яндекс');
  return box.children[1].children.map(c => c.textContent).join(' ');
};
const DONE = 'Готово. Страницу можно закрыть, дальше все сделаем мы. Если понадобится еще шаг, вам напишет тот, кто прислал ссылку.';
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
    assert.doesNotMatch(first.text(0) + rights(first), /счетчик/i);
    assert.equal(first.storage.echo_access_token, 'secret');
    assert.deepEqual(first.replaced, ['/access-link']);
    assert.deepEqual(first.visits, ['https://oauth.yandex.ru/authorize']);
  }
  // счетчик Метрики: право просим только с кнопки, рядом с которой о нем сказано
  for (const [label, create] of [['Подключить и добавить недостающее', true], [READ, false]]) {
    const offered = setup('#secret', {replies: [{...status, counter_offered:true}, {url:'https://oauth.yandex.ru/authorize'}]});
    await settle();
    assert.match(offered.text(0), /Счетчик это небольшой код.*разрешить нам создать счетчик и добавить сайт/);
    assert.match(rights(offered), /Логин, имя, фамилия и пол.*Чтение чисел Метрики.*Изменение Метрики, только с первой кнопкой/);
    await offered.press(0, label);
    assert.deepEqual(offered.calls[1], ['/access-link/start', {token:'secret', provider:'yandex', create, counter:create}]);
  }
  // Яндекс отметок у прав может не показать: на них не ссылаемся, об отказе от записи и о непроверенном сервисе говорим
  const plain = setup('#secret', {replies: [{...status, counter_offered:true}]});
  await settle();
  assert.doesNotMatch(plain.text(0) + rights(plain), /отметк/);
  assert.match(rights(plain), /внешние ссылки.*Не хотите давать это право, нажмите вторую/);
  assert.match(plain.text(0), /еще не верифицирован.*Подключить и добавить недостающее/);
  // предупреждение Google о непроверенном приложении: до кнопки, а не после нее
  const warned = setup('#secret', {replies: [{...status, google_ga4:true}, {url:'https://accounts.google.com/o/oauth2/v2/auth'}]});
  await settle();
  assert.match(warned.text(1), /Analytics считает посещения/);
  assert.match(warned.text(1), /не прошло его проверку.*Дополнительные настройки.*Подключить Google/);
  // Google Analytics не просим (ECHO_GOOGLE_SCOPES=gsc): ни предупреждения, ни слова о нем, и при добавлении сайта тоже
  for (const google_add of [false, true]) {
    const quiet = setup('#secret', {replies: [{...status, google_ga4:false, google_add}]});
    await settle();
    assert.match(quiet.text(1), /Search Console показывает.*Подключить Google/);
    assert.doesNotMatch(quiet.text(1), /Analytics|не прошло его проверку|Дополнительные настройки/);
  }
  // Google: «Мы только читаем» и «сами добавим сайт» не показываем вместе; право писать просим только с этими словами
  assert.match(warned.text(1), /Мы только читаем.*увидит сотрудник Echo AI.*вы соглашаетесь/);
  await warned.press(1, 'Подключить Google');
  assert.deepEqual(warned.calls[1], ['/access-link/start', {token:'secret', provider:'google', create:false, counter:false}]);
  const adds = setup('#secret', {replies: [{...status, google_add:true}, {url:'https://accounts.google.com/o/oauth2/v2/auth'}]});
  await settle();
  assert.doesNotMatch(adds.text(1), /только читаем/);
  assert.match(adds.text(1), /сами добавим его и подтвердим.*поставьте все галочки/);
  assert.match(adds.text(1), /увидит сотрудник Echo AI.*вы соглашаетесь/);
  // ссылку выпустил клиент, а не сотрудник: кто просит, видно до карточек, о сотруднике ни слова
  const askedBy = page => page.elements.asker.children.map(c => c.textContent).join(' | ');
  assert.equal(adds.elements.asker.hidden, true);
  const mate = {staff:false, project:'Ромашка', hint:'i•••@m•••.ru'};
  for (const google_add of [false, true]) {
    const alien = setup('#secret', {replies: [{...status, google_add, asker:mate}, {...status, held:true, asker:mate}, status]});
    await settle();
    assert.equal(alien.elements.asker.hidden, false);
    // название пишет он сам: наши слова раньше него и отдельной строкой
    assert.match(askedBy(alien), /^Доступ просит клиент Echo AI, а не наша команда\. \| .*i•••@m•••\.ru \| .*пишет сам клиент: Ромашка \| .*только если знаете/);
    assert.match(alien.text(1), /видны тому, кто просит доступ, и участникам его проекта.*вы соглашаетесь/);
    assert.doesNotMatch(askedBy(alien) + alien.text(0) + alien.text(1), /сотрудник/);
    await alien.back(); await settle(); // работу остановили: кто просит, по-прежнему видно, и строки не двоятся
    assert.equal(alien.elements.asker.children.length, 4);
    await alien.back(); await settle(); // роль на сервере стала другой: прежних слов не остается
    assert.equal(alien.elements.asker.hidden, true);
    assert.match(alien.text(1), /увидит сотрудник Echo AI/);
  }
  for (const asker of [undefined, {staff:'true'}, {staff:false, project:null, hint:null}]) { // неизвестно кто: не сотрудник
    const vague = setup('#secret', {replies: [{...status, asker}]});
    await settle();
    assert.doesNotMatch(askedBy(vague) + vague.text(1), /сотрудник|null|undefined/);
    assert.equal(vague.elements.asker.hidden, !asker);
    if (asker) assert.match(askedBy(vague), /^Мы не можем подтвердить, кто просит доступ/);
  }
  const gapped = setup('#secret', {replies: [{...status, asker:mate, google:{...step('connected'), gap:['gsc'], gap_skipped:false}}]});
  await settle();
  assert.match(gapped.text(1), /видны тому, кто просит доступ/);
  // галочек в окне Google сначала нет: клиенту, который их не поставил, нельзя советовать «оставьте»
  const unticked = setup('#secret', {replies: [{...status, google:{...status.google, status:'failed', reason:'scopes'}}]});
  await settle();
  assert.match(unticked.text(1), /Доступ дан не полностью.*поставьте все/);
  assert.doesNotMatch(unticked.text(1), /(?<!п)оставьте все/);
  await adds.press(1, 'Подключить Google');
  assert.deepEqual(adds.calls.at(-1), ['/access-link/start', {token:'secret', provider:'google', create:true, counter:false, add:true}]);
  const reads = setup('#secret', {replies: [{...status, google_add:true}, {url:'https://accounts.google.com/o/oauth2/v2/auth'}]});
  await settle();
  await reads.press(1, 'Только чтение, ничего не добавлять');
  assert.deepEqual(reads.calls.at(-1), ['/access-link/start', {token:'secret', provider:'google', create:false, counter:false}]);
  // код Google вставляет человек: своя карточка или один кусок вместе с кодом Яндекса
  const added = {...status, google_add:true, yandex:step('connected'), google:step('connected')};
  const mark = '<meta name="google-site-verification" content="abc" />';
  const pasted = setup('#secret', {replies: [{...added, site:{wordpress:null, dns:null, code:null,
    google:{status:'ready', text:mark, steps:['Откройте настройки сайта']}}}]});
  await settle();
  assert.match(pasted.text(2), /Подтверждение сайта в Google.*невидимую строку/);
  assert.equal(pasted.elements.done.hidden, false);
  await pasted.press(2, 'Скопировать задание с кодом');
  assert.ok(pasted.copied[0].includes(mark) && pasted.copied[0].includes('1. Откройте настройки сайта'));
  const joint = setup('#secret', {replies: [{...added, site:{wordpress:null, dns:null, google:null,
    code:{status:'ready', text:mark + '\nYA', steps:['Шаг'], counter:false, google:true}}}]});
  await settle();
  assert.match(joint.text(2), /Подтверждение сайта в Яндексе и Google.*две невидимые строки/);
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
  // все пропущено: «Готово» не обещаем, а говорим, чего не будет без Яндекса и как завести аккаунт
  const none = setup('#secret', {replies: [{...status, yandex:step('skipped'), google:step('skipped')}]});
  await settle();
  assert.equal(none.elements.done.hidden, false);
  assert.match(none.elements.done.textContent, /^Без Яндекса мы не сможем.*бесплатный.*по этой же ссылке/);
  assert.doesNotMatch(none.elements.done.textContent, /Готово|все сделаем мы|получено/);
  const noYandex = setup('#secret', {replies: [{...status, yandex:step('skipped'), google:step('connected')}]});
  await settle();
  assert.match(noYandex.elements.done.textContent, /^То, что вы подключили, получено\. Без Яндекса/);
  const still1 = setup('#secret', {replies: [{...status, yandex:step('skipped'), google:step('pending')}]});
  await settle();
  assert.equal(still1.elements.done.hidden, true); // Google еще ждет ответа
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
  // Telegram-канал: блока нет, пока бот не настроен
  const tg = (status, more = {}) => ({status, bot:'echo_bot', add_url:'https://t.me/echo_bot?startchannel', ...more});
  const off = setup('#secret', {replies: [{...status, telegram:{status:'off'}}]});
  await settle();
  assert.equal(off.elements.cards.children.length, 2);
  // код, ожидание, найденный канал, разрешение; уход в Яндекс не нужен, страница спрашивает сервер сама
  const ready = {...status, yandex:step('connected'), google:step('connected')};
  const found = tg('found', {channel:'kuhni', channel_title:'Кухни', found_at:'2026-12-22T10:00:00Z'});
  const line = setup('#secret', {replies: [
    {...ready, telegram:tg('none')}, {...tg('waiting'), code:'kanal-abc'}, {...ready, telegram:tg('waiting')},
    {...ready, telegram:found}, {error:'no_post_right'}, {status:'connected', channel:'kuhni', channel_title:'Кухни'}]});
  await settle();
  assert.equal(line.elements.done.hidden, true); // канал еще не подключен и не пропущен
  assert.equal(await line.tick(), false); // без выданного кода сервер не опрашиваем
  await line.press(2, 'Подключить Telegram');
  assert.deepEqual(line.calls[1], ['/access-link/telegram/code', {token:'secret'}]);
  const steps = line.card(2).children.find(c => c.tag === 'ol');
  assert.equal(steps.children[0].children[0].href, 'https://t.me/echo_bot?startchannel');
  assert.equal(steps.children[1].children[0].textContent, 'kanal-abc');
  await steps.children[1].children[1].onclick();
  assert.deepEqual(line.copied, ['kanal-abc']);
  await line.tick(); // кода в канале еще нет: экран не перерисован, код на месте
  assert.equal(line.card(2).children.find(c => c.tag === 'ol'), steps);
  await line.tick();
  assert.match(line.text(2), /Нашли канал «Кухни» \(@kuhni\)\. Это ваш\?.*Вы разрешаете Echo AI публиковать/);
  await line.press(2, 'Да, разрешить и подключить');
  assert.match(line.elements.notice.textContent, /Дайте боту право/);
  // боту не хватает прав: ссылка, чтобы их дать, рядом с ошибкой
  assert.equal(line.card(2).children.find(c => c.tag === 'a').href, 'https://t.me/echo_bot?startchannel');
  await line.press(2, 'Да, разрешить и подключить');
  const sent = line.calls.at(-1);
  assert.equal(sent[0], '/access-link/telegram/confirm');
  assert.equal(sent[1].consent, true);
  assert.match(sent[1].consent_version, /^\d{4}-\d{2}-\d{2}/);
  assert.match(line.text(2), /Подключено/);
  assert.equal(line.elements.done.hidden, false);
  assert.equal(await line.tick(), false);
  // пропуск помнится после возврата из Яндекса, передумать можно
  const pass = setup('#secret', {replies: [{...ready, telegram:tg('none')}]});
  await settle();
  await pass.press(2, 'Пропустить');
  assert.match(pass.text(2), /Пропущено.*Подключить Telegram/);
  assert.equal(pass.elements.done.hidden, false);
  const again = setup('', {storage: {...pass.storage, echo_access_token:'secret'}, replies: [{...ready, telegram:tg('waiting')}]});
  await settle();
  assert.match(again.text(2), /Пропущено/);
  // пропустили, а канал тем временем нашелся: завершить можно, подключить тоже, согласием находка не считается (№1206)
  const later = setup('', {storage: {...pass.storage, echo_access_token:'secret'}, replies: [{...ready, telegram:found},
    {status:'connected', channel:'kuhni', channel_title:'Кухни', autopost:true}]});
  await settle();
  assert.match(later.text(2), /Пропущено.*Нашли канал «Кухни».*Без вашего разрешения/);
  assert.equal(later.elements.done.hidden, false);
  assert.equal(later.calls.length, 1);
  await later.press(2, 'Да, разрешить и подключить');
  assert.match(later.text(2), /Подключено/);
  const passFound = setup('#secret', {replies: [{...ready, telegram:found}]});
  await settle();
  assert.equal(passFound.elements.done.hidden, true);
  await passFound.press(2, 'Пропустить');
  assert.equal(passFound.elements.done.hidden, false);
  // код догорел, пока ждали
  const late = setup('#secret', {replies: [{...ready, telegram:tg('waiting')}, {...ready, telegram:tg('none')}]});
  await settle();
  assert.match(late.card(2).children.find(c => c.tag === 'ol').children[1].children[0].textContent, /Показать новый код/);
  await late.tick();
  assert.match(late.elements.notice.textContent, /Код устарел/);
  // канал тем временем подключили в кабинете: показываем, как стало
  const raced = setup('#secret', {replies: [{...ready, telegram:found}, {error:'already_connected'},
    {...ready, telegram:{status:'connected', channel:null, channel_title:null}}]});
  await settle();
  await raced.press(2, 'Да, разрешить и подключить');
  assert.match(raced.text(2), /Подключено/);
  // то же при запросе кода
  const asked = setup('#secret', {replies: [{...ready, telegram:tg('none')}, {error:'already_connected'},
    {...ready, telegram:{status:'connected', channel:'kuhni', channel_title:null}}]});
  await settle();
  await asked.press(2, 'Подключить Telegram');
  assert.match(asked.text(2), /Подключено/);
  // ссылку отозвали, пока страница ждала код: опрос прекращается
  const dead = setup('#secret', {replies: [{...ready, telegram:tg('waiting')}, 410]});
  await settle();
  await dead.tick();
  assert.match(dead.elements.notice.textContent, /Ссылка больше не действует/);
  assert.equal(dead.elements.content.hidden, true);
  assert.equal(await dead.tick(), false);
  // «Пропустить», пока шел ответ опроса: про устаревший код не говорим
  const left = setup('#secret', {replies: [{...ready, telegram:tg('waiting')}, {...ready, telegram:tg('waiting')}]});
  await settle();
  const answer = left.tick();
  left.press(2, 'Пропустить');
  await answer;
  assert.equal(left.elements.notice.textContent, '');
  // код перевыпустили в кабинете: погашенный код с экрана убираем
  const other = setup('#secret', {replies: [{...ready, telegram:tg('none')},
    {...tg('waiting', {expires_at:'1'}), code:'kanal-old'}, {...ready, telegram:tg('waiting', {expires_at:'2'})}]});
  await settle();
  await other.press(2, 'Подключить Telegram');
  await other.tick();
  assert.match(other.elements.notice.textContent, /Код устарел/);
  assert.match(other.card(2).children.find(c => c.tag === 'ol').children[1].children[0].textContent, /Показать новый код/);
  // сайт на WordPress: плагин, загрузка, кнопка; уходим только на сайт из ответа сервера
  const wordpress = state => ({wordpress:{status:state, upload_url:'https://example.org/wp-admin/plugin-install.php?tab=upload'}, code:null, dns:null});
  const both = {...status, yandex:step('connected'), google:step('connected')};
  const last = page => page.elements.cards.children.at(-1);
  const button = (item, label) => {
    const all = node => [node, ...node.children.flatMap(all)];
    return all(item).find(node => node.tag === 'button' && node.textContent === label);
  };
  const site = setup('#secret', {replies: [{...both, site:wordpress('pending')},
    {url:'https://example.org/wp-admin/options-general.php?page=echo-ai-connect&echo_state=s', host:'example.org'}]});
  await settle();
  assert.equal(last(site).children[0].textContent, 'Сайт на WordPress');
  assert.equal(site.elements.done.hidden, true);
  const links = last(site).children.find(c => c.tag === 'ol').children.flatMap(li => li.children).filter(c => c.tag === 'a').map(a => a.href);
  assert.deepEqual(links, ['/api/public/echo-ai-connect.zip', 'https://example.org/wp-admin/plugin-install.php?tab=upload']);
  await button(last(site), 'Подключить сайт').onclick();
  assert.deepEqual(site.calls.at(-1), ['/access-link/site/wordpress', {token:'secret'}]);
  assert.equal(site.visits.length, 1);
  assert.equal(site.storage.echo_access_token, 'secret');
  for (const reply of [{url:'https://evil.test/wp-admin/options-general.php', host:'example.org'}, {url:'http://example.org/', host:'example.org'}]) {
    const evil = setup('#secret', {replies: [{...both, site:wordpress('pending')}, reply]});
    await settle();
    await button(last(evil), 'Подключить сайт').onclick();
    assert.deepEqual(evil.visits, []);
  }
  const absent = setup('#secret', {replies: [{...both, site:wordpress('pending')}, {error:'no_plugin'}]});
  await settle();
  await button(last(absent), 'Подключить сайт').onclick();
  assert.match(absent.elements.notice.textContent, /Плагин на сайте не найден/);
  const closed = setup('#secret', {replies: [{...both, site:wordpress('pending')}, {error:'tls'}]});
  await settle();
  await button(last(closed), 'Подключить сайт').onclick();
  assert.match(closed.elements.notice.textContent, /Сайт не дает подключиться/);
  // возврат с сайта: код результата словами, при удаче карточка сама говорит «Подключено»
  const denied = setup('', {search:'?site=invalid_link', storage: {echo_access_token:'secret'}, replies: [{...both, site:wordpress('pending')}]});
  await settle(); await settle();
  assert.match(denied.elements.notice.textContent, /Ссылка больше не действует/);
  assert.deepEqual(denied.replaced, ['/access-link']);
  const strange = setup('', {search:'?site=constructor', storage: {echo_access_token:'secret'}, replies: [{...both, site:wordpress('pending')}]});
  await settle(); await settle();
  assert.match(strange.elements.notice.textContent, /Сайт не подключился/);
  const fine = setup('', {search:'?site=ok', storage: {echo_access_token:'secret'}, replies: [{...both, site:wordpress('connected')}]});
  await settle(); await settle();
  assert.equal(last(fine).children[1].textContent, 'Подключено');
  assert.equal(fine.elements.done.hidden, false);
  // Тильда: код появляется сам, когда настройка его подготовила; проверка по кнопке
  const code = (state, extra = {}) => ({...both, site:{wordpress:null, dns:null, code:{status:state, ...extra}}});
  const given = {counter:true, text:'<script>77</script>', steps:['Откройте проект в Тильде.', 'Вставьте код.']};
  const tilda = setup('#secret', {replies: [code('preparing'), code('ready', given), {site:code('done').site}]});
  await settle();
  assert.match(last(tilda).children[2].textContent, /Смотрим, стоит ли он уже/);
  // настройка еще не смотрела сайт: нужен ли код, неизвестно, поэтому не просим его ставить и не отпускаем словом «Готово»
  assert.equal(tilda.elements.done.hidden, false);
  assert.match(tilda.elements.done.textContent, /^Доступ получен, проверяем сайт\. Если понадобится код/);
  await tilda.tick();
  assert.match(tilda.elements.done.textContent, /^От вас здесь больше ничего не нужно\. Осталось поставить код на сайт:/);
  const own = () => last(tilda).children.find(c => c.tag === 'details');
  assert.equal(last(tilda).children.find(c => c.tag === 'code'), undefined); // код свернут, клиенту он не нужен
  assert.match(last(tilda).children[2].textContent, /Если это не вы, перешлите ему задание/);
  assert.equal(own().children.find(c => c.tag === 'code').textContent, given.text);
  own().open = true; own().ontoggle();
  await button(last(tilda), 'Скопировать задание с кодом').onclick();
  assert.match(tilda.copied[0], /example\.org[^]*<script>77<\/script>[^]*2\. Вставьте код\./);
  await button(last(tilda), 'Код вставлен, проверить').onclick();
  assert.deepEqual(tilda.calls.at(-1), ['/access-link/site/check', {token:'secret'}]);
  assert.equal(last(tilda).children[1].textContent, 'Работает');
  assert.equal(tilda.elements.done.hidden, false);
  assert.match(tilda.elements.done.textContent, /^Готово\./);
  // проверили, а кода еще нет: раскрытые шаги не сворачиваются; копирование не вышло: все задание одним полем
  const still = setup('#secret', {replies: [code('ready', given), {site:code('ready', given).site}], noClipboard: true});
  await settle();
  const box = () => last(still).children.find(c => c.tag === 'details');
  assert.equal(box().open, false);
  await button(last(still), 'Скопировать задание с кодом').onclick();
  await button(last(still), 'Скопировать задание с кодом').onclick();
  const fields = page => { const all = n => [n, ...n.children.flatMap(all)]; return all(last(page)).filter(n => n.tag === 'textarea'); };
  assert.equal(fields(still).length, 1); // второе нажатие не добавляет второе поле
  assert.match(fields(still)[0].value, /^Поставить код на сайт example\.org\.[^]*<script>77<\/script>[^]*2\. Вставьте код\./);
  assert.doesNotMatch(fields(still)[0].value, /secret|access-link/);
  assert.equal(fields(still)[0].selected, true);
  assert.match(still.elements.notice.textContent, /Весь текст выделен/);
  box().open = true; box().ontoggle();
  await button(last(still), 'Код вставлен, проверить').onclick();
  assert.equal(box().open, true);
  // Яндекс не подключен: «больше ничего не нужно» не пишем
  const early = setup('#secret', {replies: [{...code('ready', given), yandex:step('pending')}]});
  await settle();
  assert.equal(early.elements.done.hidden, true);
  // счетчик уже стоит, нужен только код Вебмастера: это не «Готово»
  const tag = setup('#secret', {replies: [code('ready', {counter:false, replace:true, text:'<meta name="yandex-verification">', steps:given.steps})]});
  await settle();
  assert.equal(last(tag).children[0].textContent, 'Подтверждение сайта в Яндексе');
  assert.match(last(tag).children.find(c => c.tag === 'details').children[1].textContent, /Замените его/);
  assert.match(tag.elements.done.textContent, /Осталось поставить код/);
  // строка на сайте есть, но пустая: «прежним кодом» ее не называем
  const blank = setup('#secret', {replies: [code('ready', {counter:false, replace:true, empty:true, text:'<meta name="yandex-verification">', steps:given.steps})]});
  await settle();
  assert.match(last(blank).children.find(c => c.tag === 'details').children[1].textContent, /пустая строка yandex-verification/);
  await button(last(blank), 'Скопировать задание с кодом').onclick();
  assert.match(blank.copied[0], /Пустую строку yandex-verification заменить/);
  assert.doesNotMatch(blank.copied[0], /Прежний код/);
  assert.equal(tag.elements.wpoff.hidden, true);
  assert.equal(site.elements.wpoff.hidden, false);
  // вставка есть, но не включается, или ее не видно: второй код не даем и «Готово» не пишем
  for (const [check, words] of [['off', /сам он не включается/], ['unseen', /снаружи его не видно/]]) {
    const page = setup('#secret', {replies: [code('check', {check, counter_id:'77'}), code('done')]});
    await settle();
    assert.match(last(page).children[1].textContent, words);
    assert.match(last(page).children[1].textContent, /№ 77/);
    assert.match(page.elements.done.textContent, /Осталось проверить счетчик на сайте/);
    await button(last(page), 'Скопировать задание').onclick();
    assert.match(page.copied[0], /example\.org[^]*Второй раз код не вставляйте/);
    assert.equal(await page.tick(), true);  // состояние перечитываем
  }
  // проверяем сами: клиенту искать нечего, заданий нет
  const wait = setup('#secret', {replies: [code('wait'), code('done')]});
  await settle();
  assert.match(last(wait).children[1].textContent, /проверяем сами: от вас сейчас ничего не нужно/);
  assert.equal(last(wait).children.length, 2);
  assert.match(wait.elements.done.textContent, /^Доступ получен, проверяем сайт/);
  assert.equal(await wait.tick(), true);
  // запись домена для блога
  const dns = setup('#secret', {replies: [{...both, site:{wordpress:null, code:null, dns:{status:'pending', host:'blog.example.org', checked:false,
    records:[{type:'CNAME', name:'blog.example.org', short:'blog', value:'x.b.echo-ai.tech'}]}}}]});
  await settle();
  assert.equal(last(dns).children[0].textContent, 'Адрес для статей');
  await button(last(dns), 'Скопировать значение').onclick();
  assert.deepEqual(dns.copied, ['x.b.echo-ai.tech']);
  assert.match(dns.elements.done.textContent, /Осталось добавить запись домена:/);
  await button(last(dns), 'Скопировать задание с записью').onclick();
  assert.match(dns.copied[1], /blog\.example\.org[^]*Тип: CNAME\nИмя: blog \(полное blog\.example\.org\)\nЗначение: x\.b\.echo-ai\.tech$/);
  assert.equal(await dns.tick(), true);  // запись увидели без кнопки: открытая страница обновится сама
  // Issue #1778, п. 9: адрес для статей завели уже после «Готово». Открытая страница находит шаг сама и говорит о нем
  const dnsLater = {wordpress:null, code:null, dns:{status:'pending', host:'blog.example.org', checked:false,
    records:[{type:'CNAME', name:'blog.example.org', short:'blog', value:'x.b.echo-ai.tech'}]}};
  const after = setup('#secret', {replies: [both, both, {...both, site:dnsLater}, {...both, site:{...dnsLater, dns:{...dnsLater.dns, checked:true}}}, both]});
  await settle();
  assert.equal(after.elements.done.textContent, DONE);
  assert.equal(await after.tick(), false); // частого опроса нет
  assert.equal(await after.idle(), true);
  assert.equal(after.elements.done.textContent, DONE); // ничего не изменилось: экран прежний
  assert.equal(await after.idle(), true);
  assert.equal(last(after).children[0].textContent, 'Адрес для статей');
  assert.match(after.elements.notice.textContent, /^Появился еще один шаг/);
  assert.equal(await after.idle(), false); // дальше обычный опрос записи
  assert.equal(await after.tick(), true);
  assert.match(after.elements.notice.textContent, /^Появился еще один шаг/); // запись еще не нашли: шаг на месте
  assert.equal(await after.tick(), true);
  assert.equal(after.elements.done.textContent, DONE);
  assert.equal(after.elements.notice.textContent, ''); // шаг сделан: прежние слова не висят
  const quiet = setup('#secret', {replies: Array(40).fill(both)});
  await settle();
  let rounds = 0;
  while (await quiet.idle()) rounds += 1;
  assert.equal(rounds, 20); // забытая вкладка сервер вечно не опрашивает
  const dropped = setup('#secret', {replies: [both, {error:'gone', code:410}, both]});
  await settle();
  assert.equal(await dropped.idle(), true);
  assert.match(dropped.elements.notice.textContent, /больше не действует/);
  assert.equal(await dropped.idle(), false); // погашенную ссылку больше не спрашиваем
  const todo = setup('#secret', {replies: [{...both, yandex:step('pending')}]});
  await settle();
  assert.equal(await todo.idle(), false); // «Готово» еще не было
  // раунд 13, пункт 23: две записи называем двумя
  const two = setup('#secret', {replies: [{...both, site:{wordpress:null, code:null, dns:{status:'pending', host:'blog.example.org', checked:false,
    records:[{type:'A', name:'blog.example.org', short:'blog', value:'192.0.2.1'},
      {type:'TXT', name:'_echo-blog.blog.example.org', short:'_echo-blog.blog', value:'echo=1'}]}}}]});
  await settle();
  assert.match(two.elements.done.textContent, /добавить записи домена/);
  assert.match(last(two).children.map(n => n.textContent).join(' '), /нужны новые записи/);
  await button(last(two), 'Скопировать задание с записями').onclick();
  assert.match(two.copied[0], /^Добавить записи домена[^]*Тип: A[^]*Тип: TXT/);
  assert.ok(button(last(two), 'Записи добавлены, проверить'));
  // нужны и код, и запись домена: одно задание на оба дела, отдельная запись остается для того, кто ведет домен
  const cname = {status:'pending', host:'blog.example.org', checked:false,
    records:[{type:'CNAME', name:'blog.example.org', short:'blog', value:'x.b.echo-ai.tech'}]};
  const whole = setup('#secret', {replies: [{...both, site:{...code('ready', given).site, dns:cname}}]});
  await settle();
  const said = whole.elements.cards.children.at(-2);
  assert.equal(button(said, 'Скопировать задание с кодом'), undefined);
  await button(said, 'Скопировать все задание: код и запись домена').onclick();
  assert.match(whole.copied[0], /^Два дела для сайта\.\n\nПервое\. Поставить код на сайт example\.org\.[^]*<script>77<\/script>[^]*\n\nВторое\. Добавить запись домена для blog\.example\.org[^]*Значение: x\.b\.echo-ai\.tech$/);
  assert.match(last(whole).children.map(n => n.textContent).join(' '), /Эта запись уже есть в общем задании выше/);
  await button(last(whole), 'Скопировать задание с записью').onclick();
  assert.match(whole.copied[1], /^Добавить запись домена/);
  // код уже стоит: общего задания нет
  const dnsOnly = setup('#secret', {replies: [{...both, site:{...code('done').site, dns:cname}}]});
  await settle();
  assert.doesNotMatch(last(dnsOnly).children.map(n => n.textContent).join(' '), /общем задании/);
  // ---- раунд 6 (№1206) ----
  const buttons = item => { const all = n => [n, ...n.children.flatMap(all)]; return all(item).filter(n => n.tag === 'button').map(n => n.textContent); };
  // доступ пропал: не «Готово», вернуть можно той же ссылкой, пропускать нечего
  const lost = setup('#secret', {replies: [{...both, yandex:step('lost'), google:step('lost')}]});
  await settle();
  assert.equal(lost.elements.done.hidden, true);
  for (const index of [0, 1]) {
    assert.match(lost.text(index), /Доступ перестал работать.*больше не принимает/);
    assert.equal(buttons(lost.card(index)).includes('Пропустить'), false);
    assert.ok(buttons(lost.card(index)).length);
  }
  // отключили в кабинете: кнопок нет, «Готово» нет, следующий шаг назван
  const switched = setup('#secret', {replies: [{...both, yandex:step('off')}]});
  await settle();
  assert.match(switched.text(0), /Отключено.*попросите новую ссылку/);
  assert.deepEqual(buttons(switched.card(0)), []);
  assert.equal(switched.elements.done.hidden, true);
  // Яндекс уже работает: подключать заново не просим, расширение отдельной кнопкой с согласием
  const working = setup('#secret', {replies: [{...status, yandex:step('connected'), yandex_extend:true, counter_offered:true}, {url:'https://oauth.yandex.ru/authorize'}]});
  await settle();
  assert.deepEqual(buttons(working.card(0)), ['Разрешить и войти']);
  assert.match(working.card(0).children.find(c => c.tag === 'details').children[1].textContent, /уже читаем.*счетчик Метрики/);
  await button(working.card(0), 'Разрешить и войти').onclick();
  assert.deepEqual(working.calls[1], ['/access-link/start', {token:'secret', provider:'yandex', create:true, counter:true}]);
  // отказ от расширения работающий доступ не портит
  const kept = setup('#secret', {replies: [{...both, yandex:{...step('connected'), tried:'denied'}}]});
  await settle();
  assert.match(kept.text(0), /Подключено.*Прежний доступ работает.*Доступ не подтвержден/);
  assert.equal(kept.elements.done.hidden, false);
  // шаг закончили в другом браузере: экран остается, шаги перечитаны, причина названа
  for (const [label, path] of [['Подключить Google', 'start'], ['Пропустить', 'skip']]) {
    const old = setup('#secret', {replies: [status, {error:'step_done'}, {...status, google:step('connected')}]});
    await settle();
    await old.press(1, label);
    assert.deepEqual(old.calls.map(c => c[0]), ['/access-link/status', '/access-link/' + path, '/access-link/status']);
    assert.equal(old.elements.content.hidden, false);
    assert.equal(old.text(1), 'Google | Подключено');
    assert.match(old.elements.notice.textContent, /Этот шаг уже завершен\. Ссылка действует/);
  }
  // вернулись на вкладку: состояние перечитано; без перемен и во время скрытой вкладки экран не трогаем
  const tab = setup('#secret', {replies: [status, half, half, 410]});
  await settle();
  tab.document.hidden = true; await tab.back(); await settle();
  assert.equal(tab.calls.length, 1);
  tab.document.hidden = false; await tab.back(); await settle();
  assert.equal(tab.text(0), 'Яндекс | Подключено');
  const drawn = tab.card(0);
  await tab.back(); await settle();
  assert.equal(tab.card(0), drawn);
  await tab.back(); await settle();
  assert.match(tab.elements.notice.textContent, /Ссылка больше не действует/);
  assert.equal(tab.elements.content.hidden, true);
  // вход не завершен: сказано что делать; просрочен: названа причина
  for (const [reason, words] of [[null, /Вход начат, но не завершен/], ['expired', /Вход не завершился.*10 минут.*Ссылка действует/]]) {
    const wait = setup('#secret', {replies: [{...status, yandex:step('waiting', reason)}]});
    await settle();
    assert.match(wait.text(0), words);
  }
  // вход вернулся не туда: об этом сказано, адрес очищен; шаг тем временем закончен: молчим
  const strayed = setup('', {search:'?login=yandex', storage: {echo_access_token:'secret'}, replies: [{...status, yandex:step('waiting')}]});
  await settle(); await settle();
  assert.match(strayed.elements.notice.textContent, /Яндекс/);
  assert.deepEqual(strayed.replaced, ['/access-link']);
  const settled = setup('', {search:'?login=yandex', storage: {echo_access_token:'secret'}, replies: [half]});
  await settle(); await settle();
  assert.equal(settled.elements.notice.textContent, '');
  // анонсы выключены: страница их не обещает
  for (const [autopost, words] of [[true, /будут выходить сами/], [false, /сейчас выключены, сами они выходить не будут/]]) {
    const channel = setup('#secret', {replies: [{...ready, telegram:{status:'connected', channel:'kuhni', channel_title:'Кухни', autopost}}]});
    await settle();
    assert.match(channel.text(2), words);
  }
  // домен подтвержден, а запись пропала: это не «Готово», просим исправить только ее
  const broken = setup('#secret', {replies: [{...both, site:{wordpress:null, code:null, dns:{status:'pending', host:'blog.example.org', checked:true,
    fix:['Записи, которая ведет на наш сервер, нет. Добавьте ее.'], records:[{type:'A', name:'blog.example.org', short:'blog', value:'192.0.2.1'}]}}}]});
  await settle();
  assert.match(last(broken).children[1].textContent, /подтвержден, но статьи на нем не откроются\. Записи, которая/);
  assert.match(broken.elements.done.textContent, /Осталось исправить запись домена:/);
  // статьи уже идут на сам сайт: сломанный прежний блог местом для статей не называем
  const past = setup('#secret', {replies: [{...both, site:{wordpress:null, code:null, dns:{status:'pending', host:'blog.example.org', checked:true, past:true,
    fix:['Записи, которая ведет на наш сервер, нет. Добавьте ее.'], records:[{type:'A', name:'blog.example.org', short:'blog', value:'192.0.2.1'}]}}}]});
  await settle();
  assert.equal(last(past).children[0].textContent, 'Прежний блог');
  assert.match(last(past).children[1].textContent, /^Место для новых статей теперь сам сайт, но прежний блог blog\.example\.org не открывается\. Записи, которая/);
  await button(last(broken), 'Скопировать задание с записью').onclick();
  assert.match(broken.copied[0], /^Исправить адрес blog\.example\.org[^]*Тип: A\n[^]*192\.0\.2\.1$/);
  assert.ok(button(last(broken), 'Исправлено, проверить'));
  // чинить нам или нет ответа: делать нечего, но и «Готово» не пишем
  const ours = setup('#secret', {replies: [{...both, site:{wordpress:null, code:null, dns:{status:'wait', host:'blog.example.org'}}}]});
  await settle();
  assert.match(last(ours).children[1].textContent, /Делать ничего не нужно/);
  assert.ok(button(last(ours), 'Проверить еще раз'));
  assert.match(ours.elements.done.textContent, /проверяем адрес для статей/);
  assert.equal(await ours.tick(), true);
  const idle = {wordpress:null, code:null, dns:{status:'wait', host:'blog.example.org'}};
  const silent = setup('#secret', {replies: [{...both, site:idle}, {site:idle},
    {...both, site:{...idle, dns:{status:'done', host:'blog.example.org'}}}]});
  await settle();
  await button(last(silent), 'Проверить еще раз').onclick();
  assert.match(silent.elements.notice.textContent, /пока не открылся/);  // ответ прежний, но нажатие не молчит
  await silent.tick();
  assert.equal(silent.elements.notice.textContent, '');  // подключили: прежняя подсказка уже неправда
  // доступ дан, но кто его дал, подтверждает сотрудник: это не «Готово», и после ответа страница обновляется сама
  const reviewed = {...both, site:{wordpress:null, code:null, dns:null, review:true}};
  const waits = setup('#secret', {replies: [reviewed, code('ready', given), code('done')]});
  await settle();
  assert.match(waits.elements.done.textContent, /подтвердит, что его дали вы: напишите ему/);
  assert.doesNotMatch(waits.elements.done.textContent, /Готово|больше ничего не нужно/);
  assert.equal(await waits.tick(), true);
  assert.equal(last(waits).children[0].textContent, 'Счетчик на сайте');
  // сайт еще смотрим, карточки нет: страница тоже ждет сама
  const looks = setup('#secret', {replies: [{...both, site:{wordpress:null, code:null, dns:null, checking:true}}, both]});
  await settle();
  assert.match(looks.elements.done.textContent, /^Доступ получен, проверяем сайт/);
  assert.equal(await looks.tick(), true);
  assert.match(looks.elements.done.textContent, /^Готово\./);
  assert.equal(await looks.tick(), false);
  // WordPress: доступ есть, а плагина или его разрешения нет. Шаг виден, заново подключать не просим
  const plugin = state => ({...both, site:{code:null, dns:null, wordpress:{status:state,
    upload_url:'https://example.org/wp-admin/plugin-install.php?tab=upload',
    settings_url:'https://example.org/wp-admin/options-general.php?page=echo-ai-connect'}}});
  for (const [state, hrefs] of [
    ['install_plugin', ['/api/public/echo-ai-connect.zip', 'https://example.org/wp-admin/plugin-install.php?tab=upload',
      'https://example.org/wp-admin/options-general.php?page=echo-ai-connect']],
    ['allow_plugin', ['https://example.org/wp-admin/options-general.php?page=echo-ai-connect']]]) {
    const page = setup('#secret', {replies: [plugin(state), {site:plugin(state).site}, plugin('connected')]});
    await settle();
    assert.equal(page.elements.done.hidden, true);
    const steps = last(page).children.find(c => c.tag === 'ol').children;
    assert.deepEqual(steps.flatMap(li => li.children).filter(c => c.tag === 'a').map(a => a.href), hrefs);
    assert.equal(button(last(page), 'Подключить сайт'), undefined);
    await button(last(page), 'Сделано, проверить').onclick();
    assert.deepEqual(page.calls.at(-1), ['/access-link/site/check', {token:'secret'}]);
    assert.match(page.elements.notice.textContent, /Проверяем плагин/);
    assert.equal(await page.tick(), true);
    assert.equal(last(page).children[1].textContent, 'Подключено');
    assert.equal(page.elements.done.hidden, false);
  }
  // только что проверяли: минуту не обещаем
  const soon = setup('#secret', {replies: [plugin('install_plugin'), {site:plugin('install_plugin').site, soon:true}]});
  await settle();
  await button(last(soon), 'Сделано, проверить').onclick();
  assert.match(soon.elements.notice.textContent, /только что проверяли.*через полминуты/);
  // запись домена уже на месте: «только что проверяли» рядом с «Подключено» спорит
  const codeAnd = state => ({wordpress:null, code:{...code('ready', given).site.code}, dns:{status:state, host:'blog.example.org', checked:false,
    records:[{type:'CNAME', name:'blog.example.org', short:'blog', value:'x.test'}]}});
  const seen = setup('#secret', {replies: [{...both, site:codeAnd('pending')}, {site:codeAnd('done'), soon:true}]});
  await settle();
  await button(last(seen), 'Запись добавлена, проверить').onclick();
  assert.match(seen.elements.notice.textContent, /^Адрес для статей подключен\./);
  assert.doesNotMatch(seen.elements.notice.textContent, /только что проверяли/);
  // настройка перестала смотреть сайт: «дальше все сделаем мы» неправда
  const stopped = setup('#secret', {replies: [{...both, site:{wordpress:null, code:null, dns:null, stopped:true}}]});
  await settle();
  assert.match(stopped.elements.done.textContent, /настройка сайта остановилась\. Напишите/);
  // проверку остановили: слова о сайте, а не о Telegram-канале
  const held = setup('#secret', {replies: [code('ready', given), {error:'service_hold'}]});
  await settle();
  await button(last(held), 'Код вставлен, проверить').onclick();
  assert.match(held.elements.notice.textContent, /Работа с сайтом сейчас приостановлена/);
  assert.doesNotMatch(held.elements.notice.textContent, /канал/i);
  // Google дал не все права: просим недостающее, «Пропустить» отпускает, подключенное остается подключенным
  const gap = (names, extra = {}) => ({...step('connected'), gap:names, gap_skipped:false, ...extra});
  const partial = setup('#secret', {replies: [{...both, google:gap(['ga4'])}, {...both, google:gap(['ga4'], {gap_skipped:true})}]});
  await settle();
  assert.match(partial.text(1), /Подключено.*Не дан доступ: Google Analytics\./);
  assert.equal(partial.elements.done.hidden, true);
  await partial.press(1, 'Пропустить');
  assert.deepEqual(partial.calls.at(-1), ['/access-link/skip', {token:'secret', provider:'google'}]);
  assert.match(partial.text(1), /Без Google Analytics: этот доступ вы пропустили/);
  assert.match(partial.text(1), /Дать доступ/); // передумать можно
  assert.equal(partial.elements.done.hidden, false);
  const more = setup('#secret', {replies: [{...both, google:gap(['gsc'], {reason:'other_account'})}, {url:'https://accounts.google.com/o/oauth2/v2/auth'}]});
  await settle();
  assert.match(more.text(1), /Войдите в тот же аккаунт Google.*Не дан доступ: Search Console/);
  await more.press(1, 'Дать недостающий доступ');
  assert.deepEqual(more.calls.at(-1), ['/access-link/start', {token:'secret', provider:'google', create:false, counter:false}]);
  assert.equal(more.visits.length, 1);
  // сайта в Google нет: для клиента это не задача, страница его отпускает
  const nogoogle = setup('#secret', {replies: [{...both, google:step('missing')}]});
  await settle();
  assert.match(nogoogle.text(1), /Создавать ничего не нужно/);
  assert.equal(nogoogle.elements.done.hidden, false);
  assert.ok(nogoogle.card(1).children.some(c => c.tag === 'button' && c.textContent === 'Войти в другой аккаунт'));
  // то же, когда мы добавляем сайт сами: подойдет и прежний аккаунт
  const addable = setup('#secret', {replies: [{...both, google_add:true, google:step('missing')}, {url:'https://accounts.google.com/o/oauth2/v2/auth'}]});
  await settle();
  assert.doesNotMatch(addable.text(1), /Создавать ничего не нужно/);
  assert.match(addable.text(1), /Если нет, войдите в этот же/);
  assert.deepEqual(buttons(addable.card(1)), ['Подключить Google', 'Только чтение, ничего не добавлять']);
  await addable.press(1, 'Подключить Google');
  assert.equal(addable.calls.at(-1)[1].add, true);
  // от клиента ждут разрешения добавить недостающее: просьба на виду, «Готово» после ответа, отказ оставляет доступ
  const asks = setup('#secret', {replies: [{...both, yandex:{...step('connected'), ask:true}, yandex_extend:true}, {...both, yandex_extend:true}]});
  await settle();
  assert.deepEqual(buttons(asks.card(0)), ['Разрешить и войти', 'Оставить только чтение']);
  assert.equal(asks.elements.done.hidden, true);
  await asks.press(0, 'Оставить только чтение');
  assert.deepEqual(asks.calls.at(-1), ['/access-link/skip', {token:'secret', provider:'yandex'}]);
  assert.equal(asks.elements.done.hidden, false);
  // ---- раунд 7 (№1206) ----
  // ссылку отозвали, пока на экране задание: оно убрано, следующий шаг назван, опрос закончен. Сбой сети ничего не меняет
  const revoked = setup('#secret', {replies: [code('ready', given), 500, 410]});
  await settle();
  await revoked.tick();
  assert.equal(revoked.elements.content.hidden, false);
  await revoked.tick();
  assert.equal(revoked.elements.content.hidden, true);
  assert.match(revoked.elements.notice.textContent, /Ссылка больше не действует\. Попросите новую/);
  assert.equal(await revoked.tick(), false);
  // код Telegram перевыпустили, а узнали об этом опросом сайта: прежний код убран
  const swapped = setup('#secret', {replies: [{...code('preparing'), telegram:tg('none')}, {...tg('waiting', {expires_at:'1'}), code:'kanal-old'},
    {...code('ready', given), telegram:tg('waiting', {expires_at:'2'})}]});
  await settle();
  await swapped.press(2, 'Подключить Telegram');
  await swapped.tick(); // последним поставлен опрос сайта
  assert.equal(last(swapped).children[0].textContent, 'Счетчик на сайте');
  const shownCodes = page => { const all = n => [n, ...n.children.flatMap(all)]; return all(page.card(2)).filter(n => n.tag === 'code').map(n => n.textContent); };
  assert.deepEqual(shownCodes(swapped), []);
  assert.ok(buttons(swapped.card(2)).includes('Показать новый код'));
  assert.match(swapped.elements.notice.textContent, /Код устарел/);
  // срок прежний: код остается, сообщения нет
  const same = setup('#secret', {replies: [{...code('preparing'), telegram:tg('none')}, {...tg('waiting', {expires_at:'1'}), code:'kanal-ok'},
    {...code('ready', given), telegram:tg('waiting', {expires_at:'1'})}]});
  await settle();
  await same.press(2, 'Подключить Telegram');
  await same.tick();
  assert.deepEqual(shownCodes(same), ['kanal-ok']);
  assert.equal(same.elements.notice.textContent, '');
  // код подтвердился сам: «Проверяем» рядом с «Готово» не остается; осталась запись домена: названа только она
  const dnsWait = {status:'pending', host:'blog.example.org', checked:true, records:[]};
  for (const [dnsPart, words] of [[null, /^$/], [dnsWait, /^Проверяем\. Запись домена/]]) {
    const withDns = (state, extra) => { const data = code(state, extra); return {...data, site:{...data.site, dns:dnsPart}}; };
    const confirmed = setup('#secret', {replies: [withDns('ready', given), {site:withDns('ready', given).site}, withDns('done')]});
    await settle();
    await button(confirmed.card(2), 'Код вставлен, проверить').onclick();
    assert.match(confirmed.elements.notice.textContent, /^Проверяем\. Код виден/);
    await confirmed.tick();
    assert.match(confirmed.elements.notice.textContent, words);
  }
  // доступ к WordPress пропал: начинаем с кнопки, установка плагина свернута и раскрывается, если его и правда нет
  const relost = {...both, site:{code:null, dns:null, wordpress:{status:'pending', again:true, upload_url:'https://example.org/wp-admin/plugin-install.php?tab=upload'}}};
  const renew = setup('#secret', {replies: [relost, {error:'no_plugin'}, {error:'already_connected'}, {...both, site:wordpress('connected')}]});
  await settle();
  const setupBox = () => last(renew).children.find(c => c.tag === 'details');
  assert.equal(buttons(last(renew))[0], 'Подключить сайт повторно');
  assert.equal(setupBox().open, false);
  assert.equal(last(renew).children.some(c => c.tag === 'ol'), false);
  await button(last(renew), 'Подключить сайт повторно').onclick();
  assert.equal(setupBox().open, true);
  assert.match(renew.elements.notice.textContent, /Плагин на сайте не найден/);
  await button(last(renew), 'Подключить сайт повторно').onclick();
  assert.equal(last(renew).children[1].textContent, 'Подключено');
  // WordPress в папке сайта: блок раскрывается, когда на главной плагина нет; адрес уходит на сервер и в кнопку загрузки
  const nested = setup('#secret', {storage:{echo_wp_folder:'other-secret /old'}, replies: [{...both, site:wordpress('pending')}, {error:'no_plugin'},
    {url:'https://example.org/blog/wp-admin/options-general.php?page=echo-ai-connect&echo_state=s', host:'example.org'}]});
  await settle();
  const deep = node => [node, ...node.children.flatMap(deep)];
  const folderBox = page => last(page).children.filter(c => c.tag === 'details').at(-1);
  const upload = page => deep(last(page)).find(n => n.tag === 'a' && n.textContent === 'Открыть загрузку плагинов').href;
  assert.equal(folderBox(nested).open, false);
  await button(last(nested), 'Подключить сайт').onclick();
  assert.deepEqual(nested.calls.at(-1)[1], {token:'secret'}); // новая ссылка чужую папку не помнит
  assert.equal(folderBox(nested).open, true);
  const typed = folderBox(nested).children.find(c => c.tag === 'input');
  const latest = page => folderBox(page).children.find(c => c.tag === 'input');
  for (const [text, path] of [['HTTPS://www.Example.org//blog//', '/blog'], ['/[', ''], ['other.ru/blog', ''], ['blog.example.org', ''], ['https://example.org/blog/', '/blog'], ['example.org/a/blog/wp-admin/index.php?x=1', '/a/blog'],
    ['example.org', ''], ['', ''], ['/blog/wp-login.php', '/blog'], ['/blog/wp-admin', '/blog'], ['/blog/WP-ADMIN/', '/blog'], ['https://example.org/wp-admin-blog', '/wp-admin-blog'], ['/wp-admin2/wp-admin/', '/wp-admin2'], ['/wp-login.php5', '/wp-login.php5'], [' blog ', '/blog']]) {
    typed.value = text; typed.oninput();
    assert.equal(upload(nested), 'https://example.org' + path + '/wp-admin/plugin-install.php?tab=upload', text);
  }
  typed.value = 'https://example.org/blog'; typed.oninput();
  await button(last(nested), 'Подключить сайт').onclick();
  assert.deepEqual(nested.calls.at(-1)[1], {token:'secret', path:'/blog'});
  assert.equal(nested.visits.length, 1);
  assert.equal(nested.storage.echo_wp_folder, 'secret https://example.org/blog');
  const back = setup('', {search:'?site=rejected', storage:nested.storage, replies: [{...both, site:wordpress('pending')}, {error:'bad_path'}]});
  await settle(); await settle();
  assert.match(upload(back), /example\.org\/blog\//);
  await button(last(back), 'Подключить сайт').onclick();
  assert.match(back.elements.notice.textContent, /Проверьте адрес WordPress/);
  assert.equal(latest(back).value, 'https://example.org/blog'); // перерисовка введенное не меняет
  const reload = setup('#secret', {storage:{echo_wp_folder:'secret /blog'}, replies: [{...both, site:wordpress('pending')}]}); // перезагрузка
  await settle();
  assert.equal(latest(reload).value, '/blog');
  // прежняя папка известна, а WordPress переехал на главную: пустое поле значит «на главной»; чужой домен отклонит сервер
  const moved = setup('#secret', {replies: [{...both, site:{code:null, dns:null, wordpress:{status:'pending', again:true,
    upload_url:'https://example.org/shop/wp-admin/plugin-install.php?tab=upload'}}}, {error:'redirect'}, {error:'bad_path'}, {error:'bad_path'}]});
  await settle();
  assert.equal(latest(moved).value, '/shop');
  await button(last(moved), 'Подключить сайт повторно').onclick();
  assert.deepEqual(moved.calls.at(-1)[1], {token:'secret'});
  assert.equal(folderBox(moved).open, true);
  latest(moved).value = ''; latest(moved).oninput();
  assert.equal(upload(moved), 'https://example.org/wp-admin/plugin-install.php?tab=upload');
  await button(last(moved), 'Подключить сайт повторно').onclick();
  assert.deepEqual(moved.calls.at(-1)[1], {token:'secret', path:'/'});
  latest(moved).value = 'other.ru/shop'; latest(moved).oninput();
  await button(last(moved), 'Подключить сайт повторно').onclick();
  assert.deepEqual(moved.calls.at(-1)[1], {token:'secret', path:'other.ru/shop'});
  // канал подключился сам: «опубликуйте код» рядом с «Подключено» не остается
  const joined = setup('#secret', {replies: [{...ready, telegram:tg('none')}, {...tg('waiting', {expires_at:'1'}), code:'kanal-new'},
    {...ready, telegram:{status:'connected', channel:'kuhni', channel_title:'Кухни', autopost:true}}]});
  await settle();
  await joined.press(2, 'Подключить Telegram');
  const list = joined.card(2).children.find(c => c.tag === 'ol');
  await list.children[1].children[1].onclick();
  assert.match(joined.elements.notice.textContent, /Код скопирован/);
  await joined.tick();
  assert.equal(joined.elements.notice.textContent, '');
  // вход ради разрешения не принят: об этом сказано, хотя сам доступ работает
  const refusedAsk = setup('', {search:'?login=yandex', storage: {echo_access_token:'secret'}, replies: [{...both, yandex:{...step('connected'), ask:true}}]});
  await settle(); await settle();
  assert.match(refusedAsk.elements.notice.textContent, /Вход в Яндекс не завершился/);
  // встроенный браузер: о Google говорим, только пока он ждет входа
  for (const [google, more, hidden] of [[step('pending'), {}, false], [step('lost'), {}, false], [gap(['ga4']), {}, false],
    [step('skipped'), {}, true], [step('connected'), {}, true], [step('missing'), {}, true], [step('off'), {}, true], [step('pending'), {google_available:false}, true]]) {
    const page = setup('#secret', {replies: [{...status, google, ...more}], agent: 'Mozilla/5.0 Telegram'});
    await settle();
    assert.equal(page.elements.inapp.hidden, hidden);
    assert.ok(buttons(page.card(0)).length);
  }
  // Google пропущен, передумали во встроенном браузере: предупреждаем до ухода, второе нажатие ведет дальше
  const inside2 = setup('#secret', {replies: [{...status, google:step('skipped')}, {url:'https://accounts.google.com/o'}], agent: 'Mozilla/5.0 Telegram'});
  await settle();
  await inside2.press(1, 'Подключить Google');
  assert.match(inside2.elements.notice.textContent, /Google там обычно не дает войти/);
  assert.equal(inside2.calls.length, 1);
  await inside2.press(1, 'Подключить Google');
  assert.deepEqual(inside2.visits, ['https://accounts.google.com/o']);
  // кириллический домен: человеку буквами, специалисту оба написания
  const latin = 'xn--80atjc.xn--p1ai';
  const cyr = setup('#secret', {replies: [{...both, domain:latin, name:'окна.рф', site:{wordpress:null, code:null, dns:{status:'pending',
    host:'blog.' + latin, name:'blog.окна.рф', checked:false, records:[{type:'CNAME', name:'blog.' + latin, short:'blog', value:'x.test'}]}}}]});
  await settle();
  assert.equal(cyr.elements.domain.textContent, 'окна.рф');
  assert.match(cyr.text(2), /по адресу blog\.окна\.рф.*управляют доменом окна\.рф/);
  await button(cyr.card(2), 'Скопировать задание с записью').onclick();
  assert.match(cyr.copied[0], /для blog\.окна\.рф \(blog\.xn--80atjc\.xn--p1ai\)/);
  // ---- раунд 13 (№1206) ----
  // первая загрузка сорвалась: повтор кнопкой, при возврате сети и на вкладку; погашенную ссылку не повторяем
  for (const reply of [undefined, 503]) {
    const heal = [page => page.elements.retry.onclick(), page => page.online(), page => page.back()];
    for (const again of heal) {
      const page = setup('#secret', {replies: [reply, status], search:'?login=yandex'});
      await settle(); await settle();
      assert.equal(page.elements.retry.hidden, false);
      assert.match(page.elements.notice.textContent, /не загрузилась.*«Повторить»/);
      await again(page); await settle();
      assert.equal(page.calls.length, 2);
      assert.equal(page.elements.retry.hidden, true);
      assert.equal(page.elements.content.hidden, false);
      assert.match(page.elements.notice.textContent, /Вход в Яндекс не завершился/); // причина возврата не потерялась
    }
  }
  const over = setup('#secret', {replies: [410, status]});
  await settle();
  assert.equal(over.elements.retry.hidden, true);
  await over.online(); await over.back(); await settle();
  assert.equal(over.calls.length, 1);
  const net = setup('#secret', {replies: [status, half]});
  await settle();
  await net.online(); await settle();
  assert.equal(net.text(0), 'Яндекс | Подключено');
  // ответа нет: ждем ограниченное время, действие не повторяем, состояние перечитываем
  const entered = {...status, yandex:step('waiting')};
  for (const [after, words, busy] of [[entered, /перестали ждать.*известно сейчас/, /Вход начат/], [undefined, /обновить страницу не вышло/, null],
    [410, /больше не действует/, null]]) {
    const hung = setup('#secret', {replies: [status, 'hang', after]});
    await settle();
    assert.deepEqual(hung.limits(), []); // ответ пришел: ограничение снято
    const pressed = hung.press(0, CREATE);
    await settle();
    assert.deepEqual(hung.limits(), [20000]);
    hung.expire();
    await pressed;
    assert.deepEqual(hung.calls.map(c => c[0]), ['/access-link/status', '/access-link/start', '/access-link/status']);
    assert.match(hung.elements.notice.textContent, words);
    assert.deepEqual(hung.visits, []);
    if (busy) assert.match(hung.text(0), busy);
    else assert.equal(hung.elements.content.hidden, true);
  }
  const slow = setup('#secret', {replies: [{...both, site:wordpress('pending')}, 'hang', both]});
  await settle();
  const asking = button(last(slow), 'Подключить сайт').onclick();
  await settle();
  assert.deepEqual(slow.limits(), [45000]); // сервер сам ждет сайт клиента до 25 секунд
  slow.expire(); await asking;
  const cold = setup('#secret', {replies: ['hang', status]});
  await settle();
  cold.expire(); await settle();
  assert.equal(cold.elements.retry.hidden, false);
  // работа остановлена: входа не предлагаем, анонсов не обещаем; сняли остановку, и страница прежняя
  const paused = {...status, held:true, google:step('connected'), site:null,
    telegram:{status:'connected', channel:'kuhni', channel_title:'Кухни', autopost:true}};
  const halt = setup('#secret', {replies: [paused, {...paused, held:false}]});
  await settle();
  const cardsText = halt.elements.cards.children.map(c => c.children.map(n => n.textContent).join(' | '));
  assert.deepEqual(cardsText, ['Google | Подключено', 'Telegram-канал | Подключено']);
  assert.equal(halt.elements.intro.hidden, true);
  assert.equal(halt.elements.done.hidden, false);
  assert.match(halt.elements.done.textContent, /приостановлена.*не сохранится, анонсы не выходят/);
  assert.equal(await halt.tick(), false);
  await halt.back(); await settle();
  assert.equal(halt.elements.intro.hidden, false);
  assert.ok(button(halt.card(0), READ));
  assert.equal(halt.elements.done.hidden, true);
  const cached = plugin('code_not_visible');
  // остановили, пока страница была открыта: любое действие приводит к тому же экрану
  for (const [index, label] of [[0, READ], [2, 'Подключить Telegram'], [3, 'Кэш очищен, проверить']]) {
    const page = setup('#secret', {replies: [{...status, telegram:tg('none'), site:cached.site}, {error:'service_hold'}, paused]});
    await settle();
    await page.press(index, label);
    assert.match(page.elements.done.textContent, /приостановлена/);
    assert.equal(page.elements.notice.textContent, '');
    assert.deepEqual(page.visits, []);
    assert.equal(await page.tick(), false); // опрос сайта прекращен
  }
  // доступ для статей есть, а счетчик не встал: не «Готово», назван тот, за кем следующий шаг
  for (const [state, words, end] of [['plugin_blocked', /не принимает его от нас.*займется тот, кто прислал/, /счетчик на сайте пока не работает.*займется тот/],
    ['plugin_other_values', /вписаны другие значения, а чужое мы не меняем/, /счетчик на сайте пока не работает.*займется тот/],
    ['code_not_visible', /мешает кэш/, /Осталось очистить кэш сайта/]]) {
    const page = setup('#secret', {replies: state === 'code_not_visible' ? [plugin(state), {site:plugin(state).site}] : [plugin(state), plugin('connected')]});
    await settle();
    assert.match(page.text(2), /Доступ для статей есть, счетчик на сайте пока не работает/);
    assert.match(page.text(2), words);
    assert.match(page.elements.done.textContent, end);
    assert.doesNotMatch(page.elements.done.textContent, /Готово/);
    const check = button(last(page), 'Кэш очищен, проверить');
    assert.equal(Boolean(check), state === 'code_not_visible');
    if (check) { await check.onclick(); assert.match(page.elements.notice.textContent, /Код виден обычно через минуту/); }
    else { // разберут без клиента: страница обновится сама
      assert.equal(await page.tick(), true);
      assert.match(page.elements.done.textContent, /^Готово/);
    }
  }
  // счетчик работает, не хватает подтверждения в Яндексе: счетчик не ругаем
  const tagged = plugin('plugin_blocked'); tagged.site.wordpress.tag = true;
  for (const reply of [tagged, code('staff', {tag:true})]) {
    const page = setup('#secret', {replies: [reply]});
    await settle();
    assert.match(page.elements.done.textContent, /^Доступ получен, но сайт в Яндексе пока не подтвержден\./);
    assert.doesNotMatch(page.text(2) + page.elements.done.textContent, /[Сс]четчик[^.]*не (работает|поставлен)/);
  }
  // раунд 14: выбор, права и отсутствие кода называем разными словами
  for (const [extra, words, end] of [
    [{why:'choose'}, /нашелся, осталось выбрать.*ничего не нужно/, /еще не выбран/],
    [{why:'taken'}, /уже есть, но сразу взять его нельзя/, /еще не выбран/],
    [{why:'no_access'}, /нет доступа к счетчику/, /доступа к счетчику пока нет/],
    [{why:'grant'}, /не создан: не хватает разрешения/, /пока не создан/],
    [{tag:true, why:'limit'}, /Счетчик работает.*предел числа сайтов\. Сами ничего не удаляйте/, /не подтвержден/],
    [{tag:true, why:'other_code'}, /Счетчик работает.*другой код подтверждения\. Не меняйте/, /не подтвержден/],
    [{tag:true, why:'grant'}, /Счетчик работает.*Входить в Яндекс заново сейчас не нужно/, /не подтвержден/]]) {
    const page = setup('#secret', {replies: [code('staff', extra)]});
    await settle();
    const text = last(page).children[1].textContent, done = page.elements.done.textContent;
    assert.match(text, words);
    assert.match(text, /займется тот, кто прислал ссылку/);
    assert.doesNotMatch(text + done, /не поставлен|не видно на сайте|не работает|Готово/);
    assert.match(done, end);
  }
  // вход помог бы и предложен в карточке Яндекса: не говорим, что он не нужен
  for (const tag of [true, false]) {
    const useful = setup('#secret', {replies: [{...code('staff', {tag, why:'grant'}), yandex_extend:true}]});
    await settle();
    assert.match(last(useful).children[1].textContent, /Дать его можно выше, в карточке Яндекса/);
    assert.doesNotMatch(last(useful).children[1].textContent, /заново/);
  }
  const verify = setup('#secret', {replies: [plugin('reconnect_wordpress')]});
  await settle();
  assert.match(verify.text(2), /Доступ проверяем/);
  assert.match(verify.elements.done.textContent, /доступ к сайту нужно проверить еще раз/);
  const team = setup('#secret', {replies: [code('staff'), code('done')]});
  await settle();
  assert.match(last(team).children[1].textContent, /займется тот, кто прислал ссылку/);
  assert.match(team.elements.done.textContent, /^Доступ получен, но счетчик/);
  assert.equal(await team.tick(), true);
  // ---- раунд 14 (№1206) ----
  // пункт 17: два чтения разом, старое пришло последним, хотя новое экрана не изменило: кнопки остаются
  const slowly = () => { let give; const later = new Promise(yes => { give = yes; }); return {later, give: data => give({ok:true, json:async () => data})}; };
  const [stale, fresh] = [slowly(), slowly()];
  const twice = setup('#secret', {replies: [status, stale, fresh, half]});
  await settle();
  twice.back(); twice.online();
  fresh.give(status); await settle();
  stale.give({...status, held:true, site:null}); await settle();
  assert.equal(twice.elements.done.hidden, true);
  assert.ok(button(twice.card(0), READ));
  await twice.back(); await settle(); // следующее чтение принимается
  assert.equal(twice.text(0), 'Яндекс | Подключено');
  // новое чтение сорвалось: старое все равно свежее экрана
  const only = slowly();
  const single = setup('#secret', {replies: [status, only, 503]});
  await settle();
  single.back(); single.online(); await settle();
  only.give(half); await settle();
  assert.equal(single.text(0), 'Яндекс | Подключено');
  // пункт 18: ответ на запись потерян любым способом: состояние перечитываем, запись не повторяем
  const joinedTg = {...ready, telegram:{status:'connected', channel:'kuhni', channel_title:'Кухни', autopost:true}};
  for (const lostReply of [undefined, 'torn', 502]) {
    for (const [before, index, label, path, after, words] of [
      [status, 0, 'Пропустить', 'skip', {...status, yandex:step('skipped')}, /Пропущено/],
      [status, 1, 'Пропустить', 'skip', {...status, google:step('skipped')}, /Пропущено/],
      [{...ready, telegram:tg('none')}, 2, 'Подключить Telegram', 'telegram/code', {...ready, telegram:tg('waiting', {expires_at:'1'})}, /Порядок: опубликуйте отдельным постом/],
      [{...ready, telegram:found}, 2, 'Да, разрешить и подключить', 'telegram/confirm', joinedTg, /Канал «Кухни».*подключен/]]) {
      const page = setup('#secret', {replies: [before, lostReply, after]});
      await settle();
      await page.press(index, label);
      assert.deepEqual(page.calls.map(c => c[0].slice('/access-link/'.length)), ['status', path, 'status']);
      assert.match(page.text(index), words);
      assert.match(page.elements.notice.textContent, /^Ответ не дошел\. Ниже то, что известно сейчас/);
    }
  }
  // отказ сервера это ответ: лишнего чтения нет. Известный код и при 5xx отказ
  for (const reply of [422, {error:'network', code:503}]) {
    const page = setup('#secret', {replies: [{...ready, telegram:found}, reply]});
    await settle();
    await page.press(2, 'Да, разрешить и подключить');
    assert.equal(page.calls.length, 2);
    assert.equal(page.elements.content.hidden, false);
  }
  // и перечитать не вышло: прежних кнопок нет, «Повторить», сеть и опрос только читают
  for (const [heal, before, index, label, end] of [[page => page.elements.retry.onclick(), status, 0, 'Пропустить', {...status, yandex:step('skipped')}],
    [page => page.online(), status, 0, 'Пропустить', {...status, yandex:step('skipped')}],
    [page => page.restore(), status, 0, 'Пропустить', {...status, yandex:step('skipped')}],
    [page => page.tick(), {...ready, telegram:tg('waiting', {expires_at:'1'})}, 1, null, joinedTg]]) {
    const page = setup('', {search:'?login=google', storage:{echo_access_token:'secret'}, replies: [before, undefined, undefined, end]});
    await settle(); await settle();
    if (label) await page.press(index, label);
    else await button(last(page), 'Показать новый код').onclick();
    assert.equal(page.elements.content.hidden, true);
    assert.equal(page.elements.retry.hidden, false);
    assert.match(page.elements.notice.textContent, /неизвестно.*«Повторить»/);
    await heal(page); await settle();
    assert.equal(page.calls.length, 4);
    assert.equal(page.calls[3][0], '/access-link/status');
    assert.equal(page.elements.content.hidden, false);
    assert.equal(page.elements.retry.hidden, true);
    assert.equal(page.elements.notice.textContent, ''); // «вход не завершился» второй раз не говорим
  }
  // опрос и повтор тоже сорвались: слова о неизвестном исходе остаются
  const cutOff = setup('#secret', {replies: [{...ready, telegram:tg('waiting', {expires_at:'1'})}]});
  await settle();
  await button(last(cutOff), 'Показать новый код').onclick();
  await cutOff.tick(); await settle();
  assert.equal(cutOff.calls.length, 4);
  assert.match(cutOff.elements.notice.textContent, /Прошел ли последний шаг, пока неизвестно/);
  // зависло само чтение, действия не было: прежний экран остается
  const onlyRead = setup('#secret', {replies: [status, 'hang', half]});
  await settle();
  onlyRead.restore(); await settle();
  onlyRead.expire(); await settle();
  assert.equal(onlyRead.calls.length, 2);
  assert.equal(onlyRead.elements.content.hidden, false);
  assert.match(onlyRead.elements.notice.textContent, /Не удалось продолжить/);
  await onlyRead.online(); await settle();
  assert.equal(onlyRead.text(0), 'Яндекс | Подключено');
  // пункт 32: ссылка погашена, страницу вернули из истории: не перечитываем, сообщение остается
  const buried = setup('#secret', {replies: [status, 410, 503]});
  await settle();
  await buried.back(); await settle();
  await buried.restore(); await settle();
  await buried.online(); await settle();
  assert.equal(buried.calls.length, 2);
  assert.match(buried.elements.notice.textContent, /больше не действует/);
  assert.equal(buried.elements.retry.hidden, true);
  const alive = setup('#secret', {replies: [status, half]}); // действующую перечитываем, как раньше
  await settle();
  await alive.restore(); await settle();
  assert.equal(alive.text(0), 'Яндекс | Подключено');
  { // шаг GitHub: сайт из репозитория, вход в Echo AI не нужен
  const hub = (state, more = {}) => ({...ready, github:{status:state, reason:null, main:true, ready:false, merge:true, app:true,
    app_page:'https://github.com/apps/echo-ai-clients', ...more}});
  const words = node => [node.textContent, ...node.children.flatMap(words)].filter(Boolean).join(' | ');
  const every = node => [node, ...node.children.flatMap(every)];
  const box = page => every(last(page)).find(c => c.tag === 'input' && c.type === 'checkbox');
  const agree = page => { const item = box(page); item.checked = true; item.onchange(); };
  const TO_GITHUB = 'https://github.com/apps/echo-ai-clients/installations/new?state=s';
  const repoStep = setup('#secret', {replies: [hub('pending'), {url:TO_GITHUB}]});
  await settle();
  assert.equal(last(repoStep).children[0].textContent, 'Сайт на GitHub');
  assert.equal(repoStep.elements.done.hidden, true); // без шага статьям некуда выходить
  // до кнопки: права, что меняем, как отозвать, кому переслать, полные условия
  assert.match(words(last(repoStep)), /перешлите ему эту ссылку.*Входить в Echo AI не нужно.*Что попросим: читать файлы.*Что меняем на сайте.*не раньше чем через час.*в любой ветке.*Как отозвать.*Configure.*Полные условия.*Rulesets.*Разрешаю приложению Echo AI.*Подключить GitHub/);
  await button(last(repoStep), 'Подключить GitHub').onclick(); // без отметки не уводим
  assert.equal(repoStep.calls.length, 1);
  assert.match(repoStep.elements.notice.textContent, /Поставьте отметку/);
  agree(repoStep);
  await button(last(repoStep), 'Подключить GitHub').onclick();
  const asked1 = repoStep.calls.at(-1);
  assert.equal(asked1[0], '/access-link/github/start');
  assert.deepEqual({...asked1[1], consent_version:''}, {token:'secret', consent:true, consent_version:'', mode:'install'});
  assert.match(asked1[1].consent_version, /^\d{4}-\d{2}-\d{2}\.link/);
  assert.deepEqual(repoStep.visits, [TO_GITHUB]);
  assert.equal(repoStep.storage.echo_access_token, 'secret');
  for (const address of ['https://github.com.evil.test/apps', 'http://github.com/apps', 'https://api.github.com/x', 'https://github.com:444/x']) {
    const evil = setup('#secret', {replies: [hub('pending'), {url:address}]});
    await settle();
    agree(evil);
    await button(last(evil), 'Подключить GitHub').onclick();
    assert.deepEqual(evil.visits, []);
  }
  const had = setup('#secret', {replies: [hub('pending'), {url:'https://github.com/login/oauth/authorize?state=s'}]});
  await settle();
  agree(had);
  await button(last(had), 'Приложение уже установлено').onclick();
  assert.equal(had.calls.at(-1)[1].mode, 'authorize');
  // движок не узнали: спрашиваем, но никого не держим
  const maybe = setup('#secret', {replies: [hub('pending', {main:false})]});
  await settle();
  assert.match(words(last(maybe)), /Файлы вашего сайта лежат на GitHub\?.*пропустите шаг или перешлите/);
  assert.equal(maybe.elements.done.hidden, false);
  const asked2 = last(maybe).children.find(c => c.tag === 'details'); // условия свернуты под «Да», «Пропустить» на виду
  assert.equal(asked2.children[0].textContent, 'Да, сайт лежит на GitHub');
  assert.equal(asked2.open, false);
  assert.match(words(asked2), /перешлите ему.*Что попросим.*Как отозвать.*Разрешаю приложению.*Подключить GitHub/);
  assert.ok(last(maybe).children.find(c => c.textContent === 'Пропустить'));
  assert.equal(last(repoStep).children.filter(c => c.tag === 'details').length, 1); // главный шаг: только «Полные условия»
  // пропуск, передумать можно
  const passHub = setup('#secret', {replies: [hub('pending'), {github:hub('skipped').github}]});
  await settle();
  await button(last(passHub), 'Пропустить').onclick();
  assert.deepEqual(passHub.calls.at(-1), ['/access-link/github/skip', {token:'secret'}]);
  assert.match(words(last(passHub)), /Пропущено.*Подключить GitHub/);
  assert.equal(button(last(passHub), 'Пропустить'), undefined);
  assert.equal(passHub.elements.done.hidden, false);
  // главный шаг пропущен: статьям некуда выходить, «все сделаем мы» неправда; движок не узнали: обещание прежнее
  const NO_HUB = 'Без доступа к GitHub новые статьи на сайте выходить не будут. Подключить его можно и позже: ' +
    'откройте эту же ссылку, карточка «Сайт на GitHub».';
  assert.equal(passHub.elements.done.textContent, 'То, что вы подключили, получено. ' + NO_HUB);
  const said = async state => { const page = setup('#secret', {replies: [state]}); await settle(); return page.elements.done.textContent; };
  assert.equal(await said(hub('skipped', {main:false})), DONE);
  assert.equal(await said(hub('connected')), DONE);
  const bothOff = await said({...hub('skipped'), yandex:step('skipped')});
  assert.match(bothOff, /^То, что вы подключили, получено\. Без Яндекса.*Без доступа к GitHub/);
  const staffSite = why => ({...hub('skipped'), site:{wordpress:null, dns:null, google:null, code:{status:'staff', why}}});
  const noHttps = await said(staffSite('no_https'));
  assert.ok(noHttps.startsWith('Доступ получен, но на сайте не работает защищенное соединение (https). Попросите') && noHttps.endsWith(' ' + NO_HUB), noHttps);
  const withCode = await said({...hub('skipped'), site:{wordpress:null, dns:null, google:null, code:{status:'ready', text:'x', steps:['Шаг'], counter:true}}});
  assert.equal(withCode, 'То, что вы подключили, получено. Осталось поставить код на сайт: это делает тот, кто ведет сайт. ' + NO_HUB);
  for (const [tag, start] of [[false, /На сайте не работает.*бесплатный сертификат/], [true, /^Счетчик на сайте \| Счетчик работает, но.*https.*бесплатный сертификат/]]) {
    const page = setup('#secret', {replies: [{...ready, site:{wordpress:null, dns:null, google:null, code:{status:'staff', why:'no_https', tag}}}]});
    await settle();
    assert.match(words(last(page)), start);
    assert.doesNotMatch(words(last(page)), /Дальше этим займется/);
    const total = page.elements.done.textContent;
    assert.equal(total.split('(https)').length, 2, total); // причина названа и в итоге, один раз
    if (tag) assert.match(total, /^Доступ получен, но сайт в Яндексе пока не подтвержден: на сайте не работает .*\(https\)\. Попросите/);
  }
  // возврат: подключено, вид статей еще проверяют; потом статьи выходят сами
  const backHub = (code, reply, more = []) => setup('', {storage:{echo_access_token:'secret'}, search:'?github=' + code, replies:[reply, ...more]});
  const linked = backHub('ok', hub('connected'));
  await settle();
  assert.match(words(last(linked)), /Подключено.*Осталось проверить, как статьи встанут.*команда Echo AI.*Отозвать доступ/);
  assert.doesNotMatch(words(last(linked)), /ничего не нужно/);
  assert.equal(linked.elements.notice.textContent, '');
  assert.deepEqual(linked.replaced, ['/access-link']);
  assert.equal(every(last(linked)).find(c => c.tag === 'a').href, 'https://github.com/apps/echo-ai-clients');
  assert.equal(linked.elements.done.hidden, false);
  const works = setup('#secret', {replies: [hub('connected', {ready:true})]});
  await settle();
  assert.match(words(last(works)), /статьи будут выходить на сайте сами/);
  const byHand = setup('#secret', {replies: [hub('connected', {ready:true, merge:false, app:false})]});
  await settle();
  assert.match(words(last(byHand)), /приходить запросами на GitHub.*Доступ дали ключом/);
  assert.doesNotMatch(words(last(byHand)), /сами\.|Configure/);
  // приложение уже стоит: GitHub назад не вернет, путь назад сказан заранее
  const stands = setup('#secret', {replies: [hub('failed', {reason: 'denied'})]});
  await settle();
  assert.match(words(last(stands)), /уже стоит.*сам сюда не вернет.*«Save», откройте эту ссылку еще раз и нажмите «Приложение уже установлено»/);
  // отказ, «назад», закрытая вкладка, нет репозитория, чужой репозиторий: понятно и можно повторить
  for (const [state, reason, said] of [['failed', 'denied', /не подтвердили доступ/], ['waiting', null, /уже отметили\? Нажмите «Приложение уже установлено»/],
    ['waiting', 'expired', /не закончили.*ссылка действует/], ['failed', 'no_repo', /не нашлось репозитория/], ['failed', 'installed', /осталось подтвердить вход/],
    ['failed', 'not_this_site', /не указан адрес сайта.*Website/], ['failed', 'repo_taken', /уже подключен к другому сайту/],
    ['lost', 'app_removed', /перестал работать.*удалено из GitHub/], ['failed', 'novyj_kod', /не подключился/]]) {
    const item = setup('#secret', {replies: [hub(state, {reason})]});
    await settle();
    assert.match(words(last(item)), said);
    for (const label of ['Подключить GitHub', 'Приложение уже установлено', 'Пропустить']) assert.ok(button(last(item), label), state + label);
    assert.equal(item.elements.done.hidden, true);
  }
  const refusedHub = backHub('denied', hub('failed', {reason:'denied'}));
  await settle();
  assert.equal(refusedHub.elements.notice.textContent, ''); // причина уже в карточке
  assert.match(words(last(refusedHub)), /не подтвердили доступ/);
  const askedHub = backHub('requested', hub('requested'));
  await settle();
  assert.equal(askedHub.elements.notice.textContent, ''); // карточка «Ждем владельца» говорит то же
  const heldHub = backHub('denied', {...hub('failed', {reason:'denied'}), held:true});
  await settle();
  assert.match(heldHub.elements.notice.textContent, /не подтвердили доступ/); // карточек на паузе нет
  // код из адреса не из списка и не текст: своих слов страница из него не берет
  // карточка другого состояния причины не называет: ее говорит сообщение
  const unsaid = backHub('denied', hub('pending'));
  await settle();
  assert.match(unsaid.elements.notice.textContent, /не подтвердили доступ/);
  const strange = backHub('constructor', hub('pending'));
  await settle();
  assert.match(strange.elements.notice.textContent, /не подключился/);
  // заявка владельцу организации: «Готово» не держим, продолжить можно по той же ссылке
  const approve = setup('#secret', {replies: [hub('requested'), {url:'https://github.com/login/oauth/authorize?state=s'}]});
  await settle();
  assert.match(words(last(approve)), /Ждем владельца организации.*Владелец одобрил, продолжить/);
  assert.match(approve.elements.done.textContent, /^Пока от вас ничего не нужно\. Когда владелец организации одобрит.*Владелец одобрил, продолжить/);
  assert.doesNotMatch(approve.elements.done.textContent, /тот, кто ведет сайт/);
  agree(approve);
  await button(last(approve), 'Владелец одобрил, продолжить').onclick();
  assert.equal(approve.calls.at(-1)[1].mode, 'authorize');
  // несколько репозиториев: выбор, отказ оставляет список, удача его убирает
  const items = [{installation_id:1, repository_id:2, repo:'acme/site', names_site:true}, {installation_id:1, repository_id:3, repo:'acme/api'}];
  const many = backHub('choose', hub('choosing'), [{items, more:true, whole_account:true},
    {error:'not_this_site', code:422}, {github:hub('connected').github}]);
  await settle(); await settle();
  assert.deepEqual(many.calls[1], ['/access-link/github/choices', {token:'secret'}]);
  assert.equal(many.elements.notice.textContent, ''); // карточка сама просит выбрать: сообщение ее не закрывает (#1206, 43)
  assert.match(words(last(many)), /acme\/site \(в нем указан адрес этого сайта\).*acme\/api(?! \().*все репозитории аккаунта.*Показаны не все/);
  await button(last(many), 'Подключить выбранный').onclick();
  assert.equal(many.calls.length, 2); // не выбрали: сервер не трогаем
  const pick = every(last(many)).filter(c => c.type === 'radio')[1];
  pick.checked = true; pick.onchange();
  await button(last(many), 'Подключить выбранный').onclick();
  assert.deepEqual(many.calls.at(-1), ['/access-link/github/choose', {token:'secret', installation_id:1, repository_id:3}]);
  assert.match(many.elements.notice.textContent, /не указан адрес сайта/);
  await button(last(many), 'Подключить выбранный').onclick();
  assert.match(words(last(many)), /Подключено/);
  const elsewhere = setup('#secret', {replies: [hub('choosing'), {error:'no_choice', code:404}]});
  await settle(); await settle();
  assert.match(words(last(elsewhere)), /устарел или открыт в другом браузере.*Приложение уже установлено/);
  // охрана убрала репозитории аккаунта Echo AI: сказано до кнопки, и чужой выбирать не просим
  // список обрезан: нужный репозиторий мог не поместиться, совет один, про «показаны не все»
  for (const [hidden, more, want] of [[true, false, true], [false, false, false], [true, true, false]]) {
    const cut = backHub('choose', hub('choosing'), [{items, more, whole_account:false, hidden}]);
    await settle();
    const said = words(last(cut));
    assert.equal(/где лежит программа Echo AI, подключить нельзя.*ничего не выбирайте.*Подключить выбранный/.test(said), want, said);
    assert.equal(/Показаны не все\. Оставьте приложению/.test(said), more, said);
  }
  const slow = setup('#secret', {replies: [hub('choosing'), 502, {items, more:false, whole_account:false}]});
  await settle(); await settle();
  await button(last(slow), 'Показать список').onclick();
  await settle(); await settle();
  assert.match(words(last(slow)), /acme\/site/);
  // отключили в кабинете, шаг закончили в другом окне, ссылка погашена
  const offHub = setup('#secret', {replies: [hub('off')]});
  await settle();
  assert.match(words(last(offHub)), /Отключено.*попросите новую ссылку/);
  assert.equal(offHub.elements.done.hidden, true);
  const twice = setup('#secret', {replies: [hub('pending'), {error:'already_connected'}, hub('connected')]});
  await settle();
  agree(twice);
  await button(last(twice), 'Подключить GitHub').onclick();
  assert.match(words(last(twice)), /Подключено/);
  assert.match(twice.elements.notice.textContent, /уже подключен/);
  const buriedHub = setup('#secret', {replies: [hub('pending'), 410]});
  await settle();
  agree(buriedHub);
  await button(last(buriedHub), 'Подключить GitHub').onclick();
  assert.match(buriedHub.elements.notice.textContent, /больше не действует/);
  assert.equal(buriedHub.elements.content.hidden, true);
  // вернулись в браузер без секрета ссылки
  const lone = setup('', {search:'?github=requested'});
  assert.match(lone.elements.notice.textContent, /Заявка отправлена.*откройте ссылку из сообщения/);
  }
  {
  // соцсети: вопрос, затем шаги только для отмеченного
  const every = ['tg', 'vk', 'dzen'], soc = (over = {}) => ({offer:every, chosen:null, vk:{status:'none'}, dzen:null, ...over});
  const calm = {...status, yandex:step('connected'), google:step('connected')}, noTg = tg('none');
  const titles = page => page.elements.cards.children.map(c => c.children[0].textContent);
  const box = (page, index, name) => page.card(index).children.filter(c => c.tag === 'label')
    .find(c => c.children[1].textContent.startsWith(name)).children[0];
  const tick = (page, index, name, on = true) => { const b = box(page, index, name); b.checked = on; b.onchange(); };
  const input = card => { const find = e => e.tag === 'input' ? e : e.children.map(find).find(Boolean); return find(card); };
  const asks = setup('#secret', {replies: [{...calm, telegram:noTg, social:soc()}, {social:soc({chosen:['vk']})},
    {error:'no_wall_right', code:422}, {social:soc({chosen:['vk'], vk:{status:'connected', group:'Кухни', autopost:true}})}]});
  await settle();
  assert.deepEqual(titles(asks), ['Яндекс', 'Google', 'Какие соцсети у вас есть?']);
  assert.equal(asks.elements.done.hidden, true);
  await asks.press(2, 'Продолжить');
  assert.match(asks.elements.notice.textContent, /Отметьте, что у вас есть/);
  assert.equal(asks.calls.length, 1);
  tick(asks, 2, 'Канал в Дзене'); // Дзен берет посты из Telegram: отмечаются и снимаются вместе
  assert.equal(box(asks, 2, 'Telegram').checked, true);
  tick(asks, 2, 'Telegram', false);
  assert.equal(box(asks, 2, 'Канал в Дзене').checked, false);
  tick(asks, 2, 'Сообщество');
  await asks.press(2, 'Продолжить');
  assert.deepEqual(asks.calls[1], ['/access-link/social/choose', {token:'secret', channels:['vk']}]);
  assert.deepEqual(titles(asks), ['Яндекс', 'Google', 'Соцсети для анонсов', 'Сообщество ВКонтакте']);
  await asks.press(3, 'Разрешить и подключить');
  assert.equal(asks.calls.length, 2); // пустой ключ не отправляем
  const all = e => [e, ...e.children.flatMap(all)];
  const named = (card, label) => all(card).find(e => e.ariaLabel === label);
  const field = named(asks.card(3), 'Ключ сообщества ВКонтакте'); field.value = ' vk1.key '; field.oninput();
  assert.equal(field.type, 'password');
  await asks.press(3, 'Разрешить и подключить');
  assert.match(asks.elements.notice.textContent, /нет доступа к стене/);
  assert.equal(named(asks.card(3), 'Ключ сообщества ВКонтакте').value, ' vk1.key '); // отказ не стирает введенное
  await asks.press(3, 'Разрешить и подключить');
  assert.deepEqual(asks.calls[3][1], {token:'secret', key:'vk1.key', consent:true, consent_version:asks.calls[3][1].consent_version});
  assert.match(asks.text(3), /Подключено.*«Кухни»/);
  assert.equal(asks.elements.done.hidden, false);
  assert.ok(!JSON.stringify(asks.storage).includes('vk1.key'));
  // ссылка на ключи сообщества: номер из адреса сразу, короткое имя спрашиваем у сервера
  const paste = setup('#secret', {replies: [{...calm, telegram:noTg, social:soc({chosen:['vk']})},
    {url:'https://vk.ru/club5?act=tokens', problem:null}, {url:null, problem:'not_group'}]});
  await settle();
  const linkOf = () => all(paste.card(3)).find(e => e.tag === 'a' && e.textContent === 'Открыть ключи ВКонтакте');
  const type = text => { const f = named(paste.card(3), 'Ссылка на сообщество ВКонтакте'); f.value = text; f.oninput(); };
  assert.equal(linkOf(), undefined);
  for (const [typed, name] of [['vk.ru/club244657570', 'club244657570'], ['m.vk.com/public123', 'club123'],
    ['123', 'club123'], [' https://www.vk.com/event77 ', 'club77']]) {
    type(typed);
    assert.equal(linkOf().href, 'https://vk.ru/' + name + '?act=tokens');
  }
  await all(paste.card(3)).find(e => e.textContent === 'Скопировать ссылку').onclick();
  assert.deepEqual(paste.copied, ['https://vk.ru/club77?act=tokens']);
  for (const typed of ['vk.com', 'vk.com/id5', 'https://t.me/kanal', 'javascript:alert(1)', 'vk.com.evil.ru/x', '']) {
    type(typed);
    assert.equal(linkOf(), undefined, typed);
  }
  assert.equal(paste.calls.length, 1); // с номером и с чужим адресом сервер не спрашиваем
  type('vk.com/kuhni');
  assert.match(all(paste.card(3)).map(e => e.textContent).join(' '), /Определяем номер сообщества/);
  await paste.tick();
  assert.deepEqual(paste.calls[1], ['/access-link/social/vk-page', {token:'secret', address:'kuhni'}]);
  assert.equal(linkOf().href, 'https://vk.ru/club5?act=tokens');
  type('vk.com/ivan');
  await paste.tick();
  assert.equal(linkOf(), undefined);
  assert.match(all(paste.card(3)).map(e => e.textContent).join(' '), /Не нашли такое сообщество/);
  type('vk.com/offline'); // сервер не ответил: угаданной ссылки нет, путь по меню открыт
  await paste.tick();
  assert.equal(linkOf(), undefined);
  assert.match(all(paste.card(3)).map(e => e.textContent).join(' '), /Не смогли узнать номер/);
  assert.equal(all(paste.card(3)).find(e => e.tag === 'details').open, true);
  // ничего нет: шагов нет, страница закончена, ответ можно изменить
  const nothing = setup('#secret', {replies: [{...calm, telegram:noTg, social:soc()}, {social:soc({chosen:[]})}]});
  await settle();
  await nothing.press(2, 'Ничего из этого нет');
  assert.deepEqual(nothing.calls[1][1].channels, []);
  assert.match(nothing.text(2), /соцсетей нет.*Изменить выбор/);
  assert.equal(nothing.elements.done.hidden, false);
  nothing.press(2, 'Изменить выбор');
  assert.equal(titles(nothing)[2], 'Какие соцсети у вас есть?');
  // Дзен ждет Telegram, затем дает шаги с готовым адресом канала; подключенное заново не спрашиваем
  const joinedTg2 = {status:'connected', channel:'kuhni', channel_title:'Кухни', autopost:true};
  const waits = setup('#secret', {replies: [{...calm, telegram:noTg, social:soc({chosen:['tg', 'dzen']})}]});
  await settle();
  assert.deepEqual(titles(waits).slice(2), ['Соцсети для анонсов', 'Telegram-канал', 'Канал в Дзене']);
  assert.match(waits.text(4), /Сначала подключите его выше/);
  const zen = setup('#secret', {replies: [{...calm, telegram:joinedTg2, social:soc({chosen:['tg', 'dzen']})},
    {error:'bad_url', code:422}, {social:soc({chosen:['tg', 'dzen'], dzen:'https://dzen.ru/kuhni'})}]});
  await settle();
  const sync = zen.card(4).children.find(c => c.tag === 'ol').children[3];
  await sync.children.find(c => c.textContent === 'Скопировать адрес Telegram-канала').onclick();
  assert.deepEqual(zen.copied, ['https://t.me/kuhni']);
  input(zen.card(4)).value = 'dzen.ru/a/1'; input(zen.card(4)).oninput();
  await zen.press(4, 'Готово, сохранить адрес');
  assert.match(zen.elements.notice.textContent, /Ссылка на статью не подойдет/);
  await zen.press(4, 'Готово, сохранить адрес');
  assert.match(zen.text(4), /Адрес сохранен.*проверьте, что он появился и в Дзене/);
  const closed = setup('#secret', {replies: [{...calm, telegram:{...joinedTg2, channel:null}, social:soc({chosen:['tg', 'dzen']})}]});
  await settle();
  assert.match(closed.text(4), /только из открытого Telegram-канала/);
  await closed.press(4, 'Пропустить');
  // пропуск ответ не меняет: запроса нет, выбор на месте, страница закончена, вернуться можно
  assert.equal(closed.calls.length, 1);
  assert.match(closed.text(2), /Вы выбрали: Telegram-канал, Канал в Дзене/);
  assert.match(closed.text(4), /Пропущено/);
  assert.equal(closed.elements.done.hidden, false);
  await closed.press(4, 'Подключить сейчас');
  assert.match(closed.text(4), /только из открытого Telegram-канала/);
  assert.equal(closed.elements.done.hidden, true);
  // пропуск переживает уход в Яндекс и обратно, единственная пропущенная соцсеть не превращается в «соцсетей нет»
  const onlyVk = {...calm, telegram:noTg, social:soc({chosen:['vk']})};
  const later = setup('#secret', {replies: [onlyVk]});
  await settle();
  await later.press(3, 'Пропустить');
  assert.equal(later.storage.echo_access_net_skip, 'vk');
  const back = setup('', {storage: {echo_access_token:'secret', echo_access_net_skip:'vk'}, replies: [onlyVk]});
  await settle();
  assert.match(back.text(2), /Вы выбрали: Сообщество ВКонтакте/);
  assert.match(back.text(3), /Пропущено/);
  // уже подключенное остается в ответе и не спрашивается
  const partly = setup('#secret', {replies: [{...calm, telegram:joinedTg2, social:soc()}, {social:soc({chosen:['tg']})}]});
  await settle();
  assert.equal(partly.card(2).children.filter(c => c.tag === 'label').length, 2);
  await partly.press(2, 'Ничего из этого нет');
  assert.deepEqual(partly.calls[1][1].channels, ['tg']);
  }
  console.log('Переходы страницы проверены');
})().catch(error => { console.error(error); process.exitCode = 1; });
