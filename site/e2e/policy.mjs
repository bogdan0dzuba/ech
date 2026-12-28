// Политика содержимого страниц в настоящем браузере (Issue #637, docs/PAGE-POLICY.md): собирает сайт и блог клиента из
// тестовых статей, открывает каждую страницу с действующей политикой и падает на любом нарушении. Счетчик Метрики
// подменен: посещений нет, но его код обязан загрузиться и отправить просмотр.
//   npm install --no-save playwright && node e2e/policy.mjs          E2E_CHANNEL=chrome берет Chrome системы
import { execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import http from 'node:http';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, extname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadClientPosts, parseClientConfig, renderClientBlog } from '../lib/client-blog.mjs';

const { chromium } = createRequire(import.meta.url)('playwright');
const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const fixtures = join(root, 'test/fixtures');
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2', '.webp': 'image/webp' };
// То же, что делает настоящий счетчик: узел страны, прием просмотра запросом, картинкой, по wss и кадр Вебвизора
const TAG = `window.tagRan = true;
fetch('https://mc.yandex.com/watch/1', { method: 'POST', mode: 'no-cors' }); new Image().src = 'https://mc.yandex.ru/watch/1';
new WebSocket('wss://mc.yandex.ru/solid.ws'); document.head.append(Object.assign(document.createElement('script'), { src: 'https://yastatic.net/s3/metrika/x.js' }));
document.documentElement.append(Object.assign(document.createElement('iframe'), { src: 'https://mc.yandex.ru/metrika/frame.html' }));`;

function siteFiles(out) {
  execFileSync('node', [join(root, 'build.mjs')], {
    env: { PATH: process.env.PATH, SITE_OUT: out, BLOG_DIR: join(fixtures, 'blog'), UPDATES_DIR: join(fixtures, 'updates'), BUILD_DATE: '2026-12-08', AUDIT_API: 'https://api.echo-ai.tech' },
  });
  return new Map(readdirSync(out, { recursive: true }).filter((f) => statSync(join(out, f)).isFile()).map((f) => [f, readFileSync(join(out, f))]));
}

function blogFiles() {
  const items = JSON.parse(readFileSync(join(fixtures, 'client-articles.json'), 'utf8')).articles.map(({ file, ...it }) => it);
  const cfg = parseClientConfig({ client_id: 'c-aaaa1111', name: 'Кухни Тест', host: 'blog.example.ru', site_url: 'https://example.ru', metrika_id: '12345678', approved: Object.fromEntries(items.map((it) => [it.slug, it.sha256])) });
  const { posts } = loadClientPosts({ schema: 1, state: 'ready', client_id: cfg.clientId, items, skipped: 0 }, cfg);
  return renderClientBlog(cfg, posts, { today: '2026-12-09', cssBase: readFileSync(join(root, 'client-assets/blog.css'), 'utf8') });
}

/** Открывает все страницы и возвращает нарушения. */
async function visit(browser, files, change = (policy) => policy) {
  const policy = files.get('csp.txt');
  const server = http.createServer((q, r) => {
    const path = decodeURIComponent(new URL(q.url, 'http://x').pathname).slice(1);
    const name = files.has(path) ? path : `${path}${path && !path.endsWith('/') ? '/' : ''}index.html`;
    if (!files.has(name)) return void r.writeHead(404).end();
    r.writeHead(200, { 'Content-Type': TYPES[extname(name)] ?? 'text/plain', ...(policy ? { 'Content-Security-Policy': change(String(policy)) } : {}) });
    r.end(files.get(name));
  });
  await new Promise((done) => server.listen(0, '127.0.0.1', done));
  const context = await browser.newContext();
  await context.route((u) => u.hostname !== '127.0.0.1', (r) => (r.request().url().endsWith('/metrika/tag.js')
    ? r.fulfill({ contentType: 'text/javascript', body: TAG }) : r.fulfill({ status: 200, headers: { 'access-control-allow-origin': '*' }, body: '' })));
  await context.addInitScript(() => {
    window.refused = [];
    document.addEventListener('securitypolicyviolation', (e) => window.refused.push(`${e.effectiveDirective} ${e.blockedURI} ${e.sample}`.trim()));
  });
  const pages = [...files.keys()].filter((f) => f.endsWith('.html')), bad = [];
  await Promise.all([0, 1, 2, 3].map(async (n) => {
    for (let i = n; i < pages.length; i += 4) {
      const page = await context.newPage(), errors = [];
      page.on('pageerror', (e) => errors.push(`ошибка кода: ${e.message}`));
      await page.goto(`http://127.0.0.1:${server.address().port}/${pages[i].replace(/index\.html$/, '')}`);
      if (String(files.get(pages[i])).includes('/metrika/tag.js')) await page.waitForFunction(() => window.tagRan, null, { timeout: 5000 }).catch(() => errors.push('счетчик не загрузился'));
      await page.mouse.wheel(0, 3000);
      await page.waitForTimeout(150);
      bad.push(...[...errors, ...(await page.evaluate(() => window.refused))].map((what) => `/${pages[i]}: ${what}`));
      await page.close();
    }
  }));
  await context.close();
  server.close();
  return { pages: pages.length, bad };
}

const out = mkdtempSync(join(tmpdir(), 'echo-policy-'));
const browser = await chromium.launch({
  channel: process.env.E2E_CHANNEL || undefined,
  // wss подменой Playwright закрывать нельзя: политика к подмененному соединению не применяется. Поэтому чужих имен просто нет
  args: ['--no-proxy-server', '--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1'],
});
let failed = false;
try {
  const site = siteFiles(out), blog = blogFiles();
  for (const [name, files] of [['сайт', site], ['блог клиента', blog]]) {
    const { pages, bad } = await visit(browser, files);
    console.log(`${name}: страниц ${pages}, нарушений ${bad.length}`);
    for (const line of bad.slice(0, 20)) console.log(`  ${line}`);
    failed ||= bad.length > 0 || pages < 2;
  }
  const bare = [...blog].filter(([f, page]) => f.endsWith('.html') && !String(page).includes('http-equiv="Content-Security-Policy"'));
  if (bare.length) console.log(`блог клиента: без политики страниц ${bare.length}`);
  failed ||= bare.length > 0;
  // Контроль: проверка обязана видеть нарушение, иначе «нарушений 0» ничего не значит
  const broken = await visit(browser, new Map([...site].filter(([f]) => f === 'index.html' || f === 'csp.txt' || !f.endsWith('.html'))), (p) => p.replace(/ 'sha256-[^']+'/g, '').replace(/ https:\/\/mc\.yandex\.ru(?=[ ;])/, ''));
  console.log(`контроль без отпечатков: нарушений ${broken.bad.length}`);
  failed ||= !broken.bad.some((line) => /script-src/.test(line));
} finally {
  await browser.close();
  if (existsSync(out)) rmSync(out, { recursive: true });
}
process.exit(failed ? 1 : 0);
