import { html, raw } from '../html.mjs';

const step = 30, from = -120;
const marks = Array.from({ length: 9 }, (_, i) => {
  const a = ((from + i * step) * Math.PI) / 180;
  return `<path class="au-big${i > 5 ? ' au-red' : ''}" d="M0-176v22" transform="rotate(${from + i * step})"/>${i < 8 ? `<path class="au-small${i > 5 ? ' au-red' : ''}" d="M0-176v12" transform="rotate(${from + i * step + 15})"/>` : ''}<text x="${Math.round(128 * Math.sin(a))}" y="${Math.round(-128 * Math.cos(a)) + 11}"${i > 5 ? ' class="au-num"' : ''}>${i}</text>`;
}).join('');
const dial = raw(`<svg class="au-dial" viewBox="-210 -210 420 330" aria-hidden="true"><path class="au-rim" d="M-164 95A190 190 0 1 1 164 95"/>${marks}<text class="au-unit" y="62">заявки из поиска</text><path class="au-hand" d="M-5 26L-2-112h4L5 26z"/><circle r="20" class="au-hub"/></svg>`);
const LAMPS = [
  ['горит чек, можно ли ехать дальше', '#ffb020', '<path d="M8 10V7h7v3h4l3 4h3v10h-3l-3 3h-9l-3-3H4v4M4 14v10M4 18h3M11 4h7"/>'],
  ['скрипят тормоза на холодную', '#ff4d3d', '<circle cx="15" cy="15" r="8"/><path d="M5 6a13 13 0 0 0 0 18M25 6a13 13 0 0 1 0 18M15 11v5M15 19v0"/>'],
  ['не заводится с утра в мороз', '#ff4d3d', '<path d="M4 9h22v14H4zM8 9V6h4v3M18 9V6h4v3M8 16h5M18 16h5M20.5 13.5v5"/>'],
];

export default {
  key: 'auto', name: 'Авто и сервис', font: 'exo2-italic-800',
  icon: '<path d="M3 16.5v-4l2-1 2-5h9l3.5 5 1.5 1v4h-2M8.8 16.5h6.4M7.5 11.5h11"/><circle cx="7" cy="17" r="1.9"/><circle cx="17" cy="17" r="1.9"/>',
  tile: ['#1b1e22', '#fff', '#ff5a45'], line: 'Ремонт, поломки, марки, запчасти',
  button: 'Проверить сайт сервиса', hint: 'Адрес сайта автосервиса', site: 'ваш-сервис.ru',
  strip: ['Водитель ищет поломку, а не «комплексное обслуживание»', 'Проверка покажет, находит ли поиск на вашем сайте признаки поломок, марки и виды ремонта.'],
  final: ['Загоните сайт на диагностику', 'Введите адрес: первые результаты через 10 секунд, полный отчет после заявки. Подъемник не нужен.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih ih-dark"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure class="au-dash">${dial}<ul>${LAMPS.map(([q, c, d]) => html`<li style="--c:${c}">${raw(`<svg viewBox="0 0 30 30" aria-hidden="true">${d}</svg>`)}${q}</li>`)}</ul>
<figcaption>Каждая лампа это запрос водителя и страница вашего сервиса</figcaption></figure>
</div></section>`,
};
