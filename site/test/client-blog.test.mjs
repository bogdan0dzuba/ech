import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, existsSync, readdirSync, statSync, lstatSync, readlinkSync, writeFileSync, mkdirSync, cpSync, rmSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseClientConfig, loadClientPosts, publishClientBlog, writeFileAtomic } from '../lib/client-blog.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const articles = join(root, 'test', 'fixtures', 'client-articles');
const cssBase = readFileSync(join(root, 'client-assets', 'blog.css'), 'utf8');
const TODAY = '2026-12-09';

const cfgA = { require_approval: false, client_id: 'c-aaaa1111', name: 'Кухни Тест', host: 'blog.kuhni-test.ru', site_url: 'https://kuhni-test.ru', metrika_id: '12345678', description: 'Статьи о выборе кухни.' };
const cfgB = { require_approval: false, client_id: 'c-bbbb2222', name: 'Окна Тест', host: 'blog.okna-test.ru', site_url: 'https://okna-test.ru' };
const tmp = () => mkdtempSync(join(tmpdir(), 'echo-cblog-'));
const read = (...p) => readFileSync(join(...p), 'utf8');
function walk(dir, acc = []) {
  for (const f of readdirSync(dir)) { const p = join(dir, f); statSync(p).isDirectory() ? walk(p, acc) : acc.push(p); }
  return acc;
}
function run(rawCfg, dir = articles, out = tmp(), today = TODAY) {
  const cfg = parseClientConfig(rawCfg);
  const { posts, skipped } = loadClientPosts(dir, cfg, today);
  const res = publishClientBlog(cfg, posts, { root: out, today, cssBase });
  return { cfg, posts, skipped, res, out, site: join(out, 'sites', cfg.clientId) };
}

test('страницы: список, статьи по slug, canonical на поддомен, один h1, черновик и будущая дата не публикуются', () => {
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
    const title = h.match(/<title>(.*?)<\/title>/)[1];
    assert.ok(title.length >= 50 && title.length <= 60, `title ${title.length}`);
  }
  assert.ok(!existsSync(join(site, 'chernovik')) && !existsSync(join(site, 'budushchee')));
  assert.match(read(site, 'kak-vybrat-kuhnyu', 'index.html'), /<div class="tablewrap"><table>/);
  assert.match(read(site, '404.html'), /noindex/);
});

test('sitemap и robots блога указывают на поддомен клиента', () => {
  const { site } = run(cfgA);
  const sm = read(site, 'sitemap.xml');
  assert.match(sm, /<loc>https:\/\/blog\.kuhni-test\.ru\/<\/loc>/);
  assert.match(sm, /<loc>https:\/\/blog\.kuhni-test\.ru\/materialy-fasadov\/<\/loc><lastmod>2026-12-05<\/lastmod>/);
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
  const emptyDir = tmp();
  const b = run(cfgB, emptyDir, out);
  assert.notEqual(a.site, b.site);
  assert.ok(!existsSync(join(b.site, 'kak-vybrat-kuhnyu')));
  assert.doesNotMatch(read(b.site, 'index.html'), /Кухни Тест|kuhni-test/);
  assert.equal(readlinkSync(join(out, 'hosts', 'blog.kuhni-test.ru')), '../sites/c-aaaa1111');
  assert.equal(readlinkSync(join(out, 'hosts', 'blog.okna-test.ru')), '../sites/c-bbbb2222');
  // клиент B пытается занять host клиента A: отказ, ничего нового не записано
  const before = walk(out).sort();
  assert.throws(() => run({ ...cfgB, host: 'blog.kuhni-test.ru' }, emptyDir, out), /другому клиенту|занят/);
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
  run(cfgB, tmp(), out);
  run({ ...cfgA, host: 'news.kuhni-test.ru' }, articles, out);
  assert.ok(!existsSync(join(out, 'hosts', 'blog.kuhni-test.ru')));
  assert.equal(readlinkSync(join(out, 'hosts', 'news.kuhni-test.ru')), '../sites/c-aaaa1111');
  assert.equal(readlinkSync(join(out, 'hosts', 'blog.okna-test.ru')), '../sites/c-bbbb2222');
});

test('снятая статья удаляется при следующей выгрузке, остальные остаются', () => {
  const dir = tmp();
  cpSync(articles, dir, { recursive: true });
  const out = tmp();
  const first = run(cfgA, dir, out);
  assert.ok(existsSync(join(first.site, 'materialy-fasadov', 'index.html')));
  const f = join(dir, '2026-12', '02-materialy-fasadov.md');
  writeFileSync(f, readFileSync(f, 'utf8').replace('status: published', 'status: draft'));
  const second = run(cfgA, dir, out);
  assert.equal(second.res.removed, 1);
  assert.ok(!existsSync(join(second.site, 'materialy-fasadov')));
  assert.ok(existsSync(join(second.site, 'kak-vybrat-kuhnyu', 'index.html')));
  assert.doesNotMatch(read(second.site, 'sitemap.xml'), /materialy-fasadov/);
});

test('нет карты согласованных статей: выгрузка не стартует (ничего не публикуется молча)', () => {
  const { require_approval, ...noFlag } = cfgA;
  assert.throws(() => parseClientConfig(noFlag), /approved: нужна карта/);
  const none = run({ ...noFlag, approved: {} });
  assert.equal(none.posts.length, 0);
  assert.equal(none.skipped.length, 2);
  assert.doesNotMatch(read(none.site, 'index.html'), /kak-vybrat-kuhnyu/);
});

test('согласованные статьи: публикуется только текст с совпавшим sha256', () => {
  const file = join(articles, '2026-12', '01-kak-vybrat-kuhnyu.md');
  const sha = createHash('sha256').update(readFileSync(file, 'utf8')).digest('hex');
  const ok = run({ ...cfgA, approved: { 'kak-vybrat-kuhnyu': sha } });
  assert.deepEqual(ok.posts.map((p) => p.slug), ['kak-vybrat-kuhnyu']);
  assert.deepEqual(ok.skipped.map((s) => s.slug), ['materialy-fasadov']);
  const changed = run({ ...cfgA, approved: { 'kak-vybrat-kuhnyu': 'a'.repeat(64) } });
  assert.equal(changed.posts.length, 0);
});

test('настройки: проверка host, client_id, счетчика, цвета', () => {
  const bad = (patch, re) => assert.throws(() => parseClientConfig({ ...cfgA, ...patch }), re);
  bad({ host: 'kuhni-test.ru' }, /поддомен/);               // корень сайта клиента не занимаем
  bad({ host: 'Blog.Kuhni-Test.ru' }, /маленькими/);
  bad({ host: '10.0.0.1' }, /поддомен|IP/);
  bad({ host: 'blog.echo-ai.tech' }, /заняты/);
  bad({ host: 'echo-ai.tech' }, /поддомен|заняты/);
  bad({ host: 'blog..ru' }, /поддомен/);
  bad({ host: 'www.kuhni-test.ru' }, /www/);
  bad({ client_id: '../etc' }, /client_id/);
  bad({ client_id: 'A/B' }, /client_id/);
  bad({ client_id: '' }, /client_id/);
  bad({ metrika_id: '12ab' }, /metrika_id/);
  bad({ accent: 'red' }, /accent/);
  bad({ site_url: 'javascript:alert(1)' }, /site_url/);
  bad({ name: '<b>x</b>' }, /name/);
  bad({ approved: { 'a b': 'x' } }, /approved/);
  assert.equal(parseClientConfig({ ...cfgA, metrika_id: 12345678 }).metrikaId, '12345678');
});

test('экранирование: имя клиента с кавычками и & не ломает страницу', () => {
  const { site } = run({ ...cfgA, name: 'Кухни "Тест" & Ко' });
  const h = read(site, 'index.html');
  assert.match(h, /Кухни &quot;Тест&quot; &amp; Ко/);
  assert.doesNotMatch(h, /Кухни "Тест" & Ко/);
});

test('ошибка формата статьи останавливает выгрузку и ничего не пишет', () => {
  const dir = tmp();
  mkdirSync(join(dir, '2026-12'));
  writeFileSync(join(dir, '2026-12', '01-plohaya.md'), '---\ntitle: "Короткий title"\ndescription: "x"\ndate: 2026-12-01\nstatus: published\n---\nТекст');
  const out = tmp();
  assert.throws(() => run(cfgA, dir, out), /title \d+ символов/);
  assert.ok(!existsSync(join(out, 'sites')));
});

test('дубль slug в разных месяцах останавливает выгрузку', () => {
  const dir = tmp();
  cpSync(articles, dir, { recursive: true });
  mkdirSync(join(dir, '2027-01'));
  cpSync(join(articles, '2026-12', '01-kak-vybrat-kuhnyu.md'), join(dir, '2027-01', '09-kak-vybrat-kuhnyu.md'));
  assert.throws(() => run(cfgA, dir), /slug «kak-vybrat-kuhnyu» уже занят/);
});

test('права: каталоги 0755 и файлы 0644 даже при umask 077 запускающего', () => {
  const out = tmp();
  const cfgFile = join(tmp(), 'client.json');
  writeFileSync(cfgFile, JSON.stringify(cfgA));
  execFileSync('sh', ['-c', 'umask 077; exec node "$0" --config "$1" --articles "$2" --out "$3" --today "$4"', join(root, 'client-blog.mjs'), cfgFile, articles, out, TODAY]);
  const site = join(out, 'sites', 'c-aaaa1111');
  for (const d of [join(out, 'sites'), site, join(site, 'kak-vybrat-kuhnyu'), join(out, 'hosts')]) assert.equal(statSync(d).mode & 0o777, 0o755, d);
  assert.equal(statSync(join(site, 'kak-vybrat-kuhnyu', 'index.html')).mode & 0o777, 0o644);
});

test('CLI: полный проход и повтор; ошибки дают код 1', () => {
  const out = tmp();
  const cfgFile = join(tmp(), 'client.json');
  writeFileSync(cfgFile, JSON.stringify(cfgA));
  const args = ['--config', cfgFile, '--articles', articles, '--out', out, '--today', TODAY];
  const r1 = execFileSync('node', [join(root, 'client-blog.mjs'), ...args], { encoding: 'utf8' });
  assert.match(r1, /статей 2, записано файлов 7/);
  const r2 = execFileSync('node', [join(root, 'client-blog.mjs'), ...args], { encoding: 'utf8' });
  assert.match(r2, /записано файлов 0, без изменений 7/);
  assert.ok(lstatSync(join(out, 'hosts', 'blog.kuhni-test.ru')).isSymbolicLink());
  const bad = spawnSync('node', [join(root, 'client-blog.mjs'), '--config', cfgFile, '--articles', articles], { encoding: 'utf8' });
  assert.equal(bad.status, 1);
  assert.match(bad.stderr, /не задан --out/);
  rmSync(out, { recursive: true });
});
