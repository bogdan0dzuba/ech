import { html, raw } from '../html.mjs';

const print = raw(`<svg class="op-print" viewBox="0 0 330 110" aria-hidden="true"><path d="M28 98V40H14L38 10l24 30H48v58zM88 98V40H74L98 10l24 30h-14v58zM6 104h124v6H6z"/>
<path d="M168 12h52c0 34-6 52-20 56v30h16v10h-44V98h16V68c-14-4-20-22-20-56z"/><path d="M244 58a42 42 0 0 1 84 0c-8-7-18-7-26 0-6-6-14-7-21-4v42c0 14-22 16-24 2l8-1c1 6 8 5 8-1V54c-6-3-14-2-20 4-3-4-6-4-9 0z"/></svg>`);
const CODE = [3, 1, 2, 1, 4, 2, 1, 3, 1, 1, 2, 3, 1, 2, 4, 1, 1, 2, 3, 1, 2, 1, 3, 2, 1, 4, 1, 2, 1, 3, 1, 2];
const bars = raw(`<svg class="op-code" viewBox="0 0 ${CODE.reduce((a, b) => a + b, 0) * 3} 60" preserveAspectRatio="none" aria-hidden="true">${CODE.reduce(([x, out], w, i) => [x + w * 3, i % 2 ? out : `${out}<rect x="${x}" width="${w * 3}" height="60"/>`], [0, ''])[1]}</svg>`);

export default {
  key: 'opt', name: 'Оптовые поставки', font: 'oswald-600',
  icon: '<path d="M3.5 8l8.5-4.5L20.5 8v8.5L12 21l-8.5-4.5z"/><path d="M3.5 8l8.5 4.5L20.5 8M12 12.5V21M7.7 5.8l8.5 4.5"/>',
  tile: ['#d8b07c', '#2a1c0c', '#2a1c0c'], line: 'Каталог, партии, условия закупки',
  button: 'Проверить оптовый сайт', hint: 'Адрес сайта поставщика', site: 'ваш-опт.ru',
  strip: ['Прайс в Excel поиск закупщику не покажет', 'Проверка покажет, какие товары и условия опта видны на страницах, а какие лежат в файле.'],
  final: ['Проверьте сайт до следующей закупки', 'Введите адрес: часть отчета откроется сразу. Доступы и регистрация не нужны.'],
  hero: ({ crumbs, h1, lead, form }) => html`<section class="ih"><div class="wrap ih-grid">
<div>${crumbs}${h1}${lead}${form}${print}</div>
<figure class="op-label"><p class="op-ask">Закупщик ищет: перчатки рабочие оптом от паллеты</p>
<dl><div><dt>Товар</dt><dd>Перчатки рабочие, 10 класс</dd></div><div><dt>В коробке</dt><dd>300 пар</dd></div><div><dt>На паллете</dt><dd>24 коробки</dd></div><div><dt>Отгрузка</dt><dd>2 рабочих дня</dd></div><div><dt>Документы</dt><dd>декларация, паспорт партии</dd></div></dl>
<ul class="op-steps"><li><i style="--w:34%"></i>от коробки</li><li><i style="--w:62%"></i>от паллеты</li><li><i style="--w:100%"></i>от машины</li></ul>
${bars}<figcaption>Пример страницы товара для опта, данные условные</figcaption></figure>
</div></section>`,
};
