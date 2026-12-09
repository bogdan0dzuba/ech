import { SITE } from '../config.mjs';
import { html, raw } from './html.mjs';
import { abs } from './layout.mjs';

function contactLinks() {
  const items = [];
  if (SITE.contact.email) items.push(html`<li>Почта: <a href="mailto:${SITE.contact.email}">${SITE.contact.email}</a></li>`);
  if (SITE.contact.telegram) items.push(html`<li>Telegram: <a href="${SITE.contact.telegram}" rel="noopener">${SITE.contact.telegram.replace(/^https?:\/\//, '')}</a></li>`);
  if (!items.length) return html`<p class="notice">Адрес для связи публикуется перед открытием сайта. Пока прием заявок не подключен, сайт данные не собирает.</p>`;
  return html`<ul class="plain">${items}</ul>`;
}

function blogTeaser(posts) {
  if (!posts.length) {
    return html`<p class="muted">Первые статьи готовим. Здесь появятся разборы с таблицами, расчетами и шаблонами, у каждого факта будет источник и дата.</p>`;
  }
  return html`<ul class="cards">${posts.slice(0, 3).map((p) => html`<li class="card"><a class="card-t" href="/blog/${p.slug}/">${p.title}</a><p class="muted small">${p.description}</p><p class="small faint"><time datetime="${p.date}">${p.dateRu}</time></p></li>`)}</ul>`;
}

// Форма бесплатного аудита. Работает и без скрипта: без него кнопка ведет на почту (если она задана).
// Скрипт /site.js проверяет почту, просит сайт для личной почты и отправляет заявку только на SITE.auditEndpoint.
function auditForm(id) {
  // Без скрипта полей без name браузер не отправляет: кнопка просто ведет в «Контакты». Данные уходят только скриптом.
  const consent = SITE.auditConsent
    ? html`${SITE.auditConsent}`
    : html`Согласен на обработку почты для отправки аудита. <mark class="todo">Текст согласия готовит юрист</mark>`;
  return html`<form class="audit" id="${id}" action="/kontakty/" method="get" data-endpoint="${SITE.auditEndpoint}" data-mail="${SITE.contact.email}">
<div class="audit-row">
<label class="sr" for="${id}-email">Корпоративная почта</label>
<input id="${id}-email" data-f="email" type="email" inputmode="email" autocomplete="email" required placeholder="Корпоративная почта">
<button class="btn btn-lg" type="submit">Получить бесплатный аудит</button>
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

// Шаги «Как это работает»: вкладки с упрощенной картинкой экрана. Все данные на картинках примерные и так подписаны.
const STEPS = [
  {
    id: 'proverit', tab: 'Проверить', title: 'Бесплатный аудит на рабочую почту',
    text: 'Вы оставляете почту компании. Мы проверяем сайт снаружи, без доступов, и присылаем аудит на эту почту.',
    screen: html`<div class="scr-h"><span>Аудит</span><b>ваш-сайт.ru</b></div>
<ul class="scr-list">
<li><span>Сайт открывается, HTTPS</span><em class="st st-ok">в порядке</em></li>
<li><span>robots.txt и метатеги</span><em class="st st-ok">не закрыт</em></li>
<li><span>Карта сайта</span><em class="st st-bad">не найдена</em></li>
<li><span>Яндекс Метрика</span><em class="st st-ok">стоит</em></li>
<li><span>Движок сайта</span><em class="st">WordPress</em></li>
</ul>`,
  },
  {
    id: 'podklyuchit', tab: 'Подключить', title: 'Подключение без паролей от сайта',
    text: 'Вход через Яндекс ID дает доступ на чтение к Метрике и Вебмастеру. Сайт на WordPress подключается напрямую, для Тильды и других делаем блог на поддомене.',
    screen: html`<div class="scr-h"><span>Подключения</span><b>ваш-сайт.ru</b></div>
<ul class="scr-list">
<li><span>Яндекс ID: Метрика и Вебмастер</span><em class="st st-ok">подключено</em></li>
<li><span>Сайт на WordPress</span><em class="st st-ok">подключено</em></li>
<li><span>Telegram-канал</span><em class="st st-wait">ждет бота-админа</em></li>
<li><span>Дзен</span><em class="st">вручную</em></li>
</ul>`,
  },
  {
    id: 'opublikovat', tab: 'Опубликовать', title: 'План месяца и согласование каждой статьи',
    text: 'До 30 статей в месяц, обычно не больше одной в день. Вы принимаете, правите или отклоняете статью, она выходит на сайте, анонс уходит в каналы.',
    screen: html`<div class="scr-h"><span>Статьи</span><b>Декабрь: 12 из 30</b></div>
<div class="scr-bar"><i style="--w:40%"></i></div>
<ul class="scr-list">
<li><span>Как выбрать вентиляцию для склада</span><em class="st st-ok">вышла · Telegram</em></li>
<li><span>Расчет воздухообмена: таблица</span><em class="st st-wait">на согласовании</em></li>
<li><span>Сколько стоит монтаж: из чего цена</span><em class="st">в плане</em></li>
</ul>`,
  },
  {
    id: 'izmerit', tab: 'Измерить', title: 'Отчет, где у каждого числа источник',
    text: 'Поиск, визиты роботов нейросетей, цитирование и переходы людей идут отдельно. Нет данных, значит так и пишем.',
    screen: html`<div class="scr-h"><span>Отчет</span><b>за 28 дней</b></div>
<ul class="scr-list">
<li><span>Страниц в поиске Яндекса</span><em class="st">Вебмастер</em></li>
<li><span>Визиты роботов нейросетей</span><em class="st">журналы сервера</em></li>
<li><span>Цитирование в ответах ИИ</span><em class="st st-wait">нет данных</em></li>
<li><span>Переходы людей из нейросетей</span><em class="st">Метрика</em></li>
</ul>`,
  },
];

function stepsBlock() {
  const tabs = STEPS.map((st, i) => html`<button class="tab" type="button" role="tab" id="tab-${st.id}" aria-controls="step-${st.id}" aria-selected="${i === 0 ? 'true' : 'false'}" tabindex="${i === 0 ? '0' : '-1'}"><span class="tab-n">${i + 1}</span>${st.tab}</button>`);
  const panels = STEPS.map((st, i) => html`<div class="step" role="tabpanel" id="step-${st.id}" aria-labelledby="tab-${st.id}">
<div class="step-copy"><p class="eyebrow">Шаг ${i + 1} · ${st.tab}</p><h3>${st.title}</h3><p class="muted">${st.text}</p></div>
<figure class="scr" aria-label="Пример экрана: ${st.tab}">${st.screen}<figcaption>Пример экрана, данные условные</figcaption></figure>
</div>`);
  return html`<div class="tabs" role="tablist" aria-label="Шаги работы">${tabs}</div><div class="roles">${panels}</div>`;
}

const ROLES = [
  {
    id: 'vladelec', tab: 'Владелец бизнеса', title: 'Понятно, что происходит, без погружения в SEO',
    text: 'Вы согласуете темы и видите итог месяца одним экраном. Остальное мы делаем сами.',
    points: ['План статей на месяц и что из него уже вышло', 'Согласование статьи в одно нажатие: принять, правки, отклонить', 'Отчет простыми словами, у каждого числа источник и дата'],
    before: 'Непонятно, советуют ли Алиса и ChatGPT вашу компанию и что с этим делать.',
    after: 'Видно, что вышло, где опубликовано и какие числа изменились. Нет данных значит «нет данных», а не ноль.',
  },
  {
    id: 'marketolog', tab: 'Маркетолог', title: 'Блог и каналы ведутся по плану, а не урывками',
    text: 'Статья выходит на сайте, анонс уходит в каналы. Вы проверяете, а не пишете с нуля.',
    points: ['Темы по спросу аудитории, а не по вдохновению', 'Короткий анонс со ссылкой на статью для каждого канала', 'Факты только из вашего брифа, цены только из вашего файла цен'],
    before: 'Статьи пишутся неделями, Telegram молчит, Дзен заброшен.',
    after: 'Календарь публикаций на месяц, статьи и анонсы готовы к согласованию.',
  },
  {
    id: 'seo', tab: 'SEO-специалист', title: 'Поиск и нейросети в одной таблице, но без смешивания',
    text: 'Четыре слоя метрик идут отдельно, чтобы визит робота не выдавали за цитирование.',
    points: ['Метрика и Вебмастер подключаются входом через Яндекс ID', 'Видимость в поиске, визиты роботов, цитирование и переходы людей отдельно', 'Без контрольного сравнения эффект не заявляем'],
    before: 'Метрика, Вебмастер и журналы роботов в разных местах, ответы нейросетей никто не замеряет.',
    after: 'Один отчет, где у каждого слоя свой источник, дата и оговорки.',
  },
];

function rolesBlock() {
  const tabs = ROLES.map((r, i) => html`<button class="tab" type="button" role="tab" id="tab-${r.id}" aria-controls="role-${r.id}" aria-selected="${i === 0 ? 'true' : 'false'}" tabindex="${i === 0 ? '0' : '-1'}">${r.tab}</button>`);
  const panels = ROLES.map((r) => html`<div class="role" role="tabpanel" id="role-${r.id}" aria-labelledby="tab-${r.id}">
<div class="role-copy"><p class="eyebrow">${r.tab}</p><h3>${r.title}</h3><p class="muted">${r.text}</p><ul class="ticks">${r.points.map((x) => html`<li>${x}</li>`)}</ul></div>
<div class="ba"><div class="ba-col ba-before"><p class="ba-h">До</p><p>${r.before}</p></div><div class="ba-col ba-after"><p class="ba-h">С Echo AI</p><p>${r.after}</p></div></div>
</div>`);
  return html`<div class="tabs" role="tablist" aria-label="Кому подходит">${tabs}</div><div class="roles">${panels}</div>`;
}

const FAQ = [
  ['Что такое GEO и чем оно отличается от SEO?', 'SEO помогает странице попасть в поисковую выдачу. GEO помогает сайту попасть в ответ нейросети: Алисы, ГигаЧата, ChatGPT. Нейросети отвечают по страницам, которые могут прочитать и которым доверяют, поэтому основа одна: полезные статьи с фактами, источниками и понятной структурой.'],
  ['Что входит в бесплатный аудит?', 'Проверка того, что видно снаружи: доступность и HTTPS, robots.txt и метатеги, карта сайта, Яндекс Метрика, движок сайта и способ публикации. Аудит придет на почту, которую вы укажете.'],
  ['Почему нужна корпоративная почта?', 'По домену почты мы понимаем, какой сайт проверить, и отправляем аудит человеку из компании. С личной почтой форма попросит адрес сайта.'],
  ['Кто пишет статьи?', 'Черновик готовит нейросеть по вашему брифу, затем статья проходит проверки на пользу, факты, цены и повторы. Факты берем только из брифа, цены только из вашего файла цен. Публикуется только то, что вы согласовали.'],
  ['Куда публикуются статьи?', 'На ваш сайт: WordPress напрямую, для Тильды и сайтов без такой возможности на блог на поддомене. Анонсы в Telegram автоматически, ВКонтакте и MAX готовим, Дзен пока вручную.'],
  ['Сколько статей в месяц?', 'До 30, обычно не больше одной в день. В план входят только темы, которые прошли проверку: если полезных тем меньше, статей будет меньше.'],
  ['Вы гарантируете рост позиций или трафика?', 'Нет. Позиции, трафик и упоминания в нейросетях зависят не только от нас. Мы обещаем понятный процесс и честный замер.'],
  ['Где хранятся мои данные и доступы?', 'На сервере в России. Доступы к площадкам хранятся зашифрованными, отозвать их можно в любой момент.'],
];

// Иллюстрация в первом экране: вопрос к нейросети и источники ответа. Своя, простая, без чужих данных.
function heroVisual() {
  return html`<figure class="answer" aria-label="Иллюстрация: нейросеть отвечает и ссылается на сайты">
<div class="answer-q"><span class="answer-dot" aria-hidden="true"></span>Где заказать вентиляцию для склада в Подмосковье?</div>
<div class="answer-a" aria-hidden="true"><i style="--w:92%"></i><i style="--w:78%"></i><i style="--w:85%"></i><i style="--w:54%"></i></div>
<div class="answer-src"><span class="answer-src-h">Источники</span>
<span class="src src-you">ваш-сайт.ru<b>Вы</b></span><span class="src">konkurent.ru</span><span class="src">spravochnik.ru</span></div>
<figcaption>Иллюстрация. Цель работы: чтобы ваш сайт был среди источников ответа.</figcaption>
</figure>`;
}

export function homePage(posts) {
  const body = html`
<section class="hero hero-home"><div class="wrap hero-grid">
<p class="pill">SEO и GEO для бизнеса · сервис запускается, набираем первых клиентов</p>
<h1>Станьте брендом, которому доверяет ИИ</h1>
<p class="lead">Покупатели все чаще спрашивают Алису, ГигаЧат и ChatGPT. Echo AI готовит экспертные статьи для вашего сайта и каналов, публикует их и показывает, видят ли вас поиск и нейросети.</p>
${auditForm('audit')}
${heroVisual()}
</div></section>

<section class="strip" aria-label="Где ищут ответы"><div class="wrap">
<p class="strip-h">Готовим сайт к ответам поиска и нейросетей</p>
<ul class="names"><li>Яндекс</li><li>Алиса</li><li>ГигаЧат</li><li>ChatGPT</li><li>DeepSeek</li><li>Perplexity</li><li>Google</li></ul>
</div></section>

<section id="kak-rabotaet" class="sec"><div class="wrap">
<header class="sec-head"><p class="eyebrow">Как это работает</p><h2>Проверить, подключить, опубликовать, измерить</h2><p class="muted">Четыре шага от почты до отчета. Сервис запускается: с первыми клиентами часть подключений делаем вместе, вручную.</p></header>
${stepsBlock()}
</div></section>

<section class="sec sec-alt" id="audit-sostav"><div class="wrap split">
<div><p class="eyebrow">Бесплатный аудит</p><h2>Что проверим в первом аудите</h2><p class="muted">Только то, что видно снаружи, без доступов к вашим аккаунтам. Чего не узнать без доступа, так и напишем.</p></div>
<ul class="ticks ticks-lg">
<li>Открывается ли сайт, есть ли HTTPS и лишние редиректы</li>
<li>Не закрыт ли сайт от поиска в robots.txt и метатегах</li>
<li>Есть ли карта сайта и находят ли ее роботы</li>
<li>Стоит ли на сайте Яндекс Метрика</li>
<li>На чем сделан сайт и как к нему подключить публикацию</li>
</ul>
</div></section>

<section id="dlya-kogo" class="sec"><div class="wrap">
<header class="sec-head"><p class="eyebrow">Для кого</p><h2>Кто пользуется Echo AI</h2></header>
${rolesBlock()}
</div></section>

<section id="chto-vhodit" class="sec sec-alt"><div class="wrap">
<header class="sec-head"><p class="eyebrow">Что входит</p><h2>Статьи, каналы и замер в одном кабинете</h2></header>
<ul class="feats">
<li><h3>Статьи на сайте</h3><p>До 30 в месяц. Выходят только те, что прошли проверку на пользу и факты. Слабую статью ради числа не публикуем.</p></li>
<li><h3>Анонсы в каналы</h3><p>Короткий анонс со ссылкой на статью. Telegram автоматически, ВКонтакте и MAX готовим, Дзен пока вручную.</p></li>
<li><h3>Подключение Яндекса</h3><p>Один вход через Яндекс ID дает доступ на чтение к Метрике и Вебмастеру. Паролей от сайта не просим.</p></li>
<li><h3>Отчет с источниками</h3><p>Поиск, визиты роботов нейросетей, цитирование и переходы людей отдельно. У каждого числа источник и дата.</p></li>
<li><h3>Контроль у вас</h3><p>Согласование каждой статьи. Пауза публикаций и отзыв доступа в любой момент.</p></li>
<li><h3>Данные в России</h3><p>Сервер в России, доступы к площадкам хранятся зашифрованными.</p></li>
</ul>
<p class="small muted center feats-note">Кабинет и подключения запускаются по очереди. Что уже работает для вашего сайта, скажем после аудита.</p>
</div></section>

<section class="sec"><div class="wrap">
<header class="sec-head"><p class="eyebrow">Кейс</p><h2>Проверили на собственном сайте</h2><p class="muted">lida-ai.ru, проект основателя Echo AI, а не клиент. Данные на ${SITE.caseDate}, контрольной группы нет.</p></header>
<ul class="bignums">
<li><b>394</b><span>статьи за два месяца с запуска в октябре 2026</span></li>
<li><b>4 109</b><span>показов в Google за 28 дней против 2 806 в прошлые 28</span></li>
<li><b>1 → 32</b><span>страницы в поиске Яндекса, 07.10 и 02.12</span></li>
<li><b>22</b><span>перехода людей из ChatGPT с 10.10 по 29.11</span></li>
</ul>
<p class="center"><a class="link-arrow" href="/kejs/lida/">Весь кейс с источниками и оговорками</a></p>
</div></section>

<section class="sec sec-alt"><div class="wrap narrow">
<header class="sec-head"><p class="eyebrow">Честно</p><h2>Чего мы не обещаем</h2></header>
<ul class="nopes">
<li>Позиции в поиске, трафик, заявки и упоминания в нейросетях.</li>
<li>Вывод об эффекте без контрольного сравнения.</li>
<li>Публикацию там, где нет разрешенного способа автоматической публикации.</li>
</ul>
</div></section>

<section id="voprosy" class="sec"><div class="wrap narrow">
<header class="sec-head"><p class="eyebrow">Вопросы</p><h2>Частые вопросы</h2></header>
<div class="faq">
${FAQ.map(([q, a]) => html`<details><summary>${q}</summary><p>${a}</p></details>`)}
</div>
</div></section>

${posts.length ? html`<section class="sec"><div class="wrap">
<header class="sec-head"><p class="eyebrow">Блог</p><h2>Статьи о поиске и нейросетях</h2></header>
${blogTeaser(posts)}
<p class="center"><a class="link-arrow" href="/blog/">Все статьи</a></p>
</div></section>` : ''}

<section class="sec cta-final"><div class="wrap narrow center">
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

export function casePage() {
  const body = html`
<article class="wrap prose">
<nav class="crumbs" aria-label="Хлебные крошки"><a href="/">Главная</a> / Кейс</nav>
<h1>Кейс lida-ai.ru: новый сайт за два месяца в поиске и в нейросетях</h1>
<p class="lead">Это собственный проект основателя Echo AI, а не клиентский заказ. Данные на ${SITE.caseDate}. У каждого числа указан источник.</p>

<h2>Что за сайт</h2>
<p>Lida: B2B-сервис поиска клиентов по почте. Сайт запущен с нуля в октябре 2026, первые статьи вышли 05.10. Статьи отвечают на вопросы, которые клиенты сервиса задают в поиске.</p>

<h2>Цифры</h2>
<div class="tablewrap"><table>
<thead><tr><th>Показатель</th><th>Значение</th><th>Источник и дата</th></tr></thead>
<tbody>
<tr><td>Статей на сайте</td><td class="num">394</td><td>Сайт и карта сайта, 04.12.2026</td></tr>
<tr><td>Показы в Google за 28 дней 05.11 по 02.12</td><td class="num">4 109 (в прошлые 28 дней 2 806, рост 46%)</td><td>Google Search Console API, финальные данные</td></tr>
<tr><td>Страницы в поиске Яндекса</td><td class="num">1 на 07.10, 32 на 02.12</td><td>Яндекс Вебмастер API</td></tr>
<tr><td>Заходы робота ChatGPT-User в неделю</td><td class="num">32 за 09-15.11, 67 за 23-29.11</td><td>Журналы веб-сервера (сохранились с 07.11)</td></tr>
<tr><td>Переходы людей по ссылке из ChatGPT</td><td class="num">22 с 10.10 по 29.11</td><td>Яндекс Метрика</td></tr>
<tr><td>Обращения роботов OAI-SearchBot и PerplexityBot в неделю</td><td class="num">279 за 09-15.11, 329 за 30.11-04.12 (неделя неполная)</td><td>Журналы веб-сервера</td></tr>
</tbody></table></div>

<h2>Как читать эти числа</h2>
<ul class="check">
<li><b>Заход робота ChatGPT-User</b> значит: человек задал вопрос, и ChatGPT сходил на сайт за ответом. Это не переход человека и не цитирование. Переходов людей из ChatGPT за тот же период было 22.</li>
<li><b>Показ в Google</b> значит, что сайт попал в выдачу по запросу человека. Рост показов мы не приписываем росту кликов.</li>
<li>Учтены только роботы, подтвержденные по сетям их владельцев.</li>
</ul>

<h2>Оговорки</h2>
<ul class="check">
<li>Это собственный проект основателя. Объем 394 статьи за два месяца отличается от предложения клиентам (до 30 статей в месяц).</li>
<li>Контрольной группы нет, поэтому вывод об эффекте сервиса сделать нельзя. Кейс показывает, что новый сайт с большим числом статей попадает в индекс и читается роботами нейросетей, и показывает, как мы это измеряем.</li>
<li>Позиции и трафик в будущем мы не обещаем.</li>
</ul>

<h2>Что смотреть дальше</h2>
<p>Так выглядит личный кабинет, в котором клиент видит такие же числа с источниками: <a href="/demo/">демо кабинета</a> на вымышленной компании. Статьи о методе будут в <a href="/blog/">блоге</a>.</p>
</article>`;
  return {
    path: '/kejs/lida/',
    title: 'Кейс lida-ai.ru: новый сайт в поиске и нейросетях | Echo AI',
    description: 'Кейс собственного сайта основателя: 394 статьи за два месяца, показы в Google, страницы в Яндексе, заходы роботов нейросетей. Источники, даты и оговорки.',
    body,
    nav: '/kejs/lida/',
    breadcrumbs: [{ name: 'Главная', path: '/' }, { name: 'Кейс lida-ai.ru', path: '/kejs/lida/' }],
    ld: [{ '@type': 'WebPage', url: abs('/kejs/lida/'), name: 'Кейс lida-ai.ru', isPartOf: { '@id': abs('/#site') }, inLanguage: 'ru', dateModified: '2026-12-04' }],
  };
}

export function cabinetPage() {
  const body = html`
<section class="hero hero-small"><div class="wrap">
<p class="chip chip-warn">Скоро</p>
<h1>Личный кабинет клиента</h1>
<p class="lead">Кабинет находится в разработке. Вход для клиентов откроется на отдельном адресе, пока войти нельзя.</p>
<p class="actions"><button class="btn" type="button" disabled aria-disabled="true">Войти (скоро)</button><a class="btn btn-ghost" href="/demo/">Посмотреть демо на вымышленной компании</a></p>
</div></section>
<section class="sec"><div class="wrap prose">
<h2>Что будет в кабинете</h2>
<p>Это планы, а не готовые функции:</p>
<ul class="check">
<li>бриф: контакты, сайт и каналы, правила бренда, факты и ограничения;</li>
<li>подключение площадок для автоматической публикации, с возможностью отозвать доступ;</li>
<li>согласование статей и календарь публикаций;</li>
<li>отчет с четырьмя слоями метрик, источником и датой у каждого числа.</li>
</ul>
<p class="muted">Хотите попасть в первые клиенты: <a href="/kontakty/">напишите нам</a>.</p>
</div></section>`;
  return {
    path: '/kabinet/',
    title: 'Личный кабинет Echo AI: вход откроется скоро | Echo AI',
    description: 'Личный кабинет клиента Echo AI находится в разработке: бриф, подключение площадок, согласование статей и отчеты. Пока доступно демо на вымышленной компании.',
    body,
    nav: '',
    noindex: true,
    breadcrumbs: [{ name: 'Главная', path: '/' }, { name: 'Личный кабинет', path: '/kabinet/' }],
  };
}

export function contactsPage() {
  const body = html`
<article class="wrap prose">
<nav class="crumbs" aria-label="Хлебные крошки"><a href="/">Главная</a> / Контакты</nav>
<h1>Контакты Echo AI</h1>
<p class="lead">Напишите нам напрямую, ответим по существу. Бесплатный аудит можно заказать <a href="/#audit">формой на главной</a>.</p>
${contactLinks()}
<h2>Оператор сайта</h2>
<p>${SITE.operator ? html`${SITE.operator}${SITE.operatorInn ? `, ИНН ${SITE.operatorInn}` : ''}` : 'Реквизиты оператора публикуются перед открытием сайта для поисковых систем.'}</p>
<h2>О чем можно написать</h2>
<ul class="check"><li>запуск для вашего сайта или канала;</li><li>вопрос по кейсу или по методу измерения;</li><li>замечание к статье в блоге.</li></ul>
<p class="muted small">Данные из письма используются только для ответа. Подробнее в <a href="/politika-konfidencialnosti/">политике конфиденциальности</a>.</p>
</article>`;
  return {
    path: '/kontakty/',
    title: 'Контакты Echo AI: как связаться с сервисом SEO и GEO',
    description: 'Контакты Echo AI: связь по почте или в Telegram. Бесплатный аудит сайта, запуск для сайта или канала, вопросы по кейсу и методу измерения.',
    body,
    nav: '',
    breadcrumbs: [{ name: 'Главная', path: '/' }, { name: 'Контакты', path: '/kontakty/' }],
    ld: [{ '@type': 'ContactPage', url: abs('/kontakty/'), name: 'Контакты Echo AI', isPartOf: { '@id': abs('/#site') }, inLanguage: 'ru' }],
  };
}

export function privacyPage() {
  const op = SITE.operator ? `${SITE.operator}${SITE.operatorInn ? `, ИНН ${SITE.operatorInn}` : ''}` : 'оператор, реквизиты которого будут указаны перед открытием сайта для поисковых систем';
  const body = html`
<article class="wrap prose">
<nav class="crumbs" aria-label="Хлебные крошки"><a href="/">Главная</a> / Политика конфиденциальности</nav>
<h1>Политика конфиденциальности</h1>
<p class="muted small">Редакция от 08.12.2026. Черновик до проверки юристом.</p>
<h2>Кто обрабатывает данные</h2>
<p>Данные посетителей сайта echo-ai.tech обрабатывает ${op}.</p>
<h2>Какие данные и зачем</h2>
<ul class="check">
<li><b>Технические данные посещения:</b> адрес в сети, тип браузера, страницы и время. Журналы сервера нужны для безопасности и работы сайта.</li>
<li><b>Яндекс Метрика</b> (после подключения): файлы cookie и данные о поведении на сайте. Нужна, чтобы понимать, какие страницы читают. Отключить cookie можно в настройках браузера.</li>
<li><b>Письмо нам:</b> адрес и текст письма, чтобы ответить.</li>
<li><b>Форма бесплатного аудита:</b> ${SITE.auditEndpoint ? raw(SITE.auditPrivacy) : 'прием заявок еще не подключен, форма ничего не отправляет и не сохраняет.'}</li>
</ul>
<h2>Где хранятся данные</h2>
<p>На сервере в России. В зарубежные сервисы персональные данные посетителей не передаются.</p>
<h2>Сроки и ваши права</h2>
<p>Письма храним, пока идет переписка, затем удаляем по вашему запросу или через разумный срок после ее окончания. Вы можете запросить сведения о ваших данных, их исправление или удаление, написав по адресу из раздела <a href="/kontakty/">«Контакты»</a>.</p>
<h2>Данные клиентов сервиса</h2>
<p>Личный кабинет находится в разработке. Условия обработки данных клиентов, доступов к площадкам и согласия будут опубликованы до его запуска.</p>
</article>`;
  return {
    path: '/politika-konfidencialnosti/',
    title: 'Политика конфиденциальности сайта echo-ai.tech | Echo AI',
    description: 'Какие данные обрабатывает сайт echo-ai.tech: журналы сервера, Яндекс Метрика и письма. Где хранятся данные и как их удалить.',
    body,
    nav: '',
    breadcrumbs: [{ name: 'Главная', path: '/' }, { name: 'Политика конфиденциальности', path: '/politika-konfidencialnosti/' }],
  };
}

export function notFoundPage() {
  return {
    path: '/404.html',
    title: 'Страница не найдена | Echo AI',
    description: 'Такой страницы нет. Вернитесь на главную или откройте блог.',
    body: html`<section class="hero hero-small"><div class="wrap"><h1>Страница не найдена</h1><p class="lead">Проверьте адрес или начните с главной.</p><p class="actions"><a class="btn" href="/">На главную</a><a class="btn btn-ghost" href="/blog/">Блог</a></p></div></section>`,
    noindex: true,
  };
}
