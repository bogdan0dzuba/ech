import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, existsSync, readdirSync, statSync, writeFileSync, mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { postPage, readAlso } from '../lib/blog.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const fixtures = join(root, 'test', 'fixtures', 'blog');

function build(env = {}, blog = fixtures) {
  const out = mkdtempSync(join(tmpdir(), 'echo-site-'));
  const res = execFileSync('node', [join(root, 'build.mjs')], {
    env: { PATH: process.env.PATH, SITE_OUT: out, BLOG_DIR: blog, UPDATES_DIR: join(root, 'test', 'fixtures', 'updates'), BUILD_DATE: '2026-12-08', ...env }, encoding: 'utf8',
  });
  return { out, res };
}
const read = (out, p) => readFileSync(join(out, p), 'utf8');
function walk(dir, acc = []) {
  for (const f of readdirSync(dir)) { const p = join(dir, f); statSync(p).isDirectory() ? walk(p, acc) : acc.push(p); }
  return acc;
}

const { out } = build();
// Файл подтверждения прав Вебмастера (yandex_<код>.html) это не страница сайта: его текст задан Яндексом.
// Файл подтверждения Search Console (ровно один, имя названо целиком) тоже не страница: его текст задан Google.
const publicHtml = walk(out).filter((f) => f.endsWith('.html') && !f.includes('/demo/') && !/\/yandex_[0-9a-f]{16}\.html$/.test(f) && !f.endsWith('/google30636d52e6c2baf3.html'));

test('title страниц сайта 50-60 символов, description до 160, canonical на странице', () => {
  for (const f of publicHtml) {
    if (f.endsWith('404.html')) continue;
    const h = readFileSync(f, 'utf8');
    const title = h.match(/<title>(.*?)<\/title>/)[1].replace(/&amp;/g, '&');
    assert.ok(title.length >= 50 && title.length <= 60, `${f}: title ${title.length}: ${title}`);
    const d = h.match(/<meta name="description" content="(.*?)">/)[1];
    assert.ok(d.length <= 160 && d.length >= 70, `${f}: description ${d.length}`);
    assert.match(h, /<link rel="canonical" href="https:\/\/echo-ai\.tech\//);
    assert.match(h, /<h1[ >]/);
    assert.equal((h.match(/<h1[ >]/g) || []).length, 1, `${f}: ровно один h1`);
  }
});

test('метатег Дзена стоит один раз и только на главной', () => {
  assert.equal(read(out, 'index.html').match(/<meta name="zen-verification" content="[A-Za-z0-9]{64}">/g).length, 1);
  assert.doesNotMatch(read(out, 'kontakty/index.html'), /zen-verification/);
});

test('нет буквы «ё», JSON-LD разбирается, обязательные типы на месте', () => {
  for (const f of publicHtml) {
    const h = readFileSync(f, 'utf8');
    assert.ok(!/ё/i.test(h), `${f}: буква ё`);
    const ld = JSON.parse(h.match(/<script type="application\/ld\+json">(.*?)<\/script>/s)[1]);
    const types = ld['@graph'].map((x) => x['@type']);
    assert.ok(types.includes('Organization') && types.includes('WebSite'));
  }
  const post = read(out, 'blog/primer-stati/index.html');
  assert.match(post, /"@type":"BlogPosting"/);
  assert.match(post, /"@type":"BreadcrumbList"/);
});

test('сайт открыт для поиска, карта сайта только из открытых страниц; SITE_INDEX=0 закрывает все (решение 1567)', () => {
  const robots = (dir, p) => read(dir, p).match(/<meta name="robots" content="([^"]+)">/)[1];
  // пустая переменная репозитория (так GitHub отдает незаданную vars.*) сайт не закрывает
  for (const dir of [out, build({ SITE_INDEX: '' }).out]) {
    const urls = [...read(dir, 'sitemap.xml').matchAll(/<loc>https:\/\/echo-ai\.tech\/([^<]*)<\/loc>/g)].map((m) => m[1]);
    assert.ok(urls.includes('') && urls.includes('kejs/lida/') && urls.includes('oferta/'));
    for (const u of urls) assert.match(robots(dir, `${u}index.html`), /^index, follow/, u);
    for (const u of ['kabinet/index.html', '404.html']) assert.match(robots(dir, u), /^noindex/, u);
    assert.match(read(dir, 'demo/index.html'), /noindex/);
    assert.match(read(dir, 'demo/index.html'), /<meta name="description" content="[^"]{50,300}"/);
    assert.match(read(dir, 'demo/index.html'), /<link rel="canonical" href="https:\/\/echo-ai\.tech\/demo\/"/);
    assert.ok(!urls.includes('kabinet/') && !urls.includes('demo/'));
  }
  const closed = build({ SITE_INDEX: '0' }).out;
  for (const f of walk(closed).filter((x) => x.endsWith('index.html'))) assert.match(readFileSync(f, 'utf8'), /name="robots" content="noindex/, f);
});

test('личной почты на сайте нет ни на одной странице', () => {
  for (const f of walk(out)) assert.ok(!/@(gmail|yandex|mail|ya)\.(com|ru)/i.test(readFileSync(f, 'utf8')), f);
});

test('контакты: почта и оператор те же, что в политике и оферте; CONTACT_EMAIL заменяет почту', () => {
  const k = read(out, 'kontakty/index.html').match(/<main id="main">.*<\/main>/s)[0];
  for (const x of ['mailto:info@echo-ai.tech', 'Дзюба Богдан Александрович', 'ИНН 780457701365', 'ОГРНИП 325784700177463']) assert.ok(k.includes(x), x);
  assert.match(read(out, 'index.html'), /"legalName":"ИП Дзюба Богдан Александрович"/);
  assert.match(read(build({ CONTACT_EMAIL: 'a@example.com' }).out, 'kontakty/index.html'), /mailto:a@example\.com/);
});

test('уведомление о cookie: на каждой странице со счетчиком, отказ проверяется до кода счетчика', () => {
  for (const f of publicHtml) {
    const h = readFileSync(f, 'utf8');
    for (const id of ['ck', 'ck-open']) assert.equal(h.split(`id="${id}"`).length, 2, `${f}: ${id}`);
    assert.ok(h.includes("localStorage.getItem('echo-metrika')==='off'"), f);
    assert.ok(h.indexOf("localStorage.getItem('echo-metrika')==='off'") < h.indexOf('if(!window.echoNoMetrika){'), f);
    assert.ok(h.indexOf('if(!window.echoNoMetrika){') < h.indexOf('tag.js'), f);
  }
  assert.match(read(out, 'index.html'), /data-ck="off">Отключить статистику/);
  assert.match(read(out, 'politika-konfidencialnosti/index.html'), /кнопкой «Отключить статистику»/);
  const off = read(build({ METRIKA_ID: 'off' }).out, 'index.html');
  assert.ok(!off.includes('id="ck"') && !off.includes('echoNoMetrika'));
});

// Исполняет встроенные скрипты страницы с подставным браузером: проверяем поведение, а не только текст.
function openPage(html, store) {
  const listeners = {}; const calls = [];
  const el = (id) => ({ hidden: true, addEventListener: (_, fn) => { listeners[id] = fn; }, querySelector: () => ({ focus() {} }) });
  const nodes = { ck: el('ck'), 'ck-open': el('ck-open') };
  const localStorage = store
    ? { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } }
    : { getItem() { throw new Error('закрыто'); }, setItem() { throw new Error('закрыто'); } };
  const loaded = [];
  const document = {
    documentElement: { classList: { add() {} } }, getElementById: (id) => nodes[id], createElement: () => ({}),
    getElementsByTagName: () => [{ parentNode: { insertBefore: (k) => loaded.push(k.src) } }],
  };
  const window = { document, localStorage };
  const ctx = vm.createContext(Object.assign(window, { window }));
  for (const [, code] of html.matchAll(/<script>([\s\S]*?)<\/script>/g)) vm.runInContext(code, ctx);
  if (loaded.length) ctx.ym = (...a) => calls.push(a);
  const click = (v) => listeners.ck({ target: { getAttribute: () => v } });
  return { bar: nodes.ck, link: nodes['ck-open'], reopen: () => listeners['ck-open'](), click, loaded, calls };
}

test('уведомление о cookie работает: выбор хранится, отказ останавливает счетчик, вернуть можно из подвала', () => {
  const h = read(out, 'index.html');
  const store = {};
  let p = openPage(h, store);
  assert.ok(!p.bar.hidden && !p.link.hidden && p.loaded.length === 1);
  p.click(null); // нажатие мимо кнопок ничего не меняет
  assert.ok(!p.bar.hidden && !Object.keys(store).length);
  p.click('on');
  assert.ok(p.bar.hidden && !p.calls.length);
  p = openPage(h, store);
  assert.ok(p.bar.hidden && p.loaded.length === 1);
  p.reopen();
  assert.ok(!p.bar.hidden);
  p.click('off');
  assert.ok(p.bar.hidden);
  assert.deepEqual(JSON.parse(JSON.stringify(p.calls)), [[114964106, 'destruct']]);
  p = openPage(h, store);
  assert.ok(p.bar.hidden && !p.loaded.length, 'после отказа счетчик не загружается');
  p.reopen(); p.click('on');
  assert.equal(openPage(h, store).loaded.length, 1);
  // хранилище браузера закрыто: страница не падает, отказ действует на этой странице
  p = openPage(h, null);
  assert.ok(!p.bar.hidden);
  p.click('off');
  assert.ok(p.bar.hidden && p.calls.length === 1);
});

test('SITE_INDEX: опечатка останавливает сборку, а не оставляет сайт открытым', () => {
  for (const v of ['off', 'false', 'no']) assert.throws(() => build({ SITE_INDEX: v }), /SITE_INDEX/, v);
  assert.match(read(build({ SITE_INDEX: ' 0 ' }).out, 'index.html'), /content="noindex/);
});

test('тексты не обещают лишнего: выключенная проверка, площадки, чужие домены в примерах, индексация кейса', () => {
  const h = read(out, 'index.html');
  // проверка на странице выключена: ни кнопки «проверить», ни сроков автоматического отчета
  const off = read(build({ AUDIT_API: 'off' }).out, 'index.html');
  assert.ok(!/Проверить сайт бесплатно|5-10 секунд|часть отчета увидите сразу/.test(off));
  assert.equal((off.match(/Заказать бесплатный аудит/g) || []).length, 2);
  assert.match(off, /отправьте письмо, которое откроется/);
  assert.ok(/Проверить сайт бесплатно/.test(h) && /5-10 секунд/.test(h) && !/Заказать бесплатный аудит/.test(h));
  // полный отчет за контакт и только с согласием
  assert.ok(/оставить телефон или имя в Telegram и дать согласие/.test(h) && !/если написать нам на почту/.test(h));
  // площадки по оферте, п. 2.1: сайт, Telegram и ВКонтакте, остальное по договоренности
  assert.ok(!/VC\.ru|Одноклассники|\bMAX\b|Threads/.test(h));
  // блок об откликах: пример подписан, оговорка о малых данных на месте, без превосходных степеней
  const fb = h.slice(h.indexOf('id="otkliki"'), h.indexOf('id="kak-rabotaet"'));
  assert.ok(/тексты и выводы условные/.test(fb) && /Пока данных мало/.test(fb) && !/сам(ый|ая|ое) |лучш|гарант/i.test(fb));
  assert.ok(!/(konkurent|spravochnik|otzyvy|forum|dzen|vc)[\w-]*\.ru/.test(h));
  assert.match(read(out, 'kejs/lida/index.html'), /большинство статей в поиск еще не попало/);
});

test('черновики и сырой HTML в статьях не попадают в сборку', () => {
  assert.ok(!existsSync(join(out, 'blog', 'chernovik')));
  const post = read(out, 'blog/primer-stati/index.html');
  assert.ok(!post.includes('<script>alert'));
  assert.match(post, /<table>/);
  assert.match(read(out, 'sitemap.xml'), /blog\/primer-stati\//);
  assert.ok(!read(out, 'sitemap.xml').includes('chernovik'));
  assert.match(read(out, 'llms.txt'), /primer-stati/);
});

test('проверка статей: плохой title, ё, дубль slug, h1 в тексте', () => {
  const bad = mkdtempSync(join(tmpdir(), 'echo-bad-'));
  const mk = (name, fm, body = 'Текст.') => writeFileSync(join(bad, name), `---\n${fm}\n---\n${body}\n`);
  const good = 'description: "Описание достаточной длины для проверки."\ndate: 2026-12-01\nstatus: published';
  mk('01-a.md', `title: "Короткий"\n${good}`);
  assert.throws(() => build({}, bad), /title \d+ символов/);
  const t60 = 'Заголовок статьи нужной длины для проверки правила title';
  mk('01-a.md', `title: "${t60}"\n${good}`, 'Ещё текст');
  assert.throws(() => build({}, bad), /ё/);
  mk('01-a.md', `title: "${t60}"\n${good}`, '# Заголовок в теле');
  assert.throws(() => build({}, bad), /первого уровня/);
  mk('01-a.md', `title: "${t60}"\n${good}`);
  mk('02-a.md', `title: "${t60}"\n${good}`);
  assert.throws(() => build({}, bad), /уже занят/);
});

test('внутренние ссылки ведут на существующие страницы', () => {
  for (const f of publicHtml) {
    const h = readFileSync(f, 'utf8');
    for (const m of h.matchAll(/href="(\/[^"#?]*)(?:\?v=[0-9a-f]+)?(#[^"]*)?"/g)) {
      const p = m[1];
      const target = p.endsWith('/') ? join(out, p, 'index.html') : join(out, p);
      assert.ok(existsSync(target), `${f}: битая ссылка ${p}`);
    }
  }
});

test('Метрика: по умолчанию счетчик Echo AI 114964106 на каждой странице, один скрипт и один noscript, мусор отвергается, off отключает', () => {
  const idx = read(out, 'index.html');
  assert.equal((idx.match(/mc\.yandex\.ru\/metrika\/tag\.js/g) || []).length, 1);
  assert.ok(idx.includes('ym(114964106,"init"'));
  assert.ok(idx.includes('webvisor:true'));
  assert.equal((idx.match(/<noscript><div><img src="https:\/\/mc\.yandex\.ru\/watch\/114964106"/g) || []).length, 1);
  // noscript стоит в начале body, скрипт в head
  assert.ok(idx.indexOf('tag.js') < idx.indexOf('<body>') && idx.indexOf('<body>') < idx.indexOf('/watch/114964106'));
  // счетчик на всех страницах сайта, кроме файла подтверждения Вебмастера и демо-кабинета (publicHtml их уже исключает)
  for (const f of publicHtml) assert.ok(readFileSync(f, 'utf8').includes('ym(114964106,"init"'), `${f}: нет счетчика`);
  // пустая переменная репозитория (так GitHub отдает незаданную vars.*) не отключает счетчик
  assert.ok(read(build({ METRIKA_ID: '' }).out, 'index.html').includes('ym(114964106,"init"'));
  const m = build({ METRIKA_ID: '12345678' });
  assert.equal((read(m.out, 'index.html').match(/mc\.yandex\.ru\/metrika/g) || []).length, 1);
  assert.ok(read(m.out, 'index.html').includes('ym(12345678,"init"') && !read(m.out, 'index.html').includes('114964106'));
  // демо-кабинет и файл подтверждения Вебмастера счетчика Echo AI не получают
  assert.ok(!read(out, 'demo/index.html').includes('mc.yandex.ru'));
  assert.ok(!readFileSync(join(out, 'yandex_c016710c36711a04.html'), 'utf8').includes('mc.yandex.ru'));
  // пробой счетчика: границы номера как у пробы сайта (5-10 цифр, без ведущего нуля)
  for (const bad of ['1234', '12345678901', '0123456', '12345678);alert(1);//', '1234 5678']) assert.throws(() => build({ METRIKA_ID: bad }), /METRIKA_ID/, bad);
  assert.ok(read(build({ METRIKA_ID: ' 12345 \n' }).out, 'index.html').includes('ym(12345,"init"'));
  const off = read(build({ METRIKA_ID: 'OFF' }).out, 'index.html');
  assert.ok(!off.includes('mc.yandex.ru') && !off.includes('noscript><div><img'));
  assert.throws(() => build({ METRIKA_ID: '1;alert(1)' }), /METRIKA_ID/);
});

test('небезопасные ссылки, невозможные даты, Telegram', () => {
  const bad = mkdtempSync(join(tmpdir(), 'echo-bad2-'));
  const t = 'Заголовок статьи нужной длины для проверки правила title';
  const fm = (d) => `---\ntitle: "${t}"\ndescription: "Описание достаточной длины для проверки."\ndate: ${d}\nstatus: published\n---\n[x](javascript:alert(1)) [ok](/kejs/lida/)\n`;
  writeFileSync(join(bad, '01-a.md'), fm('2026-12-01'));
  const r = build({}, bad);
  const h = read(r.out, 'blog/a/index.html');
  assert.ok(!h.includes('javascript:'));
  assert.match(h, /href="\/kejs\/lida\/"/);
  writeFileSync(join(bad, '01-a.md'), fm('2026-13-45'));
  assert.throws(() => build({}, bad), /существующая дата/);
  assert.throws(() => build({ BUILD_DATE: 'foo' }), /BUILD_DATE/);
  assert.throws(() => build({ CONTACT_TELEGRAM: 'echo' }), /CONTACT_TELEGRAM/);
  const ok = build({ CONTACT_TELEGRAM: '@echoai_tech' });
  assert.match(read(ok.out, 'kontakty/index.html'), /https:\/\/t\.me\/echoai_tech/);
});

test('«Читайте также»: на каждую статью ведет поровну ссылок, на саму себя ни одной', () => {
  const posts = (n) => {
    const dir = mkdtempSync(join(tmpdir(), 'echo-also-'));
    for (let i = 0; i < n; i += 1) writeFileSync(join(dir, `0${i}-p${i}.md`), `---\ntitle: "Заголовок статьи номер ${i} нужной длины для проверки правила"\ndescription: "Описание."\ndate: 2026-12-0${i + 1}\nstatus: published\n---\nТекст.\n`);
    const { out: o } = build({}, dir);
    return Array.from({ length: n }, (_, i) => {
      const nav = read(o, `blog/p${i}/index.html`).match(/<nav aria-labelledby="echo_read_also">[\s\S]*?<\/nav>/)?.[0];
      return nav && [...nav.matchAll(/href="\/blog\/(p\d)\/"/g)].map((m) => m[1]);
    });
  };
  const seven = posts(7);
  seven.forEach((links, i) => {
    assert.equal(new Set(links).size, 4);
    assert.ok(!links.includes(`p${i}`));
    assert.equal(seven.flat().filter((x) => x === `p${i}`).length, 4);
  });
  assert.deepEqual(posts(2), [['p1'], ['p0']]);
  assert.deepEqual(posts(1), [undefined]); // одна статья: пустого раздела нет
});

test('«Читайте также» подбирает по теме, ссылок на каждую статью поровну и в большом блоге', () => {
  const topics = ['робот заходы журнал сервера', 'подрядчик договор приемка работ', 'карта страниц индексация адресов', 'вопросы продавцов покупатель', 'разметка организации поля'];
  const posts = Array.from({ length: 60 }, (_, i) => ({ slug: `p${i}`, title: `Сайт ${topics[i % 5]}`, description: `Статья ${i}` }));
  const all = readAlso(posts);
  let same = 0;
  const into = Object.fromEntries(posts.map((p) => [p.slug, 0]));
  all.forEach((to, i) => {
    assert.equal(new Set(to).size, 4);
    assert.ok(!to.includes(posts[i]));
    for (const p of to) { into[p.slug] += 1; same += p.title === posts[i].title; }
  });
  assert.ok(same >= 240 * 0.9, `на свою тему ${same} ссылок из 240`); // круг по списку дал бы ноль
  assert.deepEqual([...new Set(Object.values(into))], [4]);
  assert.deepEqual(readAlso(posts).flat().map((p) => p.slug), all.flat().map((p) => p.slug)); // сборка повторяется
  assert.deepEqual(readAlso([]), []);
});

test('после статьи один следующий шаг: аудит и кейс, без повтора того, что уже есть в тексте', () => {
  const side = (content) => {
    const page = String(postPage({ slug: 'a', title: 'А', description: 'Б', date: '2026-12-01', updated: '2026-12-01', dateRu: '', updatedRu: '', words: 1, content }).body);
    assert.ok(page.indexOf('echo_next_step') === -1 || page.indexOf('echo_next_step') > page.indexOf('echo_article'));
    return page.match(/<aside[\s\S]*<\/aside>/)?.[0] ?? '';
  };
  assert.match(side('<p>Текст</p>'), /href="\/#audit"[\s\S]*href="\/kejs\/lida\/"/);
  for (const url of ['/#audit', 'https://echo-ai.tech/#audit']) assert.ok(!side(`<a href="${url}">х</a>`).includes('#audit'));
  for (const url of ['/', 'https://echo-ai.tech/', 'https://echo-ai.tech/kontakty/']) assert.ok(side(`<a href="${url}">х</a>`).includes('#audit'));
  assert.equal(side('<a href="/#audit">х</a> <a href="https://echo-ai.tech/kejs/lida/">х</a>'), '');
  assert.match(read(out, 'index.html'), /id="audit"/); // якорь, на который ведет кнопка
});

test('под статьей сказано, кто и как ее готовит, и это не часть текста статьи', () => {
  const post = { slug: 'a', title: 'А', description: 'Б', date: '2026-12-22', updated: '2026-12-22', dateRu: '22 декабря 2026', updatedRu: '', words: 1, content: '<p>Текст</p>' };
  const page = String(postPage(post).body);
  const how = page.match(/<p class="small muted">Статью подготовил сервис Echo AI: [^\n]*<\/p>/g);
  assert.equal(how.length, 1);
  assert.match(how[0], /пишет нейросеть, перед выходом его проверяют программа и еще раз, независимо, нейросеть/);
  const early = String(postPage({ ...post, date: '2026-12-21' }).body);
  assert.match(early, /черновик пишет нейросеть\. Так мы готовим/); // про раннюю статью проверки не обещаем
  assert.ok(page.indexOf(how[0]) > page.indexOf('<hr>') && page.indexOf('<hr>') > page.indexOf('id="echo_article"'));
  assert.match(read(out, 'index.html'), new RegExp(`id="${how[0].match(/href="\/#([^"]+)"/)[1]}"`)); // якорь ссылки есть на главной
});

test('robots.txt: Sitemap только при открытой индексации', () => {
  assert.ok(!read(build({ SITE_INDEX: '0' }).out, 'robots.txt').includes('Sitemap: https'));
  assert.match(read(out, 'robots.txt'), /Sitemap: https:\/\/echo-ai\.tech\/sitemap\.xml/);
});

test('файл подтверждения Вебмастера попадает в сборку без изменений', () => {
  assert.match(read(out, 'yandex_c016710c36711a04.html'), /Verification: c016710c36711a04/);
  // Search Console: файл нельзя удалять, иначе подтверждение второго аккаунта пропадет
  assert.equal(read(out, 'google30636d52e6c2baf3.html').trim(), 'google-site-verification: google30636d52e6c2baf3.html');
});

test('главная: форма аудита по адресу сайта, FAQPage, скрипт; сервер только https, контакты только с согласием', () => {
  const h = read(out, 'index.html');
  assert.equal((h.match(/<form class="audit"/g) || []).length, 2);
  assert.match(h, /data-f="url"/);
  assert.ok(!h.includes('data-f="email"'));
  assert.match(h, /<script src="\/site\.js" defer><\/script>/);
  assert.ok(existsSync(join(out, 'site.js')));
  const ld = JSON.parse(h.match(/<script type="application\/ld\+json">(.*?)<\/script>/s)[1]);
  const faq = ld['@graph'].find((x) => x['@type'] === 'FAQPage');
  assert.ok(faq && faq.mainEntity.length >= 5);
  // Вопросы в разметке совпадают с видимыми на странице (одинаковый текст для роботов и людей)
  for (const q of faq.mainEntity) assert.ok(h.includes(`<summary>${q.name}</summary>`), q.name);
  // Согласие, политика и форма говорят об одном: телефон или имя в Telegram, одна версия, отзыв на почту сайта
  assert.ok(h.includes('id="lead"'));
  const agree = read(out, 'soglasie/index.html'), policy = read(out, 'politika-konfidencialnosti/index.html');
  const version = agree.match(/Версия от (\d{4}-\d{2}-\d{2})/)[1];
  assert.equal((h.match(new RegExp(`data-consent="${version}"`, 'g')) || []).length, 2);
  assert.match(agree, /Номер телефона или имя в Telegram, которые я указал в форме/);
  // сообщение о заявке несет в Telegram адрес сайта и оценки: согласие говорит об этом так же, как политика
  assert.match(agree, /Адрес сайта и оценки его проверки приходят сотрудникам Оператора в Telegram, это зарубежный сервис/);
  assert.match(agree, /Написать на <a href="mailto:info@echo-ai\.tech">/);
  // Почта: оба текста называют ее, письма с предложениями разрешает только свой документ, версии те же, что на сервере
  assert.match(agree, /Адрес электронной почты, если я его указал: это необязательно/);
  assert.match(agree, /для писем с советами и предложениями есть отдельное согласие/);
  assert.match(agree, /указать номер телефона, имя в Telegram или адрес почты из заявки/);
  const news = read(out, 'soglasie-na-pisma/index.html');
  assert.match(news, /присылать мне на электронную почту рекламу Echo AI/);
  assert.match(news, /Если не нажму, писем с советами и предложениями не будет/);
  assert.match(news, /Нажать «Отписаться» в любом таком письме/);
  assert.match(news, /полный отчет открывается и без него/);
  assert.match(news, /<meta name="robots" content="noindex/);
  assert.match(policy, /<a href="\/soglasie-na-pisma\/">согласие на письма<\/a>/);
  const server = readFileSync(join(root, '..', 'app', 'echo_api', 'lead_mail.py'), 'utf8');
  const newsVersion = news.match(/Версия от (\d{4}-\d{2}-\d{2})/)[1];
  assert.equal(server.match(/^NEWS_VERSION = "([^"]+)"/m)[1], newsVersion);
  assert.ok(version >= server.match(/^MAIL_SINCE = "([^"]+)"/m)[1]);
  assert.ok(h.includes(`data-f="news" data-version="${newsVersion}"`));
  assert.match(policy, /оставить номер телефона или имя в Telegram и дать отдельное <a href="\/soglasie\/">согласие<\/a>/);
  assert.doesNotMatch(policy, /форма пока не собирает/);
  assert.match(read(out, 'politika-konfidencialnosti/index.html'), /Адрес проверенного на главной сайта и его оценки приходят нашей команде в Telegram/);
  assert.match(readFileSync(join(root, '..', '.github', 'workflows', 'server-verify.yml'), 'utf8'), /data-api=/);
  // Поля формы без name: без скрипта ничего не уйдет
  assert.ok(!/<input[^>]*\sname=/.test(h));
  assert.equal((h.match(/data-api="https:\/\/api\.echo-ai\.tech"/g) || []).length, 2);
  assert.match(read(build({ AUDIT_API: ' OFF ' }).out, 'index.html'), /data-api=""/);
  assert.match(read(build({ AUDIT_API: 'https://other.example.com' }).out, 'index.html'), /data-api="https:\/\/other\.example\.com"/);
  assert.throws(() => build({ AUDIT_API: 'http://api.echo-ai.tech' }), /AUDIT_API/);
  assert.throws(() => build({ AUDIT_API: 'https://api.echo-ai.tech/public' }), /AUDIT_API/);
  assert.throws(() => build({ AUDIT_API: 'https://api.echo-ai.tech/x?a="><script>' }), /AUDIT_API/);
});

test('site.js без буквы «ё»', () => {
  assert.ok(!/ё/i.test(readFileSync(join(root, 'assets', 'site.js'), 'utf8')));
});

test('с текстом согласия: страница /soglasie/ с title 50-60 и окно контакта на главной', async () => {
  const { SITE, requireForAudit } = await import('../config.mjs');
  const { consentPage, newsConsentPage, homePage } = await import('../lib/pages.mjs');
  const keep = [SITE.auditConsent, SITE.auditConsentVersion, SITE.auditPrivacy];
  try {
    Object.assign(SITE, { auditConsent: '', auditConsentVersion: '', auditPrivacy: '' }); // без согласия нет ни страницы, ни окна
    requireForAudit();
    assert.equal(consentPage(), null);
    assert.equal(newsConsentPage(), null);
    assert.ok(!String(homePage([]).body).includes('id="lead"'));
    Object.assign(SITE, { auditConsent: '<p>Текст согласия.</p>', auditConsentVersion: '2026-12-30', auditPrivacy: 'абзац' });
    requireForAudit();
    const p = consentPage();
    assert.equal(p.path, '/soglasie/');
    assert.ok(p.title.length >= 50 && p.title.length <= 60, `title ${p.title.length}`);
    assert.match(String(p.body), /Текст согласия/);
    const h = String(homePage([]).body);
    const dialog = h.match(/<dialog class="lead-dlg" id="lead"[\s\S]+?<\/dialog>/)?.[0];
    assert.ok(dialog);
    assert.match(dialog, /<form[^>]+method="dialog"/);
    assert.match(dialog, /id="lead-contact" data-f="contact" type="text" autocomplete="off"/);
    assert.match(dialog, /<input type="checkbox" data-f="consent">/);
    assert.match(dialog, /href="\/soglasie\/"/);
    assert.match(dialog, /Менеджер позвонит или напишет в Telegram/);
    assert.match(dialog, /<label for="lead-contact">Телефон или имя в Telegram<\/label>/);
    assert.match(dialog, /<label for="lead-mail">Почта, если хотите получить отчет письмом<\/label>/);
    assert.doesNotMatch(dialog.match(/<input[^>]+id="lead-mail"[^>]*>/)[0], /required/);
    assert.match(dialog, /<input type="checkbox" data-f="news" data-version="\d{4}-\d{2}-\d{2}"> <span>Согласен получать/);
    assert.doesNotMatch(dialog, /checked/); // согласие не бывает отмечено заранее
    assert.doesNotMatch(dialog, /\sname=/);
    assert.match(h, /data-consent="2026-12-30"/);
    SITE.auditConsentVersion = '2026-12-29';
    assert.throws(() => requireForAudit(), /имя в Telegram и почту/);
    SITE.auditConsentVersion = '2026-12-31'; // с этой версии сервер хранит страницу заявки: текст обязан ее назвать
    assert.throws(() => requireForAudit(), /называть страницу/);
    SITE.auditConsent = '<p>Страница сайта echo-ai.tech, с которой я запустил проверку.</p>';
    requireForAudit();
    SITE.auditPrivacy = '';
    assert.throws(() => requireForAudit(), /заполнено не полностью/);
  } finally {
    [SITE.auditConsent, SITE.auditConsentVersion, SITE.auditPrivacy] = keep;
  }
});

test('кнопка «Уже есть кабинет?»: адрес кабинета только при включенной проверке, в адрес уходит одноразовый токен, не ключ', () => {
  assert.equal((read(out, 'index.html').match(/data-app="https:\/\/app\.echo-ai\.tech"/g) || []).length, 2); // обе формы
  assert.match(read(build({ AUDIT_API: 'off' }).out, 'index.html'), /data-app=""/); // проверка выключена: ссылки в кабинет нет
  const js = readFileSync(join(root, 'assets', 'site.js'), 'utf8');
  assert.match(js, /\/claim-token'/); // токен выдает сервер по ключу в момент нажатия (Issue #284, решение 81)
  assert.match(js, /app \+ '\/login#audit=' \+ t\b/); // фрагмент, не параметр запроса: на сервер не уходит
  assert.ok(!/login#audit=' \+ state\.key/.test(js)); // ключ отчета в адрес кабинета не попадает
  assert.ok(!/login\?[^']*audit/.test(js));
  assert.match(js, /cab\.href = app \+ '\/login';/); // без JavaScript: просто вход, без ключа
  assert.match(js, /cab\.rel = 'noopener noreferrer'/);
  assert.match(js, /ac\.abort\(\)/); // зависший сервер: ожидание токена 15 секунд
  assert.match(js, /aria-disabled/); // двойной клик не выдает второй токен (он отозвал бы первый)
  assert.match(js, /w\.opener = null/); // вкладка кабинета не получает доступа к странице отчета
  assert.match(js, /\^\[A-Za-z0-9_-\]\{43\}\$\/\.test\(t\)/); // чужой ответ формы токена не имеет: в адрес не идет
  assert.match(js, /\^\[A-Za-z0-9_-\]\{43\}\$\/\.test\(state\.key/); // ключ неверной формы кнопку не рисует
});

test('ссылки с ключом отчета не отдаются Метрике (trackLinks), подпись кнопки не обещает регистрацию', () => {
  const js = readFileSync(join(root, 'assets', 'site.js'), 'utf8');
  assert.match(js, /el\('a', 'btn btn-ghost ym-disable-tracklink', 'Уже есть кабинет\? Сохранить отчет в нем'\)/);
  assert.match(js, /el\('button', 'btn btn-ghost ym-disable-tracklink', full \?/); // кнопка PDF: ссылки с ключом в странице нет
  assert.ok(!/Сохранить отчет в кабинете/.test(js));
  assert.ok(!/ё/i.test(js));
});

test('Вебвизор: ключ отчета аудита не попадает в страницу, поле контакта скрыто от записи, согласие закрыто от индекса', () => {
  const js = readFileSync(join(root, 'assets', 'site.js'), 'utf8');
  // Адрес API с ключом используется только в сетевом запросе. Ссылка скачивания получает локальный адрес файла.
  const download = js.slice(js.indexOf('function downloadPdf('), js.indexOf('function refreshVisibleReport('));
  assert.match(download, /fetch\(state\.api \+ auditPath\(state\) \+ '\/pdf\?scope=' \+ scope/);
  assert.match(download, /var file = URL\.createObjectURL\(blob\)/);
  assert.match(download, /link\.href = file/);
  assert.match(download, /URL\.revokeObjectURL\(file\)/);
  assert.doesNotMatch(download, /window\.open|link\.href = .*\b(state|pdf_url)\b/);
  const pdfBlock = js.slice(js.indexOf("var a = el('button'"), js.indexOf('acts.appendChild(a)'));
  assert.ok(pdfBlock.length > 100);
  assert.ok(!/\ba\.(href|title|src)\b|setAttribute\('(?!data-act|type)/.test(pdfBlock.replace(/setAttribute\('data-act'[^)]*\)/, '')), 'в блоке кнопки PDF нет атрибутов, куда мог бы попасть адрес');
  assert.match(pdfBlock, /a\.type = 'button'/);
  // поле контакта: оба класса скрытия от Вебвизора (окно выводится только при тексте согласия, поэтому проверяем шаблон)
  const dialog = readFileSync(join(root, 'lib', 'audit-form.mjs'), 'utf8');
  assert.match(dialog, /class="fld ym-hide-content ym-disable-keys" id="lead-contact"/);
  // страница согласия не индексируется
  const pages = readFileSync(join(root, 'lib', 'pages.mjs'), 'utf8');
  const consent = pages.slice(pages.indexOf('export function consentPage'), pages.indexOf('export function notFoundPage'));
  assert.match(consent, /noindex: true/);
  // тексты: контакты и политика не обещают, что данные не собираются или не принимаются
  const k = read(out, 'kontakty/index.html');
  assert.ok(!/сайт данные не собирает|персональных данных/.test(k.match(/<main id="main">.*<\/main>/s)[0]));
  const priv = read(out, 'politika-konfidencialnosti/index.html');
  assert.match(priv, /Редакция от 30\.12\.2026/);
  assert.match(priv, /зарубежная нейросеть Claude через сервис RouterAI/); // решение 1936
  assert.match(priv, /ее рисует зарубежная нейросеть Google Gemini через сервис RouterAI/);
  assert.match(priv, /перед отправкой нейросетям и в GitHub программа заменяет условными метками или не передает совсем/);
  assert.match(priv, /Яндекс Метрика<\/b> \(с Вебвизором\)/);
  assert.match(priv, /Данные получает Яндекс/);
  // решение 1853: передача фраз из запросов Вебмастера названа до ее включения
  assert.match(priv, /общие фразы об услугах, отобранные из поисковых запросов/);
  // #2067: выводы из Метрики клиента названы до того, как автор тем начнет их получать
  const conclusions = /Если вы подключили Яндекс Метрику, туда же уходят выводы без чисел: какие страницы вашего сайта люди находят в поиске и какие темы, статьи и посты приводят их чаще\./;
  assert.match(priv, conclusions);
  assert.match(priv, /кроме данных Яндекс Метрики: их хранит Яндекс/);
  assert.match(read(out, 'sitemap.xml'), /politika-konfidencialnosti\/<\/loc><lastmod>2026-12-30</);
  // счетчик отключен: ни политика, ни контакты о нем не говорят (у клиентов сервиса Метрика своя)
  const offDir = build({ METRIKA_ID: 'off' }).out;
  const off = read(offDir, 'politika-konfidencialnosti/index.html').match(/<main id="main">.*<\/main>/s)[0];
  assert.ok(!/Метрик/.test(off.replace(conclusions, '')));
  assert.ok(!/Метрик/.test(read(offDir, 'kontakty/index.html').match(/<main id="main">.*<\/main>/s)[0]));
});

// Условия оферты правит владелец быстрым путем (docs/REVIEW-TIERS.md, раздел 1в), поэтому тест держит не формулировки,
// а то, что ломает страницу или раскрывает лишнее: ссылки на пункты, реквизиты счета, суммы и даты отдельного договора.
test('оферта: страница, ссылки, пункты существуют, без сумм, дат клиента и банковских реквизитов', () => {
  const o = read(out, 'oferta/index.html').match(/<main id="main">.*<\/main>/s)[0];
  assert.match(o, /Редакция от \d{2}\.\d{2}\.\d{4}/);
  assert.match(o, /ИНН \d{12}, ОГРНИП \d{15}/);
  // общий текст: ни сумм, ни дат отдельного договора; адрес и счет только в выставленном счете
  assert.ok(!/рубл|₽|\d (январ|феврал|март|апрел|ма[яй]|июн|июл|август|сентябр|октябр|ноябр|декабр)|\[[а-я]/i.test(o));
  assert.ok(!/\b\d{20}\b|БИК|проспект|кв\./.test(o));
  // ссылки на пункты ведут на существующие пункты
  const points = new Set([...o.matchAll(/<p>(\d\.\d)\./g)].map((m) => m[1]));
  assert.ok(points.size > 20);
  for (const m of o.matchAll(/пункт(?:[аеу]|ы)? (\d\.\d)(?: и (\d\.\d))?/g)) for (const x of m.slice(1).filter(Boolean)) assert.ok(points.has(x), x);
  assert.match(read(out, 'index.html'), /<a href="\/oferta\/">Публичная оферта<\/a>/);
  assert.match(read(out, 'llms.txt'), /echo-ai\.tech\/oferta\//);
  assert.match(read(out, 'sitemap.xml'), /echo-ai\.tech\/oferta\/<\/loc>/);
});

test('главная: блок «Как это работает» без обещаний, шаги текстом, своя часть клиента, экраны скрыты от чтения с экрана', () => {
  const h = read(out, 'index.html');
  const sec = h.match(/<section id="kak-rabotaet"[^>]*>(.*?)<\/section>/s)[1];
  const steps = sec.match(/<li class="hw-col /g) || [];
  assert.equal(steps.length, 4);
  // Сроки и заголовки шагов видны в HTML без скриптов (поиск, чтение с экрана)
  for (const w of ['День 1', 'Неделя 1', 'Затем по календарю', 'Каждый месяц']) assert.ok(sec.includes(w), w);
  assert.equal((sec.match(/<h3>/g) || []).length, 4);
  assert.equal((sec.match(/<p class="hw-lab">От вас<\/p>/g) || []).length, 4);
  // Экраны условные: подписаны, не читаются экранным диктором, заголовков внутри нет
  assert.equal((sec.match(/<div class="hw-shot" aria-hidden="true">/g) || []).length, 4);
  assert.match(sec, /данные условные/);
  assert.match(sec, /Сроки ориентировочные/);
  // Первый этап: Яндекс и Google на равных, аналитика не обязательна для старта, пометок «скоро» нет
  for (const x of ['Яндекс Вебмастер', 'Google Search Console', 'Яндекс Метрика', 'Google PageSpeed', 'Площадка публикации']) assert.ok(sec.includes(x), x);
  assert.ok(!/(^|[^а-я])скоро([^а-я]|$)|в разработке/i.test(sec));
  assert.match(sec, /можно позже/);
  assert.ok(!sec.includes('class="soon"'));
  // Нереализованные подключения не отмечены готовыми: галочка только у сайта (#332)
  const ok = [...sec.matchAll(/<i class="hw-ok"><\/i><span>([^<]+)</g)].map((m) => m[1]);
  assert.deepEqual(ok, ['Сайт']);
  // Ничего не гарантируем и не обещаем рост
  assert.ok(!/гарант|рост трафика|топ[- ]?\d|позици/i.test(sec));
  // Блок не зависит от скриптов: в разметке нет обработчиков и скрытых по умолчанию шагов
  assert.ok(!/\son[a-z]+=|\shidden[\s>=]/.test(sec));
});

test('Google: главная описывает подключение и согласие на добавление сайта, кабинет без «в разработке» (#483)', () => {
  const home = read(out, 'index.html');
  const sec = home.slice(home.indexOf('id="google"'), home.indexOf('id="dlya-kogo"'));
  for (const x of ['Search Console', 'числа только читаем', 'только если об этом сказано у кнопки', 'webmasters.readonly', 'siteverification.verify_only', 'Отключить Google', 'Limited Use', '/politika-konfidencialnosti/', 'myaccount.google.com/permissions']) assert.ok(sec.includes(x), x);
  const cab = read(out, 'kabinet/index.html');
  // Google Analytics новым клиентам не подключаем (выбор Кати 24.12.2026): страницы его не обещают
  assert.ok(!/Google Analytics|GA4|analytics\.readonly/.test(home + cab));
  assert.ok(!/в разработке|скоро/i.test(cab));
  assert.match(cab, /href="https:\/\/app\.echo-ai\.tech"/);
  assert.ok(!/личный кабинет в разработке/.test(read(out, 'llms.txt')));
});

test('Политика: раздел о данных Google на двух языках, оператор как в оферте (решение 1507)', () => {
  const p = read(out, 'politika-konfidencialnosti/index.html').match(/<main id="main">.*<\/main>/s)[0];
  const [ru, en] = [p.slice(p.indexOf('id="dannye-google"'), p.indexOf('<section lang="en"')), p.slice(p.indexOf('<section lang="en"'))];
  // права ровно те, что просит код (app/echo_api/google_oauth.py), и ни одного лишнего
  const oauth = readFileSync(join(root, '..', 'app', 'echo_api', 'google_oauth.py'), 'utf8');
  const asked = ['GSC_SCOPE', 'GA4_SCOPE', 'GSC_WRITE_SCOPE', 'SITE_VERIFY_SCOPE']
    .map((name) => oauth.match(new RegExp(`^${name} = ["']https://www\\.googleapis\\.com/auth/([\\w.]+)["']$`, 'm'))[1]).sort();
  for (const part of [ru, en]) {
    assert.deepEqual([...part.matchAll(/googleapis\.com\/auth\/([\w.]+)/g)].map((m) => m[1]).sort(), asked);
    for (const x of ['Limited Use', 'myaccount.google.com/permissions', 'AES-256-GCM', '56 ', 'mailto:info@echo-ai.tech']) assert.ok(part.includes(x), x);
  }
  // языки не расходятся по составу
  const shape = (x) => ['<h3>', '<li>', '<p>'].map((t) => x.split(t).length);
  assert.deepEqual(shape(ru).slice(0, 2), shape(en).slice(0, 2));
  assert.match(ru, /С 24\.12\.2026 при подключении это право не просим/);
  assert.match(en, /Since 24 December 2026 we do not request this scope/);
  assert.match(ru, /видит сотрудник Echo AI, который его ведет/);
  assert.match(en, /Echo AI employee who manages your website sees/);
  assert.match(ru, /а клиент Echo AI из своего кабинета. Тогда числа Google видят он и участники его проекта/);
  assert.match(en, /but by an Echo AI customer from their dashboard/);
  assert.ok(!/\[|черновик|в разработке|юрист|undefined/i.test(p));
  const legal = readFileSync(join(root, 'pages', 'oferta.md'), 'utf8');
  for (const x of ['Дзюба Богдан Александрович', '780457701365', '325784700177463', 'info@echo-ai.tech']) assert.ok(p.includes(x) && legal.includes(x), x);
});
