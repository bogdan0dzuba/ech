// Сборка статического сайта: node build.mjs → site/dist. Зависимости: marked, resvg (картинки статей).
import { createHash } from 'node:crypto';
import { mkdirSync, rmSync, writeFileSync, cpSync, existsSync, readFileSync, readdirSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { SITE, requireForAudit } from './config.mjs';
import { html } from './lib/html.mjs';
import { layout, abs } from './lib/layout.mjs';
import { homePage, casePage, cabinetPage, contactsPage, privacyPage, consentPage, newsConsentPage, notFoundPage } from './lib/pages.mjs';
import { loadTextPages } from './lib/text-pages.mjs';
import { industriesPage } from './lib/industries.mjs';
import { landing } from './lib/industry/landing.mjs';
import { serviceExtra, servicesOfPost } from './lib/services.mjs';
import { loadPosts, blogIndexPage, postPage, readAlso } from './lib/blog.mjs';
import { connectGuidePages } from './lib/connect-guide.mjs';
import { loadUpdates, updatesPages } from './lib/updates.mjs';
import { METRIKA, policy, scriptHashes } from './lib/csp.mjs';
import { postCovers } from './lib/post-covers.mjs';
import { dzenFile } from './lib/dzen.mjs';

const root = dirname(fileURLToPath(import.meta.url));
const out = resolve(process.env.SITE_OUT || join(root, 'dist'));
const blogDir = resolve(process.env.BLOG_DIR || join(root, '..', 'content', 'echo-ai', 'blog'));
const updatesDir = resolve(process.env.UPDATES_DIR || join(root, '..', 'content', 'echo-ai', 'updates'));

// Текстовые страницы: свои или свежие из main (scripts/site-live/build.sh, быстрый путь docs/REVIEW-TIERS.md, раздел 1в)
const pagesDir = resolve(process.env.PAGES_DIR || join(root, 'pages'));

requireForAudit();
const posts = loadPosts(blogDir, { today: process.env.BUILD_DATE });
const covers = await postCovers(posts); // до страниц: адрес картинки попадает в их код
const updates = loadUpdates(updatesDir, { today: process.env.BUILD_DATE });
const updPages = updatesPages(updates);

const textPages = loadTextPages(pagesDir);
const industries = textPages.filter((p) => p.industry);
for (const p of industries) Object.assign(p, landing(p, industries));
const services = textPages.filter((p) => p.service);
for (const p of services) p.body = html`${p.body}${serviceExtra(p, services, posts)}`;
const industriesIndex = industriesPage(industries);

const also = readAlso(posts);
const pages = [homePage(posts, services), casePage(), blogIndexPage(posts), ...posts.map((p, i) => postPage(p, also[i], servicesOfPost(p.slug, services))), ...updPages, cabinetPage(), contactsPage(), ...connectGuidePages(), industriesIndex, ...textPages, privacyPage(), consentPage(), newsConsentPage(), notFoundPage()].filter(Boolean);

// Текстовая страница не занимает адрес страницы из кода и не ложится поверх файлов сайта
for (const t of textPages) {
  if (pages.filter((p) => p.path === t.path).length > 1 || [root + '/assets', root + '/static'].some((d) => existsSync(join(d, t.path)))) {
    throw new Error(`site/pages: адрес ${t.path} уже занят другой страницей сайта`);
  }
}
const footer = textPages.filter((p) => p.footer);

// Отпечаток стилей в адресе: после выката новая страница не встретится в браузере со старым файлом
const version = (file) => createHash('sha256').update(readFileSync(join(root, 'assets', file))).digest('hex').slice(0, 8);
for (const p of pages) p.styles = p.styles?.map((file) => `/${file}?v=${version(file)}`);

rmSync(out, { recursive: true, force: true });
mkdirSync(out, { recursive: true });
cpSync(join(root, 'assets'), out, { recursive: true });
cpSync(join(root, 'static'), out, { recursive: true });

for (const p of pages) {
  const file = p.path.endsWith('.html') ? join(out, p.path) : join(out, p.path, 'index.html');
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, layout(p, { footer, industries, services }));
}

for (const [path, png] of covers) writeFileSync(join(out, path), png); // каталог статьи уже создан

// sitemap.xml: только индексируемые страницы
const lastmod = { '/': [SITE.updated, ...services.map((p) => p.lastmod)].sort().pop(), '/kejs/lida/': '2026-12-24', '/blog/': posts.map((x) => x.updated).sort().pop() || SITE.updated };
const urls = pages.filter((p) => !p.noindex).map((p) => {
  const post = posts.find((x) => p.path === `/blog/${x.slug}/`);
  return `  <url><loc>${abs(p.path)}</loc><lastmod>${post ? post.updated : p.lastmod || lastmod[p.path] || SITE.updated}</lastmod></url>`;
});
writeFileSync(join(out, 'sitemap.xml'), `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${urls.join('\n')}\n</urlset>\n`);

// Лента полных статей для Дзена, без страниц услуг и отраслей; закрытый от поиска сайт ее не отдает
const dzen = SITE.indexable && dzenFile(posts.filter((p) => !p.offer));
if (dzen) writeFileSync(join(out, 'dzen.xml'), dzen);

writeFileSync(join(out, 'robots.txt'), `User-agent: *\nAllow: /\n\n# Роботам нейросетей читать публичные страницы можно.\nUser-agent: GPTBot\nAllow: /\nUser-agent: OAI-SearchBot\nAllow: /\nUser-agent: ChatGPT-User\nAllow: /\nUser-agent: PerplexityBot\nAllow: /\nUser-agent: YandexAdditional\nAllow: /\n${SITE.indexable ? `Sitemap: ${abs('/sitemap.xml')}\n` : '# Индексация закрыта (SITE_INDEX=0), карта сайта не указана\n'}`);

const postLines = posts.length ? posts.map((p) => `- [${p.title}](${abs(`/blog/${p.slug}/`)}): ${p.description}`).join('\n') : '- Первые статьи готовятся.';
writeFileSync(join(out, 'llms.txt'), `# Echo AI

> Сервис SEO и GEO для малого и среднего бизнеса: готовит и публикует экспертные статьи на сайте и в каналах клиента, затем измеряет результат в поиске и переходы из ответов нейросетей. Позиции, трафик и упоминания в нейросетях не обещаем. Статус на ${SITE.updated}: личный кабинет открыт.

Правила, которыми мы пользуемся: у каждого числа есть источник и дата; нет данных значит «нет данных», не ноль; визит робота нейросети не считается цитированием; эффект без контрольного сравнения не заявляется.

## Страницы
- [Главная](${abs('/')}): как устроена работа, что входит, бесплатный аудит сайта, частые вопросы
- [Кейс lida-ai.ru](${abs('/kejs/lida/')}): собственный сайт основателя, данные на ${SITE.caseDate}, источники и оговорки
- [Блог](${abs('/blog/')}): статьи о SEO и GEO
${updPages.filter((p) => !p.noindex).map((p) => `- [${p.title}](${abs(p.path)}): ${p.description}\n`).join('')}- [Контакты](${abs('/kontakty/')})
${industriesIndex ? `- [Отрасли](${abs(industriesIndex.path)}): ${industriesIndex.description}\n` : ''}${textPages.map((p) => `- [${p.short}](${abs(p.path)}): ${p.description}\n`).join('')}- [Политика конфиденциальности](${abs('/politika-konfidencialnosti/')})

## Статьи
${postLines}

## Служебное
- [Карта сайта](${abs('/sitemap.xml')})
`);

// Политика содержимого всех страниц каталога, вместе с готовыми из static/ (демо кабинета): заголовок отдает Caddy
const hashes = readdirSync(out, { recursive: true }).filter((f) => f.endsWith('.html'))
  .flatMap((f) => scriptHashes(readFileSync(join(out, f), 'utf8'), f));
const counter = SITE.metrikaId ? METRIKA : { script: [], connect: [], frame: [] };
writeFileSync(join(out, 'csp.txt'), policy({ ...counter, hashes, img: ['https:'], connect: [SITE.auditApi, ...counter.connect].filter(Boolean) }));

console.log(`Собрано страниц: ${pages.length} (статей: ${posts.length}, событий справочника на сайте: ${updates ? updates.records.length : 0} из ${updates ? updates.total : 0}), индексация ${SITE.indexable ? 'открыта' : 'закрыта (noindex)'}, каталог ${out}`);
