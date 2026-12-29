import { html, raw } from '../html.mjs';

const ribs = [168, 184, 200, 216, 232, 248].map((y) => `M316 ${y}H520`).join('');
const mark = (n, x, y, tx, ty, text, anchor = 'start') => `<path class="eq-lead" d="M${x} ${y}L${tx} ${ty}H${anchor === 'start' ? tx + 12 : tx - 12}"/><circle class="eq-dot" cx="${x}" cy="${y}" r="4"/><text class="eq-note" x="${anchor === 'start' ? tx + 18 : tx - 18}" y="${ty + 6}" text-anchor="${anchor}">${n} ${text}</text>`;
const pump = raw(`<svg class="eq-draw" viewBox="0 0 620 424" role="img" aria-label="Чертеж насоса с размерами и выносками">
<g class="eq-main"><circle cx="190" cy="212" r="78"/><circle cx="190" cy="212" r="62"/><circle cx="190" cy="212" r="28"/><path d="M112 212V96M160 140V96M98 96h76V82H98zM268 186h34v52h-34M302 158h222a14 14 0 0 1 14 14v80a14 14 0 0 1-14 14H302zM368 158v-24h62v24${ribs}M92 322h462v14H92zM150 280l-14 42M230 280l14 42M340 266v56M486 266v56"/>
${[0, 60, 120, 180, 240, 300].map((a) => `<circle cx="${(190 + 45 * Math.cos((a * Math.PI) / 180)).toFixed(1)}" cy="${(212 + 45 * Math.sin((a * Math.PI) / 180)).toFixed(1)}" r="5"/>`).join('')}</g>
<path class="eq-axis" d="M64 212h510M190 66v282"/>
<g class="eq-dim"><path d="M92 344v44M554 344v44M92 378h462M92 378l14-5v10zM554 378l-14-5v10z"/><text x="323" y="371" text-anchor="middle">640</text><path d="M544 158h52M560 336h36M586 158v178M586 158l-5 14h10zM586 336l-5-14h10z"/><text x="0" y="0" transform="translate(579 250) rotate(-90)" text-anchor="middle">385</text></g>
${mark(1, 136, 88, 196, 40, 'подача и напор')}${mark(2, 438, 212, 470, 96, 'двигатель')}${mark(3, 234, 268, 262, 410, 'материал корпуса')}</svg>`);

export default {
  key: 'equip', name: 'Оборудование', font: 'sofia-cond-italic-700',
  icon: '<circle cx="12" cy="12" r="3.2"/><path d="M12 2.8v3M12 18.2v3M2.8 12h3M18.2 12h3M5.5 5.5l2.1 2.1M16.4 16.4l2.1 2.1M18.5 5.5l-2.1 2.1M7.6 16.4l-2.1 2.1"/><circle cx="12" cy="12" r="6.4"/>',
  tile: ['#154a8c', '#fff', '#ffa24a'], line: 'Модели, характеристики, подбор',
  button: 'Проверить сайт с каталогом', hint: 'Адрес сайта с каталогом', site: 'ваш-каталог.ru',
  strip: ['Характеристики в PDF поиск читает хуже, чем на странице', 'Проверка покажет, какие модели и разделы каталога видит поисковый робот, а какие нет.'],
  final: ['Проверьте каталог до следующего тендера', 'Введите адрес сайта: часть отчета откроется сразу, доступы и регистрация не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih ih-dark"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure class="eq-sheet"><p class="eq-ask">Инженер ищет: насос 50 м³/ч, напор 32 м</p>${pump}
<dl class="eq-stamp"><div><dt>Страница</dt><dd>Насос центробежный</dd></div><div><dt>Подача</dt><dd>50 м³/ч</dd></div><div><dt>Напор</dt><dd>32 м</dd></div><div><dt>Лист</dt><dd>1 из 24</dd></div></dl>
<figcaption>Пример страницы модели: цифры текстом, а не картинкой. Данные условные</figcaption></figure>
</div></section>`,
};
