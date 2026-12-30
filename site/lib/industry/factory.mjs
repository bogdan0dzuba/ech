import { html, raw } from '../html.mjs';

// Робот укладывает готовую страницу на ленту
const robot = raw(`<svg class="fa-robot" viewBox="0 0 520 430" aria-hidden="true">
<path class="fa-roof" d="M0 300V150l70-52v52l70-52v52l70-52v52l70-52v52l70-52v52l70-52v52l70-52v202z"/>
<g class="fa-sheet"><rect x="70" y="196" width="118" height="146" rx="4"/><path d="M88 222h62M88 244h82M88 262h82M88 280h54M88 312h40"/></g>
<path class="fa-arm2" d="M376 330L330 176L172 150"/><path class="fa-arm" d="M376 330L330 176L172 150"/>
<g class="fa-joint"><circle cx="376" cy="330" r="30"/><circle cx="330" cy="176" r="27"/><circle cx="172" cy="150" r="21"/></g><g class="fa-pin"><circle cx="376" cy="330" r="10"/><circle cx="330" cy="176" r="9"/><circle cx="172" cy="150" r="7"/></g>
<path class="fa-grip" d="M172 168v16M104 184h112M104 184v20M216 184v20"/><path class="fa-base" d="M318 430l18-74h80l18 74z"/></svg>`);
const BOXES = ['Под заказ, партиями', 'Контрактное производство', 'Своя торговая марка', 'Образец до партии', 'Условия дилерам', 'Паспорт и сертификаты'];

export default {
  key: 'factory', name: 'Производители', font: 'sofia-cond-700',
  icon: '<path d="M3 20V10l6 4v-4l6 4V5h4.5L21 20z"/><path d="M7 17h2M12 17h2"/>',
  tile: ['#ffd21f', '#22282d', '#22282d'], line: 'Заводы, цеха, производство под заказ',
  button: 'Проверить сайт производства', hint: 'Адрес сайта завода', site: 'ваш-завод.ru',
  strip: ['Снабженец ищет завод, а находит перекупщика', 'Проверка покажет, понимает ли поиск, что вы производите сами, и какие изделия он видит на сайте.'],
  final: ['Проверьте сайт, пока линия работает', 'Введите адрес: часть отчета откроется сразу, доступы и остановка производства не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure><p class="fa-ask"><span>Снабженец ищет</span>производитель упаковки на заказ, партия от 500 штук</p>${robot}</figure>
</div><div class="fa-line" aria-hidden="true"><ul>${[...BOXES, ...BOXES].map((x) => html`<li>${x}</li>`)}</ul></div><p class="fa-cap wrap">Каждая коробка на ленте это страница сайта</p></section>`,
};
