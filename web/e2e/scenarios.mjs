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
    await go("/?mock_login=0");
    await go("/login?auth_error=denied");
    await page.getByText(/не дали доступ/).waitFor();
    await shot("4-login-error");
  },
  async expired({ page, check, go, noOverflow, noYo, shot }) {
    // Issue #111: доступ к Яндексу перестал работать, плашка на всех экранах, кнопка ведет к подключению
    await go("/?mock=expired&mock_login=1");
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    check(await page.getByText(/Доступ к Яндексу перестал работать/).isVisible(), "плашка с причиной на обзоре");
    check(await page.getByRole("button", { name: "Подключить заново" }).isVisible(), "кнопка у владельца");
    await noOverflow("плашка");
    await noYo("плашка");
    await shot("5-expired-banner");
    await go("/brief");
    await page.getByRole("heading", { name: /Бриф/ }).first().waitFor();
    check(await page.getByText(/Доступ к Яндексу перестал работать/).isVisible(), "плашка и на других экранах");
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

  async connectFresh({ page, check, go, noOverflow, noYo, shot }) {
    await go("/?mock=fresh&mock_login=1");
    await page.getByRole("link", { name: "Подключение" }).first().isVisible().catch(() => {});
    await go("/connect");
    await page.getByRole("heading", { name: "Ваш сайт" }).waitFor();
    await noOverflow("шаг сайт");
    await noYo("шаг сайт");
    await shot("5-connect-site");
    await page.getByRole("button", { name: "Дальше" }).click();
    check(await page.getByText("Введите адрес сайта").isVisible(), "пустой адрес отклонен");
    await page.locator("#site-url").fill("localhost");
    await page.getByRole("radio", { name: /WordPress/ }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    check(await page.getByText(/внутренний или служебный адрес/).isVisible(), "внутренний адрес отклонен");
    await page.locator("#site-url").fill("ventprom.example");
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("heading", { name: "Яндекс Метрика" }).waitFor();
    await page.getByText("Совпадает с вашим сайтом").waitFor();
    check(await page.getByRole("button", { name: "Дальше" }).isDisabled(), "без выбора счетчика дальше нельзя");
    await noOverflow("шаг метрика");
    await shot("6-connect-metrika");
    await page.getByRole("radio", { name: /Сайт ВентПром/ }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("heading", { name: "Яндекс Вебмастер" }).waitFor();
    await page.getByText("Права не подтверждены").waitFor();
    check(await page.getByRole("radio", { name: /old-ventprom/ }).isDisabled(), "неподтвержденный сайт выбрать нельзя");
    await shot("7-connect-webmaster");
    await page.getByRole("radio", { name: /^ventprom\.example/ }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("heading", { name: "Доступ к сайту для публикации" }).waitFor();
    check(await page.getByText("Пароли сюда не вводятся").isVisible(), "про пароли сказано");
    await page.getByRole("link", { name: /Инструкция для WordPress/ }).click();
    await page.getByRole("heading", { name: /Доступ к сайту на WordPress/ }).waitFor();
    check(await page.getByText(/Проверено по справке: 08\.12\.2026/).isVisible(), "у инструкции видна дата проверки");
    check(await page.getByText(/не на живом интерфейсе/).isVisible(), "пометка про живой интерфейс");
    await noOverflow("инструкция");
    await noYo("инструкция");
    await shot("8-guide");
    await page.goBack();
    await page.getByRole("button", { name: "Понятно, дальше" }).click();
    await page.getByRole("heading", { name: "Подключение сохранено" }).waitFor();
    await shot("9-connect-done");
    await go("/");
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    check((await page.getByText("Готово").count()) >= 4, "на обзоре готовы вход, сайт, Метрика, Вебмастер");
  },

  async connectFailing({ page, check, go }) {
    await go("/?mock=failing&mock_login=1");
    await go("/connect?step=site");
    await page.locator("#site-url").fill("ventprom.example");
    await page.getByRole("radio", { name: "Не знаю" }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByText("Яндекс не ответил. Повторите поиск через минуту.").waitFor();
    check(await page.getByRole("button", { name: "Повторить поиск" }).isVisible(), "есть повтор поиска");
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).click();
    await page.getByText("Права не подтверждены").waitFor();
    check(true, "сбой Метрики не прячет Вебмастер");
    await page.getByRole("radio", { name: /^ventprom\.example/ }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByText(/Для вашего случая готовой инструкции нет/).waitFor();
    check(await page.getByRole("link", { name: "Напишите нам" }).isVisible(), "для «не знаю» инструкции нет, предложено написать нам");
  },

  async connectEmpty({ page, check, go }) {
    await go("/?mock=empty&mock_login=1");
    await go("/connect");
    await page.locator("#site-url").fill("https://ventprom.example");
    await page.getByRole("radio", { name: "Тильда" }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByText(/Счетчиков на этом Яндекс-аккаунте нет/).waitFor();
    await page.getByRole("link", { name: "Как создать и поставить счетчик" }).click();
    await page.getByRole("heading").first().waitFor();
    check(page.url().endsWith("/guides/metrika-create-counter"), "ссылка ведет на инструкцию по созданию счетчика");
    await page.goto(page.url().replace("metrika-create-counter", "net-takoj"));
    await page.getByText("Такой инструкции нет").waitFor();
    check(true, "незнакомая инструкция: понятный экран");
  },

  async brief({ page, check, go, noOverflow, noYo, shot }) {
    await go("/?mock=fresh&mock_login=1");
    await go("/brief");
    await page.getByRole("heading", { name: "Бриф о компании" }).waitFor();
    check(await page.getByText("Только у нас на сервере").first().isVisible(), "контакты помечены как остающиеся на сервере");
    check((await page.getByText("Читает ИИ-автор").count()) >= 8, "облачные поля помечены");
    await noOverflow("бриф");
    await noYo("бриф");
    await shot("10-brief");
    await page.locator("#f-company").fill("Монтаж вентиляции, пишите ivan@firma.ru");
    await page.getByRole("button", { name: "Сохранить раздел" }).first().click();
    check(await page.getByText(/похоже на адрес почты/).isVisible(), "почта в облачном поле блокирует сохранение");
    await page.locator("#f-company").fill("Монтаж и обслуживание вентиляции");
    await page.locator("#f-services").fill("Приточная вентиляция");
    await page.locator("#f-regions").fill("Челябинск");
    await page.getByRole("button", { name: "Сохранить раздел" }).first().click();
    await page.getByText("Сохранено: О компании").waitFor();
    await page.reload();
    await page.getByRole("heading", { name: "Бриф о компании" }).waitFor();
    check((await page.locator("#f-company").inputValue()) === "Монтаж и обслуживание вентиляции", "бриф сохранился после перезагрузки");
    check(await page.getByText("Обязательные поля заполнены").isVisible(), "обязательные поля заполнены");
    await go("/");
    await page.getByText("Заполнен").waitFor();
  },

  async revoke({ page, check, go, shot }) {
    await go("/?mock=connected&mock_login=1");
    await go("/settings");
    await page.getByRole("button", { name: "Отозвать доступ" }).click();
    check(await page.getByText("Отозвать доступ у нас?").isVisible(), "просит подтверждение");
    await shot("11-revoke-confirm");
    await page.getByRole("button", { name: "Да, отозвать" }).click();
    await page.getByRole("button", { name: "Подключить Метрику и Вебмастер" }).waitFor();
    check(await page.locator(".badge", { hasText: "Отозвано" }).isVisible(), "статус «Отозвано»");
    await go("/");
    await page.getByText(/Доступ к Яндексу отозван/).first().waitFor();
  },

  async member({ page, check, go, noOverflow, noYo, shot }) {
    await go("/?mock=member&mock_login=1");
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    await go("/connect");
    await page.getByText(/настраивает владелец вашего клиента/).waitFor();
    check((await page.locator("#site-url").count()) === 0, "не владелец не видит форму сайта");
    await noOverflow("подключение для участника");
    await noYo("подключение для участника");
    await shot("15-member-connect");
    await go("/settings");
    await page.getByText(/меняет только владелец клиента/).waitFor();
    check((await page.getByRole("button", { name: "Отозвать доступ" }).count()) === 0, "не владелец не видит «Отозвать доступ»");
    check((await page.getByRole("button", { name: "Подключить Метрику и Вебмастер" }).count()) === 0, "не владелец не видит «Подключить»");
  },

  async connectReturn({ page, check, go }) {
    await go("/?mock=fresh&mock_login=1");
    await go("/?connect_error=scopes_missing");
    await page.getByText(/Яндекс выдал не все права/).waitFor();
    check(!page.url().includes("connect_error"), "код ошибки убран из адреса");
    await go("/?connect_error=strannyj");
    await page.getByText(/код: strannyj/).waitFor();
    await go("/?connected=1");
    await page.getByText(/Яндекс подключен/).waitFor();
  },
};
