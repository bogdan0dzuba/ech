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
<p class="lead">В кабинете вы заполняете бриф, подключаете площадки и аналитику, согласуете статьи и смотрите отчет. Кабинет открывается на отдельном адресе.</p>
<p class="actions"><a class="btn" href="${SITE.appUrl}">Войти в кабинет</a><a class="btn btn-ghost" href="/demo/">Посмотреть демо на вымышленной компании</a></p>
</div></section>
<section class="sec"><div class="wrap prose">
<h2>Что есть в кабинете</h2>
<ul class="check">
<li>бриф: контакты, сайт и каналы, правила бренда, факты и ограничения;</li>
<li>подключение площадок для автоматической публикации, с возможностью отозвать доступ;</li>
<li>подключение Google Search Console и Google Analytics 4 (только чтение, по желанию) и отключение одной кнопкой;</li>
<li>согласование статей и календарь публикаций;</li>
<li>отчет с четырьмя слоями метрик, источником и датой у каждого числа.</li>
</ul>
<p>Как мы работаем с данными Google: <a href="/politika-konfidencialnosti/">политика конфиденциальности</a>.</p>
<p class="muted">Нужна помощь со входом или хотите стать клиентом: <a href="/kontakty/">напишите нам</a>.</p>
</div></section>`;
  return {
    path: '/kabinet/',
    title: 'Личный кабинет Echo AI: вход для клиентов | Echo AI',
    description: 'Личный кабинет клиента Echo AI: бриф, подключение площадок и Google Search Console с GA4 (только чтение), согласование статей и отчеты.',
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
<p class="muted small">Редакция от 15.12.2026.</p>
<h2>Кто обрабатывает данные</h2>
<p>Данные посетителей сайта echo-ai.tech обрабатывает ${op}.</p>
<h2>Какие данные и зачем</h2>
<ul class="check">
<li><b>Технические данные посещения:</b> адрес в сети, тип браузера, страницы и время. Журналы сервера нужны для безопасности и работы сайта.</li>
<li><b>Яндекс Метрика</b> (после подключения): файлы cookie и данные о поведении на сайте. Нужна, чтобы понимать, какие страницы читают. Отключить cookie можно в настройках браузера.</li>
<li><b>Письмо нам:</b> адрес и текст письма, чтобы ответить.</li>
<li><b>Форма бесплатного аудита:</b> ${SITE.auditPrivacy ? raw(SITE.auditPrivacy) : 'адрес сайта и адрес в сети при запросе нужны, чтобы проверить сайт, показать отчет и ограничить частоту проверок. Контакты (Telegram или телефон) форма пока не собирает.'}</li>
</ul>
<h2>Где хранятся данные</h2>
<p>На сервере в России. Персональные данные посетителей сайта в зарубежные сервисы не передаются. Исключение: если вы сами подключили Google в кабинете, данные Google обрабатываются так, как описано в разделе «Данные Google» ниже.</p>
<h2>Сроки и ваши права</h2>
<p>Письма храним, пока идет переписка, затем удаляем по вашему запросу или через разумный срок после ее окончания. Вы можете запросить сведения о ваших данных, их исправление или удаление, написав по адресу из раздела <a href="/kontakty/">«Контакты»</a>.</p>
<h2>Данные клиентов сервиса</h2>
<p>Личный кабинет работает на отдельном адресе. Доступы к площадкам клиент выдает сам и может отозвать в кабинете. Полные условия обработки данных клиентов и согласие публикуются до заключения договора. Данные, которые вы получаете от Google, описаны в разделе ниже.</p>
<h2 id="dannye-google">Данные Google (Search Console и Google Analytics 4)</h2>
<p>Подключение Google необязательно: работа с Echo AI начинается и без него. Если вы подключили Google в кабинете, Echo AI получает доступ только на чтение к вашим данным Search Console и Google Analytics 4. Вход в кабинет через Google мы не делаем и не запрашиваем ваше имя, адрес почты и профиль Google.</p>
<p><b>Какие права мы запрашиваем.</b> <code>https://www.googleapis.com/auth/webmasters.readonly</code> (чтение данных Search Console) и <code>https://www.googleapis.com/auth/analytics.readonly</code> (чтение данных Google Analytics). Можно выдать одно из двух: тогда мы читаем данные только того сервиса, на который выдано право.</p>
<p><b>Что мы читаем у Google.</b></p>
<ul class="check">
<li>Список ваших сайтов в Search Console и уровень ваших прав на каждый; список аккаунтов и ресурсов Google Analytics 4 с их названиями, адреса и идентификаторы измерений (G-…) веб-потоков ресурсов. Это нужно, чтобы вы выбрали сайт и ресурс, которые относятся к вашему сайту. Списки показываются только вам и не сохраняются.</li>
<li>По выбранному сайту Search Console: суммарные показы, клики, CTR и среднюю позицию в Google за 28 дней. По выбранному ресурсу GA4: число сеансов и пользователей за 28 дней. Это итоговые числа по сайту, без поисковых запросов и сведений об отдельных посетителях. Числа читаются раз в сутки. По каждой статье, которую мы опубликовали на вашем сайте, мы читаем те же показатели Search Console для адреса этой страницы за 7 и 28 дней до выхода статьи и после выхода, чтобы показать вам, как идет страница. Других страниц сайта мы не читаем.</li>
<li>Раз в сутки проверка, что доступ работает: один запрос на чтение по каждому выданному праву (список сайтов Search Console, один элемент списка аккаунтов GA4). Из ответа сохраняется только итог: работает доступ или нет.</li>
</ul>
<p><b>Что мы храним.</b></p>
<ul class="check">
<li>Токен доступа и токен обновления, выданные Google, список выданных прав, срок действия токена, состояние подключения (работает, нужно действие, отключено), результат и время последней проверки.</li>
<li>Ваш выбор: адрес сайта в Search Console и номер ресурса GA4.</li>
<li>Последние полученные числа: по одной записи для Search Console и для GA4, с периодом, датой получения и кодом ошибки, если чтение не удалось. Новые числа заменяют прежние, историю чисел по сайту мы не храним, в исходный срез показателей «до и после» числа Google не записываются. Числа по статьям: для каждой статьи, опубликованной через Echo AI, четыре записи Search Console (7 и 28 дней до выхода и после), каждая с периодом и датой получения; запись делается один раз, когда период закончился, и потом не меняется.</li>
</ul>
<p><b>Зачем.</b> Только чтобы показать вам в кабинете, какие сайт и ресурс подключены, показатели вашего сайта из Google на странице «Здоровье сайта» и показатели каждой опубликованной через Echo AI статьи до и после выхода на странице «Вышедшие материалы» с указанием источника, периода и даты, и сообщить вам, если подключение требует действия (например, подключить Google заново). Числа Google не складываются с данными Яндекса, не используются для написания статей, в плане оптимизации сайта и в уведомлениях и не передаются в нейросети. Ни для чего другого данные Google мы не используем.</p>
<p><b>Где и как хранится.</b> На сервере в России. Токены хранятся в зашифрованном виде (AES-256-GCM), ключ шифрования лежит отдельно от базы и не входит в ее резервные копии. Токен привязан к вашему клиенту и не используется для другого клиента. Резервные копии базы шифруются и хранятся до 56 дней. [Владелец: подтвердить, что хранилище резервных копий находится в России.]</p>
<p><b>Сколько храним.</b> Токены хранятся, пока подключение действует. Если Google отклонил токен или нужно переподключиться, подключение остается в состоянии «нужно действие», и токены хранятся, пока вы не отключите Google или пока не будут удалены данные клиента. Выбранные сайт и ресурс, последние полученные числа и числа по статьям хранятся, пока подключение действует, и стираются сразу при отключении Google (числа по статье также при удалении публикации или данных клиента). В резервных копиях данные остаются до 56 дней после удаления из базы.</p>
<p><b>Как отключить и удалить.</b> В кабинете: «Настройки», карточка «Google: Search Console и GA4», кнопка «Отключить Google» и подтверждение «Да, отключить». Токены стираются у нас сразу, и мы просим Google отозвать доступ. Если Google не подтвердил отзыв, кабинет подскажет проверить доступы в вашем аккаунте. Вместе с токенами сразу стираются полученные числа Google и выбранные сайт и ресурс; числа больше не собираются. В базе остаются только отметка «отключено» с датой, список прав, которые были выданы, и результат и время последней проверки: они удаляются вместе с данными клиента. Отозвать доступ можно и самостоятельно: <a href="https://myaccount.google.com/permissions" rel="noopener">myaccount.google.com/permissions</a>. Удалить аккаунт и все данные, включая данные Google, владелец аккаунта может заявкой в кабинете («Настройки», карточка «Удаление данных») или письмом на адрес из раздела <a href="/kontakty/">«Контакты»</a>. Ответим не позже чем через 10 рабочих дней, а данные удалим не позже чем через 30 дней с даты получения заявки.</p>
<p><b>Передача и доступ людей.</b> Данные Google мы не продаем и никому не передаем, кроме случаев, когда этого требует закон (по запросу суда или уполномоченного государственного органа в случаях и порядке, установленных законодательством Российской Федерации), не используем для рекламы, не передаем поставщикам моделей и нейросетей и не используем для создания, улучшения или обучения моделей искусственного интеллекта и машинного обучения. Сотрудники Echo AI не читают данные Google, полученные от вас, кроме случаев: вы явно согласились на просмотр конкретных данных; это нужно для безопасности (например, расследование сбоя или злоупотребления); этого требует закон; данные агрегированы и обезличены для внутренних операций. Режим «поддержка» работает только на чтение и показывает сотруднику лишь состояние подключения, выданные права и выбранные вами сайт и ресурс; чисел и списков из Google он не показывает; причина входа и каждый запрос записываются в журнал.</p>
<p><b>Если правила изменятся.</b> Прежде чем использовать данные Google по-новому, мы обновим эту политику, сообщим об этом в кабинете и попросим ваше согласие. [Владелец: подтвердить это обязательство, его требуют правила Google.]</p>
<p><b>Соответствие правилам Google.</b> Использование и передача Echo AI в любое другое приложение информации, полученной от Google API, соответствует <a href="https://developers.google.com/terms/api-services-user-data-policy" rel="noopener">Политике в отношении пользовательских данных в сервисах Google API</a> (Google API Services User Data Policy), включая требования Limited Use.</p>
<p>Ниже тот же раздел на английском языке для удобства. При расхождении действует русский текст.</p>
<section lang="en" aria-labelledby="google-user-data">
<h2 id="google-user-data">Google user data (English version of the section above)</h2>
<p>This English version is provided for convenience. If it differs from the Russian text, the Russian text prevails.</p>
<p>Connecting Google is optional: Echo AI works without it. If you connect Google in the dashboard, Echo AI gets read-only access to your Search Console and Google Analytics 4 data. We do not offer sign-in with Google and do not request your Google name, email address or profile.</p>
<p><b>Scopes we request.</b> <code>https://www.googleapis.com/auth/webmasters.readonly</code> (read Search Console data) and <code>https://www.googleapis.com/auth/analytics.readonly</code> (read Google Analytics data). You may grant either one; we then read data only from the service you granted.</p>
<p><b>Data we read from Google.</b></p>
<ul class="check">
<li>The list of your Search Console sites with your permission level on each; the list of your Google Analytics 4 accounts and properties with their names, and the URLs and measurement IDs (G-…) of their web data streams. We use them so you can pick the site and property of your website. These lists are shown only to you and are not stored.</li>
<li>For the selected Search Console site: total impressions, clicks, CTR and average position in Google for 28 days. For the selected GA4 property: the number of sessions and users for 28 days. Only site totals, without search queries, individual pages or data about individual visitors. The numbers are read once a day.</li>
<li>Once a day, a check that the access still works: one read request per granted scope (the Search Console site list, one item of the GA4 account list). Only the outcome is kept: whether the access works.</li>
</ul>
<p><b>Data we store.</b></p>
<ul class="check">
<li>The access token and refresh token issued by Google, the list of granted scopes, the token expiry, the connection state (working, action required, disconnected), and the result and time of the last check.</li>
<li>Your choice: the Search Console site URL and the GA4 property ID.</li>
<li>The latest numbers received: one record for Search Console and one for GA4, with the period, the date received and an error code if reading failed. New numbers replace the previous ones; we keep no history of Google numbers, and Google numbers are not recorded in the before-and-after baseline snapshot.</li>
</ul>
<p><b>Why.</b> Only to show you in the dashboard which site and property are connected, your website's Google metrics on the "Site health" page with the source, period and date, and to tell you when the connection needs action (for example, reconnecting Google). Google numbers are not added to Yandex data, are not used to write articles, in the site optimization plan or in notifications, and are not sent to AI models. We use Google user data for nothing else.</p>
<p><b>Where and how it is stored.</b> On a server in Russia. Tokens are stored encrypted (AES-256-GCM); the encryption key is kept separately from the database and is not part of its backups. A token is bound to your customer account and is never used for another customer. Database backups are encrypted and kept for up to 56 days. [Owner to confirm that backup storage is in Russia.]</p>
<p><b>Retention.</b> Tokens are kept while the connection exists. If Google rejects a token or you need to reconnect, the connection stays in the "action required" state and the tokens are kept until you disconnect Google or your customer data is deleted. The selected site and property and the latest numbers are kept while the connection exists and are erased immediately when you disconnect Google. In backups data remains for up to 56 days after it is deleted from the database.</p>
<p><b>How to disconnect and delete.</b> In the dashboard: Settings, the "Google: Search Console и GA4" (Google: Search Console and GA4) card, the "Отключить Google" (Disconnect Google) button and the "Да, отключить" (Yes, disconnect) confirmation. We erase the tokens immediately and ask Google to revoke the access. If Google does not confirm the revocation, the dashboard tells you to check the access in your Google account. Together with the tokens we immediately erase the Google numbers received and the selected site and property; numbers are no longer collected. The database keeps only a "disconnected" mark with the date, the list of scopes that were granted, and the result and time of the last check; they are deleted together with your customer data. You can also revoke access yourself at <a href="https://myaccount.google.com/permissions" rel="noopener">myaccount.google.com/permissions</a>. To delete your account and all data, including Google data, the account owner can send a request in the dashboard (Settings, the "Удаление данных" (Data deletion) card) or write to the address on the <a href="/kontakty/">Contacts</a> page. We reply within 10 business days and delete the data within 30 days of receiving the request.</p>
<p><b>Sharing and human access.</b> We do not sell or share Google user data, except where required by law (at the request of a court or an authorized government body, in the cases and manner established by the laws of the Russian Federation), do not use it for advertising, do not give it to AI model providers and do not use it to develop, improve or train AI or machine learning models. Echo AI staff do not read Google user data obtained from you, except: with your explicit agreement to view specific data; where needed for security purposes (for example, investigating a failure or abuse); to comply with applicable law; or where the data is aggregated and anonymized for internal operations. Support mode is read-only and shows staff only the connection state, the granted scopes and the site and property you selected; it shows no numbers or lists from Google; the reason for entering and every request are logged.</p>
<p><b>Changes.</b> Before using Google user data in a new way, we will update this policy, notify you in the dashboard and ask for your consent. [Owner to confirm this commitment; Google policy requires it.]</p>
<p><b>Compliance with Google policy.</b> Echo AI's use and transfer to any other app of information received from Google APIs will adhere to the <a href="https://developers.google.com/terms/api-services-user-data-policy" rel="noopener">Google API Services User Data Policy</a>, including the Limited Use requirements.</p>
</section>
</article>`;
  return {
    path: '/politika-konfidencialnosti/',
    title: 'Политика конфиденциальности сайта echo-ai.tech | Echo AI',
    description: 'Какие данные обрабатывает echo-ai.tech: журналы сервера, Яндекс Метрика, письма и данные Google из кабинета. Где они хранятся и как их удалить.',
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
    title: 'Согласие на обработку персональных данных | Echo AI',
    description: 'Согласие на обработку контакта (Telegram или телефон), чтобы прислать полный отчет бесплатного аудита сайта Echo AI.',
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
