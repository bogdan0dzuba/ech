import { html, raw } from '../html.mjs';

const brick = [0, 1, 2, 3, 4, 5].map((r) => `M150 ${222 + r * 20}H176M476 ${222 + r * 20}H502${r % 2 ? `M163 ${222 + r * 20}v20M489 ${222 + r * 20}v20` : ''}`).join('');
const house = raw(`<svg class="bu-house" viewBox="0 0 652 470" role="img" aria-label="Дом в разрезе: кровля, стены, пол, фундамент">
<path class="bu-ground" d="M20 372h130v64h352v-64h900v98H20z"/><path class="bu-grass" d="M20 372h130M502 372h900"/>
<path class="bu-roof" d="M104 214L326 66l222 148h-34L326 90 138 214z"/><path class="bu-wool" d="M150 214L326 97l176 117h-24L326 114 174 214z"/>
<path class="bu-wall" d="M150 214h26v140h-26zM476 214h26v140h-26z"/><path class="bu-line" d="${brick}"/>
<path class="bu-slab" d="M150 354h352v18H150z"/><path class="bu-screed" d="M176 344h300v10H176z"/><path class="bu-floor" d="M176 337h300v7H176z"/><path class="bu-found" d="M150 372h42v64h-42zM460 372h42v64h-42z"/>
<path class="bu-in" d="M176 214h300M326 214v123"/><path class="bu-win" d="M208 250h66v54h-66zM241 250v54M208 277h66M384 250h54v87h-54z"/>
<g class="bu-lead"><path d="M420 128h90"/><path d="M163 262H58"/><path d="M300 349v78h-40"/><path d="M481 408h84"/><circle cx="420" cy="128" r="5"/><circle cx="163" cy="262" r="5"/><circle cx="300" cy="349" r="5"/><circle cx="481" cy="408" r="5"/></g></svg>`);

export default {
  key: 'build', name: 'Ремонт и строительство',
  icon: '<path d="M3 11.5L12 4l9 7.5M5.5 9.5V20h13V9.5M9.5 20v-6h5v6"/>',
  tile: ['#b13f26', '#fff', '#ffd9b8'], line: 'Дома, ремонт, работы по видам',
  button: 'Проверить сайт строителей', hint: 'Адрес сайта компании', site: 'ваша-стройка.ru',
  strip: ['Заказчик выбирает бригаду до первого звонка', 'Проверка покажет, находит ли поиск страницы ваших работ или видит только главную и галерею.'],
  final: ['Замерьте сайт, как объект перед работами', 'Введите адрес: часть отчета откроется сразу, доступы и регистрация не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure class="bu-cut">${house}
<p class="bu-q bu-q1">какой уклон нужен мягкой кровле</p><p class="bu-q bu-q2">газобетон или кирпич для дома</p><p class="bu-q bu-q3">сколько сохнет стяжка</p><p class="bu-q bu-q4">какой фундамент на глине</p>
<figcaption>У каждого узла дома свой вопрос заказчика и своя страница</figcaption></figure>
</div><div class="bu-tape" aria-hidden="true">${Array.from({ length: 24 }, (_, i) => html`<i>${(i + 1) * 10}</i>`)}</div></section>`,
};
