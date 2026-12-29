import { html, raw } from '../html.mjs';

// Зубная дуга сверху: зубы стоят по эллипсу через равный шаг, три места отмечены вопросами пациентов
const [CX, CY, RX, RY] = [260, 372, 178, 306];
const W = [50, 50, 44, 38, 38, 36, 44, 44, 36, 38, 38, 44, 50, 50]; // ширина зуба вдоль дуги, от коренных к передним и обратно
const at = (a) => [CX + RX * Math.cos(a), CY + RY * Math.sin(a)];
const curve = Array.from({ length: 721 }, (_, i) => Math.PI * (1 + i / 720)).map((a) => [a, ...at(a)]);
const length = curve.reduce((out, [, x, y], i) => [...out, i ? out[i - 1] + Math.hypot(x - curve[i - 1][1], y - curve[i - 1][2]) : 0], []);
const scale = length.at(-1) / W.reduce((a, b) => a + b, 0);
const spot = W.map((w, i) => {
  const mid = (W.slice(0, i).reduce((a, b) => a + b, 0) + w / 2) * scale;
  const [a, x, y] = curve[length.findIndex((l) => l >= mid)];
  return { x, y, w: w * scale - 5, turn: (Math.atan2(RY * Math.cos(a), -RX * Math.sin(a)) * 180) / Math.PI };
});
const n = (v) => Math.round(v * 10) / 10;
const teeth = spot.map(({ x, y, w, turn }, i) => {
  const back = i < 4 || i > 9, h = back ? 62 : i === 4 || i === 9 ? 50 : 40;
  const mark = i === 1 ? '<circle class="de-screw" r="15"/><path class="de-cross" d="M-8 0H8M0-8V8"/>' : back ? `<path class="de-groove" d="M${n(-w / 4)}-10q${n(w / 4)} 10 ${n(w / 2)} 0M${n(-w / 4)} 12q${n(w / 4)}-10 ${n(w / 2)} 0M0-6V8"/>` : '<rect class="de-brace" x="-7" y="-27" width="14" height="14" rx="3"/>';
  return `<g transform="translate(${n(x)} ${n(y)}) rotate(${n(turn)})"><rect class="de-tooth${i === 11 ? ' de-crown' : ''}" x="${n(-w / 2)}" y="${-h / 2}" width="${n(w)}" height="${h}" rx="${back ? 17 : 13}"/>${mark}</g>`;
}).join('');
const wire = spot.slice(4, 10).map(({ x, y, turn }, i) => { const r = (turn * Math.PI) / 180; return `${i ? 'L' : 'M'}${n(x + 20 * Math.sin(r))} ${n(y - 20 * Math.cos(r))}`; }).join('');
const arch = raw(`<svg class="de-arch" viewBox="0 0 520 420" role="img" aria-label="Зубная дуга: имплант, брекеты, коронка">
<path class="de-gum" d="M${CX - RX} 400V${CY}A${RX} ${RY} 0 0 1 ${CX + RX} ${CY}V400"/>${teeth}<path class="de-wire" d="${wire}"/></svg>`);

export default {
  key: 'dent', name: 'Стоматологии',
  icon: '<path d="M12 5.8C9.5 3.5 5 3.6 4.5 8c-.4 3.5 1.6 5 2 8 .3 2.3.7 4.5 2 4.5 1.7 0 1.3-5.5 3.5-5.5s1.8 5.5 3.5 5.5c1.3 0 1.7-2.2 2-4.5.4-3 2.4-4.5 2-8-.5-4.4-5-4.5-7.5-2.2z"/>',
  tile: ['#e2e7fb', '#1f2c5c', '#3b52b4'], line: 'Имплантация, брекеты, лечение, цены',
  button: 'Проверить сайт стоматологии', hint: 'Адрес сайта стоматологии', site: 'ваша-стоматология.ru',
  strip: ['Пациент боится и поэтому сначала читает', 'Проверка покажет, есть ли на сайте ответы про боль, сроки и этапы лечения и видит ли их поиск.'],
  final: ['Профилактический осмотр сайта', 'Это не больно: введите адрес, часть отчета откроется сразу. Доступы и регистрация не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure>${arch}<p class="de-q de-q1">имплант или мост, что выбрать</p><p class="de-q de-q2">больно ли носить брекеты</p><p class="de-q de-q3">сколько служит коронка</p><p class="de-mid"><b>Врач проверяет</b> каждый ответ до выхода на сайт</p></figure>
</div></section>`,
};
