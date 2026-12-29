import { html, raw } from '../html.mjs';

const door = (x, y, w, h, handle) => `<rect class="me-door" x="${x}" y="${y}" width="${w}" height="${h}"/><path class="me-handle" d="M${handle}"/>`;
const kitchen = raw(`<svg class="me-kitchen" viewBox="0 0 640 470" role="img" aria-label="Чертеж кухни с размерами">
<path class="me-tile" d="M30 176h470v96H30z"/><path class="me-seam" d="M30 208h470M30 240h470${Array.from({ length: 14 }, (_, i) => `M${64 + i * 32} 176v96`).join('')}"/>
${door(30, 50, 94, 126, '112 150v16')}${door(126, 50, 94, 126, '138 150v16')}<path class="me-hood" d="M236 50h88v62l24 40H212l24-40z"/>${door(340, 50, 78, 126, '406 150v16')}${door(420, 50, 80, 126, '432 150v16')}
<rect class="me-tall" x="506" y="50" width="104" height="354"/>${door(508, 52, 100, 150, '596 170v18')}<rect class="me-oven" x="508" y="206" width="100" height="78"/><path class="me-knob" d="M520 222h76M522 270h72"/>${door(508, 288, 100, 114, '596 304v18')}
<path class="me-top" d="M24 272h480v14H24z"/><path class="me-tap" d="M96 272v-34c0-14 22-14 22 0v6"/><path class="me-hob" d="M236 268h88v4h-88z"/>
${door(30, 288, 118, 114, '54 304h70')}${door(150, 288, 64, 114, '164 304h36')}${door(216, 288, 128, 54, '248 304h64')}${door(216, 344, 128, 58, '248 360h64')}${door(346, 288, 76, 114, '360 304h48')}${door(424, 288, 78, 114, '438 304h50')}
<path class="me-foot" d="M36 404h568v10H36z"/>
<g class="me-dim"><path d="M30 424v30M610 424v30M30 442h580M216 424v18M344 424v18M506 424v18"/><text x="123" y="463">1200</text><text x="280" y="463">600</text><text x="425" y="463">900</text><text x="558" y="463">600</text></g></svg>`);
const FACADES = [['Шалфей', '#8fa287'], ['Дуб', '#c79a62'], ['Графит', '#4a5156'], ['Молоко', '#f1ede3']];

export default {
  key: 'mebel', name: 'Мебель и кухни на заказ',
  icon: '<path d="M3.5 4h17v6.5h-17zM12 4v6.5M3.5 14h17v6.5h-17zM9.2 14v6.5M14.8 14v6.5M9.5 7.2h.01M14.5 7.2h.01"/>',
  tile: ['#dbe3d6', '#26321f', '#5b7350'], line: 'Кухни, шкафы, планировки, материалы',
  button: 'Проверить сайт мебели', hint: 'Адрес сайта мебели', site: 'ваши-кухни.ru',
  strip: ['Галерея нравится людям, но поиск ее не читает', 'Проверка покажет, есть ли на сайте текст под размеры, материалы и планировки, о которых спрашивают.'],
  final: ['Снимите мерки с сайта', 'Введите адрес: часть отчета откроется сразу, доступы и регистрация не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure class="me-room"><p class="me-ask">угловая кухня 3 метра с посудомойкой</p>${kitchen}
<fieldset class="me-pick"><legend>Фасады: каждый материал это тоже страница</legend>${FACADES.map(([name, color], i) => html`<label style="--c:${color}"><input type="radio" name="me-facade" value="${i}"${i ? '' : raw(' checked')}><i></i>${name}</label>`)}</fieldset></figure>
</div></section>`,
};
