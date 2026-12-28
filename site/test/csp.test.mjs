// Политика содержимого страниц (Issue #637): каждый встроенный скрипт сборки разрешен отпечатком, лишнего не разрешено.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { policy, scriptHashes } from '../lib/csp.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
function build(env = {}) {
  const out = mkdtempSync(join(tmpdir(), 'echo-csp-'));
  execFileSync('node', [join(root, 'build.mjs')], {
    env: { PATH: process.env.PATH, SITE_OUT: out, BLOG_DIR: join(root, 'test/fixtures/blog'), UPDATES_DIR: join(root, 'test/fixtures/updates'), BUILD_DATE: '2026-12-08', ...env },
  });
  return out;
}
const directives = (text) => Object.fromEntries(text.split('; ').map((d) => { const [name, ...values] = d.split(' '); return [name, values]; }));
const sha = (code) => `'sha256-${createHash('sha256').update(code).digest('base64')}'`;

test('сборка сайта: код каждой страницы разрешен, чужого кода и небезопасных разрешений нет', () => {
  const out = build({ AUDIT_API: 'https://api.echo-ai.tech' });
  const text = readFileSync(join(out, 'csp.txt'), 'utf8');
  assert.ok(!/[\r\n]/.test(text), 'одна строка: это значение заголовка');
  const p = directives(text);
  const files = readdirSync(out, { recursive: true }).filter((f) => f.endsWith('.html'));
  const used = new Set();
  for (const f of files) {
    const page = readFileSync(join(out, f), 'utf8');
    for (const [, attrs, code] of page.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/g)) {
      if (attrs.includes('ld+json')) continue;
      const src = attrs.match(/src="([^"]+)"/);
      if (src) assert.match(src[1], /^\/[a-z]/, `${f}: скрипт со своего сайта`);
      else { assert.ok(p['script-src'].includes(sha(code)), `${f}: отпечаток встроенного кода`); used.add(sha(code)); }
    }
  }
  assert.ok(files.includes(join('demo', 'index.html')) && files.includes('404.html'));
  assert.deepEqual(new Set(p['script-src'].filter((v) => v.startsWith("'sha256"))), used, 'лишних отпечатков нет');
  // Адреса выписаны здесь, а не взяты из csp.mjs: потеря адреса счетчика или лишний адрес должны ронять тест
  assert.deepEqual(p['script-src'].filter((v) => !v.startsWith("'sha256")), ["'self'", 'https://mc.yandex.ru', 'https://mc.yandex.com', 'https://yastatic.net']);
  const hosts = ['mc.yandex.ru', 'mc.yandex.by', 'mc.yandex.kz', 'mc.yandex.az', 'mc.yandex.kg', 'mc.yandex.lv', 'mc.yandex.md', 'mc.yandex.tj', 'mc.yandex.tm', 'mc.yandex.uz',
    'mc.yandex.ee', 'mc.yandex.fr', 'mc.yandex.lt', 'mc.yandex.com', 'mc.yandex.co.il', 'mc.yandex.com.ge', 'mc.yandex.com.am', 'mc.yandex.com.tr', 'mc.yandex.com.ru', 'mc.webvisor.org'];
  assert.deepEqual(p['connect-src'], ["'self'", 'https://api.echo-ai.tech', ...hosts.map((h) => `https://${h}`), ...hosts.map((h) => `wss://${h}`)]);
  assert.deepEqual(p['frame-src'], ['blob:', ...hosts.map((h) => `https://${h}`)]);
  assert.deepEqual(p['img-src'], ["'self'", 'data:', 'blob:', 'https:']);
  assert.deepEqual([p['object-src'], p['base-uri'], p['frame-ancestors']], [["'none'"], ["'none'"], ["'self'"]]);
});

test('счетчик отключен: адресов Метрики в политике нет', () => {
  const p = readFileSync(join(build({ METRIKA_ID: 'off' }), 'csp.txt'), 'utf8');
  assert.ok(!/yandex|yastatic|webvisor/.test(p));
  assert.match(p, /frame-src 'none'/);
});

test('отпечатки: весь встроенный код считается, данные и файлы нет', () => {
  assert.deepEqual(scriptHashes('<script>a()\r\nb()</script><script type="module" crossorigin>c()</script><script data-x="a>b">d()</script ><SCRIPT type=text/jscript>e()</SCRIPT>'), ['a()\nb()', 'c()', 'd()', 'e()'].map(sha));
  assert.deepEqual(scriptHashes('<!-- тут <script> нужен --><title><script></title><script>a = "<script>"</script>'), [sha('a = "<script>"')]);
  assert.deepEqual(scriptHashes('<script type="application/ld+json">{}</script><script src="/a.js" defer></script>'), []);
});

test('чего политика не пропустит, останавливает сборку; те же слова в тексте и значениях атрибутов нет', () => {
  for (const bad of ['<a href="" onclick="x()">', '<img src=x onerror=x()>', '<svg/onload=x()>', '<p title="a>b" onclick=x()>', '<a class="b"\n  href="javascript:x()">', "<form action='javascript:x()'>",
    '<button formaction="javascript:x()">', '<script src="https://evil.example/a.js"></script>', '<script src="//evil.example/a.js"></script>']) {
    assert.throws(() => scriptHashes(bad, 'a.html'), /^Error: a\.html: /, bad);
  }
  scriptHashes('<script>s = "<a onclick=\'x\'>"</script><!-- <a onclick="x"> --><p data-on="1">onclick="x"</p>');
  scriptHashes('<meta name="description" content="Вызов ym в атрибуте onclick= и ссылка href=javascript:"><img alt=\'<a onclick="x">\'>');
});

test('пустой комментарий останавливает сборку: браузер закрывает его раньше, чем разбор', () => {
  for (const bad of ['<!--><script>a()</script><!-- -->', '<!---><script>a()</script>']) assert.throws(() => scriptHashes(bad, 'a.html'), /^Error: a\.html: пустой комментарий/);
  scriptHashes('<!----><!-- - -->');
});

test('живая проверка: прошло только при действующей политике, которая разрешает код страницы', () => {
  const dir = mkdtempSync(join(tmpdir(), 'echo-live-')), page = '<script>a()</script>';
  const ask = (head) => {
    writeFileSync(join(dir, 'head'), `HTTP/2 200\r\n${head}\r\n\r\n`);
    writeFileSync(join(dir, 'page'), page);
    return execFileSync('node', [join(root, '../scripts/live_page_policy.mjs'), join(dir, 'head'), join(dir, 'page')], { encoding: 'utf8' }).split('|')[0];
  };
  const good = policy({ hashes: [sha('a()')] });
  assert.equal(ask(`content-security-policy: ${good}`), 'прошло');
  for (const head of ['x: 1', 'content-security-policy: ', `content-security-policy-report-only: ${good}`, `content-security-policy: ${policy({})}`,
    `content-security-policy: ${good.replace("script-src 'self'", "script-src 'self' 'unsafe-inline'")}`, `content-security-policy: ${good}\r\ncontent-security-policy: ${good}`]) assert.equal(ask(head), 'не прошло', head);
});

test('в метатеге нет frame-ancestors: браузер его там не принимает', () => {
  assert.ok(!policy({ meta: true }).includes('frame-ancestors'));
});

test('политика без счетчика', () => {
  assert.equal(policy({ connect: ['https://api.example'] }), "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' https://api.example; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'");
});
