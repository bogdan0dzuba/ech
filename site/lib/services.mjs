// «Услуги»: меню в шапке, блок на главной и ссылки между услугой и статьями блога (docs/SITE-REPO-ISOLATION.md, 3а).
// Страница услуги это текстовая страница site/pages/<slug>.md с полем `service`: название из SERVICES. Нет ни одной страницы,
// нет и меню с блоком. Поле `posts` называет статьи блога по теме: услуга ссылается на них, а они на услугу.
import { html } from './html.mjs';
import { checkCta } from './industries.mjs';

// Название и строка для меню и главной. Порядок списка это порядок на сайте. Одна услуга, одна страница.
export const SERVICES = [
  ['SEO под ключ', 'План, статьи, публикация и отчет без своего SEO-отдела.'],
  ['Продвижение в нейросетях', 'Чтобы Алиса, ГигаЧат и ChatGPT могли прочитать ваш сайт и сослаться на него.'],
  ['Статьи для сайта', 'Темы по запросам покупателей, факты только ваши, выход на вашем сайте.'],
  ['Аудит сайта', 'Что мешает страницам попасть в поиск и что исправить первым. Бесплатно.'],
  ['Продвижение B2B', 'Страницы для инженера, снабженца и директора: каждый ищет свое.'],
];
export const SERVICE_NAMES = SERVICES.map(([name]) => name);

const listed = (pages) => SERVICES.map(([name, text]) => ({ name, text, page: pages.find((p) => p.service === name) })).filter((x) => x.page);
const cards = (items) => html`<ul class="ind-list">${items.map((x) => html`<li><a href="${x.page.path}">${x.name}</a><span>${x.text}</span></li>`)}</ul>`;

export function servicesMenu(pages = []) {
  const items = listed(pages);
  if (!items.length) return '';
  return html`<details class="nav-dd" name="menu"><summary>Услуги</summary><div class="mega mega-svc"><ul class="svc-menu">${items.map((x) => html`<li><a href="${x.page.path}">${x.name}</a><span>${x.text}</span></li>`)}</ul></div></details>`;
}

// Блок главной перед ценами
export function servicesBlock(pages = []) {
  const items = listed(pages);
  if (!items.length) return '';
  return html`<section id="uslugi" class="sec sec-alt"><div class="wrap">
<header class="sec-head"><p class="eyebrow">Услуги</p><h2>С какой задачей вы пришли</h2><p class="muted">Выберите свою: внутри состав работ, что нужно от вас и что вы получите.</p></header>
<ul class="cards">${items.map((x) => html`<li class="card"><a class="card-t" href="${x.page.path}">${x.name}</a><p class="muted small">${x.text}</p></li>`)}</ul>
</div></section>`;
}

// Под текстом страницы услуги: проверка сайта, статьи по теме, другие услуги. Статьи, которой на сайте нет, в списке тоже нет.
export function serviceExtra(page, pages, posts) {
  const read = page.posts.map((slug) => posts.find((p) => p.slug === slug)).filter(Boolean);
  const other = listed(pages).filter((x) => x.page !== page);
  return html`${checkCta()}
${read.length ? html`<section class="sec"><div class="wrap narrow"><h2>Почитайте перед решением</h2><ul class="ind-list">${read.map((p) => html`<li><a href="/blog/${p.slug}/">${p.title}</a><span>${p.description}</span></li>`)}</ul></div></section>` : ''}
${other.length ? html`<section class="sec"><div class="wrap narrow"><h2>Другие услуги</h2>${cards(other)}</div></section>` : ''}`;
}

// Услуги, которые назвали эту статью своей: строка под статьей
export function servicesOfPost(slug, pages) {
  return listed(pages).filter((x) => x.page.posts.includes(slug));
}
