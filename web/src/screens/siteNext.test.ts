import { describe, expect, it } from "vitest";
import { normalizeSites } from "../api/client";
import type { Me, Project, SiteServiceState, SiteSummary } from "../api/types";
import { brokenService, sectionFor, servicesLine, siteGaps, siteStep, siteTariff, visitsChange } from "./siteNext";
import { siteMatches } from "./siteSearch";

const project = { id: "p1", name: "Сайт", slug: "s", role: "owner", site_url: "https://example.ru", current: true } as Project;
const me = (role: Me["platform_role"], sections: string[] = []) => ({ platform_role: role, admin_sections: sections }) as unknown as Me;
const row = (code: string, next: Partial<SiteSummary["next"]> = {}) => ({ id: "p1", group: "act", next: { code, who: "me", reason: null, count: null, date: null, ...next }, package: null, visits: null, services: { yandex: "on", google: "on", site: "on", telegram: "off", vk: "off" } }) as unknown as SiteSummary;

describe("следующее действие по сайту", () => {
  it("незнакомый код не показывается человеку и не дает кнопки", () => {
    expect(siteStep(row("new_code"), project, me("admin"))).toEqual({ text: "Нет данных о следующем шаге" });
    expect(siteStep(row("constructor"), project, me("admin")).action).toBeUndefined();
  });

  it("блог заведен, осталась запись домена: не «некуда публиковать»", () => {
    expect(siteStep(row("publish_action_required", { reason: "dns_pending" }), project, me("admin")).text).toBe("Добавьте запись домена для блога");
    expect(siteStep(row("publish_action_required"), project, me("admin")).text).toBe("Некуда публиковать статьи");
    // формат ждет клиента (#1802): не «некуда публиковать» и не «проверяем»
    expect(siteStep(row("publish_action_required", { reason: "format_confirm" }), project, me("admin")).text).toBe("Подтвердите формат статей");
    expect(siteStep(row("publish_action_required", { reason: "format_article" }), project, me("admin")).text).toBe("Нужна одна статья на сайте");
    expect(siteStep(row("publish_action_required"), project, me("admin")).action?.label).toBe("Подключить блог"); // сайт уже указан (Issue #1778)
  });

  it("сотрудник просит доступ ссылкой, владелец сайта подключает сам", () => {
    expect(siteStep(row("ask_access"), project, me("admin")).action?.to).toBe("/connect#access-invite");
    expect(siteStep(row("ask_access", { reason: "missing" }), project, me("admin")).text).toBe("В Яндексе клиента нет этого сайта");
    expect(siteStep(row("ask_access"), project, me("client")).action?.to).toBe("/connect?step=metrika");
    // чужой сайт ведет и тот, кто не сотрудник: войти в свой Яндекс не единственный путь (№1206)
    expect(siteStep(row("ask_access"), project, me("client")).other?.to).toBe("/connect#access-invite");
    expect(siteStep(row("ask_access"), project, me("admin")).other).toBeUndefined();
    expect(siteStep(row("ask_access"), { ...project, role: "member" }, me("client"))).toEqual({ text: "Яндекс не подключен" });
  });

  it("строка подключений: что ждем, не выдается за «Не подключено»", () => {
    const line = (...states: SiteServiceState[]) => servicesLine(states.map((state, i) => ({ name: ["Яндекс", "Google", "Публикация"][i], state })));
    expect(line("on", "on", "on")).toBe("Все подключено");
    expect(line("on", "wait", "off")).toBe("Работает 1 из 3, ждем: Google");
    expect(line("on", "off", "off")).toBe("Работает 1 из 3 сервисов");
    expect(line("wait", "off", "wait")).toBe("Ждем: Яндекс, Публикация");
    expect(line("off", "off", "off")).toBe("Не подключено");
    expect(line("act", "off", "unknown")).toBe("Пока не работает");
    expect(line("off", "off", "unknown")).toBe("Нет данных");
    // сотруднику неподключенное названо: по «2 из 5» не видно, чего не хватает
    const named = (...states: SiteServiceState[]) => servicesLine(states.map((state, i) => ({ name: ["Яндекс", "Google", "Публикация"][i], state })), true);
    expect(named("on", "off", "off")).toBe("Работает 1 из 3, не подключено: Google, Публикация");
    expect(named("on", "wait", "off")).toBe("Работает 1 из 3, ждем: Google, не подключено: Публикация");
    expect(named("on", "on", "on")).toBe("Все подключено");
  });

  it("анкету ждет проверка: свою владелец одобряет у себя, чужую суперадмин в карточке", () => {
    expect(siteStep(row("approve_brief"), project, me("super_admin")).action).toEqual({ label: "Проверить", to: "/brief" });
    expect(siteStep(row("approve_brief"), { ...project, role: "team_viewer" }, me("super_admin"))).toEqual({ text: "Сведения о компании ждут проверки", action: { label: "Проверить", to: "/admin/clients/p1#brief", account: true } });
    expect(siteStep(row("approve_brief"), project, me("client")).text).toBe("Сведения о компании не подтверждены");
  });

  it("дела, которые шаг не назвал, говорят теми же словами и ведут туда же", () => {
    const site = { ...row("ask_access"), gaps: [{ code: "fill_company", who: "me", count: null }, { code: "review_articles", who: "me", count: 2 }] };
    expect(siteGaps(site, project, me("admin"))).toEqual([siteStep(row("fill_company"), project, me("admin")), siteStep(row("review_articles", { count: 2 }), project, me("admin"))]);
    expect(siteGaps(row("ok"), project, me("admin"))).toEqual([]);
  });

  it("ждем данные: слова по причине Яндекса (№1206, замечание 50)", () => {
    const text = (reason: string | null) => siteStep(row("wait_first_data", { reason }), project, me("admin")).text;
    expect(["wm_not_indexed", "wm_not_loaded", null].map(text)).toEqual(["Яндекс отвечает, что сайта нет в поиске", "Яндекс еще собирает данные по сайту", "Ждем первые данные"]);
  });

  it("ссылка клиенту: «создана», а не «отправлена», пока клиент не входил (№1206)", () => {
    const step = (reason: string | null) => siteStep(row("wait_access", { reason }), project, me("admin"));
    for (const reason of [null, "pending", "constructor"]) expect(step(reason).text).toBe("Ссылка создана, Яндекс по ней еще не подключали");
    expect(step("pending").action).toEqual({ label: "Передать клиенту", to: "/connect#access-invite" });
    expect(step("opened").text).toMatch(/^Клиент открыл ссылку/);
    expect(step("waiting")).toEqual({ text: "Клиент начал вход в Яндекс, ждем доступ", action: { label: "Карточка ссылки", to: "/connect#access-invite" } });
    expect(step("expired").text).toMatch(/не закончил: попросите войти еще раз по той же ссылке/);
  });

  it("вошедший клиент согласует сам, сотрудник видит, что статьи у клиента (Issue #1671)", () => {
    const review = (who: string, over = {}) => ({ ...row("review_articles", { who, count: 2 }), ...over }) as SiteSummary;
    expect(siteStep(review("seat"), project, me("admin"))).toEqual({ text: "2 статьи на согласовании у клиента", action: { label: "Посмотреть", to: "/articles" } });
    const member = { ...project, role: "member" } as Project;
    const mine = { text: "2 статьи на согласовании", action: { label: "Согласовать", to: "/articles" } };
    expect(siteStep(review("me"), member, me("client"))).toEqual(mine);
    // сломанное подключение чинит сотрудник: дело клиента оно не подменяет
    const services = { yandex: "on", google: "act", site: "on", telegram: "off", vk: "off" } as SiteSummary["services"];
    expect(siteStep(review("me", { services }), member, me("client"))).toEqual(mine);
    expect(siteStep({ ...row("queued"), group: "run", services }, member, me("client")).text).toMatch(/нужно действие/);
    const threads = { yandex: "on", google: "off", site: "on", telegram: "off", vk: "off", threads: "act" } as SiteSummary["services"];
    expect(siteStep({ ...row("queued"), group: "run", services: threads }, member, me("client")).text).toMatch(/^Threads: нужно действие/);
    expect(brokenService({ ...row("ok"), group: "run", services: threads })?.to).toBe("/connect#threads");
    expect(siteStep({ ...row("managed", { who: "team" }), group: "run", services }, member, me("client"))).toEqual({ text: "Подключения и настройку ведет ваш менеджер" });
    // читатель чужого кабинета кнопки не получает
    expect(siteStep(review("client"), member, me("client"))).toEqual({ text: "2 статьи на согласовании" });
  });

  it("кнопка в управление есть только у того, кому открыт раздел", () => {
    expect(siteStep(row("no_package"), project, me("admin")).action).toBeUndefined();
    expect(siteStep(row("no_package"), project, me("admin", ["clients", "finance"])).action).toEqual({ label: "Назначить", to: "/admin/clients/p1", account: true, plan: true });
    expect(siteStep(row("publish_problem"), project, me("client")).action).toBeUndefined();
  });

  it("остановка до первой статьи названа, а не «Готовим первые статьи»", () => {
    expect(siteStep(row("prepare_stuck", { reason: "pages" }), project, me("admin"))).toEqual({ text: "Сайт прочитан не полностью, план статей ждет", action: { label: "Проверить сайт", to: "/plan" } });
    expect(siteStep(row("prepare_stuck", { reason: "pages" }), { ...project, role: "member" }, me("admin"))).toEqual({ text: "Сайт прочитан не полностью, план статей ждет: проверку сайта запускает владелец" });
    expect(siteStep(row("prepare_stuck", { reason: "topics" }), project, me("admin", ["clients"]))).toEqual({ text: "Темы статей ждут решения команды", action: { label: "Карточка клиента", to: "/admin/clients/p1", account: true } });
    expect(siteStep(row("prepare_stuck", { reason: "limit" }), project, me("admin", ["clients"]))).toEqual({ text: "План статей не собрать: нет объема по тарифу (назначает сотрудник, которому открыты тарифы)" });
    expect(siteStep(row("prepare_stuck", { reason: "constructor2" }), project, me("admin"))).toEqual({ text: "Подготовка статей остановилась", action: undefined });
  });

  it("«Все работает» не говорит, если Google или соцсеть требует внимания", () => {
    expect(siteStep(row("ok"), project, me("admin")).text).toBe("Все работает");
    const broken = { ...row("ok"), group: "run" as const, services: { ...row("ok").services, telegram: "act" as const } };
    expect(siteStep(broken, project, me("admin"))).toEqual({ text: "Telegram: нужно действие", action: { label: "Проверить", to: "/connect#telegram" } });
  });

  it("сбой подключения называем и у сайта с назначенной статьей и пока ждем клиента, но свое дело сотрудника важнее", () => {
    const broken = (code: string, group: SiteSummary["group"], reason: string | null = null) => ({ ...row(code, { reason }), group, services: { ...row(code).services, google: "act" as const } });
    const check = { label: "Проверить", to: "/connect?step=google" };
    expect(siteStep(broken("scheduled", "run"), project, me("admin"))).toEqual({ text: "Google: нужно действие. Статья выйдет по календарю", action: check });
    expect(siteStep(broken("wait_merge", "wait"), project, me("admin")).action).toEqual(check);
    expect(siteStep(broken("wait_access", "wait", "waiting"), project, me("admin")).text).toBe("Google: нужно действие. Клиент начал вход в Яндекс, ждем доступ");
    expect(siteStep(broken("wait_access", "wait", "pending"), project, me("admin")).text).toBe("Ссылка создана, Яндекс по ней еще не подключали");
    expect(siteStep(broken("closed", "stopped"), project, me("admin")).text).toBe("Договор закрыт");
    const yandex = { ...row("setup_running"), group: "run" as const, services: { ...row("ok").services, yandex: "act" as const } };
    expect(siteStep(yandex, project, me("admin"))).toEqual({ text: "Настраиваем счетчик и Вебмастер сами" });
    expect(siteStep({ ...yandex, next: row("ok").next }, project, me("admin")).text).toBe("Яндекс: нужно действие");
    expect(siteStep(broken("fill_company", "act"), project, me("admin")).text).toBe("Не заполнены сведения о компании");
    // сведения собраны с сайта: сотрудник проверяет их, а не заполняет; пока собираются, кнопки нет
    expect(siteStep(row("confirm_company"), project, me("admin"))).toEqual({ text: "Сведения о компании собраны с сайта, подтвердите их", action: { label: "Проверить", to: "/brief" } });
    expect(siteStep(row("complete_company"), project, me("admin"))).toEqual({ text: "Сведения о компании собраны с сайта не все: дополните и подтвердите", action: { label: "Проверить", to: "/brief" } });
    expect(siteStep(row("wait_company"), project, me("admin"))).toEqual({ text: "Собираем сведения о компании с сайта" });
  });

  it("снять паузу предлагает только тому, кто ее поставил", () => {
    expect(siteStep(row("paused"), project, me("client")).action?.to).toBe("/settings#publishing");
    expect(siteStep(row("paused", { who: "client" }), project, me("client"))).toEqual({ text: "Публикации приостановил другой владелец сайта", action: undefined });
    expect(siteStep(row("paused", { who: "team" }), project, me("admin", ["clients"])).action?.to).toBe("/admin/clients/p1");
  });

  it("участнику остается текст без кнопки", () => {
    expect(siteStep(row("pick_counter"), { ...project, role: "member" }, me("client"))).toEqual({ text: "Не выбран счетчик Метрики" });
  });

  it("настройка сайта: слова причины и кнопка к ее карточке, а не поиск несуществующего счетчика", () => {
    expect(siteStep(row("site_setup", { reason: "check_account" }), project, me("admin"))).toEqual({ text: "Подтвердите, что доступ дал клиент", action: { label: "Что сделать", to: "/connect#site-setup" } });
    expect(siteStep(row("site_setup", { reason: "install_plugin" }), project, me("admin")).text).toBe("На сайте нет плагина Echo AI");
    expect(siteStep(row("site_setup", { reason: "constructor" }), project, me("admin")).text).toBe("Настройка сайта ждет вас");
    expect(siteStep(row("setup_running"), project, me("admin"))).toEqual({ text: "Настраиваем счетчик и Вебмастер сами" });
  });

  it("сайта нет в Google: сотрудник видит шаг, но сбой подключенного сервиса важнее", () => {
    const missing = row("ok", { reason: "google_missing" });
    expect(siteStep(missing, project, me("admin"))).toEqual({ text: "Все работает, но сайта нет в Google Search Console", action: { label: "Как добавить", to: "/connect#access-invite" } });
    expect(siteStep({ ...missing, group: "run", services: { ...missing.services, telegram: "act" as const } }, project, me("admin")).text).toBe("Telegram: нужно действие");
  });

  it("в Google выбрано не все: сотрудника ведем на шаг Google", () => {
    expect(siteStep(row("ok", { reason: "google_choice" }), project, me("admin"))).toEqual({ text: "Все работает, но в Google выбрано не все", action: { label: "Проверить", to: "/connect?step=google" } });
  });

  it("число статей согласовано со словом", () => {
    expect(siteStep(row("review_articles", { count: 3 }), project, me("admin")).text).toBe("3 статьи на согласовании");
  });
});

describe("тариф и визиты", () => {
  const plan = { title: "Старт", kind: "paid" as const, started_on: "2026-01-01", ends_on: "2026-12-31", days_left: 40, renew: false };
  it("говорит, до какого дня тариф, и предупреждает заранее", () => {
    expect(siteTariff(null)).toBeNull();
    expect(siteTariff(plan)).toEqual({ title: "Старт", until: "до 31.12.2026", warn: false });
    expect(siteTariff({ ...plan, awaits_first_article: true })).toEqual({ title: "Старт", until: "срок начнется с первой статьи", warn: false });
    expect(siteTariff({ ...plan, days_left: 1, renew: true })?.until).toBe("до 31.12.2026, осталось 1 дн.");
    expect(siteTariff({ ...plan, days_left: 0, renew: true })).toEqual({ title: "Старт", until: "закончился 31.12.2026", warn: true });
    expect(siteTariff({ ...plan, started_on: "2099-01-01", ends_on: "2099-03-31" })?.until).toBe("с 01.01.2099 до 31.03.2099");
  });

  it("тариф назначает и сотрудник с разделом «Тарифы и автопубликация»", () => {
    expect(siteStep(row("no_package"), project, me("admin", ["clients", "service_packages"])).action?.to).toBe("/admin/clients/p1");
    for (const code of ["package_ended", "renew_package", "no_access"])
      expect(siteStep(row(code), project, me("admin", ["clients", "service_packages"])).action).toMatchObject({ to: "/admin/clients/p1", plan: true });
    expect(siteStep(row("no_package"), project, me("admin", ["service_packages"])).action).toBeUndefined();
  });

  it("без права на тарифы продлить нельзя: кнопки нет, сказано, кто это делает", () => {
    for (const code of ["no_package", "package_ended", "renew_package", "no_access"]) {
      const got = siteStep(row(code), project, me("admin", ["clients"]));
      expect(got.action).toBeUndefined();
      expect(got.text).toContain("назначает сотрудник, которому открыты тарифы");
      expect(siteStep(row(code), project, me("admin", ["clients", "finance"])).action?.to).toBe("/admin/clients/p1");
    }
    expect(siteStep(row("package_ended"), project, me("client")).text).toBe("Срок тарифа закончился, свяжитесь с менеджером");
  });

  it("без базы для сравнения показывает прошлое число, а не процент", () => {
    const v = { week_start: "2026-12-14", count: 9, before: 6, pct: null };
    expect(visitsChange(v)).toBe("было 6");
    expect(visitsChange({ ...v, before: null })).toBe("");
    expect(visitsChange({ ...v, pct: -8.1 })).toBe("−8%");
    expect(visitsChange({ ...v, pct: 12.5 })).toBe("+13%");
  });

  it("ответ без тарифа и визитов или с мусором это «нет данных»", () => {
    const base = { group: "run", next: {}, services: {}, articles: {} };
    const [a, b] = normalizeSites({ sites: [{ ...base, id: "p1", package: null }, { ...base, id: "p2", package: { title: "Старт" }, visits: { count: "5" } }] });
    expect([a.package, a.visits, b.package, b.visits]).toEqual([null, null, null, null]);
  });
});

describe("готовая статья, которая не выходит", () => {
  const stopped = (reason: string) => row("queue_stopped", { who: "team", reason });
  it("сотруднику названа причина, клиенту без внутренних слов", () => {
    expect(siteStep(stopped("limit_zero"), project, me("admin", ["clients"]))).toEqual({ text: "Дневной предел публикаций равен нулю", action: { label: "Разобрать", to: "/admin/clients/p1", account: true } });
    expect(siteStep(stopped("limit_zero"), project, me("client")).text).toBe("Публикация статьи задержалась, напишите нам");
    expect(siteStep(stopped("new_reason"), project, me("admin")).text).toBe("Согласованная статья не выходит");
  });
  it("остановку на сервере карточка клиента не снимает: кнопки нет", () => {
    for (const r of ["publisher_off", "restore_hold"]) expect(siteStep(stopped(r), project, me("admin", ["clients"])).action).toBeUndefined();
  });
  it("запрет по доле страниц в индексе: причина и место видны и клиенту", () => {
    for (const role of ["client", "admin"] as const) expect(siteStep(stopped("index_share_hold"), project, me(role))).toEqual({ text: "Новые статьи ждут: Google берет мало страниц или последних статей, или свежей проверки нет", action: { label: "Страницы в поиске", to: `/analytics?tab=pages${role === "admin" ? "#team-tools" : ""}` } });
  });
  describe("пауза из-за Google с причиной (как в «Статьях»)", () => {
    const index = { why: "share" as const, checking: true, needs_google: false, starts_itself: false, next_check: "2026-12-30", then_merge: false };
    const held = (over: object = {}) => row("queue_stopped", { who: "team", reason: "index_share_hold", index: { ...index, ...over } });
    const owner = () => me("admin", ["clients"]);
    it("причина, кто проверяет и день проверки; дату выхода не обещаем", () => {
      const step = siteStep(held(), project, owner());
      expect(step.title).toBe("Статьи готовы, выпуск на паузе. От вас ничего не нужно");
      expect(step.text).toBe("Выпуск на паузе: в поиске Google мало страниц сайта");
      expect(step.note).toContain("следующая проверка 30.12.2026");
      expect(step.note).not.toContain("статья выйдет");
    });
    it("нет свежих данных и нет доступа к Google: шаг за человеком и ведет в подключения", () => {
      const step = siteStep(held({ why: "stale", checking: false, needs_google: true, next_check: null }), project, owner());
      expect([step.title, step.text]).toEqual(["Статьи готовы, выпуск на паузе", "Выпуск на паузе: нет свежей проверки страниц в Google"]);
      expect(step.action).toEqual({ label: "Подключить Google", to: "/connect?step=google" });
    });
    it("участник без права менять подключения видит причину, но не кнопку", () => {
      const step = siteStep(held(), { ...project, role: "member" }, me("client"));
      expect([step.title !== undefined, step.note !== undefined, step.action]).toEqual([true, true, undefined]);
    });
  });
  it("причина паузы из ответа сервера доходит до шага; незнакомая причина это общая фраза", () => {
    const answer = (why: string) => normalizeSites({ sites: [{ id: "p1", group: "run", services: {}, articles: {}, next: { code: "queue_stopped", who: "team", reason: "index_share_hold", index: { why, checking: false, needs_google: true, starts_itself: false, next_check: null, then_merge: false } } }] })[0];
    const step = siteStep(answer("stale"), project, me("admin", ["clients"]));
    expect([step.title, step.action?.label]).toEqual(["Статьи готовы, выпуск на паузе", "Подключить Google"]);
    expect(step.note).toContain("нет свежей проверки");
    expect(siteStep(answer("новая"), project, me("admin")).text).toContain("Новые статьи ждут");
  });
  it("дата выхода и начало пакета названы днем", () => {
    expect(siteStep(row("scheduled", { date: "2026-12-29" }), project, me("admin")).text).toBe("Следующая статья выйдет 29.12.2026");
    expect(siteStep(row("starts", { date: "2027-01-05" }), project, me("admin")).text).toBe("Статьи начнут выходить 05.01.2027, с начала пакета");
  });
});

describe("раздел при смене сайта", () => {
  it("сохраняет раздел и отбрасывает адрес записи прежнего сайта", () => {
    expect(sectionFor("/connect", "/overview")).toBe("/connect");
    expect(sectionFor("/articles/a1", "/overview")).toBe("/articles");
    expect(sectionFor("/aircraft", "/overview")).toBe("/overview");
    for (const path of ["/", "/overview", "/sites", "/admin/clients", "/help"]) expect(sectionFor(path, "/overview")).toBe("/overview");
  });
});

describe("поиск сайта", () => {
  it("находит по вставленному адресу, домену и названию", () => {
    for (const q of ["https://www.example.ru/page", "https://example.ru", "www.example.ru", "EXAMPLE", "сайт", " "]) expect(siteMatches(project, q), q).toBe(true);
    expect(siteMatches(project, "other.ru")).toBe(false);
    // слова можно сочетать, в том числе с именем того, кто ведет; буква с точками приравнена к «е»
    for (const q of ["example анна", "Анна example.ru", "алена"]) expect(siteMatches(project, q, "Анна Ал\u0451на"), q).toBe(true);
    expect(siteMatches(project, "example кирилл", "Анна")).toBe(false);
  });
});

describe("разбор сводки", () => {
  it("незнакомое состояние это «нет данных», строка без группы не показывается", () => {
    const raw = { id: "p1", group: "act", next: { code: "ok", who: "none" }, services: { yandex: "on", google: "strange" }, articles: { published: 2 } };
    const [site, ...rest] = normalizeSites({ sites: [raw, { ...raw, group: "other" }] });
    expect(rest).toEqual([]);
    expect(site.services).toEqual({ yandex: "on", google: "unknown", site: "unknown", telegram: "unknown", vk: "unknown", threads: "off" });
    // прежний сервер поля не знает: Threads не подключен, а не «нет данных»
    expect(normalizeSites({ sites: [{ ...raw, services: { threads: "act" } }] })[0].services.threads).toBe("act");
    expect(site.articles).toEqual({ published: 2, in_review: 0 });
    expect(() => normalizeSites({})).toThrow();
  });
});
