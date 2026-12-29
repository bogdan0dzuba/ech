// Снимки для инструкций клиенту (site/lib/connect-guide.mjs): настоящая страница /access-link с придуманным ответом сервера.
// Сети нет, доступов и клиентских данных тоже. Менялась страница клиента: переснять и посмотреть глазами.
//   cd app && python -c "from echo_api import access_page as p; print(p.page().body.decode())" > /tmp/access.html
//   NODE_PATH=$(npm root -g) node site/tools/connect-shots.cjs /tmp/access.html site/assets/podklyuchenie
// Снимки админки WordPress (wp-*.png) сняты отдельно на стенде scripts/wp-stand: загрузка плагина и окно «Разрешить».
const { chromium } = require('playwright');
const { readFileSync, mkdirSync } = require('node:fs');
const [file, out] = process.argv.slice(2);
const HOST = 'https://api.echo-ai.tech';

const idle = { status: 'pending', reason: null, tried: null, gap: null, gap_skipped: false, ask: false };
const base = (domain) => ({
  held: false, domain, name: domain, asker: { staff: true }, counter_offered: true, google_available: true, google_add: true, yandex_extend: false,
  yandex: idle, google: idle,
  telegram: { status: 'none', bot: 'echo_ai_bot', add_url: 'https://t.me/', expires_at: null, found_at: null },
  social: { offer: ['tg', 'vk', 'dzen'], chosen: null, vk: { status: 'none' }, dzen: null },
  site: null,
});
const site = (over) => ({ wordpress: null, code: null, dns: null, google: null, review: false, checking: false, stopped: false, ...over });
const code = {
  status: 'ready', counter: true, replace: false, steps: ['Откройте настройки сайта.'],
  text: '<!-- код счетчика -->',
};
const dns = {
  status: 'pending', host: 'blog.vash-sait.ru', name: 'blog.vash-sait.ru',
  records: [{ type: 'CNAME', name: 'blog.vash-sait.ru', short: 'blog', value: 'client.b.echo-ai.tech' }],
};
const wordpress = { status: 'pending', again: false, tag: false, upload_url: 'https://vash-sait.ru/wp-admin/plugin-install.php?tab=upload', settings_url: 'https://vash-sait.ru/wp-admin/' };
const github = { status: 'pending', reason: null, main: false, app_page: 'https://github.com/apps/', ready: false, merge: false, app: true };
const DOMAIN = 'vash-sait.ru';

// имя файла, ответ сервера, заголовок карточки, что обвести
const SHOTS = [
  ['yandex', base(DOMAIN), 'Яндекс', ['Подключить и добавить недостающее']],
  ['google', base(DOMAIN), 'Google', ['Подключить Google']],
  ['social', base(DOMAIN), 'Какие соцсети у вас есть?', ['Продолжить']],
  ['telegram', { ...base(DOMAIN), social: { ...base(DOMAIN).social, chosen: ['tg'] } }, 'Telegram-канал', ['Подключить Telegram']],
  ['wordpress', { ...base(DOMAIN), site: site({ wordpress }) }, 'Сайт на WordPress', ['Скачать плагин', 'Открыть загрузку плагинов', 'Подключить сайт']],
  // движок не узнали: шаг свернут под вопросом, полный с условиями занял бы три экрана
  ['github', { ...base(DOMAIN), github }, 'Сайт на GitHub', ['Да, сайт лежит на GitHub']],
  ['code', { ...base(DOMAIN), site: site({ code }) }, 'Счетчик на сайте', ['Скопировать задание с кодом']],
  ['code-dns', { ...base(DOMAIN), site: site({ code, dns }) }, 'Счетчик на сайте', ['Скопировать все задание: код и запись домена']],
];

// красные рамки с номерами поверх нужных кнопок
function mark(card, names) {
  const single = names.length === 1;
  names.forEach((name, i) => {
    const el = [...card.querySelectorAll('button, a, summary')].find((x) => x.textContent === name);
    if (!el) throw new Error('нет кнопки: ' + name);
    const r = el.getBoundingClientRect(), frame = document.createElement('div');
    Object.assign(frame.style, { position: 'absolute', left: r.left + scrollX - 5 + 'px', top: r.top + scrollY - 5 + 'px', width: r.width + 10 + 'px',
      height: r.height + 10 + 'px', border: '3px solid #e5322d', borderRadius: '13px', zIndex: 9 });
    if (!single) {
      const n = document.createElement('div'); n.textContent = i + 1;
      Object.assign(n.style, { position: 'absolute', right: '-14px', top: '-14px', width: '28px', height: '28px', borderRadius: '50%', background: '#e5322d',
        color: '#fff', font: '700 16px/28px Arial', textAlign: 'center' });
      frame.append(n);
    }
    document.body.append(frame);
  });
}

(async () => {
  mkdirSync(out, { recursive: true });
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 480, height: 1000 }, deviceScaleFactor: 2 });
  for (const [name, state, title, buttons] of SHOTS) {
    await page.unroute('**/*').catch(() => {});
    await page.route('**/*', (route) => (route.request().url().endsWith('/status')
      ? route.fulfill({ json: state })
      : route.fulfill({ contentType: 'text/html; charset=utf-8', body: readFileSync(file, 'utf8') })));
    await page.goto('about:blank');
    await page.goto(HOST + '/access-link#' + 'x'.repeat(40));
    const card = page.locator('#cards .card').filter({ has: page.getByRole('heading', { name: title, exact: true }) });
    await card.waitFor();
    await card.evaluate(mark, buttons);
    const box = await card.boundingBox();
    await page.screenshot({ path: `${out}/${name}.png`, fullPage: true, clip: { x: box.x - 16, y: box.y - 12, width: box.width + 32, height: box.height + 24 } });
    console.log(name, Math.round(box.width), Math.round(box.height));
  }
  await browser.close();
})();
