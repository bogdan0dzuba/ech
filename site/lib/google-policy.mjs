// Раздел политики конфиденциальности о данных Google, русский и английский (решение 1507).
// Единственный источник текста: docs/google-verification.md, раздел 4, ссылается сюда. Каждое утверждение сверено с кодом,
// опись там же. Меняется, что мы читаем, храним, показываем или пишем в Google: сначала правится этот текст.
// Верен при любом значении ECHO_GOOGLE_SITE_ADD: о добавлении сайта сказано «только если это написано у кнопки».
import { html, raw } from './html.mjs';

const link = (url, text) => raw(`<a href="${url}" rel="noopener">${text}</a>`);
const scope = (name) => raw(`<code>https://www.googleapis.com/auth/${name}</code>`);
const PERMISSIONS = link('https://myaccount.google.com/permissions', 'myaccount.google.com/permissions');
const POLICY_URL = 'https://developers.google.com/terms/api-services-user-data-policy';

export function googlePolicy(email) {
  const mail = raw(`<a href="mailto:${email}">${email}</a>`);
  return html`
<h2 id="dannye-google">Данные Google (Search Console и Google Analytics 4)</h2>
<p>Подключать Google необязательно: Echo AI работает и без него. Это доступ к данным, а не вход через Google: имя, почту и профиль Google мы не запрашиваем.</p>
<h3>Какие права мы запрашиваем</h3>
<ul class="check">
<li>${scope('webmasters.readonly')}: читать данные Search Console.</li>
<li>${scope('analytics.readonly')}: читать данные Google Analytics 4. Читаем только ресурс, который у вас уже есть, новый не создаем и счетчик Google на сайт не ставим. С 24.12.2026 при подключении это право не просим; пользуемся им, только если вы дали его раньше и не отозвали.</li>
<li>${scope('webmasters')} вместо первого права и ${scope('siteverification.verify_only')}: добавить ваш сайт в ваш Search Console и подтвердить его. Эти два права просим, только если сайт в Search Console еще не выбран и у кнопки подключения написано, что мы его добавим.</li>
</ul>
<p>На странице Google можно разрешить не все.</p>
<h3>Что мы меняем в вашем аккаунте Google</h3>
<p>Без вашего согласия ничего. Если у кнопки сказано, что мы добавим сайт, и вы ее нажали, то при отсутствии сайта в вашем Search Console мы получаем у Google код подтверждения, ставим его на сайт через плагин WordPress или даем вам, просим Google проверить код и добавляем сайт. Другие сайты, пользователей и настройки не меняем и ничего не удаляем. После отключения Google добавленный сайт и код остаются у вас, убрать их можете вы.</p>
<h3>Что мы читаем</h3>
<ul class="check">
<li>Список сайтов Search Console с вашими правами на них, список аккаунтов и ресурсов Google Analytics 4 с названиями, адреса и номера их потоков данных. По ним находим ваш сайт. Сами списки не сохраняем.</li>
<li>По выбранному сайту: показы, клики, долю кликов и среднюю позицию в поиске Google, показы и клики в ответах нейросетей Google. По сайту в целом, по дням и по страницам статей, вышедших через Echo AI. Показы и клики сайта берем и отдельно по запросам с названием вашей компании и без него: так их делит сам Google, текстов запросов в ответе нет.</li>
<li>По выбранному ресурсу Google Analytics 4: число сеансов и пользователей, в целом и по дням.</li>
<li>По страницам сайта: состояние каждого адреса карты сайта и последних статей блога на вашем поддомене в индексе Google, дату последнего обхода, адрес, который Google считает главным, показы, клики и позицию. Это проверка страниц, раз в сутки. Она включена у всех, кто подключил Google и у кого выбран сайт. Выключить ее можно в кабинете («Аналитика», «Страницы и статьи») или письмом нам.</li>
</ul>
<p>Поисковые фразы и сведения об отдельных посетителях из Google мы не читаем.</p>
<h3>Что мы храним</h3>
<ul class="check">
<li>Токены доступа Google, список выданных прав, состояние подключения и время последней проверки.</li>
<li>Выбранные сайт и ресурс.</li>
<li>Числа и состояния страниц из списка выше, их историю по дням, недельные и месячные отчеты, стратегия, проверки ссылок и подсказки, в которые они вошли, числа до и после правок, которые Echo AI сделал сам, и итог сравнения.</li>
<li>При добавлении сайта: адрес, код подтверждения, ход работы и запись в журнале о том, что сайт подтвержден и добавлен.</li>
</ul>
<h3>Зачем</h3>
<p>Чтобы показать результат вашего сайта в Google: в кабинете и отчетах в нем, с источником и датой, и подсказать, каких страниц нет в поиске и почему, какие исправить и на какие поставить ссылки. Если Google взял мало страниц сайта или последних статей, по этим данным мы приостанавливаем выпуск новых статей. Возобновить его можно в кабинете или письмом нам в любой день. Если Echo AI сам меняет заголовки и описания слабых страниц (это включается при подключении сайта или отдельно, выключить можно в любой момент), по этим данным мы выбираем такие страницы, сравниваем показы и клики до и после правки и возвращаем прежнее, если стало хуже. Другого применения у данных Google нет.</p>
<h3>Кто видит данные</h3>
<ul class="check">
<li>Участники вашего проекта в кабинете.</li>
<li>Если вы дали доступ по ссылке от нашего сотрудника, числа Google по вашему сайту видит сотрудник Echo AI, который его ведет. Об этом сказано у кнопки, и, нажимая ее, вы на это соглашаетесь. Если вы подключились раньше и этих слов не видели, вы можете возразить письмом или отключить Google. Если сайт начнет вести другой сотрудник, их будет видеть он.</li>
<li>Ссылку может прислать не наш сотрудник, а клиент Echo AI из своего кабинета. Тогда числа Google видят он и участники его проекта. На странице по ссылке об этом сказано у кнопки, и там видно, кто просит доступ.</li>
<li>Если правка страниц сайта включена, наш сотрудник видит, какие страницы отобраны для ссылок, есть ли названная им страница в Google, участвует ли она в проверке ссылок, и какие страницы Echo AI изменил сам.</li>
<li>Остальные сотрудники видят только состояние подключения, выданные права, выбранные сайт и ресурс, число подсказок по данным Google без самих данных, то, что на страницах сайта нашлась новая проблема, без ее описания, и то, что выпуск статей остановлен из-за того, что Google берет мало страниц или последних статей.</li>
</ul>
<p>В других случаях люди данные Google не читают, кроме трех: вы согласились показать конкретные данные; это нужно для безопасности, например чтобы расследовать сбой или злоупотребление; этого требует закон.</p>
<h3>Чего мы не делаем</h3>
<p>Мы не продаем данные Google, не используем их для рекламы и оценки платежеспособности, не передаем рекламным сетям, продавцам данных и сервисам нейросетей, не обучаем на них модели. Другим лицам передаем их только по требованию закона: по запросу суда или уполномоченного органа.</p>
<h3>Где хранятся данные и что уходит в Google</h3>
<p>Данные хранятся на арендованном сервере в России, резервные копии у российского хостинг-провайдера. Токены зашифрованы (AES-256-GCM), ключ лежит отдельно от базы. Копии базы зашифрованы. Токен одного клиента для другого не используется.</p>
<p>Чтобы получить числа, наш сервер отправляет в Google ваш токен и адрес сайта или номер ресурса, адреса вышедших статей, а при проверке страниц и адреса страниц. Если мы добавляем сайт, уходит и его адрес для подтверждения. Серверы Google находятся и за пределами России, в том числе в США.</p>
<h3>Сколько хранятся и как удалить</h3>
<ul class="check">
<li>Данные хранятся, пока подключен Google. Если доступ перестал работать, они остаются до отключения или удаления проекта.</li>
<li>Есть кабинет: «Настройки», карточка Google, кнопка «Отключить Google». Токены, выбор сайта и ресурса, числа и состояния страниц стираются у нас сразу, и мы просим Google отозвать доступ. Разрешение в аккаунте Google общее для всех сайтов этого аккаунта. Если оно может быть нужно другому сайту в Echo AI (Google там подключал тот же человек, владелец у сайтов один или сайт тот же), мы его не отзываем. Убрать его можно самому: ${PERMISSIONS}. Остаются отметка об отключении, список прав, время последней проверки, список дел по страницам, отметки о том, какие страницы Echo AI изменил сам, каким вернул прежний текст и каким не смог, отметка о том, что выпуск новых статей остановлен или возобновлен, и записи журнала с адресом сайта, но без чисел: они удаляются вместе с проектом.</li>
<li>Доступ дан по ссылке: напишите нашему сотруднику или на ${mail}, мы сотрем данные у себя. Разрешение в аккаунте Google уберите сами: ${PERMISSIONS}. Там же его можно отозвать в любой момент, но данные у нас стирает только отключение или ваше письмо.</li>
<li>Удалить весь проект: заявка в кабинете («Настройки», «Удаление данных») или письмо на ${mail}. Ответим не позже чем через 10 рабочих дней, удалим в срок, установленный законом.</li>
<li>В резервных копиях удаленное остается до 56 дней, затем копии удаляются по расписанию.</li>
</ul>
<h3>Если что-то изменится</h3>
<p>Прежде чем читать новые данные Google или использовать их для новой цели, мы обновим эту политику, сообщим вам и попросим согласие.</p>
<h3>Правила Google</h3>
<p>Использование и передача Echo AI в любое другое приложение информации, полученной от Google API, соответствует ${link(POLICY_URL, 'Политике Google в отношении пользовательских данных сервисов API')}, включая требования ограниченного использования (Limited Use).</p>
<section lang="en" aria-labelledby="google-user-data">
<h2 id="google-user-data">Google user data (Search Console and Google Analytics 4)</h2>
<p>English version of the section above. If the two differ, the Russian text prevails.</p>
<p>Connecting Google is optional: Echo AI works without it. This is access to data, not sign-in with Google: we do not request your Google name, email address or profile.</p>
<h3>Scopes we request</h3>
<ul class="check">
<li>${scope('webmasters.readonly')}: read Search Console data.</li>
<li>${scope('analytics.readonly')}: read Google Analytics 4 data. We read only a property you already have; we do not create properties or place a Google tag on your website. Since 24 December 2026 we do not request this scope when you connect Google; we use it only if you granted it earlier and have not revoked it.</li>
<li>${scope('webmasters')} instead of the first scope, and ${scope('siteverification.verify_only')}: add your website to your Search Console and verify it. We request these two only if no Search Console site has been selected yet and the text next to the connect button says that we will add it.</li>
</ul>
<p>You may grant only some of them on the Google page.</p>
<h3>What we change in your Google account</h3>
<p>Nothing without your consent. If the text next to the button says that we will add the website and you press it, and the website is not in your Search Console, we obtain a verification tag from Google, place it on the website through the WordPress plugin or give it to you, ask Google to check it and add the website. We do not change other sites, users or settings and delete nothing. After you disconnect Google, the added website and the tag stay with you, and you can remove them.</p>
<h3>What we read</h3>
<ul class="check">
<li>The list of your Search Console sites with your permission level, and the list of your Google Analytics 4 accounts and properties with their names and the addresses and IDs of their data streams. We use them to find your website. We do not store the lists.</li>
<li>For the selected site: impressions, clicks, click-through rate and average position in Google Search, and impressions and clicks in Google's AI answers. For the whole site, by day, and for the pages of articles published through Echo AI. We also read the site's impressions and clicks split into queries with and without your company name: Google makes this split itself, and the response contains no query text.</li>
<li>For the selected Google Analytics 4 property: the number of sessions and users, in total and by day.</li>
<li>For the pages of the website: the Google index status of each address in the sitemap and of the latest articles of the blog on your subdomain, the date of the last crawl, the address Google treats as canonical, and the impressions, clicks and position. This is the page check, once a day. It is on for everyone who connected Google and has a site selected. You can turn it off in the dashboard («Аналитика», «Страницы и статьи») or by writing to us.</li>
</ul>
<p>We do not read search queries or data about individual visitors from Google.</p>
<h3>What we store</h3>
<ul class="check">
<li>Google access tokens, the list of granted scopes, the connection state and the time of the last check.</li>
<li>The selected site and property.</li>
<li>The numbers and page statuses listed above, their daily history, and the weekly and monthly reports, strategy, link checks and suggestions that include them, the numbers before and after the edits Echo AI made on its own, and the result of the comparison.</li>
<li>When we add a website: its address, the verification tag, the progress, and a log record that the website was verified and added.</li>
</ul>
<h3>Why</h3>
<p>To show how your website performs in Google, in the dashboard and the reports in it, with the source and date, and to suggest which pages are missing from search and why, which pages to fix and which pages need links. If Google has taken few pages of the website or few of the latest articles, we use this data to pause publishing of new articles. You can resume it in the dashboard or by writing to us at any time. If Echo AI changes titles and descriptions of weak pages on its own (this is turned on when your website is connected or separately, and you can turn it off at any time), we use this data to select such pages, compare impressions and clicks before and after the edit, and restore the previous text if the results got worse. We use Google user data for nothing else.</p>
<h3>Who can see the data</h3>
<ul class="check">
<li>Members of your project in the dashboard.</li>
<li>If you gave access through a link from our employee, the Echo AI employee who manages your website sees its Google numbers. The text next to the button says so, and by pressing it you agree. If you connected earlier and did not see this text, you can object by email or disconnect Google. If another employee takes over your website, they will see them.</li>
<li>The link may be sent not by our employee but by an Echo AI customer from their dashboard. In that case the customer and the members of their project see the Google numbers. The page behind the link says so next to the button and shows who is asking for access.</li>
<li>If editing of your website pages is turned on, our employee sees which pages were selected for links, whether a page they name is in Google, whether it takes part in a link check, and which pages Echo AI changed on its own.</li>
<li>Other employees see only the connection state, the granted scopes, the selected site and property, the number of suggestions based on Google data without the data itself, the fact that a new problem was found on the website pages, without its description, and the fact that publishing is paused because Google takes few pages or few of the latest articles.</li>
</ul>
<p>Otherwise people do not read Google user data, with three exceptions: you agreed to show specific data; it is necessary for security, for example to investigate a failure or abuse; or the law requires it.</p>
<h3>What we do not do</h3>
<p>We do not sell Google user data, do not use it for advertising or to determine creditworthiness, do not transfer it to advertising platforms, data brokers or AI services, and do not use it to develop, improve or train AI or machine learning models. We transfer it to others only when the law requires it: at the request of a court or an authorized government body.</p>
<h3>Where data is stored and what is sent to Google</h3>
<p>Data is stored on a rented server in Russia, and backups are kept with a Russian hosting provider. Tokens are encrypted (AES-256-GCM), and the key is kept separately from the database. Database backups are encrypted. One customer's token is never used for another customer.</p>
<p>To get the numbers, our server sends Google your token and the website address or property ID, the addresses of published articles and, during the page check, the page addresses. If we add your website, we also send its address for verification. Google's servers are also located outside Russia, including in the USA.</p>
<h3>How long we keep data and how to delete it</h3>
<ul class="check">
<li>We keep the data while Google is connected. If the access stops working, the data stays until Google is disconnected or the project is deleted.</li>
<li>If you have a dashboard: Settings («Настройки»), the Google card, the Disconnect Google («Отключить Google») button. We erase the tokens, the selected site and property, the numbers and the page statuses immediately and ask Google to revoke the access. The permission in a Google account is shared by all websites connected with it. If another website in Echo AI may need it (the same person connected Google there, the websites have the same owner, or it is the same website), we do not revoke it. You can remove it yourself: ${PERMISSIONS}. A disconnection mark, the list of scopes, the time of the last check, the list of page tasks, marks showing which pages Echo AI changed on its own and for which it restored or could not restore the previous text, a mark showing whether publishing of new articles is paused or resumed, and log records with the website address but without numbers remain; they are deleted with the project.</li>
<li>If you gave access through a link: write to our employee or to ${mail}, and we will erase the data on our side. Remove the permission in your Google account yourself: ${PERMISSIONS}. You can revoke it there at any time, but only disconnecting or your message erases the data on our side.</li>
<li>To delete the whole project: send a request in the dashboard (Settings, «Удаление данных») or write to ${mail}. We reply within 10 business days and delete the data within the period set by law.</li>
<li>Deleted data remains in backups for up to 56 days, then the backups are deleted on schedule.</li>
</ul>
<h3>If anything changes</h3>
<p>Before we read new Google user data or use it for a new purpose, we will update this policy, notify you and ask for your consent.</p>
<h3>Google rules</h3>
<p>Echo AI's use and transfer to any other app of information received from Google APIs will adhere to the ${link(POLICY_URL, 'Google API Services User Data Policy')}, including the Limited Use requirements.</p>
</section>`;
}
