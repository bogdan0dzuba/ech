// Инструкции клиенту «Как подключить сайт», по одной на тип сайта. Кабинет подставляет ссылку на нужную
// в сообщение клиенту: web/src/connectGuide.ts. Под клиента ничего не генерируется.
// Слов минимум, главное снимки: их делает site/tools/connect-shots.cjs с настоящей страницы /access-link. Порядок шагов
// как на ней. Названия кнопок в «кавычках» и адреса сверяет app/tests/test_connect_guide.py: переименовали кнопку на
// странице клиента, тест упадет; тогда же пересними.
import { html, raw } from './html.mjs';

const img = (name, w, h, alt) => ({ name, w, h, alt });
const SHOT = {
  yandex: img('yandex', 960, 1352, 'Карточка «Яндекс», обведена синяя кнопка'),
  google: img('google', 960, 856, 'Карточка «Google», обведена синяя кнопка'),
  telegram: img('telegram', 960, 608, 'Карточка «Telegram-канал», обведена синяя кнопка'),
  wordpress: img('wordpress', 960, 1332, 'Карточка «Сайт на WordPress», три кнопки по порядку'),
  upload: img('wp-upload', 1060, 240, 'Админка WordPress: выбрать файл и нажать «Установить»'),
  activate: img('wp-activate', 1060, 300, 'Админка WordPress: кнопка «Активировать плагин»'),
  allow: img('wp-allow', 1096, 798, 'Окно Echo AI Connect на вашем сайте с кнопкой «Разрешить»'),
  code: img('code', 960, 720, 'Карточка «Счетчик на сайте», обведена кнопка «Скопировать задание с кодом»'),
  codeDns: img('code-dns', 960, 760, 'Карточка «Счетчик на сайте», обведена кнопка с общим заданием'),
};

const YANDEX = { title: 'Яндекс', text: ['Нажмите синюю кнопку, войдите в Яндекс и разрешите доступ.', 'Аккаунта нет: он бесплатный, его можно создать на странице входа.'], shots: ['yandex'] };
const GOOGLE = { title: 'Google', text: ['Пользуетесь Google для этого сайта: нажмите «Подключить Google».', 'Нет или не уверены: нажмите «Пропустить».'], shots: ['google'] };
const TELEGRAM = { title: 'Telegram', text: ['Есть канал: нажмите «Подключить Telegram» и пройдите шаги до слова «Подключено».', 'Нет: нажмите «Пропустить».'], shots: ['telegram'] };
const CODE = [
  'Нажмите кнопку и отправьте скопированное задание тому, кто ведет сайт.',
  'Карточка появляется обычно через минуту-две после Яндекса. Написано «Работает»: код уже стоит.',
  'Есть карточка «Адрес для статей»: отправьте и ее задание.',
];
const RECORD = 'В карточке «Адрес для статей» откройте шаги и добавьте запись там, где управляют вашим доменом.';

export const GUIDES = [
  {
    kind: 'wordpress', name: 'WordPress', heading: 'Как подключить сайт на WordPress',
    title: 'Как подключить сайт на WordPress к Echo AI: инструкция',
    steps: [YANDEX, GOOGLE, TELEGRAM,
      { title: 'Плагин', text: ['Нужен вход в админку сайта. Его нет: перешлите нашу ссылку тому, кто ведет сайт.', 'Сначала «Скачать плагин», затем «Открыть загрузку плагинов».'], shots: ['wordpress'] },
      { title: 'Установка', text: ['Выберите скачанный файл, нажмите «Установить», затем «Активировать плагин».'], shots: ['upload', 'activate'] },
      { title: 'Разрешение', text: ['Вернитесь на страницу по нашей ссылке, нажмите «Подключить сайт», затем на своем сайте «Разрешить».'], shots: ['allow'] },
    ],
  },
  {
    kind: 'tilda', name: 'Тильда', heading: 'Как подключить сайт на Тильде',
    title: 'Как подключить сайт на Тильде к Echo AI: инструкция',
    steps: [YANDEX, GOOGLE, TELEGRAM,
      { title: 'Код на сайт', text: CODE, shots: ['codeDns'] },
      { title: 'Или поставьте код сами', text: ['Откройте на странице «Поставить код самому» и скопируйте код. Дальше в Тильде:'],
        path: ['Настройки сайта', 'Вставка кода', 'HTML-код для вставки внутрь HEAD', 'Сохранить', 'Опубликовать все страницы'],
        after: RECORD },
    ],
  },
  {
    kind: 'drugoy', name: 'Другой сайт', heading: 'Как подключить сайт',
    title: 'Как подключить сайт к Echo AI: короткая инструкция',
    steps: [YANDEX, GOOGLE, TELEGRAM,
      { title: 'Код на сайт', text: CODE, shots: ['code'] },
      { title: 'Или поставьте код сами', text: ['Откройте на странице «Поставить код самому»: там код и шаги для вашего сайта.', RECORD] },
    ],
  },
];

const picture = (key, first) => {
  const s = SHOT[key];
  return html`<img src="/podklyuchenie/${s.name}.png" width="${s.w / 2}" height="${s.h / 2}" alt="${s.alt}"${first ? '' : raw(' loading="lazy"')}>`;
};

const stepView = (s, i) => html`<li class="cg-step">
<div class="cg-text"><p class="cg-num" aria-hidden="true">${i + 1}</p><h2>${s.title}</h2>
${s.text.map((t) => html`<p>${t}</p>`)}
${s.path ? html`<ol class="cg-path">${s.path.map((t) => html`<li>${t}</li>`)}</ol>` : ''}
${s.after ? html`<p>${s.after}</p>` : ''}</div>
${s.shots ? html`<div class="cg-shots">${s.shots.map((k) => picture(k, i === 0))}</div>` : ''}
</li>`;

export function connectGuidePages() {
  return GUIDES.map((g) => ({
    path: `/podklyuchenie/${g.kind}/`,
    noindex: true, // для клиентов по ссылке, в поиске не нужна
    title: g.title,
    description: `${g.heading} к Echo AI: шаги с картинками. Регистрация в Echo AI не нужна, пароли нам не передаются.`,
    body: html`<article class="wrap cg">
<h1>${g.heading}</h1>
<p class="lead">Откройте ссылку, которую мы вам прислали, и идите по шагам. Регистрация в Echo AI не нужна, пароли нам не передаются. Удобнее с компьютера.</p>
<p class="cg-kinds">Инструкция для другого сайта: ${GUIDES.filter((x) => x !== g).map((x, i) => html`${i ? ', ' : ''}<a href="/podklyuchenie/${x.kind}/">${x.name}</a>`)}</p>
<ol class="cg-steps">${g.steps.map(stepView)}</ol>
<div class="cg-end"><h2>Готово</h2><p>Внизу страницы написано, что ее можно закрыть? Ваша часть сделана. Названо, что осталось: передайте это тому, кто ведет сайт.</p>
<p>Какого-то шага у вас нет: он не нужен. Что-то не получается: ответьте тому, кто прислал ссылку.</p></div>
</article>`,
  }));
}
