// Проверки «Мои сайты» на вымышленных данных локального демо-API.
import assert from "node:assert/strict";

const sites = page => page.getByRole("region", { name: "Мои сайты" });
const card = (page, name) => sites(page).getByRole("article", { name: `Сайт ${name}` });
const heading = (page, name) => page.getByRole("heading", { name, exact: true });

async function teamJourney(h, account) {
  const { page, start, check, go, noOverflow, noYo, shot } = h;
  await start(account + "&mock_team=1", "/sites");
  const team = card(page, "team.example");
  await team.waitFor();
  await sites(page).getByRole("heading", { name: "Наши сайты" }).waitFor();
  check(await team.getByText(/team\.example/).isVisible(), "домен общего сайта виден");
  check(await sites(page).getByText(/Своих сайтов:/).isVisible(), "предел собственных сайтов виден");
  await noOverflow("список сайтов команды");
  await noYo("список сайтов команды");
  await shot("01-team-sites");
  await team.getByRole("button", { name: "Открыть обзор" }).click();
  await heading(page, "Обзор сайта команды").waitFor();
  check(new URL(page.url()).searchParams.get("team") === "team-demo", "отдельный обзор общего сайта");
  check(!(await page.getByRole("button", { name: /Опубликовать|Удалить сайт|Подключить сервис/ }).count()), "нет действий управления общим сайтом");
  await noOverflow("обзор команды");
  await shot("02-team-overview");
  // Перезагрузка сохраняет выбранный обзор и повторно проверяет доступ.
  await page.reload();
  await heading(page, "Обзор сайта команды").waitFor();
  await page.getByRole("button", { name: "Статьи", exact: true }).click();
  for (const [title, status] of [["Первая публикация", "Опубликована"], ["Новый черновик", "Черновик"]]) {
    const article = page.getByRole("button", { name: new RegExp(title) });
    await article.waitFor();
    await article.click();
    await heading(page, title).waitFor();
    await page.getByText("Текст материала для команды", { exact: true }).waitFor();
    check(await page.getByText(status, { exact: true }).isVisible(), `статус материала «${title}»`);
    check(await page.getByRole("button", { name: /Редактировать|Опубликовать|Удалить/ }).count() === 0, "материал доступен только для просмотра");
    await noOverflow(`материал «${title}»`);
    await shot(title === "Первая публикация" ? "03-published" : "04-draft");
    await page.getByRole("button", { name: "К статьям" }).click();
  }
  await page.getByRole("link", { name: "Все мои сайты" }).click();
  await team.waitFor();
  await wideHeader(h, go);
}

// Меню прокручивается само, поэтому noOverflow не видит обрезанный пункт: меряем правый край последнего.
async function wideHeader({ page, check, shot }, go) {
  const size = page.viewportSize();
  if (size.width <= 1050) return;
  await go("/overview");
  await heading(page, "ventprom.example").waitFor();
  const choose = page.getByRole("button", { name: /Сменить сайт/ });
  check(await choose.count() === 1 && await page.locator(".v10-sidebar .proj-btn").count() === 1, "выбор сайта только под логотипом");
  for (const width of [1280, 1360, 1440]) {
    await page.setViewportSize({ width, height: size.height });
    const last = page.locator(".v10-header .v10-nav").getByRole("link", { name: "Настройки" });
    const [right, edge] = [await last.boundingBox(), await page.locator(".v10-header .v10-nav").boundingBox()];
    check(right.x + right.width <= edge.x + edge.width + 1, `пункт «Настройки» виден на ${width}`);
    check((await page.locator(".v10-header").boundingBox()).height < 80, `шапка в одну строку на ${width}`);
  }
  await page.setViewportSize({ width: 1280, height: size.height });
  await choose.click();
  await page.getByRole("menuitemradio", { name: /team\.example/ }).waitFor();
  const [pop, side] = [await page.locator(".proj-pop").boundingBox(), await page.locator(".v10-sidebar").boundingBox()];
  check(pop.x >= side.x && pop.x + pop.width <= side.x + side.width, "список сайтов помещается в боковой панели");
  await shot("05-sidebar-1280");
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
    check(await sites(page).getByRole("article").count() === 8, "видны все сайты сотрудника");
    await noOverflow("много сайтов");
    await noYo("много сайтов");
    check((await card(page, "kofe.example").textContent()).includes("осталось 6 дн."), "конец тарифа виден заранее");
    await shot("01-desk");
    await card(page, "stroy.example").getByRole("button", { name: "Отчет stroy.example" }).click();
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
    await card(page, "stroy.example").getByRole("button", { name: /^Подключения stroy\.example: Работает \d из 5 сервисов$/ }).click();
    const links = page.getByRole("region", { name: "Подключения stroy.example" });
    await links.getByText("счетчик 10000001").waitFor();
    await noOverflow("подключения в списке");
    await noYo("подключения в списке");
    await shot("05-connections");
    await links.getByRole("button", { name: "Закрыть" }).click();
    await sites(page).getByRole("button", { name: /^Нужно действие/ }).click();
    check(await sites(page).getByRole("article").count() === 4, "отбор по действию");
    await sites(page).getByRole("searchbox", { name: "Найти сайт" }).fill("dental");
    check(await sites(page).getByRole("article").count() === 1, "поиск сайта");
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
    await page.getByLabel("Адрес сайта", { exact: true }).fill("https://novyj.example/price");
    await page.getByRole("button", { name: "Создать сайт" }).click();
    await at("/connect#access-invite");
    await page.getByRole("button", { name: /Сайт: novyj\.example/ }).waitFor();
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
    // «Продлить» в строке открывает то же окно сразу с продлением
    const kofe = card(page, "kofe.example");
    await kofe.getByRole("button", { name: "Продлить" }).click();
    const extend = kofe.getByRole("region", { name: "Тариф: kofe.example" });
    await extend.getByLabel("На месяцев").waitFor();
    await extend.getByRole("button", { name: "Продлить" }).click();
    await extend.getByText("Срок продлен.").waitFor();
    await extend.getByRole("button", { name: "Закрыть" }).click();
    await row.getByRole("button", { name: /^Тариф dental/ }).click();
    await row.getByRole("link", { name: "Карточка клиента" }).click();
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
};
