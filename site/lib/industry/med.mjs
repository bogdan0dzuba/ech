import { html, raw } from '../html.mjs';

const stamp = raw(`<svg class="med-stamp" viewBox="0 0 120 120" aria-hidden="true"><defs><path id="med-ring" d="M60 60m-42 0a42 42 0 1 1 84 0a42 42 0 1 1 -84 0"/></defs>
<circle cx="60" cy="60" r="56"/><circle cx="60" cy="60" r="33"/><path d="M53 43h14v10h10v14H67v10H53V67H43V53h10z" class="med-stamp-x"/><text><textPath href="#med-ring" textLength="252">проверил врач · проверил врач · </textPath></text></svg>`);
const pulse = raw('<svg class="med-pulse" viewBox="0 0 1600 130" preserveAspectRatio="xMidYMid slice" aria-hidden="true"><path pathLength="1" d="M0 74H250l16-13 16 13h34l9 11 17-66 21 98 14-43h36l20-19 22 19H930l16-13 16 13h34l9 11 17-66 21 98 14-43h36l20-19 22 19H1600"/></svg>');

export default {
  key: 'med', name: 'Медицина и клиники',
  icon: '<path d="M9.6 3.5h4.8v6.1h6.1v4.8h-6.1v6.1H9.6v-6.1H3.5V9.6h6.1z"/>',
  tile: ['#dcf1ed', '#083d3f', '#0b7f79'], line: 'Врачи, процедуры, подготовка к приему',
  button: 'Проверить сайт клиники', hint: 'Адрес сайта клиники', site: 'ваша-клиника.ru',
  strip: ['Пациент ищет ответ до звонка в регистратуру', 'Проверка покажет, находит ли поиск страницы ваших врачей и процедур. Займет до полутора минут.'],
  final: ['Проверьте, видят ли вашу клинику', 'Введите адрес сайта: часть отчета откроется сразу, доступы и регистрация не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih">${pulse}<div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}</div>
<figure><p class="med-ask"><span>Пациент ищет</span>как подготовиться к гастроскопии</p>
<div class="med-slip"><p class="med-site">ваша-клиника.ru</p><p class="med-t">Гастроскопия: подготовка и запись</p>
<ul><li><b>Кто проводит</b><span>врач, специальность, дни приема</span></li><li><b>Как готовиться</b><span>памятка вашей клиники</span></li><li><b>Что взять с собой</b><span>документы и прошлые заключения</span></li><li><b>Как отменить</b><span>телефон и срок</span></li></ul>
${stamp}<div class="med-tear"><span>Ближайшая запись</span><i>чт 10:20</i><i>пт 12:40</i><i>пн 09:00</i></div></div>
<figcaption>Пример страницы на сайте клиники, данные условные</figcaption></figure>
</div></section>`,
};
