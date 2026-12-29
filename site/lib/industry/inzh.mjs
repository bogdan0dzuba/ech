import { html, raw } from '../html.mjs';

// Отопление дома: котел, две батареи, подача красным, обратка синим, стрелка манометра встает на место при открытии
const radiator = (x) => `<g transform="translate(${x} 132)">${Array.from({ length: 6 }, (_, i) => `<rect class="iz-sec" x="${i * 25}" y="0" width="21" height="142" rx="8"/>`).join('')}<path class="iz-rib" d="M4 18h138M4 124h138"/></g>`;
const ticks = Array.from({ length: 9 }, (_, i) => `<path d="M0-31v7" transform="rotate(${-120 + i * 30})"/>`).join('');
const scheme = raw(`<svg class="iz-plan" viewBox="0 0 640 470" role="img" aria-label="Схема отопления: котел, батареи, подача и обратка">
<path class="iz-hot" d="M92 240V62h470v70M262 62v70"/><path class="iz-cold" d="M380 274v126M574 274v126H150"/>
<path class="iz-flow" d="M92 240V62h470v70"/><path class="iz-flow iz-back" d="M574 274v126H150"/>
${radiator(246)}${radiator(440)}
<g class="iz-boiler"><rect x="30" y="236" width="124" height="196" rx="14"/><circle cx="92" cy="300" r="30"/><path d="M92 278c12 13 17 20 17 28a17 17 0 0 1-34 0c0-7 4-11 8-16 2 4 4 6 6 7 1-7 0-12 3-19z"/><path class="iz-ctl" d="M58 366h68M58 386h40"/></g>
<g transform="translate(172 62)"><circle class="iz-dial" r="42"/><g class="iz-tick">${ticks}</g><path class="iz-ok" d="M-15.5-26.8A31 31 0 0 1 26.8-15.5"/><path class="iz-hand" d="M0 7V-26"/><circle r="5" fill="#1d2a33"/></g></svg>`);

export default {
  key: 'inzh', name: 'Инженерные системы', font: 'sofia-cond-700',
  icon: '<path d="M5 6v12M9 6v12M13 6v12M17 6v12M3 8.5h16M3 15.5h16M19 8.5h2.5M19 15.5h2.5"/>',
  tile: ['#fbe3d6', '#3a1c10', '#cf3f22'], line: 'Отопление, вода, вентиляция, расчеты',
  button: 'Проверить сайт монтажников', hint: 'Адрес сайта компании', site: 'ваши-системы.ru',
  strip: ['Сначала считают, потом зовут монтажника', 'Проверка покажет, находит ли поиск ваши расчеты, подбор и виды работ или только прайс на оборудование.'],
  final: ['Проверьте давление в системе продаж', 'Введите адрес сайта: часть отчета откроется сразу, доступы и регистрация не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure>${scheme}<p class="iz-q iz-q1">сколько секций на комнату 20 метров</p><p class="iz-q iz-q2">почему батарея снизу холодная</p><p class="iz-q iz-q3">какой котел нужен на дом 150 метров</p>
<figcaption>Каждый узел схемы это вопрос заказчика и страница вашего сайта</figcaption></figure>
</div></section>`,
};
