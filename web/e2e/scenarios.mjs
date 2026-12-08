// Сценарии e2e. Демо-сценарий сервера выбирается параметром ?mock=...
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
    await page.getByRole("checkbox").check();
    await page.getByRole("button", { name: "Войти через Яндекс ID" }).click();
    await page.getByRole("heading", { name: /Здравствуйте, Иван/ }).waitFor();
    await noOverflow("обзор");
    await noYo("обзор");
    check(await page.getByText("Вы вошли как ivan.petrov").isVisible(), "шаг входа готов");
    check((await page.getByText("Нет данных").count()) >= 1, "бриф: нет данных, а не пусто");
    await shot("2-home-fresh");
    await go("/settings");
    await page.getByRole("heading", { name: "Настройки" }).waitFor();
    await noYo("настройки");
    await shot("3-settings");
    await go("/login?auth_error=access_denied");
    check(await page.getByText(/не дали доступ/).isVisible() || page.url().endsWith("/"), "ошибка входа или переход, если сессия уже есть");
  },
  async logout({ page, check, go }) {
    await go("/?mock=connected&mock_login=1");
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    const isMobile = await page.locator(".burger").isVisible();
    if (isMobile) {
      await page.getByRole("button", { name: "Открыть меню" }).click();
      await page.getByRole("dialog").getByRole("button", { name: "Выйти" }).click();
    } else {
      await page.locator(".side").getByRole("button", { name: "Выйти" }).click();
    }
    await page.getByRole("heading", { name: "Вход в кабинет" }).waitFor();
    check(page.url().endsWith("/login"), "после выхода экран входа");
  },
};
