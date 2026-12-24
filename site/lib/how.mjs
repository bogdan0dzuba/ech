// Блок «Как это работает» на главной: шкала времени и две дорожки, «делаем мы» и «от вас» (концепция Б).
// Сроки сверены с возможностями продукта на 14.12.2026: аудит до 100 страниц (решение 71), темп «обычно не больше одной
// статьи в день» (решение 36), недельный отчет уходит в подключенный чат Telegram, итог месяца в кабинете (оферта, раздел 5). Первый этап по уточнению владельца
// 14.12.2026 (#332): Яндекс и Google на равных, внешняя аналитика не обязательна для старта («можно позже»), PageSpeed без подключения,
// нереализованные интеграции не показаны работающими, пометок «скоро» нет. Растущих графиков нет (не обещаем рост).
// Сроки ориентировочные, это сказано под блоком. Экраны условные и подписаны.
// Весь текст в HTML (поиск, чтение с экрана); анимация только CSS с прокруткой, без нее блок полностью виден.
import { html, raw } from './html.mjs';

export const HOW_STAGES = [
  {
    id: 'podklyuchenie', when: 'День 1', title: 'Подключаем бизнес', tone: 'b',
    we: ['Проводим первичную диагностику сайта', 'Определяем, на чем сделан сайт, и сервисы аналитики', 'Проверяем скорость и техническое состояние', 'Помогаем подключить аналитику и площадку публикации'],
    you: ['Зарегистрироваться и указать адрес сайта', 'Рассказать о компании, продуктах и услугах', 'При наличии подключить аналитику, можно позже', 'Согласовать способ публикации'],
    screen: `<div class="hw-ui-h"><b>Подключения</b><span>ваш-сайт.ru</span></div>
<ul class="hw-checks">
<li><i class="hw-ok"></i><span>Сайт</span></li>
<li><i class="hw-prog" style="--p:70"></i><span>О компании</span><em class="st">7 из 10</em></li>
<li><i class="hw-auto"></i><span>Google PageSpeed</span></li>
<li><i class="hw-opt"></i><span>Яндекс Вебмастер</span></li>
<li><i class="hw-opt"></i><span>Google Search Console</span></li>
<li><i class="hw-opt"></i><span>Яндекс Метрика</span></li>
<li><i class="hw-wait"></i><span>Площадка публикации</span></li>
</ul>
<p class="hw-ui-f hw-legend"><span><i class="hw-opt hw-opt-s"></i>по желанию, можно позже</span><span><i class="hw-auto hw-opt-s"></i>без подключения</span><span><i class="hw-wait hw-opt-s"></i>выбираем вместе</span></p>`,
  },
  {
    id: 'plan', when: 'Неделя 1', title: 'Исследуем и составляем план', tone: 'v',
    we: ['Аудит до 100 страниц, оценки SEO и GEO', 'Темы по реальному спросу аудитории', 'План статей на месяц по тарифу'],
    you: ['Посмотреть темы: убрать или заменить лишние'],
    screen: `<div class="hw-ui-h"><b>Аудит и план</b><span>декабрь</span></div>
<div class="hw-scores"><span class="hw-ring" style="--p:64"><b>64</b><small>SEO</small></span><span class="hw-ring hw-ring-v" style="--p:41"><b>41</b><small>GEO</small></span></div>
<ul class="hw-found"><li><b>23</b> страницы без описания</li><li><b>нет</b> карты сайта</li></ul>
<ul class="hw-topics">
<li><span>Расчет воздухообмена склада</span><em class="tag">таблица</em></li>
<li><span>Сколько стоит монтаж</span><em class="tag">расчет</em></li>
<li><span>Приточная или вытяжная</span><em class="tag">сравнение</em></li>
</ul>
<p class="hw-ui-f"><span>План: 8 тем</span><em class="st st-ok">готов</em></p>`,
  },
  {
    id: 'publikaciya', when: 'Затем по календарю', title: 'Пишем, проверяем, публикуем', tone: 'p',
    we: ['Черновик по брифу и проверки: польза, факты, цены, повторы', 'Публикация на сайте, обычно не больше одной статьи в день', 'Анонс в Telegram автоматически, если канал подключен'],
    you: ['Если нужно, вернуть статью на правки или отклонить до выхода', 'Согласовывать каждую статью самому можно включить в кабинете'],
    screen: `<div class="hw-ui-h"><b>Согласование</b><span>шаг 3 из 4</span></div>
<div class="hw-pipe"><i class="done"></i><i class="done"></i><i class="now"></i><i></i></div>
<div class="hw-doc"><p class="hw-doc-k">Статья · вентиляция</p><p class="hw-doc-t">Воздухообмен на складе: таблица и пример</p>
<ul class="hw-chk"><li>Факты из брифа</li><li>Цены из файла цен</li><li>Без повторов</li></ul>
<p class="hw-act"><b class="a-ok">Принять</b><b>Правки</b><b>Отклонить</b></p></div>
<p class="hw-ui-f"><span>Затем</span><em class="st st-ok">анонс в Telegram</em></p>`,
  },
  {
    id: 'itogi', when: 'Каждый месяц', title: 'Измеряем и уточняем план', tone: 'g',
    we: ['Итог месяца в кабинете: что вышло и где, со ссылками', 'Отчеты за неделю и за месяц в Telegram, если чат подключен', 'У каждого числа источник и дата, нет данных значит «нет данных»', 'Уточняем темы следующего месяца'],
    you: ['Прочитать итог и посмотреть новый план'],
    screen: `<div class="hw-ui-h"><b>Итог месяца</b><span>декабрь</span></div>
<div class="hw-kpi"><span><small>Вышло статей</small><b>12<i>из 20</i></b></span><span><small>Анонсов</small><b>12</b></span></div>
<div class="hw-chart"><small>Вышло по неделям</small><span class="hw-bars"><i style="--h:60%"></i><i style="--h:100%"></i><i style="--h:80%"></i><i style="--h:100%"></i></span></div>
<p class="hw-row"><span>Ссылки на статьи</span><em class="st st-ok">12</em></p>`,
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
<p class="hw-note">Сроки ориентировочные: зависят от доступов и брифа. Сервис запускается, с первыми клиентами подключаем вместе.</p>`;
}
