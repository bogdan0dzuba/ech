import { html, raw } from '../html.mjs';

// Кольцо с прядями из палитры колориста: пряди веером, при открытии расходятся
const TONES = ['#1d1413', '#3b241b', '#5d3a27', '#7d5033', '#9c3f22', '#7a2233', '#b98350', '#d3a56b', '#e6c792', '#f0e0bf', '#d49aa0'];
const fan = raw(`<svg class="be-fan" viewBox="0 0 560 420" aria-hidden="true"><defs><linearGradient id="be-g" x1="0" x2="1"><stop offset="0" stop-color="#000" stop-opacity=".28"/><stop offset=".35" stop-color="#fff" stop-opacity=".3"/><stop offset=".6" stop-color="#fff" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity=".22"/></linearGradient></defs>
${TONES.map((c, i) => { const p = 'M-15 40C-24 120-30 190-22 262c3 24 10 44 20 62 2-12 5-16 8-24 1 8 3 12 6 18 12-28 14-60 11-96-3-60-8-120-8-182z'; return `<g transform="translate(280 66) rotate(${70 - i * 14})"><g class="be-lock" style="animation-delay:${i * 60}ms"><path d="${p}" fill="${c}"/><path d="${p}" fill="url(#be-g)"/><path class="be-hair" d="M-8 44c-6 80-12 150-4 236M2 44c0 90-2 170 2 246M9 44c2 80 8 150 4 220"/><path class="be-cap" d="M-15 26h30v20h-30z"/><circle class="be-hole" cy="20" r="5"/></g></g>`; }).join('')}
<circle class="be-ring" cx="280" cy="66" r="26"/></svg>`);

export default {
  key: 'beauty', name: 'Салоны красоты', font: 'cormorant-600',
  icon: '<circle cx="6" cy="6.5" r="2.8"/><circle cx="6" cy="17.5" r="2.8"/><path d="M8.3 8.2L20.5 18M8.3 15.8L20.5 6"/>',
  tile: ['#f1dcd6', '#4a1a2a', '#8f2f4b'], line: 'Окрашивание, уход, мастера, запись',
  button: 'Проверить сайт салона', hint: 'Адрес сайта салона', site: 'ваш-салон.ru',
  strip: ['Мастера выбирают по работам и ответам', 'Проверка покажет, есть ли у каждой услуги своя страница или поиск видит один общий прайс.'],
  final: ['Запишите сайт на бесплатный осмотр', 'Введите адрес: часть отчета откроется сразу, доступы и регистрация не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure>${fan}<div class="be-card"><p class="be-ask">как выйти из черного в русый и не сжечь волосы</p><p class="be-who">Страница «Выход из черного»: этапы, время, уход, работы мастера</p><p class="be-slots"><i>12:00</i><i>14:30</i><i>17:00</i></p></div>
<figcaption>Пример страницы услуги, время записи условное</figcaption></figure>
</div></section>`,
};
