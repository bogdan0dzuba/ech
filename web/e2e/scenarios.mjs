// Сценарии e2e. Демо-сценарий сервера выбирается параметром ?mock=...
// Главная (B14.11): карточка запуска или строка подключений появляются после ответов о брифе, доступе и блоге.
const homeReady = async (page) => {
  // v10: ход работы и пакет свернуты на «Обзоре»; сценарии проверяют их раскрытыми
  await page.locator('[data-launch="card"], [data-launch="line"]').first().waitFor({ state: "attached" });
  await page.evaluate(() => document.querySelectorAll("details.v10-more").forEach((d) => { d.open = true; }));
  await page.locator('[data-launch="card"], [data-launch="line"]').first().waitFor();
  // ответы о шагах (бриф, доступ, блог, статьи) пришли: пока они в пути, шаг без ответа скрыт, и «шага нет» доказывает ничего
  await page.locator('[data-launch][data-pending="false"]').first().waitFor();
};
// Обзор сайта показывает домен, пока сайт не подключен видна форма приветствия.
const homeHeading = (page) => page.getByRole("heading", { name: /Здравствуйте/ })
  .or(page.getByTestId("v10-home-head").getByRole("heading", { level: 1 }));
// Видимость с ожиданием: элемент, который появляется вслед за уже найденным соседом, на занятом runner рисуется позже.
// Проверка не ослаблена: элемента нет за 10 с -> провал.
const visible = (locator, timeout = 10000) => locator.waitFor({ state: "visible", timeout }).then(() => true, () => false);
// Раскрываем только нужную строку настроек перед проверкой ее содержимого.
const openSetting = async (page, name) => {
  const row = page.locator(`details[data-setting="${name}"]`);
  await row.waitFor();
  if (!(await row.evaluate((el) => el.open))) await row.locator(":scope > summary").click();
};
// После изменения размера даем браузеру обработать resize и пересчитать раскладку.
const afterResize = (page) => page.evaluate(() => new Promise((resolve) =>
  requestAnimationFrame(() => requestAnimationFrame(resolve))));

/** Строка Google на «Подключениях»: метка видна, не заходит на заметку, строка не разъезжается на 360, 700, 1024 и 1280 px (приемка PR 752, О2 и О3). */
const googleRowLayout = async (page, check, label) => {
  const row = page.locator('[data-service="google"]');
  await row.waitFor();
  const orig = page.viewportSize();
  for (const w of [360, 700, 1024, 1280]) {
    await page.setViewportSize({ width: w, height: orig?.height ?? 800 });
    await afterResize(page);
    const m = await row.evaluate((el) => {
      const r = (q) => el.querySelector(q)?.getBoundingClientRect();
      const badge = el.querySelector(".badge");
      const cs = getComputedStyle(badge);
      const b = badge.getBoundingClientRect();
      const n = r(".cx-note");
      const overlap = !(b.right <= n.left + 1 || b.left >= n.right - 1 || b.bottom <= n.top + 1 || b.top >= n.bottom - 1);
      return { h: el.getBoundingClientRect().height, text: badge.textContent, hidden: cs.position === "absolute" || cs.clip !== "auto", overlap, noteW: n.width, cls: badge.className };
    });
    // «Подключено» на узком списке скрыто только визуально (галочка говорит то же), «Подключено частично» видно всегда
    const shown = !m.hidden || (label === "Подключено" && w < 700);
    check(m.text === label && shown, `${w} px: метка «${label}» ${m.hidden ? "скрыта" : "видна"} (${m.text}, ${m.cls})`);
    check(m.hidden || !m.overlap, `${w} px: метка не заходит на заметку`);
    check(m.h < (w < 500 ? 260 : 130) && m.noteW > 120, `${w} px: строка Google не разъезжается (высота ${Math.round(m.h)}, заметка ${Math.round(m.noteW)})`);
  }
  if (orig) await page.setViewportSize(orig);
};
/** Меню управления в шапке, одно на любой ширине. */
const adminNav = (page) => page.getByRole("navigation", { name: "Управление" });
const clientNav = (page) => page.getByRole("navigation", { name: "Разделы кабинета" });
const accountShows = async (page, text) => {
  await page.locator(".v10-header .acct").click();
  const seen = await page.getByRole("menu", { name: "Меню аккаунта" }).getByText(text).isVisible();
  await page.keyboard.press("Escape");
  return seen;
};

async function openProposal(page) {
  await page.getByRole("button", { name: "old-ventprom.example", exact: true }).click();
  await page.getByRole("button", { name: "Коммерческое предложение", exact: true }).click();
}
async function fillProposal(panel) {
  for (const [label, value] of [
    ["Главный вывод", "Проверить карту сайта и доступность страниц."],
    ["Название услуги или пакета", "Сопровождение сайта"], ["Что потребуется от клиента", "Согласование тем."],
    ["Срок действия предложения", "14 дней после утверждения"],
    ["Условия работы", "Утверждение материалов до публикации."],
    ["Срок работ", "Один месяц"], ["Объем работ", "Три рекомендации."],
    ["Стоимость и валюта", "25 000 рублей"], ["План первого месяца", "Проверка, согласование и контроль."],
  ]) await panel.getByLabel(label, { exact: true }).fill(value);
}

export const scenarios = {
  async login({ page, check, go, noOverflow, noYo, shot }) {
    await go("/?mock=fresh&mock_login=0");
    await page.getByRole("heading", { name: "Вход в кабинет" }).waitFor();
    check(page.url().endsWith("/login"), "аноним ведет на /login");
    check((await page.getByText(/Войти через Google/).count()) === 0, "нет входа через Google");
    await noOverflow("вход");
    await noYo("вход");
    await shot("1-login");
    await page.getByRole("button", { name: "Войти через Яндекс ID" }).click();
    check(await page.getByText("Без согласия войти нельзя.").isVisible(), "без согласия вход не идет");
    await page.getByRole("checkbox", { name: /Согласен/ }).check();
    await page.getByRole("button", { name: "Войти через Яндекс ID" }).click();
    await homeHeading(page).waitFor();
    await noOverflow("обзор");
    await noYo("обзор");
    // готовый шаг входа на Главной не повторяется (решение 134): кто вошел, видно в кнопке аккаунта
    check(await accountShows(page, "ivan.petrov"), "вход виден в кнопке аккаунта");
    // пока ответ о брифе в пути, шаг не мелькает «Нет данных» (B14.11); после ответа на месте с понятным действием
    await page.locator('[data-step="brief"]').waitFor();
    check(await page.locator('[data-step="brief"]').getByText(/Расскажите о компании/).isVisible(), "бриф: шаг с действием, а не пусто");
    await shot("2-home-fresh");
    await go("/settings");
    await page.getByRole("heading", { name: "Настройки" }).waitFor();
    await noYo("настройки");
    await shot("3-settings");
    await go("/login?auth_error=denied&mock_login=0");
    await page.getByText(/не дали доступ/).waitFor();
    await shot("4-login-error");
  },
  // Файл кабинета завис (22.12.2026, белая страница): надпись видна сразу, через 10 секунд есть что нажать. В CI кабинет
  // отдает сервер разработки, отдельного файла стилей там нет: порядок стилей сборки проверяет scripts/check-bundle.mjs.
  async bootStuck({ page, check, noOverflow, noYo, shot }) {
    const url = `${process.env.BASE ?? "http://127.0.0.1:5174"}/handoff#v=1`;
    const built = /assets\/index-/.test(await (await page.request.get(url)).text());
    const files = built ? [["код", /assets\/index-[^/]*\.js/], ["стили", /assets\/[^/]*\.css/]] : [["код", /src\/main\.tsx/]];
    for (const [what, file] of files) {
      let stuck = true; // не unroute: он сам отпускает зависший запрос, и кабинет открывается до нажатия
      let caught = 0;
      await page.route(file, (route) => (stuck ? void caught++ : route.continue()));
      await page.goto("about:blank");
      await page.goto(url, { waitUntil: "commit" });
      await page.getByText("Загружаем кабинет…").waitFor();
      const link = page.getByRole("link", { name: "обновите страницу" });
      check(!(await link.isVisible()), `${what}: ссылка не показана сразу`);
      await page.evaluate(() => document.getAnimations().forEach((a) => a.finish())); // не ждем 10 секунд
      check(await visible(link), `${what}: ссылка «обновите страницу» видна`);
      check(caught === 1, `${what}: файл действительно завис (${caught})`);
      await noOverflow(`${what} завис`);
      await noYo(`${what} завис`);
      if (what === "код") await shot("01", false);
      stuck = false;
      await link.click();
      check(await visible(page.getByRole("heading").first()), `${what}: после обновления страница открылась`);
      check(page.url() === url, `${what}: часть адреса после # на месте (${page.url()})`);
      await page.unroute(file);
    }
  },
  async bootStale({ page, check }) {
    // Страница получена до смены версии, ее кода на сервере уже нет: открывается свежая сама, без нажатий и без цикла
    const url = `${process.env.BASE ?? "http://127.0.0.1:5174"}/handoff#v=1`;
    const gone = "/assets/index-OLDBUILD.js";
    const fresh = await (await page.request.get(url)).text();
    let stale = fresh.replace(/src="\/(assets\/index-[^"]+|src\/main\.tsx[^"]*)"/, `src="${gone}"`)
      .replace(/<script type="module"(?: src="\/@vite\/client")?>[^<]*<\/script>/g, ""); // служебный код Vite: из подмененной страницы его сокет закрыт браузером
    check(stale.includes(gone), "в странице подменен адрес кода");
    let docs = 0;
    let old = 1; // сколько раз подряд сервер отдает прежнюю страницу
    await page.route(`**${gone}`, (route) => route.fulfill({ status: 200, contentType: "text/javascript", body: "import '/assets/index-OLDCHUNK.js'" }));
    await page.route("**/assets/index-OLDCHUNK.js", (route) => route.abort("connectionfailed"));
    await page.route("**/handoff", (route) => (docs++ < old ? route.fulfill({ contentType: "text/html", body: stale }) : route.continue()));
    await page.goto(url, { waitUntil: "commit" });
    check(await visible(page.getByRole("heading").first()), "свежая страница открылась сама");
    // открытый кабинет сбой скрипта не перезагружает: ни чужого (расширение браузера), ни своего
    await page.route("https://ext.example/**", (route) => route.abort("connectionfailed"));
    for (const src of ["https://ext.example/assets/content.js", "/assets/index-OLDCHUNK.js"]) {
      await page.evaluate((u) => new Promise((done) => document.head.append(Object.assign(document.createElement("script"), { src: u, onerror: done }))), src);
    }
    await page.waitForTimeout(300);
    check(docs === 2, `страница запрошена ровно дважды (${docs})`);
    check(page.url() === url, `часть адреса после # на месте (${page.url()})`);
    // свежая страница ссылается на тот же недоступный файл: перезагрузка не поможет, остается надпись
    const forget = () => page.evaluate(() => sessionStorage.clear()); // отметка «уже перезагружали» от прошлого случая
    await forget();
    docs = 0;
    old = Infinity;
    await page.route("**/index.html", (route) => route.fulfill({ contentType: "text/html", body: stale }));
    await page.goto("about:blank");
    const asked = page.waitForResponse("**/index.html");
    await page.goto(url, { waitUntil: "commit" });
    await (await asked).finished();
    await page.waitForTimeout(500);
    check(docs === 1, `без новой версии перезагрузки нет (${docs})`);
    check(await visible(page.getByText("Загружаем кабинет…")), "надпись загрузки на месте");
    // и до открытия кабинета чужой скрипт не в счет: сервер о свежей странице не спрашиваем
    let asks = 0;
    page.on("request", (r) => (asks += r.url().endsWith("/index.html") ? 1 : 0));
    await page.evaluate(() => new Promise((done) => document.head.append(Object.assign(document.createElement("script"), { src: "https://ext.example/assets/content.js", onerror: done }))));
    await page.waitForTimeout(300);
    check(asks === 0 && docs === 1, `чужой скрипт перезагрузки не вызывает (${asks}, ${docs})`);
    // сервер знает о свежей, а браузер из своего кэша снова получает прежнюю: перезагрузка одна
    await forget();
    docs = 0;
    await page.unroute("**/index.html");
    await page.goto("about:blank");
    await page.goto(url, { waitUntil: "commit" });
    await page.waitForTimeout(1500);
    check(docs === 2, `прежняя страница из кэша: одна перезагрузка (${docs})`);
    // то же, когда пропали и код, и стили: не больше одной на каждый файл
    await forget();
    docs = 0;
    await page.route("**/assets/style-OLDBUILD.css", (route) => route.abort("connectionfailed"));
    stale = stale.replace("</body>", '<link rel="stylesheet" href="/assets/style-OLDBUILD.css"></body>');
    await page.goto("about:blank");
    await page.goto(url, { waitUntil: "commit" });
    await page.waitForTimeout(1500);
    check(docs === 2 || docs === 3, `пропали код и стили: цикла нет (${docs})`);
  },
  async loginEmail({ page, check, go, noOverflow, noYo, shot }) {
    // Вход по почте: код в демо 123456; Яндекс не привязан, привязка в настройках
    await go("/?mock=fresh&mock_login=0");
    await page.getByRole("heading", { name: "Вход в кабинет" }).waitFor();
    await page.getByRole("button", { name: "Получить код" }).waitFor();
    await noOverflow("вход по почте");
    await noYo("вход по почте");
    await shot("1b-login-email");
    await page.getByLabel("Почта").fill("ivan@example.ru");
    await page.getByRole("button", { name: "Получить код" }).click();
    check(await page.getByText("Без согласия войти нельзя.").isVisible(), "без согласия код не запрашивается");
    await page.getByRole("checkbox", { name: /Согласен/ }).check();
    await page.getByRole("button", { name: "Получить код" }).click();
    await page.getByLabel("Код из письма").waitFor();
    await noOverflow("ввод кода");
    await noYo("ввод кода");
    await page.getByLabel("Код из письма").fill("111111");
    await page.getByRole("button", { name: "Войти", exact: true }).click();
    await page.getByText(/Осталось 4 попытки/).waitFor();
    await page.getByLabel("Код из письма").fill("123456");
    await page.getByRole("button", { name: "Войти", exact: true }).click();
    // новый клиент принимает оферту, код при этом не пропадает
    await page.getByText(/Вы входите впервые/).waitFor();
    await noOverflow("вопрос об оферте");
    await shot("1b-login-offer");
    await page.getByRole("checkbox", { name: /принимаю условия оферты/ }).check();
    await page.getByRole("button", { name: "Войти", exact: true }).click();
    // новый аккаунт по почте: шаг с добровольным паролем (решение 900), его можно пропустить
    await page.getByRole("heading", { name: "Почта подтверждена" }).waitFor();
    await noOverflow("предложение пароля");
    await noYo("предложение пароля");
    await shot("1c-password-offer");
    await page.getByLabel("Новый пароль", { exact: true }).fill("демо пароль 2026");
    await page.getByRole("button", { name: "Показать новый пароль" }).click();
    check((await page.getByLabel("Новый пароль", { exact: true }).getAttribute("type")) === "text", "кнопка «Показать» открывает пароль");
    await page.getByRole("button", { name: "Пропустить" }).click();
    await homeHeading(page).waitFor();
    check(await accountShows(page, "ivan@example.ru"), "вход по почте виден в кнопке аккаунта");
    check((await page.getByText(/войдите в Яндекс ID на следующем шаге/).count()) >= 1, "строка про Яндекс для почтового пользователя");
    await noYo("обзор по почте");
    await go("/settings");
    await openSetting(page, "login-methods");
    await openSetting(page, "sessions");
    await page.getByRole("heading", { name: "Способы входа" }).waitFor();
    await page.getByRole("button", { name: "Задать пароль" }).waitFor(); // пароль после пропуска задается в настройках
    await page.getByRole("heading", { name: "Сеансы" }).waitFor();
    await noYo("настройки по почте");
    await shot("3b-settings-email");
    await page.getByRole("button", { name: "Привязать Яндекс ID" }).click();
    await page.getByText(/Яндекс ID привязан к аккаунту/).waitFor();
    check(!page.url().includes("linked="), "параметр linked убран из адреса");
    check((await page.getByRole("button", { name: "Привязать Яндекс ID" }).count()) === 0, "после привязки кнопки нет");
  },
  async loginEmailOff({ page, check, go, noYo }) {
    await go("/?mock=fresh&mock_login=0&mock_email=0");
    await page.getByRole("heading", { name: "Вход в кабинет" }).waitFor();
    await page.getByRole("button", { name: "Войти через Яндекс ID" }).waitFor();
    check((await page.getByRole("button", { name: "Получить код" }).count()) === 0, "почта выключена: формы нет");
    await noYo("вход без почты");
  },
  async expired({ page, check, go, noOverflow, noYo, shot, start }) {
    // Issue #111: доступ к Яндексу перестал работать, плашка на всех экранах, кнопка ведет к подключению
    await start("expired");
    await homeHeading(page).waitFor();
    check(await page.getByText(/Доступ к Яндексу перестал работать/).isVisible(), "плашка с причиной на обзоре");
    check(await page.getByRole("button", { name: "Подключить заново" }).isVisible(), "кнопка у владельца");
    await noOverflow("плашка");
    await noYo("плашка");
    await shot("5-expired-banner");
    await go("/brief");
    await page.getByRole("heading", { name: /Бриф/ }).first().waitFor();
    check(await page.getByText(/Доступ к Яндексу перестал работать/).isVisible(), "плашка и на других экранах");
  },
  async logout({ page, check, go, start }) {
    await start("connected");
    await homeHeading(page).waitFor();
    const nav = page.locator(".v10-header");
    // «Выйти» теперь в меню аккаунта: кнопка с именем, пункты «Настройки аккаунта» и «Выйти»
    const acct = nav.getByRole("button", { name: /Иван/ });
    await acct.click();
    check((await acct.getAttribute("aria-expanded")) === "true", "меню аккаунта открыто (aria-expanded)");
    await page.getByRole("menuitem", { name: "Настройки аккаунта" }).waitFor();
    await page.keyboard.press("Escape");
    check((await page.getByRole("menu").count()) === 0, "Escape закрывает меню аккаунта");
    await acct.click();
    await page.getByRole("menuitem", { name: "Выйти" }).click();
    await page.getByRole("heading", { name: "Вход в кабинет" }).waitFor();
    check(page.url().endsWith("/login"), "после выхода экран входа");
  },

  // «О компании» с автозаполнением (решение 935, раздел 10.2, «путь предпринимателя»): сайт -> пропуск Яндекса и Google ->
  // шаг «О компании» с предзаполненной формой -> пять вопросов нажатиями -> «Подтвердить и продолжить» -> «Блог».
  // Без ввода текста на шаге, не больше 12 нажатий от адреса сайта до «Блога», одна основная кнопка на шаге.
  async companyEntrepreneurPath({ page, check, noOverflow, noYo, shot, start }) {
    await start("fresh", "/connect?step=site&guided=1&mock_company=ready");
    let clicks = 0;
    const click = async (loc) => {
      clicks += 1;
      await loc.click();
    };
    await page.getByRole("heading", { name: "Ваш сайт" }).waitFor();
    await page.locator("#site-url").fill("ventprom.example");
    await click(page.getByRole("button", { name: "Проверить сайт" }));
    await page.getByText(/Определили по коду сайта/).waitFor();
    await click(page.getByRole("button", { name: "Дальше" }));
    await page.getByRole("heading", { name: "Яндекс Метрика" }).waitFor();
    await click(page.getByRole("button", { name: "Пропустить, подключу позже" }).first());
    await page.getByRole("heading", { name: "Яндекс Вебмастер" }).waitFor();
    await click(page.getByRole("button", { name: "Пропустить, подключу позже" }).first());
    const company = page.getByRole("heading", { name: "Проверьте информацию о вашей компании" });
    const google = page.getByRole("heading", { name: "Google: Search Console и GA4" });
    await company.or(google).first().waitFor();
    if (await google.isVisible()) await click(page.getByRole("button", { name: "Пропустить, подключу позже" }).first());
    await company.waitFor();
    check(await page.getByRole("button", { name: /О компании/ }).first().isVisible(), "в шагах мастера есть «О компании»");
    await page.getByText(/Готово: нашли/).waitFor();
    check((await page.locator(".cp textarea").first().inputValue()).length > 0, "форма открывается заполненной");
    check((await page.locator(".cp .btn.primary").count()) === 1, "одна основная кнопка на шаге");
    await noOverflow("шаг «О компании»");
    await noYo("шаг «О компании»");
    await shot("company-step");
    const filledBefore = await page.locator(".cp input, .cp textarea").evaluateAll((els) => els.map((e) => e.value));
    // пять вопросов нажатиями: варианты, а не текст
    for (const name of ["Обслуживание вентиляции", "Частных клиентов", "Екатеринбург", "Больше заявок с сайта", "Не обещать сроки"]) {
      await click(page.getByRole("button", { name, exact: true }).last());
    }
    check((await page.getByRole("button", { name: "Больше заявок с сайта" }).getAttribute("aria-pressed")) === "true", "ответ отмечен");
    const filledAfter = await page.locator(".cp input, .cp textarea").evaluateAll((els) => els.map((e) => e.value));
    check(JSON.stringify(filledBefore) === JSON.stringify(filledAfter), "текст не вводили");
    await click(page.getByRole("button", { name: "Подтвердить и продолжить" }));
    await page.getByRole("heading", { name: "Бриф для ИИ-автора" }).waitFor();
    await noOverflow("Проверка брифа");
    await noYo("Проверка брифа");
    await click(page.getByRole("button", { name: "Подтвердить бриф для ИИ" }));
    await page.getByRole("heading", { name: "Подключение блога" }).waitFor();
    check(clicks <= 12, `не больше 12 нажатий от адреса сайта до «Блога» (было ${clicks})`);
    await shot("company-after");
  },

  // Выключатель не включен (по умолчанию): шага «О компании» в мастере нет, в «Настройках» прежняя анкета с разделами.
  async companyOff({ page, check, start }) {
    await start("connected", "/brief?mock_company=off");
    await page.locator('details[data-setting="brief-company"]').waitFor();
    check((await page.getByText("Проверьте информацию о вашей компании").count()) === 0, "нового экрана нет");
    await page.goto(page.url().replace(/\/brief.*/, "/connect?step=google&guided=1"));
    await page.locator(".wiz-steps").waitFor();
    check((await page.getByRole("button", { name: /^О компании/ }).count()) === 0, "шага «О компании» нет");
  },

  // «Настройки -> О компании» с предложениями после повторного обхода; контакт в «Аккаунте».
  async companySettings({ page, check, noOverflow, noYo, shot, start }) {
    await start("connected", "/brief?mock_company=changes");
    await page.getByText(/На сайте нашли изменения: 2/).waitFor();
    await page.locator('[data-setting="company-services"]').waitFor();
    check((await page.getByRole("button", { name: "Подтвердить изменения" }).count()) === 0, "сведения подтверждены: сводка вместо формы");
    await shot("company-summary");
    await page.getByRole("button", { name: "Изменить сведения" }).click();
    check(await page.getByRole("button", { name: "Подтвердить изменения" }).isDisabled(), "без изменений подтверждать нечего");
    await page.getByRole("heading", { name: "Бриф для ИИ-автора" }).waitFor();
    await page.getByRole("button", { name: "Посмотреть", exact: true }).click();
    await page.getByRole("button", { name: "Принять все" }).click();
    await page.getByText("Новых изменений нет.").waitFor();
    await noOverflow("О компании в настройках");
    await noYo("О компании в настройках");
    await shot("company-settings");
    await page.getByRole("link", { name: "Аккаунт" }).click();
    await openSetting(page, "contact");
    await page.getByRole("heading", { name: "Контактное лицо" }).waitFor();
    check(await page.getByText(/ИИ-автору не передается/).isVisible(), "сказано, что контакт не уходит ИИ-автору");
    await page.goto(page.url().replace(/\/settings.*/, "/connect"));
    await page.getByText("Сообщество ВКонтакте").first().waitFor();
    check((await page.getByRole("heading", { name: "Каналы публикации" }).count()) === 0, "прежних галочек каналов в «Подключениях» нет");
  },

  async connectFresh({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("fresh", "/connect?step=site&guided=1");
    await page.getByRole("heading", { name: "Ваш сайт" }).waitFor();
    check(await page.getByRole("link", { name: "Подключения" }).first().isVisible(), "в меню есть «Подключения»");
    await noOverflow("шаг сайт");
    await noYo("шаг сайт");
    await shot("5-connect-site");
    check((await page.getByRole("radio").count()) === 0, "вопроса про движок до проверки сайта нет");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    check(await page.getByText("Введите адрес сайта").isVisible(), "пустой адрес отклонен");
    await page.locator("#site-url").fill("localhost");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    check(await page.getByText(/внутренний или служебный адрес/).isVisible(), "внутренний адрес отклонен");
    await page.locator("#site-url").fill("ventprom.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Определили по коду сайта/).waitFor();
    check(await page.getByText("WordPress", { exact: true }).first().isVisible(), "движок определился: WordPress");
    check((await page.getByRole("radio").count()) === 0, "движок определился: вопроса про него нет");
    await shot("5b-connect-site-detected");
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("heading", { name: "Яндекс Метрика" }).waitFor();
    await page.getByText("Совпадает с вашим сайтом").waitFor();
    await page.getByText(/Нашли на вашем сайте счетчик/).waitFor();
    check(await page.getByText(/Нашли на вашем сайте счетчик № \d+\./).isVisible(), "статус: найден и есть на аккаунте");
    check(await page.getByRole("radio", { name: /Сайт ВентПром/ }).isChecked(), "найденный счетчик выбран заранее");
    check(await page.getByRole("button", { name: "Все верно" }).isEnabled(), "единственный подходящий счетчик выбран, остается нажать «Все верно»");
    check((await page.getByText(/Старый сайт/).count()) === 0, "чужой счетчик по умолчанию скрыт");
    await noOverflow("шаг метрика");
    await shot("6-connect-metrika");
    await page.getByRole("button", { name: "Показать другие ресурсы этого аккаунта (1)" }).click();
    await page.getByText(/Не выбираются: относятся к другому сайту/).waitFor();
    check((await page.getByRole("radio").count()) === 1, "чужой счетчик раскрыт, но не выбирается");
    await noOverflow("шаг метрика, другие ресурсы");
    await page.getByRole("button", { name: "Все верно" }).click();
    await page.getByRole("heading", { name: "Яндекс Вебмастер" }).waitFor();
    check((await page.getByRole("radio", { name: /old-ventprom/ }).count()) === 0, "чужой сайт Вебмастера выбрать нельзя и по умолчанию его нет");
    await shot("7-connect-webmaster");
    check(await page.getByText(/есть в Вебмастере и подтвержден/).isVisible(), "статус Вебмастера: подтвержден");
    check(await page.getByRole("radio", { name: /^ventprom\.example/ }).isChecked(), "подтвержденный сайт выбран заранее");
    await page.getByRole("button", { name: "Все верно" }).click();
    // Google настроен в демо по умолчанию: между Вебмастером и доступом стоит необязательный шаг Google
    await page.getByRole("heading", { name: "Google: Search Console и GA4" }).waitFor();
    check(await page.getByText("По желанию", { exact: true }).first().isVisible(), "шаг Google помечен «по желанию»");
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).click();
    await page.getByRole("heading", { name: "Подключение блога" }).waitFor();
    // экран «Подключение блога» (docs/CONNECT-BLOG.md, решение 911): статус, одно главное действие по движку (WordPress)
    await page.locator('[data-blog-connect="action_required"]').waitFor();
    check(await page.getByText("Требуется ваше действие").first().isVisible(), "статус: требуется действие, а не «подключено»");
    for (const name of ["Разрешить доступ на сайте", "Передать задачу ИИ-агенту", "Инструкция для разработчика", "Подключить позже"])
      check(await page.getByRole("button", { name, exact: true }).isVisible(), `кнопка «${name}»`);
    check((await page.getByRole("button", { name: "Проверить подключение" }).count()) === 0, "без сохраненного доступа проверять нечего: кнопки нет");
    await noOverflow("экран подключения блога");
    await noYo("экран подключения блога");
    await shot("8a-blog-connect");
    await page.locator('[data-auto="wordpress"]').click();
    await page.getByRole("button", { name: "Разрешить доступ на сайте" }).waitFor(); // блок грузит состояние доступа
    check(await page.getByRole("button", { name: "Разрешить доступ на сайте" }).isVisible(), "главная кнопка «Разрешить доступ на сайте» на шаге");
    check((await page.getByRole("button", { name: "Проверить и сохранить" }).count()) === 0, "ручная форма сначала скрыта");
    await noOverflow("шаг доступа WordPress");
    await page.getByRole("button", { name: /Подключить вручную/ }).click();
    await page.getByRole("button", { name: "Проверить и сохранить" }).waitFor();
    check(await page.getByRole("button", { name: "Проверить и сохранить" }).isVisible(), "ручная форма доступа WordPress открывается запасной ссылкой");
    await go("/guides/wordpress");
    await page.getByRole("heading", { name: /Доступ к сайту на WordPress/ }).waitFor();
    await page.getByText(/подставлено: ventprom\.example/).waitFor();
    check(true, "в инструкцию подставлен домен клиента");
    check(await page.getByText("https://ventprom.example/wp-json/").isVisible(), "в инструкции адрес проверки с доменом клиента");
    check(await page.getByText(/Проверено по справке: 15\.12\.2026/).isVisible(), "у инструкции видна дата проверки");
    check(await page.getByText(/не на живом интерфейсе/).isVisible(), "пометка про живой интерфейс");
    await noOverflow("инструкция");
    await noYo("инструкция");
    await shot("8-guide");
    await go("/connect?step=access&guided=1");
    await page.getByRole("heading", { name: "Подключение блога" }).waitFor();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("heading", { name: "Подключение сохранено" }).waitFor();
    await shot("9-connect-done");
    await go("/");
    await homeHeading(page).waitFor();
    await homeReady(page);
    // Главная (решение 134): в карточке запуска только то, что осталось; готовые вход, сайт, Метрика и Вебмастер не повторяются,
    // их метки на «Подключениях» (Issue #568), а сводка подключений та же
    check(
      (await Promise.all(["login", "site", "metrika", "webmaster"].map((id) => page.locator(`[data-step="${id}"]`).count()))).every((n) => n === 0) &&
        (await page.getByTestId("conn-summary").isVisible()),
      "на главной готовые вход, сайт, Метрика, Вебмастер не повторяются, сводка на месте",
    );
  },

  async connectFailing({ page, check, go, start }) {
    await start("failing", "/connect?step=site&guided=1");
    await page.locator("#site-url").fill("unknown.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/По коду сайта движок определить не удалось/).waitFor();
    await page.getByRole("radio", { name: "Не знаю" }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByText("Яндекс не ответил. Повторите поиск через минуту.").waitFor();
    check((await page.getByRole("link", { name: /Как создать и поставить счетчик/ }).count()) === 0, "при сбое Метрики инструкция «создать счетчик» не навязывается");
    check(await page.getByRole("button", { name: "Повторить поиск" }).isVisible(), "есть повтор поиска");
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).click();
    await page.getByText(/Этого сайта в Вебмастере нет\. Добавлять его самому не нужно/).waitFor();
    check(true, "сбой Метрики не прячет Вебмастер");
    check((await page.getByRole("radio").count()) === 0, "сайты другого адреса не предлагаются к выбору");
    await page.getByRole("button", { name: "Показать другие ресурсы этого аккаунта (2)" }).click();
    await page.getByText("Сайт еще не подтвержден в Вебмастере").waitFor();
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).click();
    await page.getByRole("heading", { name: "Google: Search Console и GA4" }).waitFor();
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).click();
    await page.getByRole("heading", { name: "Подключение блога" }).waitFor();
    // сайт не распознан, блог не найден: главное действие = указать движок (решение 911), помощник рядом; поддомен и записи домена не навязываются (решение 768)
    check(await page.locator("[data-engine-chooser]").isVisible(), "вопрос «На чем сделан сайт?»");
    check(await page.getByRole("button", { name: "Передать задачу ИИ-агенту" }).isVisible(), "помощник рядом");
    check((await page.locator("[data-auto]").count()) === 0, "без способа главной кнопки подключения нет");
    await page.getByText("Другие способы и настройки").click();
    check(await page.getByRole("group", { name: "Где будут выходить статьи?" }).isVisible(), "вопрос, где выходят статьи, в «Других способах»");
    check((await page.getByRole("heading", { name: "Блог на вашем поддомене" }).count()) === 0, "поддомен не навязывается до ответа");
    check((await page.getByRole("button", { name: "Скопировать задание" }).count()) === 0, "задания про записи домена до ответа нет");
    await page.getByRole("radio", { name: /На поддомене/ }).check();
    await page.getByRole("button", { name: "Сохранить ответ" }).click();
    await page.getByRole("heading", { name: "Блог на вашем поддомене" }).waitFor();
    check(await page.getByRole("button", { name: "Подключить блог на поддомене" }).isVisible(), "после ответа «поддомен» есть «Подключить блог на поддомене»");
    check((await page.getByRole("link", { name: "Напишите нам" }).count()) === 0, "на шаге нет тупика «Напишите нам»");
  },

  // Решение 768: блог в разделе сайта (как у Лиды, /blog/): сначала вопрос, подсказка по проверке сайта, без записей домена.
  async blogSection({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("fresh", "/connect?step=site&guided=1");
    await page.locator("#site-url").fill("https://cloudflare.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Определили по коду сайта/).waitFor();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).first().waitFor();
    await go("/connect?step=access&guided=1");
    // экран «Подключение блога»: найденный раздел сразу виден, сами в Тильду не ставим, первым идет помощник, записей домена нет
    await page.locator("[data-blog-address]").waitFor();
    check((await page.locator("[data-blog-address]").innerText()) === "https://cloudflare.example/blog/", "найденный раздел /blog/ показан адресом");
    check(await visible(page.getByText(/Мы нашли блог на вашем сайте/)), "сказано, что блог найден");
    check((await page.getByRole("heading", { name: "Блог на вашем поддомене" }).count()) === 0, "поддомен не навязывается");
    check((await page.locator(".dns-rec").count()) === 0, "записей домена нет");
    await noOverflow(page, "блог найден");
    await noYo(page, "блог найден");
    await shot("blog-section-found");
    await page.getByText("Другие способы и настройки").click();
    const path = page.getByRole("radio", { name: /В разделе моего сайта/ });
    await page.waitForFunction(() => document.querySelector("#blog-place-url") !== null);
    check(await path.isChecked(), "проверка сайта нашла /blog/: раздел отмечен");
    check((await page.getByLabel("Адрес раздела, где выходят статьи").inputValue()) === "https://cloudflare.example/blog/", "адрес раздела подставлен");
    await page.getByRole("button", { name: "Сохранить ответ" }).click();
    // сохранен только адрес: автопубликации нет, с причиной (решение 911), а не «Подключено» и не молчаливая «Ручная публикация»
    await page.locator('[data-blog-connect="manual"]').waitFor();
    check(await page.getByText("Автопубликация не подключена").first().isVisible(), "статус «Автопубликация не подключена»");
    // учетная запись Echo AI для Тильды не включена: главное действие блог на поддомене, а не кнопка-тупик (решение 911)
    check(await page.getByRole("button", { name: "Подключить блог на поддомене" }).isVisible(), "главное действие Тильды без нашей учетной записи");
    check((await page.getByRole("button", { name: "Подключить блог Тильды" }).count()) === 0, "кнопки-тупика Тильды нет");
    check((await page.locator("[data-blog-connect]").getByText(/^Автопубликация доступна/).count()) === 0, "сохраненный адрес не показан успехом");
    check((await page.getByText(/blog\.cloudflare\.example/).count()) === 0, "после ответа «раздел» поддомена нет");
    await page.context().grantPermissions(["clipboard-read", "clipboard-write"]).catch(() => undefined);
    await page.getByRole("button", { name: "Передать задачу ИИ-агенту" }).click();
    await page.locator('[data-blog-connect="developer_pending"]').waitFor();
    check(await page.getByText("Ожидается настройка").first().isVisible(), "статус после передачи агенту");
    await page.getByText("Показать задание").click();
    const task = await page.locator('[data-handoff-panel="agent"] .ai-task-text').innerText();
    check(task.includes("один раз подключить сайт https://cloudflare.example"), "задание на одно подключение сайта, а не на каждую статью");
    check(task.includes("https://cloudflare.example/blog/"), "в задании раздел статей");
    check(!/каждую утвержденную статью/.test(task), "задание не про ручную публикацию каждой статьи");
    await noOverflow(page, "задание агенту");
    await noYo(page, "задание агенту");
    await shot("blog-section-agent");
    // решения 804 и 809: строки «Адрес указан» и «Настроено» (раздел сайта) видны и на телефоне (не прячутся как «Подключено»), у раздела нет зеленой галочки, сводка не «Все подключено»
    await go("/connect");
    const blogRow = page.locator('[data-service="blog"]');
    await blogRow.waitFor();
    for (const [id, label] of [["site", "Адрес указан"], ["blog", "Настроено"]]) {
      const b = page.locator(`[data-service="${id}"] .badge`);
      const seen = await b.evaluate((el) => { const cs = getComputedStyle(el); return { text: el.textContent, hidden: cs.position === "absolute" || cs.clip !== "auto" }; });
      check(seen.text === label && !seen.hidden, `метка «${label}» видна (${JSON.stringify(seen)})`);
    }
    check((await blogRow.locator(".cx-ico.ok").count()) === 0, "у раздела, где статьи ставит клиент, нет зеленой галочки");
    check(!/Все подключено/.test(await page.getByRole("heading", { level: 2 }).first().innerText()), "сводка не «Все подключено»");
  },

  // Сайт как у Лиды (Astro, раздел /blog/): проба узнает генератор, «Подключить через GitHub» сам сохраняет движок и раздел
  // и открывает установку приложения GitHub; после подключения без автослияния «Подключено» (решение 911).
  async blogLida({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("connected", "/connect?step=access&mock_site=astro.example");
    await page.locator('[data-blog-connect="action_required"]').waitFor();
    check((await page.locator("[data-blog-address]").innerText()) === "https://astro.example/blog/", "адрес блога найден");
    const card = page.locator("[data-blog-connect]");
    const visible = await card.evaluate((el) => { const c = el.cloneNode(true); c.querySelectorAll("details").forEach((d) => d.remove()); return c.textContent; });
    check(!/токен|Astro|запрос на слияние|pull request/.test(visible), "до выбора способа нет технических слов");
    await noOverflow(page, "Лида до подключения");
    await shot("blog-lida-start");
    await page.getByRole("button", { name: "Подключить через GitHub" }).click();
    await page.getByRole("button", { name: "Установить приложение Echo AI в GitHub" }).waitFor();
    check(!(await page.locator("[data-app-consent-risks]").getAttribute("open")), "риски согласия свернуты, суть в подписи галочки");
    check(await page.getByRole("button", { name: "Выбрать другой способ" }).isVisible(), "можно вернуться к выбору");
    await noOverflow(page, "Лида: установка приложения");
    await noYo(page, "Лида: установка приложения");
    await shot("blog-lida-auto");
    await go("/connect?step=access&mock_repo=app");
    await page.locator('[data-blog-connect="connected"]').waitFor();
    // PR статей сливает владелец (автослияние не включено): выход статей не обещаем (решение 911, пункт 8)
    check(await page.locator('[data-blog-connect="connected"]').getByText("Подключено", { exact: true }).first().isVisible(), "статус «Подключено»");
    check((await page.getByText("Автопубликация доступна").count()) === 0, "без автослияния «Автопубликация доступна» нет");
    check((await page.locator("[data-auto]").count()) === 0, "после подключения кнопки подключения нет");
    await page.getByRole("button", { name: "Проверить подключение" }).click();
    await page.getByText("Проверили только что: доступ работает.").waitFor();
    await shot("blog-lida-connected");
    await go("/articles?mock_repo=app");
    await page.getByLabel("Статус статьи").waitFor();
    // без автослияния статьи сами не выходят: строка на «Статьях» говорит это (решение 911, пункт 8)
    await page.locator('[data-release-stop="merge"]').waitFor();
    check((await page.getByText(/выходят на сайт сами|Выйдет:/).count()) === 0, "на «Статьях» не обещаем выход без автослияния");
    check((await page.locator("[data-blog-status-line]").count()) === 0, "о выходе статей одно сообщение");
  },

  // Решение 768, остаток блога на поддомене (случай Лиды): был начат поддомен, потом клиент ответил «в разделе сайта».
  // Блока поддомена, статуса «Ждет подтверждения домена» и задания про записи домена нет; обратный ответ возвращает поддомен,
  // а раздела /blog/ при поддомене нет.
  async blogLeftover({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("fresh", "/connect?step=site&guided=1");
    await page.locator("#site-url").fill("https://nocounter.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Определили по коду сайта/).waitFor();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).first().waitFor();
    await go("/connect?step=access&guided=1");
    await page.getByText("Другие способы и настройки").click();
    await page.getByRole("radio", { name: /На поддомене/ }).check();
    await page.getByRole("button", { name: "Сохранить ответ" }).click();
    await page.getByRole("heading", { name: "Блог на вашем поддомене" }).waitFor();
    await page.getByRole("button", { name: "Подключить блог", exact: true }).click();
    await page.getByText("Ждет подтверждения домена").waitFor();
    check((await page.getByText(/в разделе вашего сайта/).count()) === 0, "при поддомене раздела /blog/ нет");
    await noOverflow(page, "поддомен начат");
    await shot("blog-leftover-subdomain");
    // меняем ответ: сначала выключать блог не нужно, он не подтвержден
    await page.getByRole("button", { name: "Изменить" }).click();
    await page.getByRole("radio", { name: /В разделе моего сайта/ }).check();
    await page.getByLabel("Адрес раздела, где выходят статьи").fill("nocounter.example/blog/");
    await page.getByRole("button", { name: "Сохранить ответ" }).click();
    await page.locator('[data-blog-connect="manual"]').waitFor();
    check((await page.getByText("Ждет подтверждения домена").count()) === 0, "после ответа «раздел» статуса ожидания домена нет");
    check((await page.getByRole("heading", { name: "Блог на вашем поддомене" }).count()) === 0, "блока поддомена нет");
    check((await page.locator(".dns-rec").count()) === 0, "записей домена нет");
    check((await page.getByText(/blog\.nocounter\.example/).count()) === 0, "поддомена blog.* нет на экране");
    await noOverflow(page, "раздел после поддомена");
    await noYo(page, "раздел после поддомена");
    await shot("blog-leftover-section");
    // и обратно: поддомен возвращает карточку блога, а раздела нет
    await page.getByRole("button", { name: "Изменить" }).click();
    await page.getByRole("radio", { name: /На поддомене/ }).check();
    await page.getByRole("button", { name: "Сохранить ответ" }).click();
    await page.getByRole("heading", { name: "Блог на вашем поддомене" }).waitFor();
    check((await page.getByText(/Статьи будут выходить в разделе/).count()) === 0, "при поддомене блока раздела нет");
    check((await page.getByText(/https:\/\/nocounter\.example\/blog\//).count()) === 0, "при поддомене адреса раздела /blog/ нет");
  },

  // Issue #669: записи домена шагами «как в панели», состояние у каждой записи и «Скопировать задание».
  async blogDnsGuide({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("fresh", "/connect?step=site&guided=1");
    await page.locator("#site-url").fill("https://nocounter.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Определили по коду сайта/).waitFor();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).first().waitFor();
    await go("/connect?step=access&guided=1");
    await page.getByText("Другие способы и настройки").click();
    // решение 768: блог на поддомене только по ответу клиента
    await page.getByRole("radio", { name: /На поддомене/ }).check();
    await page.getByRole("button", { name: "Сохранить ответ" }).click();
    await page.getByRole("heading", { name: "Блог на вашем поддомене" }).waitFor();
    // Случай владельца: в поле вставлен адрес с путем. Подсказка у поля и видна на экране (на телефоне тоже), запрос не уходит.
    await page.getByRole("button", { name: "Другой адрес" }).click();
    await page.getByLabel("Адрес блога").fill("https://nocounter.example/blog/");
    await page.getByRole("button", { name: "Подключить блог", exact: true }).click();
    const note = page.getByRole("alert").filter({ hasText: "сделать нельзя" });
    await note.waitFor();
    check(await note.isVisible(), "подсказка про адрес с путем у поля");
    const vh = page.viewportSize()?.height ?? 0;
    const noteHandle = await note.elementHandle();
    try {
      await page.waitForFunction((el) => {
        const r = el.getBoundingClientRect();
        return r.height > 0 && r.top >= 0 && r.bottom <= window.innerHeight;
      }, noteHandle);
    } finally {
      await noteHandle?.dispose();
    }
    const box2 = await note.boundingBox();
    check(Boolean(box2) && box2.y >= 0 && box2.y + box2.height <= vh, `подсказка в пределах экрана (y=${box2?.y}, экран ${vh})`);
    await page.getByRole("button", { name: "Подставить blog.nocounter.example" }).click();
    check((await page.getByLabel("Адрес блога").inputValue()) === "blog.nocounter.example", "«Подставить» ставит имя");
    await page.getByRole("button", { name: "Подключить блог", exact: true }).click();
    // После подключения статус перечитывается и карточка переезжает из свернутого раздела наверх, заново загружаясь:
    // проверки ждут ее на новом месте, иначе они попадают в миг переезда.
    await page.locator("[data-blog-more] #blog-h").waitFor({ state: "detached" });
    await page.getByText("Откройте настройки домена").waitFor();
    check((await page.getByText("Подробнее для специалиста").count()) === 0, "блока «для специалиста» нет");
    check(!(await page.locator("details", { has: page.locator("summary", { hasText: "Настройки блога" }) }).last().getAttribute("open")), "настройки подключенного блога свернуты");
    check(await page.getByText("Добавьте запись", { exact: true }).isVisible(), "шаг 2 называет, что добавить");
    check(await page.getByText("Проверьте", { exact: true }).isVisible(), "есть шаг проверки");
    const rec = page.locator('[data-record="cname"]').first();
    check((await rec.locator(".dns-val .mono").first().innerText()) === "blog", "короткое имя записи первым");
    check(await rec.getByText("blog.nocounter.example", { exact: true }).isVisible(), "полное имя записи рядом");
    check(await rec.getByText("еще не проверяли").isVisible(), "состояние у записи до проверки");
    await noOverflow("записи домена");
    await noYo("записи домена");
    await shot("blog-dns-steps");
    // Задание для ИИ: текст виден по раскрытию и совпадает с тем, что копирует кнопка (буфер в браузере проверки может быть недоступен).
    await page.getByText("Показать текст задания").click();
    const task = await page.locator("[data-ai-task] pre").innerText();
    check(task.includes("Задание: добавить записи домена для блога на поддомене blog.nocounter.example"), "задание называет поддомен");
    check(task.includes("Значение: 0123456789abcdef0123456789abcdef.b.echo-ai.tech."), "задание с точным значением");
    check(task.includes("Нельзя:") && task.includes("dig +short CNAME blog.nocounter.example @1.1.1.1"), "задание: что не менять и как проверить");
    await page.context().grantPermissions(["clipboard-read", "clipboard-write"]).catch(() => undefined);
    await page.getByRole("button", { name: "Скопировать задание" }).click();
    await page.getByText(/Задание скопировано|выделите его вручную/).first().waitFor();
    const copied = await page.evaluate(() => navigator.clipboard.readText()).catch(() => null);
    if (copied !== null) check(copied === task, "в буфере ровно текст задания");
    await noOverflow("задание для ИИ");
    await shot("blog-dns-ai");
    // Первая проверка в демо «не находит» запись, вторая находит.
    await page.getByRole("button", { name: "Проверить запись" }).click();
    await rec.getByText("не найдена").waitFor();
    check(await page.getByText("Найдено: 0 из 1").isVisible(), "итог проверки числом");
    check(await page.getByText("Если не получилось").isVisible(), "после неудачной проверки есть что делать");
    await noOverflow("запись не найдена");
    await shot("blog-dns-missing");
    await page.getByRole("button", { name: "Проверить запись" }).click();
    await page.getByText(/Домен подтвержден\. .*https:\/\/blog\.nocounter\.example\//).waitFor();
    check(!(await rec.isVisible()), "после подтверждения записи свернуты");
    check(await page.locator(".badge", { hasText: "Домен подтвержден" }).isVisible(), "домен подтвержден");
    check((await page.locator("[data-ai-task]").count()) === 0, "после подтверждения задание для ИИ не показывается");
  },

  async connectEmpty({ page, check, go, start }) {
    await start("empty", "/connect?step=site&guided=1");
    await page.locator("#site-url").fill("https://nocounter.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Определили по коду сайта/).waitFor();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByText(/Создавать его самому не нужно: на последнем шаге нажмите «Настроить сайт»/).waitFor();
    check((await page.getByRole("link", { name: /как создать и поставить счетчик/i }).count()) === 1, "ручная инструкция остается запасной и показана один раз");
    await page.getByRole("link", { name: "как создать и поставить счетчик самому" }).click();
    await page.getByRole("heading").first().waitFor();
    check(page.url().endsWith("/guides/metrika-create-counter"), "ссылка ведет на инструкцию по созданию счетчика");
    await page.getByText(/подставлено: nocounter\.example/).waitFor();
    check(true, "в инструкции домен клиента");
    await page.goto(page.url().replace("metrika-create-counter", "net-takoj"));
    await page.getByText("Такой инструкции нет").waitFor();
    check(true, "незнакомая инструкция: понятный экран");
  },

  async connectForeign({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("fresh", "/connect?step=site&guided=1");
    await page.locator("#site-url").fill("foreign.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Определили по коду сайта/).waitFor();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByText(/Нашли на вашем сайте счетчик/).waitFor();
    check(await page.getByText(/но на подключенном Яндексе его нет/).isVisible(), "статус: найден, но не на аккаунте");
    check(await page.getByText("77777777").first().isVisible(), "номер найденного счетчика показан");
    check(await page.getByRole("button", { name: "Дальше" }).isDisabled(), "чужой счетчик не выбирается за клиента");
    await noOverflow("чужой счетчик");
    await noYo("чужой счетчик");
    await shot("16-connect-foreign");
    await page.getByRole("link", { name: "Что делать" }).click();
    await page.getByRole("heading", { name: /чужом аккаунте/ }).waitFor();
    check(page.url().includes("counter=77777777"), "номер счетчика передан в инструкцию");
    check(await page.getByText(/На сайте foreign\.example стоит счетчик № 77777777/).isVisible(), "инструкция подставила домен и номер");
    await shot("17-guide-foreign");
    await page.goBack();
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).click();
    await page.getByText(/Этого сайта в Вебмастере нет\. Добавлять его самому не нужно/).waitFor();
    check((await page.getByRole("link", { name: "Как добавить сайт и подтвердить его" }).count()) === 0, "Вебмастер: добавлять сайт руками не просим");
  },

  async connectNoData({ page, check, go, noOverflow, shot, start }) {
    await start("fresh", "/connect?step=site&guided=1");
    await page.locator("#site-url").fill("closed.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Сайт проверить не удалось\. Сайт не отвечает или закрыт/).waitFor();
    check((await page.getByRole("radio").count()) === 6, "движок не определен: вопрос про него остается");
    await shot("18-connect-no-data");
    await page.getByRole("radio", { name: "WordPress" }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("heading", { name: "Яндекс Метрика" }).waitFor();
    await page.getByText(/Ниже счетчики, подходящие к адресу сайта/).waitFor();
    check((await page.getByRole("link", { name: /Что делать|Как создать/ }).count()) === 0, "нет данных: инструкция не навязывается");
    check(await page.getByRole("button", { name: "Дальше" }).isDisabled(), "без выбора счетчика дальше нельзя");
    await noOverflow("нет данных");
    await go("/connect?step=site&guided=1");
    await page.locator("#site-url").fill("ratelimited.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/раз в полминуты/).waitFor();
    check((await page.getByRole("radio").count()) === 6, "проверка недоступна: движок выбирается вручную");
    await page.locator("#site-url").fill("broken.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Проверка сайта сейчас недоступна/).waitFor();
    check(!(await page.locator("body").innerText()).includes("http_500"), "код ошибки сервера клиенту не показан");
  },

  async connectUnverified({ page, check, go, noYo, start }) {
    await start("fresh", "/connect?step=site&guided=1");
    await page.locator("#site-url").fill("old-ventprom.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Сайт проверить не удалось/).waitFor();
    await page.getByRole("radio", { name: "Битрикс" }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).click();
    await page.getByText(/но он еще не подтвержден/).waitFor();
    await page.getByRole("link", { name: "Как подтвердить сайт" }).click();
    await page.getByRole("heading", { name: /Вебмастер/ }).first().waitFor();
    await page.getByText("https://old-ventprom.example").first().waitFor();
    await page.getByText(/Для вашего сайта на Битриксе проще всего/).waitFor();
    check(true, "в инструкции адрес сайта клиента и совет только для его движка");
    check((await page.getByText(/Для вашего сайта на Тильде/).count()) === 0, "чужие движки не показаны");
    await noYo("инструкция Вебмастера");
  },

  async connectReopen({ page, check, go, start }) {
    // Проверка сайта не повторяется при каждом заходе в мастер: последний результат берется с сервера.
    await start("fresh", "/connect?step=site&guided=1");
    await page.locator("#site-url").fill("foreign.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Определили по коду сайта/).waitFor();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByText(/Нашли на вашем сайте счетчик/).waitFor();
    await page.reload();
    await page.getByText(/Нашли на вашем сайте счетчик/).waitFor();
    check(await page.getByText(/но на подключенном Яндексе его нет/).isVisible(), "после перезагрузки результат проверки на месте");
  },

  async connectHub({ page, check, go, noOverflow, noYo, shot, start }) {
    // Issue #437: экран «Подключения»: любой порядок, пропуск и возврат, мастер не обязателен.
    await start("fresh", "/connect");
    await page.getByRole("heading", { name: "Подключения", level: 1 }).waitFor();
    const card = (id) => page.locator(`[data-service="${id}"]`);
    check((await page.getByRole("heading", { name: "Ваш сайт" }).count()) === 0, "первым открывается экран подключений, а не мастер");
    check(await page.getByRole("link", { name: "Подключения" }).first().isVisible(), "в меню есть «Подключения»");
    check(await card("metrika").getByText(/Сначала нужен адрес сайта/).isVisible(), "Метрика без сайта: объяснение, формы нет");
    check((await page.getByLabel("Адрес сайта").count()) === 1 && (await card("site").getByLabel("Адрес сайта").isVisible()), "на пустом экране одна форма адреса, в строке «Сайт и движок»");
    check((await page.getByRole("button", { name: "Указать сайт здесь" }).count()) === 0, "в других строках «Указать сайт здесь» нет");
    check((await page.locator(".btn.primary").count()) === 1, "на экране одна синяя кнопка (в раскрытом шаге)");
    // Демо-сервер сообщает google_available: карточка Google стоит рядом с Вебмастером и тоже ждет сайт (Issue #333).
    check((await card("google").count()) === 1 && (await card("google").getAttribute("data-state")) === "not_connected", "карточка Google есть, пока не подключена");
    await noOverflow("экран подключений");
    await noYo("экран подключений");
    await shot("20-hub-empty");
    // 1. сайт вводится прямо в строке «Сайт и движок»
    await card("site").getByLabel("Адрес сайта").fill("ventprom.example");
    await card("site").getByRole("button", { name: "Сохранить сайт" }).click();
    await page.locator('[data-service="site"][data-state="connected"]').waitFor(); // на телефоне текст «Подключено» скрыт, состояние в data-state
    check(true, "сайт сохранен из строки сайта");
    // 2. Вебмастер раньше Метрики
    await card("webmaster").getByRole("link", { name: "Продолжить" }).click();
    await page.getByRole("heading", { name: "Яндекс Вебмастер" }).waitFor();
    check((await page.getByRole("list", { name: "Шаги подключения" }).count()) === 0, "прямое открытие: полосы шагов нет, порядок не навязан");
    await page.getByText(/есть в Вебмастере и подтвержден/).waitFor();
    await page.getByRole("button", { name: "Все верно" }).click();
    await page.getByRole("heading", { name: "Подключения", level: 1 }).waitFor();
    await page.locator('[data-service="webmaster"][data-state="connected"]').waitFor(); // на телефоне текст «Подключено» скрыт, состояние в data-state
    await card("metrika").getByText("В процессе", { exact: true }).waitFor();
    check(true, "Метрика ждет, Вебмастер подключен раньше нее");
    await shot("21-hub-webmaster-first");
    // 3. пропуск Метрики: не ошибка, переживает перезагрузку
    await card("metrika").getByRole("button", { name: "Еще: Яндекс Метрика" }).click();
    await page.getByRole("menuitem", { name: "Пропустить" }).click();
    await card("metrika").getByText("Пропущено", { exact: true }).waitFor();
    check((await page.locator('[role="alert"]').count()) === 0, "пропуск не показан как ошибка");
    check(await page.evaluate(() => document.activeElement?.getAttribute("aria-label") === "Еще: Яндекс Метрика"), "после пропуска фокус на «⋯» этой строки, не на body");
    check(await page.getByRole("status").getByText(/Пропущено: Яндекс Метрика/).isVisible(), "пропуск объявлен уведомлением");
    await page.reload();
    await card("metrika").getByText("Пропущено", { exact: true }).waitFor();
    check(await card("metrika").getByText(/можно подключить позже/).isVisible(), "после перезагрузки пропуск на месте");
    await shot("22-hub-skipped");
    await go("/");
    await homeHeading(page).waitFor();
    await homeReady(page);
    check(await page.getByText(/Пропущено, можно подключить позже/).first().isVisible(), "обзор: пропущенное не «не сделано»");
    // Issue #568: второго списка подключений на обзоре нет, сводка из того же источника, что у экрана «Подключения».
    check(await page.getByTestId("conn-summary").getByText(/пропущено: 1/).isVisible(), "на обзоре сводка подключений с пропуском");
    check((await page.locator("#conn-h").count()) === 0, "на обзоре нет второго блока подключений");
    await noOverflow("обзор с пропуском");
    await noYo("обзор с пропуском");
    // 4. возврат: пропущенное подключается напрямую
    await go("/connect");
    await card("metrika").getByRole("link", { name: "Подключить" }).click();
    await page.getByRole("heading", { name: "Яндекс Метрика" }).waitFor();
    await page.getByRole("button", { name: "Все верно" }).click();
    await page.getByRole("heading", { name: "Подключения", level: 1 }).waitFor();
    await page.locator('[data-service="metrika"][data-state="connected"]').waitFor(); // на телефоне текст «Подключено» скрыт, состояние в data-state
    check(true, "пропущенная Метрика подключена после возврата");
    // 5. отключение с подтверждением
    await card("metrika").getByRole("button", { name: "Еще: Яндекс Метрика" }).click();
    await page.getByRole("menuitem", { name: "Отключить" }).click();
    await card("metrika").getByText(/Доступ к Яндексу остается/).waitFor();
    await card("metrika").getByRole("button", { name: "Да, отключить" }).click();
    await card("metrika").getByText("В процессе", { exact: true }).waitFor();
    check((await card("webmaster").getAttribute("data-state")) === "connected", "отключение Метрики не трогает Вебмастер");
    await shot("23-hub-disconnected");
  },

  async connectGuided({ page, check, start, noOverflow, shot }) {
    // Помощник по шагам открывается синей кнопкой раскрытого шага (guided=1): шаги кликаются в любом порядке, ничего не блокируется.
    await start("fresh", "/connect");
    check((await page.getByRole("link", { name: "Пройти по шагам" }).count()) === 0, "кнопки «Пройти по шагам» нет: список сам ведет по шагам");
    // ссылка закрытой строки открывает шаг напрямую, без помощника; без сайта шаг не заблокирован
    await page.locator('[data-service="webmaster"]').getByRole("link").click();
    await page.getByRole("heading", { name: "Яндекс Вебмастер" }).waitFor();
    check(!page.url().includes("guided"), "ссылка закрытой строки открывает шаг напрямую, без помощника");
    check(await page.getByLabel("Адрес сайта").isVisible(), "без сайта шаг не заблокирован: адрес вводится на месте");
    await page.getByRole("link", { name: "Все подключения" }).click();
    await page.getByRole("heading", { name: "Подключения", level: 1 }).waitFor();
    // сайт вводится в раскрытой строке, затем синяя кнопка следующего шага ведет в помощник (guided=1)
    await page.locator('[data-service="site"]').getByLabel("Адрес сайта").fill("ventprom.example");
    await page.locator('[data-service="site"]').getByRole("button", { name: "Сохранить сайт" }).click();
    await page.locator('[data-service="site"][data-state="connected"]').waitFor();
    await page.locator(".cx-row.is-open .btn.primary").click();
    await page.getByRole("heading", { name: "Яндекс Метрика" }).waitFor();
    check(page.url().includes("guided=1"), "синяя кнопка раскрытого шага открывает помощника (guided=1)");
    const bar = page.getByRole("list", { name: "Шаги подключения" });
    await bar.getByRole("button", { name: /Вебмастер/ }).click();
    await page.getByRole("heading", { name: "Яндекс Вебмастер" }).waitFor();
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).click();
    // Google настроен в демо: после Вебмастера шаг Google, затем доступ
    await page.getByRole("heading", { name: "Google: Search Console и GA4" }).waitFor();
    check(await bar.getByRole("button", { name: "Вебмастер, пропущено" }).isVisible(), "пропущенный Вебмастер помечен в полосе");
    await page.getByRole("link", { name: "Все подключения" }).waitFor();
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).click();
    await page.getByRole("heading", { name: "Подключение блога" }).waitFor();
    check(page.url().includes("guided=1"), "в помощнике «Пропустить» ведет к следующему шагу");
    check(await bar.getByRole("button", { name: "Google, пропущено" }).isVisible(), "пропущенный Google помечен в полосе");
    check(await bar.getByRole("button", { name: "Вебмастер, пропущено" }).isVisible(), "пропущенный шаг помечен в полосе");
    await noOverflow("помощник");
    await shot("24-guided-skipped");
    await bar.getByRole("button", { name: /Метрика/ }).click();
    await page.getByRole("heading", { name: "Яндекс Метрика" }).waitFor();
    await page.getByRole("link", { name: "Все подключения" }).click();
    await page.getByRole("heading", { name: "Подключения", level: 1 }).waitFor();
    await page.locator('[data-service="webmaster"]').getByText("Пропущено", { exact: true }).waitFor({ timeout: 5000 });
    await page.locator('[data-service="google"]').getByText("Пропущено", { exact: true }).waitFor({ timeout: 5000 });
    check(true, "экран подключений видит пропуск, сделанный в помощнике");
  },

  async brief({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("fresh", "/brief");
    // Заголовок одинаковый у загрузки и готового экрана: ждем само поле формы.
    await page.locator("#f-company").waitFor();
    await openSetting(page, "brief-contact");
    check(await page.getByText("Только у нас на сервере").first().isVisible(), "контакты помечены как остающиеся на сервере");
    check((await page.getByText("Читает ИИ-автор", { exact: true }).count()) === 0, "у облачных полей нет метки на каждом поле");
    check((await page.getByText("Сохранено", { exact: true }).count()) === 0, "у пустых разделов нет метки «Сохранено» (Issue #569)");
    await noOverflow("бриф");
    await noYo("бриф");
    await shot("10-brief");
    await page.locator("#f-company").fill("Монтаж вентиляции, пишите ivan@firma.ru");
    await page.getByRole("region", { name: "О компании" }).getByRole("button", { name: "Сохранить" }).click();
    check(await page.getByText(/похоже на адрес почты/).isVisible(), "почта в облачном поле блокирует сохранение");
    await page.locator("#f-company").fill("Монтаж и обслуживание вентиляции");
    await page.locator("#f-services").fill("Приточная вентиляция");
    await page.locator("#f-regions").fill("Челябинск");
    await page.getByRole("region", { name: "О компании" }).getByRole("button", { name: "Сохранить" }).click();
    await page.getByText("Сохранено: О компании").waitFor();
    check(await page.getByText("Сохранено", { exact: true }).first().isVisible(), "у сохраненного раздела метка «Сохранено»");
    await page.reload();
    await page.locator('details[data-setting="brief-company"]').waitFor();
    check(!(await page.locator('details[data-setting="brief-company"]').evaluate((el) => el.open)), "заполненный раздел свернут");
    check((await page.locator("#f-company").inputValue()) === "Монтаж и обслуживание вентиляции", "бриф сохранился после перезагрузки");
    await go("/");
    await homeReady(page);
    // заполненный бриф: шаг выполнен, в карточке запуска его больше нет
    check((await page.locator('[data-step="brief"]').count()) === 0, "бриф заполнен: шага нет среди оставшихся");
  },

  async briefDraft({ page, check, noOverflow, noYo, shot, start }) {
    // Несохраненные правки анкеты не пропадают молча (Issue #694): переход в меню и обновление страницы.
    await start("fresh", "/brief");
    await openSetting(page, "brief-experience");
    await openSetting(page, "brief-rules");
    await page.locator("#f-experience").fill("С 2010 года, 120 объектов");
    await page.locator("#f-tone").fill("Спокойно, по делу");
    await clientNav(page).getByRole("link", { name: "Обзор" }).click();
    await homeHeading(page).waitFor();
    // Анкета во вкладке «О компании» раздела «Настройки».
    await clientNav(page).getByRole("link", { name: "Настройки" }).click();
    await page.locator("nav.tabs").getByRole("link", { name: "О компании" }).click();
    await page.locator("#f-experience").waitFor();
    check((await page.locator("#f-experience").inputValue()) === "С 2010 года, 120 объектов", "правка «Опыт компании» вернулась после перехода в меню");
    check((await page.locator("#f-tone").inputValue()) === "Спокойно, по делу", "правка «Тон текстов» вернулась после перехода в меню");
    check((await page.getByText(/Вернули правки, которые вы не сохранили/).count()) === 2, "у двух разделов плашка о вернувшихся правках");
    await noOverflow("анкета с вернувшимися правками");
    await noYo("анкета с вернувшимися правками");
    await shot("10b-brief-draft");
    // Обновление страницы: браузер переспрашивает (beforeunload), после согласия правки на месте
    let asked = false;
    page.once("dialog", (d) => {
      asked = d.type() === "beforeunload";
      void d.accept();
    });
    await page.reload();
    await page.locator("#f-experience").waitFor();
    check(asked, "при обновлении с несохраненными правками браузер переспросил");
    check((await page.locator("#f-experience").inputValue()) === "С 2010 года, 120 объектов", "правка на месте после обновления страницы");
    // Сохранение раздела: правки забыты, плашки нет
    await page.getByRole("region", { name: "Опыт и источники" }).getByRole("button", { name: "Сохранить" }).click();
    await page.getByText("Сохранено: Опыт и источники").waitFor();
    await page.getByRole("region", { name: "Тон и правила" }).getByRole("button", { name: "Отменить правки" }).click();
    check((await page.locator("#f-tone").inputValue()) === "", "«Отменить правки» вернула сохраненное");
    check((await page.getByText(/Вернули правки/).count()) === 0, "после сохранения и отмены плашек нет");
  },

  // Поручение владельца 21.12.2026: короткие «Настройки».
  async settingsGroups({ page, check, noOverflow, noYo, shot, start }) {
    await start("connected", "/settings");
    await page.locator('details[data-setting="login-methods"]').waitFor();
    check((await page.locator("details[data-setting][open]").count()) === 0, "настройки открываются свернутыми");
    await noOverflow("настройки группами");
    await noYo("настройки группами");
    await shot("settings-groups");
  },

  // Канал через общего бота Echo AI: из «Настроек» в «Подключения», код, найденный канал, подтверждение.
  async telegramChannel({ page, check, noOverflow, noYo, shot, start }) {
    await start("connected", "/settings");
    const row = page.locator('[data-setting="telegram"]');
    await row.getByText("Не подключен").waitFor();
    await row.getByRole("link").click();
    const card = page.getByRole("region", { name: "Telegram-канал" });
    await card.getByRole("button", { name: "Подключить Telegram" }).click();
    await card.getByText("kanal-DemoCodeDemoCodeDemo12").waitFor();
    check((await card.getByRole("link", { name: "Добавить в Telegram" }).getAttribute("href"))?.startsWith("https://t.me/"), "ссылка на бота ведет в Telegram");
    await noOverflow("код Telegram-канала");
    await noYo("код Telegram-канала");
    await shot("telegram-code");
    await card.getByText("Это ваш?").waitFor({ timeout: 20_000 });
    check(await card.getByText("Не подключен").isVisible(), "найденный канал сам не подключается");
    await noOverflow("найденный Telegram-канал");
    await shot("telegram-found");
    await card.getByRole("button", { name: "Да, разрешить и подключить" }).click();
    await card.getByText("Канал подключен, анонсы новых статей включены.").waitFor();
    const auto = card.getByRole("checkbox", { name: /^Публиковать анонсы новых статей .*автоматически$/ });
    check(await auto.isChecked(), "подтверждение канала включает анонсы");
    await noYo("подключенный Telegram-канал");
    await noOverflow("подключенный Telegram-канал");
    await shot("telegram-connected");
    // анонс статьи виден до выхода, согласовывать его не нужно, снять можно
    await clientNav(page).getByRole("link", { name: "Статьи" }).click();
    await page.getByRole("link", { name: /Расчет воздухообмена/ }).first().click();
    const news = page.locator('[data-announcement="tg"]');
    await page.getByRole("tab", { name: /^Telegram/ }).click();
    await news.getByText("Выйдет после статьи").waitFor();
    await news.getByText(/Разбираем расчет по шагам/).waitFor();
    await noOverflow("анонс статьи");
    await noYo("анонс статьи");
    await shot("article-announcement");
    await news.getByRole("button", { name: "Не публиковать анонс" }).click();
    await news.getByRole("button", { name: "Да, не публиковать" }).click();
    await news.getByText("Не публикуем").waitFor();
    await page.getByRole("tab", { name: "Сайт" }).click();
    check(await page.locator(".decision").getByRole("button", { name: "Утвердить" }).isVisible(), "статья по-прежнему ждет решения");
    await clientNav(page).getByRole("link", { name: "Настройки" }).click();
    await row.getByRole("link").click();
    await auto.click();
    await card.getByText(/Анонсы выключены/).waitFor();
    check(!(await auto.isChecked()), "анонсы выключаются одним нажатием");
    await clientNav(page).getByRole("link", { name: "Настройки" }).click();
    await row.getByText("ВентПром: вентиляция").waitFor();
  },

  async vkCommunity({ page, check, noOverflow, noYo, shot, start }) {
    await start("connected", "/settings");
    const row = page.locator('[data-setting="vk"]');
    await row.getByText("Не подключено").waitFor();
    await row.getByRole("link").click();
    const card = page.getByRole("region", { name: "Сообщество ВКонтакте" });
    await card.getByRole("button", { name: "Подключить ВКонтакте" }).click();
    await card.getByLabel("Скопируйте ключ сюда").fill("vk1.a." + "D".repeat(60));
    await noOverflow("форма ключа ВКонтакте");
    await noYo("форма ключа ВКонтакте");
    await shot("vk-form");
    await card.getByRole("button", { name: "Разрешить и подключить" }).click();
    await card.getByText("Сообщество подключено, анонсы новых статей включены.").waitFor();
    check((await card.locator("input[type=password]").count()) === 0, "ключ после подключения с экрана убран");
    const auto = card.getByRole("checkbox", { name: "Публиковать анонсы новых статей автоматически" });
    check(await auto.isChecked(), "подключение включает анонсы");
    await noOverflow("подключенное сообщество ВКонтакте");
    await shot("vk-connected");
    await auto.click();
    await card.getByText(/Анонсы выключены/).waitFor();
    check(!(await auto.isChecked()), "анонсы выключаются одним нажатием");
    await clientNav(page).getByRole("link", { name: "Настройки" }).click();
    await row.getByText("ВентПром: вентиляция").waitFor();
  },

  async revoke({ page, check, go, shot, start }) {
    await start("connected", "/settings");
    await openSetting(page, "connections");
    await page.getByRole("button", { name: "Отозвать доступ" }).click();
    check(await page.getByText("Отозвать доступ у нас?").isVisible(), "просит подтверждение");
    await shot("11-revoke-confirm");
    await page.getByRole("button", { name: "Да, отозвать" }).click();
    await page.getByRole("button", { name: "Подключить Метрику и Вебмастер" }).waitFor();
    check(await page.locator(".badge", { hasText: "Отозвано" }).isVisible(), "статус «Отозвано»");
    await go("/");
    // причина живет в сложенном блоке; снаружи она мелькала только до загрузки чисел, и ожидание зависело от скорости
    await page.getByText(/Яндекс не подключен/).first().waitFor();
    const more = page.locator("details.v10-more");
    await more.locator("> summary").click();
    await more.getByText(/Доступ к Яндексу отозван/).first().waitFor();
  },

  async member({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("member");
    await homeHeading(page).waitFor();
    await go("/connect");
    await page.getByText(/настраивает владелец вашего клиента/).waitFor();
    check((await page.locator("#site-url").count()) === 0, "не владелец не видит форму сайта");
    await noOverflow("подключение для участника");
    await noYo("подключение для участника");
    await shot("15-member-connect");
    await go("/settings");
    await openSetting(page, "connections");
    await page.getByText("Подключение Яндекса меняет только владелец клиента.", { exact: true }).waitFor();
    check((await page.getByRole("button", { name: "Отозвать доступ" }).count()) === 0, "не владелец не видит «Отозвать доступ»");
    check((await page.getByRole("button", { name: "Подключить Метрику и Вебмастер" }).count()) === 0, "не владелец не видит «Подключить»");
  },

  async connectReturn({ page, check, go, start }) {
    await start("fresh", "/?connect_error=scopes_missing");
    await page.getByText(/Яндекс выдал не все права/).waitFor();
    check(!page.url().includes("connect_error"), "код ошибки убран из адреса");
    await go("/?connect_error=strannyj");
    await page.getByText(/код: strannyj/).waitFor();
    await go("/?connected=1");
    await page.getByText(/Яндекс подключен\. Что осталось сделать/).waitFor();
    // Подключали с шага мастера (Issue #577): возврат на тот же шаг, а не на «Обзор»
    await start("connected", "/connect?step=metrika&guided=1");
    await page.getByRole("heading", { name: "Яндекс Метрика" }).waitFor();
    await page.evaluate(() => sessionStorage.setItem("echo.connect.return.v1", JSON.stringify({ provider: "yandex", path: "/connect?step=metrika&guided=1", at: Date.now() })));
    await go("/?connected=1");
    await page.getByRole("heading", { name: "Яндекс Метрика" }).waitFor();
    await page.getByText("Яндекс подключен.", { exact: true }).waitFor();
    check(page.url().includes("/connect?step=metrika") && !page.url().includes("connected="), "возврат на шаг мастера, параметры убраны из адреса");
    // Подключали с экрана «Подключения» (Issue #695): возврат туда же, а не на «Обзор»
    await page.evaluate(() => sessionStorage.setItem("echo.connect.return.v1", JSON.stringify({ provider: "yandex", path: "/connect", at: Date.now() })));
    await go("/?connected=1");
    await page.getByRole("heading", { name: "Подключения", level: 1 }).waitFor();
    await page.getByText(/^Яндекс подключен\./).first().waitFor();
    check(new URL(page.url()).pathname === "/connect" && !page.url().includes("connected="), "возврат на «Подключения», параметры убраны из адреса");
    check((await page.getByText(/на экране «Подключения»/).count()) === 0, "плашка не отправляет на тот же экран");
  },

  async adminKeys({ page, check, go, noOverflow, noYo, shot }) {
    // Админка: «Ключи ИИ» видит только админ. Сам ключ после сохранения нигде не показывается.
    const SECRET = "sk-E2E-SECRET-5f3a9c1d";
    await go("/?mock=admin&mock_login=1");
    await adminNav(page).waitFor();
    const nav = adminNav(page);
    check((await nav.getByRole("link").allTextContents()).join() === "Клиенты,Финансы,Продажи,Команда,Настройки", "пять разделов управления");
    await nav.getByRole("link", { name: "Настройки" }).click();
    await page.getByRole("heading", { name: "Система" }).waitFor();
    await noOverflow("настройки управления");
    await noYo("настройки управления");
    await shot("25-admin-settings");
    await page.getByRole("link", { name: "Ключи и боты" }).click();
    await page.getByRole("heading", { name: "Ключи и боты", level: 1 }).waitFor();
    check(page.url().endsWith("/admin/ai-keys"), "строка «Настроек» ведет на /admin/ai-keys");
    const tabs = page.getByRole("navigation", { name: "Ключи и боты" });
    check((await tabs.getByRole("link", { name: "Ключи ИИ" }).getAttribute("aria-current")) === "page", "открыта вкладка «Ключи ИИ»");
    check((await page.getByRole("heading", { level: 1 }).count()) === 1, "один крупный заголовок, название вкладки не повторено");
    await page.getByText("…a1b2").waitFor();
    check(await page.getByText(/хранится на сервере зашифрованным/).isVisible(), "объяснено, что ключ хранится зашифрованным");
    await noOverflow("ключи ИИ");
    await noYo("ключи ИИ");
    await shot("20-admin-ai-keys");
    // добавление ключа: проверка идет сама, ключа после сохранения нет
    await page.getByRole("button", { name: "Добавить ключ" }).click();
    await page.getByLabel("Название").fill("Запасной шлюз");
    await page.getByLabel("Адрес API (base_url)").fill("https://notfound.gateway.example/v1");
    await page.getByLabel("Модель").fill("gpt-4o");
    await page.getByRole("button", { name: "Добавить и проверить" }).click();
    await page.getByText("Вставьте ключ.").waitFor();
    await page.getByLabel("Ключ", { exact: true }).fill(SECRET);
    await page.getByRole("button", { name: "Добавить и проверить" }).click();
    const spare = page.getByRole("article", { name: "Запасной шлюз" });
    await spare.getByText("По адресу нет списка моделей").waitFor();
    check(await spare.getByText("Ошибка", { exact: true }).isVisible(), "статус ошибки одним словом");
    check((await page.getByText(/не прошла/).count()) === 0, "нет плашки, повторяющей статус");
    check((await page.getByText(/нет данных|Моделей у шлюза|Модель есть в списке/).count()) === 0, "в карточках нет лишних строк");
    check(!(await page.content()).includes(SECRET), "ключа нет в DOM после сохранения");
    check(!(await page.evaluate(() => JSON.stringify({ ...localStorage, ...sessionStorage }))).includes(SECRET), "ключа нет в localStorage и sessionStorage");
    check(!page.url().includes("SECRET"), "ключа нет в адресе");
    check((await page.getByText("…9c1d").count()) === 1, "видна только маска из последних четырех знаков");
    await noYo("после сохранения");
    await shot("21-admin-ai-keys-saved");
    // смена адреса без ключа не отправляется
    await page.getByRole("button", { name: "Изменить «Шлюз ИИ»" }).click();
    await page.getByLabel("Адрес API (base_url)").fill("https://other.gateway.example/v1");
    await page.getByRole("button", { name: "Сохранить и проверить" }).click();
    check(await page.getByText(/вставьте ключ заново/).isVisible(), "смена адреса без ключа: подсказка");
    await page.getByRole("button", { name: "Отмена" }).click();
    // проверка основного ключа: есть список моделей, модель найдена
    await page.getByRole("button", { name: "Проверить «Шлюз ИИ»" }).click();
    await page.getByText("«Шлюз ИИ»: ключ работает").waitFor();
    // удаление с подтверждением в интерфейсе
    await page.getByRole("button", { name: "Удалить «Запасной шлюз»" }).click();
    await page.getByText(/Удалить ключ «Запасной шлюз»\?/).waitFor();
    await page.getByRole("button", { name: "Да, удалить" }).click();
    await page.getByRole("article", { name: "Запасной шлюз" }).waitFor({ state: "detached" });
    check(true, "ключ удален после подтверждения");
  },

  async adminFinance({ page, check, go, noOverflow, noYo, shot }) {
    // Финансы (Issue #69): обзор, ДДС, операции и разметка. Нет данных показывается словами, а не нулем.
    await go("/?mock=admin&mock_login=1");
    await adminNav(page).waitFor();
    await go("/admin/finance");
    await page.getByRole("heading", { name: "Финансы", level: 1 }).waitFor();
    const clients = page.getByRole("table", { name: "Клиенты" });
    await clients.getByRole("link", { name: "ventprom.example", exact: true }).waitFor();
    const tabs = page.getByRole("navigation", { name: "Финансы" });
    check((await tabs.getByRole("link").allTextContents()).join() === "Прибыль по клиентам,Движение по счету,Оплаты,Тарифы,Еще", "в «Финансах» пять вкладок");
    check(await clients.getByText(/в месяц, до/).isVisible(), "у клиента видны тариф, цена и срок");
    await noOverflow("оплаты");
    await noYo("оплаты");
    await shot("30-admin-finance");
    await clients.getByRole("button", { name: /Изменить тариф/ }).click();
    await page.getByRole("heading", { name: /ventprom\.example/ }).waitFor();
    check(new URL(page.url()).pathname === "/admin/finance", "тариф открывается под строкой, без перехода");
    await noOverflow("окно тарифа в списке оплат");
    await clients.getByRole("button", { name: /Изменить тариф/ }).click();
    await clients.getByRole("link", { name: /Внести оплату/ }).click();
    await page.getByLabel("Сумма, рублей").fill("12300");
    await page.getByRole("button", { name: "Сохранить оплату" }).click();
    await page.getByRole("button", { name: "Внести оплату" }).waitFor();
    const paid = page.getByRole("table").getByText(/12.300,00/).first();
    await paid.waitFor({ timeout: 5000 }).catch(() => {}); // форма закрывается раньше, чем перечитана история
    check(await paid.isVisible(), "внесенная оплата видна в истории");
    await noOverflow("оплаты клиента");
    await noYo("оплаты клиента");
    await page.getByRole("link", { name: "← Все оплаты" }).click();
    await clients.waitFor();
    const more = async (name) => { await tabs.getByRole("link", { name: "Еще" }).click(); await page.getByRole("link", { name, exact: true }).click(); };
    await more("Счета и остатки");
    await page.getByText("Расчетный счет (демо)").first().waitFor();
    await noOverflow("счета и остатки");
    await more("Организации");
    await page.getByText(/Оплаченных сайтов без организации: 1/).waitFor();
    await noOverflow("сайты без подтвержденной организации");
    await shot("1047-organizations");
    await more("Сводка бизнеса");
    await page.locator(".business-kpis").getByRole("link", { name: /Выручка в месяц/ }).waitFor();
    check(new URL(page.url()).pathname === "/admin/finance/business", "«Сводка бизнеса» открывается по прежнему адресу");
    await noOverflow("сводка бизнеса");
    await tabs.getByRole("link", { name: "Прибыль по клиентам" }).click();
    await page.getByText("Прибыль до налогов").waitFor();
    await noOverflow("прибыль по клиентам");
    await noYo("прибыль по клиентам");
    await tabs.getByRole("link", { name: "Движение по счету" }).click();
    await page.getByText("Вывод владельцу").waitFor();
    await noOverflow("движение по счету");
    await more("Учет расходов");
    await page.getByRole("table", { name: "По сайтам" }).waitFor();
    await page.getByText("Как считается и дополнительные расчеты").click();
    await page.getByRole("checkbox", { name: /по организациям/ }).check();
    await page.getByText("Сайты вне группировки — 2").waitFor();
    await page.getByRole("checkbox", { name: /Рассчитать долю подписки/ }).check();
    await page.getByText(/Распределение недоступно/).waitFor();
    await noOverflow("прибыль и неполные затраты");
    await shot("1047-profitability");
    // привязка выключена: строки на «Еще» нет, прямой адрес говорит об этом
    await tabs.getByRole("link", { name: "Еще" }).click();
    await page.getByRole("link", { name: "Счета и остатки" }).waitFor();
    check(await page.getByRole("link", { name: "Первые оплаты" }).count() === 0, "выключенной привязки на «Еще» нет");
    await go("/admin/finance/lead-credit");
    await page.getByText(/Привязка первых оплат к заявкам пока выключена/).waitFor();
    await noOverflow("первые оплаты");
    await more("Движение денег");
    await page.getByText("Остаток на начало").first().waitFor();
    check(await page.getByText(/в итоги не входят/).first().isVisible(), "переводы между счетами вынесены из итогов");
    check(await page.getByText(/Данные неполные/).first().isVisible(), "неполные выписки видны");
    await noOverflow("ДДС");
    await noYo("ДДС");
    await shot("31-admin-finance-dds");
    await more("Разметка операций и выгрузка");
    await page.getByText("Сервис ИИ (демо)").waitFor();
    await page.getByRole("checkbox", { name: "Выбрать операцию 02.12.2026" }).check();
    await page.getByLabel("Статья", { exact: true }).last().selectOption({ label: "Подписки и сервисы ИИ" });
    await page.getByRole("button", { name: "Применить" }).click();
    await page.getByText("Изменено операций: 1.").waitFor();
    check(true, "разметка операции применена");
    await noOverflow("операции");
    await noYo("операции");
    await shot("32-admin-finance-operations");
  },
  async adminTablesWidths({ page, check, go, noYo }) {
    // «Клиенты» и «Оплаты клиентов»: на любой ширине окна без горизонтальной прокрутки рамки таблицы и без
    // кнопок и подписей, вылезших за рамку; поля строки подписаны (карточки), шапка таблицы не показывается дважды.
    await go("/?mock=admin&mock_login=1");
    await adminNav(page).waitFor();
    const widths = [375, 768, 1024, 1280, 1440, 1920];
    for (const [path, head, hold] of [
      ["/admin/clients?tab=all", "Клиенты", "ventprom.example"],
      ["/admin/finance", "Финансы", "ventprom.example"],
    ]) {
      await go(path);
      await page.getByRole("heading", { name: head, level: 1 }).waitFor();
      await page.getByRole(head === "Клиенты" ? "button" : "link", { name: head === "Клиенты" ? `Кабинет ${hold}` : hold }).first().waitFor();
      await page.evaluate(() => { for (const d of document.querySelectorAll("details.cl-fold")) d.open = true; }); // свернутые заявки меряем тоже
      for (const w of widths) {
        await page.setViewportSize({ width: w, height: 900 });
        await afterResize(page);
        const r = await page.evaluate(() => {
          const bad = [];
          let docOver = document.documentElement.scrollWidth - window.innerWidth;
          for (const wrap of document.querySelectorAll(".table-wrap, article.cl-row")) {
            const wr = wrap.getBoundingClientRect();
            const edge = wrap.matches("article") ? 6 : 1; // кнопки-ссылки строки сдвинуты влево на свой отступ
            if (wrap.scrollWidth > wrap.clientWidth + 1) bad.push(`рамка прокручивается ${wrap.scrollWidth} > ${wrap.clientWidth}`);
            for (const el of wrap.querySelectorAll("button, a, input, td")) {
              const e = el.getBoundingClientRect();
              if (e.width > 0 && (e.right > wr.right + 1 || e.left < wr.left - edge)) bad.push(`${(el.textContent || el.tagName).trim().slice(0, 30)} вышло за рамку на ${Math.round(e.right - wr.right)} px`);
            }
          }
          const labels = [...document.querySelectorAll("table.t-cards td")].filter((td) => !td.getAttribute("data-label")).length;
          return { docOver, bad, labels };
        });
        check(r.docOver <= 1, `${path} на ${w} px: горизонтальная прокрутка страницы ${r.docOver} px`);
        check(r.bad.length === 0, `${path} на ${w} px: ${r.bad.slice(0, 3).join("; ")}`);
        check(r.labels === 0, `${path}: ячейки без подписи data-label: ${r.labels}`);
      }
      await noYo(path);
    }
  },
  async adminClients({ page, check, go, noYo, shot }) {
    // «Клиенты» (18.12.2026): список с почтой владельца, поиск и фильтры, карточка клиента.
    // На любой ширине без горизонтальной прокрутки страницы и без элементов, вышедших за рамку.
    await go("/?mock=admin&mock_login=1");
    await adminNav(page).waitFor();
    // Крупно в строке домен, он у дублей один: строку находим по имени проекта рядом
    const clientRow = (name) => page.locator("article.cl-row", { hasText: name }).locator("a.cl-sub");
    await go("/admin/clients?tab=all");
    await clientRow("ВентПром (демо)").waitFor();
    await page.getByRole("button", { name: "Развернутый" }).click();
    check(await page.getByText("director@ventprom.example").first().isVisible(), "в списке видна почта владельца");
    // состояния почты владельца (решение 949): не указана, ждет кода, только из Яндекс ID
    check((await page.getByText(/почта ждет подтверждения/i).count()) >= 1, "почта ждет кода из письма");
    check(await page.getByText(/oleg\.flowers@yandex\.example \(из Яндекс ID\)/).first().isVisible(), "адрес из Яндекс ID виден и подписан");
    check((await page.getByText("Возможный дубль").count()) >= 2, "оба клиента с одним сайтом помечены");
    await shot("clients-list");
    // поиск по почте оставляет одного клиента, счетчики и сброс работают
    const search = page.getByRole("searchbox");
    await search.scrollIntoViewIfNeeded();
    await search.click();
    await search.fill("ventprom");
    await search.press("Enter");
    // Фильтр хранится в адресе. Пока идет загрузка, список еще показывает предыдущий ответ.
    const waitClients = async (step, action) => {
      try {
        await action;
      } catch (error) {
        throw new Error(`${step}: ${error.message}`, { cause: error });
      }
    };
    await waitClients("поиск в адресе", page.waitForURL((url) => url.searchParams.get("q") === "ventprom"));
    await waitClients("результат поиска", page.getByText(/Найдено: 1 из \d+/).waitFor());
    check((await clientRow("Echo AI (демо)").count()) === 0, "поиск скрыл остальных");
    await page.getByRole("button", { name: "Сбросить", exact: true }).click();
    await waitClients("сброс поиска", page.waitForURL((url) => url.pathname === "/admin/clients" && !url.searchParams.has("q")));
    await waitClients("полный список", clientRow("Echo AI (демо)").waitFor());
    check((await search.inputValue()) === "", "после сброса поиск пуст");
    // На телефоне после сброса список меняет высоту. Ссылка должна быть видна между панелями навигации.
    const clientLink = clientRow("ВентПром (демо)");
    await clientLink.evaluate((el) => el.scrollIntoView({ block: "center", behavior: "instant" }));
    await clientLink.click();
    await waitClients("открытие клиента", page.waitForURL((url) => url.pathname === "/admin/clients/c2"));
    await page.getByRole("heading", { name: "ventprom.example", level: 1 }).waitFor();
    for (const name of ["Что мешает", "Контакты и доступы", "Действия"]) await page.getByRole("heading", { name, level: 2 }).waitFor();
    // ход работы (client_progress): что мешает сейчас и кто действует, шаги по порядку
    check(await page.getByRole("list", { name: "Что мешает сейчас" }).isVisible(), "ход работы: что мешает сейчас");
    check(await page.getByText(/Сделано шагов: \d+ из \d+/).isVisible(), "ход работы: сколько шагов сделано");
    check(!(await page.getByText("Публикация статей не подключена").first().isVisible()), "«Техническое» свернуто");
    await page.getByText("Техническое", { exact: true }).click();
    check(await page.getByLabel("Шаги").getByText("Тариф назначен").isVisible(), "ход работы: шаги по порядку");
    check(await page.getByText("director@ventprom.example").first().isVisible(), "в карточке видна почта владельца");
    check(await page.getByText("Публикация статей не подключена").first().isVisible(), "следующее действие названо словами");
    // в демо у ВентПрома Google подключен (решение 946: GSC выбран, GA4 нет): пояснение про числа есть, GA4 нейтрально
    check((await page.getByText("Числа и даты Google видит только сам клиент.").count()) >= 1, "у подключенного Google пояснение про числа");
    check((await page.getByText("Не выбрано (необязательно)").count()) >= 1, "невыбранный GA4 нейтрально, как необязательный");
    // кабинет открыт сотруднику напрямую, вход на просмотр с причиной здесь не нужен
    check(await page.getByRole("button", { name: "Открыть кабинет" }).isVisible(), "кабинет открывается из карточки");
    check(await page.getByRole("button", { name: "Войти как поддержка" }).count() === 0, "второго входа в кабинет нет");
    await shot("clients-card");
    // действия раскрываются на месте, открыто одно
    const actions = page.getByRole("group", { name: "Действия ventprom.example" });
    for (const [button, region] of [["Недельный отчет ventprom.example", "Отчет ventprom.example"], ["Подключения ventprom.example", "Подключения ventprom.example"], ["Пауза ventprom.example", "Пауза ventprom.example"]]) {
      await actions.getByRole("button", { name: button }).click();
      await page.getByRole("region", { name: region }).waitFor();
      check(await page.locator(".cl-card :is(section.site-report, .site-plan)").count() === 1, `${region}: раскрыто одно`);
    }
    await page.getByRole("button", { name: "Изменить тариф" }).click();
    await page.getByRole("region", { name: "Тариф клиента" }).getByRole("button", { name: "Закрыть" }).first().click();
    await page.getByRole("button", { name: "Изменить тариф" }).waitFor();
    await go("/admin/clients/c1");
    await page.getByRole("heading", { name: "echo-ai.tech", level: 1 }).waitFor();
    // владелец этого клиента из команды: почту просить не у кого (Issue #1778)
    check(await page.getByText(/\(из команды Echo AI\)/).first().isVisible(), "владелец из команды назван");
    check((await page.getByText(/Почты владельца нет/).count()) === 0, "у своего клиента просьбы привязать почту нет");
    check(await page.getByText("Возможный дубль").count() === 0, "свой сайт дублем не назван");
    await go("/admin/clients/c3");
    await page.getByRole("heading", { name: "flowers.example", level: 1 }).waitFor();
    check(await page.getByText("Как решить").first().isVisible(), "дубль: сравнение и порядок решения в карточке");
    for (const w of [375, 768, 1024, 1440]) {
      await page.setViewportSize({ width: w, height: 900 });
      await afterResize(page);
      for (const path of ["/admin/clients?tab=all", "/admin/clients/c2"]) {
        await go(path);
        await page.getByRole(path.endsWith("c2") ? "heading" : "button", { name: path.endsWith("c2") ? "ventprom.example" : "Кабинет ventprom.example" }).first().waitFor();
        const r = await page.evaluate(() => {
          const bad = [];
          const over = document.documentElement.scrollWidth - window.innerWidth;
          for (const box of document.querySelectorAll(".table-wrap, .sec, article.cl-row")) {
            const b = box.getBoundingClientRect();
            const edge = box.matches("article") ? 6 : 1; // кнопки-ссылки строки сдвинуты влево на свой отступ, чтобы текст стоял по краю
            if (box.scrollWidth > box.clientWidth + 1) bad.push(`рамка прокручивается ${box.scrollWidth} > ${box.clientWidth}`);
            for (const el of box.querySelectorAll("button, a, input, select")) {
              const e = el.getBoundingClientRect();
              if (e.width > 0 && (e.right > b.right + 1 || e.left < b.left - edge)) bad.push(`${(el.textContent || el.tagName).trim().slice(0, 30)} вышло за рамку`);
            }
          }
          return { over, bad };
        });
        check(r.over <= 1, `${path} на ${w} px: горизонтальная прокрутка ${r.over} px`);
        check(r.bad.length === 0, `${path} на ${w} px: ${r.bad.slice(0, 3).join("; ")}`);
      }
    }
    await noYo("клиенты");
  },
  async adminReauth({ page, check, go, start, noYo, shot }) {
    // Изменения без свежего кода: плашка с полем кода из приложения (Issue #64), нового входа не нужно
    await start("admin", "/?mock_reauth=1"); // ждем готовый кабинет: вторая навигация сразу после первой давала гонку (флак)
    await go("/admin/ai-keys");
    await page.getByText("Для изменения ключей подтвердите вход кодом из приложения.").first().waitFor();
    check(await page.getByLabel("Код из приложения").isVisible(), "есть поле кода");
    check((await page.getByRole("button", { name: "Войти заново" }).count()) === 0, "кнопки нового входа нет");
    await noYo("повторный ввод кода");
    await shot("22-admin-reauth");
    await page.getByLabel("Код из приложения").fill("123 456");
    await page.getByRole("button", { name: "Подтвердить" }).click();
    await page.getByText("Для изменения ключей подтвердите вход кодом из приложения.").first().waitFor({ state: "detached" });
    await page.getByText("…a1b2").waitFor();
    check((await page.getByLabel("Код из приложения").count()) === 0, "после кода плашки нет");
  },

  async adminTeam({ page, check, go, noOverflow, noYo, shot }) {
    // «Команда»: только суперадмин. Выдача, приглашение, снятие с подтверждением, режим регистрации, список логинов.
    await go("/?mock=admin&mock_login=1");
    await adminNav(page).waitFor();
    const nav = adminNav(page);
    await nav.getByRole("link", { name: "Команда" }).click();
    await page.getByRole("heading", { name: "Команда" }).waitFor();
    check(page.url().endsWith("/admin/team"), "пункт меню ведет на /admin/team");
    await page.getByText("anna.sidorova").waitFor();
    check(await page.getByText("это вы").isVisible(), "у текущего пользователя есть пометка «это вы»");
    // строки свернуты: доступы видны сразу, действия по нажатию
    check(await page.getByText("Открыто: ", { exact: false }).first().isVisible(), "доступы видны в свернутой строке");
    await noOverflow("свернутая команда");
    await shot("22-admin-team-rows");
    for (const name of ["Права: anna.sidorova", "Еще: anna.sidorova", "Еще: maksim.kuznetsov", "＋ Добавить администратора", "Настроить регистрацию"]) await page.getByRole("button", { name }).click();
    check(await page.getByText("Последний вход: не входил").isVisible(), "«не входил» вместо пустой даты");
    check((await page.getByRole("button", { name: "Снять права у «ivan.petrov»" }).count()) === 0, "у себя «Снять права» нет");
    check(await page.getByText("Сейчас режим задан на сервере, выбор здесь его заменит.").isVisible(), "подпись про режим с сервера");
    await noOverflow("админы и регистрация");
    await noYo("админы и регистрация");
    await shot("23-admin-team");
    // доступы: у суперадмина «Все разделы» без переключателей, у админа полоса; раздел включается и выключается
    const items = page.getByRole("list", { name: "Сотрудники" }).getByRole("listitem");
    check(await items.first().getByText("Все разделы").isVisible(), "у суперадмина подпись «Все разделы»");
    check((await items.first().getByRole("checkbox").count()) === 0, "у суперадмина переключателей нет");
    const bar = page.getByRole("group", { name: "Доступы: anna.sidorova" });
    check(await bar.isVisible(), "у админа есть полоса «Доступы»");
    check((await bar.getByRole("checkbox", { name: "Команда" }).count()) === 0, "«Команда» не переключатель");
    const money = bar.getByLabel("Финансы компании");
    check((await money.inputValue()) === "", "финансы у Анны закрыты");
    await bar.getByLabel("Уровень прав").selectOption({ label: "Совладелец" });
    check((await money.inputValue()) === "finance_view", "уровень открывает просмотр прибыли");
    await noOverflow("доступы админа");
    await noYo("доступы админа");
    await shot("28-admin-team-access");
    await page.getByRole("button", { name: "Сохранить права: anna.sidorova" }).click();
    await bar.waitFor({ state: "detached" });
    await items.filter({ hasText: "anna.sidorova" }).getByText("Совладелец").waitFor();
    await page.getByRole("button", { name: "Права: anna.sidorova" }).click();
    await bar.getByLabel("Уровень прав").selectOption({ label: "Только клиенты" });
    await page.getByRole("button", { name: "Сохранить права: anna.sidorova" }).click();
    await items.filter({ hasText: "anna.sidorova" }).getByText("Открыто: Клиенты", { exact: true }).waitFor();
    // права существующему пользователю
    await page.getByLabel("Логин Яндекса или e-mail", { exact: true }).fill("Existing.User@yandex.ru");
    await page.getByRole("button", { name: "Добавить админа" }).click();
    await page.getByText("Права выданы. Человеку нужно войти заново: прежние входы закрыты.").waitFor();
    check(await page.getByRole("group", { name: "Доступы: existing.user" }).isVisible(), "у нового человека сразу открыты права");
    await page.getByRole("button", { name: "＋ Добавить администратора" }).click();
    // приглашение
    await page.getByLabel("Логин Яндекса или e-mail", { exact: true }).fill("new.person");
    await page.getByRole("button", { name: "Добавить админа" }).click();
    await page.getByText(/Приглашение на 7 дней/).waitFor();
    await page.getByRole("list", { name: "Приглашения админов" }).getByText("new.person").waitFor();
    await page.getByRole("button", { name: "＋ Добавить администратора" }).click();
    // ошибки по-русски
    await page.getByLabel("Логин Яндекса или e-mail", { exact: true }).fill("new.person");
    await page.getByRole("button", { name: "Добавить админа" }).click();
    await page.getByText("Приглашение на этот логин уже есть.").waitFor();
    await page.getByLabel("Логин Яндекса или e-mail", { exact: true }).fill("???");
    await page.getByRole("button", { name: "Добавить админа" }).click();
    await page.getByText("Похоже, это не логин Яндекса и не e-mail.").waitFor();
    await noYo("после выдачи прав");
    await shot("24-admin-team-granted");
    // отмена приглашения
    await page.getByRole("button", { name: "Отменить приглашение «olga.novikova»" }).click();
    await page.getByRole("list", { name: "Приглашения админов" }).getByText("olga.novikova").waitFor({ state: "detached" });
    // снятие прав с подтверждением в интерфейсе
    await page.getByRole("button", { name: "Снять права у «anna.sidorova»" }).click();
    await page.getByText(/Снять права админа у «anna.sidorova»\?/).waitFor();
    await page.getByRole("button", { name: "Да, снять права" }).click();
    await page.getByRole("list", { name: "Сотрудники" }).getByText("anna.sidorova", { exact: true }).waitFor({ state: "detached" });
    // регистрация: режим и список логинов
    await page.getByRole("radio", { name: "Открыта всем" }).click();
    await page.locator('input[name="signup-mode"][value="open"]:checked').waitFor();
    await page.getByText(/Открывайте, когда готовы тексты согласия и оферты/).waitFor();
    check(await page.getByRole("radio", { name: "Открыта всем" }).isChecked(), "режим «Открыта всем» выбран");
    check((await page.getByText("Сейчас режим задан на сервере").count()) === 0, "после выбора подписи про сервер нет");
    await page.getByRole("radio", { name: "По списку" }).click();
    await page.locator('input[name="signup-mode"][value="allowlist"]:checked').waitFor();
    await page.getByLabel("Логин Яндекса или e-mail для списка", { exact: true }).fill("new.client");
    await page.getByRole("button", { name: "Добавить в список" }).click();
    await page.getByRole("list", { name: "Разрешенные логины" }).getByText("new.client").waitFor();
    check(await page.getByText("зарегистрировался").isVisible(), "у использованного логина пометка «зарегистрировался»");
    await page.getByRole("button", { name: "Удалить «new.client» из списка" }).click();
    await page.getByRole("list", { name: "Разрешенные логины" }).getByText("new.client").waitFor({ state: "detached" });
    await noOverflow("регистрация");
    await noYo("регистрация");
    await shot("25-admin-team-signup");
  },

  async adminTeamReauth({ page, check, go, start, noYo, shot }) {
    // Без свежего кода: плашка с полем кода, а изменения дают reauth_required
    await start("admin", "/?mock_reauth=1"); // ждем готовый кабинет: вторая навигация сразу после первой давала гонку (флак)
    await go("/admin/team");
    await page.getByText("Подтвердите вход кодом из приложения.").first().waitFor();
    check(await page.getByLabel("Код из приложения").isVisible(), "есть поле кода");
    await noYo("повторный ввод кода в команде");
    await shot("26-admin-team-reauth");
    await page.getByRole("button", { name: "＋ Добавить администратора" }).click();
    await page.getByLabel("Логин Яндекса или e-mail", { exact: true }).fill("new.person");
    await page.getByRole("button", { name: "Добавить админа" }).click();
    const addForm = page.getByRole("form", { name: "Добавить админа" });
    const refusal = addForm.getByRole("alert").filter({ hasText: "Ничего не изменено: сервер просит подтвердить вход" });
    check(await visible(refusal), "рядом с кнопкой текст отказа, его слышит программа чтения");
    check(await page.getByLabel("Код из приложения").isVisible(), "после отказа плашка остается");
    check(await page.getByRole("button", { name: "Добавить админа" }).isVisible(), "кнопка на месте, введенный логин не потерян");
    check((await page.getByLabel("Логин Яндекса или e-mail", { exact: true }).inputValue()) === "new.person", "введенный логин остался в поле");
    await page.getByRole("button", { name: "Права: anna.sidorova" }).click();
    const accessBar = page.getByRole("group", { name: "Доступы: anna.sidorova" });
    const save = page.getByRole("button", { name: "Сохранить права: anna.sidorova" });
    await accessBar.getByLabel("Финансы компании").selectOption({ label: "ДДС и финансы" });
    await save.click();
    await accessBar.getByRole("alert").waitFor();
    check((await accessBar.getByLabel("Финансы компании").inputValue()) === "finance", "отказ не стирает отмеченное");
    check(await page.getByLabel("Код из приложения").isVisible(), "после отказа в доступах плашка остается");
    await page.getByLabel("Код из приложения").fill("123456");
    await page.getByRole("button", { name: "Подтвердить" }).click();
    await page.getByLabel("Код из приложения").waitFor({ state: "detached" });
    await save.click();
    await accessBar.waitFor({ state: "detached" });
    check(await page.getByText("Открыто: Клиенты, ДДС и финансы").isVisible(), "после кода раздел открыт");
  },

  async adminStaff({ page, check, go, noOverflow, noYo, shot }) {
    // Обычный админ: ключи только смотрит и проверяет, раздела «Команда» нет
    await go("/?mock=staff&mock_login=1");
    await adminNav(page).waitFor();
    const nav = adminNav(page);
    await nav.getByRole("link", { name: "Настройки" }).click();
    await page.getByRole("link", { name: "Ключи и боты" }).waitFor();
    check((await page.getByRole("link", { name: /^(Журнал действий|Банк|Регистрация)$/ }).count()) === 0, "чужих настроек админ не видит");
    check((await nav.getByRole("link", { name: "Команда" }).count()) === 0, "админ не видит «Команда»");
    await go("/admin/team");
    await page.getByText("Раздел только для суперадмина").waitFor();
    check((await page.getByText("anna.sidorova").count()) === 0, "список админов админу не показан");
    await go("/admin/ai-keys");
    await page.getByText("…a1b2").waitFor();
    check(await page.getByText("Менять ключи может только суперадмин.").isVisible(), "подпись про суперадмина");
    check((await page.getByRole("button", { name: "Добавить ключ" }).count()) === 0, "нет «Добавить ключ»");
    check((await page.getByRole("button", { name: "Изменить «Шлюз ИИ»" }).count()) === 0, "нет «Изменить»");
    check((await page.getByRole("button", { name: "Удалить «Шлюз ИИ»" }).count()) === 0, "нет «Удалить»");
    await page.getByRole("button", { name: "Проверить «Шлюз ИИ»" }).click();
    await page.getByText("«Шлюз ИИ»: ключ работает").waitFor();
    await noOverflow("ключи ИИ для админа");
    await noYo("ключи ИИ для админа");
    await shot("27-admin-staff-keys");
    // разделы, которые суперадмин не открыл: нет пункта «Финансы», прямой заход показывает «Раздел закрыт»
    await go("/admin");
    await page.getByRole("heading", { name: "Клиенты", exact: true }).waitFor();
    check(page.url().endsWith("/admin/clients"), "индекс /admin ведет на первый открытый раздел");
    const menu = adminNav(page);
    check((await menu.getByRole("link", { name: "Финансы" }).count()) === 0, "админ не видит «Финансы»");
    await go("/admin/finance");
    await page.getByText("Раздел закрыт").waitFor();
    check(await page.getByText("Суперадмин не открыл вам этот раздел. Попросите доступ у владельца.").isVisible(), "объяснено, у кого просить доступ");
    check((await page.getByText("Нет данных").count()) === 0, "данных закрытого раздела нет");
    await noYo("закрытый раздел");
    await shot("29-admin-staff-closed");
  },

  async adminForbidden({ page, check, go, noYo }) {
    // Клиент без роли: пункта нет, прямой заход уводит на главную (RequireAdmin)
    await go("/?mock=connected&mock_login=1");
    await homeHeading(page).waitFor();
    const nav = clientNav(page);
    check((await nav.getByRole("link", { name: "Ключи и боты" }).count()) === 0, "клиент не видит пункт «Ключи и боты»");
    check((await page.getByRole("navigation", { name: "Управление" }).count()) === 0, "клиент не видит админский блок");
    check((await nav.getByRole("link", { name: "Команда" }).count()) === 0, "клиент не видит «Команда»");
    await go("/admin/ai-keys");
    await homeHeading(page).waitFor();
    check(!page.url().includes("/admin"), "прямой заход клиента в /admin/ai-keys уводит на главную");
    check((await page.getByText("…a1b2").count()) === 0, "ключей клиенту не показано");
    await go("/admin/team");
    await homeHeading(page).waitFor();
    check(!page.url().includes("/admin"), "прямой заход клиента в /admin/team уводит на главную");
    await noYo("доступ запрещен");
  },

  // Просьба Кати 29.12: статью видно и меняют отдельно под каждый канал, картинка по своему описанию с шаблоном, все это прямо в плане месяца
  async clientDrafts({ page, start, check, noOverflow, noYo, shot }) {
    const phone = page.viewportSize().width <= 1000;
    await start("connected", "/strategy?mock_plan=1&mock_posts=all");
    const list = page.getByRole("list", { name: "План месяца" });
    const row = list.getByRole("listitem").filter({ hasText: "Расчет воздухообмена склада" });
    const pane = page.getByTestId("plan-topic");
    await row.waitFor();
    check(await row.getByText("Ждет «Утвердить»: Сайт", { exact: true }).isVisible(), "план: видно, что ждет клиента");
    check(await row.getByText(/Утверждать не нужно: Telegram и Дзен, ВКонтакте, Threads/).isVisible(), "план: остальные каналы выйдут без клиента, Дзен вместе с Telegram");
    check(await pane.isVisible() === !phone, phone ? "телефон: сначала только список тем" : "компьютер: статья, которая ждет клиента, уже открыта рядом");
    await noOverflow("план месяца");
    await shot("1131-plan");
    await row.getByRole("button").click();
    const tab = (name) => pane.getByRole("tab", { name });
    const panel = pane.getByRole("tabpanel");
    await tab(/^Telegram и Дзен/).waitFor();
    if (phone) check(!(await list.isVisible()), "телефон: тема открылась вместо списка");

    // текст: переделать только Telegram, полистать версии, утвердить
    await tab(/^Telegram/).click();
    await panel.getByLabel("Что изменить?").fill("Короче");
    await panel.getByRole("button", { name: "Перегенерировать пост" }).click();
    await panel.getByRole("button", { name: "Применить вариант" }).click();
    await panel.getByText("Версия 2 из 2").waitFor();
    await panel.getByRole("button", { name: "Отменить", exact: true }).click();
    check(await visible(tab(/^Telegram.*ждет «Утвердить»/)), "после правки пост ждет «Утвердить»");
    await panel.getByRole("button", { name: "Прежняя версия" }).click();
    await panel.getByText("Версия 1 из 2").waitFor();
    await panel.getByRole("button", { name: "Следующая версия" }).click();
    await panel.getByText("Версия 2 из 2").waitFor();
    await tab(/^ВКонтакте/).click();
    check(await panel.getByText(/Версия \d/).count() === 0 && !/переписанный по вашей просьбе/.test(await panel.innerText()), "ВКонтакте остался прежним");
    await tab(/^Telegram/).click();
    await noOverflow("пост Telegram в плане");
    await shot("1131-plan-telegram", true);

    // картинка поста: стиль в библиотеку и площадке по умолчанию, сюжет, весь промпт до рисования (#1954)
    const art = page.getByRole("dialog", { name: "Картинка публикации" });
    await panel.getByRole("button", { name: "Картинка и шаблон промпта" }).click();
    await art.getByRole("button", { name: "+ Создать" }).click();
    await art.getByLabel("Название шаблона").fill("Склад сверху");
    await art.getByLabel("Стиль и композиция").fill("Склад с вентиляцией, вид сверху");
    await art.getByLabel("По умолчанию для этой площадки").check();
    await art.getByLabel("Сюжет только для этой публикации").fill("Две линии воздуховодов");
    check(/Склад с вентиляцией, вид сверху\nДве линии воздуховодов/.test(await art.getByRole("group", { name: "Итоговый промпт" }).innerText()), "весь промпт виден до рисования");
    check(await art.evaluate((d) => d.scrollWidth <= d.clientWidth), "окно картинки не шире экрана");
    await noYo("окно картинки");
    await shot("1954-picture-prompt", true);
    await art.getByRole("button", { name: "Сохранить промпт" }).click();
    await panel.getByText(/сохранен для этой публикации/).waitFor();
    check(await panel.getByText("Картинка 2 из 2").count() === 0, "сохранение промпта ничего не рисует");
    await panel.getByRole("button", { name: /^Нарисовать/ }).click();
    await panel.getByText("Картинка 2 из 2").waitFor();
    check(await panel.getByText(/^Нарисована по описанию: «Склад с вентиляцией, вид сверху/).isVisible(), "картинка поста нарисована по описанию клиента");
    await panel.getByRole("button", { name: "Утвердить", exact: true }).click();
    check(await visible(tab(/^Telegram и Дзен$/)), "после «Утвердить» пометка с вкладки ушла");

    // картинка статьи: тот же шаблон, своя картинка
    await tab(/^Сайт/).click();
    await panel.getByRole("button", { name: "Картинка и шаблон промпта" }).click();
    check(!await art.getByLabel("По умолчанию для этой площадки").isChecked(), "стиль Telegram сайту не достался");
    await art.getByLabel("Шаблон промпта").selectOption({ label: "Склад сверху" });
    check(await art.getByLabel("Стиль и композиция").inputValue() === "Склад с вентиляцией, вид сверху", "шаблон из Telegram подставился у статьи");
    await art.getByRole("button", { name: "Сохранить промпт" }).click();
    await panel.getByRole("button", { name: /^Нарисовать/ }).click();
    await panel.getByText("Нарисована по описанию: «Склад с вентиляцией, вид сверху»").waitFor();
    await shot("1131-plan-site", true);
    await noYo("план месяца со статьей");
    await panel.getByRole("button", { name: "Утвердить", exact: true }).click();
    if (phone) await page.getByRole("button", { name: "← К плану" }).click();
    check(await visible(row.getByText("Утверждено: Сайт, Telegram и Дзен", { exact: true })), "метки в плане обновились сами");
    const orig = page.viewportSize();
    for (const width of [320, 768, 1024, 1280]) {
      await page.setViewportSize({ width, height: orig.height });
      await afterResize(page);
      await noOverflow(`план месяца ${width} px`);
    }
    await page.setViewportSize(orig);
  },

  /** Раздел «Статьи» (#1954): две вкладки, текст любой площадки в один клик, перегенерация, запрет рекламы, подписи. */
  async articlesPlaces({ page, start, check, noOverflow, noYo, shot }) {
    await start("connected", "/articles?section=drafts&mock_posts=all");
    const row = page.locator(".arow").filter({ hasText: "Расчет воздухообмена склада" });
    const place = (name) => row.locator(".places").getByRole("button", { name });
    await row.waitFor();
    check((await page.locator("[id^=articles-section-]").allInnerTexts()).join("|") === "До публикации|Опубликованы", "две вкладки, прежняя ссылка на «Черновики» открывает первую");
    check((await row.locator(".places button").allInnerTexts()).join("|") === "Сайт|Telegram и Дзен|ВКонтакте|Threads", "у статьи видны все площадки, Дзен вместе с Telegram");
    await noOverflow("статьи до публикации");
    await shot("1954-list");
    await page.getByLabel("Найти статью по названию").fill("расчет");
    // строки над списком приходят своими запросами: место кнопки меряем, когда они уже стоят
    await page.getByRole("link", { name: "Подключить блог" }).waitFor();
    await page.getByRole("button", { name: "Включить автоматический выход" }).waitFor();
    for (const [name, id, text] of [[/^Сайт/, null, /Как посчитать воздухообмен/], [/^ВКонтакте/, "vk", /сколько воздуха нужно/], [/^Threads/, "threads", /На складе душно/], [/^Telegram/, "tg", /Что подготовить до расчета/]]) {
      const button = place(name), top = async () => Math.round((await button.boundingBox()).y);
      await button.scrollIntoViewIfNeeded();
      const was = await top();
      await button.click();
      const own = id ? row.locator(`[data-announcement=${id}] .post-text`).first() : row.locator(".arow-open");
      await own.filter({ hasText: text }).waitFor(); // свой текст площадки открылся в один клик
      check(Math.abs(await top() - was) <= 2, `${id ?? "сайт"}: нажатая кнопка осталась на месте`);
      check(await page.locator(".arow-open").count() === 1, `${id ?? "сайт"}: открыт один текст`);
      await noOverflow(`текст площадки ${id ?? "сайт"}`);
      await shot(`1954-${id ?? "site"}`, true);
    }
    check(await page.getByLabel("Найти статью по названию").inputValue() === "расчет", "поиск сохранился");

    // Telegram: реклама под запретом, полезная просьба проходит, прежний текст можно оставить
    const tg = row.locator("[data-announcement=tg]");
    const send = tg.getByRole("button", { name: "Перегенерировать пост" });
    await tg.getByLabel("Что изменить?").fill("Сделай продающий пост со скидкой");
    await tg.getByText(/В Telegram так написать нельзя/).waitFor();
    check(await send.isDisabled(), "Telegram: рекламную просьбу отправить нельзя");
    await shot("1954-ad", true);
    await tg.getByLabel("Что изменить?").fill("Добавь пример из практики");
    await send.click();
    await tg.getByRole("heading", { name: "Заменить пост?" }).waitFor();
    check(await visible(place(/^Telegram.*ждет вас/)), "список показывает, что новый вариант ждет решения");
    await tg.getByText("Сравнить с текущим текстом").click();
    check(!/переписанный по вашей просьбе/.test(await tg.locator(".compare .post-text").innerText()), "прежний текст виден рядом");
    await noOverflow("сравнение вариантов");
    await shot("1954-offer", true);
    await tg.getByRole("button", { name: "Оставить текущий" }).click();
    await send.waitFor();
    check(!/переписанный по вашей просьбе/.test(await tg.innerText()), "прежний текст остался");
    // ВКонтакте: о рекламе предупреждаем, просьбу берем
    await place(/^ВКонтакте/).click();
    const vk = row.locator("[data-announcement=vk]");
    await vk.getByLabel("Что изменить?").fill("Расскажи об услуге, без слова скидка");
    await vk.getByText(/В пост не попадет: «скидка»/).waitFor();
    await vk.getByRole("button", { name: "Перегенерировать пост" }).click();
    await vk.getByRole("button", { name: "Применить вариант" }).click();
    await vk.getByText(/Текст утвержден, пост выйдет сам/).waitFor();
    await place(/^Telegram/).click();
    check(!/переписанный по вашей просьбе/.test(await tg.innerText()), "Telegram от правки ВКонтакте не изменился");

    // подпись: правило сети видно в посте, в одном посте ее можно пропустить
    await page.getByRole("button", { name: "Подписи и призывы" }).click();
    const box = page.getByRole("dialog", { name: "Подписи и призывы" });
    check(await box.getByLabel("Площадка").locator("option").first().innerText() === "Сайт", "подпись есть и у сайта");
    await box.getByLabel("Площадка").selectOption({ label: "Telegram и Дзен" });
    await box.getByLabel("Название").fill("Вопросы о кухнях на заказ и о сроках в боте");
    await box.getByLabel("Текст подписи").fill("Скидка в боте @kuhni_bot");
    await box.getByLabel("Добавлять автоматически").selectOption({ label: "В каждый пост" });
    await box.getByRole("button", { name: "Сохранить" }).click();
    await box.getByText(/делают пост рекламой/).waitFor();
    check(await box.isVisible(), "рекламную подпись не сохранили, окно осталось");
    await box.getByLabel("Текст подписи").fill("Вопросы можно задать в боте @kuhni_bot");
    await noOverflow("окно подписей");
    await shot("1954-signatures");
    await box.getByRole("button", { name: "Сохранить" }).click();
    await tg.getByText(/Ставится в каждый пост/).waitFor();
    await page.getByRole("button", { name: "Подписи и призывы" }).click();
    await box.getByLabel("Сохраненные подписи").waitFor();
    check(await box.evaluate((d) => d.scrollWidth <= d.clientWidth), "окно подписей не шире экрана при длинном названии");
    await box.getByRole("button", { name: "Закрыть" }).click();
    check((await tg.locator(".post-text").first().innerText()).includes("@kuhni_bot"), "подпись стоит в посте");
    check(!(await vk.locator(".post-text").first().textContent()).includes("@kuhni_bot"), "ВКонтакте подпись Telegram не получил");
    await tg.getByRole("button", { name: "Пропустить здесь" }).click();
    await tg.getByText("В этом посте подпись пропущена").waitFor();
    check(!(await tg.locator(".post-text").first().innerText()).includes("@kuhni_bot"), "пропущенной подписи в посте нет");
    await noYo("статьи до публикации");
    const orig = page.viewportSize();
    for (const width of [320, 768, 1024, 1280]) {
      await page.setViewportSize({ width, height: orig.height });
      await afterResize(page);
      await noOverflow(`статьи ${width} px`);
    }
    await page.setViewportSize(orig);
  },

  // Подписи сайта и Дзена (#1954): кнопка «Сайт и Дзен», два предпросмотра, у каждой площадки своя подпись и свое правило
  async pageSigns({ page, start, check, noOverflow, noYo, shot }) {
    await start("connected", "/articles?mock_posts=all&mock_dzen=feed");
    const row = page.locator(".arow").filter({ hasText: "Расчет воздухообмена склада" });
    await row.locator(".places").getByRole("button", { name: /^Сайт и Дзен/ }).click();
    const seen = row.getByRole("group", { name: "Предпросмотр" });
    const side = (name) => seen.getByRole("button", { name, exact: true });
    await seen.waitFor();
    check(await side("Сайт").getAttribute("aria-pressed") === "true", "сначала открыт сайт");
    const box = page.getByRole("dialog", { name: "Подписи и призывы" });
    const sign = async (name, text, every) => {
      await row.getByRole("group", { name: `Подпись: ${name}` }).getByRole("button", { name: "Настроить подпись" }).click();
      check(await box.getByLabel("Площадка").locator("option:checked").innerText() === name, `${name}: окно открылось на своей площадке`);
      await box.getByLabel("Название").fill(name);
      await box.getByLabel("Текст подписи").fill(text);
      await box.getByLabel("Добавлять автоматически").selectOption({ label: every });
      await noOverflow(`подпись: ${name}`);
      await box.getByRole("button", { name: "Сохранить" }).click();
      await box.waitFor({ state: "hidden" });
    };
    await sign("Сайт", "Закажите расчет на ventprom.example", "В каждую статью");
    const text = row.getByRole("group", { name: "Текст статьи" });
    await text.getByText("Закажите расчет на ventprom.example").waitFor();
    await shot("1954-sign-site", true);
    await side("Дзен").click();
    check(await text.getByText("Закажите расчет").count() === 0, "подпись сайта в Дзен не идет");
    await sign("Дзен", "Больше расчетов на ventprom.example", "В каждую статью");
    await text.getByText("Больше расчетов на ventprom.example").waitFor();
    await noOverflow("предпросмотр Дзена");
    await shot("1954-sign-dzen", true);
    await row.getByRole("button", { name: "Пропустить здесь" }).click();
    await row.getByText("В этой статье подпись пропущена").waitFor();
    check(await text.getByText("Больше расчетов").count() === 0, "в Дзене подпись пропущена");
    await side("Сайт").click();
    await text.getByText("Закажите расчет на ventprom.example").waitFor();
    await noYo("подписи сайта и Дзена");
    const orig = page.viewportSize();
    for (const width of [320, 390, 768, 1150]) {
      await page.setViewportSize({ width, height: orig.height });
      await afterResize(page);
      await noOverflow(`подписи сайта и Дзена ${width} px`);
    }
    await page.setViewportSize(orig);
  },

  async promotionHold({ page, start, check, noOverflow, shot }) {
    for (const [state, label] of [["paused", "Продвижение приостановлено"], ["scheduled", "Начало работ запланировано"]]) {
      await start("connected", `/articles?mock_promotion=${state}`);
      await page.getByLabel("Статус статьи").waitFor();
      await page.getByText(label, { exact: false }).first().waitFor();
      check(await page.getByText(/жд(ет|ут) вашего решения|Требуется ваше действие: подключить блог/i).count() === 0,
        state + ": история без призыва начать работу");
      await page.getByRole("link", { name: /Расчет воздухообмена склада/ }).waitFor();
      await noOverflow(state + ": статьи");
      await shot("1047-articles-" + state);
      await start("connected", `/strategy?mock_promotion=${state}`);
      await page.getByText(label, { exact: false }).first().waitFor();
      await page.getByRole("heading", { name: "План месяца" }).waitFor();
      check(await page.getByRole("button", { name: /Собрать стратегию|Собрать заново|Согласовать план месяца/ }).count() === 0,
        state + ": запуск стратегии недоступен");
      await noOverflow(state + ": стратегия");
    }
    const terms = /Плановая дата начала работ|Начало продвижения запланировано|Оплачен до|Ожидается оплата|Ждем подтверждения оплаты/i;
    for (const state of ["paused", "scheduled"]) {
      await start("member", `/?mock_promotion=${state}`);
      await page.getByRole("heading", { name: "Продвижение приостановлено" }).waitFor();
      await page.getByRole("link", { name: "Вышедшие материалы" }).first().waitFor();
      check(await page.getByText(terms).count() === 0 && await page.getByText(/выйдет/i).count() === 0,
        state + ": участнику доступна история без условий договора и обещаний публикации");
      await noOverflow(state + ": главная участника");
    }
    await start("member", "/articles?mock_promotion=awaiting_payment");
    await page.getByLabel("Статус статьи").waitFor();
    await page.getByText(/Продвижение приостановлено/).first().waitFor();
    check(await page.getByText(terms).count() === 0 && await page.getByText(/вашего решения|выйдет|Требуется ваше действие: подключить блог/i).count() === 0,
      "список статей участника без причины остановки и призывов к действию");
    await page.getByRole("link", { name: /Расчет воздухообмена склада/ }).click();
    await page.getByRole("heading", { name: /Расчет воздухообмена/ }).waitFor();
    await page.getByText("На согласовании", { exact: true }).waitFor();
    check(await page.getByText(terms).count() === 0 && await page.getByText(/вашего решения|выйдет/i).count() === 0,
      "карточка статьи участника остается доступной для чтения");
    await noOverflow("карточка статьи участника");
  },

  async articles({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("connected", "/articles");
    await page.getByRole("heading", { name: "Статьи", exact: true }).waitFor();
    await page.getByText("2 статьи ждут вашего решения").waitFor();
    check(true, "счетчик статей на утверждение");
    check(await page.getByText(/Без вашего согласия ничего не публикуется/).isVisible(), "в шапке сказано, что без согласия ничего не выходит");
    await noOverflow("блог");
    // innerWidth на телефоне растет вместе с широкой страницей и поэтому не ловит перекос: сверяем правый край вкладок и строк с настоящей шириной окна (приемка PR 883)
    const vw = page.viewportSize().width;
    const rights = await page.evaluate(() => [".stabs", ".alist", ".wrow"].map((q) => document.querySelector(q)?.getBoundingClientRect().right ?? 0));
    check(rights.every((r) => r <= vw + 1), `статьи: вкладки и список не шире окна ${vw}: ${rights.join(", ")}`);
    await noYo("блог");
    await shot("12-articles");
    await page.getByRole("button", { name: "Согласовать все (2)" }).click();
    await page.getByText(/Вы согласуете 2 статьи, не открывая/).waitFor();
    await noOverflow("согласовать все");
    await shot("12-articles-all");
    await page.getByRole("button", { name: "Отмена", exact: true }).click();
    await page.getByRole("tab", { name: "Опубликованы" }).click();
    await page.getByText("Шум вентиляции").waitFor();
    check(await page.getByText("Шум вентиляции").isVisible(), "вкладка «Опубликованы»");
    await page.getByRole("button", { name: /^Telegram \d/ }).click();
    check(await page.getByRole("link", { name: /^Открыть: Telegram/ }).first().isVisible() && await page.getByRole("link", { name: /^Открыть: Сайт/ }).count() === 0, "отбор по площадке оставляет только ее ссылки");
    await noOverflow("опубликованы, отбор по площадке");
    await page.getByRole("tab", { name: "До публикации" }).click();
    await page.getByLabel("Статус статьи").getByRole("button", { name: /Ждут решения/ }).click();
    await page.getByRole("link", { name: /Расчет воздухообмена склада/ }).click();
    await page.getByRole("heading", { name: /Расчет воздухообмена/ }).waitFor();
    await noOverflow("статья");
    await noYo("статья");
    await shot("13-article");
    await page.getByLabel("Что изменить?").fill("Добавьте пример расчета для цеха");
    await page.getByRole("button", { name: "Перегенерировать статью" }).click();
    await page.getByRole("heading", { name: "Заменить статью?" }).waitFor();
    check((await page.getByRole("button", { name: "Утвердить" }).count()) === 0, "пока вариант не выбран, решение одно");
    await page.getByRole("button", { name: "Применить вариант" }).click();
    await page.getByText("Утверждена", { exact: true }).first().waitFor();
    check((await page.getByRole("button", { name: "Утвердить" }).count()) === 0, "после решения кнопок решения нет");
    await go("/articles");
    await page.getByRole("link", { name: /Как выбрать приточную/ }).click();
    await page.getByRole("button", { name: "Утвердить" }).click();
    await page.getByText("Утверждена").first().waitFor();
    await go("/articles/net-takoj");
    await page.getByText("Такой статьи нет").waitFor();
  },

  async projects({ page, check, go, noOverflow, noYo, shot, start }) {
    // Несколько проектов в одном аккаунте (решение 107): создать, переключиться и вернуться
    await start("connected", "/");
    await homeHeading(page).waitFor();
    const scope = page.locator(".v10-project-bar");
    const projectButton = scope.getByRole("button", { name: /Сменить сайт/ });
    await projectButton.click();
    check((await projectButton.innerText()).includes("ventprom.example"), "текущий сайт в карточке");
    await page.getByRole("menuitem", { name: "Добавить сайт" }).click();
    await page.getByLabel(/Адрес сайта/).fill("second.example");
    await noOverflow("форма нового проекта");
    await shot("14-new-project");
    await page.getByRole("button", { name: "Создать сайт" }).click();
    await scope.getByRole("button", { name: /Сайт: second\.example/ }).waitFor();
    await projectButton.click();
    check((await projectButton.innerText()).includes("second.example"), "после создания выбран новый проект с сайтом");
    check((await page.getByRole("menuitemradio").count()) === 2, "в списке два проекта");
    await noOverflow("список проектов");
    await shot("15-project-switcher");
    await page.getByRole("menuitemradio", { name: /ventprom\.example/ }).click();
    await scope.getByRole("button", { name: /Сайт: ventprom\.example/ }).waitFor();
    await noOverflow("после переключения");
    await noYo("переключатель проектов");
  },

  async mySitesSettings({ page, check, go, start, noOverflow, noYo, shot }) {
    // Только демонстрационный API в браузере. Сценарий запускается для компьютера и телефона.
    await start("connected", "/sites");
    const origin = new URL(page.url()).origin;
    const localOnly = (route) => new URL(route.request().url()).origin === origin ? route.continue() : route.abort();
    await page.route("**/*", localOnly);
    try {
      const sites = page.getByRole("region", { name: "Мои сайты" });
      await sites.getByText(/Своих сайтов:/).waitFor();
      await sites.getByRole("article", { name: "Сайт ventprom.example" }).waitFor();
      await sites.getByRole("button", { name: "Добавить сайт" }).click();
      await sites.getByLabel("Адрес сайта").fill("second.example");
      await noOverflow("добавление сайта в настройках");
      await noYo("добавление сайта в настройках");
      await shot("1047-my-sites-form");
      await sites.getByRole("button", { name: "Создать сайт" }).click();
      await page.getByRole("heading", { name: "second.example", level: 1, exact: true }).waitFor();
      check(["/", "/overview"].includes(new URL(page.url()).pathname), "открыт обзор клиента second.example");
      await go("/sites");
      await sites.getByRole("article", { name: "Сайт second.example" }).waitFor();
      check(await sites.getByText("Выбран", { exact: true }).isVisible(), "новый сайт выбран");
      await sites.getByRole("article", { name: "Сайт ventprom.example" }).getByRole("button", { name: "Открыть обзор" }).click();
      await page.getByRole("heading", { name: "ventprom.example", level: 1, exact: true }).waitFor();
      check(["/", "/overview"].includes(new URL(page.url()).pathname), "открыт обзор клиента ventprom.example");
      await go("/sites");
      await sites.getByRole("article", { name: "Сайт second.example" }).waitFor();
      await sites.getByRole("button", { name: "Добавить сайт" }).click();
      await sites.getByLabel("Адрес сайта").fill("https://www.second.example/blog/");
      await sites.getByRole("button", { name: "Создать сайт" }).click();
      await sites.getByText(/Этот сайт уже добавлен/).waitFor();
      await sites.getByRole("button", { name: "Открыть карточку сайта" }).click();
      const card = sites.getByRole("article", { name: "Сайт second.example" });
      await card.getByText("Выбран", { exact: true }).waitFor();
      check((await sites.getByRole("article").count()) === 2, "дубль не создал третий сайт");
      await page.waitForFunction(() => document.activeElement?.getAttribute("aria-label") === "Сайт second.example");
      check(await card.evaluate((el) => document.activeElement === el), "карточка существующего сайта открыта");
      await noOverflow("карточки сайтов");
      await noYo("карточки сайтов");
      await shot("1047-my-sites-duplicate");
    } finally {
      await page.unroute("**/*", localOnly);
    }
  },

  async manualPublish({ page, check, go, noOverflow, noYo, shot, start }) {
    // Ручная публикация и вышедшие материалы (Issue #317): статья a6 согласована, автоматика на демо-сайте не подключена
    await start("connected", "/articles/a6");
    await page.getByRole("heading", { name: /Как проверить вентиляцию склада/ }).waitFor();
    await page.getByRole("heading", { name: "Публикация статьи" }).waitFor();
    // Площадки нет (Issue #574): честное состояние и ссылка на шаг «Доступ», даты «Выйдет» нет
    await page.getByText(/Статья готова, но не выйдет, пока блог не подключен/).waitFor();
    check(await page.getByRole("link", { name: "Подключить блог" }).isVisible(), "у статьи без площадки есть кнопка на шаг «Доступ»");
    check((await page.getByText(/Выйдет:/).count()) === 0, "без площадки дата «Выйдет» не показывается");
    await noOverflow("карточка согласованной статьи");
    await noYo("карточка согласованной статьи");
    await shot("17-manual-auto");
    check((await page.getByRole("button", { name: "Скопировать текст" }).count()) === 0, "текст не выдается, пока статью не взяли вручную");
    await page.getByRole("button", { name: "Опубликовать вручную" }).click();
    await page.getByText(/автоматически статья не выйдет/).waitFor();
    await page.getByRole("button", { name: "Да, публикую сам" }).click();
    await page.getByRole("button", { name: "Скопировать текст" }).waitFor();
    check(await page.getByRole("button", { name: "Вернуть автоматике" }).isVisible(), "до копирования статью можно вернуть автоматике");
    await page.getByRole("button", { name: "Скопировать текст" }).click();
    await page.getByRole("textbox", { name: /Текст страницы/ }).waitFor();
    check((await page.getByRole("button", { name: "Вернуть автоматике" }).count()) === 0, "после копирования вернуть автоматике нельзя");
    await noOverflow("ручная публикация: текст");
    await noYo("ручная публикация: текст");
    await shot("18-manual-text");
    await page.getByLabel("Адрес вышедшей страницы").fill("https://chuzhoy.example/stat/");
    await page.getByRole("button", { name: "Опубликовано вручную" }).click();
    await page.getByText(/Адрес должен быть на вашем сайте/).waitFor();
    check(true, "чужой адрес не принимается");
    await page.getByLabel("Адрес вышедшей страницы").fill("https://ventprom.example/kak-proverit-ventilyaciyu-sklada/");
    await page.getByRole("button", { name: "Опубликовано вручную" }).click();
    await page.getByText("Вышла", { exact: true }).waitFor();
    await shot("19-manual-published");
    await go("/published");
    await page.getByRole("heading", { name: "Вышедшие материалы" }).waitFor();
    await page.getByText("Как проверить вентиляцию склада самостоятельно").waitFor();
    check(await page.getByText(/· вручную/).isVisible(), "в списке отмечено, что вышла вручную");
    check(await page.getByText("Шум вентиляции").isVisible(), "ранее вышедшая статья в списке");
    check((await page.locator("ul[aria-label=\"Вышедшие материалы\"] a[href^=\"https://ventprom.example\"]").count()) === 2, "у каждой строки ссылка на статью");
    check(!/позици[яи] [0-9]|трафик: \d/i.test(await page.locator("body").innerText()), "в списке нет обещаний позиций и трафика");
    // Итоги и подробности по запросу (Issue #453, #865): числа с периодом и источником, «рано судить» и «нет данных» словами, не нулями
    check(await page.locator("[data-metric=\"published\"]").isVisible(), "над списком итоги по вышедшим статьям");
    check((await page.getByRole("region", { name: "В поиске: показы и переходы" }).count()) === 0, "подробности не открыты, пока не нажали");
    await page.getByRole("button", { name: /Подробнее/ }).first().click();
    await page.getByRole("region", { name: "В поиске: показы и переходы" }).waitFor();
    check(await page.getByText(/Числа из Google Search Console/).first().isVisible(), "у результатов назван источник");
    check(await page.getByText(/Это наблюдение, а не вывод о причине/).first().isVisible(), "результаты поданы как наблюдение");
    check(await page.getByText(/Яндекс:.*в поиске/).first().isVisible(), "состояние страницы в поиске Яндекса показано");
    await noOverflow("вышедшие материалы");
    const vw2 = page.viewportSize().width;
    const rights2 = await page.evaluate(() => [".alist", ".kpi-grid", ".acard"].map((q) => document.querySelector(q)?.getBoundingClientRect().right ?? 0));
    check(rights2.every((r) => r <= vw2 + 1), `вышедшие: список, итоги и карточка не шире окна ${vw2}: ${rights2.join(", ")}`);
    // Блок «Как читают статью» не шире своей колонки: таблица недель прокручивается внутри, а не растягивает блок (приемка PR 923)
    await page.locator("[data-slot=\"reader-behavior\"]").first().waitFor();
    const reader = await page.evaluate(() => {
      const el = document.querySelector("[data-slot=\"reader-behavior\"]");
      const box = el?.closest(".acard-block");
      return el && box ? { reader: el.getBoundingClientRect().width, block: box.getBoundingClientRect().width, right: el.getBoundingClientRect().right } : null;
    });
    check(reader !== null && reader.reader <= reader.block + 1, `блок «Как читают статью» не шире колонки: ${reader?.reader} из ${reader?.block}`);
    check(reader !== null && reader.right <= vw2 + 1, `блок «Как читают статью» не выходит за окно ${vw2}: ${reader?.right}`);
    await noYo("вышедшие материалы");
    await shot("20-published");
  },

  async audit({ page, check, go, noOverflow, noYo, shot, start }) {
    const KEY = "demo-audit-key-0000000000000000000000000000";
    await start("connected", "/audit");
    await page.getByRole("heading", { name: "Аудит сайта", exact: true }).waitFor();
    await page.getByText("Отчетов пока нет").waitFor();
    await noOverflow("аудит: пусто");
    await noYo("аудит: пусто");
    await shot("14-audit-empty");
    const field = page.getByLabel("Ссылка или ключ отчета");
    await field.fill("не ключ");
    await page.getByRole("button", { name: "Привязать отчет" }).click();
    check(await page.getByText("Это не похоже на ключ отчета").isVisible(), "мусор вместо ключа не уходит на сервер");
    await field.fill("A".repeat(43));
    await page.getByRole("button", { name: "Привязать отчет" }).click();
    await page.getByText(/Отчет не найден или ссылка устарела/).waitFor();
    check(true, "чужой или неизвестный ключ: одно сообщение");
    await field.fill(`https://app.echo-ai.tech/login#audit=${KEY}`);
    await page.getByRole("button", { name: "Привязать отчет" }).click();
    await page.getByRole("heading", { name: "ventprom.example" }).waitFor();
    await page.getByText("Самое заметное").waitFor();
    check((await page.getByText("Что исправить").count()) === 0, "до контакта полного отчета нет");
    check((await page.getByText(/Что сделать:/).count()) === 0, "до контакта советов нет");
    check(await page.getByText(/откроется, когда вы оставите контакт/).first().isVisible(), "объяснено, как открыть полный отчет");
    check(await page.getByText("Оценки", { exact: true }).isVisible(), "оценки SEO и GEO показаны");
    check(await page.getByText("нет данных", { exact: true }).first().isVisible(), "GEO без данных: «нет данных», не ноль");
    check(await page.getByText(/первых 10 страниц без адресов/).isVisible(), "закрытая часть страниц объяснена");
    await page.getByRole("button", { name: "Скачать открытую часть в PDF", exact: true }).waitFor();
    check(await page.getByRole("button", { name: "Скачать полный PDF", exact: true }).count() === 0, "до заявки полный PDF не предлагается");
    await noOverflow("аудит: треть");
    await noYo("аудит: треть");
    await shot("15-audit-locked");
    await go("/audit");
    await field.fill("demo-audit-full-000000000000000000000000000");
    await page.getByRole("button", { name: "Привязать отчет" }).click();
    await page.getByText("Что исправить").waitFor();
    check(await page.getByText("/catalog/; /about/; /contacts/").isVisible(), "после контакта у вида проблемы страницы видны адреса");
    check(await page.getByText(/Что сделать:/).first().isVisible(), "после контакта у проблемы есть совет");
    check(await page.getByText("Нет данных", { exact: true }).first().isVisible(), "нет данных не выдано за «в порядке»");
    await page.getByRole("button", { name: "Скачать полный PDF", exact: true }).waitFor();
    check(await page.getByRole("button", { name: "Скачать открытую часть в PDF", exact: true }).count() === 0, "после заявки предлагается полный PDF");
    await noOverflow("аудит: полный отчет");
    await noYo("аудит: полный отчет");
    await shot("16-audit-report");
    await go("/audit");
    await page.getByRole("link", { name: /ventprom\.example/ }).first().waitFor();
    check((await page.getByRole("link", { name: /ventprom\.example/ }).count()) === 2, "в списке оба привязанных отчета");
    await go("/audit/net-takogo");
    await page.getByText("Отчет не найден").waitFor();
  },

  async auditFromLanding({ page, check, go, noYo }) {
    // Ссылка с лендинга: ключ во фрагменте, после запуска он убран из адреса и отчет привязан после входа.
    await go("/?mock=connected&mock_login=1#audit=demo-audit-key-0000000000000000000000000000");
    await page.getByText("Привязать отчет аудита к кабинету?").waitFor();
    check(!page.url().includes("audit="), "ключа нет в адресе страницы");
    check(await page.getByRole("region", { name: /Привязать отчет аудита/ }).getByText("ventprom.example").isVisible(), "в карточке виден домен отчета");
    await noYo("аудит с лендинга: карточка");
    await go("/audit");
    await page.getByText("Отчетов пока нет").waitFor();
    check(true, "без нажатия отчет не привязан (даже после перезагрузки: ключ ждет в этой вкладке)");
    await page.getByRole("button", { name: "Привязать отчет" }).first().click();
    await page.getByRole("heading", { name: "ventprom.example" }).waitFor();
    check(page.url().endsWith("/audit/r1"), "переход на привязанный отчет");
    await noYo("аудит с лендинга");
    await go("/audit");
    await page.getByRole("link", { name: /ventprom\.example/ }).waitFor();
  },

  async adminHidden({ page, check, go, start }) {
    const scripts = [];
    page.on("response", (r) => { if (r.url().endsWith(".js") || r.url().includes(".tsx") || r.url().includes(".ts?")) scripts.push(r.url()); });
    await start("connected");
    await homeHeading(page).waitFor();
    check((await page.getByRole("navigation", { name: "Управление" }).count()) === 0, "клиент не видит пункты админки");
    await go("/admin/finance");
    await homeHeading(page).waitFor();
    check(!page.url().includes("/admin"), "клиент с адреса админки уходит на обзор");
    check(!scripts.some((u) => /admin/i.test(u.replace(/^https?:\/\/[^/]+/, ""))), `клиент не скачивает код админки: ${scripts.filter((u) => /admin/i.test(u)).join(", ")}`);
  },

  async admin({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("admin");
    await adminNav(page).waitFor();
    const nav = adminNav(page);
    await nav.getByRole("link", { name: "Финансы" }).click();
    await page.getByRole("heading", { name: "Финансы" }).waitFor();
    await page.getByText("Прибыль до налогов").waitFor(); // раздел открывается с прибыли по клиентам
    await go("/admin/finance/accounts");
    await page.getByText(/на конец \d{2}\.\d{2}\.\d{4}/).first().waitFor();
    check(await page.getByText(/на конец \d{2}\.\d{2}\.\d{4}/).first().isVisible(), "остаток показан с датой, на которую он известен");
    await noOverflow("админка");
    await noYo("админка");
    await shot("14-admin");
    check((await page.locator(".admin-page, .admin-badge").count()) === 0, "янтарной полосы и значка «Админ» на экране админки нет");
    await go("/admin/users");
    await page.getByRole("heading", { name: "Команда" }).waitFor();
    await go("/admin/neizvestno");
    await page.getByRole("heading", { name: "Клиенты", exact: true }).waitFor();
  },

  async adminTotpQr({ page, check, go, start }) {
    // QR второго фактора это картинка data: внутри страницы: политика содержимого страниц обязана ее пропускать
    await start("admin");
    await adminNav(page).waitFor();
    await go("/admin/security");
    await page.getByRole("button", { name: "Сменить приложение" }).click();
    await page.getByRole("button", { name: "Подключить новое приложение" }).click();
    const qr = page.getByRole("img", { name: "QR-код для приложения с кодами" });
    await qr.waitFor();
    check(await qr.evaluate((img) => img.decode().then(() => img.naturalWidth > 0, () => false)), "QR-код нарисован");
  },

  async notifyClient({ page, check, go, noOverflow, noYo, shot, start }) {
    // Кабинет: «Уведомления». Привязка чата кодом, выбор частоты и видов сводок, согласие, пауза, отвязка.
    await start("connected");
    await homeHeading(page).waitFor();
    // Уведомления открываются из меню аккаунта.
    await page.locator(".v10-header .acct").click();
    await page.getByRole("menuitem", { name: "Уведомления" }).click();
    await page.getByRole("heading", { name: "Уведомления" }).waitFor();
    check(page.url().endsWith("/notifications"), "пункт меню аккаунта ведет на /notifications");
    const row = (title) => page.locator("details.set-row").filter({ has: page.locator("summary", { hasText: title }) });
    const card = row(/ВентПром: маркетинг/);
    await card.getByText("Работает").waitFor();
    check((await page.locator("details.set-row[open]").count()) === 0, "настроенный чат и привязка свернуты");
    await shot("30-notify-rows");
    await card.locator("summary").click();
    check((await card.getByLabel(/Позиции в поиске/).count()) === 0, "сводки, которой еще нет, на экране нет");
    await noOverflow("уведомления");
    await noYo("уведомления");
    await shot("30-notify");
    // меняем частоту и виды
    await card.getByLabel("Раз в неделю, в понедельник в 10:00").check();
    await card.getByLabel(/Подключения, которым нужно действие/).check();
    await card.getByRole("button", { name: "Сохранить", exact: true }).click();
    await page.getByText("Сохранено: сводки пойдут в этот чат").waitFor();
    // пауза
    await card.getByRole("button", { name: "Пауза" }).click();
    await card.getByText("На паузе").first().waitFor();
    await card.getByRole("button", { name: "Включить снова" }).click();
    await card.getByText("Работает").waitFor();
    // привязка нового чата: код, ссылка t.me, чат появляется сам
    const add = row("Добавить чат");
    await add.locator("summary").click();
    await page.getByLabel(/Личный чат/).check();
    await page.getByRole("button", { name: "Получить код" }).click();
    const open = page.getByRole("link", { name: "Открыть в Telegram" });
    await open.waitFor();
    check((await open.getAttribute("href"))?.startsWith("https://t.me/") === true, "ссылка ведет на t.me");
    check(await page.getByText(/Код действует еще/).isVisible(), "видно, сколько действует код");
    await noYo("код привязки");
    await shot("31-notify-code");
    const fresh = row("Личный чат с ботом");
    await fresh.waitFor({ timeout: 15000 });
    check(await fresh.evaluate((el) => el.open), "новый чат раскрыт: нужен выбор");
    check(await fresh.getByText("Ждет вашего выбора").isVisible(), "новый чат ждет выбора: без согласия сводок нет");
    check((await fresh.getByRole("checkbox", { checked: true }).count()) === 0, "в новом чате ничего не отмечено заранее");
    check(await fresh.getByText(/Сохранив выбор, вы разрешаете/).isVisible(), "согласие объяснено");
    await shot("32-notify-new-chat");
    // отвязка с подтверждением
    await fresh.getByRole("button", { name: "Отвязать" }).click();
    await fresh.getByRole("button", { name: "Да, отвязать" }).click();
    await fresh.waitFor({ state: "detached" });
    // канал: код публикуется в канале, ссылки нет
    await page.getByLabel(/Канал/).check();
    await page.getByRole("button", { name: "Получить код" }).click();
    await page.getByTestId("notify-code").waitFor();
    check((await page.getByRole("link", { name: "Открыть в Telegram" }).count()) === 0, "для канала ссылки нет");
    await noOverflow("код для канала");
  },

  async notifyMember({ page, check, noYo, shot, start }) {
    await start("member", "/notifications");
    await page.getByText("Настраивает владелец").waitFor();
    check((await page.getByRole("button", { name: "Получить код" }).count()) === 0, "участнику привязка недоступна");
    await noYo("уведомления участника");
    await shot("33-notify-member");
  },

  async adminNotifyBot({ page, check, go, noOverflow, noYo, shot }) {
    // Админка: «Telegram-бот». Токен виден только как маска, менять можно в окне после входа.
    const TOKEN = "123456789:AAH-e2eSECRETtokenSECRETtoken_ab12";
    await go("/?mock=admin&mock_login=1");
    await adminNav(page).waitFor();
    const nav = adminNav(page);
    await nav.getByRole("link", { name: "Настройки" }).click();
    await page.getByRole("link", { name: "Ключи и боты" }).click();
    await page.getByRole("navigation", { name: "Ключи и боты" }).getByRole("link", { name: "Telegram-бот" }).click();
    await page.getByRole("heading", { name: "Telegram-бот" }).waitFor();
    check(page.url().endsWith("/admin/telegram-bot"), "вкладка ведет на /admin/telegram-bot");
    check((await nav.locator("a.active").allTextContents()).join() === "Настройки", "на вкладке бота подсвечены «Настройки»");
    const bot = page.getByRole("article");
    await bot.getByText("Бот работает").waitFor();
    await bot.getByText("Подробности и настройка").click();
    check(await bot.getByText("…a1b2").isVisible(), "видна маска токена");
    await noOverflow("бот уведомлений");
    await noYo("бот уведомлений");
    await shot("34-admin-telegram-bot");
    await page.getByRole("button", { name: "Проверить" }).click();
    await page.getByText("Бот: бот работает").waitFor();
    // замена токена: плохой формат, потом хороший. Токена после сохранения нигде нет
    await page.getByRole("button", { name: "Заменить токен" }).click();
    await page.getByLabel("Токен бота").fill("не токен");
    await page.getByRole("button", { name: "Сохранить" }).click();
    await page.getByText(/не похож на токен BotFather/).waitFor();
    await page.getByLabel("Токен бота").fill(TOKEN.replace("ab12", "rejected"));
    await page.getByRole("button", { name: "Сохранить" }).click();
    await page.getByText(/Telegram не принял этот токен/).waitFor();
    await page.getByLabel("Токен бота").fill(TOKEN);
    await page.getByRole("button", { name: "Сохранить" }).click();
    await bot.getByText("Бот работает").waitFor();
    await bot.getByText("Подробности и настройка").click();
    await bot.getByText("…ab12").waitFor();
    check(!(await page.content()).includes("e2eSECRET"), "токена нет в DOM после сохранения");
    check(!(await page.evaluate(() => JSON.stringify({ ...localStorage, ...sessionStorage }))).includes("e2eSECRET"), "токена нет в localStorage и sessionStorage");
    check(!page.url().includes("SECRET"), "токена нет в адресе");
    await noYo("после сохранения токена");
    await shot("35-admin-telegram-bot-saved");
    // приходы на счет (Issue #1595): отказ банка, токен, группа с темой; токена на странице нет
    const bank = page.getByRole("region", { name: "Приходы на счет" });
    await bank.getByLabel("Токен Т-Банка").fill("t.bad-e2eBANK-0123456789");
    await bank.getByRole("button", { name: "Подключить банк" }).click();
    await bank.getByText(/Банк не принял токен/).waitFor();
    await bank.getByLabel("Токен Т-Банка").fill("t.e2eBANK-token-0123456789");
    await bank.getByRole("button", { name: "Подключить банк" }).click();
    await bank.getByText("Копилка проекта, …2222").waitFor();
    check(!(await page.content()).includes("e2eBANK"), "токена банка нет в DOM после сохранения");
    await bank.getByRole("button", { name: "Подключить чат" }).click();
    await bank.getByText("Включены").waitFor();
    await bank.getByRole("button", { name: "Указать тему" }).click();
    await bank.getByLabel("Ссылка на тему").fill("не ссылка");
    await bank.getByRole("button", { name: "Сохранить тему" }).click();
    await bank.getByText(/не похоже на ссылку темы/).waitFor();
    await bank.getByLabel("Ссылка на тему").fill("https://t.me/c/1234567890/77");
    await bank.getByRole("button", { name: "Сохранить тему" }).click();
    await bank.getByText("Бот пишет в тему № 77 группы.").waitFor();
    await noOverflow("приходы на счет");
    await noYo("приходы на счет");
    // удаление с подтверждением, потом форма добавления
    await page.getByRole("button", { name: "Удалить бота" }).click();
    await page.getByText(/Удалить бота\?/).waitFor();
    await page.getByRole("button", { name: "Да, удалить" }).click();
    await page.getByRole("heading", { name: "Добавить бота" }).waitFor();
  },

  async adminSendingHold({ page, check, go, noOverflow, noYo, shot }) {
    // Issue #2126: запрет отправки после простоя виден суперадмину и снимается кнопкой, но не без записи и загрузки статей
    const block = page.getByRole("region", { name: "Отправка остановлена" });
    const release = block.getByRole("button", { name: "Снять запрет" });
    await go("/admin/engine?mock=admin&mock_login=1&mock_hold=db_identity_changed&mock_hold_imports=no");
    await release.waitFor();
    check(await release.isDisabled(), "без загрузки статей кнопка закрыта");
    check(await block.getByText("нужно повторить").count() === 2, "названы обе недостающие загрузки");
    await noOverflow("запрет без загрузки статей");
    await shot("engine-hold-imports");
    await go("/admin/engine?mock=admin&mock_login=1&mock_hold=run_gap");
    await release.click();
    check(await visible(block.getByText(/Запишите, что проверено/)), "без записи запрет не снимается");
    await block.getByLabel("Что проверено").fill("сервер перезагружали, копию не восстанавливали");
    await release.click();
    check(await visible(block.getByText(/Поставьте отметку/)), "без отметки запрет не снимается");
    await noOverflow("запрет отправки");
    await noYo("запрет отправки");
    await shot("engine-hold");
    await block.getByLabel(/Это был простой/).check();
    await release.click();
    await block.waitFor({ state: "detached" });
    await page.getByRole("region", { name: "Требует человека" }).waitFor();
    check(await page.getByText(/Отправка остановлена/).count() === 0, "после снятия экран о запрете не говорит");
    await go("/admin/engine?mock=staff&mock_login=1&mock_hold=run_gap");
    await page.getByText(/суперадмин/i).first().waitFor();
    check(await block.count() === 0, "сотрудник без прав суперадмина блока не видит");
  },

  async adminHoldAgain({ page, check, go, noOverflow, noYo, shot }) {
    // Issue #2176: после восстановления базы суперадмин сам включает запрет отправки, и когда его нет, и поверх действующего
    const block = page.getByRole("region", { name: "Отправка остановлена" });
    const form = page.getByRole("form", { name: /Включить запрет/ });
    const turnOn = async (name) => {
      await page.getByRole("button", { name }).click();
      await form.getByLabel("Время копии или снимка, по Москве").fill(new Date(Date.now() - 5 * 3600_000 + 3 * 3600_000).toISOString().slice(0, 16));
      await form.getByRole("button", { name }).click();
      check(await visible(page.getByText(/без нее запрет не включается/)), `${name}: без отметки отказ`);
      await noOverflow(name);
      await noYo(name);
      await shot(`engine-${name === "Включить запрет" ? "hold-on" : "hold-again"}`);
      await form.getByLabel(/Базу восстановили из копии/).check();
      await form.getByRole("button", { name }).click();
      await form.waitFor({ state: "detached" });
    };
    await go("/admin/engine?mock=admin&mock_login=1");
    await page.getByRole("region", { name: "Требует человека" }).waitFor();
    check(await block.count() === 0, "запрета нет, блока нет");
    await turnOn("Включить запрет");
    await block.waitFor();
    check(await visible(block.getByText(/Запрет включил сотрудник/)), "после включения виден блок «Отправка остановлена»");
    check(await visible(page.getByText(/Отправка остановлена, снять запрет/)), "и строка в «Требует человека»");
    await go("/admin/engine?mock=admin&mock_login=1&mock_hold=run_gap");
    check(await block.getByText("нужно повторить").count() === 0, "до включения статьи загружены");
    await turnOn("Включить запрет заново");
    await visible(block.getByText(/Запрет включил сотрудник/));
    check(await block.getByText("нужно повторить").count() === 2, "после включения заново статьи нужно загрузить еще раз");
  },

  async adminIndexGate({ page, check, go, noOverflow, noYo, shot }) {
    // Issue #2128: пороги тревоги «Яндекс не берет новые статьи» меняют в карточке клиента
    await go("/admin/clients/c2?mock=admin&mock_login=1");
    await page.getByRole("button", { name: /^Страницы в поиске/ }).first().click();
    const panel = page.getByRole("region", { name: /^Страницы в поиске/ });
    check(await visible(panel.getByText(/В поиске 8 из 20/)), "виден итог последнего расчета");
    check(await visible(panel.getByText(/Яндекс не берет новые статьи/)), "тревога названа");
    await noOverflow("страницы в поиске");
    await noYo("страницы в поиске");
    await panel.scrollIntoViewIfNeeded();
    await shot("client-index-gate");
    await panel.getByLabel(/если в поиске меньше/).fill("101");
    await panel.getByRole("button", { name: "Сохранить" }).click();
    check(await visible(panel.getByText(/целое число от 1 до 100/)), "порог вне пределов не принимается");
    await panel.getByLabel(/если в поиске меньше/).fill("30");
    await panel.getByRole("button", { name: "Сохранить" }).click();
    check(await visible(panel.getByText("Пороги сохранены.")), "порог сохранен");
    check(await visible(panel.getByText("В порядке")), "итог пересчитан по новому порогу");
  },

  async adminPanelQuestion({ page, check, go, noOverflow, noYo, shot }) {
    // Issue #2128: вопрос в черновик панели добавляют на экране, лишний о нише можно убрать
    await go("/admin/ai-probe?mock=admin&mock_login=1");
    await page.getByText("ВентПром (демо)").first().click();
    await page.getByRole("button", { name: "Подготовить вопросы" }).click();
    await page.getByRole("button", { name: "Добавить вопрос" }).click();
    await page.getByRole("textbox", { name: "Новый вопрос" }).fill("Сколько стоит вентиляция для кафе на 50 мест?");
    await noOverflow("новый вопрос");
    await noYo("новый вопрос");
    await shot("panel-question");
    await page.getByRole("button", { name: "Добавить", exact: true }).click();
    const added = page.getByRole("listitem").filter({ hasText: "вентиляция для кафе" });
    check(await visible(added), "вопрос в списке");
    await added.getByRole("button", { name: /^Убрать вопрос/ }).click();
    await added.waitFor({ state: "detached" });
    check(await page.getByRole("button", { name: "Утвердить вопросы" }).isEnabled(), "после удаления утвердить можно");
  },

  async adminNotifyBotReauth({ page, check, go, start, noYo, shot }) {
    await start("admin", "/?mock_reauth=1"); // ждем готовый кабинет: вторая навигация сразу после первой давала гонку (флак)
    await go("/admin/telegram-bot");
    await page.getByText("Для изменения токена подтвердите вход кодом из приложения.").first().waitFor();
    await noYo("повторный ввод кода для бота");
    await shot("36-admin-telegram-bot-reauth");
    await page.getByLabel("Код из приложения").fill("123456");
    await page.getByRole("button", { name: "Подтвердить" }).click();
    await page.getByText("Для изменения токена подтвердите вход кодом из приложения.").first().waitFor({ state: "detached" });
    await page.getByText("Бот работает").waitFor();
    check((await page.getByLabel("Код из приложения").count()) === 0, "после кода плашки нет");
  },

  async adminNotifyBotStaff({ page, check, go, noOverflow, noYo, shot }) {
    // Обычный админ с разделом «Ключи ИИ»: состояние видит и проверяет, токен менять не может
    await go("/?mock=staff&mock_login=1");
    await adminNav(page).waitFor();
    await go("/admin/telegram-bot");
    await page.getByText("Бот работает").waitFor();
    check(await page.getByText(/Менять токен бота может только суперадмин/).isVisible(), "подпись про суперадмина");
    await page.getByText("Подробности и настройка").click();
    check((await page.getByRole("button", { name: "Заменить токен" }).count()) === 0, "нет «Заменить токен»");
    check((await page.getByRole("button", { name: "Удалить бота" }).count()) === 0, "нет «Удалить бота»");
    await page.getByRole("button", { name: "Проверить" }).click();
    await page.getByText("Бот: бот работает").waitFor();
    await noOverflow("бот уведомлений для админа");
    await noYo("бот уведомлений для админа");
    await shot("37-admin-telegram-bot-staff");
  },
  async siteHealth({ page, check, go, noOverflow, noYo, shot, start }) {
    // Issue #114: здоровье сайта, каждый источник отдельно; сбой Метрики не прячет Вебмастер; нет данных словами, не нулем
    await start("connected", "/health");
    await page.getByRole("heading", { name: "Здоровье сайта" }).waitFor();
    const goals = page.getByRole("article", { name: "Цели и визиты" });
    await goals.waitFor();
    check(await goals.getByText("Сбой сбора данных").isVisible(), "сбой Метрики показан у своего источника");
    const search = page.getByRole("article", { name: "Показы и клики в Яндексе" });
    check(await search.getByText("Данные свежие").isVisible(), "Вебмастер при сбое Метрики виден");
    check(!(await search.getByText(/Источник: Яндекс Вебмастер/).isVisible()), "исправный источник свернут");
    await search.locator("summary").click();
    check(await search.getByText(/Источник: Яндекс Вебмастер/).isVisible(), "у источника есть происхождение");
    check(await search.getByText(/Данные на 04\.12\.2026/).isVisible(), "у данных есть дата");
    const speed = page.getByRole("article", { name: "Скорость главной страницы" });
    check(await speed.getByText("Нет данных").first().isVisible(), "скорость: нет данных, не ноль");
    check(await page.getByText(/позиции не обещаем/).isVisible(), "нет обещаний позиций");
    await noOverflow("здоровье сайта");
    // на телефоне innerWidth растет вместе с широким содержимым, поэтому ширину сверяем с clientWidth (PR 2078: «Подключить» уезжала за край)
    const [wide, narrow] = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
    check(wide <= narrow + 1, `здоровье сайта: вбок ${wide} > ${narrow}`);
    await noYo("здоровье сайта");
    await shot("38-site-health");
    // подсказки «?» у края экрана сдвигаются внутрь и не прокручивают страницу (решение 1335)
    await go("/ai");
    await page.getByRole("region", { name: "Люди из нейросетей" }).waitFor();
    check(await page.getByText("Роботы на ваших статьях").count() === 0, "роботов видит только команда");
    await start("admin", "/ai");
    await page.getByRole("heading", { name: "Роботы на ваших статьях" }).waitFor();
    // пока блоки грузятся, экран сдвигается под указателем, и подсказка закрывается сама
    await page.locator('[data-block="robots"]').waitFor();
    await page.waitForFunction(() => !document.querySelector('.ai-page [aria-busy="true"], .ai-page .skel'));
    for (const label of ["Люди из нейросетей", "Что отвечают нейросети", "Роботы на ваших статьях"]) {
      const hint = page.getByRole("region", { name: label }).locator(".hint-btn").first();
      await hint.scrollIntoViewIfNeeded();
      const spot = () => page.evaluate(() => `${Math.round(scrollX)}, ${Math.round(scrollY)}`);
      const before = await spot();
      await hint.click();
      await page.getByRole("tooltip").waitFor();
      const after = await spot();
      check(after === before, `подсказка «${label}» не прокручивает страницу: было ${before}, стало ${after}`);
      const [left, right, width] = await page.getByRole("tooltip").evaluate((el) => { const r = el.getBoundingClientRect(); return [r.left, r.right, innerWidth]; });
      check(left >= 0 && right <= width, `подсказка «${label}» на экране целиком: ${left}-${right} из ${width}`);
      await noOverflow(`подсказка «${label}»`);
      await page.keyboard.press("Escape");
    }
    // меню ведет в «Аналитику» (решение 134): «Здоровье сайта» ушло клиенту из меню в «Работу по сайту» команды
    await start("connected", "/");
    await homeHeading(page).waitFor();
    const nav = clientNav(page);
    check((await nav.getByRole("link", { name: "Здоровье сайта" }).count()) === 0, "клиенту «Здоровья сайта» в меню нет");
    await nav.getByRole("link", { name: "Аналитика" }).click();
    await page.getByRole("heading", { name: "Аналитика", level: 1 }).waitFor();
  },
  // отчет за месяц (Issue #1315): вкладка «Аналитики» -> страница месяца, ширины от телефона до широкого экрана
  async monthlyReport({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("connected", "/analytics?tab=months");
    await page.getByRole("tab", { name: "Отчеты по месяцам", selected: true }).waitFor();
    const link = page.getByRole("link", { name: "Январь 2027" });
    await link.waitFor();
    check(await page.getByText(/Отчет за февраль 2027 соберется/).isVisible(), "сказано, когда следующий отчет");
    await noOverflow("список отчетов");
    await noYo("список отчетов");
    await shot("1-list");
    await link.click();
    await page.getByRole("heading", { level: 1, name: "Отчет за январь 2027" }).waitFor();
    await page.getByRole("region", { name: "Откуда пришли люди" }).waitFor();
    check(await page.getByRole("region", { name: "Что вышло" }).getByRole("link", { name: /^Сайт: Как выбрать/ }).isVisible(), "у материала ссылка на площадку");
    check(await page.locator('[data-source="goals"][data-metric="leads"]').isVisible(), "заявки месяца видны");
    const articles = page.getByRole("region", { name: "Что сделали наши статьи" });
    check(await articles.locator('[data-metric="visits"]').getByText(/не меньше 46/).isVisible(), "визиты через статьи видны");
    check(await articles.getByRole("link", { name: "Сколько стоит обслуживание приточной установки" }).isVisible(), "лучшая статья месяца ссылкой");
    check(await page.getByRole("region", { name: "Что отвечают нейросети" }).getByText("назвали в 4 из 15 ответов").isVisible(), "ответы нейросетей видны");
    const orig = page.viewportSize();
    for (const w of [320, 390, 768, 1280, 1440]) {
      await page.setViewportSize({ width: w, height: orig?.height ?? 800 });
      await afterResize(page);
      await noOverflow(`отчет за месяц, ${w} px`);
      const cut = await page.locator(".mr-table").evaluate((t) => t.scrollWidth > t.closest(".table-wrap").clientWidth + 1);
      check(!cut, `${w} px: таблица источников видна целиком`);
      await shot(`2-report-${w}`);
    }
    if (orig) await page.setViewportSize(orig);
    await noYo("отчет за месяц");
    await page.getByRole("link", { name: "Все отчеты" }).click();
    await link.waitFor();
    await go("/analytics/months/2027-05");
    await page.getByText("Такого отчета нет").waitFor();
  },
  async weeklyReport({ page, check, go, noOverflow, noYo, shot, start }) {
    // наполненный проект: список недель и страница недели
    await start("connected", "/analytics");
    const list = page.getByRole("region", { name: "Отчеты по неделям" });
    const link = list.getByRole("link", { name: "8-14 февраля 2027" });
    await link.waitFor();
    check(await list.getByText("неделя пропущена").isVisible(), "пропущенная неделя названа");
    await list.scrollIntoViewIfNeeded();
    await shot("1-list", false);
    await link.click();
    await page.getByRole("heading", { level: 1, name: "Отчет за неделю 8-14 февраля 2027" }).waitFor();
    await page.getByRole("region", { name: "Откуда пришли люди" }).waitFor();
    check(await page.getByText(/по данным на/).first().isVisible(), "сказано, на какой день числа");
    check(await page.locator('[data-source="goals"][data-metric="leads"]').first().isVisible(), "заявки недели видны");
    check(await page.getByRole("region", { name: "Что заметили" }).getByText("Почти в первой десятке").isVisible(), "наблюдения видны");
    check(await page.getByText("в среднем за месяц, без контрольного сравнения").isVisible(), "сравнение с началом без контроля");
    check((await page.getByRole("region", { name: "Для команды" }).count()) === 0, "клиент служебного не видит");
    const orig = page.viewportSize();
    for (const w of [320, 390, 768, 1280]) {
      await page.setViewportSize({ width: w, height: orig?.height ?? 800 });
      await afterResize(page);
      await noOverflow(`отчет за неделю, ${w} px`);
      const cut = await page.locator(".mr-table").evaluate((t) => t.scrollWidth > t.closest(".table-wrap").clientWidth + 1);
      check(!cut, `${w} px: таблица источников видна целиком`);
      await shot(`2-week-${w}`);
    }
    if (orig) await page.setViewportSize(orig);
    await noYo("отчет за неделю");
    await page.getByRole("link", { name: "Все отчеты" }).click();
    await link.waitFor();
    await go("/analytics/weeks/2027-02-09");
    await page.getByText("Такого отчета нет").waitFor();
    // новый проект: отчетов нет, сказано, когда ждать
    await start("fresh", "/analytics");
    await page.getByText(/Отчетов по неделям пока нет. Первый отчет появится после первой полной недели/).waitFor();
    await noOverflow("новый проект");
    await noYo("новый проект");
    await shot("3-new");
    // сбой источника: «это не ноль», а не нули
    await start("failing", "/analytics/weeks/2027-02-08");
    const yandex = page.getByRole("region", { name: "Весь сайт: Яндекс" });
    await yandex.waitFor();
    check(await yandex.getByText(/Это не ноль/).first().isVisible(), "сбой источника не выдан за ноль");
    check((await yandex.locator("[data-metric]").count()) === 0, "чисел при сбое нет");
    await noOverflow("сбой источника");
    await noYo("сбой источника");
    await shot("4-failing");
  },
  async siteHealthNoSite({ page, check, noOverflow, noYo, shot, start }) {
    await start("fresh", "/health");
    await page.getByRole("heading", { name: "Здоровье сайта" }).waitFor();
    // Issue #569: без сайта одна карточка «Нет данных» вместо девяти одинаковых блоков
    const setup = page.getByRole("region", { name: "Нет данных" });
    await setup.waitFor();
    check(await setup.getByText("Сначала укажите сайт.").isVisible(), "без сайта названо одно действие");
    check(await setup.getByRole("link", { name: "Указать сайт" }).isVisible(), "кнопка «Указать сайт»");
    check((await page.getByRole("article", { name: "Проверка сайта" }).count()) === 0, "блоки без сайта собраны в одну карточку");
    check((await page.getByRole("link", { name: "Указать сайт" }).count()) === 1, "одна кнопка «Указать сайт»");
    check((await page.getByRole("article", { name: "Подключение Яндекса" }).getByText("Нет данных").first().isVisible()), "подключение показано независимо от сайта");
    await noOverflow("здоровье без сайта");
    await noYo("здоровье без сайта");
    await shot("39-site-health-empty");
  },
  async siteHealthRevoked({ page, check, go, noOverflow, noYo, start }) {
    // замечание приемки PR 276: после отзыва доступа Вебмастер и Метрика не показывают числа, скорость от Яндекса не зависит
    await start("connected", "/settings");
    await openSetting(page, "connections");
    await page.getByRole("button", { name: "Отозвать доступ" }).click();
    await page.getByRole("button", { name: "Да, отозвать" }).click();
    await page.getByRole("button", { name: "Подключить Метрику и Вебмастер" }).waitFor();
    await go("/health");
    await page.getByRole("heading", { name: "Здоровье сайта" }).waitFor();
    // Issue #569: источники без доступа собраны в одну карточку с причиной и ссылкой
    const setup = page.getByRole("region", { name: "Нет данных" });
    await setup.waitFor();
    check(await setup.getByText(/Яндекс не подключен/).isVisible(), "причина «Яндекс не подключен»");
    check(await setup.getByRole("link", { name: /Подключения/ }).isVisible(), "ссылка на подключения");
    for (const name of ["Подключение Яндекса", "Права на сайт в Вебмастере", "Индексация статей", "Показы и клики в Яндексе", "Цели и визиты"]) {
      check(await setup.getByText(name, { exact: false }).isVisible(), `${name}: назван в карточке`);
      check((await page.getByRole("article", { name }).count()) === 0, `${name}: чисел нет, отдельного блока нет`);
    }
    const speed = page.getByRole("article", { name: "Скорость главной страницы" });
    check((await speed.getByText("Яндекс не подключен").count()) === 0, "скорость от Яндекса не зависит");
    await noOverflow("здоровье, доступ отозван");
    await noYo("здоровье, доступ отозван");
  },
  async siteHealthExpired({ page, check, noYo, start }) {
    await start("expired", "/health");
    await page.getByRole("heading", { name: "Здоровье сайта" }).waitFor();
    const conn = page.getByRole("article", { name: "Подключение Яндекса" });
    await conn.waitFor();
    check(await conn.getByText("Нужно действие").isVisible(), "статус нужно действие");
    check(await conn.getByText(/Подключите Яндекс заново/).isVisible(), "причина простыми словами");
    await noYo("здоровье, доступ отозван");
  },
  // Issue #333: Google (Search Console и GA4) наравне с Яндексом. Режимы демо: ?mock_google=0|connected|partial|denied|expired|failing|unconfirmed|gsc
  async googleConnect({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("connected", "/settings");
    await openSetting(page, "connections");
    await page.getByRole("heading", { name: "Google: Search Console и GA4" }).waitFor();
    check(await page.getByText("Не подключено").last().isVisible(), "Google не подключен");
    await noOverflow("настройки, Google не подключен");
    await noYo("настройки, Google не подключен");
    await shot("g1-settings-google");
    // Решение владельца 19.12.2026: первое подключение сразу просит Search Console и GA4 на чтение, без отдельного согласия
    await page.getByRole("button", { name: "Подключить Google" }).click();
    await page.getByText(/Google подключен\. Теперь выберите сайт Search Console в мастере подключения/).waitFor();
    check(!page.url().includes("connected="), "параметр connected убран из адреса");
    check((await page.getByText(/ресурс GA4|частично/).count()) === 0, "возврат из Google: GA4 выбирать не зовем, не «частично»");
    await homeReady(page);
    const searchConsole = page.locator('[data-step="search_console"]');
    await searchConsole.getByText("Google Search Console").waitFor();
    check((await page.locator('[data-step="ga4"]').count()) === 0, "шага GA4 в запуске нет");
    check((await searchConsole.getByText("По желанию", { exact: true }).count()) === 1, "шаг Search Console помечен «по желанию»");
    await noOverflow("обзор после возврата из Google");
    await noYo("обзор после возврата из Google");
    await shot("g2-home-google");
    await go("/connect?step=google&guided=1");
    await page.getByRole("heading", { name: "Google: Search Console и GA4" }).waitFor();
    await page.getByRole("radio", { name: /^ventprom\.example.*Сайт подтвержден/ }).waitFor();
    check(await page.getByRole("radio", { name: /^ventprom\.example.*Сайт подтвержден/ }).isChecked(), "подходящий сайт Search Console выбран заранее");
    check(await page.locator("[data-ga4-extra]").getByText("Дополнительно: Google Analytics 4 (GA4)").isVisible(), "GA4 в блоке «Дополнительно»");
    check(await page.locator("[data-ga4-why] summary").isVisible(), "есть пояснение, почему GA4 подключен не у всех");
    check((await page.locator("[data-ga4-consent]").count()) === 0, "галочки согласия на GA4 нет");
    const ga4First = page.getByRole("group", { name: "Ресурс в GA4" });
    await ga4First.getByRole("radio", { name: /ВентПром, сайт/ }).waitFor();
    check(await ga4First.getByRole("radio", { name: /ВентПром, сайт/ }).isChecked(), "подходящий ресурс GA4 выбран заранее, как сайт Search Console");
    check((await page.getByRole("button", { name: "Подключить Google с доступом к GA4" }).count()) === 0, "доступ к GA4 уже выдан: повторно подключать не зовем");
    check((await page.getByText(/unverified\.example/).count()) === 0, "чужой сайт Search Console по умолчанию скрыт");
    await page.getByRole("button", { name: "Показать другие ресурсы этого аккаунта (2)" }).first().click();
    check((await page.getByRole("radio", { name: /unverified\.example/ }).count()) === 0, "чужой сайт Search Console выбрать нельзя");
    check(await page.getByText(/Не выбираются: относятся к другому сайту/).first().isVisible(), "пояснение «относятся к другому сайту»");
    await noOverflow("шаг Google");
    await noYo("шаг Google");
    await shot("g3-step-google");
    await page.getByRole("button", { name: "Все верно" }).click();
    await page.getByRole("heading", { name: "Подключение блога" }).waitFor();
    // Повторный вход в шаг внутри мастера не повторяет поиск (сервер пускает один в 15 секунд): список на месте, ошибки нет
    await page.getByRole("button", { name: "Назад" }).first().click();
    await page.getByRole("heading", { name: "Google: Search Console и GA4" }).waitFor();
    await page.getByRole("radio", { name: /^ventprom\.example.*Сайт подтвержден/ }).waitFor();
    check((await page.getByText("Не удалось найти сайты и ресурсы").count()) === 0, "повторный вход в шаг без ошибки поиска");
    await go("/");
    await homeHeading(page).waitFor();
    await homeReady(page);
    // выбранный сайт Search Console: шаг выполнен, поэтому в карточке запуска его нет (там только то, что осталось), шага GA4 нет совсем
    check((await page.locator('[data-step="search_console"], [data-step="ga4"]').count()) === 0, "в запуске нет ни Search Console, ни GA4");
    // Search Console и GA4 выбраны одним «Все верно»: Google «Подключено», строка не ломает сетку на 360, 700, 1024 и 1280 px
    await go("/connect");
    await googleRowLayout(page, check, "Подключено");
    check(await page.locator('[data-service="google"]').getByText(/GA4: подключен, ресурс №123456789/).isVisible(), "строка Google: GA4 подключен сразу, без отдельного шага");
    check((await page.getByText(/частично/).count()) === 0, "на «Подключениях» нет «частично»");
    await go("/connect?step=google");
    const ga4 = page.getByRole("group", { name: "Ресурс в GA4" });
    await ga4.getByRole("radio", { name: /ВентПром, сайт/ }).waitFor();
    check(await ga4.getByRole("radio", { name: /ВентПром, сайт/ }).isChecked(), "выбор GA4 сохранен");
    check((await page.locator("[data-ga4-consent]").count()) === 0, "согласия на GA4 не спрашиваем");
    await page.getByRole("button", { name: "Показать другие ресурсы этого аккаунта (2)" }).last().click();
    check(await page.getByText(/Адрес сайта в этом ресурсе не смотрели/).isVisible(), "адрес сайта «не смотрели» назван честно");
    check(await page.getByRole("radio", { name: /Потоки не читали/ }).isEnabled(), "непроверенный ресурс GA4 можно выбрать, сервер проверит при сохранении");
    check((await page.getByRole("radio", { name: /Старый сайт/ }).count()) === 0, "чужой ресурс GA4 выбрать нельзя");
    await noOverflow("шаг Google, GA4 выбран");
    await shot("g3b-step-google-ga4");
    // Ресурс GA4 выбран, а при новом подключении доступ к GA4 не выдан: числа GA4 не собираются, это «частично»
    await go("/settings?mock_google=partial");
    await openSetting(page, "connections");
    await page.getByRole("button", { name: "Подключить Google" }).click();
    await page.getByText(/Google подключен частично\. Ресурс GA4 у вас выбран/).waitFor();
    await go("/connect");
    await googleRowLayout(page, check, "Подключено частично");
  },
  // Решение владельца 19.12.2026: главная кнопка «Подключить Google» сразу просит и GA4, после возврата выбор ресурса GA4 открыт без галочек
  async googleConsentFirst({ page, check, noOverflow, start }) {
    await start("connected", "/connect?step=google");
    await page.getByRole("heading", { name: "Google: Search Console и GA4" }).waitFor();
    check((await page.locator("[data-ga4-consent]").count()) === 0, "галочки согласия на GA4 нет");
    await page.getByRole("button", { name: "Подключить Google", exact: true }).click();
    await page.getByText("Доступ к Google выдан. Осталось выбрать сайт Search Console ниже.").waitFor();
    await page.getByRole("group", { name: "Ресурс в GA4" }).getByRole("radio", { name: /ВентПром, сайт/ }).waitFor();
    await noOverflow("шаг Google после первого подключения");
  },
  // Решение 103, быстрый запуск: сервер предлагает только Search Console (?mock_google=gsc). GA4 не ошибка и не «выдайте право».
  async googleGscOnly({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("connected", "/settings?mock_google=gsc");
    await openSetting(page, "connections");
    await page.getByRole("button", { name: "Подключить Google" }).click();
    await page.getByText(/Google подключен\. Теперь выберите сайт Search Console в мастере подключения/).waitFor();
    check((await page.getByText(/частично/).count()) === 0, "возврат из Google: не «частично», GA4 не предлагается");
    await noOverflow("обзор, Google только Search Console");
    await noYo("обзор, Google только Search Console");
    await go("/settings");
    await openSetting(page, "connections");
    await page.getByRole("heading", { name: "Google: Search Console", exact: true }).waitFor();
    check((await page.getByText(/^GA4: /).count()) === 0, "в настройках GA4 не назван (решение 1531)");
    check((await page.getByText(/отметьте оба права|Выдан доступ только/).count()) === 0, "нет призыва отметить оба права");
    await noOverflow("настройки, Google только Search Console");
    await go("/connect?step=google");
    await page.getByRole("radio", { name: /^ventprom\.example.*Сайт подтвержден/ }).waitFor();
    check((await page.getByText(/GA4|не прошло проверку Google/).count()) === 0, "ни GA4, ни предупреждения о проверке (решение 1531)");
    check((await page.getByText(/bad_response|Не удалось получить данные/).count()) === 0, "GA4 не ошибка");
    check((await page.getByRole("button", { name: "Повторить поиск" }).count()) === 0, "нет «Повторить поиск»");
    check((await page.getByText(/Доступ к GA4 вы не выдали/).count()) === 0, "нет «GA4 не выдан»");
    await noOverflow("шаг Google, только Search Console");
    await noYo("шаг Google, только Search Console");
    await shot("g9-step-google-gsc-only");
    // Сохранили и сразу открыли шаг снова (сервер пускает один поиск в 15 секунд): список на месте, не сбой
    await page.getByRole("button", { name: "Все верно" }).click();
    await page.getByRole("heading", { name: "Подключения", level: 1 }).waitFor();
    await page.locator('[data-service="google"] a.btn.primary, [data-service="google"] a.cx-link').first().click();
    await page.getByRole("radio", { name: /^ventprom\.example.*Сайт подтвержден/ }).waitFor();
    check((await page.getByText("Не удалось найти сайты и ресурсы").count()) === 0, "повторное открытие шага сразу после сохранения без сбоя");
  },
  // Решение 103, п. 2: клиент, ранее выдавший GA4, после переключения сервера на `gsc` продолжает работать (демо: connected, затем gsc).
  async googleGscKeptGa4({ page, check, go, noOverflow, start }) {
    await start("connected", "/settings?mock_google=connected");
    await openSetting(page, "connections");
    await page.getByRole("heading", { name: "Google: Search Console и GA4" }).waitFor();
    await go("/settings?mock_google=gsc");
    await openSetting(page, "connections");
    await page.getByRole("heading", { name: "Google: Search Console и GA4" }).waitFor();
    check(await page.getByText("GA4: доступ выдан").isVisible(), "GA4 выдан раньше: «доступ выдан»");
    check((await page.getByText(/GA4 сейчас не подключаем|пока не подключаем/).count()) === 0, "нет «сейчас не подключаем» и «пока не подключаем»");
    await noOverflow("настройки, gsc, GA4 выдан раньше");
    await go("/connect?step=google");
    await page.getByRole("radio", { name: /^ventprom\.example.*Сайт подтвержден/ }).waitFor();
    // GA4, выданный раньше, читается и выбирается без галочек (решение владельца 19.12.2026)
    await page.getByRole("group", { name: "Ресурс в GA4" }).getByRole("radio", { name: /ВентПром, сайт/ }).waitFor();
    check((await page.getByText(/GA4 сейчас не подключаем/).count()) === 0, "в мастере GA4 читается и выбирается");
  },
  async googleHidden({ page, check, go, noYo, start }) {
    await start("connected", "/settings?mock_google=0");
    await openSetting(page, "connections");
    await page.getByRole("heading", { name: "Настройки" }).waitFor();
    check((await page.getByText(/Google: Search Console/).count()) === 0, "Google выключен: карточки в настройках нет");
    check((await page.getByRole("button", { name: /Подключить Google/ }).count()) === 0, "кнопки нет");
    await go("/");
    await homeHeading(page).waitFor();
    // Считаем только после загрузки данных: до нее слов про Google на экране еще нет
    await page.getByTestId("analysis-steps").locator('[data-stage="sources"]').waitFor({ state: "attached" }); // блок свернут в «Подробнее»
    const engines = page.getByTestId("v10-traffic").locator(".v10-search-engines");
    await engines.waitFor({ state: "attached" });
    await page.waitForFunction(() => !document.querySelector('[aria-busy="true"]'));
    // Переходы из поиска Google считает Яндекс Метрика, подключение Google для них не нужно: эта строка остается, других нет
    check((await engines.getByText(/Google/).count()) === 1, "в источниках визитов есть переходы из Google по Метрике");
    const mentions = await page.getByText(/Google/).evaluateAll((els) => els.filter((e) => !e.closest(".v10-search-engines")).map((e) => e.textContent.trim().slice(0, 80)));
    check(mentions.length === 0, `на обзоре про подключение Google ни слова: ${mentions.join("; ")}`);
    await go("/connect?step=google");
    await page.getByRole("heading", { name: "Подключения", level: 1 }).waitFor();
    check((await page.getByRole("heading", { name: "Google: Search Console и GA4" }).count()) === 0, "шага Google в мастере нет");
    await go("/connect");
    await page.getByRole("heading", { name: "Подключения", level: 1 }).waitFor();
    check((await page.locator('[data-service="google"]').count()) === 0, "карточки Google на экране подключений нет");
    await noYo("без Google");
  },
  // Выдан только Search Console (клиент снял галочку GA4 в Google): это полное подключение, GA4 необязателен
  async googlePartial({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("connected", "/settings?mock_google=partial");
    await openSetting(page, "connections");
    await page.getByRole("button", { name: "Подключить Google" }).click();
    await page.getByText(/Google подключен\. Теперь выберите сайт Search Console/).waitFor();
    check((await page.getByText(/частично|Выдан доступ только/).count()) === 0, "без GA4 не «частично»");
    await go("/connect?step=google");
    await page.getByRole("radio", { name: /^ventprom\.example.*Сайт подтвержден/ }).waitFor();
    await page.getByText(/Доступ к GA4 вы не выдали/).waitFor();
    await noOverflow("только Search Console, GA4 не выдан");
    await noYo("только Search Console, GA4 не выдан");
    await shot("g4-partial");
    await go("/settings");
    await openSetting(page, "connections");
    await page.getByText("GA4: не подключен (только если счетчик уже стоит на сайте)").waitFor();
    await page.getByText("Search Console: доступ выдан").waitFor();
  },
  async googleDenied({ page, check, noYo, start }) {
    await start("connected", "/settings?mock_google=denied");
    await openSetting(page, "connections");
    await page.getByRole("button", { name: "Подключить Google" }).click();
    await page.getByText(/Вы не дали доступ в Google/).waitFor();
    check(!page.url().includes("connect_error") && !page.url().includes("provider="), "параметры возврата убраны из адреса");
    // на Главной есть плитка «Показы в Яндексе» (B14.11): проверяем текст отказа, а не всю страницу
    check((await page.getByText(/доступ в Яндексе/).count()) === 0, "текст про Google, не про Яндекс");
    await noYo("отказ в согласии Google");
  },
  async googleDisconnect({ page, check, noOverflow, noYo, shot, start }) {
    await start("connected", "/settings?mock_google=unconfirmed");
    await openSetting(page, "connections");
    await page.getByRole("button", { name: "Подключить Google" }).click();
    await page.getByText(/Google подключен\./).waitFor();
    await page.goto(`${page.url().split("?")[0]}settings`);
    await openSetting(page, "connections");
    await page.getByRole("heading", { name: "Google: Search Console и GA4" }).waitFor();
    await page.getByRole("button", { name: "Отключить Google" }).click();
    await shot("g5-disconnect-confirm");
    await page.getByRole("button", { name: "Да, отключить" }).click();
    await page.getByText(/Google не подтвердил отзыв доступа/).waitFor();
    check(await page.getByRole("link", { name: /Открыть доступы в аккаунте Google/ }).isVisible(), "совет проверить доступы в аккаунте Google");
    check(await page.getByRole("button", { name: "Подключить Google" }).isVisible(), "после отключения можно подключить снова");
    await noOverflow("отключение Google");
    await noYo("отключение Google");
    await shot("g6-disconnected-unconfirmed");
  },
  async googleExpired({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("connected", "/settings?mock_google=expired");
    await openSetting(page, "connections");
    await page.getByRole("button", { name: "Подключить Google заново" }).first().waitFor();
    check((await page.getByRole("button", { name: "Подключить заново", exact: true }).count()) === 0, "Яндекс работает: его плашки нет");
    await go("/brief");
    await page.getByRole("heading", { name: /Бриф/ }).first().waitFor();
    check(await page.getByText(/Доступ к Google перестал работать/).first().isVisible(), "плашка Google на всех экранах");
    await noOverflow("плашка Google");
    await noYo("плашка Google");
    await shot("g7-google-banner");
    // Обзор: названия шагов запуска не сжимаются и не перекрываются плашкой «Нужно действие» (на 390 раньше было 18 px при тексте 92 px)
    await go("/");
    await homeReady(page);
    await page.getByRole("heading", { name: "Запуск" }).first().waitFor();
    const narrow = await page.evaluate(() =>
      [...document.querySelectorAll(".list-item .title")]
        .filter((el) => el.scrollWidth > el.clientWidth + 1 || el.clientWidth < 60)
        .map((el) => `${el.textContent} ${el.clientWidth}/${el.scrollWidth}`),
    );
    check(narrow.length === 0, `названия шагов запуска не сжаты: ${narrow.join("; ")}`);
    await noOverflow("обзор, шаги запуска");
    await shot("g8-home-steps");
  },
  async help({ page, check, go, noOverflow, noYo, shot, start }) {
    // Issue #560: «Нужна помощь» в шапке на каждом экране, подсказка по текущему шагу, готовое сообщение нам.
    await start("fresh", "/connect");
    await page.getByRole("heading", { name: "Подключения", level: 1 }).waitFor();
    const btn = page.getByRole("link", { name: "Нужна помощь" });
    check(await btn.isVisible(), "кнопка «Нужна помощь» видна на экране подключений");
    const box = await btn.boundingBox();
    check(box !== null && box.width >= 44 && box.height >= 32, `кнопка помощи достаточно большая: ${box && `${Math.round(box.width)}x${Math.round(box.height)}`}`);
    await btn.click();
    await page.getByRole("heading", { name: "Помощь", level: 1 }).waitFor();
    await page.getByRole("heading", { name: "Подключения: порядок и пропуск" }).waitFor();
    await noOverflow("помощь по подключениям");
    await noYo("помощь по подключениям");
    await shot("h1-help-connect");
    // шаг мастера: подсказка именно по этому шагу, ошибки раскрываются, сообщение называет страницу
    await go("/connect?step=metrika&guided=1&mock=fresh&mock_login=1");
    await page.locator(".v10-shell").waitFor();
    await page.getByRole("link", { name: "Нужна помощь" }).click();
    await page.getByRole("heading", { name: "Яндекс Метрика", level: 2 }).waitFor();
    await page.getByText("Счетчик на сайте найден, но в вашем списке его нет").click();
    check(await page.getByRole("link", { name: "Счетчик на чужом аккаунте" }).first().isVisible(), "раскрытая причина ведет на инструкцию");
    const ext = page.getByRole("link", { name: /Открыть Яндекс Метрику/ });
    check((await ext.getAttribute("target")) === "_blank" && /noopener/.test((await ext.getAttribute("rel")) ?? ""), "внешняя ссылка в новой вкладке без opener");
    await page.getByLabel("Что не получается").fill("Не вижу свой счетчик");
    await noOverflow("помощь по Метрике");
    await noYo("помощь по Метрике");
    await shot("h2-help-metrika");
    await page.getByRole("button", { name: "Отправить", exact: true }).click();
    await page.getByText(/Обращение № \d+ получено/).waitFor();
    check(true, "обращение ушло, номер на экране");
    // «Вернуться» ведет на тот же шаг
    await page.getByRole("link", { name: "Вернуться" }).click();
    await page.getByRole("heading", { name: "Яндекс Метрика" }).first().waitFor();
    check(page.url().includes("step=metrika"), "«Вернуться» ведет на тот же шаг");
    // «Написать нам» прямо под шагом
    await page.getByRole("button", { name: "Написать нам" }).click();
    await page.getByLabel("Что не получается").fill("Не вижу свой счетчик");
    await noOverflow("«Написать нам» под шагом");
    await shot("h2-help-under-step");
    await page.getByRole("button", { name: "Отправить", exact: true }).click();
    await page.getByText(/Обращение № \d+ получено/).waitFor();
    // почта письмо не приняла: текст на месте, готовое сообщение можно скопировать
    await go("/help?from=%2Fconnect%3Fstep%3Dmetrika&mock=failing&mock_login=1");
    await page.getByLabel("Что не получается").fill("Не вижу свой счетчик");
    await page.getByRole("button", { name: "Отправить", exact: true }).click();
    const msg = await page.getByLabel("Готовое сообщение для письма").inputValue();
    check(msg.includes("Не вижу свой счетчик") && msg.includes("/connect?step=metrika"), "сообщение называет проблему и страницу");
    check(!/token|secret|пароль:/i.test(msg), "в сообщении нет секретов");
    await noOverflow("обращение не ушло");
    await shot("h2-help-refused");
    await page.getByRole("button", { name: "Скопировать сообщение" }).click();
    await page.getByText(/Сообщение скопировано|Не удалось скопировать/).waitFor();
    check(true, "копирование отвечает клиенту в любом случае");
    await go("/connect?mock=fresh&mock_login=1");
    // обзор и анкета тоже имеют свою подсказку
    await go("/brief");
    await page.getByRole("link", { name: "Нужна помощь" }).click();
    await page.getByRole("heading", { name: "Анкета «О компании»", level: 2 }).waitFor();
    await noOverflow("помощь по анкете");
    // чужой адрес в from не принимается
    await go("/help?from=%2F%2Fevil.example");
    await page.getByRole("heading", { name: "С чего начать", level: 2 }).waitFor();
    check((await page.getByRole("link", { name: "На обзор" }).getAttribute("href")) === "/", "чужой адрес в from отброшен");
  },
  async businessAndAudit({ page, check, go, noOverflow, noYo, shot }) {
    // «Продажи» на сервере выключены: прежний список заявок. Включенный раздел проверяет sales
    await go("/admin/finance/business?mock=admin&mock_login=1&mock_sales=off");
    await page.getByRole("heading", { name: "Финансы" }).waitFor();
    const metrics = page.locator(".business-kpis");
    await metrics.getByRole("link", { name: /Платящие клиенты/ }).waitFor();
    check(await metrics.getByRole("link", { name: /Выручка в месяц/ }).isVisible(), "выручка показана в основных показателях");
    await page.locator(".business-method > summary").click();
    await page.getByText("Оплачено сайтов на сегодня", { exact: true }).waitFor();
    await page.getByText(/Нет данных выписок за период/).waitFor();
    await page.locator(".business-method > summary").click();
    const leads = page.getByRole("region", { name: "Заявки аудита" });
    await leads.getByText("Новые", { exact: true }).waitFor();
    check(await leads.getByText("Новые", { exact: true }).locator("..").getByText("1", { exact: true }).isVisible(), "одна новая заявка");
    await noOverflow("Финансы: «Бизнес»");
    await noYo("Финансы: «Бизнес»");
    await shot("1047-business");
    await leads.getByRole("link", { name: "Все заявки" }).click();
    await page.getByRole("button", { name: "Доска", exact: true }).click();
    const card = page.getByRole("article", { name: "ventprom.example", exact: true });
    const phone = page.getByRole("article", { name: "old-ventprom.example", exact: true });
    await phone.getByRole("button", { name: "Скачать полный PDF" }).waitFor();
    await phone.getByRole("button", { name: "Показать контакт" }).click();
    await phone.getByText("+79990000000", { exact: false }).first().waitFor();
    await page.getByRole("button", { name: "Список", exact: true }).click();
    check(await page.getByText("+79990000000", { exact: false }).count() === 0, "смена вида скрывает раскрытый телефон");
    await page.getByRole("button", { name: "Доска", exact: true }).click();
    await noOverflow("Заявки аудита");
    await noYo("Заявки аудита");
    await shot("1047-board");
    await page.getByRole("tab", { name: "Настройки", exact: true }).click();
    await page.getByRole("heading", { name: "Сбор контактов", exact: true }).waitFor();
    check(await card.count() === 0, "в настройках скрыта доска с контактами");
    await noOverflow("настройки сбора контактов");
    await page.getByRole("tab", { name: "Заявки", exact: true }).click();
    await card.waitFor();
    const grip = card.locator(".lead-grip");
    await grip.scrollIntoViewIfNeeded();
    const target = page.locator('[data-lead-column="in_work"]');
    const from = await grip.boundingBox();
    const to = await target.boundingBox();
    const x = from.x + from.width / 2, y = from.y + from.height / 2;
    const dest = Math.min(to.x + 30, page.viewportSize().width - 10);
    if (await page.evaluate(() => navigator.maxTouchPoints > 0)) {
      const touch = await page.context().newCDPSession(page);
      const send = (type, points) => touch.send("Input.dispatchTouchEvent", { type, touchPoints: points });
      await send("touchStart", [{ x, y }]);
      // этапы друг под другом: палец у нижнего края прокручивает страницу до следующего этапа
      const column = async () => (await target.boundingBox()).y + 30, edge = page.viewportSize().height - 60;
      await send("touchMove", [{ x: dest, y: edge }]);
      for (let i = 0; i < 60 && await column() > edge - 60; i++) await page.waitForTimeout(50); // палец стоит, страница едет
      check(await column() <= edge - 60, "следующий этап виден, пока карточку несут");
      await send("touchMove", [{ x: dest, y: await column() }]);
      await send("touchEnd", []);
      await touch.detach();
    } else {
      await page.mouse.move(x, y);
      await page.mouse.down();
      await page.mouse.move(dest, y, { steps: 6 });
      await page.mouse.up();
    }
    await target.getByRole("article", { name: "ventprom.example", exact: true }).waitFor();
    await card.getByRole("button", { name: "Отметить обработанной" }).click();
    await page.locator('[data-lead-column="done"]').getByRole("article", { name: "ventprom.example", exact: true }).waitFor();
    await noOverflow("Доска после переноса");
  },

  async domainMove({ page, check, go, noOverflow, noYo, shot }) {
    await go("/admin/clients/c2?mock=admin&mock_login=1&mock_domain_move=1");
    const panel = page.getByRole("region", { name: "Переход на другой домен" });
    const button = (name) => panel.getByRole("button", { name, exact: true });
    await page.getByText("Техническое", { exact: true }).click();
    await button("Сменить домен").click();
    await panel.getByRole("combobox").selectOption("relocation");
    await panel.getByLabel("Новый домен").fill("www.ventprom.example");
    check(await button("Подготовить карточку").isDisabled(), "повтор домена с www не создает проекта");
    await panel.getByLabel("Новый домен").fill("new-ventprom.example");
    await button("Подготовить карточку").click();
    await button("Подтвердить создание").click();
    const pay = panel.getByRole("link", { name: "Запишите фактическую оплату" });
    check(await pay.getAttribute("href") === "/admin/finance/payments/c-new", "оплата относится к новой карточке");
    await button("Выдать доступ").click();
    await button("Подтвердить выдачу доступа").click();
    await panel.getByText(/Доступ не выдан/).waitFor();
    await noOverflow("переход на новый домен до оплаты");
    await noYo("переход на новый домен");
    await shot("1047-domain-move");
    await button("Отменить подготовку").click();
    await button("Подтвердить отмену").click();
    await panel.getByText(/Подготовка отменена/).waitFor();
    await noOverflow("отмена перехода");
  },

  async accessInvite({ page, check, start, noOverflow, noYo, shot }) {
    await start("staff", "/connect"); // ссылку клиенту отправляет сотрудник, сам клиент карточку не видит
    const card = page.getByRole("region", { name: "Запросить доступы у клиента" });
    const button = (name) => card.getByRole("button", { name, exact: true });
    const consent = card.getByText("Этой же кнопкой вы разрешаете нам:");
    await consent.waitFor();
    await noOverflow("список согласия у кнопки ссылки");
    await button("Запросить доступы").click();
    const link = card.getByLabel("Ссылка для клиента");
    await link.waitFor();
    await consent.waitFor({ state: "detached" });
    await page.getByRole("button", { name: "Остановить", exact: true }).waitFor(); // настройка запущена вместе со ссылкой
    check(/\/access-link#.+/.test(await link.inputValue()), "секрет ссылки стоит после #: на сервер и в журналы он не попадает");
    await button("Показать QR-код").click();
    await card.getByRole("img", { name: /QR/ }).waitFor();
    await button("Текст сообщения").click();
    check((await card.getByLabel("Сообщение клиенту").inputValue()).includes(await link.inputValue()), "в сообщении есть ссылка");
    const guide = await card.getByRole("link", { name: "Инструкция клиенту" }).getAttribute("href");
    check(/echo-ai\.tech\/podklyuchenie\//.test(guide) && (await card.getByLabel("Сообщение клиенту").inputValue()).endsWith(guide), "в сообщении есть инструкция для типа сайта");
    check(await card.getByText("Telegram-канал: ждем клиента").isVisible(), "в списке сервисов есть Telegram-канал");
    await noOverflow("ссылка, QR-код и сообщение");
    await noYo("запрос доступов");
    await shot("access-invite");
    await button("Создать новую ссылку").click();
    await button("Да, создать").click();
    await card.getByText("Да, создать").waitFor({ state: "detached" });
    await link.waitFor();
    await button("Отозвать ссылку").click();
    await button("Да, отозвать").click();
    await card.getByText(/Ссылка отозвана/).waitFor();
    check(await link.count() === 0 && await button("Запросить доступы").isVisible(), "после отзыва ссылки на экране нет");
  },

  async projectHandoff({ page, check, go, noOverflow, noYo, shot }) {
    await go("/admin/clients/c1?mock=admin&mock_login=1");
    await page.getByRole("button", { name: "Передать сотруднику echo-ai.tech" }).click();
    const panel = page.getByRole("region", { name: "Передача проекта" });
    const button = (name) => panel.getByRole("button", { name, exact: true });
    await panel.getByText("Проект ведет Ольга (olga)").waitFor();
    check(await button("Проверить и передать").isDisabled(), "без выбора сотрудника передать нельзя");
    await panel.getByLabel("Кому передать").selectOption({ label: "Анна (anna)" });
    await button("Проверить и передать").click();
    await panel.getByText(/сразу пропадет из/).waitFor();
    await noOverflow("подтверждение передачи проекта");
    await noYo("передача проекта");
    await shot("project-handoff");
    await button("Передать проект").click();
    await panel.getByText("Проект ведет Анна (anna)").waitFor();
  },

  async salesAudit({ page, check, go, noOverflow, noYo, shot }) {
    await go("/admin/site-audit?mock=admin&mock_login=1");
    const table = page.getByRole("table", { name: "Проверки сайтов" });
    await table.waitFor();
    check(await table.getByRole("button", { name: /Скачать PDF/ }).count() === 1, "PDF только у открывшегося сайта");
    await page.getByLabel("Сайт", { exact: true }).fill("localhost");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Нужен адрес сайта/).waitFor();
    await page.getByLabel("Сайт", { exact: true }).fill("https://new-lead.example/catalog");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText("Страниц: 12 из 40").waitFor();
    await noOverflow("аудит для продаж");
    await noYo("аудит для продаж");
    await shot("sales-audit");
    await page.getByRole("button", { name: "Скачать PDF: new-lead.example" }).waitFor();
  },

  /** Рабочий день в «Продажах»: найти, записать шаг и заметку, перенести на доске, внести заявку вручную, вернуть обработанную. */
  async sales({ page, check, go, noOverflow, noYo, shot }) {
    await go("/admin/leads?mock=admin&mock_login=1");
    const button = (name) => page.getByRole("button", { name, exact: true });
    const site = "old-ventprom.example";
    await button(site).waitFor();
    check(!/\+7999/.test(await page.locator("body").innerText()), "контакты закрыты до нажатия");
    await noOverflow("Продажи: список");
    await noYo("Продажи: список");
    await shot("1671-sales-list");
    await page.getByLabel("Поиск заявок").fill("вторую студию");
    await button("parket.example").waitFor({ state: "detached" });
    await button(site).click();
    await page.getByRole("heading", { name: site, level: 1 }).waitFor();
    const top = await page.locator(".sale-title").evaluate((el) => el.getBoundingClientRect().top - (document.querySelector("header")?.getBoundingClientRect().bottom ?? 0));
    check(top >= 0, "название заявки не под шапкой");
    await page.getByLabel("Следующий шаг").fill("Отправить договор");
    await button("Сохранить").click();
    await page.getByText("Отправить договор").waitFor();
    await page.getByLabel("Новая заметка").fill("Просили счет на компанию");
    await button("Добавить заметку").click();
    await page.locator(".sale-note", { hasText: "Просили счет на компанию" }).waitFor();
    await noOverflow("Продажи: заявка");
    await noYo("Продажи: заявка");
    await shot("1671-sales-lead");
    await page.goBack();
    await page.getByText("Заметки · 2").waitFor();
    check(await page.getByLabel("Поиск заявок").inputValue() === "вторую студию", "после возврата поиск на месте");
    await page.getByLabel("Поиск заявок").fill("");
    await button("Доска").click();
    await button("klen.example").waitFor();
    await noOverflow("Продажи: доска");
    await shot("1671-sales-board");
    await button("klen.example").click();
    await button("Вернуть в работу").click();
    await page.getByLabel("Результат общения").waitFor();
    await button("← Все заявки").click();
    await page.locator('[data-lead-column="in_work"]').getByRole("article", { name: "klen.example", exact: true }).waitFor();
    await button("Добавить заявку").click();
    const form = page.getByRole("region", { name: "Новая заявка" });
    await form.getByLabel("Сайт").fill("new-sale.example");
    await form.getByLabel("Телефон или @имя в Telegram").fill("@demo_new");
    await form.getByLabel("Откуда пришла").selectOption("call");
    await form.getByRole("checkbox").check();
    await noOverflow("Продажи: новая заявка");
    await form.getByRole("button", { name: "Добавить заявку" }).click();
    await page.getByRole("heading", { name: "new-sale.example", level: 1 }).waitFor();
    await button("Полный отчет").waitFor(); // проверка сайта закончилась, пока карточка открыта
  },

  async proposalPrint({ page, check, go, noOverflow, noYo, shot }) {
    await go("/admin/leads?mock=admin&mock_login=1");
    await openProposal(page);
    const panel = page.getByRole("region", { name: "Коммерческое предложение" });
    await fillProposal(panel);
    await panel.getByRole("button", { name: "Сохранить черновик" }).click();
    const approve = panel.getByRole("button", { name: "Утвердить версию" });
    const print = panel.getByRole("button", { name: "Печать или сохранение в PDF" });
    check(await approve.isDisabled() && await print.count() === 0, "печать недоступна до проверки текста");
    await panel.getByRole("checkbox", { name: /Проверил текст и условия/ }).check();
    await approve.click();
    await print.waitFor();
    await noOverflow("переговоры и утвержденное предложение");
    await noYo("предложение");
    await shot("1047-proposal");
    // Системный диалог заменяем отметкой. Окно и документ создает сам кабинет.
    await page.evaluate(() => {
      const open = window.open.bind(window);
      window.open = (...args) => {
        const child = open(...args);
        if (child) child.print = () => { child.document.body.dataset.printed = "yes"; };
        return child;
      };
    });
    const [paper] = await Promise.all([page.waitForEvent("popup"), print.click()]);
    try {
      await paper.locator('body[data-printed="yes"]').waitFor();
      await paper.emulateMedia({ media: "print" });
      check(await paper.locator("article h3").count() === 7, "в предложении семь разделов");
      const contents = await paper.locator("body").innerText();
      check(contents.includes("25 000 рублей") && contents.includes("old-ventprom.example") && contents.includes("14 дней после утверждения"), "напечатана согласованная версия");
      check(!/79990000000|\*{3}|Заявки аудита|Что дальше|Заметки/.test(contents), "в печать не попало содержимое карточки");
      check(await paper.locator("nav,button,form,input,select").count() === 0, "нет навигации и полей форм");
      check(await paper.evaluate(() => window.opener === null), "окно печати изолировано");
      const pdf = await paper.pdf({ format: "A4" });
      check(pdf.length > 1000 && pdf.subarray(0, 5).toString() === "%PDF-", "браузер сформировал документ PDF");
    } finally {
      await paper.close();
    }
  },

  async proposalRevokedInAnotherTab({ page, check, go, noOverflow, noYo }) {
    const path = "/admin/leads?mock=admin&mock_login=1&mock_proposal_tabs=1";
    for (const step of ["Сохранить черновик", "Утвердить версию", "Печать или сохранение в PDF"]) {
      await go(path);
      await openProposal(page);
      const panel = page.getByRole("region", { name: "Коммерческое предложение" });
      await fillProposal(panel);
      if (step !== "Сохранить черновик") {
        await panel.getByRole("button", { name: "Сохранить черновик" }).click();
        await panel.getByRole("checkbox", { name: /Проверил текст и условия/ }).check();
      }
      if (step === "Печать или сохранение в PDF") {
        await panel.getByRole("button", { name: "Утвердить версию" }).click();
        await panel.getByRole("article", { name: "Документ для клиента" }).waitFor();
        await page.evaluate(() => {
          const open = window.open.bind(window);
          window.open = (...args) => {
            const child = open(...args);
            window.printTab = child;
            if (child) child.print = () => { window.printCalled = true; };
            return child;
          };
        });
      }
      const action = panel.getByRole("button", { name: step, exact: true });
      await action.waitFor();
      const other = await page.context().newPage();
      try {
        await other.goto(new URL(path, page.url()).href);
        await other.getByRole("button", { name: "Настройки и отзыв согласия" }).click();
        const revoke = other.getByRole("region", { name: "Отзыв согласия" });
        await revoke.getByText("Отзыв согласия", { exact: true }).click(); // форма раскрывается строкой
        await revoke.getByLabel("Тип контакта").selectOption("phone");
        await revoke.getByLabel("Контакт", { exact: true }).fill("+79990000000");
        await revoke.getByRole("button", { name: "Найти и удалить" }).click();
        await revoke.getByRole("button", { name: "Да, удалить" }).click();
        await other.getByText(/Удалено заявок: 1/).waitFor();
      } finally {
        await other.close();
      }
      await action.click();
      await page.getByText(/Действие отменено, список обновлен/).waitFor();
      check(await panel.count() === 0, step + ": закрыты черновик и прежний документ");
      check(await page.getByRole("button", { name: "old-ventprom.example", exact: true }).count() === 0, step + ": заявка исчезла из списка");
      if (step === "Печать или сохранение в PDF") {
        check(await page.evaluate(() => window.printTab?.closed && !window.printCalled), "окно закрыто без печати после отзыва");
      }
    }
    await noOverflow("отзыв заявки из другой вкладки");
    await noYo("отзыв заявки из другой вкладки");
  },

  async publicAuditPdf({ page, check }) {
    // Реальные форма и скрипт сайта в отдельной вкладке. Сервер, номер и файлы тестовые.
    const { SITE } = await import("../../site/config.mjs");
    const { homePage } = await import("../../site/lib/home.mjs");
    const saved = { auditApi: SITE.auditApi, auditConsentVersion: SITE.auditConsentVersion };
    let body;
    try {
      Object.assign(SITE, { auditApi: "https://audit.test", auditConsentVersion: "2026-12-10" });
      body = String(homePage([]).body);
    } finally {
      Object.assign(SITE, saved);
    }
    const form = body.match(/<form class="audit"[\s\S]+?<\/form>/)?.[0];
    const dialog = body.match(/<dialog class="lead-dlg"[\s\S]+?<\/dialog>/)?.[0];
    if (!form || !dialog) throw new Error("На странице нет формы аудита или заявки");
    await page.route("https://audit.test/**", route => route.fulfill({
      contentType: "text/html; charset=utf-8",
      body: '<!doctype html><meta name="viewport" content="width=device-width"><link rel="icon" href="data:,">' + form + dialog,
    }));
    await page.goto("https://audit.test/");
    await page.evaluate(() => {
      const key = "x".repeat(43), path = "/public/audit/" + key;
      const preview = { checks: [{ title: "Открытые сведения", status: "ok" }], totals: {} };
      const full = { checks: [...preview.checks, { title: "Закрытые сведения", status: "problem" }], totals: {} };
      window.auditTest = { allowed: false, gone: false, scopes: [] };
      window.fetch = async (input, options) => {
        const url = new URL(input);
        const state = window.auditTest;
        if (state.gone) return Response.json({ error: "not_found" }, { status: 404 });
        if (url.pathname === path + "/lead") {
          const { consent, contact } = JSON.parse(options.body);
          state.allowed = consent.version === "2026-12-10" && contact.kind === "phone";
        }
        if (url.pathname === path + "/pdf") {
          const scope = url.searchParams.get("scope");
          state.scopes.push(scope);
          if (!state.allowed && scope === "full") return Response.json({ error: "report_locked" }, { status: 409 });
          return new Response("%PDF-" + scope, { headers: { "content-type": "application/pdf" } });
        }
        return Response.json({ key, domain: "example.com", status: "done", pdf_url: path + "/pdf", preview,
          lead: { open: true, consent_version: "2026-12-10" }, locked: !state.allowed, full: state.allowed ? full : null });
      };
    });
    const { fileURLToPath } = await import("node:url");
    await page.addScriptTag({ path: fileURLToPath(new URL("../../site/assets/site.js", import.meta.url)) });
    const pdf = page.locator("[data-act=pdf]");
    const download = async scope => {
      const [file] = await Promise.all([page.waitForEvent("download", { timeout: 8000 }), pdf.click()]);
      check(file.suggestedFilename().endsWith("-" + scope + ".pdf") && !(await file.failure()), "скачан вариант " + scope);
      await file.delete();
    };
    await page.locator("[data-f=url]").fill("example.com");
    await page.locator("form.audit button[type=submit]").click();
    await download("preview");
    await page.locator("[data-act=get-full]").click();
    await page.locator("[data-f=contact]").fill("+79990000001");
    await page.locator("[data-f=consent]").check();
    await page.locator("[data-act=send]").click();
    await page.getByRole("button", { name: "Скачать полный PDF" }).waitFor();
    await download("full");
    await page.evaluate(() => { window.auditTest.allowed = false; });
    await pdf.click();
    await page.getByRole("button", { name: "Скачать предварительный PDF" }).waitFor();
    check(await page.getByText("Закрытые сведения").count() === 0, "после отзыва полный отчет скрыт");
    check(await page.evaluate(() => window.auditTest.scopes.join() === "preview,full,full"), "вариант PDF не подменен при отказе");
    await page.evaluate(() => { window.auditTest.gone = true; });
    await pdf.click();
    await pdf.waitFor({ state: "detached" });
    check(await page.evaluate(() => localStorage.getItem("echo-audit") === null), "ключ удаленного отчета очищен");
  },
};
