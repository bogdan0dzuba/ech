import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, existsSync, readdirSync, statSync, writeFileSync, mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const fixtures = join(root, 'test', 'fixtures', 'blog');

function build(env = {}, blog = fixtures) {
  const out = mkdtempSync(join(tmpdir(), 'echo-site-'));
  const res = execFileSync('node', [join(root, 'build.mjs')], {
    env: { PATH: process.env.PATH, SITE_OUT: out, BLOG_DIR: blog, BUILD_DATE: '2026-12-08', ...env }, encoding: 'utf8',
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
const publicHtml = walk(out).filter((f) => f.endsWith('.html') && !f.includes('/demo/') && !/\/yandex_[0-9a-f]{16}\.html$/.test(f));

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

test('по умолчанию noindex; с SITE_INDEX=1 без контактов сборка падает', () => {
  assert.match(read(out, 'index.html'), /noindex, nofollow/);
  assert.throws(() => build({ SITE_INDEX: '1' }), /OPERATOR_NAME|CONTACT_EMAIL/);
  const ok = build({ SITE_INDEX: '1', CONTACT_EMAIL: 'a@example.com', OPERATOR_NAME: 'Тест', OPERATOR_INN: '123456789012' });
  assert.match(read(ok.out, 'index.html'), /index, follow/);
  assert.match(read(ok.out, 'kontakty/index.html'), /mailto:a@example\.com/);
  assert.match(read(ok.out, 'kabinet/index.html'), /noindex/); // кабинет всегда закрыт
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
    for (const m of h.matchAll(/href="(\/[^"#]*)(#[^"]*)?"/g)) {
      const p = m[1];
      const target = p.endsWith('/') ? join(out, p, 'index.html') : join(out, p);
      assert.ok(existsSync(target), `${f}: битая ссылка ${p}`);
    }
  }
});

test('Метрика: нет счетчика по умолчанию, один скрипт при METRIKA_ID, мусор отвергается', () => {
  assert.ok(!read(out, 'index.html').includes('mc.yandex.ru'));
  const m = build({ METRIKA_ID: '12345678' });
  assert.equal((read(m.out, 'index.html').match(/mc\.yandex\.ru/g) || []).length, 1);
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

test('robots.txt: Sitemap только при открытой индексации', () => {
  assert.ok(!read(out, 'robots.txt').includes('Sitemap: https'));
  const ok = build({ SITE_INDEX: '1', CONTACT_EMAIL: 'a@example.com', OPERATOR_NAME: 'Тест', OPERATOR_INN: '123456789012' });
  assert.match(read(ok.out, 'robots.txt'), /Sitemap: https:\/\/echo-ai\.tech\/sitemap\.xml/);
});

test('файл подтверждения Вебмастера попадает в сборку без изменений', () => {
  assert.match(read(out, 'yandex_c016710c36711a04.html'), /Verification: c016710c36711a04/);
});

test('главная: форма аудита, FAQPage, скрипт; адрес приема заявок только https', () => {
  const h = read(out, 'index.html');
  assert.equal((h.match(/<form class="audit"/g) || []).length, 2);
  assert.match(h, /data-endpoint=""/); // по умолчанию заявки никуда не уходят
  assert.match(h, /<script src="\/site\.js" defer><\/script>/);
  assert.ok(existsSync(join(out, 'site.js')));
  const ld = JSON.parse(h.match(/<script type="application\/ld\+json">(.*?)<\/script>/s)[1]);
  const faq = ld['@graph'].find((x) => x['@type'] === 'FAQPage');
  assert.ok(faq && faq.mainEntity.length >= 5);
  // Вопросы в разметке совпадают с видимыми на странице (одинаковый текст для роботов и людей)
  for (const q of faq.mainEntity) assert.ok(h.includes(`<summary>${q.name}</summary>`), q.name);
  assert.match(read(out, 'politika-konfidencialnosti/index.html'), /форма ничего не отправляет/);
  // Без текстов юриста включить прием заявок нельзя; поля формы без name, чтобы без скрипта ничего не ушло
  assert.throws(() => build({ AUDIT_ENDPOINT: 'https://api.echo-ai.tech/api/public/audit-request' }), /текстов юриста/);
  assert.ok(!/<input[^>]*\sname=/.test(h));
  assert.throws(() => build({ AUDIT_ENDPOINT: 'http://api.echo-ai.tech/x' }));
  assert.throws(() => build({ AUDIT_ENDPOINT: 'https://api.echo-ai.tech/x?a="><script>' }));
});

test('site.js без буквы «ё»', () => {
  assert.ok(!/ё/i.test(readFileSync(join(root, 'assets', 'site.js'), 'utf8')));
});
