// Отдельный визуальный прогон на локальном демо-API. Снимки сравнивает проверяющий с Cabinet-v10.html.
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const { chromium } = createRequire(import.meta.url)("playwright");
const origin = new URL(process.env.BASE ?? "http://127.0.0.1:5174").origin;
assert.match(origin, /^http:\/\/(localhost|127\.0\.0\.1):\d+$/, "Только локальный стенд");
const out = resolve(process.env.V10_SHOTS ?? "e2e/shots/v10");
mkdirSync(out, { recursive: true });
const browser = await chromium.launch(process.env.E2E_CHANNEL ? { channel: process.env.E2E_CHANNEL } : {});
const errors = [];

async function journey(width, height, scenario) {
  const mobile = width < 600;
  const admin = scenario === "admin";
  const page = await browser.newPage({ viewport: { width, height }, isMobile: mobile, hasTouch: mobile, locale: "ru-RU" });
  const label = width + "-" + scenario;
  page.setDefaultTimeout(20000);
  page.on("pageerror", e => errors.push(label + " " + e.message));
  page.on("console", msg => { if (msg.type() === "error") errors.push(label + " " + msg.text()); });
  await page.route("**/*", route => {
    const u = new URL(route.request().url());
    if (u.origin === origin && !u.pathname.startsWith("/api/")) return route.continue();
    if (scenario === "reference" && u.protocol === "file:") return route.continue();
    errors.push(label + " недопустимый запрос " + u.pathname);
    return route.abort();
  });
  const snap = async name => {
    // Снимок после загрузки содержимого: один заголовок и каркас блока не означают готовность.
    await page.locator('.content [aria-busy="true"]:visible, .content .skel:visible').first().waitFor({ state: "hidden" });
    await page.evaluate(() => document.fonts.ready);
    const [sw, iw] = await page.evaluate(() => [document.documentElement.scrollWidth, innerWidth]);
    assert.ok(sw <= iw + 1 && iw === width, label + " " + name + " ширина " + sw + "/" + iw);
    await page.screenshot({ path: resolve(out, label + "-" + name + ".png"), fullPage: true, animations: "disabled" });
  };
  const heading = text => page.getByRole("heading", { name: text, level: 1, exact: true }).waitFor();
  try {
    if (scenario === "reference") {
      await page.goto(pathToFileURL(resolve(process.env.V10_REFERENCE)).href);
      const first = await page.locator(".metrics .metric").first().boundingBox();
      const third = await page.locator(".metrics .metric").nth(2).boundingBox();
      assert.ok(first && third && (mobile ? third.y > first.y : third.y === first.y), "Сетка финансовой сводки");
      await snap("business");
      await page.getByText("Демо клиента", { exact: true }).first().click();
      await snap("site");
      return;
    }
    await page.goto(origin + "/?mock=" + scenario + "&mock_login=1" + (admin ? "&mock_business_chart=1" : ""));
    await page.getByText(/Демо-режим: данные вымышленные/i).first().waitFor({ state: "attached" });
    const nav = page.locator(".v10-nav");
    const side = page.locator(".v10-sidebar");
    const header = page.locator(".v10-header");
    if (admin) {
      await heading("Клиенты");
      assert.equal(new URL(page.url()).pathname, "/admin/clients");
      await page.getByRole("region", { name: "Список клиентов" }).getByRole("article").first().waitFor();
      await snap("clients");
      if (mobile) await page.getByRole("button", { name: "Открыть меню" }).click();
      const menu = mobile ? page.getByRole("dialog") : side;
      await menu.locator("details.v10-nav-fold").evaluate((d) => { d.open = true; });
      await menu.getByRole("link", { name: "Финансы" }).click();
      await page.getByRole("link", { name: "Еще", exact: true }).click();
      await page.getByRole("link", { name: "Сводка бизнеса", exact: true }).click();
      await heading("Финансы");
      await page.locator(".business-sales").waitFor();
      await page.locator(".business-chart").waitFor();
      assert.equal(await page.locator(".business-chart-point").count(), 7);
      assert.equal(await page.locator(".business-sales a[href='/admin/leads']").count(), 1);
      await page.locator(".business-metric").first().waitFor();
      assert.equal(await page.locator(".business-metric").count(), 4);
      assert.equal(await nav.count(), 0);
      assert.equal(await side.isVisible(), !mobile);
      const first = await page.locator(".business-metric").first().boundingBox();
      const third = await page.locator(".business-metric").nth(2).boundingBox();
      assert.ok(first && third && (mobile ? third.y > first.y : third.y === first.y), "Сетка финансовой сводки");
      await snap("business");
      if (mobile) {
        await page.getByRole("button", { name: "Открыть меню" }).click();
        await page.getByRole("dialog").getByText("Клиенты", { exact: true }).waitFor();
        await snap("menu");
        const dialog = page.getByRole("dialog");
        for (const key of ["Tab", "Shift+Tab"]) {
          for (let i = 0; i < 32; i++) {
            await page.keyboard.press(key);
            assert.ok(await dialog.evaluate(el => el.contains(document.activeElement)), "Фокус остался в меню");
          }
        }
        // Щелчок по пустому отступу снимает фокус с кнопки, Escape все равно должен работать.
        await dialog.click({ position: { x: 5, y: 5 } });
        assert.ok(await dialog.isVisible());
        await page.keyboard.press("Escape");
        await dialog.waitFor({ state: "hidden" });
        assert.ok(await page.getByRole("button", { name: "Открыть меню" }).evaluate(el => el === document.activeElement));
      }
      // На широком экране список сайтов открывает боковая панель, на узком кнопка в шапке.
      const settings = mobile ? header.locator(".v10-sites-button") : side.getByRole("link", { name: "Клиенты" });
      await settings.click();
      await page.getByRole("region", { name: "Список клиентов" }).getByRole("article", { name: "Сайт ventprom.example" }).getByRole("button", { name: "Кабинет ventprom.example" }).click();
      await heading("ventprom.example");
      assert.equal(new URL(page.url()).pathname, "/overview");
      await page.locator(".v10-chart svg").first().waitFor();
      await snap("site");

      const leave = page.getByRole("link", { name: "В управление" }); // из кабинета сайта
      assert.equal(await side.count(), 0, "В кабинете сайта бокового меню нет");
      // Корневой адрес администратора ведет в управление. Проверяем именно обзор выбранного домена.
      const siteOverview = async domain => {
        await heading(domain);
        assert.equal(new URL(page.url()).pathname, "/overview");
        assert.equal(await nav.getByRole("link", { name: "Обзор" }).getAttribute("aria-current"), "page");
      };
      // Новый сайт у сотрудника начинается с запроса доступов у клиента (Issue #1316).
      const siteAccess = async domain => {
        await page.getByRole("button", { name: new RegExp(`Сайт: ${domain}`) }).waitFor();
        await page.waitForURL(url => url.pathname + url.hash === "/connect#access-invite");
      };
      const sites = page.getByRole("region", { name: "Список клиентов" });
      await leave.click();
      await sites.getByRole("button", { name: "Добавить сайт" }).click();
      await sites.getByLabel("Адрес сайта").fill("second.example");
      await sites.getByRole("button", { name: "Создать сайт" }).click();
      await siteAccess("second.example");
      await snap("settings-create");
      await leave.click();
      await sites.getByRole("article", { name: "Сайт ventprom.example" }).getByRole("button", { name: "Кабинет ventprom.example" }).click();
      await siteOverview("ventprom.example");
      await snap("settings-switch");
      if (!mobile) { // на узком экране выбор сайта стоит над кабинетом сайта, в управлении его нет
        await leave.click();
        await sites.waitFor();
      }
      await page.getByRole("button", { name: /Сменить сайт/ }).click();
      await page.getByRole("menuitemradio", { name: /second\.example/ }).click();
      await siteOverview("second.example");
      await page.goto(origin + "/connect?step=done&guided=1");
      await page.getByRole("link", { name: "На обзор", exact: true }).click();
      await siteOverview("second.example");
      await nav.getByRole("link", { name: "Аналитика" }).click();
      await page.waitForURL("**/analytics");
      await page.getByRole("button", { name: /Сменить сайт/ }).click();
      await page.getByRole("menuitem", { name: "Добавить сайт" }).click();
      await page.getByLabel(/Адрес сайта/).fill("third.example");
      await page.getByRole("button", { name: "Создать сайт", exact: true }).click();
      await siteAccess("third.example");
      await snap("switcher-create");
      await leave.click();
      await heading("Клиенты");
    } else {
      await heading("ventprom.example");
      assert.equal(await page.locator(".v10-sidebar, a[href^='/admin']").count(), 0);
      assert.equal(await page.locator(".v10-burger").isVisible(), false);
      assert.deepEqual(await nav.locator("a").allTextContents(), ["Обзор", "Аналитика", "Статьи", "Нейросети", "Подключения", "Настройки"]);
      const chart = page.locator(".v10-chart");
      await chart.locator("svg").first().waitFor();
      await page.locator(".v10-metrics .kpi[aria-pressed=true]").waitFor();
      await page.locator(".v10-traffic [data-channel=search]").waitFor();
      const graph = await chart.boundingBox();
      const sources = await page.locator(".v10-traffic").boundingBox();
      assert.ok(graph && sources && (mobile ? sources.y >= graph.y + graph.height - 1 : sources.x >= graph.x + graph.width - 1), "Положение источников");
      assert.equal(await page.locator(".v10-metrics .kpi").count(), 4);
      const bar = await nav.boundingBox();
      const title = await page.locator(".v10-home-head").boundingBox();
      assert.ok(bar && title && bar.height < 80 && bar.y < title.y, "Горизонтальное меню над обзором");
      await snap("site");
      const period = page.locator(".v10-home-head");
      await period.locator("p").filter({ hasText: /[0-9]{2}\.[0-9]{2}/ }).waitFor();
      const dates = await period.locator("p").innerText();
      await period.getByText("90 дней", { exact: true }).click();
      await period.locator("p").filter({ hasText: /[0-9]{2}\.[0-9]{2}/, hasNotText: dates }).waitFor();
      assert.notEqual(await period.locator("p").innerText(), dates);
      const other = page.locator(".v10-metrics button.kpi[aria-pressed=false]").first();
      const before = await chart.locator("h2").innerText();
      await other.click();
      await chart.locator("h2").filter({ hasNotText: before }).waitFor();
      await chart.locator("svg").first().waitFor();
      await chart.getByRole("checkbox", { name: "Предыдущий период" }).check();
      await snap("period");
      await period.getByText("7 дней", { exact: true }).click();
      await period.locator("button[aria-pressed=true]").filter({ hasText: "7 дней" }).waitFor();
      await period.getByText("Свои даты", { exact: true }).click();
      const form = period.getByRole("form");
      const fields = form.locator("input[type=date]");
      await fields.first().fill("2026-12-10");
      await fields.last().fill("2026-12-02");
      await form.getByText("Показать").click();
      await form.getByRole("alert").waitFor();
      await fields.last().fill("2026-12-15");
      await form.getByText("Показать").click();
      await form.waitFor({ state: "hidden" });
      await period.locator("p").filter({ hasText: /10\.12.*15\.12/ }).waitFor();
      await snap("range");
      await nav.getByRole("link", { name: "Статьи" }).click();
      const article = page.locator("#articles-panel .arow .wrow-link").first();
      await article.waitFor();
      await snap("articles");
      const articleTitle = await article.locator(".arow-title").innerText();
      await article.click();
      await heading(articleTitle);
      await snap("article");
      await nav.getByRole("link", { name: "Обзор" }).click();
      await heading("ventprom.example");
      const project = page.getByRole("button", { name: /Сменить сайт/ });
      await project.click();
      await page.getByRole("menuitem", { name: "Добавить сайт" }).click();
      await page.getByLabel(/Адрес сайта/).fill("second.example");
      await page.getByRole("button", { name: "Создать сайт", exact: true }).click();
      await heading("second.example");
      await page.locator('[data-launch][data-pending="false"]').first().waitFor({ state: "attached" });
      assert.match(await project.innerText(), /second\.example/);
      await snap("second");
      assert.equal(await page.locator(".v10-home-head").getByText("ventprom.example").count(), 0);
      await project.click();
      await page.getByRole("menuitemradio", { name: /ventprom\.example/ }).click();
      await heading("ventprom.example");
      await page.goto(origin + "/admin/overview");
      await heading("ventprom.example");
      assert.equal(await page.locator(".business-overview, .v10-admin-nav").count(), 0);
    }
    console.log(label + " OK");
  } catch (error) {
    await page.screenshot({ path: resolve(out, label + "-failure.png") });
    errors.push(label + " " + error.message);
  } finally { await page.close(); }
}

try {
  for (const [width, height] of [[1440, 960], [390, 844]]) {
    if (process.env.DEVICE && process.env.DEVICE !== (width === 390 ? "iphone13" : "desktop")) continue;
    if (process.env.V10_REFERENCE) await journey(width, height, "reference");
    for (const role of ["admin", "connected"]) await journey(width, height, role);
  }
  assert.deepEqual(errors, []);
} finally { await browser.close(); }
