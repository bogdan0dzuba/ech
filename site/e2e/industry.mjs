// Страницы отраслей в настоящем браузере: каждая кнопка ведет куда надо, форма проверки и заявка доходят до сервера.
// Собирает сайт со страницей на каждую отрасль (своего текста нет: берет заготовку), сервер проверки подменен.
//   npm install --no-save playwright && node e2e/industry.mjs [ключ отрасли...]    E2E_CHANNEL=chrome берет Chrome системы
import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, extname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { LOOKS } from '../lib/industry/looks.mjs';

const { chromium } = createRequire(import.meta.url)('playwright');
const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2' };
const KEY = 'k'.repeat(43), API = 'https://api.echo-ai.tech';
const stub = (name) => `---
title: "Продвижение сайта отрасли: заготовка для проверки кнопок"
description: "Заготовка страницы отрасли: своего текста пока нет, проверяется только работа кнопок и формы на ней."
heading: "Продвижение отрасли"
short: "${name}"
updated: "2026-12-30"
industry: "${name}"
---
Вводный абзац.

## Какие страницы нужны

- **Услуга.** Условия и порядок.
- **Вопрос.** Ответ по делу.

## Кто ищет

Вводная строка раздела.

| Кто | Что ищет |
|---|---|
| Закупщик | Условия |

## Порядок

1. Проверяем сайт.
2. Пишем.

## Вопросы

### Нужен ли новый сайт?

Нет.
`;

const dir = mkdtempSync(join(tmpdir(), 'echo-industry-')), pagesDir = mkdtempSync(join(tmpdir(), 'echo-pages-'));
const where = new Map(); // отрасль: адрес ее страницы
for (const f of readdirSync(join(root, 'pages')).filter((x) => x.endsWith('.md'))) {
  copyFileSync(join(root, 'pages', f), join(pagesDir, f));
  const industry = readFileSync(join(root, 'pages', f), 'utf8').match(/^industry: "?([^"\n]+)/m)?.[1];
  if (industry) where.set(industry, `/${f.replace('.md', '')}/`);
}
for (const { key, name } of LOOKS.values()) if (!where.has(name)) { writeFileSync(join(pagesDir, `zagotovka-${key}.md`), stub(name)); where.set(name, `/zagotovka-${key}/`); }
execFileSync('node', [join(root, 'build.mjs')], { env: { PATH: process.env.PATH, SITE_OUT: dir, PAGES_DIR: pagesDir, BLOG_DIR: join(root, 'test/fixtures/blog'), UPDATES_DIR: join(root, 'test/fixtures/updates'), METRIKA_ID: 'off', AUDIT_API: API } });
const files = new Map(readdirSync(dir, { recursive: true }).filter((f) => statSync(join(dir, f)).isFile()).map((f) => [f, readFileSync(join(dir, f))]));
const fileOf = (path) => { const p = decodeURIComponent(path).slice(1); return files.has(p) ? p : `${p}${p && !p.endsWith('/') ? '/' : ''}index.html`; };

const server = http.createServer((q, r) => {
  const name = fileOf(new URL(q.url, 'http://x').pathname);
  if (!files.has(name)) return void r.writeHead(404).end();
  r.writeHead(200, { 'Content-Type': TYPES[extname(name)] ?? 'text/plain', 'Content-Security-Policy': String(files.get('csp.txt')) }).end(files.get(name));
});
await new Promise((done) => server.listen(0, '127.0.0.1', done));
const base = `http://127.0.0.1:${server.address().port}`;

const report = (domain, open) => ({
  key: KEY, domain, status: 'done', pdf_url: `/public/audit/${KEY}/pdf`, locked: !open, lead: { open: true, consent_version: consent },
  summary: { scores: { seo: { value: 61 }, geo: { value: 40 } }, counts: { errors: 3, warnings: 5 } },
  preview: { checks: [{ title: 'Карта сайта', status: 'ok' }], totals: {} }, full: open ? { checks: [{ title: 'Карта сайта', status: 'ok' }], totals: {} } : null,
});
const consent = String(files.get('index.html')).match(/data-consent="([^"]+)"/)[1];

async function api(page, sent) {
  let domain = '', open = false;
  await page.route((u) => u.origin !== base, async (route) => {
    const q = route.request(), path = new URL(q.url()).pathname, cors = { 'access-control-allow-origin': '*', 'access-control-allow-headers': '*' };
    if (!q.url().startsWith(API)) return route.abort();
    if (q.method() === 'OPTIONS') return route.fulfill({ status: 204, headers: cors });
    const body = q.postDataJSON?.() ?? null;
    if (q.method() === 'POST') sent.push([path, body]);
    if (path === '/public/audit') { domain = body.url; open = false; }
    if (path.endsWith('/lead')) open = true;
    return route.fulfill({ status: 200, headers: cors, json: report(domain, open) });
  });
}

const inView = (page, sel) => page.waitForFunction((s) => { const r = document.querySelector(s).getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; }, sel, { timeout: 15000 });
// Клик делает человек: Playwright сам проверит, что кнопка видна и ничем не закрыта
async function check(browser, name, phone) {
  const page = await browser.newPage({ viewport: phone ? { width: 390, height: 844 } : { width: 1366, height: 800 }, hasTouch: phone, isMobile: phone, reducedMotion: 'reduce' });
  page.setDefaultTimeout(6000);
  const path = where.get(name), look = LOOKS.get(name), sent = [], bad = [];
  const step = async (what, run) => { try { await run(); } catch (e) { bad.push(`${what}: ${String(e.message).split('\n')[0]}`); } };
  const must = (ok, what) => { if (!ok) throw new Error(what); };
  page.on('pageerror', (e) => bad.push(`ошибка кода: ${e.message}`));
  await page.addInitScript(() => document.addEventListener('securitypolicyviolation', (e) => { (window.refused ??= []).push(`${e.effectiveDirective} ${e.blockedURI}`); }));
  await api(page, sent);
  await page.goto(base + path);

  // Лишнее за краем прячет overflow, поэтому меряем сам текст. Рисунки и бегущая лента (aria-hidden) не в счет
  await step('ширина', async () => {
    for (const width of phone ? [320, 390] : [1000, 1280, 1366]) {
      await page.setViewportSize({ width, height: 844 });
      const cut = await page.evaluate(() => {
        const out = [], walk = document.createTreeWalker(document.querySelector('main'), NodeFilter.SHOW_TEXT), range = document.createRange();
        while (walk.nextNode()) {
          const box = walk.currentNode.parentElement;
          if (!walk.currentNode.data.trim() || box.closest('svg,[aria-hidden=true],.sr,[hidden],dialog')) continue;
          range.selectNodeContents(walk.currentNode);
          if ([...range.getClientRects()].some((r) => r.width && (r.left < -1 || r.right > document.documentElement.clientWidth + 1))) out.push(walk.currentNode.data.trim().slice(0, 40));
        }
        const field = document.querySelector('#audit-url').clientWidth;
        if (field < 150) out.push(`поле адреса ${field} px`);
        return out;
      });
      must(!cut.length, `при ${width} px за краем: ${cut.slice(0, 3).join(' | ')}`);
    }
  });
  await step('блоки не налезают', async () => {
    const over = await page.evaluate(() => {
      const box = (e) => e.getBoundingClientRect(), hit = (a, b) => a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1;
      const out = [...document.querySelectorAll('.is > .wrap')].filter((w) => [...w.children].some((a, i, all) => all.slice(i + 1).some((b) => hit(box(a), box(b))))).map((w) => w.querySelector('h2').textContent);
      const hero = document.querySelector('.ih'), range = document.createRange(), walk = document.createTreeWalker(hero, NodeFilter.SHOW_TEXT);
      while (walk.nextNode()) if (walk.currentNode.data.trim() && !walk.currentNode.parentElement.closest('svg,.sr,[hidden]')) { range.selectNodeContents(walk.currentNode); if (box(range).bottom > box(hero).bottom + 1) out.push(walk.currentNode.data.trim().slice(0, 40)); }
      return out;
    });
    must(!over.length, over.join(' | '));
  });
  await step('шрифт и стили', async () => must(await page.evaluate(async () => { await document.fonts.ready; return [...document.styleSheets].length >= 3 && [...document.fonts].every((f) => f.status !== 'error'); }), 'не загрузились'));
  await step('ссылки', async () => {
    const links = await page.evaluate(() => [...document.querySelectorAll('a[href]')].map((a) => [a.getAttribute('href'), a.textContent.trim()]));
    for (const [href, text] of links) {
      must(text || href === '/', `ссылка без текста ${href}`);
      if (/^(https?:|mailto:|tel:)/.test(href)) continue;
      const u = new URL(href, base + path), file = fileOf(u.pathname);
      must(files.has(file), `«${text}» ведет на несуществующую ${href}`);
      if (u.hash) must(String(files.get(file)).includes(`id="${u.hash.slice(1)}"`), `«${text}»: на странице нет места ${href}`);
    }
  });
  for (const [what, sel] of [['кнопка в шапке', '.bar-cta .btn-accent'], ['призыв посередине', '.i-strip .btn']]) {
    await step(what, async () => { await page.click(sel); await inView(page, '#audit .audit-row'); must(new URL(page.url()).pathname === path, 'увела на другую страницу'); });
  }
  const run = async (id, url) => {
    sent.length = 0;
    await page.fill(`#${id}-url`, url);
    await page.click(`#${id} button[type=submit]`);
    await page.waitForSelector(`#${id} [data-act=get-full]`);
    must(sent[0]?.[0] === '/public/audit' && sent[0][1].url === url, `на сервер ушло ${JSON.stringify(sent[0])}`);
  };
  await step('фокус', async () => {
    const plain = await page.evaluate(() => getComputedStyle(document.querySelector('#audit .audit-row')).outlineStyle);
    await page.focus('#audit-url');
    must(plain === 'none' && await page.evaluate(() => getComputedStyle(document.querySelector('#audit .audit-row')).outlineStyle) === 'solid', 'у поля адреса нет рамки фокуса');
  });
  await step('форма сверху', () => run('audit', 'primer-odin.ru'));
  await step('заявка сверху', async () => {
    await page.click('#audit [data-act=get-full]');
    await page.fill('#lead-contact', '+7 900 000-00-00');
    await page.click('#lead [data-act=send]');
    must(sent.length === 1 && /согласие/.test(await page.textContent('#lead .audit-msg')), 'заявка ушла без согласия');
    await page.check('#lead [data-f=consent]');
    await page.click('#lead [data-act=send]');
    await page.waitForFunction(() => /Заявка принята/.test(document.querySelector('#audit .audit-msg').textContent));
    const [to, body] = sent[1];
    must(to === `/public/audit/${KEY}/lead` && body.contact.value === '+79000000000' && body.consent.version === consent, `на сервер ушло ${JSON.stringify(sent[1])}`);
  });
  await step('форма снизу', async () => { await run('audit-2', 'primer-dva.ru'); await page.click('#audit-2 [data-act=get-full]'); await page.waitForSelector('#lead[open]'); await page.click('#lead [data-act=close]'); });
  await step('пустой адрес', async () => { sent.length = 0; await page.fill('#audit-url', 'не сайт'); await page.click('#audit button[type=submit]'); must(await page.textContent('#audit .audit-msg') && !sent.length, 'опечатка ушла на сервер'); });
  await step('вопросы', async () => { const q = page.locator('.is-faq details').first(); if (await q.count()) { await q.locator('summary').click(); must(await q.evaluate((d) => d.open), 'не открылся'); } });
  await step('меню «Отрасли»', async () => {
    const other = [...where].find(([n]) => n !== name);
    await page.evaluate(() => scrollTo(0, 0));
    await page.click('.nav-dd summary:text-is("Отрасли")');
    await page.click(`.mega a:text-is("${other[0]}")`);
    await page.waitForURL(base + other[1]);
    await page.goBack();
  });
  await step('плитка другой отрасли', async () => { await page.locator('.i-near .i-tile').first().click(); await page.waitForURL((u) => u.pathname !== path); must(files.has(fileOf(new URL(page.url()).pathname)), page.url()); });
  bad.push(...(await page.evaluate(() => window.refused ?? [])).map((x) => `политика страниц: ${x}`));
  await page.close();
  return bad.map((x) => `${look.key}, ${phone ? 'телефон' : 'компьютер'}: ${x}`);
}

const only = process.argv.slice(2);
const queue = [...LOOKS.values()].filter((x) => !only.length || only.includes(x.key)).flatMap(({ name }) => [[name, false], [name, true]]);
const browser = await chromium.launch({ channel: process.env.E2E_CHANNEL || undefined, args: ['--no-proxy-server'] });
const bad = [], total = queue.length;
try {
  await Promise.all(Array.from({ length: 6 }, async () => { while (queue.length) bad.push(...await check(browser, ...queue.shift())); }));
} finally {
  await browser.close(); server.close();
  for (const d of [dir, pagesDir]) if (existsSync(d)) rmSync(d, { recursive: true });
}
console.log(`страницы отраслей: проходов ${total}, ошибок ${bad.length}`);
for (const line of bad.slice(0, 40)) console.log(`  ${line}`);
process.exit(bad.length || !total ? 1 : 0);
