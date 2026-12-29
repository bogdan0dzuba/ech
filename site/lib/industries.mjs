// Раздел «Отрасли»: меню в шапке, страница раздела /otrasli/ и блоки на страницах отраслей (docs/SITE-REPO-ISOLATION.md, 3а).
// Страница отрасли это текстовая страница site/pages/<slug>.md с полем `industry`: название пункта из INDUSTRIES. Есть страница,
// пункт меню становится ссылкой; нет, остается словом. Одна отрасль, одна страница: копии с замененным словом поиск не берет.
import { SITE } from '../config.mjs';
import { html } from './html.mjs';

export const INDUSTRIES = [
  ['Производство и B2B', ['Оборудование', 'Промышленные услуги', 'Оптовые поставки', 'Логистика']],
  ['Дом и стройка', ['Ремонт и строительство', 'Мебель и кухни на заказ', 'Окна и двери', 'Инженерные системы']],
  ['Услуги', ['Юристы и бухгалтерия', 'Медицина и клиники', 'Обучение', 'IT и разработка']],
  ['Торговля и город', ['Интернет-магазины', 'Авто и сервис', 'Салоны красоты', 'Рестораны и кафе']],
];
export const INDUSTRY_NAMES = INDUSTRIES.flatMap(([, items]) => items);
export const INDUSTRIES_PATH = '/otrasli/';

const byName = (pages) => new Map(pages.map((p) => [p.industry, p]));

export function industriesMenu(pages = []) {
  const found = byName(pages);
  const item = (x) => (found.has(x) ? html`<li><a href="${found.get(x).path}">${x}</a></li>` : html`<li>${x}</li>`);
  const cols = INDUSTRIES.map(([h, items]) => html`<div class="mega-col"><p class="mega-h">${h}</p><ul>${items.map(item)}</ul></div>`);
  const foot = pages.length
    ? html`<a href="${INDUSTRIES_PATH}">Все отрасли</a>. Страницы остальных отраслей готовим.`
    : 'Страницы по отраслям готовим.';
  return html`<details class="nav-dd" name="menu"><summary>Отрасли</summary><div class="mega"><div class="mega-grid">${cols}</div>
<div class="mega-card"><p class="mega-k">Бесплатный аудит</p><p>Покажем, что мешает вашему сайту попасть в ответы поиска и нейросетей.</p><a class="btn btn-accent btn-small" href="/#audit">Получить аудит</a></div>
<p class="mega-foot">${foot} Медицина, право и финансы только с проверкой специалистом с вашей стороны.</p></div></details>`;
}

const link = (p) => html`<li><a href="${p.path}">${p.industry}</a><span>${p.description}</span></li>`;

// Кнопка проверки сайта под текстом страницы отрасли и услуги
export function checkCta() {
  return html`<section class="sec sec-alt"><div class="wrap narrow ind-cta">
<h2>Начните с бесплатной проверки сайта</h2>
<p class="lead">Укажите адрес: покажем, что мешает страницам попасть в поиск и ответы нейросетей. Доступы к сайту не нужны.</p>
<p><a class="btn btn-accent btn-lg" href="/#audit">Проверить сайт бесплатно</a></p>
</div></section>`;
}

// Блоки под текстом страницы отрасли: проверка сайта и ссылки на соседние отрасли (без них страницы ни с чем не связаны)
export function industryExtra(page, pages) {
  const other = pages.filter((p) => p !== page);
  return html`${checkCta()}
${other.length ? html`<section class="sec"><div class="wrap narrow"><h2>Другие отрасли</h2><ul class="ind-list">${other.map(link)}</ul></div></section>` : ''}`;
}

export function industriesPage(pages) {
  if (!pages.length) return null;
  const found = byName(pages);
  const groups = INDUSTRIES.map(([h, items]) => [h, items.filter((x) => found.has(x))]).filter(([, items]) => items.length);
  const body = html`
<article class="wrap prose">
<nav class="crumbs" aria-label="Хлебные крошки"><a href="/">Главная</a> / Отрасли</nav>
<h1>Продвижение сайта по отраслям</h1>
<p class="lead">Покупатели клиники, строительной компании и магазина ищут по-разному, и страницы им нужны разные. Выберите свою отрасль: внутри порядок работ, перечень страниц и то, что понадобится от вас.</p>
${groups.map(([h, items]) => html`<h2>${h}</h2><ul class="ind-list">${items.map((x) => link(found.get(x)))}</ul>`)}
<p>Вашей отрасли нет в списке? Порядок тот же: <a href="/#audit">бесплатная проверка сайта</a>, затем темы по запросам ваших покупателей.</p>
</article>`;
  return {
    path: INDUSTRIES_PATH,
    title: `Продвижение сайта по отраслям: что нужно бизнесу | ${SITE.name}`,
    description: 'Продвижение сайта для разных отраслей: какие страницы нужны, как ищут покупатели, что подготовить компании и с чего начать. Бесплатная проверка сайта.',
    body, nav: '', lastmod: pages.map((p) => p.lastmod).sort().pop(),
    breadcrumbs: [{ name: 'Главная', path: '/' }, { name: 'Отрасли', path: INDUSTRIES_PATH }],
  };
}
