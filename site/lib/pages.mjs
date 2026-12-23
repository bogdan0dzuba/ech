import { SITE } from '../config.mjs';
import { html, raw } from './html.mjs';
import { abs } from './layout.mjs';
import { googlePolicy } from './google-policy.mjs';

function contactLinks() {
  const items = [];
  if (SITE.contact.email) items.push(html`<li>Почта: <a href="mailto:${SITE.contact.email}">${SITE.contact.email}</a></li>`);
  if (SITE.contact.telegram) items.push(html`<li>Telegram: <a href="${SITE.contact.telegram}" rel="noopener">${SITE.contact.telegram.replace(/^https?:\/\//, '')}</a></li>`);
  if (!items.length) return html`<p class="notice">Адрес для связи публикуется перед открытием сайта. Пока прием заявок не подключен, сообщения и контакты через сайт не принимаются. Какие данные собирают журналы сервера${SITE.metrikaId ? ' и Яндекс Метрика' : ''}, описано в <a href="/politika-konfidencialnosti/">политике конфиденциальности</a>.</p>`;
  return html`<ul class="plain">${items}</ul>`;
}

export { homePage } from './home.mjs';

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
<li>Это собственный проект основателя. Объем 394 статьи за два месяца отличается от предложения клиентам (число статей по тарифу).</li>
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
<h1>Личный кабинет клиента</h1>
<p class="lead">В кабинете вы заполняете бриф, подключаете площадки и аналитику, читаете статьи до выхода и смотрите отчет. Кабинет открывается на отдельном адресе.</p>
<p class="actions"><a class="btn" href="${SITE.appUrl}">Войти в кабинет</a><a class="btn btn-ghost" href="/demo/">Посмотреть демо на вымышленной компании</a></p>
</div></section>
<section class="sec"><div class="wrap prose">
<h2>Что есть в кабинете</h2>
<ul class="check">
<li>бриф: контакты, сайт и каналы, правила бренда, факты и ограничения;</li>
<li>подключение площадок для автоматической публикации, с возможностью отозвать доступ;</li>
<li>подключение Google Search Console и Google Analytics 4 по желанию (числа только читаем, сайт в Search Console добавляем с вашего согласия) и отключение одной кнопкой;</li>
<li>просмотр статей до выхода, согласование по желанию и календарь публикаций;</li>
<li>отчет с четырьмя слоями метрик, источником и датой у каждого числа.</li>
</ul>
<p>Как мы работаем с данными Google: <a href="/politika-konfidencialnosti/#dannye-google">политика конфиденциальности</a>.</p>
<p class="muted">Нужна помощь со входом или хотите стать клиентом: <a href="/kontakty/">напишите нам</a>.</p>
</div></section>`;
  return {
    path: '/kabinet/',
    title: 'Личный кабинет Echo AI: вход для клиентов | Echo AI',
    description: 'Личный кабинет клиента Echo AI: бриф, подключение площадок и Google Search Console с GA4, просмотр статей до выхода и отчеты.',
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
    lastmod: '2026-12-18',
    title: 'Контакты Echo AI: как связаться с сервисом SEO и GEO',
    description: 'Контакты Echo AI: связь по почте или в Telegram. Бесплатный аудит сайта, запуск для сайта или канала, вопросы по кейсу и методу измерения.',
    body,
    nav: '',
    breadcrumbs: [{ name: 'Главная', path: '/' }, { name: 'Контакты', path: '/kontakty/' }],
    ld: [{ '@type': 'ContactPage', url: abs('/kontakty/'), name: 'Контакты Echo AI', isPartOf: { '@id': abs('/#site') }, inLanguage: 'ru' }],
  };
}

export function privacyPage() {
  const { operator, email } = SITE.legal;
  const mail = raw(`<a href="mailto:${email}">${email}</a>`);
  const body = html`
<article class="wrap prose">
<nav class="crumbs" aria-label="Хлебные крошки"><a href="/">Главная</a> / Политика конфиденциальности</nav>
<h1>Политика конфиденциальности</h1>
<p class="muted small">Редакция от 23.12.2026.</p>
<h2>Кто обрабатывает данные</h2>
<p>Данные посетителей сайта echo-ai.tech и клиентов сервиса Echo AI обрабатывает ${operator}. Почта для обращений: ${mail}.</p>
<h2>Какие данные и зачем</h2>
<ul class="check">
<li><b>Технические данные посещения:</b> адрес в сети, тип браузера, страницы и время. Журналы сервера нужны для безопасности и работы сайта.</li>
${SITE.metrikaId ? raw('<li><b>Яндекс Метрика</b> (с Вебвизором): файлы cookie и данные о поведении на сайте, включая записи действий на странице (движение курсора, прокрутка, клики). Поля с контактами и нажатия клавиш не записываются. Данные получает Яндекс. Нужна, чтобы понимать, какие страницы читают и где посетителю неудобно. Отключить cookie можно в настройках браузера.</li>') : ''}
<li><b>Письмо нам:</b> адрес и текст письма, чтобы ответить.</li>
<li><b>Форма бесплатного аудита:</b> ${SITE.auditPrivacy ? raw(SITE.auditPrivacy) : 'адрес сайта и адрес в сети при запросе нужны, чтобы проверить сайт, показать отчет и ограничить частоту проверок. Номера телефонов форма пока не собирает.'}</li>
</ul>
<h2>Где хранятся данные</h2>
<p>На сервере в России${SITE.metrikaId ? ', кроме данных Яндекс Метрики: их хранит Яндекс' : ''}. В зарубежные сервисы персональные данные посетителей не передаются.</p>
<h2>Сроки и ваши права</h2>
<p>Письма храним, пока идет переписка, затем удаляем по вашему запросу или через разумный срок после ее окончания. Вы можете запросить сведения о ваших данных, их исправление или удаление, написав на ${mail}.</p>
<h2>Данные клиентов сервиса</h2>
<p>Для входа в кабинет и работы с вами мы обрабатываем почту или логин и номер аккаунта Яндекса, имя, роль в проекте, время входа, сведения о компании и контакты из анкеты, доступы к сервисам, которые вы подключили. Они нужны, чтобы заключить и исполнить договор (<a href="/oferta/">оферта</a>). Хранятся на сервере в России, доступы зашифрованы. Подключенный доступ можно отключить в кабинете, а удаление проекта запросить там же («Настройки», «Удаление данных») или письмом на ${mail}.</p>
${googlePolicy(email)}
</article>`;
  return {
    path: '/politika-konfidencialnosti/',
    lastmod: '2026-12-23',
    title: 'Политика конфиденциальности сайта echo-ai.tech | Echo AI',
    description: 'Какие данные обрабатывает Echo AI: журналы сервера, Яндекс Метрика, письма, данные клиентов и Google. Где они хранятся и как их удалить.',
    body,
    nav: '',
    breadcrumbs: [{ name: 'Главная', path: '/' }, { name: 'Политика конфиденциальности', path: '/politika-konfidencialnosti/' }],
  };
}

// Согласие на обработку персональных данных для формы аудита: отдельный документ (152-ФЗ с 01.09.2025).
// Страница есть только когда текст заполнен в config.mjs.
export function consentPage() {
  if (!SITE.auditConsent) return null;
  return {
    path: '/soglasie/',
    noindex: true,
    title: 'Согласие на обработку персональных данных | Echo AI',
    description: 'Согласие на обработку номера телефона для получения полного отчета бесплатного аудита сайта Echo AI.',
    body: html`<section class="sec"><div class="wrap narrow prose">
<h1>Согласие на обработку персональных данных</h1>
<p class="muted small">Версия от ${SITE.auditConsentVersion}</p>
${raw(SITE.auditConsent)}
</div></section>`,
    breadcrumbs: [{ name: 'Главная', path: '/' }, { name: 'Согласие на обработку персональных данных', path: '/soglasie/' }],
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
