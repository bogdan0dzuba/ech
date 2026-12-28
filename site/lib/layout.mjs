import { SITE } from '../config.mjs';
import { esc, html, raw } from './html.mjs';

const NAV = [
  { href: '/#platforma', label: 'Платформа' },
  { href: '/#dlya-kogo', label: 'Для кого' },
  { href: '/#ceny', label: 'Цены' },
  { href: '/kejs/lida/', label: 'Кейс' },
  { href: '/blog/', label: 'Блог' },
  { href: '/obnovleniya/', label: 'Обновления' },
];

// Меню «Отрасли» в шапке (как у AthenaHQ). Страниц отраслей пока нет: пункты без ссылок, это план разделов.
const INDUSTRIES = [
  ['Производство и B2B', ['Оборудование', 'Промышленные услуги', 'Оптовые поставки', 'Логистика']],
  ['Дом и стройка', ['Ремонт и строительство', 'Мебель и кухни на заказ', 'Окна и двери', 'Инженерные системы']],
  ['Услуги', ['Юристы и бухгалтерия', 'Медицина и клиники', 'Обучение', 'Услуги для бизнеса']],
  ['Торговля и город', ['Интернет-магазины', 'Авто и сервис', 'Рестораны и салоны', 'Несколько филиалов']],
];

function industriesMenu() {
  const cols = INDUSTRIES.map(([h, items]) => html`<div class="mega-col"><p class="mega-h">${h}</p><ul>${items.map((x) => html`<li>${x}</li>`)}</ul></div>`);
  return html`<details class="nav-dd"><summary>Отрасли</summary><div class="mega"><div class="mega-grid">${cols}</div>
<div class="mega-card"><p class="mega-k">Бесплатный аудит</p><p>Покажем, что мешает вашему сайту попасть в ответы поиска и нейросетей.</p><a class="btn btn-accent btn-small" href="/#audit">Получить аудит</a></div>
<p class="mega-foot">Страницы по отраслям готовим. Медицина, право и финансы только с проверкой специалистом с вашей стороны.</p></div></details>`;
}

export function abs(path) {
  return SITE.url + path;
}

function metrikaId() {
  const id = SITE.metrikaId;
  if (!id) return '';
  // 5-10 цифр без ведущего нуля: так же ищет счетчик проба сайта (site_probe._COUNTER_PATTERNS); ведущий ноль в JS читается как восьмеричное число
  if (!/^[1-9]\d{4,9}$/.test(id)) throw new Error('METRIKA_ID должен быть числом из 5-10 цифр без ведущего нуля (или off, чтобы отключить счетчик)');
  return id;
}

// Единственное место подключения счетчика Яндекс.Метрики: скрипт в head, картинка для браузеров без скриптов в начале body.
// Вебвизор включен по решению владельца для основного сайта (docs/SEO-INTEGRATIONS.md, раздел 5); поля с контактами
// скрыты классом ym-hide-content, нажатия клавиш в них не пишутся (ym-disable-keys) и отключены в настройках самого счетчика.
function metrika() {
  const id = metrikaId();
  if (!id) return '';
  return `<script>if(!window.echoNoMetrika){(function(m,e,t,r,i,k,a){m[i]=m[i]||function(){(m[i].a=m[i].a||[]).push(arguments)};m[i].l=1*new Date();k=e.createElement(t),a=e.getElementsByTagName(t)[0],k.async=1,k.src=r,a.parentNode.insertBefore(k,a)})(window,document,"script","https://mc.yandex.ru/metrika/tag.js","ym");ym(${id},"init",{clickmap:true,trackLinks:true,accurateTrackBounce:true,webvisor:true})}</script>`;
}
// Уведомление о cookie и статистике: посетитель может отключить счетчик, выбор хранится в его браузере (решение 1567).
// Изменить выбор можно кнопкой «Cookie и статистика» в подвале любой страницы.
// Отказ читается до кода счетчика, поэтому при следующих открытиях страниц счетчик не загружается вовсе.
function metrikaChoice() {
  if (!metrikaId()) return '';
  return "<script>try{window.echoNoMetrika=localStorage.getItem('echo-metrika')==='off'}catch(e){}</script>\n";
}
function cookieNotice() {
  const id = metrikaId();
  if (!id) return '';
  return `<div class="ck" id="ck" role="region" aria-label="Cookie и статистика" data-nosnippet hidden><p>Сайт использует cookie и Яндекс Метрику, чтобы понимать, какие страницы читают. Подробнее в <a href="/politika-konfidencialnosti/">политике</a>.</p><div class="ck-act"><button class="btn btn-small" type="button" data-ck="on">Понятно</button><button class="btn btn-ghost btn-small" type="button" data-ck="off">Отключить статистику</button></div></div>
<script>(function(){var b=document.getElementById('ck'),o=document.getElementById('ck-open'),v=null;try{v=localStorage.getItem('echo-metrika')}catch(e){}o.hidden=false;o.addEventListener('click',function(){b.hidden=false;b.querySelector('button').focus()});b.hidden=!!v;b.addEventListener('click',function(e){var c=e.target.getAttribute('data-ck');if(!c)return;try{localStorage.setItem('echo-metrika',c)}catch(x){}if(c==='off'&&window.ym)ym(${id},'destruct');b.hidden=true})})()</script>
`;
}
function metrikaNoscript() {
  const id = metrikaId();
  if (!id) return '';
  return `<noscript><div><img src="https://mc.yandex.ru/watch/${id}" style="position:absolute;left:-9999px" alt=""></div></noscript>`;
}

export function organizationLd() {
  return {
    '@type': 'Organization',
    '@id': abs('/#org'),
    name: SITE.name,
    legalName: SITE.legal.name,
    url: abs('/'),
    logo: abs('/favicon.svg'),
    description: 'Сервис SEO и GEO для малого и среднего бизнеса: экспертные статьи, публикация, измерение результата в поиске и переходов из ответов нейросетей.',
    ...(SITE.contact.email ? { email: SITE.contact.email } : {}),
  };
}

export function websiteLd() {
  return { '@type': 'WebSite', '@id': abs('/#site'), url: abs('/'), name: SITE.name, inLanguage: 'ru', publisher: { '@id': abs('/#org') } };
}

export function breadcrumbLd(items) {
  return {
    '@type': 'BreadcrumbList',
    itemListElement: items.map((it, i) => ({ '@type': 'ListItem', position: i + 1, name: it.name, item: abs(it.path) })),
  };
}

// page: { path, title, description, body (Raw), ld: [] , ogType, noindex, breadcrumbs }
// footer: текстовые страницы (site/pages) со ссылкой в подвале
export function layout(page, { footer = [] } = {}) {
  const canonical = abs(page.path);
  const noindex = page.noindex || !SITE.indexable;
  const graph = [organizationLd(), websiteLd(), ...(page.ld || [])];
  if (page.breadcrumbs) graph.push(breadcrumbLd(page.breadcrumbs));
  const ld = JSON.stringify({ '@context': 'https://schema.org', '@graph': graph }).replace(/</g, '\\u003c');
  const navLinks = NAV.map((n) => html`<a href="${n.href}"${page.nav === n.href ? raw(' aria-current="page"') : ''}>${n.label}</a>`);
  return `<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${esc(page.title)}</title>
<meta name="description" content="${esc(page.description)}">
<link rel="canonical" href="${esc(canonical)}">
<meta name="robots" content="${noindex ? 'noindex, nofollow' : 'index, follow, max-image-preview:large'}">
<meta name="theme-color" content="#fbfbfc">
<link rel="icon" href="/favicon.ico" sizes="32x32">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="alternate" type="text/markdown" href="/llms.txt" title="llms.txt">
<meta property="og:type" content="${page.ogType || 'website'}">
<meta property="og:site_name" content="${esc(SITE.name)}">
<meta property="og:locale" content="ru_RU">
<meta property="og:title" content="${esc(page.ogTitle || page.title)}">
<meta property="og:description" content="${esc(page.description)}">
<meta property="og:url" content="${esc(canonical)}">
<meta property="og:image" content="${abs(page.image?.path || '/og.png?v=3')}">
<meta property="og:image:width" content="${page.image?.width || 1200}">
<meta property="og:image:height" content="${page.image?.height || 630}">
<meta name="twitter:card" content="summary_large_image">
<link rel="preload" href="/fonts/manrope-cyrillic-wght-normal.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="/styles.css">
<script type="application/ld+json">${ld}</script>
${page.scripts ? '<script>document.documentElement.classList.add(\'js\')</script>' : ''}
${(page.scripts || []).map((src) => `<script src="${esc(src)}" defer></script>`).join('\n')}
${metrikaChoice()}${metrika()}
</head>
<body>
${metrikaNoscript()}
<a class="skip" href="#main">К содержанию</a>
<header class="top"><div class="wrap"><div class="bar">
<a class="logo" href="/" aria-label="Echo AI, на главную"><svg width="26" height="26" viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="8" fill="#2146e0"/><g transform="translate(4.6 3.4) scale(1.05)" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round"><circle cx="5" cy="12" r="2.6" fill="#fff" stroke="none"/><path d="M10 6.5a8 8 0 0 1 0 11"/><path d="M15 3.5a12.5 12.5 0 0 1 0 17" opacity=".6"/></g></svg><span>Echo AI</span></a>
<nav class="nav" aria-label="Основное">${navLinks[0]}${industriesMenu()}${navLinks.slice(1).join('')}</nav>
<div class="bar-cta"><a class="link-quiet" href="/kabinet/">Войти</a><a class="btn btn-accent btn-small" href="/#audit">Бесплатный аудит</a></div>
</div></div></header>
<main id="main">
${page.body}
</main>
<footer class="foot"><div class="wrap foot-grid">
<div><a class="logo" href="/"><span>Echo AI</span></a><p class="muted small">Сервис SEO и GEO для малого и среднего бизнеса. Позиции и трафик не обещаем: обещаем процесс и измерение.</p></div>
<div><h2 class="foot-h">Разделы</h2><ul class="plain"><li><a href="/#kak-rabotaet">Как работает</a></li><li><a href="/#audit">Бесплатный аудит</a></li><li><a href="/kejs/lida/">Кейс lida-ai.ru</a></li><li><a href="/blog/">Блог</a></li><li><a href="/obnovleniya/">Обновления поиска</a></li><li><a href="/kabinet/">Личный кабинет</a></li><li><a href="/demo/">Демо кабинета</a></li></ul></div>
<div><h2 class="foot-h">Сайт</h2><ul class="plain"><li><a href="/kontakty/">Контакты</a></li>${footer.map((p) => html`<li><a href="${p.path}">${p.short}</a></li>`).join('')}<li><a href="/politika-konfidencialnosti/">Политика конфиденциальности</a></li>${metrikaId() ? raw('<li id="ck-open" hidden><button class="linklike" type="button">Cookie и статистика</button></li>') : ''}<li><a href="/llms.txt">llms.txt</a></li><li><a href="/sitemap.xml">Карта сайта</a></li></ul></div>
<p class="small muted foot-note">© 2026 Echo AI. Данные кейса на ${esc(SITE.caseDate)}.</p>
</div></footer>
${cookieNotice()}</body>
</html>
`;
}
