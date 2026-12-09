import { SITE } from '../config.mjs';
import { html, raw } from './html.mjs';
import { abs } from './layout.mjs';

function contactLinks() {
  const items = [];
  if (SITE.contact.email) items.push(html`<li>Почта: <a href="mailto:${SITE.contact.email}">${SITE.contact.email}</a></li>`);
  if (SITE.contact.telegram) items.push(html`<li>Telegram: <a href="${SITE.contact.telegram}" rel="noopener">${SITE.contact.telegram.replace(/^https?:\/\//, '')}</a></li>`);
  if (!items.length) return html`<p class="notice">Адрес для связи публикуется перед открытием сайта. Пока форма обратной связи не работает, данные мы не собираем.</p>`;
  return html`<ul class="plain">${items}</ul>`;
}

function blogTeaser(posts) {
  if (!posts.length) {
    return html`<p class="muted">Первые статьи готовим. Здесь появятся разборы с таблицами, расчетами и шаблонами, у каждого факта будет источник и дата.</p>`;
  }
  return html`<ul class="cards">${posts.slice(0, 3).map((p) => html`<li class="card"><a class="card-t" href="/blog/${p.slug}/">${p.title}</a><p class="muted small">${p.description}</p><p class="small faint"><time datetime="${p.date}">${p.dateRu}</time></p></li>`)}</ul>`;
}

export function homePage(posts) {
  const body = html`
<section class="hero"><div class="wrap">
<p class="chip chip-warn">Сервис запускается · кабинет в разработке · платящих клиентов пока нет</p>
<h1>SEO и GEO для малого бизнеса: статьи, публикация и честный замер</h1>
<p class="lead">Echo AI готовит и публикует экспертные статьи на вашем сайте и в ваших каналах, а затем измеряет результат в поиске и в ответах нейросетей. Позиции и трафик не обещаем. Обещаем понятный процесс и измерение.</p>
<p class="actions"><a class="btn" href="/kejs/lida/">Смотреть кейс на реальном сайте</a><a class="btn btn-ghost" href="/demo/">Открыть демо кабинета</a></p>
</div></section>

<section id="kak-rabotaem" class="sec"><div class="wrap">
<h2>Как устроена работа</h2>
<p class="muted">Первая версия предложения. Состав и цена уточняются, сейчас цены нет.</p>
<ol class="steps">
<li><h3>Бриф и доступы</h3><p>Вы заполняете бриф и подключаете площадки в личном кабинете: сайт на WordPress, блог на поддомене для Тильды и сайтов без интерфейса публикации, Telegram, ВКонтакте. Доступы хранятся зашифрованно на сервере в России, вы можете отозвать их в любой момент.</p></li>
<li><h3>Статьи и согласование</h3><p>Мы готовим контент-план на месяц: до 30 статей, обычно не больше одной в день, и только те, что проходят проверку на пользу и факты. Вы согласуете каждую в кабинете: принять, попросить правки или отклонить. Факты берем только из вашего брифа, цены только из вашего файла цен.</p></li>
<li><h3>Публикация и отчет</h3><p>Согласованные статьи выходят по календарю. В отчете четыре слоя метрик отдельно, у каждого числа есть источник и дата. Нет данных, значит так и пишем.</p></li>
</ol>
</div></section>

<section class="sec sec-alt"><div class="wrap">
<h2>Четыре слоя метрик, которые мы не смешиваем</h2>
<div class="tablewrap"><table>
<thead><tr><th>Слой</th><th>Что показывает</th><th>Чего не доказывает</th></tr></thead>
<tbody>
<tr><td>Видимость в поиске</td><td>Показы и страницы в индексе Google и Яндекса</td><td>Что страницу читают</td></tr>
<tr><td>Визиты роботов</td><td>Заходы роботов нейросетей на сайт (по журналам сервера)</td><td>Что нейросеть назвала ваш сайт</td></tr>
<tr><td>Цитирование в ИИ</td><td>Упоминания сайта в ответах нейросетей по контрольным запросам</td><td>Что пришли люди</td></tr>
<tr><td>Переходы людей</td><td>Визиты по ссылкам из поиска и нейросетей (Яндекс Метрика)</td><td>Что это результат наших правок: нужна контрольная группа</td></tr>
</tbody></table></div>
<p class="muted small">Эффект без контрольного сравнения мы не заявляем.</p>
</div></section>

<section class="sec"><div class="wrap">
<h2>Единственный кейс: наш собственный сайт</h2>
<p class="muted">lida-ai.ru, проект основателя Echo AI. Данные на ${SITE.caseDate}.</p>
<ul class="stats">
<li><b class="num">394</b><span>статьи на сайте за два месяца с запуска в октябре 2026</span></li>
<li><b class="num">4 109</b><span>показов в Google за 28 дней против 2 806 в прошлые 28 дней</span></li>
<li><b class="num">1 → 32</b><span>страниц в поиске Яндекса: 07.10 и 02.12</span></li>
<li><b class="num">22</b><span>перехода людей из ChatGPT с 10.10 по 29.11</span></li>
</ul>
<p class="actions"><a class="btn" href="/kejs/lida/">Весь кейс с источниками и оговорками</a></p>
</div></section>

<section class="sec sec-alt"><div class="wrap">
<h2>Чего мы не обещаем</h2>
<ul class="check">
<li>Позиции в поиске, трафик, заявки и упоминания в нейросетях.</li>
<li>Вывод об эффекте без контрольного сравнения.</li>
<li>Публикацию на площадках, где нет разрешенного способа автоматической публикации (Дзен и VC.ru только вручную по договоренности).</li>
</ul>
</div></section>

<section class="sec"><div class="wrap">
<h2>Блог</h2>
${blogTeaser(posts)}
<p class="actions"><a class="btn btn-ghost" href="/blog/">Все статьи</a></p>
</div></section>

<section class="sec sec-cta"><div class="wrap">
<h2>Хотите обсудить запуск</h2>
<p class="muted">Форм на сайте нет: пишите напрямую.</p>
${contactLinks()}
<p><a href="/kontakty/">Все контакты</a></p>
</div></section>`;
  return {
    path: '/',
    title: 'SEO и GEO для малого бизнеса: статьи и замер | Echo AI',
    description: 'Echo AI готовит и публикует экспертные статьи для сайта и каналов малого бизнеса и честно измеряет результат в поиске и ответах нейросетей. Позиций не обещаем.',
    body,
    nav: '',
    ld: [{ '@type': 'WebPage', '@id': abs('/#page'), url: abs('/'), name: 'Echo AI', isPartOf: { '@id': abs('/#site') }, inLanguage: 'ru' }],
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
<p class="lead">Форм на сайте нет. Напишите нам напрямую, ответим по существу.</p>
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
    description: 'Контакты Echo AI: прямая связь без форм по почте или в Telegram. Запуск для сайта или канала, вопросы по кейсу и методу измерения.',
    body,
    nav: '/kontakty/',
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
<li><b>Письмо нам:</b> адрес и текст письма, чтобы ответить. Форм на сайте нет.</li>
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
