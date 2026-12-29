import { html, raw } from '../html.mjs';

// Дом в сумерках: светящиеся окна по порядку загораются при открытии страницы. [ряд, окно, что в нем]
const LIT = [[0, 1, 'lamp'], [0, 4, ''], [1, 2, 'cat'], [1, 5, 'lamp'], [2, 0, 'plant'], [2, 3, ''], [3, 1, 'plant'], [3, 3, ''], [4, 0, 'lamp'], [4, 3, 'plant'], [4, 5, 'cat'], [5, 2, 'lamp']];
const THING = {
  lamp: '<path d="M27 0v13" stroke="#8a5a1c" stroke-width="2"/><path d="M17 23l5-10h10l5 10z" fill="#8a5a1c"/>',
  cat: '<path d="M14 60c0-12 4-17 10-17 4 0 6 2 7 5 5-1 9 3 9 12zM22 44l1-7 4 4 4-4 1 8z" fill="#5a3a16"/>',
  plant: '<path d="M22 60v-9h12v9z" fill="#8a5a1c"/><path d="M28 51c-2-9-9-10-11-10 1 6 5 9 11 10zm0 0c0-10 5-14 10-15 0 8-4 13-10 15z" fill="#4c6b2f"/>',
};
const windows = Array.from({ length: 6 }, (_, r) => Array.from({ length: 6 }, (__, c) => {
  const i = LIT.findIndex(([a, b]) => a === r && b === c);
  const lit = i >= 0 ? `<g class="es-lit" style="animation-delay:${200 + i * 170}ms"><rect width="54" height="60"/>${THING[LIT[i][2]] ?? ''}</g>` : '';
  return `<g transform="translate(${34 + c * 76} ${44 + r * 84})"><rect class="es-off" width="54" height="60"/>${lit}<path class="es-frame" d="M27 0v60M0 0h54v60H0z"/></g>`;
}).join('')).join('');
const house = raw(`<svg class="es-house" viewBox="0 0 502 590" aria-hidden="true"><path class="es-wall" d="M6 18h490v572H6z"/><path class="es-top" d="M0 6h502v14H0z"/>${windows}<path class="es-door" d="M222 548h58v42h-58z"/></svg>`);

export default {
  key: 'estate', name: 'Недвижимость',
  icon: '<path d="M5 21V4.5h9V21M14 9.5h5V21M3 21h18M8 8h3M8 12h3M8 16h3M16.5 13.5v0M16.5 17v0"/>',
  tile: ['#26365f', '#fff', '#ffcb52'], line: 'Новостройки, вторичка, аренда',
  button: 'Проверить сайт недвижимости', hint: 'Адрес сайта агентства', site: 'ваши-квартиры.ru',
  strip: ['Объявления живут на площадках, а клиент должен быть вашим', 'Проверка покажет, видит ли поиск ваши объекты и районы или только форму подбора.'],
  final: ['Проверьте, горит ли свет на вашем сайте', 'Введите адрес: часть отчета откроется сразу, доступы и регистрация не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih ih-dark"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure>${house}<p class="es-q es-q1">двушка рядом с метро<br>с большой кухней</p><p class="es-q es-q2">как проверить квартиру<br>перед покупкой</p><p class="es-q es-q3">сколько занимает сделка<br>с ипотекой</p></figure>
</div><p class="es-cap wrap">Каждое окно это страница: объект, район или вопрос о сделке</p></section>`,
};
