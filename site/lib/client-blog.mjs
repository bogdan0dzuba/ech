// Блог клиента на его поддомене (Issue #105): Echo AI раздает статические страницы для сайтов, куда нельзя писать по API
// (Тильда, Битрикс и другие). Вход: настройки клиента (JSON) и каталог его статей. Выход: файлы в <корень>/sites/<client_id>/.
// Правила: docs/ARCHITECTURE.md, раздел «Блог на поддомене». Секретов здесь нет.
import {
  readdirSync, readFileSync, writeFileSync, renameSync, mkdirSync, lstatSync, existsSync,
  rmSync, rmdirSync, readlinkSync, symlinkSync, unlinkSync,
} from 'node:fs';
import { randomBytes } from 'node:crypto';
import { join, dirname, resolve } from 'node:path';
import { esc, html, raw } from './html.mjs';
import { ARTICLE_BODY_ID, dateRu, sortPosts, validDate } from './blog.mjs';
import { METRIKA, policy, scriptHashes } from './csp.mjs';
import { DZEN_ITEMS, clientDzen, dzenFeed, dzenFile } from './dzen.mjs';
import { postCovers } from './post-covers.mjs';

const OWN_DOMAIN = 'echo-ai.tech';
const LABEL = /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/;

export function validateHost(host) {
  if (typeof host !== 'string' || host !== host.toLowerCase() || host.length > 253) throw new Error('host: нужно имя маленькими буквами, например blog.example.ru');
  const labels = host.split('.');
  if (labels.length < 3 || !labels.every((l) => LABEL.test(l))) {
    throw new Error('host: нужен поддомен вида blog.example.ru (не корень сайта клиента, не IP-адрес)');
  }
  if (/^\d+$/.test(labels[labels.length - 1])) throw new Error('host: IP-адрес не допускается');
  if (labels[0] === 'www') throw new Error('host: www это основной сайт клиента, нужен отдельный поддомен, например blog');
  if (host === OWN_DOMAIN || host.endsWith('.' + OWN_DOMAIN)) throw new Error(`host: домен ${OWN_DOMAIN} и его поддомены заняты самим Echo AI`);
  return host;
}

function originOf(u, field) {
  let url;
  try { url = new URL(u); } catch { throw new Error(`${field}: нужен адрес вида https://example.ru`); }
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) throw new Error(`${field}: нужен адрес http или https без логина и пароля`);
  return url.origin;
}

// Настройки клиента. Приходят из кабинета (позже из базы), здесь только проверка и значения по умолчанию.
export function parseClientConfig(cfg) {
  if (!cfg || typeof cfg !== 'object' || Array.isArray(cfg)) throw new Error('настройки клиента: ожидается объект JSON');
  const clientId = cfg.client_id;
  if (typeof clientId !== 'string' || !/^[a-z0-9][a-z0-9-]{0,62}$/.test(clientId)) throw new Error('client_id: латиница, цифры и дефисы, до 63 знаков');
  const name = typeof cfg.name === 'string' ? cfg.name.trim() : '';
  if (!name || name.length > 80 || /[\u0000-\u001f<>]/.test(name)) throw new Error('name: от 1 до 80 знаков, без управляющих знаков и угловых скобок');
  const host = validateHost(cfg.host);
  const out = { clientId, name, host, siteUrl: '', description: '', metrikaId: '', indexable: true, accent: '#2146e0', approved: null, indexnowKey: '', yandexVerification: '', googleVerification: '', zenVerification: '' };
  if (!cfg.site_url) throw new Error('site_url: нужен адрес сайта клиента, например https://example.ru');
  out.siteUrl = originOf(cfg.site_url, 'site_url');
  // Поддомен блога должен принадлежать домену сайта клиента: чужой домен, корень и домены вида example.msk.ru не проходят.
  const siteHost = new URL(out.siteUrl).hostname.replace(/^www\./, '');
  if (!host.endsWith('.' + siteHost)) throw new Error(`host: поддомен должен принадлежать сайту клиента (оканчиваться на .${siteHost})`);
  if (cfg.description != null) {
    if (typeof cfg.description !== 'string' || cfg.description.length > 160) throw new Error('description: строка до 160 знаков');
    out.description = cfg.description.trim();
  }
  if (cfg.metrika_id != null && cfg.metrika_id !== '') {
    const id = String(cfg.metrika_id);
    if (!/^\d{4,12}$/.test(id)) throw new Error('metrika_id: номер счетчика, только цифры');
    out.metrikaId = id;
  }
  // Коды подтверждения прав в Вебмастере и Search Console (Issue #499): публичные значения метатегов главной страницы.
  for (const [from, to, shape] of [['yandex_verification', 'yandexVerification', /^[A-Za-z0-9_-]{6,128}$/],
    ['google_verification', 'googleVerification', /^[A-Za-z0-9_=-]{16,100}$/],
    ['zen_verification', 'zenVerification', /^[A-Za-z0-9_=+/.:-]{6,200}$/]]) {
    if (cfg[from] == null || cfg[from] === '') continue;
    if (typeof cfg[from] !== 'string' || !shape.test(cfg[from])) throw new Error(`${from}: код подтверждения не того вида`);
    out[to] = cfg[from];
  }
  if (cfg.indexable != null) {
    if (typeof cfg.indexable !== 'boolean') throw new Error('indexable: true или false');
    out.indexable = cfg.indexable;
  }
  // Ключ IndexNow (Issue #39): по протоколу публичный, файл {ключ}.txt в корне блога. Пустая строка и нет поля: файла нет.
  if (cfg.indexnow_key != null && cfg.indexnow_key !== '') {
    if (typeof cfg.indexnow_key !== 'string' || !/^[A-Za-z0-9-]{8,128}$/.test(cfg.indexnow_key)) throw new Error('indexnow_key: от 8 до 128 знаков, латиница, цифры и дефис');
    out.indexnowKey = cfg.indexnow_key;
  }
  if (cfg.accent != null) {
    if (typeof cfg.accent !== 'string' || !/^#[0-9a-fA-F]{6}$/.test(cfg.accent)) throw new Error('accent: цвет вида #2146e0');
    out.accent = cfg.accent.toLowerCase();
  }
  if (cfg.approved != null) {
    if (typeof cfg.approved !== 'object' || Array.isArray(cfg.approved)) throw new Error('approved: объект «slug: sha256»');
    for (const [k, v] of Object.entries(cfg.approved)) {
      if (!/^[a-z0-9]+(-[a-z0-9]+)*$/.test(k) || !/^[0-9a-f]{64}$/.test(String(v))) throw new Error(`approved: неверная запись «${k}»`);
    }
    out.approved = cfg.approved;
  }
  // Без согласования клиента ничего не публикуем: нет поля approved = ошибка, а не «все статьи согласованы».
  if (!out.approved) throw new Error('approved: нужна карта «slug: sha256» согласованных статей (пустая {} = ничего не согласовано)');
  return out;
}

// Статьи клиента (Issue #620, A12-02, A10-03): тексты из базы сервера, выгрузка `echo-ctl blog-articles` (html статьи тот же,
// что клиент видел в карточке и что уходит в WordPress). Файлы репозитория содержимого генератор больше не читает: правка
// или удаление файла после выхода не снимает страницу, а разметку делает один разборщик (mdrender.py на сервере).
// Статья идет в блог, только если ее sha256 совпал с картой согласованных (approved из blog-export): выгрузки читаются
// двумя запросами, сменившаяся между ними статья пропускается. Неисправная запись не останавливает блог: она идет в broken.
const SLUG = /^[a-z0-9]+(-[a-z0-9]+)*$/;
const MAX_ITEMS = 2000;
const MAX_HTML = 2 * 1024 * 1024;

// Заголовок и описание: те же границы, что у импорта сервера (content.py, importer.py; Issue #1244). Длина в знаках, как
// считает Python (эмодзи это один знак, а не два), табуляция импортом принимается и здесь читается как пробел.
const headText = (value) => (typeof value === 'string' ? value.replace(/\t/g, ' ').trim() : null);
const badHeadText = (value) => value === null || [...value].length > 300 || /[\u0000-\u001f\u007f<>]/.test(value);

function postFromItem(it) {
  const problems = [];
  const title = headText(it.title);
  const description = headText(it.description);
  if (badHeadText(title) || !title) problems.push('title');
  if (badHeadText(description)) problems.push('description');
  if (!validDate(it.date)) problems.push('date');
  if (typeof it.html !== 'string' || !it.html.trim() || it.html.length > MAX_HTML) problems.push('html');
  const segment = it.segment === undefined ? '' : headText(it.segment);
  if (badHeadText(segment)) problems.push('segment');
  // подпись клиента: абзац, собранный сервером (page_call.py), отдельно для страницы и для ленты Дзена
  const [call, feedCall] = [it.call, it.feed_call].map((c) => {
    if (typeof c === 'string' && c.length <= 2000 && /^<p>(?:[^<>]|<a href="https?:[^"<>]*">[^<>]*<\/a>)*<\/p>$/.test(c)) return c;
    if (c) console.warn(`::warning::${it.slug}: подпись не в нашем виде, статья выйдет без нее`); // статья важнее подписи
    return '';
  });
  if (problems.length) throw new Error(`неверные поля: ${problems.join(', ')}`);
  const text = it.html.replace(/<[^>]*>/g, ' ');
  return {
    slug: it.slug, title, description: description || title, date: it.date, updated: it.date,
    dateRu: dateRu(it.date), updatedRu: dateRu(it.date), content: call ? `${it.html}\n${call}` : it.html, feedCall, body: typeof it.markdown === 'string' && it.markdown.length <= MAX_HTML ? it.markdown : '', segment: segment.charAt(0).toUpperCase() + segment.slice(1), service: it.service === true,
    words: text.split(/\s+/).filter(Boolean).length,
  };
}

export function loadClientPosts(data, cfg) {
  if (!data || typeof data !== 'object' || Array.isArray(data) || data.schema !== 1 || data.state !== 'ready') {
    throw new Error('статьи: ожидается выгрузка blog-articles (schema 1, state ready)');
  }
  if (data.client_id !== cfg.clientId) throw new Error('статьи: выгрузка другого клиента');
  if (!Array.isArray(data.items) || data.items.length > MAX_ITEMS) throw new Error(`статьи: items должен быть списком до ${MAX_ITEMS}`);
  const posts = [];
  const skipped = [];
  const broken = [];
  const slugs = new Set();
  for (const it of data.items) {
    const slug = it && typeof it.slug === 'string' && SLUG.test(it.slug) && it.slug.length <= 150 ? it.slug : '';
    if (!slug || slugs.has(slug)) { broken.push({ slug: slug || '?', reason: slug ? 'slug повторяется' : 'неверный slug' }); continue; }
    slugs.add(slug);
    if (!Object.hasOwn(cfg.approved, slug) || cfg.approved[slug] !== it.sha256) {
      skipped.push({ slug, reason: 'не согласована или текст изменен между выгрузками' });
      continue;
    }
    try {
      posts.push(postFromItem(it));
    } catch (e) {
      broken.push({ slug, reason: e.message });
    }
  }
  // Статьи, которые сервер не выгрузил: html в базе не сходится с хешем при импорте (echo_api.blog.articles, skipped).
  // Их страницы при сборке пропали бы молча, а строка в базе осталась бы «вышла»: считаем неисправными (запуск краснеет).
  const lost = data.skipped === undefined ? 0 : data.skipped;
  if (!Number.isInteger(lost) || lost < 0 || lost > MAX_ITEMS) throw new Error('статьи: skipped должен быть целым от 0');
  for (let i = 0; i < lost; i++) broken.push({ slug: '?', reason: 'html статьи в базе не сходится с хешем, сервер ее не выгрузил' });
  return { posts: sortPosts(posts), skipped, broken };
}

// ---------- Страницы ----------

// Страницы под отрасли покупателей (docs/STRATEGY.md, раздел 5а): отдельный список вместо общей ленты статей.
const SEGMENTS = '/otrasli/';

const url = (cfg, path) => `https://${cfg.host}${path}`;

function metrika(cfg) {
  if (!cfg.metrikaId) return '';
  // Счетчик клиента из его настроек. Вебвизор (запись действий посетителей) не включаем.
  return `<script>(function(m,e,t,r,i,k,a){m[i]=m[i]||function(){(m[i].a=m[i].a||[]).push(arguments)};m[i].l=1*new Date();k=e.createElement(t),a=e.getElementsByTagName(t)[0],k.async=1,k.src=r,a.parentNode.insertBefore(k,a)})(window,document,"script","https://mc.yandex.ru/metrika/tag.js","ym");ym(${cfg.metrikaId},"init",{clickmap:true,trackLinks:true,accurateTrackBounce:true,webvisor:false});</script>`;
}

/**
 * Политика содержимого страниц (docs/PAGE-POLICY.md) в метатеге: у каждого блога свой счетчик, значит и свой отпечаток, а
 * заголовок Caddy у всех блогов общий. Браузер применяет метатег к тому, что ниже, поэтому он стоит сразу после charset.
 */
function pagePolicy(cfg) {
  const code = metrika(cfg);
  const text = policy({ hashes: scriptHashes(code), img: ['https:'], meta: true, ...(code ? METRIKA : {}) });
  return `<meta http-equiv="Content-Security-Policy" content="${esc(text)}">`;
}

// Поисковики ищут метатег только на главной.
function verification(cfg) {
  return [['yandex-verification', cfg.yandexVerification], ['google-site-verification', cfg.googleVerification], ['zen-verification', cfg.zenVerification]]
    .filter(([, code]) => code).map(([name, code]) => `\n<meta name="${name}" content="${esc(code)}">`).join('');
}

function layout(cfg, page) {
  const canonical = url(cfg, page.path);
  const noindex = page.noindex || !cfg.indexable;
  const publisher = { '@type': 'Organization', '@id': url(cfg, '/#org'), name: cfg.name, ...(cfg.siteUrl ? { url: cfg.siteUrl } : {}) };
  const graph = [publisher, ...(page.ld || [])];
  if (page.breadcrumbs) {
    graph.push({ '@type': 'BreadcrumbList', itemListElement: page.breadcrumbs.map((b, i) => ({ '@type': 'ListItem', position: i + 1, name: b.name, item: url(cfg, b.path) })) });
  }
  const ld = JSON.stringify({ '@context': 'https://schema.org', '@graph': graph }).replace(/</g, '\\u003c');
  const toSite = cfg.siteUrl ? html`<a class="to-site" href="${cfg.siteUrl}/">На сайт ${cfg.name}</a>` : '';
  return `<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
${pagePolicy(cfg)}
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${esc(page.title)}</title>
<meta name="description" content="${esc(page.description)}">
<link rel="canonical" href="${esc(canonical)}">
<meta name="robots" content="${noindex ? 'noindex, nofollow' : 'index, follow, max-image-preview:large'}">${page.path === '/' ? verification(cfg) : ''}
<meta property="og:type" content="${page.ogType || 'website'}">
<meta property="og:site_name" content="${esc(cfg.name)}">
<meta property="og:locale" content="ru_RU">
<meta property="og:title" content="${esc(page.title)}">
<meta property="og:description" content="${esc(page.description)}">
<meta property="og:url" content="${esc(canonical)}">
<link rel="icon" href="data:,">
<link rel="stylesheet" href="/styles.css">
<script type="application/ld+json">${ld}</script>
${metrika(cfg)}
</head>
<body>
<a class="skip" href="#main">К содержанию</a>
<header class="top"><div class="wrap bar"><a class="logo" href="/">${esc(cfg.name)}<span class="logo-s"> · блог</span></a>${page.segments ? html`<a class="to-site" href="${SEGMENTS}">Отрасли</a>` : ''}${toSite}</div></header>
<main id="main">
${page.body}
</main>
<footer class="foot"><div class="wrap"><p class="small">© ${esc(page.year)} ${esc(cfg.name)}${cfg.siteUrl ? html` · <a href="${cfg.siteUrl}/">сайт компании</a>` : ''}</p></div></footer>
</body>
</html>
`;
}

function indexPage(cfg, posts, year) {
  const title = `Блог ${cfg.name}: статьи`;
  const description = cfg.description || `Статьи компании ${cfg.name}.`;
  const list = posts.length
    ? html`<ul class="cards">${posts.map((p) => html`<li class="card"><a class="card-t" href="/${p.slug}/">${p.title}</a><p class="muted">${p.description}</p><p class="small faint"><time datetime="${p.date}">${p.dateRu}</time></p></li>`)}</ul>`
    : html`<p class="notice">Первые статьи скоро появятся.</p>`;
  return {
    path: '/', title, description, year, noindex: false,
    body: html`<section class="wrap prose"><h1>Блог ${cfg.name}</h1><p class="lead">${description}</p>${list}</section>`,
    ld: [{
      '@type': 'Blog', '@id': url(cfg, '/#blog'), url: url(cfg, '/'), name: `Блог ${cfg.name}`, inLanguage: 'ru', publisher: { '@id': url(cfg, '/#org') },
      blogPost: posts.map((p) => ({ '@type': 'BlogPosting', headline: p.title, url: url(cfg, `/${p.slug}/`), datePublished: p.date })),
    }],
  };
}

function segmentsPage(cfg, posts, year) {
  const description = `Кому и в чем помогает ${cfg.name}: отдельная страница для каждой отрасли.`;
  return {
    path: SEGMENTS, title: `Отрасли: ${cfg.name}`, description, year,
    breadcrumbs: [{ name: `Блог ${cfg.name}`, path: '/' }, { name: 'Отрасли', path: SEGMENTS }],
    body: html`<section class="wrap prose"><nav class="crumbs" aria-label="Хлебные крошки"><a href="/">Блог</a></nav>
<h1>Отрасли</h1><p class="lead">${description}</p>
<ul class="cards">${posts.map((p) => html`<li class="card"><p class="small faint">${p.segment}</p><a class="card-t" href="/${p.slug}/">${p.title}</a><p class="muted">${p.description}</p></li>`)}</ul></section>`,
  };
}

function postPage(cfg, p, year) {
  const link = url(cfg, `/${p.slug}/`);
  const bodyUrl = `${link}#${ARTICLE_BODY_ID}`; // граница текста статьи: blog.mjs, ARTICLE_BODY_ID
  return {
    path: `/${p.slug}/`, title: p.title, description: p.description, year, ogType: 'article',
    breadcrumbs: [{ name: `Блог ${cfg.name}`, path: '/' }, ...(p.segment ? [{ name: 'Отрасли', path: SEGMENTS }] : []), { name: p.title, path: `/${p.slug}/` }],
    body: html`<article class="wrap prose">
<nav class="crumbs" aria-label="Хлебные крошки"><a href="/">Блог</a>${p.segment ? html` / <a href="${SEGMENTS}">Отрасли</a>` : ''}</nav>
<h1>${p.title}</h1>
<p class="small muted"><time datetime="${p.date}">${p.dateRu}</time>${p.updated !== p.date ? html` · обновлено <time datetime="${p.updated}">${p.updatedRu}</time>` : ''} · ${cfg.name}</p>
<div id="${ARTICLE_BODY_ID}">${raw(p.content)}</div>
<hr>
<p class="small muted"><a href="/">Все статьи блога</a></p>
</article>`,
    ld: [{
      '@type': 'BlogPosting', '@id': bodyUrl, mainEntityOfPage: link, url: bodyUrl, headline: p.title, description: p.description,
      datePublished: p.date, dateModified: p.updated, inLanguage: 'ru', wordCount: p.words,
      author: { '@id': url(cfg, '/#org') }, publisher: { '@id': url(cfg, '/#org') }, isPartOf: { '@id': url(cfg, '/#blog') },
    }],
  };
}

function notFoundPage(cfg, year) {
  return {
    path: '/404.html', title: `Страница не найдена: блог ${cfg.name}`, description: 'Такой страницы нет. Вернитесь к списку статей блога.', year, noindex: true,
    body: html`<section class="wrap prose"><h1>Страницы нет</h1><p>Такой статьи нет или адрес изменился. <a href="/">Все статьи блога</a>.</p></section>`,
  };
}

function css(cfg, base) {
  return base.replace('__ACCENT__', cfg.accent);
}

// Лента /dzen.xml для канала клиента в Дзене (docs/research/dzen-rss.md): есть у каждого открытого для поиска блога, чтобы
// к заявке в Дзен она уже была. Страницы под отрасли и страницы услуг в нее не идут: это предложения, а не статьи.
const feedPosts = (cfg, posts) => (cfg.indexable ? posts.filter((p) => p.body && !p.segment && !p.service).slice(0, DZEN_ITEMS) : []);

/** Картинки статей ленты: путь в каталоге клиента -> байты. У статьи без картинки места в ленте пока нет. */
export async function clientCovers(cfg, posts, load) {
  const files = await postCovers(feedPosts(cfg, posts), load, (slug) => `/${slug}`);
  return new Map([...files].map(([path, png]) => [path.slice(1), png]));
}

// Набор файлов блога: путь внутри каталога клиента -> содержимое. Путь статьи = slug.
export function renderClientBlog(cfg, all, { today, cssBase, covers = new Map() }) {
  const year = today.slice(0, 4);
  const files = new Map();
  // Адрес раздела занят обычной статьей: раздела нет, страницы отраслей стоят в общей ленте.
  const taken = all.some((p) => `/${p.slug}/` === SEGMENTS);
  const posts = taken ? all.map((p) => ({ ...p, segment: '' })) : all;
  const byIndustry = posts.filter((p) => p.segment);
  const segments = byIndustry.length > 0;
  const plain = posts.filter((p) => !p.segment); // обычных статей еще нет: на главной блога стоят страницы отраслей
  // Порядок записи важен: сначала страницы статей и стили, список и sitemap последними (ссылки не ведут в пустоту).
  for (const p of posts) files.set(`${p.slug}/index.html`, layout(cfg, { ...postPage(cfg, p, year), segments }));
  if (segments) files.set('otrasli/index.html', layout(cfg, { ...segmentsPage(cfg, byIndustry, year), segments }));
  files.set('styles.css', css(cfg, cssBase));
  files.set('404.html', layout(cfg, { ...notFoundPage(cfg, year), segments }));
  files.set('index.html', layout(cfg, { ...indexPage(cfg, plain.length ? plain : posts, year), segments }));
  const lastIndex = posts.map((x) => x.updated).sort().pop();
  const urls = [`  <url><loc>${url(cfg, '/')}</loc>${lastIndex ? `<lastmod>${lastIndex}</lastmod>` : ''}</url>`,
    ...(segments ? [`  <url><loc>${url(cfg, SEGMENTS)}</loc><lastmod>${byIndustry.map((x) => x.updated).sort().pop()}</lastmod></url>`] : []),
    ...posts.map((p) => `  <url><loc>${url(cfg, `/${p.slug}/`)}</loc><lastmod>${p.updated}</lastmod></url>`)];
  files.set('sitemap.xml', `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${urls.join('\n')}\n</urlset>\n`);
  // Файл ключа IndexNow только у индексируемого блога: закрытому от индексации блогу поисковики не нужны.
  if (cfg.indexnowKey && cfg.indexable) files.set(`${cfg.indexnowKey}.txt`, cfg.indexnowKey);
  const inFeed = feedPosts(cfg, all).filter((p) => p.image || p.scene);
  const dzen = inFeed.length ? dzenFile(inFeed, dzenFeed, clientDzen(cfg)) : '';
  if (dzen) {
    for (const [path, png] of covers) files.set(path, png);
    files.set('dzen.xml', dzen);
  }
  files.set('robots.txt', `User-agent: *\nAllow: /\n${cfg.indexable ? `\nSitemap: ${url(cfg, '/sitemap.xml')}\n` : ''}`);
  return files;
}

// ---------- Запись на диск ----------

function assertPlainDir(p) {
  if (existsSync(p) && lstatSync(p).isSymbolicLink()) throw new Error(`${p}: символическая ссылка вместо каталога, остановились`);
}

function safeRel(rel) {
  if (!rel || rel.startsWith('/') || rel.split('/').some((x) => x === '..' || x === '' || x === '.')) throw new Error(`небезопасный путь «${rel}»`);
  return rel;
}

// Ни один уровень пути внутри каталога клиента не должен быть ссылкой: иначе запись или удаление уйдут за его пределы.
function assertNoLinksInside(siteDir, rel) {
  let cur = siteDir;
  for (const part of rel.split('/')) {
    cur = join(cur, part);
    if (existsSync(cur) && lstatSync(cur).isSymbolicLink()) throw new Error(`${cur}: символическая ссылка внутри каталога клиента, остановились`);
  }
}

// Атомарная запись: временный файл рядом, затем rename. Тот же текст не перезаписывается (повтор безопасен).
export function writeFileAtomic(path, content) {
  mkdirSync(dirname(path), { recursive: true, mode: 0o755 });
  if (existsSync(path) && !lstatSync(path).isSymbolicLink() && readFileSync(path).equals(Buffer.from(content))) return false;
  const tmp = join(dirname(path), `.tmp-${process.pid}-${randomBytes(6).toString('hex')}`);
  try {
    writeFileSync(tmp, content, { mode: 0o644 });
    renameSync(tmp, path);
  } catch (e) {
    rmSync(tmp, { force: true });
    throw e;
  }
  return true;
}

function replaceSymlink(link, target) {
  const tmp = `${link}.tmp-${process.pid}-${randomBytes(6).toString('hex')}`;
  try { symlinkSync(target, tmp); renameSync(tmp, link); } catch (e) { rmSync(tmp, { force: true }); throw e; }
}

// Публикует блог клиента в <root>/sites/<client_id>/, привязывает host через <root>/hosts/<host> -> ../sites/<client_id>.
// Чужой host не перехватывается; остальные клиенты не затрагиваются.
export function publishClientBlog(cfg, posts, { root, today, cssBase, covers }) {
  root = resolve(root);
  const sites = join(root, 'sites');
  const hosts = join(root, 'hosts');
  const state = join(root, 'state');
  for (const d of [root, sites, hosts, state]) assertPlainDir(d);
  const siteDir = join(sites, cfg.clientId);
  assertPlainDir(siteDir);
  const target = `../sites/${cfg.clientId}`;
  const link = join(hosts, cfg.host);

  // Проверка до записи: host не занят другим клиентом.
  if (existsSync(link) || (existsSync(hosts) && readdirSync(hosts).includes(cfg.host))) {
    const st = lstatSync(link);
    if (!st.isSymbolicLink() || readlinkSync(link) !== target) throw new Error(`host ${cfg.host} уже привязан к другому клиенту или занят, остановились`);
  }

  const files = renderClientBlog(cfg, posts, { today, cssBase, covers });
  const stateFile = join(state, `${cfg.clientId}.json`);
  let prev = [];
  if (existsSync(stateFile)) {
    try { prev = JSON.parse(readFileSync(stateFile, 'utf8')).files || []; } catch { prev = []; }
  }

  let written = 0;
  let unchanged = 0;
  mkdirSync(siteDir, { recursive: true, mode: 0o755 });
  for (const [rel, content] of files) {
    safeRel(rel);
    assertNoLinksInside(siteDir, rel);
    (writeFileAtomic(join(siteDir, rel), content) ? written++ : unchanged++);
  }
  mkdirSync(hosts, { recursive: true, mode: 0o755 });
  if (!existsSync(link)) replaceSymlink(link, target);
  // Прежние привязки этого клиента (если host сменили) убираем, чужие не трогаем.
  for (const name of readdirSync(hosts)) {
    if (name === cfg.host || name.includes('.tmp-')) continue;
    const p = join(hosts, name);
    if (lstatSync(p).isSymbolicLink() && readlinkSync(p) === target) unlinkSync(p);
  }
  // Файлы, которых больше нет в блоге (статья снята, сменился slug), удаляем по списку прошлой выгрузки.
  const keep = new Set(files.keys());
  let removed = 0;
  for (const rel of prev) {
    try { safeRel(rel); } catch { continue; }
    if (keep.has(rel)) continue;
    assertNoLinksInside(siteDir, rel);
    const p = join(siteDir, rel);
    if (existsSync(p)) { rmSync(p, { force: true }); removed++; }
    const dir = dirname(p);
    if (dir !== siteDir) { try { rmdirSync(dir); } catch { /* каталог не пуст */ } }
  }
  writeFileAtomic(stateFile, JSON.stringify({ client_id: cfg.clientId, host: cfg.host, files: [...files.keys()].sort(), generated: today }, null, 2) + '\n');
  return { written, unchanged, removed, siteDir, link };
}
