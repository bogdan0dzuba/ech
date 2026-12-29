import { html, raw } from '../html.mjs';

const clip = raw('<svg class="ps-hook" viewBox="0 0 60 70" aria-hidden="true"><path d="M30 68V44c0-6 12-8 12-20a12 12 0 0 0-24 0"/></svg>');
const DAYS = ['пн', 'вт', 'ср', 'чт', 'пт'];
const WORKS = [['Диагностика на месте', 1, 2], ['Остановка и разборка', 2, 3], ['Ремонт, замена узлов', 3, 5], ['Пуск и акт', 5, 6]];

export default {
  key: 'promserv', name: 'Промышленные услуги', font: 'oswald-600',
  icon: '<path d="M14.5 6.2a4.3 4.3 0 0 0-5.6 5.3L3.6 16.8a2 2 0 0 0 0 2.8l.8.8a2 2 0 0 0 2.8 0l5.3-5.3a4.3 4.3 0 0 0 5.3-5.6l-2.9 2.9-2.7-.7-.7-2.7z"/>',
  tile: ['#ff6b1a', '#1d1206', '#1d1206'], line: 'Ремонт, монтаж, сервис на объекте',
  button: 'Проверить сайт услуг', hint: 'Адрес сайта компании', site: 'ваш-сервис.ru',
  strip: ['Станок встал сегодня, подрядчика ищут сегодня', 'Проверка покажет, найдет ли главный механик на вашем сайте свою поломку, марку и ваш допуск.'],
  final: ['Проведите диагностику сайта', 'Введите адрес: часть отчета откроется сразу. Выезд, доступы и остановка сайта не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih ih-dark"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure><div class="ps-tag">${clip}<b>Не включать!</b><span>Работают люди</span></div>
<div class="ps-board"><p class="ps-ask">Главный механик ищет:<br>ремонт компрессора с выездом на завод</p>
<div class="ps-gantt"><p class="ps-days"><span></span>${DAYS.map((d) => html`<i>${d}</i>`)}</p>${WORKS.map(([name, from, to]) => html`<p><b>${name}</b><i class="ps-bar" style="grid-column:${from + 1}/${to + 1}"></i></p>`)}</div>
<ul><li>Что ремонтируете: марки и узлы</li><li>Допуски бригады и гарантия</li><li>Срок выезда и состав сметы</li></ul></div>
<figcaption>Пример страницы одной услуги, график условный</figcaption></figure>
</div></section>`,
};
