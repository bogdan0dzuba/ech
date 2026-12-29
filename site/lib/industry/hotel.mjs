import { html, raw } from '../html.mjs';

const KEYS = [['11', 'номер для семьи'], ['12', 'с видом на море'], ['14', 'с завтраком'], ['21', 'на выходные'], ['22', 'рядом с вокзалом'], null];
const key = raw('<svg viewBox="0 0 60 150" aria-hidden="true"><path fill-rule="evenodd" d="M30 6a24 24 0 0 1 6 47v76h14v8H40v8h-16V53a24 24 0 0 1 6-47zm0 12a12 12 0 1 0 0 24 12 12 0 0 0 0-24z"/></svg>');

export default {
  key: 'hotel', name: 'Отели и туризм', font: 'cormorant-600',
  icon: '<circle cx="8" cy="8" r="4.5"/><path d="M11.2 11.2L20.5 20.5M16.5 16.5l2.5-2.5M19 19l2-2"/>',
  tile: ['#0e4a44', '#fff', '#e3b965'], line: 'Номера, направления, отдых с детьми',
  button: 'Проверить сайт отеля', hint: 'Адрес сайта отеля', site: 'ваш-отель.ru',
  strip: ['Гость находит вас на чужой площадке, а мог бы на вашем сайте', 'Проверка покажет, видит ли поиск ваши номера, поводы приехать и условия.'],
  final: ['Заселите сайт в поиск', 'Начните с проверки: введите адрес, часть отчета откроется сразу. Доступы не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih ih-dark"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure><ul class="ho-board">${KEYS.map((x) => (x ? html`<li>${key}<b>${x[0]}</b><span>${x[1]}</span></li>` : html`<li class="ho-none"><span>можно с собакой</span><em>гость ищет, а страницы нет</em></li>`))}</ul>
<figcaption>Каждый ключ это страница под запрос гостя</figcaption></figure>
</div></section>`,
};
