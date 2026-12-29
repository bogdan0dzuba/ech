// Проверки «Мои сайты» на вымышленных данных локального демо-API.
import assert from "node:assert/strict";

const sites = page => page.getByRole("region", { name: "Мои сайты" });
// Сотрудник видит те же строки в разделе «Клиенты».
const clients = page => page.getByRole("region", { name: "Список клиентов" });
const card = (page, name) => page.getByRole("article", { name: `Сайт ${name}` });
const heading = (page, name) => page.getByRole("heading", { name, exact: true });

// Администратор открывает общий сайт команды и сайт коллеги: тот же кабинет, что у клиента, только на чтение.
async function teamJourney(h, account) {
  const { page, start, check, go, noOverflow, noYo, shot } = h;
  await start(account + "&mock_team=1&mock_led=1", "/sites");
  const team = card(page, "team.example");
  await team.waitFor();
  check(await team.getByText("Наш сайт", { exact: true }).isVisible(), "общий сайт команды помечен");
  await noOverflow("список сайтов команды");
  await noYo("список сайтов команды");
  await shot("01-team-sites");
  for (const [host, note] of [["team.example", /Изменения вносит только тот/], ["colleague.example", /Сайт ведет Анна/]]) {
    await card(page, host).getByRole("button", { name: `Кабинет ${host}` }).click();
    await heading(page, host).waitFor();
    check(new URL(page.url()).pathname === "/overview", `обычный обзор ${host}`);
    await page.getByText(note).waitFor();
    check(await page.locator(".v10-managed").count() === 0, `в кабинете ${host} нет меню управления`);
    await noOverflow(`кабинет ${host}`);
    await noYo(`кабинет ${host}`);
    await shot(`02-cabinet-${host}`);
    // перезагрузка оставляет тот же кабинет
    await page.reload();
    await heading(page, host).waitFor();
    for (const name of ["Аналитика", "Статьи", "Подключения", "Настройки"]) {
      await page.getByRole("navigation", { name: "Разделы кабинета" }).getByRole("link", { name, exact: true }).click();
      await page.getByText(note).waitFor();
      await noOverflow(`${name} ${host}`);
    }
    await page.getByRole("link", { name: "В управление" }).click();
    await team.waitFor();
  }
  await wideHeader(h, go);
}

// Меню прокручивается само, поэтому noOverflow не видит обрезанный пункт: меряем правый край последнего.
async function wideHeader({ page, check, shot }, go) {
  const size = page.viewportSize();
  if (size.width <= 1050) return;
  await card(page, "ventprom.example").getByRole("button", { name: "Кабинет ventprom.example" }).click();
  await heading(page, "ventprom.example").waitFor();
  check(await page.locator(".v10-managed").count() === 0, "в своем кабинете меню управления нет");
  for (const width of [1100, 1280, 1440]) {
    await page.setViewportSize({ width, height: size.height });
    const last = page.locator(".v10-header .v10-nav").getByRole("link", { name: "Настройки" });
    const [right, edge] = [await last.boundingBox(), await page.locator(".v10-header .v10-nav").boundingBox()];
    check(right.x + right.width <= edge.x + edge.width + 1, `пункт «Настройки» виден на ${width}`);
    check((await page.locator(".v10-header").boundingBox()).height < 80, `шапка в одну строку на ${width}`);
    check(await page.getByRole("link", { name: "В управление" }).isVisible(), `выход в управление виден на ${width}`);
  }
  await go("/admin/clients");
  const manage = page.getByRole("navigation", { name: "Управление" });
  await manage.waitFor();
  check(await page.getByRole("button", { name: /Сменить сайт/ }).count() === 0, "в управлении сайт открывают из списка, второго выбора нет");
  for (const width of [1100, 1280, 1440]) {
    await page.setViewportSize({ width, height: size.height });
    check((await page.locator(".v10-header").boundingBox()).height < 80, `шапка управления в одну строку на ${width}`);
  }
  await shot("05-manage-header");
  await page.setViewportSize(size);
}

export const siteScenarios = {
  async teamAdminSites(h) {
    await teamJourney(h, "admin");
  },
  async newAdminSites(h) {
    await teamJourney(h, "staff");
  },
  async adminCodeGate({ page, start, check, noOverflow, noYo, shot }) {
    await start("staff&mock_mfa=verify", "/overview");
    const enter = page.getByRole("button", { name: "Войти в админку" });
    await enter.waitFor();
    const form = await page.locator(".content .card").boundingBox();
    check(form.x >= 12, `форма кода не прижата к краю: ${form.x}`);
    check(await page.getByRole("navigation").count() === 0, "до кода разделов нет");
    await noOverflow("экран кода");
    await noYo("экран кода");
    await page.locator(".v10-header .acct").click();
    await page.getByRole("menuitem", { name: "Выйти", exact: true }).waitFor();
    await page.getByRole("menuitem", { name: "Добавить аккаунт" }).waitFor();
    await noOverflow("меню аккаунта на экране кода");
    await shot("01-gate");
    await page.keyboard.press("Escape");
    await page.getByRole("link", { name: "Нужна помощь" }).click();
    await page.waitForURL("**/help**");
    await enter.waitFor({ state: "hidden" });
    await shot("02-help");
  },
  async clientEmptySites({ page, start, check, noOverflow, noYo, shot }) {
    await start("fresh", "/");
    const connect = page.getByRole("link", { name: "Подключить сайт", exact: true });
    await connect.waitFor();
    await noOverflow("пустой обзор");
    await noYo("пустой обзор");
    await shot("01-empty");
    await connect.click();
    const url = new URL(page.url());
    check(url.pathname === "/connect" && url.searchParams.get("step") === "site", "сразу открыт шаг сайта");
    const address = page.getByLabel("Адрес сайта", { exact: true });
    await address.waitFor();
    await page.waitForFunction(el => document.activeElement === el, await address.elementHandle());
    await noOverflow("ввод адреса");
    await shot("02-address");
    await address.fill("ventprom.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Определили по коду сайта/).waitFor();
    await page.getByRole("button", { name: "Дальше" }).click();
    await heading(page, "Яндекс Метрика").waitFor();
    await page.goto(new URL("/sites", page.url()).href);
    await card(page, "ventprom.example").waitFor();
    check(await sites(page).getByRole("article").count() === 1, "первый адрес сохранен без второго проекта");
    await shot("03-connected");
  },
  async clientOneSite({ page, start, check, noOverflow, shot }) {
    await start("connected", "/sites");
    const list = sites(page);
    await card(page, "ventprom.example").waitFor();
    check(await list.getByRole("article").count() === 1, "один сайт");
    await list.getByRole("button", { name: "Добавить сайт" }).waitFor();
    await card(page, "ventprom.example").getByRole("button", { name: /^Подключения ventprom\.example: / }).click();
    await page.getByRole("region", { name: "Подключения ventprom.example" }).getByText("Яндекс Метрика", { exact: true }).waitFor();
    await noOverflow("один сайт");
    await shot("01-one");
    await list.getByRole("button", { name: "Добавить сайт" }).click();
    const address = page.getByLabel("Адрес сайта", { exact: true });
    await address.waitFor();
    await page.waitForFunction(el => document.activeElement === el, await address.elementHandle());
    await noOverflow("форма добавления");
    await shot("02-add");
  },
  async clientManySites({ page, start, check, noOverflow, shot }) {
    await start("connected&mock_many=1", "/sites");
    await card(page, "ventprom.example").waitFor();
    const second = card(page, "second.example");
    await second.waitFor();
    check(await sites(page).getByRole("article").count() === 2, "два сайта");
    await sites(page).getByRole("button", { name: "Добавить сайт" }).waitFor();
    await second.getByRole("button", { name: /^Подключения second\.example: / }).waitFor();
    await noOverflow("несколько сайтов");
    await shot("01-many");
    await second.getByRole("button", { name: "second.example", exact: true }).click();
    await heading(page, "second.example").waitFor();
    assert.ok(["/", "/overview"].includes(new URL(page.url()).pathname));
    await shot("02-selected");
  },
  // Сотрудник ведет много клиентов (Issue #1316): видит, что мешает, отбирает, ищет и переходит в нужное место сайта.
  async staffManySites({ page, start, check, noOverflow, noYo, shot }) {
    const at = path => page.waitForURL(url => url.pathname + url.hash === path);
    await start("staff&mock_many=agency", "/");
    await at("/admin/clients");
    await card(page, "dental.example").getByText("Нет доступа к Яндексу").waitFor();
    await clients(page).getByRole("button", { name: "Мои 8" }).click();
    await page.waitForFunction(() => document.querySelectorAll("article.cl-row").length === 8);
    await noOverflow("много сайтов");
    await noYo("много сайтов");
    check((await card(page, "kofe.example").textContent()).includes("осталось 6 дн."), "конец тарифа виден заранее");
    await shot("01-desk");
    const more = async (site) => card(page, site).getByRole("button", { name: `Еще ${site}` }).click(); // остальные действия строки (Issue #1671)
    await more("stroy.example");
    await card(page, "stroy.example").getByRole("button", { name: /^(Недельный отчет|Группа Telegram для отчета) stroy\.example$/ }).click();
    const report = page.getByRole("region", { name: "Отчет stroy.example" });
    const [file] = await Promise.all([page.waitForEvent("download"), report.getByRole("button", { name: "Скачать PDF" }).click()]);
    check(/^stroy\.example \d{4}-\d\d-\d\d\.pdf$/.test(file.suggestedFilename()), `имя файла отчета: ${file.suggestedFilename()}`);
    // Группа клиента подключается здесь же (Issue #1600): экран сам видит, что бот вошел.
    await report.getByRole("button", { name: "Подключить группу" }).click();
    const invite = await report.getByRole("link", { name: "Добавить бота в группу" }).getAttribute("href");
    check(/^https:\/\/t\.me\/\w+\?startgroup=[\w-]+$/.test(invite), `ссылка добавляет бота в группу: ${invite}`);
    await noOverflow("ссылка для группы");
    await noYo("ссылка для группы");
    await report.getByText(/^Подключено: Группа/).waitFor();
    await report.getByRole("button", { name: "Отправить в Telegram" }).click();
    await report.getByText("В очереди", { exact: true }).waitFor();
    await noOverflow("отчет в списке");
    await noYo("отчет в списке");
    await shot("04-report");
    await report.getByRole("button", { name: "Закрыть" }).click();
    await card(page, "stroy.example").getByRole("button", { name: "Подключения stroy.example" }).click();
    const links = page.getByRole("region", { name: "Подключения stroy.example" });
    await links.getByText("счетчик 10000001").waitFor();
    await noOverflow("подключения в списке");
    await noYo("подключения в списке");
    await shot("05-connections");
    await links.getByRole("button", { name: "Закрыть" }).click();
    await clients(page).getByRole("searchbox").fill("dental");
    await clients(page).getByText(/^Найдено: 1 из/).waitFor();
    check(await clients(page).getByRole("article").count() === 1, "поиск сайта");
    await card(page, "dental.example").getByRole("button", { name: "Запросить доступы" }).click();
    await at("/connect#access-invite");
    // Меню открыто раньше, чем загрузилась карточка ссылки: закрыться само оно не должно.
    await page.getByRole("button", { name: /Сайт: dental\.example/ }).click();
    await page.locator(".cx-wrap > *").first().getByRole("heading", { name: "Запросить доступы у клиента" }).waitFor();
    await page.getByRole("searchbox", { name: "Найти сайт" }).fill("avto");
    check(await page.getByRole("menuitemradio").count() === 1, "поиск в переключателе");
    await noOverflow("переключатель с поиском");
    await shot("02-switcher", false);
    await page.getByRole("menuitemradio", { name: /avto\.example/ }).click();
    await page.getByRole("button", { name: /Сайт: avto\.example/ }).waitFor();
    check(new URL(page.url()).pathname === "/connect", "смена сайта сохраняет раздел");
    await page.goto(new URL("/sites?add=1", page.url()).href);
    const added = page.getByRole("region", { name: "Новый клиент" });
    await added.getByLabel("Адрес сайта").fill("https://novyj.example/price");
    await added.getByRole("button", { name: "Добавить клиента" }).click();
    await heading(page, "novyj.example").waitFor();
    await page.getByRole("button", { name: /^Запросить доступ/ }).first().click(); // из карточки один шаг до ссылки клиенту
    await at("/connect#access-invite");
    await page.getByRole("button", { name: /Сайт: novyj\.example/ }).waitFor();
  },
  // Сотрудник находит сайт по имени ведущего, возвращается на прежнее место и выбирает свою стартовую страницу (Issue #1671).
  async adminSitePicker({ page, start, check, go, noOverflow, noYo, shot }) {
    const at = () => { const url = new URL(page.url()); return url.pathname + (url.searchParams.get("tab") ?? ""); };
    const choose = () => page.getByRole("button", { name: /Сменить сайт/ });
    await start("admin&mock_many=agency&mock_led=1&mock_team=1", "/admin/clients");
    await clients(page).getByRole("button", { name: /^Стоит|^Что стоит/ }).click();
    await page.waitForURL(url => url.searchParams.get("tab") === "stalls");
    await clients(page).getByRole("button", { name: /^Все/ }).first().waitFor();
    check(await page.getByRole("link", { name: /В кабинет/ }).count() === 0, "в шапке управления нет кнопки с чужим сайтом");
    await page.getByRole("button", { name: /^Кабинет / }).first().click();
    await page.waitForURL(url => url.pathname === "/overview");
    await choose().click();
    for (const name of ["Наш сайт", "Клиенты", "Тестовые сайты"]) await page.getByRole("menu", { name: "Сайты" }).getByRole("group", { name }).waitFor();
    await noOverflow("выбор сайта");
    await noYo("выбор сайта");
    await shot("01-picker", false);
    await page.getByRole("combobox", { name: "Кто ведет" }).selectOption("Анна");
    check(await page.getByRole("menuitemradio").count() === 1, "отбор по сотруднику");
    await page.getByRole("combobox", { name: "Кто ведет" }).selectOption("");
    const search = page.getByRole("searchbox", { name: "Найти сайт" });
    await search.fill("анна colleague");
    await search.press("ArrowDown");
    check(await page.getByRole("menuitemradio", { name: /colleague/ }).evaluate(el => el === document.activeElement), "стрелка ведет к строке");
    await page.keyboard.press("Enter");
    await page.getByRole("button", { name: /Сайт: colleague\.example/ }).waitFor();
    await page.getByRole("navigation", { name: "Разделы кабинета" }).getByRole("link", { name: "Аналитика" }).click();
    await page.waitForURL(url => url.pathname === "/analytics");
    await page.getByRole("link", { name: "В управление" }).click();
    await clients(page).waitFor();
    check(at() === "/admin/clientsstalls", "в управлении прежний отбор");
    await noOverflow("возврат в кабинет");
    await shot("02-back", false);
    await go("/analytics");
    await page.getByRole("button", { name: /Иван Петров/ }).click();
    await page.getByRole("menuitem", { name: "Стартовая страница" }).click();
    const select = page.getByRole("combobox", { name: "При входе открывать" });
    await select.selectOption("Обзор team.example");
    await page.locator('[data-setting="start-page"]').getByRole("button", { name: "Сохранить" }).click();
    await page.getByText("Стартовая страница сохранена").waitFor();
    await noOverflow("стартовая страница");
    await noYo("стартовая страница");
    await shot("03-start", false);
    await go("/");
    await page.getByRole("button", { name: /Сайт: team\.example/ }).waitFor();
    check(at() === "/overview", "вход открывает обзор нашего сайта");
  },
  // Тариф назначают под строкой сайта, не уходя со списка; тот же тариф виден в карточке, цена меняется в списке тарифов.
  async adminPlanAssign({ page, start, check, noOverflow, noYo, shot }) {
    await start("admin&mock_many=agency", "/admin/clients");
    const row = card(page, "dental.example"), panel = row.getByRole("region", { name: "Тариф: dental.example" });
    await row.getByRole("button", { name: "Тариф dental.example: не назначен" }).click();
    const go = panel.getByRole("button", { name: "Назначить", exact: true });
    await go.waitFor();
    check(await go.isDisabled(), "пока тариф не выбран, назначить нельзя");
    await panel.getByRole("radio", { name: /^Рост/ }).check();
    await panel.getByText(/^Условия: платный, 10\s000 ₽ в месяц, 3 мес\./).waitFor();
    await panel.getByText("Другие условия: цена, срок, пробный период").click();
    await noOverflow("выбор тарифа");
    // на телефоне окно не шире своей строки: noOverflow такое пропускает
    const [box, line] = [await panel.boundingBox(), await row.boundingBox()];
    check(box.x + box.width <= line.x + line.width + 1, `окно тарифа шире строки: ${box.width} > ${line.width}`);
    await noYo("выбор тарифа");
    await shot("01-choose");
    await go.click();
    await panel.getByText(/^Тариф назначен\./).waitFor();
    await row.getByRole("button", { name: /^Тариф dental\.example: Рост/ }).waitFor();
    check(new URL(page.url()).pathname === "/admin/clients", "назначение не уводит со списка");
    await noOverflow("тариф назначен");
    await shot("02-assigned");
    // оплата тут же: платеж со счета, период по цене тарифа, без перехода в «Финансы» (решение 1727)
    const paid = panel.getByRole("region", { name: "Оплата" });
    await paid.getByRole("button", { name: /^Отметить оплату: ООО «Демо Сад»/ }).click();
    await noOverflow("оплата в окне тарифа");
    await noYo("оплата в окне тарифа");
    await paid.getByRole("button", { name: "Отметить оплату", exact: true }).click();
    await paid.getByText(/^Оплата отмечена:/).waitFor();
    await paid.getByText(/^Оплачено до/).waitFor();
    check(new URL(page.url()).pathname === "/admin/clients", "оплата не уводит со списка");
    await noOverflow("оплата отмечена");
    await shot("02-paid");
    // «Продлить» в строке открывает то же окно сразу с продлением
    const kofe = card(page, "kofe.example");
    await kofe.getByRole("button", { name: "Продлить" }).click();
    const extend = kofe.getByRole("region", { name: "Тариф: kofe.example" });
    await extend.getByLabel("На месяцев").waitFor();
    await extend.getByRole("button", { name: "Продлить" }).click();
    await extend.getByText("Срок продлен.").waitFor();
    await extend.getByRole("button", { name: "Закрыть" }).click();
    await row.getByRole("button", { name: /^Тариф dental/ }).click();
    await row.getByRole("link", { name: "Карточка клиента", exact: true }).click();
    const top = page.getByRole("region", { name: "Тариф клиента" });
    await top.getByText("Рост: 30 статей, 3 месяца").waitFor();
    await noOverflow("карточка с тарифом");
    await shot("03-card");
    await top.getByRole("button", { name: "Изменить тариф" }).click();
    await top.getByText("Сменить тариф", { exact: true }).click();
    await top.getByRole("button", { name: "Заменить" }).click();
    await top.getByRole("button", { name: "Да, заменить" }).waitFor();
    await top.getByRole("button", { name: "Отмена" }).click();
    await noOverflow("смена тарифа в карточке");
    await shot("04-change");
    await top.getByRole("link", { name: "Список тарифов и цены" }).click();
    await heading(page, "Новый тариф").waitFor();
    await page.getByRole("button", { name: "Цена не задана, добавьте" }).click();
    await page.getByLabel("Цена за месяц у тарифа, ₽").fill("12300");
    await page.getByRole("button", { name: "Сохранить" }).click();
    await page.getByText(/^12\s300 ₽$/).waitFor();
    await noOverflow("список тарифов");
    await noYo("список тарифов");
    await shot("05-tariffs");
  },
  // Раздел «Клиенты» целиком: каждая кнопка, ссылка и фильтр списка нажаты и ведут туда, куда обещают.
  async adminClientsEveryButton({ page, start, check, go, noOverflow, noYo, shot }) {
    const at = (path) => page.waitForURL(now => {
      const url = new URL(now);
      url.searchParams.delete("mock_led"); // настройка демо, не адрес раздела
      return url.pathname + url.search + url.hash === path;
    });
    const list = clients(page), rows = list.getByRole("article");
    const count = (n) => page.waitForFunction(x => document.querySelectorAll("article.cl-row").length === x, n);
    const home = async (tail = "") => { await go("/admin/clients?mock_led=1" + tail); await rows.first().waitFor(); };
    await start("admin&mock_many=agency&mock_led=1", "/");
    await at("/admin/clients");
    await count(14);
    check(await page.getByRole("heading", { level: 1 }).textContent() === "Клиенты", "раздел называется «Клиенты»");
    check(await list.getByRole("button", { name: "Все 14" }).getAttribute("aria-pressed") === "true", "первым открыт список всех клиентов");
    check(await page.getByText(/Мои сайты|Все клиенты/).count() === 0, "прежних вкладок нет");
    check((await rows.last().getAttribute("aria-label")) === "Сайт test.example", "тестовый сайт последним");
    await noOverflow("клиенты");
    await noYo("клиенты");
    await shot("01-all");
    // отборы
    await list.getByRole("button", { name: "Мои 9" }).click();
    await at("/admin/clients?tab=sites");
    await count(9);
    await list.getByRole("button", { name: "Что стоит 2" }).click();
    await at("/admin/clients?tab=stalls");
    await count(2);
    await page.getByRole("list", { name: "Что стоит: flowers.example" }).getByText("Статьи ждут согласования клиента.").waitFor();
    await noOverflow("что стоит");
    await noYo("что стоит");
    await shot("02-stalls");
    await list.getByRole("button", { name: "Все 14" }).click();
    await at("/admin/clients");
    await count(14);
    // фильтры и сортировка
    await list.getByText("Фильтры", { exact: true }).click();
    await list.getByLabel("Этап аналитики").selectOption({ index: 1 });
    await page.waitForURL(url => url.searchParams.has("stage"));
    await list.getByRole("button", { name: "Сбросить", exact: true }).click();
    await count(14);
    for (const [name, key] of [[/^Нужно внимание/, "problem"], [/^Без почты/, "no_email"], [/^Возможные дубли/, "dup"]]) {
      if (!(await list.getByRole("checkbox", { name }).isVisible())) await list.getByText("Фильтры", { exact: true }).click();
      await list.getByRole("checkbox", { name }).check();
      await page.waitForURL(url => url.searchParams.get(key) === "1");
      await list.getByText(/^Найдено: \d+ из 14$/).waitFor();
      await list.getByRole("button", { name: "Сбросить", exact: true }).click();
      await at("/admin/clients");
    }
    await list.getByRole("combobox", { name: "Сортировка" }).selectOption("activity:desc");
    await rows.getByText(/в кабинете: /).first().waitFor();
    await noOverflow("фильтры открыты");
    await shot("03-filters");
    // столбец сортирует и меняет направление; на телефоне столбцов нет, там список сортировок
    if (await list.getByRole("group", { name: "Сортировка по столбцу" }).isVisible()) {
      await home();
      for (const dir of ["desc", "asc"]) {
        await list.getByRole("button", { name: "Визиты / 7 дн." }).click();
        await page.waitForURL(url => url.searchParams.get("sort") === `visits:${dir}`);
      }
    }
    for (const [name, tab] of [[/^Ждем клиента/, "wait"], [/^Тесты/, "tests"]]) {
      await home();
      await list.getByRole("button", { name }).click();
      await at(`/admin/clients?tab=${tab}`);
      await rows.first().waitFor();
      await noOverflow(`отбор ${tab}`);
    }
    // развернутый список: действия видны у каждой строки, выбор переживает перезагрузку
    await home();
    await list.getByRole("button", { name: "Развернутый" }).click();
    await page.reload();
    await count(14);
    check(await list.getByRole("group", { name: /^Действия / }).count() === 14, "развернутый список: действия у каждой строки");
    await noOverflow("развернутый список");
    await noYo("развернутый список");
    await shot("08-full");
    await list.getByRole("button", { name: "Простой" }).click();
    // строка под именем ведет в карточку, «Клиенты» обратно
    await home();
    await card(page, "ventprom.example").getByRole("link", { name: /^Карточка клиента/ }).first().click();
    await heading(page, "ventprom.example").waitFor();
    await page.getByRole("link", { name: "← Клиенты" }).click();
    await count(14);
    await rows.getByRole("link", { name: "Возможный дубль" }).first().click();
    await page.waitForURL(url => url.hash === "#dups");
    // действия строк: у каждой свое место
    for (const [site, button, path] of [
      ["dental.example", "Запросить доступы", "/connect"], ["windows.example", "Передать клиенту", "/connect"], ["stroy.example", "Согласовать", "/articles"],
      ["mebel.example", "Подключить блог", "/connect"], ["yurist.example", "Снять паузу", "/settings"], ["avto.example", "Кабинет avto.example", "/overview"],
    ]) {
      await home();
      await card(page, site).getByRole("button", { name: button }).click();
      await page.waitForURL(url => url.pathname.startsWith(path));
      await page.getByRole("button", { name: new RegExp(`Сайт: ${site.replace(".", "\\.")}`) }).waitFor();
    }
    await home();
    await card(page, "colleague.example").getByRole("button", { name: "Кабинет colleague.example" }).click();
    await page.waitForURL(url => url.pathname === "/overview");
    await page.getByRole("link", { name: "В управление" }).click();
    await count(14);
    // чего не хватает, видно в строке; метка и архив ставятся из нее же, из архива сайт возвращается
    await card(page, "dental.example").getByText("Сведения о компании ждут проверки").waitFor();
    // просьба клиенту: подсвечена, текст виден, уходит одной кнопкой и больше не подсвечена
    const vent = card(page, "ventprom.example"), hint = vent.getByRole("button", { name: /^Отправить клиенту: / });
    await hint.click();
    const asks = vent.getByRole("region", { name: /^Что отправить клиенту/ });
    await asks.getByText("Откройте «Настройки», затем «Чтение».").waitFor();
    await noOverflow("что отправить клиенту");
    await noYo("что отправить клиенту");
    await shot("09-asks");
    await asks.getByRole("button", { name: "Отправить в группу «Клиент и Echo AI»" }).click();
    await asks.getByText("Отправлено в группу «Клиент и Echo AI».").waitFor();
    await hint.waitFor({ state: "detached" });
    await asks.getByRole("button", { name: "Закрыть" }).click();
    // где появиться: у клиента с замером сайты по делам, без замера причина и с чего начать
    for (const [site, words, name] of [["ventprom.example", "Завести или дополнить карточку", "10-places"], ["dental.example", "Карточка на Яндекс Картах и в 2ГИС.", "11-places-empty"]]) {
      const row = card(page, site);
      if (await row.getByRole("button", { name: `Еще ${site}`, expanded: false }).count()) await row.getByRole("button", { name: `Еще ${site}` }).click();
      await row.getByRole("button", { name: `Где появиться ${site}` }).click();
      const places = row.getByRole("region", { name: `Где появиться ${site}` });
      await places.getByText(words).waitFor();
      await noOverflow(`где появиться ${site}`);
      await noYo(`где появиться ${site}`);
      await shot(name);
      await places.getByRole("button", { name: "Закрыть" }).click();
    }
    const probe = card(page, "test.example");
    await probe.getByRole("button", { name: "Еще test.example" }).click();
    await probe.getByRole("button", { name: "Метка и архив test.example" }).click();
    await probe.getByRole("combobox", { name: "Метка" }).selectOption("training");
    await probe.locator(".site-tags").getByText("Тренировка").waitFor();
    await noOverflow("метка и архив");
    await noYo("метка и архив");
    await shot("06-marks");
    await probe.getByRole("button", { name: "Убрать в архив" }).click();
    await count(13);
    await list.getByRole("button", { name: "Архив 1" }).click();
    await at("/admin/clients?tab=archive");
    await count(1);
    await noOverflow("архив");
    await shot("07-archive");
    if (await probe.getByRole("button", { name: "Еще test.example", expanded: false }).count()) await probe.getByRole("button", { name: "Еще test.example" }).click();
    await probe.getByRole("button", { name: "Метка и архив test.example" }).click();
    await probe.getByRole("button", { name: "Вернуть из архива" }).click();
    await list.getByText("Архив пуст.").waitFor();
    await list.getByRole("button", { name: "Все 14" }).click();
    await count(14);
    // раскрытое под строкой: одно за раз
    const avto = card(page, "avto.example");
    await avto.getByRole("button", { name: "Еще avto.example" }).click();
    for (const [button, region] of [[/^Тариф avto/, "Тариф: avto.example"], ["Недельный отчет avto.example", "Отчет avto.example"], ["Пауза avto.example", "Пауза avto.example"], ["Передать сотруднику avto.example", "Передача avto.example"], [/^Подключения avto/, "Подключения avto.example"]]) {
      await avto.getByRole("button", { name: button }).click();
      await avto.getByRole("region", { name: region }).waitFor();
      check(await avto.locator("section[aria-label], .site-plan").count() >= 1 && await rows.locator("section.site-report, .site-plan").count() === 1, `${region}: под строкой раскрыто одно`);
      await noOverflow(region);
    }
    await avto.getByRole("region", { name: "Подключения avto.example" }).getByRole("button", { name: "Закрыть" }).click();
    // пригласить, добавить сайт, общий сайт команды
    await list.getByRole("button", { name: "Пригласить без сайта" }).click();
    await list.getByRole("button", { name: "Отмена" }).first().waitFor();
    await noOverflow("приглашение");
    await shot("04-invite");
    await list.getByRole("button", { name: "Отмена" }).first().click();
    const add = page.getByRole("region", { name: "Новый клиент" });
    await page.getByRole("button", { name: "Добавить клиента" }).click();
    await add.getByLabel("Адрес сайта").fill("https://www.ventprom.example/");
    await noOverflow("новый клиент");
    await noYo("новый клиент");
    await shot("04-add-client");
    await add.getByRole("button", { name: "Добавить клиента" }).click();
    await add.getByRole("link", { name: "Открыть карточку" }).click();
    await heading(page, "ventprom.example").waitFor();
    // с предоплатой из «Поступлений»: клиент, тариф и оплата одной отправкой
    await home("&add=1&receipt=r2");
    await add.getByLabel("Адрес сайта").fill("novyj-sad.example");
    await add.getByLabel("Тариф", { exact: true }).selectOption({ index: 1 });
    await noOverflow("новый клиент с оплатой");
    await add.getByRole("button", { name: "Добавить клиента" }).click();
    await heading(page, "novyj-sad.example").waitFor();
    // из заявки в «Продажах»: сайт перенесен
    await home("&add=1&sale=l3");
    check(await add.getByLabel("Адрес сайта").inputValue() === "parket.example", "сайт заявки уже в форме");
    await noOverflow("новый клиент из заявки");
    await add.getByRole("button", { name: "Добавить клиента" }).click();
    await heading(page, "parket.example").waitFor();
    await home("&add=1");
    await add.getByRole("button", { name: "Отмена" }).click();
    await at("/admin/clients");
    await list.getByText("Настроить общий сайт команды").click();
    await list.getByRole("combobox", { name: /сайт/i }).first().waitFor();
    await noOverflow("общий сайт команды");
    // заявка на удаление и решения раскрываются по ссылке; сами кнопки решений проверяют свои сценарии
    await page.getByRole("link", { name: /^Заявки на удаление/ }).click();
    await page.waitForFunction(() => document.querySelector("#deletion").open);
    await home("#decisions");
    await page.waitForFunction(() => document.querySelector("#decisions").open);
    await noYo("решения");
    await noOverflow("решения");
    await shot("05-decisions");
  },
};
