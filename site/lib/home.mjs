// Главная echo-ai.tech: лендинг. Стиль по образцу AthenaHQ, тексты и данные свои.
// Правила: чужих логотипов, отзывов и цифр нет; все картинки экранов подписаны как примеры;
// то, чего еще нет в продукте, помечено «в разработке».
import { SITE } from '../config.mjs';
import { html, raw } from './html.mjs';
import { abs } from './layout.mjs';
import { howBlock } from './how.mjs';
import { servicesBlock } from './services.mjs';

function blogTeaser(posts) {
  return html`<ul class="cards">${posts.slice(0, 3).map((p) => html`<li class="card"><a class="card-t" href="/blog/${p.slug}/">${p.title}</a><p class="muted small">${p.description}</p><p class="small faint"><time datetime="${p.date}">${p.dateRu}</time></p></li>`)}</ul>`;
}

// Форма бесплатного аудита по адресу сайта. Поле без name: без скрипта браузер ничего не отправит, кнопка ведет в «Контакты».
// Проверка выключена (AUDIT_API=off): скрипт открывает письмо с адресом сайта, подписи говорят об этом.
// Скрипт /site.js запускает проверку на SITE.auditApi, показывает треть отчета и PDF; остальное после контакта
// (окно #lead), и только если на сайте есть согласие (SITE.auditConsentVersion) и сервер принимает заявки.
function auditForm(id) {
  return html`<form class="audit" id="${id}" action="/kontakty/" method="get" data-api="${SITE.auditApi}" data-app="${SITE.auditApi ? SITE.appUrl : ''}" data-consent="${SITE.auditConsentVersion}" data-mail="${SITE.contact.email}">
<div class="audit-row">
<label class="sr" for="${id}-url">Адрес вашего сайта</label>
<input id="${id}-url" data-f="url" type="text" inputmode="url" autocomplete="url" autocapitalize="off" spellcheck="false" required placeholder="Адрес вашего сайта, например vash-sait.ru">
<button class="btn btn-accent btn-lg" type="submit">${SITE.auditApi ? 'Проверить сайт бесплатно' : 'Заказать бесплатный аудит'}</button>
</div>
<p class="audit-note small">${SITE.auditApi ? 'Диагностика SEO и GEO: сводка за 5-10 секунд, страницы сайта до полутора минут. Регистрация не нужна.' : 'Откроется письмо с адресом сайта. Отправьте его: проверим сайт и ответим письмом. Регистрация не нужна.'}</p>
<p class="audit-msg" role="status" aria-live="polite"></p>
<div class="audit-out" hidden></div>
</form>`;
}

// Окно «Полный отчет»: одно на страницу, открывает site.js. Без согласия на сайте не выводится вовсе.
function leadDialog() {
  if (!SITE.auditConsentVersion) return '';
  return html`<dialog class="lead-dlg" id="lead" aria-labelledby="lead-h">
<form class="lead-form" method="dialog">
<button class="lead-x" type="button" data-act="close" aria-label="Закрыть">×</button>
<h3 id="lead-h">Полный отчет</h3>
<p class="muted">После заявки скачаете полный отчет в PDF. Менеджер позвонит или напишет в Telegram, чтобы ответить на вопросы.</p>
<label for="lead-contact">Телефон или имя в Telegram</label>
<input class="fld ym-hide-content ym-disable-keys" id="lead-contact" data-f="contact" type="text" autocomplete="off" autocapitalize="off" spellcheck="false" maxlength="64" required placeholder="+7 999 123-45-67 или @imya">
<label for="lead-mail">Почта, если хотите получить отчет письмом</label>
<input class="fld ym-hide-content ym-disable-keys" id="lead-mail" data-f="mail" type="text" inputmode="email" autocomplete="off" autocapitalize="off" spellcheck="false" maxlength="254" placeholder="imya@sait.ru">
<label class="audit-consent lead-news"><input type="checkbox" data-f="news" data-version="${SITE.newsConsentVersion}"> <span>Согласен получать на почту <a href="/soglasie-na-pisma/" target="_blank" rel="noopener">советы и предложения Echo AI</a>. Необязательно, отписаться можно в любом письме</span></label>
<label class="audit-consent"><input type="checkbox" data-f="consent"> <span>Даю <a href="/soglasie/" target="_blank" rel="noopener">согласие на обработку персональных данных</a> · <a href="/politika-konfidencialnosti/" target="_blank" rel="noopener">Политика</a></span></label>
<p class="audit-msg" role="status" aria-live="polite"></p>
<button class="btn btn-accent btn-lg" type="submit" data-act="send">Отправить заявку</button>
</form>
</dialog>`;
}

// Значки: простые линии, currentColor.
const ICON = {
  sources: '<path d="M12 3l9 16H3z"/><path d="M12 10v4M12 17v.5"/>',
  flow: '<path d="M3 7h4c6 0 6 10 12 10h2M3 17h4c2.5 0 3.7-1.8 4.8-4M21 7h-2c-2.4 0-3.6 1.4-4.6 3.2"/><path d="M18 4l3 3-3 3"/>',
  robot: '<circle cx="12" cy="12" r="8.5"/><path d="M8.5 12.5l2.3 2.3 4.7-5"/>',
  write: '<path d="M4 20l4-1 11-11-3-3L5 16z"/><path d="M14 6l3 3"/>',
  check: '<rect x="4" y="4" width="16" height="16" rx="4"/><path d="M8.5 12.5l2.3 2.3 4.7-5"/>',
};
const icon = (name) => raw(`<svg class="ico" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICON[name]}</svg>`);

const screens = (n) => `${n} ${n % 10 === 1 && n % 100 !== 11 ? 'экран' : [2, 3, 4].includes(n % 10) && ![12, 13, 14].includes(n % 100) ? 'экрана' : 'экранов'}`;

// Блок «список возможностей справа, картинка экрана слева», переключается кликом.
function featureSwitch(group, label, items, { reverse = false } = {}) {
  const list = items.map((it, i) => html`<button class="fs-item" type="button" role="tab" id="tab-${group}-${it.id}" aria-controls="pane-${group}-${it.id}" aria-selected="${i === 0 ? 'true' : 'false'}" tabindex="${i === 0 ? '0' : '-1'}">
<span class="fs-ico">${icon(it.icon)}</span><span class="fs-t">${it.title}${it.soon ? html` <em class="soon">в разработке</em>` : ''}</span><span class="fs-d">${it.text}</span><span class="fs-prog" aria-hidden="true"></span></button>`);
  const panes = items.map((it, i) => html`<div class="fs-pane" role="tabpanel" id="pane-${group}-${it.id}" aria-labelledby="tab-${group}-${it.id}"${i ? raw(' data-later') : ''}>${it.screen}</div>`);
  return html`<p class="fs-hint">${screens(items.length)}: нажмите на пункт, чтобы переключить</p><div class="fs${reverse ? ' fs-rev' : ''}" data-auto="7000"><div class="fs-stage"><div class="glow" aria-hidden="true"></div>${panes}</div><div class="fs-list" role="tablist" aria-orientation="vertical" aria-label="${label}">${list}</div></div>`;
}

// Пересечение: какие сайты-источники попадают в ответы каких нейросетей. Иллюстрация, данные условные.
// Потоки рисуются при появлении на экране (site.js добавляет .in), потоки «вашего сайта» переливаются.
function sankey() {
  const left = [
    { name: 'ваш-сайт.ru', you: true }, { name: 'Конкурент 1', comp: true }, { name: 'Справочник' },
    { name: 'Блог-платформа' }, { name: 'Конкурент 2', comp: true }, { name: 'Сайт отзывов' }, { name: 'Деловое СМИ' }, { name: 'Форум' },
  ];
  const right = ['Алиса', 'ГигаЧат', 'ChatGPT', 'Claude', 'DeepSeek', 'Perplexity'];
  // [источник, нейросеть, толщина]
  const links = [[0, 0, 9], [0, 2, 6], [1, 0, 12], [1, 1, 9], [1, 2, 10], [2, 0, 10], [2, 1, 8], [2, 3, 6], [3, 0, 9], [3, 1, 8],
    [4, 2, 7], [4, 5, 6], [5, 2, 6], [5, 4, 7], [6, 4, 5], [6, 5, 8], [7, 5, 6], [7, 1, 4], [3, 3, 4], [6, 3, 5], [1, 3, 7]];
  const ly = (i) => 30 + i * 46;
  const ry = (j) => 44 + j * 60;
  const cls = (n) => (n.you ? 'you' : n.comp ? 'comp' : 'oth');
  const paths = links.map(([a, b, w], k) => {
    const y1 = ly(a); const y2 = ry(b);
    const d = `M172 ${y1} C 300 ${y1}, 330 ${y2}, 452 ${y2}`;
    return `<path class="sk sk-${cls(left[a])}" d="${d}" stroke-width="${w}" pathLength="1" style="--i:${k}"/>${left[a].you ? `<path class="sk-flow" d="${d}" pathLength="1" style="--i:${k}"/>` : ''}`;
  }).join('');
  const lnodes = left.map((n, i) => `<rect x="164" y="${ly(i) - 13}" width="8" height="26" rx="3" class="nd nd-${cls(n)}"/><text x="154" y="${ly(i) + 5}" text-anchor="end" class="tx tx-${cls(n)}">${n.name}</text>`).join('');
  const rnodes = right.map((n, j) => `<rect x="452" y="${ry(j) - 22}" width="8" height="44" rx="3" class="nd-ai"/><text x="472" y="${ry(j) + 5}" class="tx-ai">${n}</text>`).join('');
  return raw(`<svg class="sankey" viewBox="0 0 590 380" role="img" aria-label="Иллюстрация: какие сайты попадают в ответы каких нейросетей">${paths}${lnodes}${rnodes}</svg>`);
}

// Блок «Пересечение» как у AthenaHQ: таблица источников позади, карта потоков впереди, выноска.
function crossBlock() {
  return html`<div class="cross">
<div class="cross-art"><div class="glow" aria-hidden="true"></div>
<div class="mock cross-table"><div class="mock-h"><b>Источники</b><span>вопросы ниши · 14 дней</span></div>
<table class="mt"><thead><tr><th>#</th><th>Сайт</th><th>Кто</th><th>Доля</th></tr></thead><tbody>
<tr><td>1</td><td>Справочник</td><td><i class="tag">сторонний</i></td><td>31%</td></tr>
<tr><td>2</td><td>Конкурент 1</td><td><i class="tag tag-c">конкурент</i></td><td>24%</td></tr>
<tr><td>3</td><td>Блог-платформа</td><td><i class="tag">сторонний</i></td><td>17%</td></tr>
<tr class="you"><td>4</td><td>ваш-сайт.ru</td><td><i class="tag tag-y">вы</i></td><td>9%</td></tr>
<tr><td>5</td><td>Конкурент 2</td><td><i class="tag tag-c">конкурент</i></td><td>8%</td></tr>
</tbody></table></div>
<div class="callout callout-cross">Вас цитируют 2 нейросети из 6</div>
<div class="mock cross-map">${sankey()}<p class="mock-cap">Пример экрана, данные условные. Раздел в разработке.</p></div>
</div>
<div class="cross-copy"><p class="eyebrow">Пересечение</p><h2>Узнайте, кто попадает в ответы нейросетей</h2>
<p class="lead">Карта показывает, какие сайты Алиса, ГигаЧат, ChatGPT и Claude берут за источник по вопросам вашей ниши: вы, конкуренты, справочники, Дзен.</p>
<ul class="cross-list">
<li><b>Где вас уже читают</b><span>Какие нейросети цитируют ваш сайт и по каким вопросам.</span></li>
<li><b>Где конкуренты сильнее</b><span>Вы добавляете конкурентов и видите, в каких ответах они есть, а вас нет.</span></li>
<li><b>Куда идти дальше</b><span>Темы статей и площадки, которые ближе всего к источникам ответа.</span></li>
</ul>
<p class="small faint">Раздел в разработке. Трафик конкурентов не видим и не обещаем: только кого цитируют нейросети.</p>
</div>
</div>`;
}

const PLATFORM = [
  {
    id: 'konkurenty', icon: 'sources', soon: true, title: 'Ваши конкуренты',
    text: 'Вы сами добавляете конкурентов и видите, кого из вас нейросети упоминают чаще.',
    screen: html`<div class="mock"><div class="mock-h"><b>Конкуренты</b><span>ваш-сайт.ru</span></div>
<ul class="ml">
<li><span>ваш-сайт.ru <i class="tag tag-y">вы</i></span><span class="mbar mbar-y" style="--w:22%"></span></li>
<li><span>Конкурент 1 <i class="tag tag-c">конкурент</i></span><span class="mbar" style="--w:61%"></span></li>
<li><span>Конкурент 2 <i class="tag tag-c">конкурент</i></span><span class="mbar" style="--w:35%"></span></li>
<li class="ml-add"><span>+ Добавить конкурента</span><em class="st">адрес сайта</em></li>
</ul>
<p class="mock-cap">Пример экрана, данные условные. Раздел в разработке.</p></div>`,
  },
  {
    id: 'dolya', icon: 'flow', soon: true, title: 'Доля упоминаний по нейросетям',
    text: 'Как часто каждая нейросеть называет вас и конкурентов в ответах на вопросы вашей ниши.',
    screen: html`<div class="mock"><div class="mock-h"><b>Доля упоминаний</b><span>вы · конкуренты</span></div>
<div class="sov">${['Алиса', 'ГигаЧат', 'ChatGPT', 'Claude', 'DeepSeek', 'Perplexity'].map((n, i) => html`<div class="sov-col"><div class="sov-bars"><i class="sov-y" style="--h:${[34, 12, 22, 18, 8, 15][i]}%"></i><i class="sov-c" style="--h:${[58, 66, 47, 44, 52, 40][i]}%"></i></div><span>${n}</span></div>`)}</div>
<p class="sov-legend"><i class="sov-y"></i>вы <i class="sov-c"></i>конкуренты</p>
<p class="mock-cap">Пример экрана, данные условные. Раздел в разработке.</p></div>`,
  },
  {
    id: 'roboty', icon: 'robot', title: 'Доступность для роботов',
    text: 'Открыт ли сайт для поиска и роботов: HTTPS, robots.txt, карта сайта, Метрика. С этого начинается бесплатный аудит.',
    screen: html`<div class="mock"><div class="mock-h"><b>Аудит</b><span>ваш-сайт.ru</span></div>
<ul class="ml">
<li><span>Сайт открывается, HTTPS</span><em class="st st-ok">в порядке</em></li>
<li><span>robots.txt и метатеги</span><em class="st st-ok">не закрыт</em></li>
<li><span>Карта сайта</span><em class="st st-bad">не найдена</em></li>
<li><span>Яндекс Метрика</span><em class="st st-ok">стоит</em></li>
<li><span>Движок сайта</span><em class="st">WordPress</em></li>
</ul><p class="mock-cap">Пример экрана, данные условные</p></div>`,
  },
];

const CONTENT = [
  {
    id: 'stati', icon: 'write', title: 'Статьи по спросу',
    text: 'Темы из реальных запросов вашей аудитории. Факты только из вашего брифа, цены только те, что вы внесли в анкету.',
    screen: html`<div class="mock mock-doc"><span class="ready">Готово к проверке</span>
<div class="doc"><p class="doc-k">Статья · вентиляция для склада</p><h4>Как рассчитать воздухообмен на складе: таблица и пример</h4>
<p>Расчет начинается с объема помещения и кратности воздухообмена. Ниже таблица для складов разной высоты и пример для помещения 1 200 м³.</p>
<div class="doc-t"><span></span><span></span><span></span><span></span><span></span><span></span></div>
<div class="doc-act"><b class="a-ok">Принять</b><b>Правки</b><b>Отклонить</b></div></div>
<p class="mock-cap">Пример экрана, текст условный</p></div>`,
  },
  {
    id: 'plan', icon: 'check', title: 'План и согласование',
    text: 'Число статей в месяц задает ваш тариф. Вышло меньше: остаток переносится на следующий месяц. По действующему тарифу статьи выходят сами, до выхода любую можно вернуть на правки или отклонить.',
    screen: html`<div class="mock"><div class="mock-h"><b>Декабрь</b><span>12 из 20 по тарифу</span></div><div class="pbar"><i style="--w:60%"></i></div>
<ul class="ml">
<li><span>Как выбрать вентиляцию для склада</span><em class="st st-ok">вышла · Telegram</em></li>
<li><span>Расчет воздухообмена: таблица</span><em class="st st-wait">на согласовании</em></li>
<li><span>Сколько стоит монтаж: из чего цена</span><em class="st">в плане</em></li>
<li><span>Приточная или вытяжная: что выбрать</span><em class="st">в плане</em></li>
</ul><p class="mock-cap">Пример экрана, данные условные</p></div>`,
  },
];

// Посты под каждую соцсеть и недельный цикл на откликах (docs/SOCIAL-POSTS.md, разделы 1-3 и 8). Обещаем только то, что делает код:
// форматы сравниваются по переходам, а при малом их числе по просмотрам (post_results.py); отклик статей меняет очередность тем
// (article_review.topic_feedback). Названы только площадки, куда посты уходят сами. Слов «лучший движок» и обещаний роста нет.
function feedbackBlock() {
  return html`<div class="fb">
<div class="fb-copy"><p class="eyebrow eyebrow-2">Соцсети и отклик</p><h2>Не просто публикуем: учимся на откликах</h2>
<p class="lead">Движок Echo AI пишет под каждую соцсеть свой пост, раз в неделю смотрит, что сработало, и по этому выбирает, что писать дальше.</p>
<ul class="cross-list">
<li><b>Свой формат для каждой соцсети</b><span>В Telegram пишем как в канал новостей и полезных советов, без призывов купить. Во ВКонтакте другая мысль той же статьи и другой формат.</span></li>
<li><b>Каждую неделю учитываем отклик</b><span>Сравниваем форматы по переходам на сайт и просмотрам: удачный берем чаще, слабый реже. Отклик на статьи учитываем в выборе следующих тем.</span></li>
<li><b>Полный текст читают на вашем сайте</b><span>Подписчики узнают о новой статье там, где привыкли вас читать. Ссылка ведет на ваш сайт, все подробности там.</span></li>
</ul>
<p class="small faint">Вывод делаем, когда постов набралось достаточно. Пока данных мало, форматы чередуем поровну.</p></div>
<div class="fb-art"><div class="glow" aria-hidden="true"></div><div class="mock"><div class="mock-h"><b>Одна статья, два разных поста</b></div>
<div class="fb-posts">
<div class="tg"><p class="tg-h">Telegram · вопрос и ответ</p><p><b>Сколько воздуха нужно складу?</b></p><p>Объем помещения умножьте на кратность воздухообмена. Склад 1 200 м³ при кратности 1: это 1 200 м³ воздуха в час.</p><p class="tg-l">Таблица кратности для складов</p></div>
<div class="tg fb-vk"><p class="tg-h">ВКонтакте · разбор ошибки</p><p>Вентиляцию склада считают по площади, а нужно по объему. При потолке 8 метров воздуха вдвое больше, чем при 4.</p><p class="tg-l">Пример расчета: ваш-сайт.ru/blog</p></div>
</div>
<div class="fb-week"><p class="fb-week-h">Что решили по откликам на этой неделе</p>
<ul class="ml">
<li><span>Вопрос и ответ</span><em class="st st-ok">берем чаще</em></li>
<li><span>Чек-лист</span><em class="st">как раньше</em></li>
<li><span>Разбор ошибки</span><em class="st st-wait">берем реже</em></li>
</ul></div>
<p class="mock-cap">Пример, тексты и выводы условные</p></div></div>
</div>`;
}

const ROLES = [
  {
    id: 'vladelec', tab: 'Владелец бизнеса', title: 'Понятно, что происходит, без погружения в SEO',
    text: 'Вы видите темы и итог месяца одним экраном, лишние темы можно убрать. Остальное мы делаем сами.',
    points: ['План статей на месяц и что из него вышло', 'Статьи выходят сами, согласование каждой по желанию', 'Отчет простыми словами, у каждого числа источник'],
    before: 'Непонятно, советуют ли Алиса и ChatGPT вашу компанию',
    after: 'Видно, что вышло, где опубликовано и что изменилось',
  },
  {
    id: 'marketolog', tab: 'Маркетолог', title: 'Блог и каналы по плану, а не урывками',
    text: 'Статья выходит на сайте, анонс уходит в Telegram-канал. Вы проверяете, а не пишете с нуля.',
    points: ['Темы по спросу аудитории', 'Анонс со ссылкой в Telegram-канале', 'Факты только из вашего брифа'],
    before: 'Статьи неделями, Telegram молчит',
    after: 'Календарь на месяц, статьи и анонсы выходят сами',
  },
  {
    id: 'seo', tab: 'SEO-специалист', title: 'Поиск и нейросети в одном отчете, без смешивания',
    text: 'Поиск, роботы и люди считаются отдельно, чтобы визит робота не выдавали за цитирование.',
    points: ['Метрика и Вебмастер через Яндекс ID', 'Поиск, визиты роботов, переходы людей отдельно; замер цитирования в разработке', 'Без контрольного сравнения эффект не заявляем'],
    before: 'Метрика, Вебмастер и журналы роботов в разных местах',
    after: 'Один отчет, у каждого слоя свой источник и дата',
  },
];

function rolesBlock() {
  const tabs = ROLES.map((r, i) => html`<button class="tab" type="button" role="tab" id="tab-${r.id}" aria-controls="role-${r.id}" aria-selected="${i === 0 ? 'true' : 'false'}" tabindex="${i === 0 ? '0' : '-1'}">${r.tab}</button>`);
  const panels = ROLES.map((r, i) => html`<div class="role" role="tabpanel" id="role-${r.id}" aria-labelledby="tab-${r.id}"${i ? raw(' data-later') : ''}>
<div class="role-copy"><p class="role-k">${r.tab}</p><h3>${r.title}</h3><p class="muted">${r.text}</p><ul class="ticks">${r.points.map((x) => html`<li>${x}</li>`)}</ul>
<div class="ba"><div><p class="ba-h">Было</p><p>${r.before}</p></div><span class="ba-arrow" aria-hidden="true"></span><div><p class="ba-h ba-h2">С Echo AI</p><p>${r.after}</p></div></div></div>
<div class="role-shot"><div class="glow" aria-hidden="true"></div><div class="mock mock-dash"><div class="dash-top"><span><small>Статей по тарифу</small><b>20</b></span><span><small>Вышло</small><b>12</b></span><span><small>Анонсов</small><b>9</b></span></div>
<div class="dash-row"><div class="dash-card"><small>Страниц в поиске Яндекса</small><svg viewBox="0 0 200 60" aria-hidden="true"><polyline points="0,52 30,50 60,44 90,40 120,30 150,26 200,12" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"/></svg></div><div class="dash-card"><small>Цитирование в ответах ИИ</small><b class="nodata">нет данных</b></div></div>
<p class="mock-cap">Пример экрана, данные условные</p></div></div>
</div>`);
  return html`<div class="tabs tabs-right" role="tablist" aria-label="Кому подходит">${tabs}</div><div class="roles">${panels}</div>`;
}

// Кейс: только два значения «было / стало» с датами из источника. Кривых, которых нет в данных, не рисуем.
const RESULTS = [
  { big: '1 → 32', unit: 'стр.', label: 'страниц в поиске Яндекса', note: '07.10 и 02.12.2026, Вебмастер', from: 1, to: 32 },
  { big: '+46', unit: '%', label: 'показов в Google за 28 дней', note: '2 806 → 4 109, Search Console', from: 2806, to: 4109 },
  { big: '32 → 67', unit: 'в нед.', label: 'заходов робота ChatGPT-User', note: '09-15.11 и 23-29.11, журналы сервера. Это не переходы людей', from: 32, to: 67 },
  { big: '22', unit: '', label: 'перехода людей из ChatGPT', note: '10.10-29.11, Яндекс Метрика. Данных «до» нет: сайт запущен в октябре', bars: false },
];

function resultsBlock() {
  return html`<ul class="results">${RESULTS.map((r) => html`<li><div class="r-top"><b class="r-big">${r.big}<small>${r.unit}</small></b><span class="r-brand">lida-ai.ru</span></div><p class="r-l">${r.label}</p>
${r.bars !== false ? html`<div class="r-bars" aria-hidden="true"><span style="--h:${Math.max(4, Math.round((r.from / r.to) * 100))}%"><i>было</i></span><span class="now" style="--h:100%"><i>стало</i></span></div>` : html`<div class="r-bars r-none" aria-hidden="true"></div>`}
<p class="r-n">${r.note}</p></li>`)}</ul>`;
}


const FAQ = [
  ['Что такое GEO и чем оно отличается от SEO?', 'SEO помогает странице попасть в поисковую выдачу. GEO помогает сайту попасть в ответ нейросети: Алисы, ГигаЧата, ChatGPT, Claude. Нейросети отвечают по страницам, которые могут прочитать и которым доверяют, поэтому основа одна: полезные статьи с фактами, источниками и понятной структурой.'],
  ['Что входит в бесплатный аудит?', 'Проверяем доступность сайта, HTTPS, правила для поисковых роботов, карту сайта и страницы. ' + (SITE.auditApi
    ? 'Часть отчета открывается после проверки. ' + (SITE.auditConsentVersion
      ? 'Для полного отчета в PDF можно оставить телефон или имя в Telegram и дать согласие на обработку данных.'
      : 'Полный отчет пришлем бесплатно, если написать нам на почту.')
    : 'Укажите адрес сайта в форме и отправьте письмо, которое откроется: проверим сайт и ответим письмом.')],
  ['Нужна ли регистрация?', 'Для бесплатного аудита достаточно адреса сайта. Кабинет доступен клиентам Echo AI с оплаченным доступом.'],
  ['Сколько это стоит?', 'Аудит и полный отчет бесплатны. Стоимость услуг для сайта обсуждается отдельно.'],
  ['Сколько статей в месяц?', 'Столько, сколько в вашем тарифе. На сайте выходит не больше одной в день. В план входят только темы, которые прошли проверку: слабую статью ради числа не публикуем, а остаток переносим на следующий месяц.'],
  ['Кто пишет статьи?', 'Черновик готовит нейросеть по вашему брифу, затем статья проходит проверки на пользу, факты, цены и повторы. Факты берем только из брифа, цены только те, что вы внесли в анкету. Темы плана видны заранее, лишние можно отклонить. По действующему тарифу статья после проверок выходит сама, до выхода ее можно вернуть на правки или отклонить. Согласовывать каждую статью можно включить в кабинете. Статьи о медицине, праве, финансах и безопасности выходят только после вашего согласования.'],
  ['Куда публикуются статьи?', 'На ваш сайт: в WordPress и на сайты, которые лежат на GitHub, для Тильды и сайтов без такой возможности в блог на поддомене. Анонс со ссылкой автоматически уходит в ваш Telegram-канал и сообщество ВКонтакте. Другие площадки по договоренности.'],
  ['Видно ли, как я выгляжу в нейросетях против конкурентов?', 'Это разделы «Ваши конкуренты», «Доля упоминаний по нейросетям» и «Пересечение», они в разработке. Мы покажем, какие сайты нейросети цитируют по вопросам вашей ниши. Трафик конкурентов мы не видим и не обещаем.'],
  ['Вы гарантируете рост позиций или трафика?', 'Нет. Позиции, трафик и упоминания в нейросетях зависят не только от нас. Мы обещаем понятный процесс и честный замер.'],
  ['Где хранятся мои данные и доступы?', 'На сервере в России. Доступы к площадкам хранятся зашифрованными, отозвать их можно в любой момент.'],
];

// Иллюстрация в первом экране: вопрос к нейросети и источники ответа.
function heroVisual() {
  return html`<div class="hero-shot"><div class="glow glow-hero" aria-hidden="true"></div><figure class="answer" aria-label="Иллюстрация: нейросеть отвечает и ссылается на сайты">
<div class="answer-q"><span class="answer-dot" aria-hidden="true"></span>Где заказать вентиляцию для склада в Подмосковье?</div>
<div class="answer-a" aria-hidden="true"><i style="--w:92%"></i><i style="--w:78%"></i><i style="--w:85%"></i><i style="--w:54%"></i></div>
<div class="answer-src"><span class="answer-src-h">Источники</span>
<span class="src src-you">ваш-сайт.ru<b>Вы</b></span><span class="src">Конкурент 1</span><span class="src">Справочник</span></div>
<figcaption>Иллюстрация. Цель работы: чтобы ваш сайт был среди источников ответа.</figcaption>
</figure></div>`;
}

export function homePage(posts, services = []) {
  const body = html`
<section class="hero-home"><div class="wrap hero-grid">
<p class="pill">SEO и GEO для бизнеса</p>
<h1>Продвижение сайта в поиске и <span class="grad">ответах нейросетей</span></h1>
<p class="lead">Покупатели все чаще спрашивают Алису, ГигаЧат, ChatGPT и Claude. Echo AI готовит экспертные статьи для вашего сайта и Telegram-канала, публикует их и показывает, что меняется в поиске и приходят ли люди из ответов нейросетей.</p>
${auditForm('audit')}
${heroVisual()}
</div></section>

<section class="strip" aria-label="Где ищут ответы"><div class="wrap">
<p class="strip-h">Готовим сайт к ответам поиска и нейросетей</p>
<div class="marquee"><ul class="names"><li>Яндекс</li><li>Алиса</li><li>ГигаЧат</li><li>ChatGPT</li><li>Claude</li><li>DeepSeek</li><li>Perplexity</li><li>Gemini</li><li>Google</li></ul><ul class="names" aria-hidden="true"><li>Яндекс</li><li>Алиса</li><li>ГигаЧат</li><li>ChatGPT</li><li>Claude</li><li>DeepSeek</li><li>Perplexity</li><li>Gemini</li><li>Google</li></ul></div>
</div></section>

<section id="platforma" class="sec"><div class="wrap">
<div class="sec-intro"><p class="eyebrow">Видимость</p><h2>Узнайте, что формирует ответ нейросети</h2><p class="lead">Где среди ответов нейросетей вы и ваши конкуренты, и открыт ли ваш сайт для роботов.</p></div>
${featureSwitch('platforma', 'Возможности видимости', PLATFORM)}
</div></section>

<section id="peresechenie" class="sec sec-cross"><div class="wrap">
${crossBlock()}
</div></section>

<section id="kontent" class="sec sec-alt"><div class="wrap">
<div class="sec-intro"><p class="eyebrow eyebrow-2">Контент</p><h2>Знайте, что делать дальше</h2><p class="lead">Статьи по спросу и анонсы в каналы по плану месяца, лишние темы можно убрать. Каждая публикация привязана к плану и замеру.</p></div>
${featureSwitch('kontent', 'Возможности контента', CONTENT, { reverse: true })}
<div class="chan-strip"><p>Куда уходят статьи и анонсы. Автоматически: сайт, блог на поддомене, Telegram и ВКонтакте. Другие площадки по договоренности</p><ul><li>Ваш сайт</li><li>Блог на поддомене</li><li>Telegram</li><li>ВКонтакте</li><li>Другие площадки</li></ul></div>
</div></section>

<section id="otkliki" class="sec"><div class="wrap">
${feedbackBlock()}
</div></section>

<section id="kak-rabotaet" class="sec sec-how"><div class="wrap">
${howBlock()}
</div></section>

<section id="google" class="sec"><div class="wrap narrow">
<header class="sec-head"><p class="eyebrow">Подключение Google</p><h2>Search Console: числа только читаем</h2><p class="muted">Подключение необязательно: работа начинается и без него. Яндекс Вебмастер и Метрика подключаются так же, по желанию.</p></header>
<ul class="check">
<li><b>Что подключаем.</b> Google Search Console: показы, клики и позиции вашего сайта в Google.</li>
<li><b>Какой доступ.</b> Числа только читаем (webmasters.readonly). Добавить ваш сайт в Search Console и подтвердить его можем, только если об этом сказано у кнопки подключения и вы согласились (webmasters и siteverification.verify_only). Другие сайты, пользователей и настройки не меняем, ничего не удаляем. Вход в кабинет через Google мы не делаем, имя, почту и профиль Google не запрашиваем.</li>
<li><b>Зачем нужны данные.</b> Чтобы показывать в кабинете и отчете, как сайт выглядит в поиске Google, с источником и датой у каждого числа, и подсказывать, какие страницы исправить и на какие поставить ссылки, каких страниц нет в поиске и почему, а если Google взял мало страниц сайта или последних статей, то и приостанавливать выпуск новых статей. С вашего отдельного разрешения по этим данным сами улучшаем заголовки слабых страниц и возвращаем прежние, если стало хуже. Больше ни для чего данные Google мы не используем.</li>
<li><b>Как отключить.</b> В кабинете, «Настройки», кнопка «Отключить Google»: мы стираем токены и отзываем доступ у Google. Если разрешение в аккаунте Google может быть нужно другому сайту в Echo AI, мы его оставляем, чтобы тот сайт не отключился. Если доступ дан по ссылке, без кабинета, мы стираем токены у себя, а разрешение убираете вы. Отозвать доступ можно и самому на <a href="https://myaccount.google.com/permissions" rel="noopener">myaccount.google.com/permissions</a>.</li>
</ul>
<p class="small faint">Использование и передача информации, полученной от Google API, соответствует <a href="https://developers.google.com/terms/api-services-user-data-policy" rel="noopener">Политике в отношении пользовательских данных в сервисах Google API</a>, включая требования Limited Use. Подробнее: <a href="/politika-konfidencialnosti/#dannye-google">политика конфиденциальности</a>.</p>
</div></section>

<section id="dlya-kogo" class="sec sec-alt"><div class="wrap">
<div class="sec-intro sec-intro-row"><h2>Кто пользуется Echo AI</h2></div>
${rolesBlock()}
</div></section>

<section id="rezultaty" class="sec"><div class="wrap">
<header class="sec-head"><p class="eyebrow">Кейс</p><h2>Проверили на собственном сайте</h2><p class="muted">lida-ai.ru, проект основателя Echo AI, а не клиент. Данные на ${SITE.caseDate}, контрольной группы нет, поэтому эффект сервиса не заявляем.</p></header>
${resultsBlock()}
<p class="center"><a class="link-arrow" href="/kejs/lida/">Весь кейс с источниками и оговорками</a></p>
</div></section>

${servicesBlock(services)}

<section id="ceny" class="sec"><div class="wrap">
<header class="sec-head"><p class="eyebrow">Цены</p><h2>Цену называем после аудита</h2><p class="muted">Стоимость зависит от сайта и каналов. Сначала бесплатный аудит, потом предложение.</p></header>
<div class="plans">
<div class="plan"><p class="plan-k">Аудит</p><p class="plan-p">Бесплатно</p><ul class="ticks"><li>Проверка сайта снаружи, без доступов</li><li>Что мешает поиску и роботам</li><li>Как подключить публикацию</li></ul><a class="btn btn-ghost" href="#audit">Получить аудит</a></div>
<div class="plan plan-main"><p class="plan-k">Статьи и каналы</p><p class="plan-p">После аудита</p><ul class="ticks"><li>Статьи на сайте, число в месяц по тарифу</li><li>Анонсы в вашем Telegram-канале и сообществе ВКонтакте, другие площадки по договоренности</li><li>Правки и отказ до выхода, согласование каждой статьи по желанию</li><li>Отчет с источником у каждого числа</li></ul><a class="btn btn-accent" href="#audit">Начать с бесплатного аудита</a></div>
</div>
</div></section>

<section class="sec sec-alt"><div class="wrap narrow">
<header class="sec-head"><p class="eyebrow">Честно</p><h2>Чего мы не обещаем</h2></header>
<ul class="nopes">
<li>Позиции в поиске, трафик, заявки и упоминания в нейросетях.</li>
<li>Вывод об эффекте без контрольного сравнения.</li>
<li>Данные о трафике конкурентов: видим только, кого цитируют нейросети по вашим вопросам.</li>
</ul>
</div></section>

<section id="voprosy" class="sec"><div class="wrap narrow">
<header class="sec-head"><p class="eyebrow">Вопросы</p><h2>Частые вопросы</h2></header>
<div class="faq">
${FAQ.map(([q, a]) => html`<details><summary>${q}</summary><p>${a}</p></details>`)}
</div>
</div></section>

${posts.length ? html`<section class="sec sec-alt"><div class="wrap">
<header class="sec-head"><p class="eyebrow">Блог</p><h2>Статьи о поиске и нейросетях</h2></header>
${blogTeaser(posts)}
<p class="center"><a class="link-arrow" href="/blog/">Все статьи</a></p>
</div></section>` : ''}

<section class="sec cta-final"><div class="glow glow-cta" aria-hidden="true"></div><div class="wrap narrow center">
<h2>Узнайте, видят ли ваш сайт поиск и нейросети</h2>
<p class="lead">${SITE.auditApi ? 'Введите адрес сайта: часть отчета увидите сразу.' : 'Укажите адрес сайта: проверим и ответим письмом.'}</p>
${auditForm('audit-2')}
</div></section>
${leadDialog()}`;
  return {
    path: '/',
    title: 'SEO и продвижение в нейросетях для бизнеса | Echo AI',
    // Превью ссылки в мессенджерах без SEO-терминов (формулировка владельца 09.12).
    ogTitle: 'Станьте брендом, который видит даже ИИ',
    description: 'Продвижение сайта в Яндексе, Google и ответах нейросетей: готовим и публикуем статьи, показываем результат с источниками. Бесплатный аудит сайта.',
    body,
    nav: '',
    scripts: ['/site.js'],
    ld: [
      { '@type': 'WebPage', '@id': abs('/#page'), url: abs('/'), name: 'Echo AI', isPartOf: { '@id': abs('/#site') }, inLanguage: 'ru' },
      { '@type': 'Service', '@id': abs('/#service'), name: 'SEO и продвижение сайта в ответах нейросетей', serviceType: 'SEO и GEO', provider: { '@id': abs('/#org') }, areaServed: 'RU', url: abs('/') },
      { '@type': 'FAQPage', '@id': abs('/#voprosy'), mainEntity: FAQ.map(([q, a]) => ({ '@type': 'Question', name: q, acceptedAnswer: { '@type': 'Answer', text: a } })) },
    ],
  };
}
