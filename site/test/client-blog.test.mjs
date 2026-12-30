import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtempSync, readFileSync, existsSync, readdirSync, statSync, lstatSync, readlinkSync, writeFileSync, mkdirSync, rmSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { clientCovers, parseClientConfig, loadClientPosts, publishClientBlog, writeFileAtomic, renderClientBlog } from '../lib/client-blog.mjs';
import { renderMarkdown, safeUrl } from '../lib/blog.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
// Общие образцы (Issue #620): статьи, принятые настоящим импортом, в виде выгрузки сервера `echo-ctl blog-articles`
// (html разметки mdrender.py). JSON сверяет с импортом app/tests/test_blog_samples.py.
const SAMPLES = JSON.parse(readFileSync(join(root, 'test', 'fixtures', 'client-articles.json'), 'utf8'));
const ALL = SAMPLES.articles.map(({ file, ...it }) => it);
const pick = (...slugs) => ALL.filter((it) => slugs.includes(it.slug));
const articles = pick('kak-vybrat-kuhnyu', 'materialy-fasadov');
const cssBase = readFileSync(join(root, 'client-assets', 'blog.css'), 'utf8');
const TODAY = '2026-12-09';

const cfgA = { client_id: 'c-aaaa1111', name: 'Кухни Тест', host: 'blog.kuhni-test.ru', site_url: 'https://kuhni-test.ru', metrika_id: '12345678', description: 'Статьи о выборе кухни.' };
const cfgB = { client_id: 'c-bbbb2222', name: 'Окна Тест', host: 'blog.okna-test.ru', site_url: 'https://okna-test.ru' };
const tmp = () => mkdtempSync(join(tmpdir(), 'echo-cblog-'));
const read = (...p) => readFileSync(join(...p), 'utf8');
function walk(dir, acc = []) {
  for (const f of readdirSync(dir)) { const p = join(dir, f); statSync(p).isDirectory() ? walk(p, acc) : acc.push(p); }
  return acc;
}
// Карта согласования для тестов: хеши всех статей выгрузки (в рабочем пути карту дает blog-export из базы).
const approveAll = (items) => Object.fromEntries(items.map((it) => [it.slug, it.sha256]));
const exportOf = (clientId, items) => ({ schema: 1, state: 'ready', client_id: clientId, items, skipped: 0 });
function run(rawCfg, items = articles, out = tmp(), today = TODAY) {
  const cfg = parseClientConfig({ approved: approveAll(items), ...rawCfg });
  const { posts, skipped, broken } = loadClientPosts(exportOf(cfg.clientId, items), cfg);
  const res = publishClientBlog(cfg, posts, { root: out, today, cssBase });
  return { cfg, posts, skipped, broken, res, out, site: join(out, 'sites', cfg.clientId) };
}

test('длинное название одним словом не уводит телефон в прокрутку вбок', () => {
  assert.match(cssBase, /\.small \{ overflow-wrap: anywhere; \}|, \.small \{ overflow-wrap: anywhere; \}/);
});

test('страницы: список, статьи по slug, canonical на поддомен, один h1; в блог идет только выгрузка сервера', () => {
  const { site, posts } = run(cfgA);
  assert.deepEqual(posts.map((p) => p.slug), ['materialy-fasadov', 'kak-vybrat-kuhnyu']);
  const index = read(site, 'index.html');
  assert.match(index, /<link rel="canonical" href="https:\/\/blog\.kuhni-test\.ru\/">/);
  assert.match(index, /href="\/kak-vybrat-kuhnyu\/"/);
  assert.doesNotMatch(index, /chernovik|budushchee/);
  for (const slug of ['kak-vybrat-kuhnyu', 'materialy-fasadov']) {
    const h = read(site, slug, 'index.html');
    assert.match(h, new RegExp(`<link rel="canonical" href="https://blog\\.kuhni-test\\.ru/${slug}/">`));
    assert.equal((h.match(/<h1[ >]/g) || []).length, 1);
    assert.match(h, /"@type":"BlogPosting"/);
    assert.match(h, /name="robots" content="index, follow/);
    assert.match(h, /<h1>[^<]*<\/h1>\n<p class="small muted"><time [^>]*>[^<]*<\/time>[^\n]* · Кухни Тест<\/p>\n<div id=/, 'автор виден читателю: компания');
  }
  assert.ok(!existsSync(join(site, 'chernovik')) && !existsSync(join(site, 'budushchee')));
  assert.match(read(site, 'kak-vybrat-kuhnyu', 'index.html'), /<div class="tablewrap"><table>/);
  assert.match(read(site, '404.html'), /noindex/);
});

test('страницы под отрасли: свой раздел /otrasli/, ссылка в шапке, в ленте статей их нет', () => {
  const out = tmp();
  const [page, plain] = [{ ...pick('kak-vybrat-kuhnyu')[0], segment: 'гостиницы' }, pick('materialy-fasadov')[0]];
  const { site } = run(cfgA, [page, plain], out);
  const list = read(site, 'otrasli', 'index.html');
  assert.match(list, /<p class="small faint">Гостиницы<\/p><a class="card-t" href="\/kak-vybrat-kuhnyu\/">/);
  assert.doesNotMatch(list, /materialy-fasadov/);
  const index = read(site, 'index.html');
  assert.doesNotMatch(index, /kak-vybrat-kuhnyu/);
  assert.match(index, /materialy-fasadov/);
  for (const f of ['index.html', '404.html', 'materialy-fasadov/index.html', 'otrasli/index.html']) {
    assert.match(read(site, f), /<a class="to-site" href="\/otrasli\/">Отрасли<\/a>/, f);
  }
  assert.match(read(site, 'kak-vybrat-kuhnyu', 'index.html'), /<a href="\/">Блог<\/a> \/ <a href="\/otrasli\/">Отрасли<\/a><\/nav>/);
  assert.match(read(site, 'kak-vybrat-kuhnyu', 'index.html'), /"position":2,"name":"Отрасли"/);
  assert.match(read(site, 'materialy-fasadov', 'index.html'), /<a href="\/">Блог<\/a><\/nav>/);
  assert.equal((read(site, 'sitemap.xml').match(/\/otrasli\/|\/kak-vybrat-kuhnyu\//g) || []).length, 2);
  // обычных статей нет: главная не пустая
  assert.match(read(run(cfgA, [page]).site, 'index.html'), /href="\/kak-vybrat-kuhnyu\/"/);
  // страницу отрасли сняли: раздел исчезает вместе со ссылками
  run(cfgA, [plain], out);
  assert.ok(!existsSync(join(site, 'otrasli')));
  assert.doesNotMatch(read(site, 'index.html') + read(site, 'sitemap.xml'), /otrasli/);
});

test('страницы под отрасли: адрес раздела занят статьей, выгрузка без поля и с разметкой в поле', () => {
  const [a, b] = [{ ...articles[0], segment: 'школы' }, { ...articles[1], slug: 'otrasli' }];
  const { site } = run(cfgA, [a, b]);
  assert.match(read(site, 'otrasli', 'index.html'), /"@type":"BlogPosting"/);
  assert.match(read(site, 'index.html'), new RegExp(`href="/${a.slug}/"`));
  assert.doesNotMatch(read(site, 'index.html'), /class="to-site" href="\/otrasli/);
  assert.equal(run(cfgA, [{ ...a, segment: undefined }]).broken.length, 0);
  assert.deepEqual(run(cfgA, [{ ...a, segment: '<b>x' }]).broken, [{ slug: a.slug, reason: 'неверные поля: segment' }]);
});

test('sitemap и robots блога указывают на поддомен клиента', () => {
  const { site } = run(cfgA);
  const sm = read(site, 'sitemap.xml');
  assert.match(sm, /<loc>https:\/\/blog\.kuhni-test\.ru\/<\/loc>/);
  // дата обновления в базе не хранится: lastmod равен дате статьи
  assert.match(sm, /<loc>https:\/\/blog\.kuhni-test\.ru\/materialy-fasadov\/<\/loc><lastmod>2026-12-03<\/lastmod>/);
  assert.equal((sm.match(/<url>/g) || []).length, 3);
  assert.doesNotMatch(sm, /echo-ai\.tech/);
  assert.match(read(site, 'robots.txt'), /Sitemap: https:\/\/blog\.kuhni-test\.ru\/sitemap\.xml/);
});

test('Метрика: счетчик клиента из настроек, Вебвизор выключен; без счетчика скрипта нет', () => {
  const { site } = run(cfgA);
  const h = read(site, 'index.html');
  assert.match(h, /ym\(12345678,"init",\{[^}]*webvisor:false/);
  assert.doesNotMatch(h, /webvisor:true/);
  const other = run(cfgB);
  assert.doesNotMatch(read(other.site, 'index.html'), /mc\.yandex\.ru/);
});

test('политика страниц: разрешен только код счетчика этого клиента, метатег стоит раньше любого кода', () => {
  for (const cfg of [cfgA, { ...cfgA, metrika_id: '' }]) {
    const { site } = run(cfg);
    const pages = readdirSync(site, { recursive: true }).filter((f) => f.endsWith('.html'));
    assert.ok(pages.length > 1);
    for (const f of pages) {
      const page = readFileSync(join(site, f), 'utf8');
      const all = [...page.matchAll(/<meta http-equiv="Content-Security-Policy" content="([^"]*)">/g)];
      assert.equal(all.length, 1, f);
      assert.ok(all[0].index < page.indexOf('<script') && all[0].index < page.indexOf('<link'), f);
      const script = all[0][1].match(/script-src ([^;]*)/)[1].split(' ');
      const code = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => `'sha256-${createHash('sha256').update(m[1]).digest('base64')}'`);
      assert.equal(code.length, cfg.metrika_id ? 1 : 0);
      assert.deepEqual(script, ["'self'", ...code, ...(code.length ? ['https://mc.yandex.ru', 'https://mc.yandex.com', 'https://yastatic.net'] : [])], f);
      assert.match(all[0][1], /img-src [^;]* https:;/);
    }
  }
});

test('коды подтверждения Вебмастера и Search Console только на главной; мусор отклоняется', () => {
  const codes = { yandex_verification: 'abc123def456', google_verification: 'G0ogle_verification-code=123456', zen_verification: 'aB3=/+._-:x' };
  const { site } = run({ ...cfgA, ...codes });
  const index = read(site, 'index.html');
  assert.match(index, /<meta name="yandex-verification" content="abc123def456">/);
  assert.match(index, /<meta name="google-site-verification" content="G0ogle_verification-code=123456">/);
  assert.match(index, /<meta name="zen-verification" content="aB3=\/\+\._-:x">/);
  assert.doesNotMatch(read(site, 'materialy-fasadov', 'index.html'), /-verification/);
  assert.doesNotMatch(read(run({ ...cfgA, yandex_verification: '', google_verification: '' }).site, 'index.html'), /-verification/);
  for (const bad of [{ yandex_verification: '"><script>' }, { google_verification: 'коротко' }, { zen_verification: 'abc"><b>' }, { yandex_verification: 5 }]) {
    assert.throws(() => parseClientConfig({ ...cfgA, approved: {}, ...bad }), /verification/);
  }
});

test('страницы не содержат бренд и счетчик Echo AI, текст для роботов и людей один (без скрытого)', () => {
  const { site } = run(cfgA);
  for (const f of walk(site).filter((x) => x.endsWith('.html'))) {
    const h = readFileSync(f, 'utf8');
    assert.doesNotMatch(h, /Echo AI|echo-ai\.tech/, f);
    assert.doesNotMatch(h, /display:\s*none|hidden/i, f);
  }
});

test('noindex при indexable=false: страницы закрыты, sitemap не в robots', () => {
  const { site } = run({ ...cfgA, indexable: false });
  assert.match(read(site, 'index.html'), /noindex, nofollow/);
  assert.doesNotMatch(read(site, 'robots.txt'), /Sitemap/);
});

test('IndexNow: файл ключа в корне только у индексируемого блога с ключом, ключ с мусором отклоняется, смена ключа убирает старый файл', () => {
  const key = 'a1b2c3d4e5f60718293a4b5c6d7e8f90';
  const a = run({ ...cfgA, indexnow_key: key });
  assert.equal(read(a.site, `${key}.txt`), key);
  assert.ok(!existsSync(join(a.site, 'x.txt')));
  // без ключа и с пустым ключом файла нет
  assert.ok(!readdirSync(run({ ...cfgA }).site).some((f) => /^[0-9a-f]{32}\.txt$/.test(f)));
  assert.ok(!readdirSync(run({ ...cfgA, indexnow_key: '' }).site).some((f) => /^[0-9a-f]{32}\.txt$/.test(f)));
  // закрытый от индексации блог ключ не получает
  assert.ok(!existsSync(join(run({ ...cfgA, indexnow_key: key, indexable: false }).site, `${key}.txt`)));
  for (const bad of ['short', 'a'.repeat(129), 'ключ-ключ-ключ', '../etc/passwd1', 'abc def gh', 42]) {
    assert.throws(() => parseClientConfig({ approved: {}, ...cfgA, indexnow_key: bad }), /indexnow_key/);
  }
  // смена ключа: новый файл есть, старый снят по списку прошлой выгрузки
  const out = tmp();
  run({ ...cfgA, indexnow_key: key }, articles, out);
  const key2 = 'ffffffffeeeeeeee1111111122222222';
  const b = run({ ...cfgA, indexnow_key: key2 }, articles, out);
  assert.equal(read(b.site, `${key2}.txt`), key2);
  assert.ok(!existsSync(join(b.site, `${key}.txt`)));
});

test('запись атомарная: повторный запуск ничего не меняет, временных файлов нет', () => {
  const out = tmp();
  const first = run(cfgA, articles, out);
  assert.ok(first.res.written > 0 && first.res.removed === 0);
  const f = join(first.site, 'index.html');
  const m1 = statSync(f).mtimeMs;
  const again = run(cfgA, articles, out);
  assert.equal(again.res.written, 0);
  assert.equal(again.res.unchanged, first.res.written);
  assert.equal(statSync(f).mtimeMs, m1);
  assert.ok(!walk(out).some((p) => p.includes('.tmp-')));
});

test('writeFileAtomic: сбой записи не портит старый файл и не оставляет временный', () => {
  const dir = tmp();
  const f = join(dir, 'page.html');
  writeFileAtomic(f, 'старая версия');
  // Подмена: на месте файла каталог, rename падает.
  const blocked = join(dir, 'blocked');
  mkdirSync(join(blocked, 'x'), { recursive: true });
  assert.throws(() => writeFileAtomic(blocked, 'новая'));
  assert.equal(read(f), 'старая версия');
  assert.deepEqual(readdirSync(dir).filter((n) => n.startsWith('.tmp-')), []);
  assert.equal(writeFileAtomic(f, 'старая версия'), false);
  assert.equal(writeFileAtomic(f, 'новая версия'), true);
  assert.equal(read(f), 'новая версия');
});

test('изоляция: у клиентов свои каталоги, свои host; чужой host не перехватить', () => {
  const out = tmp();
  const a = run(cfgA, articles, out);
  const emptyDir = [];
  const b = run(cfgB, emptyDir, out);
  assert.notEqual(a.site, b.site);
  assert.ok(!existsSync(join(b.site, 'kak-vybrat-kuhnyu')));
  assert.doesNotMatch(read(b.site, 'index.html'), /Кухни Тест|kuhni-test/);
  assert.equal(readlinkSync(join(out, 'hosts', 'blog.kuhni-test.ru')), '../sites/c-aaaa1111');
  assert.equal(readlinkSync(join(out, 'hosts', 'blog.okna-test.ru')), '../sites/c-bbbb2222');
  // клиент B пытается занять host клиента A: отказ, ничего нового не записано
  const before = walk(out).sort();
  assert.throws(() => run({ ...cfgB, host: 'blog.kuhni-test.ru', site_url: 'https://kuhni-test.ru' }, emptyDir, out), /другому клиенту|занят/);
  assert.deepEqual(walk(out).sort(), before);
  assert.equal(readlinkSync(join(out, 'hosts', 'blog.kuhni-test.ru')), '../sites/c-aaaa1111');
  // изменение блога A не трогает файлы B
  const bIndex = read(b.site, 'index.html');
  run(cfgA, articles, out);
  assert.equal(read(b.site, 'index.html'), bIndex);
});

test('смена host: старая привязка этого клиента убирается, чужая остается', () => {
  const out = tmp();
  run(cfgA, articles, out);
  run(cfgB, [], out);
  run({ ...cfgA, host: 'news.kuhni-test.ru' }, articles, out);
  assert.ok(!existsSync(join(out, 'hosts', 'blog.kuhni-test.ru')));
  assert.equal(readlinkSync(join(out, 'hosts', 'news.kuhni-test.ru')), '../sites/c-aaaa1111');
  assert.equal(readlinkSync(join(out, 'hosts', 'blog.okna-test.ru')), '../sites/c-bbbb2222');
});

test('снятая статья удаляется при следующей выгрузке, остальные остаются', () => {
  const out = tmp();
  const first = run(cfgA, articles, out);
  assert.ok(existsSync(join(first.site, 'materialy-fasadov', 'index.html')));
  const second = run(cfgA, pick('kak-vybrat-kuhnyu'), out);   // сервер больше не отдает статью (снята, решение 84)
  assert.equal(second.res.removed, 1);
  assert.ok(!existsSync(join(second.site, 'materialy-fasadov')));
  assert.ok(existsSync(join(second.site, 'kak-vybrat-kuhnyu', 'index.html')));
  assert.doesNotMatch(read(second.site, 'sitemap.xml'), /materialy-fasadov/);
});

test('нет карты согласованных статей: настройки отклоняются, обойти флагом в JSON нельзя', () => {
  assert.throws(() => parseClientConfig(cfgA), /approved: нужна карта/);
  assert.throws(() => parseClientConfig({ ...cfgA, require_approval: false }), /approved: нужна карта/);
  const none = run({ ...cfgA, approved: {} });
  assert.equal(none.posts.length, 0);
  assert.doesNotMatch(read(none.site, 'index.html'), /kak-vybrat-kuhnyu/);
});

test('согласованные статьи: публикуется только текст с совпавшим sha256, остальные пропускаются', () => {
  const sha = pick('kak-vybrat-kuhnyu')[0].sha256;
  const ok = run({ ...cfgA, approved: { 'kak-vybrat-kuhnyu': sha } });
  assert.deepEqual(ok.posts.map((p) => p.slug), ['kak-vybrat-kuhnyu']);
  assert.ok(ok.skipped.some((x) => x.slug === 'materialy-fasadov'));
  const changed = run({ ...cfgA, approved: { 'kak-vybrat-kuhnyu': 'a'.repeat(64) } });
  assert.equal(changed.posts.length, 0);
  // ключ карты из прототипа объекта не делает статью согласованной
  const proto = { ...pick('kak-vybrat-kuhnyu')[0], slug: 'constructor' };
  const r = run({ ...cfgA, approved: {} }, [proto]);
  assert.equal(r.posts.length, 0);
});

test('общие образцы: каждая статья, принятая импортом, выходит страницей; html страницы равен html карточки (A12-02, A10-03)', () => {
  const r = run(cfgA, ALL);
  assert.deepEqual(r.broken, []);
  assert.deepEqual(r.skipped, []);
  assert.deepEqual(r.posts.map((p) => p.slug).sort(), ALL.map((it) => it.slug).sort());
  for (const it of ALL) {
    const h = read(r.site, it.slug, 'index.html');
    assert.ok(h.includes(it.html), `в странице ${it.slug} не html карточки`);
  }
  // ссылки, которые разборщик карточки оставил текстом, в блоге тоже не ссылки
  const links = read(r.site, 'ssylki', 'index.html');
  assert.doesNotMatch(links, /href="[^"]*evil\.example/);
  assert.match(links, /href="https:\/\/example\.ru\/kuhni\/"/);
  // отвергнутое импортом в выгрузку не попадает, черновика нет
  assert.deepEqual(SAMPLES.rejected.map((x) => x.file), ['2026-12/10-bez-title.md', '2026-12/11-vneshnyaya-kartinka.md']);
  assert.ok(!ALL.some((it) => it.slug === 'chernovik'));
});

test('неисправная запись выгрузки не останавливает блог: она пропущена со счетчиком, остальные вышли', () => {
  const bad = [
    { ...pick('materialy-fasadov')[0], title: '' },
    { ...pick('materialy-fasadov')[0], slug: 'bez-daty', date: '2026-13-40' },
    { ...pick('materialy-fasadov')[0], slug: 'bez-html', html: '' },
    { ...pick('materialy-fasadov')[0], slug: 'skobki', title: 'Заголовок <script>' },
  ];
  const items = [...pick('kak-vybrat-kuhnyu'), ...bad];
  const r = run(cfgA, items);
  assert.deepEqual(r.posts.map((p) => p.slug), ['kak-vybrat-kuhnyu']);
  assert.deepEqual(r.broken.map((x) => x.slug).sort(), ['bez-daty', 'bez-html', 'materialy-fasadov', 'skobki']);
  assert.ok(existsSync(join(r.site, 'kak-vybrat-kuhnyu', 'index.html')));
});

test('границы заголовка и описания те же, что у импорта: табуляция и 151 эмодзи выходят, 301 знак нет (Issue #1244)', () => {
  const base = pick('materialy-fasadov')[0];
  const emoji = '🙂'.repeat(151); // 151 знак для Python, 302 единицы UTF-16
  const items = [
    { ...base, slug: 'tab', title: 'Фасады\tдля кухни', description: 'Что выбрать\tи почему' },
    { ...base, slug: 'emodzi', title: emoji, description: '🙂'.repeat(300) },
    { ...base, slug: 'dlinnyi', title: 'а'.repeat(301) },
    { ...base, slug: 'dlinnoe-opisanie', description: '🙂'.repeat(301) },
    { ...base, slug: 'upravlyayushchiy', title: 'Фасады\u0001' },
  ];
  const r = run(cfgA, items);
  assert.deepEqual(r.posts.map((p) => p.slug).sort(), ['emodzi', 'tab']);
  assert.deepEqual(r.broken.map((x) => x.slug).sort(), ['dlinnoe-opisanie', 'dlinnyi', 'upravlyayushchiy']);
  const tab = r.posts.find((p) => p.slug === 'tab');
  assert.equal(tab.title, 'Фасады для кухни');
  assert.equal(tab.description, 'Что выбрать и почему');
});

test('выгрузка другого клиента или не той схемы останавливает сборку и ничего не пишет', () => {
  const cfg = parseClientConfig({ ...cfgA, approved: approveAll(articles) });
  assert.throws(() => loadClientPosts(exportOf('c-bbbb2222', articles), cfg), /другого клиента/);
  assert.throws(() => loadClientPosts({ ...exportOf(cfg.clientId, articles), schema: 2 }, cfg), /schema 1/);
  assert.throws(() => loadClientPosts({ ...exportOf(cfg.clientId, articles), state: 'not_ready' }, cfg), /state ready/);
  assert.throws(() => loadClientPosts({ ...exportOf(cfg.clientId, articles), items: {} }, cfg), /items/);
});

test('статьи, которые сервер не выгрузил (skipped: html не сходится с хешем), считаются неисправными (приемка PR 698, С2)', () => {
  const cfg = parseClientConfig({ ...cfgA, approved: approveAll(articles) });
  const r = loadClientPosts({ ...exportOf(cfg.clientId, pick('kak-vybrat-kuhnyu')), skipped: 2 }, cfg);
  assert.deepEqual(r.posts.map((p) => p.slug), ['kak-vybrat-kuhnyu']);
  assert.equal(r.broken.length, 2);
  for (const bad of [-1, 1.5, '1', 5000]) {
    assert.throws(() => loadClientPosts({ ...exportOf(cfg.clientId, []), skipped: bad }, cfg), /skipped/);
  }
});

test('дубль slug в выгрузке: вторая запись неисправна, первая выходит', () => {
  const twice = [...pick('kak-vybrat-kuhnyu'), ...pick('kak-vybrat-kuhnyu')];
  const r = run(cfgA, twice);
  assert.deepEqual(r.posts.map((p) => p.slug), ['kak-vybrat-kuhnyu']);
  assert.deepEqual(r.broken, [{ slug: 'kak-vybrat-kuhnyu', reason: 'slug повторяется' }]);
});

test('порядок записи: страницы статей раньше списка и sitemap', () => {
  const cfg = parseClientConfig({ ...cfgA, approved: approveAll(articles) });
  const { posts } = loadClientPosts(exportOf(cfg.clientId, articles), cfg);
  const keys = [...renderClientBlog(cfg, posts, { today: TODAY, cssBase }).keys()];
  assert.ok(keys.indexOf('kak-vybrat-kuhnyu/index.html') < keys.indexOf('index.html'));
  assert.ok(keys.indexOf('index.html') < keys.indexOf('sitemap.xml'));
});

test('ссылка внутри каталога клиента: запись и удаление за его пределы не идут', () => {
  const out = tmp();
  const first = run(cfgA, articles, out);
  const victim = tmp();
  rmSync(join(first.site, 'kak-vybrat-kuhnyu'), { recursive: true });
  symlinkSync(victim, join(first.site, 'kak-vybrat-kuhnyu'));
  assert.throws(() => run(cfgA, articles, out), /символическая ссылка/);
  assert.deepEqual(readdirSync(victim), []);
});

test('ссылка вида /\\evil.ru в статье не становится ссылкой', () => {
  const h = renderMarkdown('[x](/\\evil.ru) и [y](//evil.ru) и [z](/ok/)');
  assert.doesNotMatch(h, /evil\.ru"/);
  assert.match(h, /href="\/ok\/"/);
});

test('настройки: проверка host, client_id, счетчика, цвета', () => {
  const bad = (patch, re) => assert.throws(() => parseClientConfig({ ...cfgA, approved: {}, ...patch }), re);
  bad({ host: 'kuhni-test.ru' }, /поддомен/);               // корень сайта клиента не занимаем
  bad({ host: 'Blog.Kuhni-Test.ru' }, /маленькими/);
  bad({ host: '10.0.0.1' }, /поддомен|IP/);
  bad({ host: 'blog.echo-ai.tech' }, /заняты/);
  bad({ host: 'echo-ai.tech' }, /поддомен|заняты/);
  bad({ host: 'blog..ru' }, /поддомен/);
  bad({ host: 'www.kuhni-test.ru' }, /www/);
  bad({ host: 'blog.sberbank.ru' }, /принадлежать сайту клиента/);   // чужой домен
  bad({ host: 'kuhni-test.msk.ru' }, /принадлежать сайту клиента/);  // корень в зоне третьего уровня
  bad({ site_url: undefined }, /site_url/);
  bad({ client_id: '../etc' }, /client_id/);
  bad({ client_id: 'A/B' }, /client_id/);
  bad({ client_id: '' }, /client_id/);
  bad({ metrika_id: '12ab' }, /metrika_id/);
  bad({ accent: 'red' }, /accent/);
  bad({ site_url: 'javascript:alert(1)' }, /site_url/);
  bad({ name: '<b>x</b>' }, /name/);
  bad({ approved: { 'a b': 'x' } }, /approved/);
  assert.equal(parseClientConfig({ ...cfgA, approved: {}, metrika_id: 12345678 }).metrikaId, '12345678');
});

test('экранирование: имя клиента с кавычками и & не ломает страницу', () => {
  const { site } = run({ ...cfgA, name: 'Кухни "Тест" & Ко' });
  const h = read(site, 'index.html');
  assert.match(h, /Кухни &quot;Тест&quot; &amp; Ко/);
  assert.doesNotMatch(h, /Кухни "Тест" & Ко/);
});

test('права: каталоги 0755 и файлы 0644 даже при umask 077 запускающего', () => {
  const out = tmp();
  const cfgFile = join(tmp(), 'client.json');
  writeFileSync(cfgFile, JSON.stringify({ ...cfgA, approved: approveAll(articles) }));
  const postsFile = join(tmp(), 'posts.json');
  writeFileSync(postsFile, JSON.stringify(exportOf('c-aaaa1111', articles)));
  execFileSync('sh', ['-c', 'umask 077; exec node "$0" --config "$1" --posts "$2" --out "$3" --today "$4"', join(root, 'client-blog.mjs'), cfgFile, postsFile, out, TODAY]);
  const site = join(out, 'sites', 'c-aaaa1111');
  for (const d of [join(out, 'sites'), site, join(site, 'kak-vybrat-kuhnyu'), join(out, 'hosts')]) assert.equal(statSync(d).mode & 0o777, 0o755, d);
  assert.equal(statSync(join(site, 'kak-vybrat-kuhnyu', 'index.html')).mode & 0o777, 0o644);
});

test('CLI: полный проход и повтор; ошибки дают код 1', () => {
  const out = tmp();
  const cfgFile = join(tmp(), 'client.json');
  const broken = { ...articles[0], slug: 'slomana', title: '' };
  writeFileSync(cfgFile, JSON.stringify({ ...cfgA, approved: approveAll([...articles, broken]) }));
  const postsFile = join(tmp(), 'posts.json');
  writeFileSync(postsFile, JSON.stringify(exportOf('c-aaaa1111', [...articles, broken])));
  const args = ['--config', cfgFile, '--posts', postsFile, '--out', out, '--today', TODAY];
  const r1 = execFileSync('node', [join(root, 'client-blog.mjs'), ...args], { encoding: 'utf8' });
  assert.match(r1, /статей 2, неисправных 1, записано файлов 7/);
  assert.match(r1, /^неисправна slomana: /m);
  const r2 = execFileSync('node', [join(root, 'client-blog.mjs'), ...args], { encoding: 'utf8' });
  assert.match(r2, /записано файлов 0, без изменений 7/);
  assert.ok(lstatSync(join(out, 'hosts', 'blog.kuhni-test.ru')).isSymbolicLink());
  const bad = spawnSync('node', [join(root, 'client-blog.mjs'), '--config', cfgFile, '--posts', postsFile], { encoding: 'utf8' });
  assert.equal(bad.status, 1);
  assert.match(bad.stderr, /не задан --out/);
  rmSync(out, { recursive: true });
});

test('safeUrl отвечает как safe_url сервера на общих пробах (Issue #620, A10-03)', () => {
  const { probes } = JSON.parse(readFileSync(join(root, 'test', 'fixtures', 'url-probes.json'), 'utf8'));
  assert.ok(probes.length >= 20);
  for (const [url, ok] of probes) assert.equal(safeUrl(url), ok, JSON.stringify(url));
});

// ---------- лента Дзена ----------
async function runDzen(rawCfg, items, out = tmp(), load = undefined) {
  const cfg = parseClientConfig({ approved: approveAll(items), ...rawCfg });
  const { posts } = loadClientPosts(exportOf(cfg.clientId, items), cfg);
  const covers = await clientCovers(cfg, posts, load);
  publishClientBlog(cfg, posts, { root: out, today: TODAY, cssBase, covers });
  return { out, site: join(out, 'sites', cfg.clientId) };
}
const md = (it) => ({ ...it, markdown: `## Раздел\n\nТекст статьи «${it.slug}».` });

test('Дзен: лента на поддомене клиента, картинки рядом со статьей, страницы под отрасли и статьи без markdown не идут', async () => {
  const [one, two] = articles;
  const { site, out } = await runDzen(cfgA, [md(one), two, { ...md(pick('materialy-fasadov')[0]), slug: 'dlya-salonov', segment: 'салоны' }]);
  const xml = read(site, 'dzen.xml');
  assert.equal(xml.split('<item>').length - 1, 1);
  assert.match(xml, new RegExp(`<link>https://blog\\.kuhni-test\\.ru/${one.slug}/</link>`));
  const png = readFileSync(join(site, one.slug, 'cover.png'));
  assert.equal(png.subarray(1, 4).toString(), 'PNG');
  assert.ok(png.readUInt32BE(16) >= 700, 'Дзен просит картинку от 700 пикселей');
  assert.ok(existsSync(join(site, one.slug, 'scene.png')));
  assert.ok(!existsSync(join(site, two.slug, 'cover.png')));
  assert.ok(!read(site, 'sitemap.xml').includes('dzen'));
  // блог закрыли от поиска: лента и картинки уходят с сайта, статьи остаются
  await runDzen({ ...cfgA, indexable: false }, [md(one), two], out);
  assert.ok(!existsSync(join(site, 'dzen.xml')) && !existsSync(join(site, one.slug, 'cover.png')));
  assert.ok(existsSync(join(site, one.slug, 'index.html')));
});

test('Дзен: страница услуги это предложение, в ленту не идет, а в блоге стоит', async () => {
  const [one, two] = articles;
  const { site } = await runDzen(cfgA, [md(two), { ...md(one), service: true }]);
  const xml = read(site, 'dzen.xml');
  assert.ok(xml.includes(`/${two.slug}/`) && !xml.includes(`/${one.slug}/`));
  assert.ok(existsSync(join(site, one.slug, 'index.html')));
});

test('подписи клиента: на странице подпись сайта, в ленте своя, битая подпись статью не держит', async () => {
  const [one, two] = articles;
  const site_ = '<p>Закажите замер на <a href="https://kuhni.ru/a?b=1&amp;c=2">kuhni.ru</a></p>', zen = '<p>Больше советов на сайте</p>';
  const { site } = await runDzen(cfgA, [{ ...md(one), call: site_, feed_call: zen }, { ...md(two), call: '<p onclick="x">я</p>' }]);
  const page = read(site, one.slug, 'index.html'), xml = read(site, 'dzen.xml');
  assert.ok(page.includes(site_) && !page.includes('Больше советов'));
  assert.ok(xml.includes(zen) && !xml.includes('Закажите замер'));
  const bare = read(site, two.slug, 'index.html');
  assert.ok(!bare.includes('onclick') && !bare.includes('<p >'), 'разметка не наша: статья выходит без подписи');
});

test('Дзен: у закрытого от поиска блога и без рисования картинок ленты нет, блог выходит', async () => {
  const items = articles.map(md);
  const broken = () => Promise.reject(new Error('нет модуля'));
  for (const [cfg, load] of [[{ indexable: false }], [{}, broken]]) {
    const { site } = await runDzen({ ...cfgA, ...cfg }, items, tmp(), load);
    assert.ok(!existsSync(join(site, 'dzen.xml')), JSON.stringify(cfg));
    assert.ok(existsSync(join(site, 'index.html')));
  }
});

test('Дзен: заголовок со знаком, которого нет в шрифте обложки: статья в ленте с картинкой без заголовка', async () => {
  const { site } = await runDzen(cfgA, [md({ ...articles[0], title: 'Кухня 10 м²' })]);
  assert.match(read(site, 'dzen.xml'), new RegExp(`<enclosure url="https://blog\\.kuhni-test\\.ru/${articles[0].slug}/scene\\.png"`));
  assert.ok(existsSync(join(site, articles[0].slug, 'scene.png')) && !existsSync(join(site, articles[0].slug, 'cover.png')));
});

test('Дзен: повторная сборка ничего не меняет, в том числе картинки', async () => {
  const items = articles.map(md);
  const { site, out } = await runDzen(cfgA, items);
  const before = walk(site).map((f) => [f, statSync(f).mtimeMs]);
  await runDzen(cfgA, items, out);
  assert.deepEqual(walk(site).map((f) => [f, statSync(f).mtimeMs]), before);
});
