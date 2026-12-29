import { html, raw } from '../html.mjs';

const MENU = [['бизнес-ланч рядом с офисом', 'Обеды'], ['где отметить день рождения', 'Банкеты'], ['кафе с детской комнатой', 'Детям'], ['ужин на веранде вдвоем', 'Веранда'], ['пицца с собой, забрать самому', 'С собой']];
const fork = raw('<svg class="fo-fork" viewBox="0 0 60 400" aria-hidden="true"><path d="M10 6v86c0 18 8 28 14 32l-4 250c0 18 20 18 20 0l-4-250c6-4 14-14 14-32V6h-6v80h-8V6h-6v80h-8V6h-6v80"/></svg>');
const knife = raw('<svg class="fo-knife" viewBox="0 0 50 400" aria-hidden="true"><path d="M14 210V8c20 10 30 60 28 120-1 34-6 60-10 82l4 164c0 18-22 18-22 0z"/></svg>');

export default {
  key: 'food', name: 'Рестораны и кафе', font: 'oswald-600',
  icon: '<path d="M6.5 3v6.5a2.3 2.3 0 0 0 4.6 0V3M8.8 3v18M17 21v-7h-2.5c0-6 1-10 2.5-11z"/>',
  tile: ['#c9301f', '#fff', '#ffe3b0'], line: 'Меню, поводы, веранда, банкеты',
  button: 'Проверить сайт ресторана', hint: 'Адрес сайта ресторана', site: 'ваш-ресторан.ru',
  strip: ['Меню картинкой поиск не прочтет', 'Проверка покажет, видны ли поиску ваши блюда, банкеты и бронь или только название и адрес.'],
  final: ['Проверка сайта за счет заведения', 'Введите адрес: часть отчета откроется сразу, доступы и регистрация не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure class="fo-table">${fork}<div class="fo-menu"><p class="fo-h">Меню запросов</p><p class="fo-sub">слева ищет гость, справа ваша страница</p>
<dl>${MENU.map(([q, p]) => html`<div><dt>${q}</dt><dd>${p}</dd></div>`)}</dl><p class="fo-chef">От шефа: у каждого повода своя страница</p></div>${knife}</figure>
</div></section>`,
};
