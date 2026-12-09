// Главная echo-ai.tech: лендинг. Стиль по образцу AthenaHQ, тексты и данные свои.
// Правила: чужих логотипов, отзывов и цифр нет; все картинки экранов подписаны как примеры;
// то, чего еще нет в продукте, помечено «в разработке».
import { SITE } from '../config.mjs';
import { html, raw } from './html.mjs';
import { abs } from './layout.mjs';

function blogTeaser(posts) {
  return html`<ul class="cards">${posts.slice(0, 3).map((p) => html`<li class="card"><a class="card-t" href="/blog/${p.slug}/">${p.title}</a><p class="muted small">${p.description}</p><p class="small faint"><time datetime="${p.date}">${p.dateRu}</time></p></li>`)}</ul>`;
}

// Форма бесплатного аудита. Поля без name: без скрипта браузер ничего не отправит, кнопка ведет в «Контакты».
// Скрипт /site.js проверяет почту, просит сайт для личной почты и отправляет заявку только на SITE.auditEndpoint.
function auditForm(id) {
  const consent = SITE.auditConsent
    ? html`${SITE.auditConsent}`
    : html`Согласен на обработку почты для отправки аудита. <mark class="todo">Текст согласия готовит юрист</mark>`;
  return html`<form class="audit" id="${id}" action="/kontakty/" method="get" data-endpoint="${SITE.auditEndpoint}" data-mail="${SITE.contact.email}">
<div class="audit-row">
<label class="sr" for="${id}-email">Корпоративная почта</label>
<input id="${id}-email" data-f="email" type="email" inputmode="email" autocomplete="email" required placeholder="Корпоративная почта">
<button class="btn btn-accent btn-lg" type="submit">Получить бесплатный аудит</button>
</div>
<div class="audit-site" hidden>
<label for="${id}-site">Это личная почта. Какой сайт проверить?</label>
<input id="${id}-site" data-f="site" type="text" inputmode="url" autocomplete="url" placeholder="vash-sait.ru">
</div>
<label class="audit-consent"><input type="checkbox" data-f="consent" required> <span>${consent} · <a href="/politika-konfidencialnosti/">Политика</a></span></label>
<p class="audit-note small">Аудит придет на эту почту. Сайт берем из домена почты, поэтому нужна рабочая почта компании.</p>
<p class="audit-msg" role="status" aria-live="polite"></p>
</form>`;
}

// Значки: простые линии, currentColor.
const ICON = {
  sources: '<path d="M12 3l9 16H3z"/><path d="M12 10v4M12 17v.5"/>',
  flow: '<path d="M3 7h4c6 0 6 10 12 10h2M3 17h4c2.5 0 3.7-1.8 4.8-4M21 7h-2c-2.4 0-3.6 1.4-4.6 3.2"/><path d="M18 4l3 3-3 3"/>',
  robot: '<circle cx="12" cy="12" r="8.5"/><path d="M8.5 12.5l2.3 2.3 4.7-5"/>',
  write: '<path d="M4 20l4-1 11-11-3-3L5 16z"/><path d="M14 6l3 3"/>',
  channel: '<path d="M21 4L3 11l6 2 2 6 3-4 4 3z"/><path d="M9 13l12-9"/>',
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
function sankey() {
  const left = [
    { name: 'ваш-сайт.ru', you: true }, { name: 'konkurent.ru' }, { name: 'spravochnik.ru' },
    { name: 'dzen.ru' }, { name: 'otzyvy.ru' }, { name: 'vc.ru' },
  ];
  const right = ['Алиса', 'ГигаЧат', 'ChatGPT', 'DeepSeek'];
  // [источник, нейросеть, толщина]
  const links = [[0, 0, 7], [0, 2, 4], [1, 0, 10], [1, 1, 8], [1, 2, 9], [2, 0, 9], [2, 1, 6], [2, 3, 5], [3, 0, 8], [3, 1, 7], [4, 2, 6], [4, 3, 6], [5, 2, 7], [5, 3, 4]];
  const ly = (i) => 34 + i * 52;
  const ry = (j) => 60 + j * 72;
  const paths = links.map(([a, b, w]) => {
    const y1 = ly(a); const y2 = ry(b);
    const cls = left[a].you ? 'sk-you' : 'sk';
    return `<path class="${cls}" d="M150 ${y1} C 260 ${y1}, 300 ${y2}, 410 ${y2}" stroke-width="${w}"/>`;
  }).join('');
  const lnodes = left.map((n, i) => `<rect x="142" y="${ly(i) - 14}" width="8" height="28" rx="3" class="${n.you ? 'nd-you' : 'nd'}"/><text x="132" y="${ly(i) + 5}" text-anchor="end" class="${n.you ? 'tx-you' : 'tx'}">${n.name}</text>`).join('');
  const rnodes = right.map((n, j) => `<rect x="410" y="${ry(j) - 22}" width="8" height="44" rx="3" class="nd-ai"/><text x="430" y="${ry(j) + 5}" class="tx-ai">${n}</text>`).join('');
  return raw(`<svg class="sankey" viewBox="0 0 540 330" role="img" aria-label="Иллюстрация: какие сайты попадают в ответы каких нейросетей">${paths}${lnodes}${rnodes}</svg>`);
}

const PLATFORM = [
  {
    id: 'istochniki', icon: 'sources', soon: true, title: 'Источники ответов',
    text: 'Какие сайты нейросети цитируют по вопросам вашей ниши: вы, конкуренты, справочники.',
    screen: html`<div class="mock"><div class="mock-h"><b>Источники</b><span>вопросы ниши · 14 дней</span></div>
<table class="mt"><thead><tr><th>#</th><th>Сайт</th><th>Кто</th><th>Доля цитирований</th></tr></thead><tbody>
<tr><td>1</td><td>spravochnik.ru</td><td><i class="tag">сторонний</i></td><td><span class="mbar" style="--w:78%"></span></td></tr>
<tr><td>2</td><td>konkurent.ru</td><td><i class="tag tag-c">конкурент</i></td><td><span class="mbar" style="--w:61%"></span></td></tr>
<tr><td>3</td><td>dzen.ru</td><td><i class="tag">сторонний</i></td><td><span class="mbar" style="--w:44%"></span></td></tr>
<tr class="you"><td>4</td><td>ваш-сайт.ru</td><td><i class="tag tag-y">вы</i></td><td><span class="mbar mbar-y" style="--w:22%"></span></td></tr>
<tr><td>5</td><td>otzyvy.ru</td><td><i class="tag">сторонний</i></td><td><span class="mbar" style="--w:18%"></span></td></tr>
</tbody></table>
<div class="callout">Вы только на 4-м месте из 5 источников</div>
<p class="mock-cap">Пример экрана, данные условные. Раздел в разработке.</p></div>`,
  },
  {
    id: 'peresechenie', icon: 'flow', soon: true, title: 'Пересечение источников и нейросетей',
    text: 'Какой сайт попадает в ответы какой нейросети. Видно, где вас уже читают и куда идти дальше.',
    screen: html`<div class="mock"><div class="mock-h"><b>Пересечение</b><span>сайты → нейросети</span></div>${sankey()}<p class="mock-cap">Пример экрана, данные условные. Раздел в разработке.</p></div>`,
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
    text: 'Темы из реальных запросов вашей аудитории. Факты только из вашего брифа, цены только из вашего файла цен.',
    screen: html`<div class="mock mock-doc"><span class="ready">Готово к проверке</span>
<div class="doc"><p class="doc-k">Статья · вентиляция для склада</p><h4>Как рассчитать воздухообмен на складе: таблица и пример</h4>
<p>Расчет начинается с объема помещения и кратности воздухообмена. Ниже таблица для складов разной высоты и пример для помещения 1 200 м³.</p>
<div class="doc-t"><span></span><span></span><span></span><span></span><span></span><span></span></div>
<div class="doc-act"><b class="a-ok">Принять</b><b>Правки</b><b>Отклонить</b></div></div>
<p class="mock-cap">Пример экрана, текст условный</p></div>`,
  },
  {
    id: 'kanaly', icon: 'channel', title: 'Анонсы в каналы',
    text: 'После выхода статьи анонс со ссылкой уходит в ваши каналы. Telegram уже автоматически, ВКонтакте, MAX и Одноклассники подключаем, в Дзен, VC.ru и на другие площадки пока публикуем вручную.',
    screen: html`<div class="mock mock-doc"><span class="ready">Вышла на сайте</span>
<div class="tg"><p class="tg-h">Telegram · канал компании</p><p>Сколько воздуха нужно складу на 1 200 м³? Собрали таблицу кратности и пример расчета, чтобы прикинуть мощность до звонка инженеру.</p><p class="tg-l">ваш-сайт.ru/blog/vozduhoobmen-sklad</p></div>
<ul class="chans"><li><b>Telegram</b><em class="st st-ok">автоматически</em></li><li><b>ВКонтакте</b><em class="st st-wait">подключаем</em></li><li><b>MAX</b><em class="st st-wait">подключаем</em></li><li><b>Одноклассники</b><em class="st st-wait">подключаем</em></li><li><b>Дзен</b><em class="st">вручную</em></li><li><b>VC.ru</b><em class="st">вручную</em></li><li><b>Другие площадки</b><em class="st">по договоренности</em></li></ul>
<p class="mock-cap">Пример экрана, текст условный</p></div>`,
  },
  {
    id: 'plan', icon: 'check', title: 'План и согласование',
    text: 'Число статей в месяц задает ваш тариф. Если полезных тем меньше, статей будет меньше. Каждую вы принимаете, правите или отклоняете.',
    screen: html`<div class="mock"><div class="mock-h"><b>Декабрь</b><span>12 из 20 по тарифу</span></div><div class="pbar"><i style="--w:60%"></i></div>
<ul class="ml">
<li><span>Как выбрать вентиляцию для склада</span><em class="st st-ok">вышла · Telegram</em></li>
<li><span>Расчет воздухообмена: таблица</span><em class="st st-wait">на согласовании</em></li>
<li><span>Сколько стоит монтаж: из чего цена</span><em class="st">в плане</em></li>
<li><span>Приточная или вытяжная: что выбрать</span><em class="st">в плане</em></li>
</ul><p class="mock-cap">Пример экрана, данные условные</p></div>`,
  },
];

const ROLES = [
  {
    id: 'vladelec', tab: 'Владелец бизнеса', title: 'Понятно, что происходит, без погружения в SEO',
    text: 'Вы согласуете темы и видите итог месяца одним экраном. Остальное мы делаем сами.',
    points: ['План статей на месяц и что из него вышло', 'Согласование статьи в одно нажатие', 'Отчет простыми словами, у каждого числа источник'],
    before: 'Непонятно, советуют ли Алиса и ChatGPT вашу компанию',
    after: 'Видно, что вышло, где опубликовано и что изменилось',
  },
  {
    id: 'marketolog', tab: 'Маркетолог', title: 'Блог и каналы по плану, а не урывками',
    text: 'Статья выходит на сайте, анонс уходит в каналы. Вы проверяете, а не пишете с нуля.',
    points: ['Темы по спросу аудитории', 'Анонс со ссылкой для каждого канала', 'Факты только из вашего брифа'],
    before: 'Статьи неделями, Telegram молчит, Дзен заброшен',
    after: 'Календарь на месяц, статьи и анонсы готовы к согласованию',
  },
  {
    id: 'seo', tab: 'SEO-специалист', title: 'Поиск и нейросети в одном отчете, без смешивания',
    text: 'Четыре слоя метрик отдельно, чтобы визит робота не выдавали за цитирование.',
    points: ['Метрика и Вебмастер через Яндекс ID', 'Поиск, роботы, цитирование, переходы людей отдельно', 'Без контрольного сравнения эффект не заявляем'],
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

const NICHES = [
  ['Производство и оборудование', 'Расчеты, таблицы подбора, сравнения моделей'],
  ['Строительство и ремонт', 'Сметы, сроки, материалы, ответы на частые вопросы'],
  ['Мебель и интерьер на заказ', 'Материалы, размеры, из чего складывается цена'],
  ['Услуги для бизнеса', 'Как устроена услуга, чек-листы, примеры документов'],
  ['Интернет-магазины', 'Гиды по выбору, сравнения, уход и совместимость'],
  ['Медицина, право, финансы', 'Только с проверкой специалистом с вашей стороны'],
];

const FAQ = [
  ['Что такое GEO и чем оно отличается от SEO?', 'SEO помогает странице попасть в поисковую выдачу. GEO помогает сайту попасть в ответ нейросети: Алисы, ГигаЧата, ChatGPT. Нейросети отвечают по страницам, которые могут прочитать и которым доверяют, поэтому основа одна: полезные статьи с фактами, источниками и понятной структурой.'],
  ['Что входит в бесплатный аудит?', 'Проверка того, что видно снаружи: доступность и HTTPS, robots.txt и метатеги, карта сайта, Яндекс Метрика, движок сайта и способ публикации. Аудит придет на почту, которую вы укажете.'],
  ['Почему нужна корпоративная почта?', 'По домену почты мы понимаем, какой сайт проверить, и отправляем аудит человеку из компании. С личной почтой форма попросит адрес сайта.'],
  ['Сколько это стоит?', 'Стоимость зависит от сайта и каналов, поэтому называем ее после бесплатного аудита. До этого вы ничего не платите.'],
  ['Сколько статей в месяц?', 'Столько, сколько в вашем тарифе. В план входят только темы, которые прошли проверку: слабую статью ради числа не публикуем.'],
  ['Кто пишет статьи?', 'Черновик готовит нейросеть по вашему брифу, затем статья проходит проверки на пользу, факты, цены и повторы. Факты берем только из брифа, цены только из вашего файла цен. Публикуется только то, что вы согласовали.'],
  ['Куда публикуются статьи?', 'На ваш сайт: WordPress напрямую, для Тильды и сайтов без такой возможности на блог на поддомене. Анонсы идут в Telegram, ВКонтакте, MAX, Одноклассники, Дзен, VC.ru и на другие площадки. Telegram уже работает автоматически, ВКонтакте, MAX и Одноклассники подключаем, в Дзен и VC.ru пока публикуем вручную.'],
  ['Видно ли, как я выгляжу в нейросетях против конкурентов?', 'Это раздел «Источники» и «Пересечение», он в разработке. Мы покажем, какие сайты нейросети цитируют по вопросам вашей ниши. Трафик конкурентов мы не видим и не обещаем.'],
  ['Вы гарантируете рост позиций или трафика?', 'Нет. Позиции, трафик и упоминания в нейросетях зависят не только от нас. Мы обещаем понятный процесс и честный замер.'],
  ['Где хранятся мои данные и доступы?', 'На сервере в России. Доступы к площадкам хранятся зашифрованными, отозвать их можно в любой момент.'],
];

// Иллюстрация в первом экране: вопрос к нейросети и источники ответа.
function heroVisual() {
  return html`<div class="hero-shot"><div class="glow glow-hero" aria-hidden="true"></div><figure class="answer" aria-label="Иллюстрация: нейросеть отвечает и ссылается на сайты">
<div class="answer-q"><span class="answer-dot" aria-hidden="true"></span>Где заказать вентиляцию для склада в Подмосковье?</div>
<div class="answer-a" aria-hidden="true"><i style="--w:92%"></i><i style="--w:78%"></i><i style="--w:85%"></i><i style="--w:54%"></i></div>
<div class="answer-src"><span class="answer-src-h">Источники</span>
<span class="src src-you">ваш-сайт.ru<b>Вы</b></span><span class="src">konkurent.ru</span><span class="src">spravochnik.ru</span></div>
<figcaption>Иллюстрация. Цель работы: чтобы ваш сайт был среди источников ответа.</figcaption>
</figure></div>`;
}

export function homePage(posts) {
  const body = html`
<section class="hero-home"><div class="wrap hero-grid">
<p class="pill">SEO и GEO для бизнеса · сервис запускается, набираем первых клиентов</p>
<h1>Станьте брендом, которому <span class="grad">доверяет ИИ</span></h1>
<p class="lead">Покупатели все чаще спрашивают Алису, ГигаЧат и ChatGPT. Echo AI готовит экспертные статьи для вашего сайта и каналов, публикует их и показывает, видят ли вас поиск и нейросети.</p>
${auditForm('audit')}
${heroVisual()}
</div></section>

<section class="strip" aria-label="Где ищут ответы"><div class="wrap">
<p class="strip-h">Готовим сайт к ответам поиска и нейросетей</p>
<ul class="names"><li>Яндекс</li><li>Алиса</li><li>ГигаЧат</li><li>ChatGPT</li><li>DeepSeek</li><li>Perplexity</li><li>Google</li></ul>
</div></section>

<section id="platforma" class="sec"><div class="wrap">
<div class="sec-intro"><p class="eyebrow">Видимость</p><h2>Узнайте, что формирует ответ нейросети</h2><p class="lead">Какие сайты нейросети берут за источник, где среди них вы и конкуренты, и открыт ли ваш сайт для роботов.</p></div>
${featureSwitch('platforma', 'Возможности видимости', PLATFORM)}
</div></section>

<section id="kontent" class="sec sec-alt"><div class="wrap">
<div class="sec-intro"><p class="eyebrow eyebrow-2">Контент</p><h2>Знайте, что делать дальше</h2><p class="lead">Статьи по спросу, анонсы в каналы и ваше согласование. Каждая публикация привязана к плану и замеру.</p></div>
${featureSwitch('kontent', 'Возможности контента', CONTENT, { reverse: true })}
<div class="chan-strip"><p>Куда уходят статьи и анонсы. Автоматически сейчас: сайт и Telegram, остальные по готовности или вручную</p><ul><li>Ваш сайт</li><li>Блог на поддомене</li><li>Telegram</li><li>ВКонтакте</li><li>MAX</li><li>Одноклассники</li><li>Дзен</li><li>VC.ru</li><li>Другие площадки</li></ul></div>
</div></section>

<section id="kak-rabotaet" class="sec"><div class="wrap">
<header class="sec-head"><p class="eyebrow">Как это работает</p><h2>Проверить, подключить, опубликовать, измерить</h2><p class="muted">Сервис запускается: с первыми клиентами часть подключений делаем вместе, вручную.</p></header>
<ol class="flow">
<li><h3>Бесплатный аудит</h3><p>Вы оставляете рабочую почту. Мы проверяем сайт снаружи и присылаем аудит на эту почту.</p></li>
<li><h3>Подключение</h3><p>Вход через Яндекс ID дает чтение Метрики и Вебмастера. Сайт: WordPress напрямую, Тильда и другие через блог на поддомене. Каналы: Telegram сейчас, остальные по готовности или вручную.</p></li>
<li><h3>Статьи и анонсы</h3><p>План месяца по тарифу, согласование каждой статьи, публикация по календарю и анонсы в ваши каналы.</p></li>
<li><h3>Отчет</h3><p>Что изменилось и откуда каждое число. Нет данных, значит так и пишем.</p></li>
</ol>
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

<section id="otrasli" class="sec sec-alt"><div class="wrap">
<header class="sec-head"><p class="eyebrow">Отрасли</p><h2>Для бизнеса, которому есть что объяснить</h2><p class="muted">Лучше всего работает там, где клиенту нужно разобраться перед покупкой.</p></header>
<ul class="niches">${NICHES.map(([t, d]) => html`<li><h3>${t}</h3><p>${d}</p></li>`)}</ul>
</div></section>

<section id="ceny" class="sec"><div class="wrap">
<header class="sec-head"><p class="eyebrow">Цены</p><h2>Цену называем после аудита</h2><p class="muted">Стоимость зависит от сайта и каналов. Сначала бесплатный аудит, потом предложение.</p></header>
<div class="plans">
<div class="plan"><p class="plan-k">Аудит</p><p class="plan-p">Бесплатно</p><ul class="ticks"><li>Проверка сайта снаружи, без доступов</li><li>Что мешает поиску и роботам</li><li>Как подключить публикацию</li></ul><a class="btn btn-ghost" href="#audit">Получить аудит</a></div>
<div class="plan plan-main"><p class="plan-k">Статьи и каналы</p><p class="plan-p">После аудита</p><ul class="ticks"><li>Статьи на сайте, число в месяц по тарифу</li><li>Анонсы в каналы: Telegram сейчас, ВКонтакте, MAX, Одноклассники по готовности, Дзен и VC.ru вручную</li><li>Согласование каждой статьи в кабинете</li><li>Отчет с источником у каждого числа</li></ul><a class="btn btn-accent" href="#audit">Начать с бесплатного аудита</a></div>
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
<p class="lead">Бесплатный аудит придет на рабочую почту.</p>
${auditForm('audit-2')}
</div></section>`;
  return {
    path: '/',
    title: 'GEO и SEO: станьте брендом, которому доверяет ИИ | Echo AI',
    description: 'Echo AI готовит и публикует экспертные статьи для сайта и каналов бизнеса и показывает, видят ли вас поиск и нейросети. Бесплатный аудит на рабочую почту.',
    body,
    nav: '',
    scripts: ['/site.js'],
    ld: [
      { '@type': 'WebPage', '@id': abs('/#page'), url: abs('/'), name: 'Echo AI', isPartOf: { '@id': abs('/#site') }, inLanguage: 'ru' },
      { '@type': 'FAQPage', '@id': abs('/#voprosy'), mainEntity: FAQ.map(([q, a]) => ({ '@type': 'Question', name: q, acceptedAnswer: { '@type': 'Answer', text: a } })) },
    ],
  };
}
