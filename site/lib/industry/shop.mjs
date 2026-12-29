import { html, raw } from '../html.mjs';

// Запрос покупателя распадается на отборы, из отборов складываются страницы
const shoe = (a, b, c) => raw(`<svg viewBox="0 0 200 120" aria-hidden="true"><path d="M22 34c12 8 28 8 38-4 10 16 30 30 58 34 26 4 54 6 60 26v8H20c-6-20-6-44 2-64z" fill="${a}"/><path d="M20 98h160c4 0 4 16-6 16H26c-8 0-10-16-6-16z" fill="${c}"/><path d="M22 34c12 8 28 8 38-4l12 16c-14 14-36 16-53 8z" fill="${b}"/><path d="M82 54l-12 14M96 61L84 76M111 65l-10 15" stroke="${c}" stroke-width="6" stroke-linecap="round"/></svg>`);
const CARDS = [['Раздел', 'Женские зимние кроссовки', shoe('#c4146b', '#8d0c4b', '#fff'), 'zhenskie/zimnie'], ['Подборка', 'Белые кроссовки на зиму', shoe('#f2f0ea', '#cfcabd', '#17130a'), 'zimnie/belye'], ['Товар', 'Модель с мехом, 38 размер', shoe('#17130a', '#4d4636', '#ffd21f'), 'model-m2']];

export default {
  key: 'shop', name: 'Интернет-магазины', font: 'unbounded-700',
  icon: '<path d="M4.5 8.5h15l-1.2 11.5H5.7zM8.5 8.5V7a3.5 3.5 0 0 1 7 0v1.5M9 12.5a3 3 0 0 0 6 0"/>',
  tile: ['#ffd21f', '#17130a', '#a80f59'], line: 'Разделы, фильтры, карточки, подборки',
  button: 'Проверить магазин', hint: 'Адрес интернет-магазина', site: 'ваш-магазин.ru',
  strip: ['Фильтр на сайте есть, а страницы у него нет', 'Проверка покажет, какие разделы и подборки видит поиск, а какие существуют только внутри фильтра.'],
  final: ['Положите сайт в корзину проверки', 'Введите адрес: часть отчета откроется сразу. Платить и регистрироваться не нужно.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure><p class="sh-find">кроссовки женские зимние белые 38</p>
<ul class="sh-tags"><li>женские</li><li>зимние</li><li>белые</li><li>38 размер</li></ul>
<ul class="sh-cards">${CARDS.map(([kind, name, pic, url]) => html`<li>${pic}<i>${kind}</i><b>${name}</b><small>/${url}/</small></li>`)}</ul>
<figcaption>Один запрос, три страницы магазина. Товары условные</figcaption></figure>
</div></section>`,
};
