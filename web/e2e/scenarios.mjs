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
    await go("/login?auth_error=denied&mock_login=0");
    await page.getByText(/не дали доступ/).waitFor();
    await shot("4-login-error");
  },
  async loginEmail({ page, check, go, noOverflow, noYo, shot }) {
    // Вход по почте: код в демо 123456; Яндекс не привязан, привязка в настройках
    await go("/?mock=fresh&mock_login=0");
    await page.getByRole("heading", { name: "Вход в кабинет" }).waitFor();
    // Пароль включен в демо по умолчанию: вход по коду это вкладка рядом
    await page.getByRole("tab", { name: "Код из письма" }).click();
    await page.getByRole("button", { name: "Получить код" }).waitFor();
    await noOverflow("вход по почте");
    await noYo("вход по почте");
    await shot("1b-login-email");
    await page.getByLabel("Почта").fill("ivan@example.ru");
    await page.getByRole("button", { name: "Получить код" }).click();
    check(await page.getByText("Без согласия войти нельзя.").isVisible(), "без согласия код не запрашивается");
    await page.getByRole("checkbox").check();
    await page.getByRole("button", { name: "Получить код" }).click();
    await page.getByLabel("Код из письма").waitFor();
    await noOverflow("ввод кода");
    await noYo("ввод кода");
    await page.getByLabel("Код из письма").fill("111111");
    await page.getByRole("button", { name: "Войти", exact: true }).click();
    await page.getByText(/Осталось 4 попытки/).waitFor();
    await page.getByLabel("Код из письма").fill("123456");
    await page.getByRole("button", { name: "Войти", exact: true }).click();
    await page.getByRole("heading", { name: /Здравствуйте, Иван/ }).waitFor();
    check(await page.getByText("Вы вошли как ivan@example.ru").isVisible(), "шаг входа: почта");
    check((await page.getByText(/войдите в Яндекс ID на следующем шаге/).count()) >= 1, "строка про Яндекс для почтового пользователя");
    await noYo("обзор по почте");
    await go("/settings");
    await page.getByRole("heading", { name: "Способы входа" }).waitFor();
    await noYo("настройки по почте");
    await shot("3b-settings-email");
    await page.getByRole("button", { name: "Привязать Яндекс ID" }).click();
    await page.getByText(/Яндекс ID привязан к аккаунту/).waitFor();
    check(!page.url().includes("linked="), "параметр linked убран из адреса");
    check((await page.getByRole("button", { name: "Привязать Яндекс ID" }).count()) === 0, "после привязки кнопки нет");
  },
  async loginPassword({ page, check, go, noOverflow, noYo, shot }) {
    // Вход по почте и паролю (демо-пароль demo-password), рядом с кодом; регистрация и смена пароля в настройках
    await go("/?mock=fresh&mock_login=0");
    await page.getByRole("heading", { name: "Вход в кабинет" }).waitFor();
    check((await page.getByRole("tab", { name: "Пароль" }).getAttribute("aria-selected")) === "true", "по умолчанию вкладка «Пароль»");
    await noOverflow("вход по паролю");
    await noYo("вход по паролю");
    await shot("1c-login-password");
    await page.getByLabel("Почта").fill("ivan@example.ru");
    await page.getByLabel("Пароль", { exact: true }).fill("wrong-password");
    await page.getByRole("button", { name: "Войти", exact: true }).click();
    check(await page.getByText("Без согласия войти нельзя.").isVisible(), "без согласия по паролю не входим");
    await page.getByRole("checkbox").check();
    await page.getByRole("button", { name: "Войти", exact: true }).click();
    await page.getByText("Неверная почта или пароль. Если пароль не задавали, войдите по коду из письма.").waitFor();
    check(page.url().endsWith("/login"), "неверный пароль не выкидывает с экрана входа");
    await page.getByLabel("Пароль", { exact: true }).fill("demo-password");
    await page.getByRole("button", { name: "Войти", exact: true }).click();
    await page.getByRole("heading", { name: /Здравствуйте, Иван/ }).waitFor();
    check(await page.getByText("Вы вошли как ivan@example.ru").isVisible(), "шаг входа: почта");
    await go("/settings");
    await page.getByRole("heading", { name: "Способы входа" }).waitFor();
    await page.getByText("Задан", { exact: true }).waitFor();
    await noYo("настройки с паролем");
    await shot("3c-settings-password");
    await page.getByRole("button", { name: "Сменить пароль" }).click();
    await page.getByLabel("Текущий пароль").fill("nope-nope-nope");
    await page.getByLabel("Новый пароль").fill("new-password-1");
    await page.getByRole("button", { name: "Сохранить пароль" }).click();
    await page.getByText(/Текущий пароль неверный/).waitFor();
    await page.getByLabel("Текущий пароль").fill("demo-password");
    await page.getByRole("button", { name: "Сохранить пароль" }).click();
    await page.getByText("Пароль сохранен, другие устройства вышли из кабинета.").waitFor();
    await noOverflow("настройки после смены пароля");
  },
  async registerPassword({ page, check, go, noOverflow, noYo, shot }) {
    // Регистрация с паролем: почта и пароль, затем код 123456
    await go("/?mock=fresh&mock_login=0");
    await page.getByRole("heading", { name: "Вход в кабинет" }).waitFor();
    await page.getByRole("tab", { name: "Регистрация" }).click();
    await page.getByRole("checkbox").check();
    await page.getByLabel("Почта").fill("new@example.ru");
    await page.getByLabel("Пароль", { exact: true }).fill("short");
    await page.getByRole("button", { name: "Получить код" }).click();
    await page.getByText(/Пароль не подходит/).waitFor();
    await page.getByLabel("Пароль", { exact: true }).fill("long-password");
    await page.getByRole("button", { name: "Получить код" }).click();
    await page.getByLabel("Код из письма").waitFor();
    await noOverflow("регистрация, код");
    await noYo("регистрация, код");
    await shot("1d-register-code");
    await page.getByLabel("Код из письма").fill("123456");
    await page.getByRole("button", { name: "Создать аккаунт и войти" }).click();
    await page.getByRole("heading", { name: /Здравствуйте, Иван/ }).waitFor();
    check(await page.getByText("Вы вошли как new@example.ru").isVisible(), "вошли после регистрации");
    await go("/settings");
    await page.getByText("Задан", { exact: true }).waitFor();
    check((await page.getByRole("button", { name: "Сменить пароль" }).count()) === 1, "после регистрации пароль задан");
  },
  async forgotPassword({ page, check, go, noOverflow, noYo }) {
    await go("/?mock=fresh&mock_login=0");
    await page.getByRole("heading", { name: "Вход в кабинет" }).waitFor();
    await page.getByRole("checkbox").check();
    await page.getByRole("button", { name: "Забыли пароль?" }).click();
    await page.getByText(/Пароль сменится после ввода кода из письма/).waitFor();
    await noOverflow("забыли пароль");
    await noYo("забыли пароль");
    await page.getByLabel("Почта").fill("ivan@example.ru");
    await page.getByLabel("Новый пароль").fill("restored-password");
    await page.getByRole("button", { name: "Получить код" }).click();
    await page.getByLabel("Код из письма").fill("123456");
    await page.getByRole("button", { name: "Сменить пароль и войти" }).click();
    await page.getByRole("heading", { name: /Здравствуйте, Иван/ }).waitFor();
    check(true, "после восстановления пароля вошли");
  },
  async passwordOff({ page, check, go }) {
    // Пароль выключен на сервере: вкладок нет, вход по коду как раньше
    await go("/?mock=fresh&mock_login=0&mock_password=0");
    await page.getByRole("heading", { name: "Вход в кабинет" }).waitFor();
    await page.getByRole("button", { name: "Получить код" }).waitFor();
    check((await page.getByRole("tab").count()) === 0, "пароль выключен: вкладок нет");
    check((await page.getByLabel("Пароль", { exact: true }).count()) === 0, "пароль выключен: поля пароля нет");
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
  async logout({ page, check, go, start }) {
    await start("connected");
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

  async connectFresh({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("fresh", "/connect");
    await page.getByRole("heading", { name: "Ваш сайт" }).waitFor();
    check(await page.getByRole("link", { name: "Подключение" }).first().isVisible(), "в меню есть «Подключение»");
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
    check(await page.getByText(/он есть на вашем Яндекс-аккаунте/).isVisible(), "статус: найден и есть на аккаунте");
    check(await page.getByRole("radio", { name: /Сайт ВентПром/ }).isChecked(), "найденный счетчик выбран заранее");
    check(await page.getByRole("button", { name: "Дальше" }).isEnabled(), "выбор делать не нужно, можно дальше");
    await noOverflow("шаг метрика");
    await shot("6-connect-metrika");
    await page.getByRole("radio", { name: /Сайт ВентПром/ }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("heading", { name: "Яндекс Вебмастер" }).waitFor();
    await page.getByText("Права не подтверждены").waitFor();
    check(await page.getByRole("radio", { name: /old-ventprom/ }).isDisabled(), "неподтвержденный сайт выбрать нельзя");
    await shot("7-connect-webmaster");
    check(await page.getByText(/уже добавлен в Вебмастере, права подтверждены/).isVisible(), "статус Вебмастера: подтвержден");
    check(await page.getByRole("radio", { name: /^ventprom\.example/ }).isChecked(), "подтвержденный сайт выбран заранее");
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("heading", { name: "Доступ к сайту для публикации" }).waitFor();
    check(await page.getByText("Пароли сюда не вводятся").isVisible(), "про пароли сказано");
    check(await page.getByText(/Движок вашего сайта:/).isVisible(), "движок виден на шаге доступа");
    await page.getByRole("link", { name: /Инструкция для WordPress/ }).click();
    await page.getByRole("heading", { name: /Доступ к сайту на WordPress/ }).waitFor();
    await page.getByText(/подставлено: ventprom\.example/).waitFor();
    check(true, "в инструкцию подставлен домен клиента");
    check(await page.getByText("https://ventprom.example/wp-json/").isVisible(), "в инструкции адрес проверки с доменом клиента");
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

  async connectFailing({ page, check, go, start }) {
    await start("failing", "/connect?step=site");
    await page.locator("#site-url").fill("unknown.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/По коду сайта движок определить не удалось/).waitFor();
    await page.getByRole("radio", { name: "Не знаю" }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByText("Яндекс не ответил. Повторите поиск через минуту.").waitFor();
    check((await page.getByRole("link", { name: /Как создать и поставить счетчик/ }).count()) === 0, "при сбое Метрики инструкция «создать счетчик» не навязывается");
    check(await page.getByRole("button", { name: "Повторить поиск" }).isVisible(), "есть повтор поиска");
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).click();
    await page.getByText("Права не подтверждены").waitFor();
    check(true, "сбой Метрики не прячет Вебмастер");
    await page.getByRole("radio", { name: /^ventprom\.example/ }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByText(/Для вашего случая готовой инструкции нет/).waitFor();
    check(await page.getByRole("link", { name: "Напишите нам" }).isVisible(), "для «не знаю» инструкции нет, предложено написать нам");
  },

  async connectEmpty({ page, check, go, start }) {
    await start("empty", "/connect");
    await page.locator("#site-url").fill("https://nocounter.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Определили по коду сайта/).waitFor();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByText(/Счетчиков на этом Яндекс-аккаунте нет/).waitFor();
    await page.getByText(/В коде главной страницы счетчик не найден/).waitFor();
    check(await page.getByText(/так мы его не увидим/).isVisible(), "не найден: честная оговорка про тег-менеджер");
    check((await page.getByRole("link", { name: "Как создать и поставить счетчик" }).count()) === 1, "нужная инструкция показана один раз");
    await page.getByRole("link", { name: "Как создать и поставить счетчик" }).click();
    await page.getByRole("heading").first().waitFor();
    check(page.url().endsWith("/guides/metrika-create-counter"), "ссылка ведет на инструкцию по созданию счетчика");
    await page.getByText(/подставлено: nocounter\.example/).waitFor();
    check(true, "в инструкции домен клиента");
    await page.goto(page.url().replace("metrika-create-counter", "net-takoj"));
    await page.getByText("Такой инструкции нет").waitFor();
    check(true, "незнакомая инструкция: понятный экран");
  },

  async connectForeign({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("fresh", "/connect");
    await page.locator("#site-url").fill("foreign.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Определили по коду сайта/).waitFor();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByText(/Нашли на вашем сайте счетчик/).waitFor();
    check(await page.getByText(/но на вашем Яндекс-аккаунте его нет/).isVisible(), "статус: найден, но не на аккаунте");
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
    await page.getByText(/Вашего сайта в Вебмастере на этом аккаунте нет/).waitFor();
    check(await page.getByRole("link", { name: "Как добавить сайт и подтвердить права" }).isVisible(), "Вебмастер: нужная инструкция");
  },

  async connectNoData({ page, check, go, noOverflow, shot, start }) {
    await start("fresh", "/connect");
    await page.locator("#site-url").fill("closed.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Сайт проверить не удалось: Сайт не отвечает или закрыт/).waitFor();
    check((await page.getByRole("radio").count()) === 5, "движок не определен: вопрос про него остается");
    await shot("18-connect-no-data");
    await page.getByRole("radio", { name: "WordPress" }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("heading", { name: "Яндекс Метрика" }).waitFor();
    await page.getByText(/Нет данных, поэтому выберите счетчик из списка/).waitFor();
    check((await page.getByRole("link", { name: /Что делать|Как создать/ }).count()) === 0, "нет данных: инструкция не навязывается");
    check(await page.getByRole("button", { name: "Дальше" }).isDisabled(), "без выбора счетчика дальше нельзя");
    await noOverflow("нет данных");
    await go("/connect?step=site");
    await page.locator("#site-url").fill("ratelimited.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/раз в полминуты/).waitFor();
    check((await page.getByRole("radio").count()) === 5, "проверка недоступна: движок выбирается вручную");
    await page.locator("#site-url").fill("broken.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Проверка сайта сейчас недоступна/).waitFor();
    check(!(await page.locator("body").innerText()).includes("http_500"), "код ошибки сервера клиенту не показан");
  },

  async connectUnverified({ page, check, go, noYo, start }) {
    await start("fresh", "/connect");
    await page.locator("#site-url").fill("old-ventprom.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Сайт проверить не удалось/).waitFor();
    await page.getByRole("radio", { name: "Битрикс" }).check();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByRole("button", { name: "Пропустить, подключу позже" }).click();
    await page.getByText(/права на него не подтверждены/).waitFor();
    await page.getByRole("link", { name: "Как подтвердить права" }).click();
    await page.getByRole("heading", { name: /Вебмастер/ }).first().waitFor();
    await page.getByText("https://old-ventprom.example").first().waitFor();
    await page.getByText(/Для вашего сайта на Битриксе проще всего/).waitFor();
    check(true, "в инструкции адрес сайта клиента и совет только для его движка");
    check((await page.getByText(/Для вашего сайта на Тильде/).count()) === 0, "чужие движки не показаны");
    await noYo("инструкция Вебмастера");
  },

  async connectReopen({ page, check, go, start }) {
    // Проверка сайта не повторяется при каждом заходе в мастер: последний результат берется с сервера.
    await start("fresh", "/connect");
    await page.locator("#site-url").fill("foreign.example");
    await page.getByRole("button", { name: "Проверить сайт" }).click();
    await page.getByText(/Определили по коду сайта/).waitFor();
    await page.getByRole("button", { name: "Дальше" }).click();
    await page.getByText(/Нашли на вашем сайте счетчик/).waitFor();
    await page.reload();
    await page.getByText(/Нашли на вашем сайте счетчик/).waitFor();
    check(await page.getByText(/но на вашем Яндекс-аккаунте его нет/).isVisible(), "после перезагрузки результат проверки на месте");
  },

  async brief({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("fresh", "/brief");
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

  async revoke({ page, check, go, shot, start }) {
    await start("connected", "/settings");
    await page.getByRole("button", { name: "Отозвать доступ" }).click();
    check(await page.getByText("Отозвать доступ у нас?").isVisible(), "просит подтверждение");
    await shot("11-revoke-confirm");
    await page.getByRole("button", { name: "Да, отозвать" }).click();
    await page.getByRole("button", { name: "Подключить Метрику и Вебмастер" }).waitFor();
    check(await page.locator(".badge", { hasText: "Отозвано" }).isVisible(), "статус «Отозвано»");
    await go("/");
    await page.getByText(/Доступ к Яндексу отозван/).first().waitFor();
  },

  async member({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("member");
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

  async connectReturn({ page, check, go, start }) {
    await start("fresh", "/?connect_error=scopes_missing");
    await page.getByText(/Яндекс выдал не все права/).waitFor();
    check(!page.url().includes("connect_error"), "код ошибки убран из адреса");
    await go("/?connect_error=strannyj");
    await page.getByText(/код: strannyj/).waitFor();
    await go("/?connected=1");
    await page.getByText(/Яндекс подключен/).waitFor();
  },

  async adminKeys({ page, check, go, noOverflow, noYo, shot }) {
    // Админка: «Ключи ИИ» видит только админ. Сам ключ после сохранения нигде не показывается.
    const SECRET = "sk-E2E-SECRET-5f3a9c1d";
    await go("/?mock=admin&mock_login=1");
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    const isMobile = await page.locator(".burger").isVisible();
    if (isMobile) await page.getByRole("button", { name: "Открыть меню" }).click();
    const nav = isMobile ? page.getByRole("dialog") : page.locator(".side");
    check(await nav.getByRole("group", { name: "Админка" }).isVisible(), "админ видит блок «Админка»");
    check(await nav.getByRole("group", { name: "Админка" }).getByText("Админ", { exact: true }).isVisible(), "у блока есть значок «Админ»");
    await nav.getByRole("link", { name: "Ключи ИИ" }).click();
    await page.getByRole("heading", { name: "Ключи ИИ" }).waitFor();
    check(page.url().endsWith("/admin/ai-keys"), "пункт меню ведет на /admin/ai-keys");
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
    await page.getByText(/Проверка «Запасной шлюз» не прошла/).waitFor();
    check(await page.getByText(/нет списка моделей/).first().isVisible(), "ошибка проверки показана по-русски");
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
    await page.getByText(/Проверка прошла/).waitFor();
    // удаление с подтверждением в интерфейсе
    await page.getByRole("button", { name: "Удалить «Запасной шлюз»" }).click();
    await page.getByText(/Удалить ключ «Запасной шлюз»\?/).waitFor();
    await page.getByRole("button", { name: "Да, удалить" }).click();
    await page.getByRole("article", { name: "Запасной шлюз" }).waitFor({ state: "detached" });
    check(true, "ключ удален после подтверждения");
  },

  async adminReauth({ page, check, go, noYo, shot }) {
    // Изменения без свежего входа: плашка и кнопка входа через обычный вход кабинета
    await go("/?mock=admin&mock_login=1&mock_reauth=1");
    await go("/admin/ai-keys");
    await page.getByText("Для изменения ключей войдите заново.").first().waitFor();
    check(await page.getByRole("button", { name: "Войти заново" }).isVisible(), "есть кнопка входа");
    await noYo("повторный вход");
    await shot("22-admin-reauth");
    await page.getByRole("button", { name: "Войти заново" }).click();
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    await go("/admin/ai-keys");
    await page.getByText("…a1b2").waitFor();
    check((await page.getByRole("button", { name: "Войти заново" }).count()) === 0, "после входа плашки нет");
  },

  async adminTeam({ page, check, go, noOverflow, noYo, shot }) {
    // «Команда»: только суперадмин. Выдача, приглашение, снятие с подтверждением, режим регистрации, список логинов.
    await go("/?mock=admin&mock_login=1");
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    const isMobile = await page.locator(".burger").isVisible();
    if (isMobile) await page.getByRole("button", { name: "Открыть меню" }).click();
    const nav = isMobile ? page.getByRole("dialog") : page.locator(".side");
    await nav.getByRole("link", { name: "Команда" }).click();
    await page.getByRole("heading", { name: "Команда" }).waitFor();
    check(page.url().endsWith("/admin/team"), "пункт меню ведет на /admin/team");
    await page.getByText("anna.sidorova").waitFor();
    check(await page.getByText("это вы").isVisible(), "у текущего пользователя есть пометка «это вы»");
    check(await page.getByText("Последний вход: не входил").isVisible(), "«не входил» вместо пустой даты");
    check((await page.getByRole("button", { name: "Снять права у «ivan.petrov»" }).count()) === 0, "у себя «Снять права» нет");
    check(await page.getByText("Сейчас режим задан на сервере (ECHO_SIGNUP); выбор здесь его заменит.").isVisible(), "подпись про режим с сервера");
    await noOverflow("админы и регистрация");
    await noYo("админы и регистрация");
    await shot("23-admin-team");
    // права существующему пользователю
    await page.getByLabel("Логин Яндекса или e-mail", { exact: true }).fill("Existing.User@yandex.ru");
    await page.getByRole("button", { name: "Добавить админа" }).click();
    await page.getByText("Права выданы, действуют сразу.").waitFor();
    // приглашение
    await page.getByLabel("Логин Яндекса или e-mail", { exact: true }).fill("new.person");
    await page.getByRole("button", { name: "Добавить админа" }).click();
    await page.getByText(/Приглашение на 7 дней/).waitFor();
    await page.getByRole("list", { name: "Приглашения админов" }).getByText("new.person").waitFor();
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
    await page.getByRole("list", { name: "Админы" }).getByText("anna.sidorova", { exact: true }).waitFor({ state: "detached" });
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

  async adminTeamReauth({ page, check, go, noYo, shot }) {
    // Без свежего входа: плашка, а изменения дают reauth_required
    await go("/?mock=admin&mock_login=1&mock_reauth=1");
    await go("/admin/team");
    await page.getByText("Чтобы менять, войдите заново.").first().waitFor();
    check(await page.getByRole("button", { name: "Войти заново" }).isVisible(), "есть кнопка входа");
    await noYo("повторный вход в команде");
    await shot("26-admin-team-reauth");
    await page.getByLabel("Логин Яндекса или e-mail", { exact: true }).fill("new.person");
    await page.getByRole("button", { name: "Добавить админа" }).click();
    check(await page.getByRole("button", { name: "Войти заново" }).isVisible(), "после отказа плашка остается");
    await page.getByRole("button", { name: "Войти заново" }).click();
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    await go("/admin/team");
    await page.getByText("anna.sidorova").waitFor();
    check((await page.getByRole("button", { name: "Войти заново" }).count()) === 0, "после входа плашки нет");
  },

  async adminStaff({ page, check, go, noOverflow, noYo, shot }) {
    // Обычный админ: ключи только смотрит и проверяет, раздела «Команда» нет
    await go("/?mock=staff&mock_login=1");
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    const isMobile = await page.locator(".burger").isVisible();
    if (isMobile) await page.getByRole("button", { name: "Открыть меню" }).click();
    const nav = isMobile ? page.getByRole("dialog") : page.locator(".side");
    check(await nav.getByRole("link", { name: "Ключи ИИ" }).isVisible(), "админ видит «Ключи ИИ»");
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
    await page.getByText(/Проверка прошла/).waitFor();
    await noOverflow("ключи ИИ для админа");
    await noYo("ключи ИИ для админа");
    await shot("27-admin-staff-keys");
  },

  async adminForbidden({ page, check, go, noYo }) {
    // Клиент без роли: пункта нет, прямой заход уводит на главную (RequireAdmin)
    await go("/?mock=connected&mock_login=1");
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    const isMobile = await page.locator(".burger").isVisible();
    if (isMobile) await page.getByRole("button", { name: "Открыть меню" }).click();
    const nav = isMobile ? page.getByRole("dialog") : page.locator(".side");
    check((await nav.getByRole("link", { name: "Ключи ИИ" }).count()) === 0, "клиент не видит пункт «Ключи ИИ»");
    check((await nav.getByRole("group", { name: "Админка" }).count()) === 0, "клиент не видит блок «Админка»");
    check((await nav.getByRole("link", { name: "Команда" }).count()) === 0, "клиент не видит «Команда»");
    await go("/admin/ai-keys");
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    check(!page.url().includes("/admin"), "прямой заход клиента в /admin/ai-keys уводит на главную");
    check((await page.getByText("…a1b2").count()) === 0, "ключей клиенту не показано");
    await go("/admin/team");
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    check(!page.url().includes("/admin"), "прямой заход клиента в /admin/team уводит на главную");
    await noYo("доступ запрещен");
  },

  async articles({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("connected", "/articles");
    await page.getByRole("heading", { name: "Блог" }).waitFor();
    await page.getByText("2 статьи ждут вашего решения").waitFor();
    check(true, "счетчик статей на утверждение");
    await noOverflow("блог");
    await noYo("блог");
    await shot("12-articles");
    await page.getByRole("tab", { name: /Опубликованные/ }).click();
    check(await page.getByText("Шум вентиляции").isVisible(), "вкладка «Опубликованные»");
    await page.getByRole("tab", { name: /Ждут решения/ }).click();
    await page.getByRole("link", { name: /Расчет воздухообмена склада/ }).click();
    await page.getByRole("heading", { name: /Расчет воздухообмена/ }).waitFor();
    await noOverflow("статья");
    await noYo("статья");
    await shot("13-article");
    await page.getByRole("button", { name: "Попросить правки" }).click();
    await page.getByRole("button", { name: "Отправить правки" }).click();
    check(await page.getByText(/Напишите комментарий/).isVisible(), "правки без комментария не уходят");
    await page.locator("#dec-comment").fill("Добавьте пример расчета для цеха");
    await page.getByRole("button", { name: "Отправить правки" }).click();
    await page.getByText("Отправлена на правки").first().waitFor();
    check(await page.getByText("Добавьте пример расчета для цеха").isVisible(), "комментарий виден");
    check((await page.getByRole("button", { name: "Утвердить" }).count()) === 0, "после решения кнопок решения нет");
    await go("/articles");
    await page.getByRole("link", { name: /Как выбрать приточную/ }).click();
    await page.getByRole("button", { name: "Утвердить" }).click();
    await page.getByText("Утверждена").first().waitFor();
    await go("/articles/net-takoj");
    await page.getByText("Такой статьи нет").waitFor();
  },

  async adminHidden({ page, check, go, start }) {
    const scripts = [];
    page.on("response", (r) => { if (r.url().endsWith(".js") || r.url().includes(".tsx") || r.url().includes(".ts?")) scripts.push(r.url()); });
    await start("connected");
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    check((await page.getByText("Админка").count()) === 0, "клиент не видит пункты админки");
    await go("/admin/finance");
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    check(!page.url().includes("/admin"), "клиент с адреса админки уходит на обзор");
    check(!scripts.some((u) => /admin/i.test(u.replace(/^https?:\/\/[^/]+/, ""))), `клиент не скачивает код админки: ${scripts.filter((u) => /admin/i.test(u)).join(", ")}`);
  },

  async admin({ page, check, go, noOverflow, noYo, shot, start }) {
    await start("admin");
    await page.getByRole("heading", { name: /Здравствуйте/ }).waitFor();
    const mobile = await page.locator(".burger").isVisible();
    if (mobile) await page.getByRole("button", { name: "Открыть меню" }).click();
    const group = page.getByRole("group", { name: "Админка" });
    await group.waitFor();
    check(await group.getByText("Админ", { exact: true }).isVisible(), "у админки есть значок «Админ», не только цвет");
    await group.getByRole("link", { name: "Финансы" }).click();
    await page.getByRole("heading", { name: "Финансы" }).waitFor();
    check(await page.getByText("Нет данных").first().isVisible(), "раздел честно пишет «нет данных»");
    await noOverflow("админка");
    await noYo("админка");
    await shot("14-admin");
    const color = await page.locator(".admin-page").evaluate((el) => getComputedStyle(el).borderTopColor);
    check(color === "rgb(180, 83, 9)", `янтарный цвет админки #B45309, а сейчас ${color}`);
    await go("/admin/users");
    await page.getByRole("heading", { name: "Команда" }).waitFor();
    await go("/admin/neizvestno");
    await page.getByRole("heading", { name: "Финансы" }).waitFor();
  },
};
