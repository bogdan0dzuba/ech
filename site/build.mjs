// Сборка статического сайта: node build.mjs → site/dist. Зависимости: marked.
import { mkdirSync, rmSync, writeFileSync, cpSync, existsSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { SITE, requireForIndexing, requireForAudit } from './config.mjs';
import { layout, abs } from './lib/layout.mjs';
import { homePage, casePage, cabinetPage, contactsPage, privacyPage, consentPage, notFoundPage } from './lib/pages.mjs';
import { OFFER_PATH, offerPage } from './lib/offer.mjs';
import { loadPosts, blogIndexPage, postPage } from './lib/blog.mjs';
import { loadUpdates, updatesPages } from './lib/updates.mjs';

const root = dirname(fileURLToPath(import.meta.url));
const out = resolve(process.env.SITE_OUT || join(root, 'dist'));
const blogDir = resolve(process.env.BLOG_DIR || join(root, '..', 'content', 'echo-ai', 'blog'));
const updatesDir = resolve(process.env.UPDATES_DIR || join(root, '..', 'content', 'echo-ai', 'updates'));

requireForIndexing();
requireForAudit();
const posts = loadPosts(blogDir, { today: process.env.BUILD_DATE });
const updates = loadUpdates(updatesDir, { today: process.env.BUILD_DATE });
const updPages = updatesPages(updates);

const pages = [homePage(posts), casePage(), blogIndexPage(posts), ...posts.map(postPage), ...updPages, cabinetPage(), contactsPage(), offerPage(), privacyPage(), consentPage(), notFoundPage()].filter(Boolean);

rmSync(out, { recursive: true, force: true });
mkdirSync(out, { recursive: true });
cpSync(join(root, 'assets'), out, { recursive: true });
cpSync(join(root, 'static'), out, { recursive: true });

for (const p of pages) {
  const file = p.path.endsWith('.html') ? join(out, p.path) : join(out, p.path, 'index.html');
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, layout(p));
}

// sitemap.xml: только индексируемые страницы
const lastmod = { '/': SITE.updated, '/kejs/lida/': '2026-12-04', '/blog/': posts.map((x) => x.updated).sort().pop() || SITE.updated };
const urls = pages.filter((p) => !p.noindex).map((p) => {
  const post = posts.find((x) => p.path === `/blog/${x.slug}/`);
  return `  <url><loc>${abs(p.path)}</loc><lastmod>${post ? post.updated : p.lastmod || lastmod[p.path] || SITE.updated}</lastmod></url>`;
});
writeFileSync(join(out, 'sitemap.xml'), `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${urls.join('\n')}\n</urlset>\n`);

writeFileSync(join(out, 'robots.txt'), `User-agent: *\nAllow: /\n\n# Роботам нейросетей читать публичные страницы можно.\nUser-agent: GPTBot\nAllow: /\nUser-agent: OAI-SearchBot\nAllow: /\nUser-agent: ChatGPT-User\nAllow: /\nUser-agent: PerplexityBot\nAllow: /\nUser-agent: YandexAdditional\nAllow: /\n${SITE.indexable ? `Sitemap: ${abs('/sitemap.xml')}\n` : '# Sitemap подключается при открытии индексации (SITE_INDEX=1)\n'}`);

const postLines = posts.length ? posts.map((p) => `- [${p.title}](${abs(`/blog/${p.slug}/`)}): ${p.description}`).join('\n') : '- Первые статьи готовятся.';
writeFileSync(join(out, 'llms.txt'), `# Echo AI

> Сервис SEO и GEO для малого и среднего бизнеса: готовит и публикует экспертные статьи на сайте и в каналах клиента, затем измеряет результат в поиске и в ответах нейросетей. Позиции, трафик и упоминания в нейросетях не обещаем. Статус на ${SITE.updated}: сервис запускается, личный кабинет открыт, платящих клиентов нет.

Правила, которыми мы пользуемся: у каждого числа есть источник и дата; нет данных значит «нет данных», не ноль; визит робота нейросети не считается цитированием; эффект без контрольного сравнения не заявляется.

## Страницы
- [Главная](${abs('/')}): как устроена работа, что входит, бесплатный аудит сайта, частые вопросы
- [Кейс lida-ai.ru](${abs('/kejs/lida/')}): собственный сайт основателя, данные на ${SITE.caseDate}, источники и оговорки
- [Блог](${abs('/blog/')}): статьи о SEO и GEO
${updPages.filter((p) => !p.noindex).map((p) => `- [${p.title}](${abs(p.path)}): ${p.description}\n`).join('')}- [Контакты](${abs('/kontakty/')})
- [Публичная оферта](${abs(OFFER_PATH)}): условия услуг, срок подключения, оплата, отчеты
- [Политика конфиденциальности](${abs('/politika-konfidencialnosti/')})

## Статьи
${postLines}

## Служебное
- [Карта сайта](${abs('/sitemap.xml')})
`);

console.log(`Собрано страниц: ${pages.length} (статей: ${posts.length}, событий справочника на сайте: ${updates ? updates.records.length : 0} из ${updates ? updates.total : 0}), индексация ${SITE.indexable ? 'открыта' : 'закрыта (noindex)'}, каталог ${out}`);
