// Справочник обновлений: формат данных, проверки CI и страницы (решение 63, content/echo-ai/updates/README.md).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, writeFileSync, cpSync, rmSync, mkdirSync, existsSync, readdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { alice, loadUpdates, recordErrors, plural } from '../lib/updates.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const fixtures = join(root, 'test', 'fixtures', 'updates');
const real = join(root, '..', 'content', 'echo-ai', 'updates');
const TODAY = '2026-12-08';

function copyFixtures() {
  const dir = mkdtempSync(join(tmpdir(), 'echo-upd-'));
  cpSync(fixtures, dir, { recursive: true });
  return dir;
}
function build(updates, env = {}) {
  const out = mkdtempSync(join(tmpdir(), 'echo-site-'));
  execFileSync('node', [join(root, 'build.mjs')], {
    env: { PATH: process.env.PATH, SITE_OUT: out, BLOG_DIR: join(root, 'test', 'fixtures', 'blog'), UPDATES_DIR: updates, BUILD_DATE: TODAY, ...env },
    encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'],
  });
  return out;
}
const read = (out, p) => readFileSync(join(out, p), 'utf8');
const rec = (dir, platform, id) => JSON.parse(readFileSync(join(dir, 'records', platform, `${id}.json`), 'utf8'));
const put = (dir, r, name) => writeFileSync(join(dir, 'records', r.platform, name || `${r.id}.json`), JSON.stringify(r, null, 2));
function buildError(dir) {
  try { build(dir); } catch (e) { return String(e.stderr); }
  assert.fail('сборка должна была упасть');
}

test('рабочие данные content/echo-ai/updates проходят проверку формата', () => {
  const data = loadUpdates(real);
  assert.ok(data.total >= 92, `записей ${data.total}`);
  assert.ok(data.guides.size >= 8);
  for (const r of data.records) assert.ok(data.guides.has(r.guide_id));
});

test('страницы: раздел, методика, страница площадки с карточками, без черновиков и будущих', () => {
  const out = build(fixtures);
  const hub = read(out, 'obnovleniya/index.html');
  const g = read(out, 'obnovleniya/google/index.html');
  const y = read(out, 'obnovleniya/yandex/index.html');
  const m = read(out, 'obnovleniya/metodika/index.html');
  assert.match(hub, /href="\/obnovleniya\/google\/"/);
  assert.match(hub, /href="\/obnovleniya\/yandex\/"/);
  const { section } = loadUpdates(fixtures, { today: TODAY });
  assert.ok(hub.includes('<h1>' + section.heading + '</h1>'));
  assert.ok(hub.includes('<p>' + section.lead + '</p>'));
  assert.match(hub, /class="radar-month"/);
  assert.match(hub, /<form class="radar-tools" hidden>/);
  assert.match(hub, /<script src="\/radar\.js" defer>/);
  assert.ok(existsSync(join(out, 'radar.js')));
  assert.equal((hub.match(/<details class="radar-item /g) || []).length, loadUpdates(fixtures, { today: TODAY }).records.length);
  assert.match(hub, /href="\/obnovleniya\/google\/#google-2026-11-core"/);
  assert.match(g, /<article class="upd" id="google-2026-11-core"/);
  assert.match(g, /data-category="core" data-importance="major" data-status="completed" data-year="2026"/);
  assert.doesNotMatch(g, /google-2026-12-draft|Черновик, который/);
  assert.doesNotMatch(g, /google-2026-12-future/);
  assert.doesNotMatch(hub, /google-2026-12-future|google-2026-12-draft/);
  // Карточка: даты, статус, первоисточник, проверка, методика, пересечение периодов, комментарий специалиста.
  assert.match(g, /<time datetime="2026-11-10">10 ноября 2026<\/time> – <time datetime="2026-11-24">24 ноября 2026<\/time>/);
  assert.match(g, /Первоисточник: <a href="https:\/\/status\.search\.google\.com\/incidents\/test1" rel="noopener" target="_blank">status\.search\.google\.com<\/a> \(November core update\)/);
  assert.match(g, /href="\/obnovleniya\/metodika\/#diagnose"/);
  assert.match(g, /В тот же период<\/dt><dd><ul class="plain"><li><a href="\/obnovleniya\/google\/#google-2026-11-spam">/);
  assert.match(g, /Тестовый комментарий специалиста/);
  assert.match(g, /<section class="upd-year" id="y2025"/);
  assert.match(g, /<script src="\/updates\.js" defer><\/script>/);
  assert.match(g, /<form class="upd-filters"[^>]*hidden>/, 'без JavaScript фильтры скрыты, видны все события');
  assert.match(g, /<option value="core">Основное ранжирование \(1\)<\/option>/);
  assert.match(g, /3 события с 2025 по 2026 год/);
  assert.match(y, /Сбой/);
  for (const id of ['method', 'diagnose', 'content']) assert.match(m, new RegExp(`<section id="${id}" class="upd-guide">`));
  assert.ok(m.indexOf('id="method"') < m.indexOf('id="diagnose"'), 'порядок руководств по order');
  // Карта сайта и llms.txt
  const sm = read(out, 'sitemap.xml');
  assert.match(sm, /<loc>https:\/\/echo-ai\.tech\/obnovleniya\/google\/<\/loc><lastmod>2026-12-05<\/lastmod>/);
  assert.match(sm, /\/obnovleniya\/metodika\//);
  assert.match(read(out, 'llms.txt'), /\/obnovleniya\/google\//);
  assert.ok(existsSync(join(out, 'updates.js')));
  // Ссылка в шапке
  assert.match(read(out, 'index.html'), /<a href="\/obnovleniya\/">Обновления<\/a>/);
});

test('новая площадка добавляется только данными: taxonomy.json и записи, без кода', () => {
  const dir = copyFixtures();
  const t = JSON.parse(readFileSync(join(dir, 'taxonomy.json'), 'utf8'));
  t.platforms.push({
    id: 'telegram', name: 'Telegram', group: 'social', order: 30,
    title: 'Обновления Telegram для бизнеса: каналы, поиск и реклама',
    description: 'Изменения Telegram, важные для каналов компаний: поиск, рекомендации, статистика. Даты, статус и первоисточник у каждого события.',
    heading: 'Обновления Telegram', lead: 'Изменения Telegram по официальным сообщениям.',
    source_prefixes: ['https://telegram.org/blog/'], sources: [{ label: 'Блог Telegram', url: 'https://telegram.org/blog/' }],
  });
  writeFileSync(join(dir, 'taxonomy.json'), JSON.stringify(t));
  mkdirSync(join(dir, 'records', 'telegram'));
  put(dir, { ...rec(dir, 'google', 'google-2025-03-docs'), id: 'telegram-2026-11-search', platform: 'telegram', title: 'Тестовое изменение поиска Telegram', source_url: 'https://telegram.org/blog/test' });
  const out = build(dir);
  assert.match(read(out, 'obnovleniya/telegram/index.html'), /id="telegram-2026-11-search"/);
  const hub = read(out, 'obnovleniya/index.html');
  assert.match(hub, /<h2>Соцсети и мессенджеры<\/h2>/);
  assert.doesNotMatch(hub, /Нейросети и ИИ-ассистенты/, 'пустая группа не показывается');
});

test('площадка с одним или двумя событиями закрыта от поиска, с третьим открывается сама', () => {
  const dir = copyFixtures();
  const all = readdirSync(join(dir, 'records', 'google')).map((f) => JSON.parse(readFileSync(join(dir, 'records', 'google', f), 'utf8')));
  const live = all.filter((r) => r.editorial_status === 'published' && r.published_at <= TODAY);
  assert.equal(live.length, 3);
  const seen = (out) => [/name="robots" content="index/.test(read(out, 'obnovleniya/google/index.html')),
    read(out, 'sitemap.xml').includes('/obnovleniya/google/<'), read(out, 'llms.txt').includes('/obnovleniya/google/')];
  assert.deepEqual(seen(build(dir)), [true, true, true]);
  put(dir, { ...live[2], editorial_status: 'draft' }); // черновики и будущие записи в счет не идут
  const out = build(dir);
  assert.deepEqual(seen(out), [false, false, false]);
  const hub = read(out, 'obnovleniya/index.html');
  assert.match(hub, /href="\/obnovleniya\/google\/"/, 'людям страница по-прежнему доступна');
  assert.ok(hub.includes(live[0].summary), 'события целиком есть на главной раздела');
});

test('дата проверки на странице площадки берется из checked_at, а не из дня публикации', () => {
  const dir = copyFixtures();
  const r = rec(dir, 'google', 'google-2026-11-core');
  put(dir, { ...r, published_at: TODAY });
  put(dir, { ...r, id: 'google-2026-11-older', end_date: null, checked_at: r.event_date });
  const checked = loadUpdates(dir, { today: TODAY }).records.filter((x) => x.platform === 'google').map((x) => x.checked_at).sort().pop();
  assert.ok(checked < TODAY);
  assert.ok(read(build(dir), 'obnovleniya/google/index.html').includes(`данные проверены <time datetime="${checked}"`));
});

test('площадка без опубликованных записей не получает пустую страницу', () => {
  const dir = copyFixtures();
  rmSync(join(dir, 'records', 'yandex'), { recursive: true });
  const out = build(dir);
  assert.ok(!existsSync(join(out, 'obnovleniya', 'yandex', 'index.html')));
  assert.doesNotMatch(read(out, 'sitemap.xml'), /obnovleniya\/yandex/);
});

test('проверка формата: ошибки записи роняют сборку с понятным текстом', () => {
  const cases = [
    [(r) => ({ ...r, platform: 'bing' }), /platform «bing» не описана/],
    [(r) => ({ ...r, category: 'magic' }), /category «magic» не описана/],
    [(r) => ({ ...r, status: 'done' }), /status «done» не описан/],
    [(r) => ({ ...r, source_url: 'http://status.search.google.com/x' }), /только https/],
    [(r) => ({ ...r, source_url: 'https://seo-blog.example.com/news' }), /не из source_prefixes/],
    [(r) => ({ ...r, source_url: 'https://support.google.com/webmasters/thread/123' }), /не из source_prefixes/],
    [(r) => ({ ...r, source_url: 'https://developers.google.com/search-console-forum/x' }), /не из source_prefixes/],
    [(r) => ({ ...r, source_url: 'https://developers.google.com/community/search/x' }), /не из source_prefixes/],
    [(r) => ({ ...r, source_url: 'https://evil.status.search.google.com/incidents/x' }), /не из source_prefixes/],
    [(r) => ({ ...r, source_url: 'https://developers.google.com/search/../community/x' }), /не из source_prefixes/],
    [(r) => ({ ...r, id: 42 }), /id: нужна строка/],
    [(r) => ({ ...r, end_date: 5 }), /end_date: нужна строка или null/],
    [(r) => ({ ...r, summary: 'Невидимый\u200bсимвол внутри текста события' }), /невидимые или управляющие/],
    [(r) => ({ ...r, summary: 'Смена направления \u202e текста внутри события' }), /невидимые или управляющие/],
    [(r) => ({ ...r, echo_advice: 'Подробности и скидки на evil-seo.com/promo для всех' }), /адреса сайтов только в source_url/],
    [(r) => ({ ...r, end_date: '2026-12-07', checked_at: '2026-12-05' }), /будущее окончание/],
    [(r) => ({ ...r, end_date: '2026-11-01' }), /end_date раньше event_date/],
    [(r) => ({ ...r, status: 'announced' }), /end_date только у завершенных/],
    [(r) => ({ ...r, checked_at: '2026-12-09' }), /позже даты сборки/],
    [(r) => ({ ...r, event_date: '2026-02-30' }), /event_date: существующая дата/],
    [(r) => ({ ...r, title: 'Ещё одно обновление ранжирования' }), /буква «ё»/],
    [(r) => ({ ...r, summary: 'Подробнее <script>alert(1)</script> тут' }), /HTML не допускается/],
    [(r) => ({ ...r, echo_advice: 'Читайте подробности на https://example.com прямо сейчас' }), /ссылки и адреса сайтов только в source_url/],
    [(r) => ({ ...r, guide_id: 'nope' }), /нет файла guides\/nope\.md/],
    [(r) => ({ ...r, extra: 1 }), /неизвестное поле «extra»/],
    [(r) => { const x = { ...r }; delete x.summary; return x; }, /нет поля «summary»/],
    [(r) => { const x = { ...r }; delete x.published_at; return x; }, /published_at: дата ГГГГ-ММ-ДД обязательна/],
    [(r) => { const x = { ...r }; delete x.article_advice; return x; }, /нет поля «article_advice»/],
    [(r) => { const x = { ...r, event_date: '2026-01-01' }; delete x.article_advice; return x; }, /нет поля «article_advice»/],
    [(r) => ({ ...r, article_advice: 'Коротко.' }), /article_advice: длина 8, нужно 20-250/],
    [(r) => ({ ...r, article_advice: 'а'.repeat(251) }), /article_advice: длина 251, нужно 20-250/],
    [(r) => ({ ...r, article_advice: 7 }), /article_advice: нужна строка или null/],
    [(r) => ({ ...r, summary: null }), /summary: нужна строка/],
    [(r) => ({ ...r, scope: 'US only' }), /scope: код из taxonomy\.json или текст по-русски/],
  ];
  const ctxDir = copyFixtures();
  const data = loadUpdates(ctxDir, { today: TODAY });
  const base = rec(ctxDir, 'google', 'google-2026-11-core');
  assert.deepEqual(recordErrors(base, { ...data, today: TODAY }), []);
  assert.deepEqual(recordErrors({ ...base, article_advice: 'Отвечать на запрос в первом абзаце.' }, { ...data, today: TODAY }), []);
  const old = { ...base, event_date: '2025-12-31' };
  delete old.article_advice;
  assert.deepEqual(recordErrors(old, { ...data, today: TODAY }), [], 'до 2026 года поле необязательно');
  const yandex = rec(ctxDir, 'yandex', 'yandex-2026-10-webmaster');
  delete yandex.article_advice;
  assert.match(recordErrors(yandex, { ...data, today: TODAY }).join('; '), /нет поля «article_advice»/);
  const recent = { ...base, event_date: '2026-11-10', engine_change: 2036 };
  assert.deepEqual(recordErrors(recent, { ...data, today: TODAY }), []);
  assert.deepEqual(recordErrors({ ...recent, engine_change: 'Не нужна: меняется только вид выдачи.' }, { ...data, today: TODAY }), []);
  for (const [value, re] of [[undefined, /нет поля «engine_change»/], [null, /engine_change: номер задачи/], [0, /engine_change: номер задачи/],
    [20.5, /engine_change: номер задачи/], ['#2036', /engine_change: длина 5, нужно 20-250/]]) {
    const r = { ...recent, engine_change: value };
    if (value === undefined) delete r.engine_change;
    assert.match(recordErrors(r, { ...data, today: TODAY }).join('; '), re);
  }
  for (const [mut, re] of cases) {
    const errs = recordErrors(mut(base), { ...data, today: TODAY }).join('; ');
    assert.match(errs, re, `ожидалась ошибка ${re}, получено: ${errs}`);
  }
  // На уровне файлов: имя файла, каталог площадки, дубль id, битый JSON; сборка падает.
  let dir = copyFixtures();
  put(dir, base, 'wrong-name.json');
  assert.match(buildError(dir), /имя файла должно быть google-2026-11-core\.json/);
  dir = copyFixtures();
  writeFileSync(join(dir, 'records', 'yandex', 'google-2026-11-core.json'), JSON.stringify(base));
  const err = buildError(dir);
  assert.match(err, /лежит в records\/yandex\/, а platform «google»/);
  assert.match(err, /уже занят файлом/);
  dir = copyFixtures();
  writeFileSync(join(dir, 'records', 'google', 'broken.json'), '{"id": ');
  assert.match(buildError(dir), /не разобран JSON/);
});

test('проверка формата: taxonomy, руководства и тексты раздела', () => {
  let dir = copyFixtures();
  const t = JSON.parse(readFileSync(join(dir, 'taxonomy.json'), 'utf8'));
  t.platforms[0].title = 'Короткий заголовок';
  t.platforms[0].group = 'nowhere';
  writeFileSync(join(dir, 'taxonomy.json'), JSON.stringify(t));
  let err = buildError(dir);
  assert.match(err, /platforms\.google: группа «nowhere» не описана/);
  assert.match(err, /title 18 символов, нужно 50-60/);
  dir = copyFixtures();
  writeFileSync(join(dir, 'guides', 'diagnose.md'), '---\ntitle: "Без порядка"\n---\nКороткий текст.\n');
  err = buildError(dir);
  assert.match(err, /order: целое число/);
  assert.match(err, /короче 100 символов/);
  dir = copyFixtures();
  writeFileSync(join(dir, 'guides', 'diagnose.md'), readFileSync(join(dir, 'guides', 'diagnose.md'), 'utf8') + '\nСм. [разбор](https://seo-blog.example.com/x) и [форум](https://support.google.com/webmasters/thread/1).\n');
  err = buildError(dir);
  assert.match(err, /ссылка https:\/\/seo-blog\.example\.com\/x не на раздел первоисточника/);
  assert.match(err, /ссылка https:\/\/support\.google\.com\/webmasters\/thread\/1 не на раздел/);
  // Формы ссылок, которых не видно в исходнике: сноска без пробела, автоссылка www, адрес почты (проверка готового HTML).
  for (const [add, re] of [
    ['\nСм. [разбор][1].\n\n[1]:https://seo-blog.example.com/x\n', /ссылка https:\/\/seo-blog\.example\.com\/x не на раздел/],
    ['\nПодробнее на www.seo-blog.example.com сегодня.\n', /ссылка http:\/\/www\.seo-blog\.example\.com не на раздел/],
    ['\nПишите spam@seo-blog.example.com сегодня.\n', /ссылка mailto:spam@seo-blog\.example\.com не на раздел/],
  ]) {
    dir = copyFixtures();
    writeFileSync(join(dir, 'section.md'), readFileSync(join(dir, 'section.md'), 'utf8') + add);
    assert.match(buildError(dir), re);
  }
  dir = copyFixtures();
  const t2 = JSON.parse(readFileSync(join(dir, 'taxonomy.json'), 'utf8'));
  t2.platforms[0].source_prefixes = ['http://status.search.google.com/', 'https://developers.google.com/search/?x=1'];
  writeFileSync(join(dir, 'taxonomy.json'), JSON.stringify(t2));
  err = buildError(dir);
  assert.match(err, /source_prefixes: «http:\/\/status\.search\.google\.com\/» нужен https-адрес/);
  assert.match(err, /source_prefixes: «https:\/\/developers\.google\.com\/search\/\?x=1»/);
  dir = copyFixtures();
  writeFileSync(join(dir, 'section.md'), readFileSync(join(dir, 'section.md'), 'utf8').replace(/^title: .*$/m, 'title: "Справочник"'));
  assert.match(buildError(dir), /section\.md: title 10 символов/);
});

test('без JavaScript панель фильтров и сообщение о пустом результате скрыты стилем', () => {
  const css = readFileSync(join(root, 'assets', 'styles.css'), 'utf8');
  assert.match(css, /\.upd-filters\[hidden\],\.upd-empty\[hidden\][^{]*\{display:none\}/);
  assert.ok(css.indexOf('.upd-filters[hidden]') < css.indexOf('.upd-filters{'), 'правило hidden объявлено до стиля панели и не перебивается');
});

test('updates.js: фильтры, счетчик, пустой результат, без «ё»', () => {
  const js = readFileSync(join(root, 'assets', 'updates.js'), 'utf8');
  assert.doesNotMatch(js, /ё/i);
  assert.match(js, /aria-live|upd-count/);
  assert.match(js, /history\.replaceState/);
  assert.match(js, /form\.hidden = false/);
});

test('склонение числа событий', () => {
  assert.equal(plural(1, 'событие', 'события', 'событий'), '1 событие');
  assert.equal(plural(3, 'событие', 'события', 'событий'), '3 события');
  assert.equal(plural(11, 'событие', 'события', 'событий'), '11 событий');
  assert.equal(plural(92, 'событие', 'события', 'событий'), '92 события');
  assert.equal(plural(56, 'событие', 'события', 'событий'), '56 событий');
});

test('Алиса в заголовке и описании, без совпадений внутри слов', () => {
  const r = { platform: 'yandex', category: 'ai_search', title: 'Новый поиск', summary: 'Для специалистов по продвижению' };
  assert.equal(alice(r), false);
  assert.equal(alice({ ...r, title: 'Ответы Алисы' }), true);
  assert.equal(alice({ ...r, category: 'analytics', summary: 'Отчет «Алиса AI»' }), true);
  assert.equal(alice({ ...r, platform: 'google', title: 'Алиса' }), false);
  assert.equal(alice({ ...r, platform: 'yandex-maps', title: 'Алиса' }), true);
  assert.equal(alice({ ...r, category: 'core', title: 'Алиса' }), false);
});
