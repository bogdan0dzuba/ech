import { html, raw } from '../html.mjs';

const view = raw(`<svg class="ok-view" viewBox="0 0 560 470" role="img" aria-label="Окно с видом на улицу и точками вопросов">
<defs><linearGradient id="ok-sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#8ecbf3"/><stop offset="1" stop-color="#eaf7ff"/></linearGradient><clipPath id="ok-in"><path d="M46 40h222v336H46zM292 40h222v336H292z"/></clipPath></defs>
<rect x="6" y="2" width="548" height="412" rx="4" fill="#fff"/><rect x="6" y="2" width="548" height="412" rx="4" fill="none" stroke="#cfdae2" stroke-width="2"/>
<g clip-path="url(#ok-in)"><path d="M46 40h468v336H46z" fill="url(#ok-sky)"/><circle cx="430" cy="104" r="34" fill="#ffd866"/><g class="ok-cloud" fill="#fff"><path d="M84 138a24 24 0 0 1 44-12 20 20 0 0 1 32 12 16 16 0 0 1 0 32H92a16 16 0 0 1-8-32zM330 196a18 18 0 0 1 34-8 15 15 0 0 1 24 8 12 12 0 0 1 0 24h-52a12 12 0 0 1-6-24z"/></g>
<path d="M46 300h56v-54h44v54h36v-92h62v92h64v-40h58v40h44v-76h52v76h52v76H46z" fill="#a8c4d6"/><path d="M46 330c60-22 120-22 190-6s180 10 278-12v64H46z" fill="#6fae6a"/></g>
<path d="M46 40h222v336H46zM292 40h222v336H292z" fill="none" stroke="#dbe5ec" stroke-width="10"/><path d="M58 60l40-12M72 92l74-24M306 60l40-12" stroke="#fff" stroke-width="5" stroke-linecap="round" opacity=".7"/>
<path d="M276 194v42" stroke="#9fb0bc" stroke-width="13" stroke-linecap="round"/><path d="M280 214h-34" stroke="#7f919e" stroke-width="11" stroke-linecap="round"/>
<path d="M0 414h560v26H0z" fill="#fff" stroke="#cfdae2" stroke-width="2"/><path d="M428 414l-7-44h60l-7 44z" fill="#d9734f"/><path d="M451 370c-4-30-30-34-40-34 4 22 20 32 40 34zm0 0c0-36 18-50 38-54 0 28-14 48-38 54zm0 0c-3-34-14-54-24-64-6 28 6 52 24 64z" fill="#3f8a52"/></svg>`);

export default {
  key: 'okna', name: 'Окна и двери',
  icon: '<path d="M4 3.5h16v15H4zM12 3.5v15M2.5 20.5h19M9.5 10.5v2.5"/>',
  tile: ['#d3ebfa', '#0f3a57', '#13699f'], line: 'Окна, двери, потолки, монтаж',
  button: 'Проверить сайт окон', hint: 'Адрес сайта компании', site: 'ваши-окна.ru',
  strip: ['Замерщика вызывают после ответа на вопрос', 'Проверка покажет, есть ли на сайте страницы про сквозняк, конденсат и шум или только каталог профилей.'],
  final: ['Посмотрите на сайт глазами поиска', 'Введите адрес: часть отчета откроется сразу. Вызывать никого не нужно.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure>${view}<p class="ok-q ok-q1">потеет окно изнутри</p><p class="ok-q ok-q2">дует из створки зимой</p><p class="ok-q ok-q3">слышно улицу при закрытом окне</p>
<figcaption>С этих вопросов начинается замена окон. На каждый нужна своя страница</figcaption></figure>
</div></section>`,
};
