// Блок «Как это работает» на главной: шкала времени и две дорожки, «делаем мы» и «от вас» (концепция Б).
// Сроки сверены с возможностями продукта на 14.12.2026: подключение в кабинете (решения 29, 50), аудит до 100 страниц
// (решение 71), темп «обычно не больше одной статьи в день» (решение 36). Недельного отчета нет (#318): этап 4 «каждый месяц»,
// показатели поиска помечены «в разработке», растущих графиков нет (не обещаем рост). Сроки ориентировочные, это сказано под блоком. Экраны условные и подписаны.
// Весь текст в HTML (поиск, чтение с экрана); анимация только CSS с прокруткой, без нее блок полностью виден.
import { html, raw } from './html.mjs';

export const HOW_STAGES = [
  {
    id: 'podklyuchenie', when: 'День 1', title: 'Подключаем бизнес', tone: 'b',
    we: ['Проверяем сайт снаружи, скорость по Google PageSpeed', 'Определяем движок сайта и счетчики аналитики', 'Готовим инструкции под ваш сайт'],
    you: ['Войти по почте или через Яндекс ID', 'Дать доступ на чтение к Метрике, Вебмастеру и Google Search Console', 'Заполнить бриф: факты, цены, ограничения'],
    screen: `<div class="hw-ui-h"><b>Подключения</b><span>ваш-сайт.ru</span></div>
<ul class="hw-checks">
<li><i class="hw-ok"></i><span>Сайт<small>WordPress, определен сам</small></span></li>
<li><i class="hw-ok"></i><span>Яндекс Метрика<small>только чтение</small></span></li>
<li><i class="hw-ok"></i><span>Яндекс Вебмастер<small>права подтверждены</small></span></li>
<li><i class="hw-ok"></i><span>Google PageSpeed<small>скорость сайта</small></span></li>
<li><i class="hw-soon"></i><span>Google Search Console</span><em class="soon">скоро</em></li>
<li><i class="hw-wait"></i><span>Telegram-канал<small>добавьте бота</small></span><em class="st st-wait">ждет вас</em></li>
<li><i class="hw-prog" style="--p:70"></i><span>Бриф<small>факты, цены, ограничения</small></span><em class="st">7 из 10</em></li>
</ul>`,
  },
  {
    id: 'plan', when: 'Неделя 1', title: 'Исследуем и составляем план', tone: 'v',
    we: ['Аудит до 100 страниц, оценки SEO и GEO', 'Темы по реальному спросу аудитории', 'План статей на месяц по тарифу'],
    you: ['Согласовать темы: принять, убрать, добавить свои'],
    screen: `<div class="hw-ui-h"><b>Аудит и план</b><span>декабрь</span></div>
<div class="hw-scores"><span class="hw-ring" style="--p:64"><b>64</b><small>SEO</small></span><span class="hw-ring hw-ring-v" style="--p:41"><b>41</b><small>GEO</small></span></div>
<ul class="hw-found"><li><b>23</b> страницы без описания</li><li><b>нет</b> карты сайта</li></ul>
<ul class="hw-topics">
<li><span>Расчет воздухообмена склада</span><em class="tag">таблица</em></li>
<li><span>Сколько стоит монтаж</span><em class="tag">расчет</em></li>
<li><span>Приточная или вытяжная</span><em class="tag">сравнение</em></li>
</ul>
<p class="hw-ui-f"><span>План: 8 тем</span><em class="st st-wait">ждет согласования</em></p>`,
  },
  {
    id: 'publikaciya', when: 'Затем по календарю', title: 'Пишем, согласуем, публикуем', tone: 'p',
    we: ['Черновик по брифу и проверки: польза, факты, цены, повторы', 'Публикация на сайте, обычно не больше одной статьи в день', 'Анонс в Telegram автоматически'],
    you: ['Принять статью, попросить правки или отклонить'],
    screen: `<div class="hw-ui-h"><b>Согласование</b><span>шаг 3 из 4</span></div>
<div class="hw-pipe"><i class="done"></i><i class="done"></i><i class="now"></i><i></i></div>
<div class="hw-doc"><p class="hw-doc-k">Статья · вентиляция</p><p class="hw-doc-t">Воздухообмен на складе: таблица и пример</p>
<ul class="hw-chk"><li>Факты из брифа</li><li>Цены из файла цен</li><li>Без повторов</li></ul>
<p class="hw-act"><b class="a-ok">Принять</b><b>Правки</b><b>Отклонить</b></p></div>
<p class="hw-ui-f"><span>Затем</span><em class="st st-ok">анонс в Telegram</em></p>`,
  },
  {
    id: 'itogi', when: 'Каждый месяц', title: 'Измеряем и уточняем план', tone: 'g',
    we: ['Итог месяца: что вышло и где, со ссылками', 'У каждого числа источник и дата, нет данных значит «нет данных»', 'Уточняем темы следующего месяца'],
    you: ['Прочитать итог и согласовать новый план'],
    screen: `<div class="hw-ui-h"><b>Итог месяца</b><span>декабрь</span></div>
<div class="hw-kpi"><span><small>Вышло статей</small><b>12<i>из 20</i></b></span><span><small>Анонсов</small><b>12</b></span></div>
<div class="hw-chart"><small>Вышло по неделям</small><span class="hw-bars"><i style="--h:60%"></i><i style="--h:100%"></i><i style="--h:80%"></i><i style="--h:100%"></i></span></div>
<p class="hw-row"><span>Поиск Яндекса и Google</span><em class="soon">в разработке</em></p>
<p class="hw-row"><span>Ответы нейросетей</span><b class="nodata">нет данных</b></p>`,
  },
];

const list = (items) => html`<ul class="hw-who">${items.map((x) => html`<li>${x}</li>`)}</ul>`;

export function howBlock() {
  const stages = HOW_STAGES.map((s, i) => html`<li class="hw-col hw-${s.tone}">
<div class="hw-t"><span class="hw-dot" aria-hidden="true"></span><p class="hw-when"><span class="sr">Шаг ${i + 1}. </span>${s.when}</p><h3>${s.title}</h3></div>
<div class="hw-we"><p class="hw-lab">Делаем мы</p>${list(s.we)}</div>
<div class="hw-you"><p class="hw-lab">От вас</p>${list(s.you)}</div>
<div class="hw-shot" aria-hidden="true"><div class="hw-ui">${raw(s.screen)}</div></div>
</li>`);
  return html`<header class="sec-head"><p class="eyebrow">Как это работает</p><h2>Что происходит после подключения</h2><p class="muted">Четыре шага от входа в кабинет до итогов месяца. Что нужно от вас, отмечено отдельно.</p></header>
<div class="hw">
<div class="hw-rows" aria-hidden="true"><span></span><span>Делаем мы</span><span>От вас</span><span>В кабинете</span></div>
<ol class="hw-cols">${stages}</ol>
</div>
<p class="hw-cap">Под шагами примеры экранов кабинета, данные условные.</p>
<p class="hw-note">Сроки ориентировочные: зависят от доступов, брифа и того, как быстро вы согласуете темы. Сервис запускается, с первыми клиентами подключаем вместе.</p>`;
}
