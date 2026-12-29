// Раздел «Отрасли»: меню в шапке, каталог /otrasli/ и ссылки между отраслями (docs/SITE-REPO-ISOLATION.md, 3а).
// Страница отрасли это файл site/pages/<slug>.md с полем `industry`: название пункта из INDUSTRIES. Есть страница, пункт меню
// становится ссылкой; нет, остается словом. Одна отрасль, одна страница: копии с замененным словом поиск не берет.
// Вид страницы (цвета, шрифт, первый экран) в lib/industry/<ключ>.mjs, сборка страницы в lib/industry/landing.mjs.
import { SITE } from '../config.mjs';
import { auditForm, leadDialog } from './audit-form.mjs';
import { html, raw } from './html.mjs';
import { LOOKS } from './industry/looks.mjs';

export const INDUSTRIES = [
  ['Производство и B2B', ['Производители', 'Оборудование', 'Промышленные услуги', 'Оптовые поставки', 'Логистика']],
  ['Дом и стройка', ['Ремонт и строительство', 'Недвижимость', 'Мебель и кухни на заказ', 'Окна и двери', 'Инженерные системы']],
  ['Услуги', ['Медицина и клиники', 'Стоматологии', 'Юристы и бухгалтерия', 'Обучение', 'IT и разработка']],
  ['Торговля и город', ['Интернет-магазины', 'Авто и сервис', 'Салоны красоты', 'Рестораны и кафе', 'Отели и туризм', 'Фитнес и спорт']],
];
export const INDUSTRY_NAMES = INDUSTRIES.flatMap(([, items]) => items);
export const INDUSTRIES_PATH = '/otrasli/';

const byName = (pages) => new Map(pages.map((p) => [p.industry, p]));

// audit: куда ведет кнопка проверки. На странице со своей формой к ней, на остальных к форме главной
export function industriesMenu(pages = [], audit = '/#audit') {
  const found = byName(pages);
  const item = (x) => (found.has(x) ? html`<li><a href="${found.get(x).path}">${x}</a></li>` : html`<li>${x}</li>`);
  const cols = INDUSTRIES.map(([h, items]) => html`<div class="mega-col"><p class="mega-h">${h}</p><ul>${items.map(item)}</ul></div>`);
  const foot = !pages.length ? 'Страницы по отраслям готовим.'
    : html`<a href="${INDUSTRIES_PATH}">Все отрасли</a>.${pages.length < INDUSTRY_NAMES.length ? ' Страницы остальных отраслей готовим.' : ''}`;
  return html`<details class="nav-dd" name="menu"><summary>Отрасли</summary><div class="mega"><div class="mega-grid">${cols}</div>
<div class="mega-card"><p class="mega-k">Бесплатный аудит</p><p>Покажем, что мешает вашему сайту попасть в ответы поиска и нейросетей.</p><a class="btn btn-accent btn-small" href="${audit}">Получить аудит</a></div>
<p class="mega-foot">${foot} Медицина, право и финансы только с проверкой специалистом с вашей стороны.</p></div></details>`;
}

// Кнопка проверки сайта под текстом страницы услуги
export function checkCta() {
  return html`<section class="sec sec-alt"><div class="wrap narrow ind-cta">
<h2>Начните с бесплатной проверки сайта</h2>
<p class="lead">Укажите адрес: покажем, что мешает страницам попасть в поиск и ответы нейросетей. Доступы к сайту не нужны.</p>
<p><a class="btn btn-accent btn-lg" href="/#audit">Проверить сайт бесплатно</a></p>
</div></section>`;
}

// Плитка отрасли в ее цветах: каталог и блок «Другие отрасли»
export function tile(p) {
  const { icon, tile: [bg, ink, mark], line } = LOOKS.get(p.industry);
  return html`<li><a class="i-tile" href="${p.path}" style="--t-bg:${bg};--t-ink:${ink};--t-mark:${mark}"><svg viewBox="0 0 24 24" aria-hidden="true">${raw(icon)}</svg><b>${p.industry}</b><span>${line}</span></a></li>`;
}

// Сначала отрасли той же группы, затем остальные по порядку меню
export function neighbours(page, pages, count = 6) {
  const found = byName(pages);
  const group = INDUSTRIES.find(([, items]) => items.includes(page.industry))[1];
  return [...group, ...INDUSTRY_NAMES.filter((x) => !group.includes(x))].map((x) => found.get(x)).filter((p) => p && p !== page).slice(0, count);
}

export function industriesPage(pages) {
  if (!pages.length) return null;
  const found = byName(pages);
  const groups = INDUSTRIES.map(([h, items]) => [h, items.filter((x) => found.has(x))]).filter(([, items]) => items.length);
  const form = (id) => auditForm(id, { button: 'Проверить сайт бесплатно' });
  const body = html`<div class="ind ind-hub">
<section class="ih"><div class="wrap">
<nav class="crumbs" aria-label="Хлебные крошки"><a href="/">Главная</a> / Отрасли</nav>
<h1>Продвижение сайта по отраслям</h1>
<div class="lead"><p>Пациент ищет подготовку к процедуре, снабженец ищет цену за паллету, а гость ищет столик на вечер. Откройте свою отрасль: внутри вопросы ваших покупателей, страницы, которые на них отвечают, и бесплатная проверка сайта.</p></div>
${form('audit')}
</div></section>
${groups.map(([h, items]) => html`<section class="is"><div class="wrap"><h2>${h}</h2><ul class="i-tiles">${items.map((x) => tile(found.get(x)))}</ul></div></section>`)}
<section class="sec cta-final i-final"><div class="wrap narrow center">
<h2>Вашей отрасли нет в списке?</h2>
<p class="lead">Порядок тот же: бесплатная проверка сайта, затем темы по запросам ваших покупателей.</p>
${form('audit-2')}
</div></section>
${leadDialog()}
</div>`;
  return {
    path: INDUSTRIES_PATH,
    title: `Продвижение сайта по отраслям: что нужно бизнесу | ${SITE.name}`,
    description: 'Продвижение сайта для разных отраслей: какие страницы нужны, как ищут покупатели, что подготовить компании и с чего начать. Бесплатная проверка сайта.',
    body, nav: '', audit: true, scripts: ['/site.js'], styles: ['industry/base.css'], lastmod: pages.map((p) => p.lastmod).sort().pop(),
    breadcrumbs: [{ name: 'Главная', path: '/' }, { name: 'Отрасли', path: INDUSTRIES_PATH }],
  };
}
