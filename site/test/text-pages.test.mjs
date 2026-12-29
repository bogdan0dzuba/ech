// Текстовые страницы site/pages/*.md: разбор строгий, потому что они выходят с одной короткой приемкой (REVIEW-TIERS, 1в).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadTextPages, parseTextPage } from '../lib/text-pages.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const base = {
  title: 'Условия доставки статей Echo AI: сроки и порядок работы', heading: 'Условия доставки', short: 'Доставка', updated: '2026-12-22',
  description: 'Как Echo AI передает готовые статьи: сроки, порядок согласования и что делать, если статья не подошла.',
};
const md = (over = {}, body = '## Сроки\n\nТекст.\n') => `---\n${Object.entries({ ...base, ...over }).filter(([, v]) => v !== undefined).map(([k, v]) => `${k}: "${v}"`).join('\n')}\n---\n${body}`;
const bad = (re, over, body, name = 'dostavka.md') => assert.throws(() => parseTextPage(name, md(over, body)), re);
function build(files, blog) {
  const dir = mkdtempSync(join(tmpdir(), 'echo-pages-')); const out = mkdtempSync(join(tmpdir(), 'echo-out-'));
  for (const [f, t] of Object.entries(files)) writeFileSync(join(dir, f), t);
  execFileSync('node', [join(root, 'build.mjs')], { stdio: 'pipe', env: { PATH: process.env.PATH, SITE_OUT: out, PAGES_DIR: dir, BLOG_DIR: blog || join(dir, 'net') } });
  return (p) => readFileSync(join(out, p), 'utf8');
}

test('текстовая страница: адрес из имени, карта сайта, llms.txt, подвал по footer', () => {
  const read = build({ 'dostavka.md': md({ footer: 'yes', updated_label: 'Редакция от' }, '## Сроки\n\n- раз;\n- два.\n'), 'tihaya.md': md({ short: 'Тихая' }) });
  const h = read('dostavka/index.html');
  assert.match(h, /<h1>Условия доставки<\/h1>/);
  assert.match(h, /Редакция от 22\.12\.2026\./);
  assert.match(h, /<ul class="check">\s*<li>раз;<\/li>/);
  assert.ok(!read('tihaya/index.html').includes('Редакция'));
  assert.match(read('sitemap.xml'), /\/dostavka\/<\/loc><lastmod>2026-12-22</);
  assert.match(read('llms.txt'), /\[Доставка\]\(https:\/\/echo-ai\.tech\/dostavka\/\)/);
  assert.match(read('index.html'), /<a href="\/dostavka\/">Доставка<\/a>/);
  assert.ok(!read('index.html').includes('/tihaya/'));
});

test('в тексте нет HTML, скрипта, картинок и опасных ссылок', () => {
  for (const x of ['<script>alert(1)</script>', 'a <b>b</b>', '<!-- x -->', '<https://a.ru>', '<?php ?>', '</p>']) bad(/HTML в тексте/, {}, x);
  bad(/картинки/, {}, '![x](https://a.ru/x.png)');
  bad(/картинки/, {}, '![x][r]\n\n[r]: https://a.ru/x.png');
  const p = parseTextPage('dostavka.md', md({}, '[a](javascript:alert(1)) [b](//a.ru) [c](/kontakty/)'));
  assert.ok(!/javascript|\/\/a\.ru/.test(String(p.body)));
  assert.match(String(p.body), /<a href="\/kontakty\/">c<\/a>/);
  const e = String(parseTextPage('dostavka.md', md({ heading: 'A & <i>', updated_label: '<img>' })).body);
  assert.match(e, /<h1>A &amp; &lt;i&gt;<\/h1>/);
  assert.ok(!e.includes('<img>'));
});

test('поля и имя файла проверяются', () => {
  for (const k of ['title', 'description', 'heading', 'short', 'updated']) bad(new RegExp(`нет ${k}`), { [k]: undefined });
  bad(/неизвестное поле noindex/, { noindex: 'yes' });
  bad(/updated: существующая дата/, { updated: '2026-02-30' });
  bad(/footer/, { footer: 'da' });
  bad(/title 5 символов/, { title: 'Мало.' });
  bad(/description/, { description: 'Мало' });
  bad(/нет текста/, {}, '  \n');
  bad(/заголовок первого уровня/, {}, '# Раз');
  bad(/заголовок первого уровня/, {}, 'Раз\n===');
  bad(/первого уровня и флажки/, {}, '> # Раз');
  bad(/первого уровня и флажки/, {}, '- [ ] согласен');
  bad(/«ё»/, {}, 'ещё');
  for (const n of ['Dostavka.md', 'a_b.md', '-a.md', '.md', 'a.html', 'a.b.md']) bad(/имя файла/, {}, undefined, n);
});

test('ссылка вместо файла, каталог и занятый адрес останавливают сборку', () => {
  const dir = mkdtempSync(join(tmpdir(), 'echo-pages-'));
  symlinkSync('/etc/passwd', join(dir, 'a.md'));
  assert.throws(() => loadTextPages(dir), /только обычные файлы/);
  const d2 = mkdtempSync(join(tmpdir(), 'echo-pages-')); mkdirSync(join(d2, 'a.md'));
  assert.throws(() => loadTextPages(d2), /только обычные файлы/);
  // страницы из кода (в том числе политика и согласие) и каталоги сайта текстовым файлом не подменить
  for (const f of ['politika-konfidencialnosti', 'soglasie', 'kabinet', 'kontakty', 'blog', 'obnovleniya', 'demo', 'fonts']) {
    assert.throws(() => build({ [`${f}.md`]: md() }), /уже занят/, f);
  }
  assert.deepEqual(loadTextPages(join(dir, 'net')), []);
});

const clinic = { industry: 'Медицина и клиники', short: 'Клиники', heading: 'Продвижение сайта клиники' };
const shop = { industry: 'Интернет-магазины', short: 'Магазины', heading: 'Продвижение интернет-магазина', updated: '2026-12-25' };

test('страница отрасли: пункт меню, раздел «Отрасли», соседние отрасли и проверка сайта', () => {
  const read = build({ 'klinika.md': md(clinic), 'magazin.md': md(shop), 'dostavka.md': md() });
  const h = read('klinika/index.html');
  assert.match(h, /<a href="\/">Главная<\/a> \/ <a href="\/otrasli\/">Отрасли<\/a> \/ Клиники/);
  const own = h.slice(h.indexOf('<main'), h.indexOf('</main>'));
  // проверка сайта на самой странице: форма сверху и внизу, призыв и кнопка в шапке ведут к верхней, на главную не уводят
  assert.deepEqual([...own.matchAll(/<form class="audit" id="([^"]+)"/g)].map((m) => m[1]), ['audit', 'audit-2']);
  assert.match(own, /<a class="btn btn-accent btn-lg" href="#audit">/);
  assert.ok(!h.includes('href="/#audit"'));
  assert.match(own, /href="\/magazin\/"[^>]*>.*?<b>Интернет-магазины<\/b>/s);
  assert.ok(!own.includes('href="/klinika/"'), 'страница не ссылается сама на себя');
  assert.match(h, /"audienceType":"Медицина и клиники"/);
  assert.match(h, /"name":"Отрасли","item":"https:\/\/echo-ai\.tech\/otrasli\/"/);
  // стили отрасли с отпечатком в адресе; на страницах без своей формы кнопка шапки ведет на форму главной
  assert.match(h, /<link rel="stylesheet" href="\/industry\/base\.css\?v=[0-9a-f]{8}">\s*<link rel="stylesheet" href="\/industry\/med\.css\?v=[0-9a-f]{8}">/);
  const menu = read('index.html');
  for (const p of [menu, read('dostavka/index.html')]) assert.match(p, /btn-small" href="\/#audit">Бесплатный аудит/);
  assert.match(menu, /<li><a href="\/klinika\/">Медицина и клиники<\/a><\/li>/);
  assert.match(menu, /<li>Логистика<\/li>/);
  assert.match(menu, /<a href="\/otrasli\/">Все отрасли<\/a>/);
  const hub = read('otrasli/index.html');
  const list = hub.slice(hub.indexOf('<main'), hub.indexOf('</main>'));
  assert.match(list, /<h2>Услуги<\/h2>.*klinika.*<h2>Торговля и город<\/h2>.*magazin/s);
  assert.ok(!list.includes('Дом и стройка') && !list.includes('/dostavka/'));
  assert.match(read('sitemap.xml'), /\/otrasli\/<\/loc><lastmod>2026-12-25</);
  assert.match(read('llms.txt'), /\[Отрасли\]\(https:\/\/echo-ai\.tech\/otrasli\/\)/);
  // обычная текстовая страница прежняя
  const plain = read('dostavka/index.html');
  assert.ok(!plain.slice(plain.indexOf('<main'), plain.indexOf('</main>')).includes('/otrasli/'));
  assert.ok(!plain.includes('dostavka/#service'));
  // отрасль пока одна: блока соседних нет
  assert.ok(!build({ 'klinika.md': md(clinic) })('klinika/index.html').includes('Другие отрасли'));
});

test('страниц отраслей нет: раздела нет, пункты меню остаются словами', () => {
  const read = build({ 'dostavka.md': md() });
  assert.throws(() => read('otrasli/index.html'), /ENOENT/);
  assert.match(read('index.html'), /<li>Медицина и клиники<\/li>/);
  assert.ok(!read('index.html').includes('/otrasli/') && !read('sitemap.xml').includes('/otrasli/'));
});

test('отрасль только из меню и одна страница на отрасль', () => {
  bad(/industry: одно из/, { industry: 'Астрологи' });
  bad(/industry: одно из/, { industry: '' });
  bad(/footer: страница отрасли/, { ...clinic, footer: 'yes' });
  const dir = mkdtempSync(join(tmpdir(), 'echo-pages-'));
  writeFileSync(join(dir, 'a.md'), md(clinic)); writeFileSync(join(dir, 'b.md'), md(clinic));
  assert.throws(() => loadTextPages(dir), /у отрасли «Медицина и клиники» две страницы/);
  assert.throws(() => build({ 'otrasli.md': md(), 'klinika.md': md(clinic) }), /уже занят/);
});

const seo = { service: 'SEO под ключ', short: 'SEO под ключ', heading: 'SEO под ключ', posts: 'primer-stati, net-takoy' };
const texts = { service: 'Статьи для сайта', short: 'Статьи', heading: 'Статьи для сайта', updated: '2026-12-30' };

test('страница услуги: меню, блок главной, статьи блога в обе стороны, другие услуги', () => {
  const blog = join(root, 'test', 'fixtures', 'blog');
  const read = build({ 'stati.md': md(texts), 'seo.md': md(seo), 'klinika.md': md(clinic) }, blog);
  const main = (p) => { const h = read(p); return h.slice(h.indexOf('<main'), h.indexOf('</main>')); };
  // меню на каждой странице, порядок по перечню, а не по имени файла
  for (const p of ['index.html', 'klinika/index.html', 'blog/primer-stati/index.html']) assert.match(read(p), /<summary>Услуги<\/summary>.*href="\/seo\/".*href="\/stati\/".*<summary>Отрасли<\/summary>/s);
  const home = main('index.html');
  assert.match(home, /id="uslugi".*href="\/seo\/">SEO под ключ<.*href="\/stati\/">Статьи для сайта<.*id="ceny"/s);
  assert.ok(!home.includes('Аудит сайта</a>'), 'услуги без страницы нет в блоке');
  const own = main('seo/index.html');
  assert.match(own, /href="\/#audit"/);
  assert.match(own, /Почитайте перед решением.*href="\/blog\/primer-stati\/"/s);
  assert.ok(!own.includes('net-takoy') && !own.includes('href="/seo/"'), 'нет ссылок на статью, которой нет, и на саму себя');
  assert.match(own, /Другие услуги.*href="\/stati\/"/s);
  assert.ok(!main('stati/index.html').includes('Почитайте перед решением'));
  assert.match(read('seo/index.html'), /"serviceType":"SEO под ключ"/);
  assert.ok(!read('seo/index.html').includes('BusinessAudience'));
  assert.match(main('blog/primer-stati/index.html'), /Услуга Echo AI по этой теме: <a href="\/seo\/">SEO под ключ<\/a>\./);
  assert.match(read('sitemap.xml'), /<loc>https:\/\/echo-ai\.tech\/<\/loc><lastmod>2026-12-30</);
});

test('статья уже ведет на аудит и кейс: ссылка на услуги остается, для двух услуг во множественном числе', () => {
  const blog = mkdtempSync(join(tmpdir(), 'echo-blog-'));
  writeFileSync(join(blog, 'a.md'), `---\ntitle: "${base.title}"\ndescription: "${base.description}"\ndate: 2026-12-01\nstatus: published\n---\n[Аудит](/#audit) и [кейс](/kejs/lida/).\n`);
  const read = build({ 'stati.md': md({ ...texts, posts: 'a' }), 'seo.md': md({ ...seo, posts: 'a' }) }, blog);
  assert.match(read('blog/a/index.html'), /Можем сделать за вас<\/h2>\s*<p>Услуги Echo AI по этой теме: <a href="\/seo\/">SEO под ключ<\/a>, <a href="\/stati\/">Статьи для сайта<\/a>\./);
});

test('страниц услуг нет: ни меню, ни блока, ни строки под статьей', () => {
  const read = build({ 'dostavka.md': md() }, join(root, 'test', 'fixtures', 'blog'));
  for (const p of ['index.html', 'blog/primer-stati/index.html']) assert.ok(!/<summary>Услуги<|id="uslugi"|Услуга Echo AI/.test(read(p)), p);
});

test('поля услуги проверяются, одна страница на услугу', () => {
  bad(/service: одно из/, { service: 'Реклама' });
  bad(/service: одно из/, { service: '' });
  bad(/без industry и footer/, { ...seo, industry: 'Логистика' });
  bad(/без industry и footer/, { ...seo, footer: 'yes' });
  bad(/posts: только у страницы услуги/, { posts: 'primer-stati' });
  bad(/posts: имена статей/, { ...seo, posts: 'a, ../b' });
  bad(/posts: имена статей/, { ...seo, posts: '' });
  bad(/статья названа дважды/, { ...seo, posts: 'a, b, a' });
  const dir = mkdtempSync(join(tmpdir(), 'echo-pages-'));
  writeFileSync(join(dir, 'a.md'), md(seo)); writeFileSync(join(dir, 'b.md'), md(seo));
  assert.throws(() => loadTextPages(dir), /у услуги «SEO под ключ» две страницы/);
});
