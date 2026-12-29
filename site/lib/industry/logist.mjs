import { html, raw } from '../html.mjs';

const wheel = (x) => `<g transform="translate(${x} 176)"><g class="lg-wheel"><circle r="21" fill="#1d2125"/><circle r="10" fill="#aeb6bd"/><path d="M0-10V10M-10 0H10" stroke="#5c656d" stroke-width="3"/></g></g>`;
const truck = raw(`<svg class="lg-truck" viewBox="0 0 640 200" aria-hidden="true">
<rect x="4" y="14" width="452" height="142" rx="5" fill="#fff"/><path d="M4 148h452M4 24h452" stroke="#d5dde3" stroke-width="3"/><path d="M4 24h7v124H4z" fill="#e2453a"/>
<rect x="4" y="156" width="452" height="9" fill="#59626a"/>
<path d="M470 52h62c10 0 17 4 22 12l26 40c4 6 14 8 24 12 9 4 14 10 14 20v29H470z" fill="#e2453a"/><path d="M506 66h26c6 0 10 2 13 7l18 29h-57z" fill="#cfe8f5"/>
<rect x="462" y="40" width="8" height="125" fill="#59626a"/><rect x="606" y="142" width="14" height="10" rx="3" fill="#ffd66b"/>
<text x="230" y="72" text-anchor="middle">Кто возит заморозку</text><text x="230" y="112" text-anchor="middle">из Краснодара в Екатеринбург?</text>
${[64, 116, 168, 508, 586].map(wheel).join('')}</svg>`);
const arrow = (deg) => raw(`<svg viewBox="0 0 40 40" aria-hidden="true" style="transform:rotate(${deg}deg)"><path d="M20 36V9M8 20L20 7l12 13"/></svg>`);

export default {
  key: 'logist', name: 'Логистика', font: 'oswald-600',
  icon: '<path d="M2.5 6h11v10h-11zM13.5 9.5h4l3.5 3.6V16h-7.5"/><circle cx="7" cy="17.5" r="1.9"/><circle cx="17" cy="17.5" r="1.9"/>',
  tile: ['#0b6b3c', '#fff', '#fff'], line: 'Направления, кузова, виды груза',
  button: 'Проверить сайт перевозчика', hint: 'Адрес сайта компании', site: 'ваши-рейсы.ru',
  strip: ['Направление есть, а страницы под него нет?', 'Проверка покажет, что из ваших маршрутов видит поиск, а что спрятано в форме расчета.'],
  final: ['Отправьте сайт в рейс через проверку', 'Введите адрес: первые результаты через 10 секунд, полный отчет после заявки. Доступы не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure><ul class="lg-sign">
<li>${arrow(0)}<b>Краснодар · Екатеринбург</b><span>рефрижератор, вт и пт</span></li>
<li>${arrow(45)}<b>Казань · Самара</b><span>сборный груз, ежедневно</span></li>
<li>${arrow(90)}<b>Порт · Новосибирск</b><span>контейнер, по заявке</span></li></ul>
<div class="lg-posts" aria-hidden="true"></div></figure>
</div><div class="lg-road">${truck}</div><p class="lg-cap wrap">Каждое направление это страница сайта. Маршруты и дни условные</p></section>`,
};
