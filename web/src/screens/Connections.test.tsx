import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Connection, type DiscoverResponse, type Me, type SiteInput } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { setupChanged } from "../siteSetup";
import { ToastHost } from "../ui/kit";
import Connect from "./Connect";
import { reportGroupShown } from "./ReportGroup";

const ya: Connection = { provider: "yandex", status: "connected", scopes: [], updated_at: null };
const baseMe: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [ya],
  site: null,
};
const discover: DiscoverResponse = {
  metrika: { status: "ok", items: [{ id: "111", name: "Сайт ВентПром", site: "ventprom.example", suggested: true, fits: true, in_other_project: null, selected: false }] },
  webmaster: { status: "ok", items: [{ id: "https:ventprom.example:443", url: "https://ventprom.example", verified: true, suggested: true, fits: true, selected: false }] },
};

function Where() {
  const loc = useLocation();
  return <span data-testid="where">{loc.pathname + loc.search}</span>;
}
let reload: () => Promise<unknown>;
function Ready() {
  const { state, refreshQuiet } = useSession();
  reload = refreshQuiet;
  if (state.status !== "ready") return null;
  return (
    <>
      <Where />
      <Connect />
    </>
  );
}

/** Сервер в тесте хранит сайт: сохранение меняет ответ /api/me, как на настоящем сервере. */
async function show(initial: Me, path = "/connect", over: Record<string, unknown> = {}) {
  let current = initial;
  const api = {
    getPublishConnection: vi.fn().mockResolvedValue({ state: "action_required", kind: "blog", reason: "place_unknown", fix: "place_unknown", handoff: null, handoff_at: null, blog_place: null, blog_url: null }),
    me: vi.fn(async () => current),
    getDzenAccess: vi.fn().mockResolvedValue({ url: null, telegram: null }),
    getThreadsAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, profile: null, profile_url: null, checked_at: null, autopost: false, available: false, ready: false, consent_version: "", problem: null }),
    getVkAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, group: null, group_url: null, checked_at: null, autopost: false, available: true, consent_version: "", problem: null }),
    getTelegramAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, bot: "echo_ai_bot", add_url: null, channel: null, channel_title: null, checked_at: null, pending: null, consent_version: "", problem: null }),
    getAccessLink: vi.fn(async () => ({ active: false, domain: current.site ? new URL(current.site.url).hostname : "", yandex: "missing", google: "missing", expires_at: null })),
    saveSite: vi.fn(async (input: SiteInput) => {
      current = { ...current, site: { url: input.url, engine: input.engine, metrika_counter_id: input.metrika_counter_id === undefined ? (current.site?.metrika_counter_id ?? null) : input.metrika_counter_id, webmaster_host_id: (input.webmaster_host_id === undefined ? current.site?.webmaster_host_id : input.webmaster_host_id) ?? null } };
      return current.site!;
    }),
    probeSite: vi.fn().mockRejectedValue(new Error("нет пробы")),
    getProbe: vi.fn().mockResolvedValue(null),
    discover: vi.fn().mockResolvedValue(discover),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
    getRepoAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, consent_version: "v" }),
    getBlog: vi.fn().mockResolvedValue({ configured: false, state: "not_configured", host: null }),
    siteReport: vi.fn().mockResolvedValue({ week_start: null, week_end: null, lines: [], waiting: "no_sources", bot: true, chats: [] }),
    startConnect: vi.fn().mockResolvedValue("https://oauth.yandex.ru/authorize?c=1"),
    ...over,
  };
  // Дожидаемся ответов начальных запросов до проверки экрана. Иначе поиск Яндекса
  // может записать список в кеш вкладки уже после очистки между тестами.
  await act(async () => {
    render(
      <ApiProvider api={api as unknown as Api}>
        <SessionProvider>
          <MemoryRouter initialEntries={[path]}>
            <Ready />
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
  });
  return api;
}
const card = (id: string) => document.querySelector(`[data-service="${id}"]`) as HTMLElement;
const site = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: null, webmaster_host_id: null };
/** Меню «⋯» строки: открыть и выбрать пункт. */
async function menuPick(id: string, item: string) {
  await userEvent.click(within(card(id)).getByRole("button", { name: /^Еще: / }));
  await userEvent.click(screen.getByRole("menuitem", { name: item }));
}
const primaries = () => [...document.querySelectorAll(".btn.primary")];
const where = () => screen.getByTestId("where").textContent;

describe("экран «Подключения»", () => {
  beforeEach(() => window.localStorage.clear());

  it("открывается список шагов по порядку, а не мастер и не стопка карточек; кнопки «Пройти по шагам» нет", async () => {
    await show(baseMe);
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    const order = [...document.querySelectorAll("ol.cx-list > li")].map((li) => li.getAttribute("data-service"));
    expect(order).toEqual(["site", "yandex", "metrika", "webmaster", "access"]); // без сайта один шаг публикации, а не два (Issue #904)
    for (const t of ["Сайт и движок", "Доступ к Яндексу", "Яндекс Метрика", "Яндекс Вебмастер", "Подключение блога"]) expect(screen.getByRole("heading", { name: t })).toBeTruthy();
    expect(screen.queryByText("Ваш сайт")).toBeNull();
    expect(screen.queryByText(/Google/)).toBeNull();
    expect(screen.queryByRole("link", { name: "Пройти по шагам" })).toBeNull();
    expect(screen.getByText("Основные пароли мы не просим. Данные аналитики читаем, отправляем в Вебмастер карту сайта и просим Яндекс зайти на новые и исправленные страницы. Создать счетчик или подтвердить сайт можем лишь после вашего разрешения.")).toBeTruthy();
  });

  it("новый клиент без сайта: раскрыта строка сайта с формой, остальные ведут в шаг помощника, «Указать сайт здесь» нет", async () => {
    const api = await show(baseMe);
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(screen.getByText("Подключено 1 из 5")).toBeTruthy();
    expect(card("site").classList.contains("is-open")).toBe(true);
    expect(document.querySelectorAll(".cx-row.is-open")).toHaveLength(1);
    expect(screen.getAllByLabelText("Адрес сайта")).toHaveLength(1);
    expect(within(card("site")).getByLabelText("Адрес сайта")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Указать сайт здесь" })).toBeNull();
    expect(primaries()).toHaveLength(1); // одна синяя кнопка: «Сохранить сайт» в строке сайта
    // остальные строки: заметка про сайт, ссылка в шаг, «⋯» с пропуском
    for (const id of ["metrika", "webmaster", "access"]) {
      expect(card(id).classList.contains("is-open")).toBe(false);
      expect(within(card(id)).getByText(/сайт/, { selector: "p.cx-note" })).toBeTruthy();
      expect(within(card(id)).getByRole("link").getAttribute("href")).toBe(`/connect?step=${id}`);
      expect(within(card(id)).getByRole("button", { name: /^Еще: / })).toBeTruthy();
    }
        await userEvent.type(within(card("site")).getByLabelText("Адрес сайта"), "ventprom.example");
    await userEvent.click(within(card("site")).getByRole("button", { name: "Сохранить сайт" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith({ url: "https://ventprom.example", engine: "unknown", metrika_counter_id: null, webmaster_host_id: null, expected: { url: null, engine: null, metrika_counter_id: null, webmaster_host_id: null } }));
    await waitFor(() => expect(within(card("site")).getByText("Адрес указан")).toBeTruthy());
    expect(screen.queryAllByLabelText("Адрес сайта")).toHaveLength(0);
    // после сохранения фокус на заголовке строки сайта, а не на body
    await waitFor(() => expect(document.activeElement).toBe(within(card("site")).getByRole("heading", { name: "Сайт и движок" })));
  });

  it("сводка и полоса: подключено N из M, текущий шаг раскрыт, сегменты скрыты от чтения с экрана", async () => {
    await show({ ...baseMe, site: { ...site, metrika_counter_id: "111" } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(screen.getByText("Подключено 2 из 4")).toBeTruthy(); // Яндекс и Метрика; адрес сайта в счет не входит (решение 809)
    // первый не подключенный: Вебмастер (в процессе); он раскрыт, у него одна синяя кнопка на помощника
    expect(card("webmaster").classList.contains("is-open")).toBe(true);
    const bar = document.querySelector(".progress")!;
    expect(bar.getAttribute("aria-hidden")).toBe("true");
    expect([...bar.children].map((c) => c.className)).toEqual(["ok", "ok", "ok", "on", ""]);
    expect(primaries()).toHaveLength(1);
    const go = within(card("webmaster")).getByRole("link", { name: "Продолжить" });
    expect(go.className).toContain("primary");
    expect(go.getAttribute("href")).toBe("/connect?step=webmaster&guided=1");
    expect(within(card("webmaster")).getByRole("button", { name: "Пропустить" })).toBeTruthy();
    // у раскрытого шага заметка в теле, а не в колонке; у закрытого есть полный текст в title
    expect(card("webmaster").querySelector("p.cx-note")).toBeNull();
    expect(within(card("webmaster")).getByText(/Осталось выбрать сайт в Вебмастере/).className).toBe("now");
    expect(card("access").querySelector("p.cx-note")!.getAttribute("title")).toBeTruthy();
  });

  it("счетчик и сайт ведет настройка: синяя кнопка зовет к ее шагу, а не выбирать счетчик (№1206)", async () => {
    const setup = { site: site.url, host: "ventprom.example", status: "active", busy: false, held: false, yandex: true, channel: "wordpress", consent: { at: null, version: "1", actions: ["counter_create", "webmaster_add"], source: "owner" }, offer: { version: "1", actions: [] }, steps: {}, values: {}, journal: [], checked_at: null, next_at: null, deadline_at: null };
    const need = { code: "check_account", reason: null, counters: [], url: null, connected: false, link: true };
    const linked = { ...baseMe, connections: [{ ...ya, delegated: true, scopes: ["metrika:write", "webmaster:verify"] }], site };
    let needs = [need];
    const started = vi.fn(async () => ({ ...setup, needs: [] }));
    await show(linked, "/connect", { getSiteSetup: vi.fn(async () => ({ ...setup, needs })), startSiteSetup: started, sitePluginUrl: () => "#" });
    await waitFor(() => expect(card("metrika").classList.contains("is-open")).toBe(true));
    const go = within(card("metrika")).getByRole("link", { name: "Что сделать" });
    expect(go.getAttribute("href")).toBe("/connect#site-setup");
    expect(card("metrika").textContent).toContain("Счетчик найдем или создадим сами. Подтвердите, что доступ дал клиент");
    expect(within(card("webmaster")).getByRole("link", { name: "Что сделать" }).getAttribute("href")).toBe("/connect#site-setup");
    expect(document.body.textContent).not.toContain("Осталось выбрать");
    // шаг сделан в карточке ниже: строки говорят новое без перезагрузки, раскрыт следующий шаг человека
    needs = [];
    await userEvent.click(screen.getByRole("button", { name: "Это аккаунт клиента" }));
    await waitFor(() => expect(card("metrika").classList.contains("is-open")).toBe(false));
    expect(card("metrika").textContent).toContain("Счетчик найдем или создадим сами");
    expect(within(card("metrika")).getByRole("link", { name: "Посмотреть" })).toBeTruthy();
    expect(card("access").classList.contains("is-open")).toBe(true);
    expect(started).toHaveBeenCalledTimes(1);
  });

  it("сайт подтверждает настройка: «Пропустить» действует сразу и остается, когда она попросит код (№1206)", async () => {
    const setup = { site: site.url, host: "ventprom.example", status: "active", busy: false, held: false, yandex: true, channel: "wordpress", consent: null, offer: { version: "1", actions: [] }, steps: {}, values: {}, journal: [], checked_at: null, next_at: null, deadline_at: null, needs: [{ code: "site_closed", reason: null, counters: [], url: null, connected: false, link: false }] };
    await show({ ...baseMe, connections: [ya], site: { ...site, webmaster_host_id: "https:ventprom.example:443", webmaster_rights: "needs_confirm", metrika_counter_id: "111" } }, "/connect", { getSiteSetup: vi.fn(async () => setup), sitePluginUrl: () => "#" });
    await waitFor(() => expect(card("webmaster").textContent).toContain("Сайт есть в Вебмастере, осталось подтвердить"));
    await userEvent.click(within(card("webmaster")).getByRole("button", { name: "Пропустить" }));
    expect(within(card("webmaster")).getByText("Пропущено")).toBeTruthy();
    expect(within(card("webmaster")).queryByRole("link", { name: "Что сделать" })).toBeNull();
  });

  it("все подключено: ничего не раскрыто и ни одной синей кнопки; пропущенное не мешает сводке, но не выдается за подключенное", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["blog"]');
    await show({ ...baseMe, site: { url: "https://x.example", engine: "tilda", blog_place: "subdomain", metrika_counter_id: "111", webmaster_host_id: "h" } }, "/connect", { getBlog: vi.fn().mockResolvedValue({ configured: true, state: "unverified", host: null }) });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    // у Тильды доступа в сайт нет: строки «Доступ» нет, способ публикации это блог (Issue #567); отложенный блог не выдается за подключенный
    expect(card("access")).toBeNull();
    await waitFor(() => expect(within(card("blog")).getByText("Пропущено")).toBeTruthy());
    expect(screen.getByText("Все подключено, пропущено: 1")).toBeTruthy();
  });

  it("все подключено (WordPress): заголовок «Все подключено», раскрытых строк и синих кнопок нет", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["metrika"]');
    await show({ ...baseMe, site: { ...site, webmaster_host_id: "h" } }, "/connect", { getWordPressAccess: vi.fn().mockResolvedValue({ status: "connected" }) });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await waitFor(() => expect(within(card("access")).getByText("Подключено")).toBeTruthy());
    expect(screen.getByText("Все подключено, пропущено: 1")).toBeTruthy();
    expect(document.querySelectorAll(".cx-row.is-open")).toHaveLength(0);
    expect(primaries()).toHaveLength(0);
    expect(within(card("access")).getByRole("link", { name: "Изменить" })).toBeTruthy();
  });

  it("Яндекс «нужно действие»: сводка, строка раскрыта первой, одна кнопка «Подключить заново», у Метрики ссылка «Исправить»", async () => {
    const api = await show({ ...baseMe, connections: [{ ...ya, status: "action_required" }], site: { ...site, metrika_counter_id: "111" } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(screen.getByText("Нужно действие: 1")).toBeTruthy(); // Яндекс, Метрика и Вебмастер чинятся одним переподключением
    expect(card("yandex").classList.contains("is-open")).toBe(true);
    expect(document.querySelectorAll(".cx-row.is-open")).toHaveLength(1);
    expect(card("yandex").getAttribute("data-state")).toBe("action_required");
    expect(primaries()).toHaveLength(1);
    await userEvent.click(within(card("yandex")).getByRole("button", { name: "Подключить заново" }));
    await waitFor(() => expect(api.startConnect).toHaveBeenCalled());
    expect(within(card("metrika")).getByRole("link", { name: "Исправить" })).toBeTruthy();
    expect([...document.querySelector(".progress")!.children].map((c) => c.className).slice(0, 4)).toEqual(["ok", "warn", "warn", "warn"]);
  });

  it("права на сайт не подтверждены последним сбором: Вебмастер «Нужно действие» с понятным шагом, не «Подключено» (Issue #454)", async () => {
    const wmSite = { ...site, metrika_counter_id: "111", webmaster_host_id: "https:ventprom.example:443" };
    await show({ ...baseMe, site: { ...wmSite, webmaster_rights: "needs_confirm" } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(card("webmaster").getAttribute("data-state")).toBe("action_required");
    expect(within(card("webmaster")).queryByText("Подключено")).toBeNull();
    expect(within(card("webmaster")).getByText(/Нет доступа к данным сайта в Вебмастере/)).toBeTruthy();
    expect(within(card("webmaster")).getByRole("link", { name: "Исправить" }).getAttribute("href")).toBe("/connect?step=webmaster&guided=1");
    expect(screen.getByText("Нужно действие: 1")).toBeTruthy();
    expect(card("webmaster").classList.contains("is-open")).toBe(true); // первый с проблемой
    expect(document.body.textContent).not.toMatch(/403|rights_|forbidden|ventprom\.example:443/);
  });

  it("права подтверждены или о них нет данных: Вебмастер «Подключено» как раньше", async () => {
    await show({ ...baseMe, site: { ...site, metrika_counter_id: "111", webmaster_host_id: "https:ventprom.example:443", webmaster_rights: "ok" } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(card("webmaster").getAttribute("data-state")).toBe("connected");
  });

  it("пропуск через «⋯»: строка «Пропущено», это не ошибка, остальные не блокируются, пометка переживает перезагрузку", async () => {
    await show({ ...baseMe, site });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(screen.queryByRole("button", { name: "Пропустить" })).not.toBeNull(); // раскрытый шаг: ghost «Пропустить» в теле
    await menuPick("metrika", "Пропустить");
    expect(within(card("metrika")).getByText("Пропущено")).toBeTruthy();
    expect(within(card("metrika")).getByText(/Пропущено, можно подключить позже/)).toBeTruthy();
    expect(document.querySelector('[role="alert"]')).toBeNull();
    expect(screen.getByText(/пропущено: 1/)).toBeTruthy();
    expect(JSON.parse(window.localStorage.getItem("echo.connections.skipped.v1:c1")!)).toEqual(["metrika"]);
    // пропущенное раскрытым не становится: текущий шаг следующий
    expect(card("metrika").classList.contains("is-open")).toBe(false);
    expect(card("webmaster").classList.contains("is-open")).toBe(true);
    // вернуться: «Не пропускать» снимает пометку
    await menuPick("metrika", "Не пропускать");
    expect(within(card("metrika")).queryByText("Пропущено")).toBeNull();
    expect(window.localStorage.getItem("echo.connections.skipped.v1:c1")).toBe("[]");
  });

  it("пропущенный сервис открывается напрямую и подключается", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["metrika"]');
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await userEvent.click(within(card("metrika")).getByRole("link", { name: "Подключить" }));
    await screen.findByRole("heading", { name: "Яндекс Метрика" });
    expect(where()).toBe("/connect?step=metrika"); // прямое открытие, без guided
  });

  it("порядок любой: Вебмастер подключается раньше Метрики, потом экран показывает оба состояния", async () => {
    const api = await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } }, "/connect?step=webmaster");
    await screen.findByRole("heading", { name: "Яндекс Вебмастер" });
    expect(screen.queryByRole("list", { name: "Шаги подключения" })).toBeNull(); // вне помощника полосы шагов нет
    await waitFor(() => expect((screen.getByRole("radio", { name: /ventprom\.example/ }) as HTMLInputElement).checked).toBe(true));
    await userEvent.click(screen.getByRole("button", { name: "Все верно" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith({ url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: "https:ventprom.example:443", expected: expect.objectContaining({ webmaster_host_id: null }) }));
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await waitFor(() => expect(where()).toBe("/connect")); // заголовок рисуется раньше смены адреса
    expect(within(card("webmaster")).getByText("Подключено")).toBeTruthy();
    expect(await within(card("metrika")).findByText("В процессе")).toBeTruthy();
  });

  it("Метрика: пропуск на шаге возвращает на экран, а не ведет дальше по цепочке", async () => {
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } }, "/connect?step=metrika");
    await screen.findByRole("heading", { name: "Яндекс Метрика" });
    await userEvent.click(screen.getByRole("button", { name: "Пропустить, подключу позже" }));
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(where()).toBe("/connect");
    expect(within(card("metrika")).getByText("Пропущено")).toBeTruthy();
  });

  it("шаг без сайта не блокирует: сайт вводится на месте и шаг открывается", async () => {
    const api = await show(baseMe, "/connect?step=webmaster");
    await screen.findByRole("heading", { name: "Яндекс Вебмастер" });
    await userEvent.type(screen.getByLabelText("Адрес сайта"), "ventprom.example");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить сайт" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalled());
    await waitFor(() => expect(api.discover).toHaveBeenCalled());
    await screen.findByText("Сайты в Вебмастере");
  });

  it("отключение Метрики: подтверждение, сохраняется только сброс счетчика, Вебмастер и Яндекс не тронуты", async () => {
    const api = await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: "111", webmaster_host_id: "h" } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await menuPick("metrika", "Отключить");
    expect(api.saveSite).not.toHaveBeenCalled();
    expect(within(card("metrika")).getByText(/Доступ к Яндексу остается/)).toBeTruthy();
    await userEvent.click(within(card("metrika")).getByRole("button", { name: "Да, отключить" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith({ url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, expected: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: "111" } }));
    await waitFor(() => expect(within(card("metrika")).getByText("В процессе")).toBeTruthy());
    expect(within(card("webmaster")).getByText("Подключено")).toBeTruthy();
  });

  it.each([["metrika", { metrika_counter_id: "222" }], ["webmaster", { webmaster_host_id: "h2" }]])("отключение %s: номер сменили в другом окне, вопрос о прежнем закрывается", async (id, next) => {
    const picked = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: "111", webmaster_host_id: "h" };
    const who = vi.fn().mockResolvedValueOnce({ ...baseMe, site: picked }).mockResolvedValue({ ...baseMe, site: { ...picked, ...next } });
    const api = await show(baseMe, "/connect", { me: who });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await menuPick(id, "Отключить");
    expect(within(card(id)).getByRole("button", { name: "Да, отключить" })).toBeTruthy();
    await act(async () => void (await reload()));
    expect(within(card(id)).queryByRole("button", { name: "Да, отключить" })).toBeNull();
    expect(api.saveSite).not.toHaveBeenCalled();
  });

  it("отключение опоздало: сервер ответил, что сайт изменили, экран перечитан и ничего не отключено", async () => {
    const api = await show({ ...baseMe, site: { ...site, metrika_counter_id: "111" } }, "/connect", { saveSite: vi.fn().mockRejectedValue(new ApiRequestError("site_changed", 409)) });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    const before = api.me.mock.calls.length;
    await menuPick("metrika", "Отключить");
    await userEvent.click(within(card("metrika")).getByRole("button", { name: "Да, отключить" }));
    expect(await screen.findByText(/изменились: в другом окне/)).toBeTruthy();
    await waitFor(() => expect(api.me.mock.calls.length).toBeGreaterThan(before));
  });

  it("Яндекс не подключен: на экране кнопка подключения, у карточек пояснение, вход по почте получает подсказку", async () => {
    const api = await show({ ...baseMe, connections: [], user: { ...baseMe.user, yandex_login: null, yandex_linked: false, email: "ivan@example.ru" }, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(card("yandex").classList.contains("is-open")).toBe(true);
    expect(within(card("yandex")).getByText(/войдите в Яндекс ID на следующем шаге/)).toBeTruthy(); // подсказка в раскрытой строке Яндекса
    expect(within(card("metrika")).getByText("Не подключено")).toBeTruthy();
    expect(within(card("yandex")).getByRole("button", { name: "Подключить Яндекс" })).toBeTruthy();
    expect(primaries()).toHaveLength(1);
    expect(api.discover).not.toHaveBeenCalled();
  });

  it("сбой ответа о блоге это «нет данных» только у блога, остальное работает", async () => {
    await show({ ...baseMe, site: { url: "https://x.example", engine: "tilda", blog_place: "subdomain", metrika_counter_id: null, webmaster_host_id: null } }, "/connect", { getBlog: vi.fn().mockRejectedValue(new Error("500")) });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await waitFor(() => expect(within(card("blog")).getByText("Нет данных")).toBeTruthy());
    expect(await within(card("metrika")).findByText("В процессе")).toBeTruthy();
  });

  it.each([
    ["внутренний проект", { role: "member", team_shared: true, internal: true, owner_name: "ai.elevetex" }, "ai.elevetex"],
    ["клиент коллеги", { role: "team_viewer", lead: "Анна" }, "Анна"],
  ] as const)("сотрудник в кабинете, который он не ведет (%s), видит настоящие состояния подключений и владельца, без кнопок", async (_, project, boss) => {
    const siteConnections = vi.fn().mockResolvedValue([{ key: "metrika", state: "on", name: "100", kind: null, url: null, autopost: null, checked_at: null, checked: null, note: null, optional: false }]);
    await show({ ...baseMe, platform_role: "admin", membership_role: "member", view_only: true, projects: [{ id: baseMe.client.id, name: "Сайт", slug: "s", ...project, site_url: "https://shop.example", current: true }] }, "/connect", { siteConnections });
    expect(await screen.findByText("Яндекс Метрика")).toBeTruthy();
    expect(screen.getByText("Подключено")).toBeTruthy();
    expect(siteConnections).toHaveBeenCalledWith(baseMe.client.id);
    expect(screen.getByText(/только из аккаунта владельца сайта/).textContent).toContain(boss);
    expect(screen.queryByRole("button", { name: /Подключить|Исправить|Открыть|Закрыть/ })).toBeNull();
  });

  it("не владелец видит только пояснение, без форм и кнопок", async () => {
    await show({ ...baseMe, membership_role: "member" });
    await screen.findByText(/настраивает владелец вашего клиента/);
    expect(screen.queryByLabelText("Адрес сайта")).toBeNull();
    expect(screen.queryByRole("button", { name: "Пропустить" })).toBeNull();
  });

  it("синяя кнопка раскрытого шага ведет в помощник (guided=1), где полоса шагов кликается в любом порядке", async () => {
    await show({ ...baseMe, site });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await userEvent.click(within(card("metrika")).getByRole("link", { name: "Продолжить" }));
    await screen.findByRole("heading", { name: "Яндекс Метрика" });
    expect(where()).toBe("/connect?step=metrika&guided=1");
    const bar = screen.getByRole("list", { name: "Шаги подключения" });
    await userEvent.click(within(bar).getByRole("button", { name: /Блог/ }));
    await screen.findByRole("heading", { name: "Подключение блога" });
    expect(where()).toBe("/connect?step=access&guided=1");
    await userEvent.click(within(screen.getByRole("list", { name: "Шаги подключения" })).getByRole("button", { name: /Вебмастер/ }));
    await screen.findByRole("heading", { name: "Яндекс Вебмастер" });
  });

  it("помощник: «Дальше» ведет по шагам, а пропущенный шаг в полосе помечен", async () => {
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } }, "/connect?step=metrika&guided=1");
    await screen.findByRole("heading", { name: "Яндекс Метрика" });
    await userEvent.click(screen.getByRole("button", { name: "Пропустить, подключу позже" }));
    await screen.findByRole("heading", { name: "Яндекс Вебмастер" });
    expect(where()).toBe("/connect?step=webmaster&guided=1");
    expect(screen.getByRole("button", { name: "Метрика, пропущено" })).toBeTruthy();
  });

  it("меню «⋯»: aria-атрибуты, Escape и клик снаружи закрывают и возвращают фокус на кнопку", async () => {
    await show({ ...baseMe, site });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    const more = within(card("webmaster")).getByRole("button", { name: "Еще: Яндекс Вебмастер" });
    expect(more.getAttribute("aria-haspopup")).toBe("menu");
    expect(more.getAttribute("aria-expanded")).toBe("false");
    await userEvent.click(more);
    expect(more.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("menu")).toBeTruthy();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).toBeNull();
    expect(document.activeElement).toBe(more);
    await userEvent.click(more);
    await userEvent.click(document.body);
    expect(screen.queryByRole("menu")).toBeNull();
    // у сайта и у Яндекса вторичных действий нет: кнопки «⋯» тоже
    expect(within(card("site")).queryByRole("button", { name: /^Еще: / })).toBeNull();
    expect(within(card("yandex")).queryByRole("button", { name: /^Еще: / })).toBeNull();
  });

  it("фокус не теряется: после пропуска на «⋯» этой строки, после «Не пропускать» тоже", async () => {
    await show({ ...baseMe, site });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    const m = within(card("metrika"));
    await menuPick("metrika", "Пропустить");
    expect(document.activeElement).toBe(m.getByRole("button", { name: "Еще: Яндекс Метрика" }));
    await menuPick("metrika", "Не пропускать");
    expect(document.activeElement).toBe(m.getByRole("button", { name: "Еще: Яндекс Метрика" }));
  });

  it("фокус при отключении: на «Да, отключить», при отмене назад на «⋯», после отключения на заголовок", async () => {
    await show({ ...baseMe, site: { ...site, metrika_counter_id: "111" } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    const m = within(card("metrika"));
    await menuPick("metrika", "Отключить");
    expect(document.activeElement).toBe(m.getByRole("button", { name: "Да, отключить" }));
    await userEvent.click(m.getByRole("button", { name: "Отмена" }));
    expect(document.activeElement).toBe(m.getByRole("button", { name: "Еще: Яндекс Метрика" }));
    await menuPick("metrika", "Отключить");
    await userEvent.click(m.getByRole("button", { name: "Да, отключить" }));
    await waitFor(() => expect(document.activeElement).toBe(m.getByRole("heading", { name: "Яндекс Метрика" })));
  });

  it("«нужно действие»: «Отключить» нет, исправление одно", async () => {
    await show({ ...baseMe, connections: [{ ...ya, status: "action_required" }], site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: "111", webmaster_host_id: null } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(within(card("metrika")).getByText("Нужно действие")).toBeTruthy();
    expect(within(card("metrika")).queryByRole("button", { name: /^Еще: / })).toBeNull(); // «Отключить» при «нужно действие» не предлагаем
    expect(within(card("metrika")).queryByRole("button", { name: "Подключить Яндекс" })).toBeNull();
    expect(within(card("metrika")).getByRole("link", { name: "Исправить" })).toBeTruthy();
  });

  it("отключение само снимает устаревшую пометку «пропущено» (счетчик выбрали в другом браузере)", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["metrika"]');
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: "111", webmaster_host_id: null } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    const m = within(card("metrika"));
    await menuPick("metrika", "Отключить");
    await userEvent.click(m.getByRole("button", { name: "Да, отключить" }));
    await waitFor(() => expect(m.getByText("В процессе")).toBeTruthy());
    expect(m.queryByText("Пропущено")).toBeNull();
    expect(window.localStorage.getItem("echo.connections.skipped.v1:c1")).toBe("[]");
  });

  it("сбой ответа о доступе WordPress: «нет данных» и кнопка «Повторить», повтор запрашивает снова", async () => {
    const getWordPressAccess = vi.fn().mockRejectedValueOnce(new Error("500")).mockResolvedValue({ status: "connected" });
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } }, "/connect", { getWordPressAccess });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await waitFor(() => expect(within(card("access")).getByText("Нет данных")).toBeTruthy());
    await userEvent.click(within(card("access")).getByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(within(card("access")).getByText("Подключено")).toBeTruthy());
    expect(getWordPressAccess).toHaveBeenCalledTimes(2);
    expect(within(card("access")).queryByRole("button", { name: "Повторить" })).toBeNull();
  });

  it("сбой ответа о блоге: тоже есть «Повторить»", async () => {
    const getBlog = vi.fn().mockRejectedValueOnce(new Error("500")).mockResolvedValue({ configured: false, state: "not_configured", host: null });
    await show({ ...baseMe, site: { url: "https://x.example", engine: "tilda", blog_place: "subdomain", metrika_counter_id: null, webmaster_host_id: null } }, "/connect", { getBlog });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await userEvent.click(await within(card("blog")).findByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(within(card("blog")).getByText("Не подключено")).toBeTruthy());
  });
  it("Яндекс без Метрики и Вебмастера: обе пропущены, доступ к Яндексу тоже отложен и не держит текущий шаг", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["metrika","webmaster"]');
    await show({ ...baseMe, connections: [], site });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(card("yandex").dataset.state).toBe("skipped");
    await waitFor(() => expect(card("access").classList.contains("is-open")).toBe(true));
    expect(primaries()).toHaveLength(1);
  });

  it("Ошибка Яндекса в сводке одно действие, а не три", async () => {
    await show({ ...baseMe, connections: [{ ...ya, status: "revoked" }], site: { ...site, metrika_counter_id: "111", webmaster_host_id: "https:ventprom.example:443" } });
    expect(await screen.findByRole("heading", { name: "Нужно действие: 1", level: 2 })).toBeTruthy();
    expect(card("yandex").classList.contains("is-open")).toBe(true);
  });

  it("Тильда: блог подтвержден, строки «Доступ» нет, сводка «Все подключено»", async () => {
    await show({ ...baseMe, site: { ...site, engine: "tilda", blog_place: "subdomain", metrika_counter_id: "111", webmaster_host_id: "https:ventprom.example:443" } }, "/connect", {
      getBlog: vi.fn().mockResolvedValue({ configured: true, state: "ready", host: "blog.ventprom.example" }),
    });
    expect(await screen.findByRole("heading", { name: /^Все подключено/, level: 2 })).toBeTruthy();
    expect(card("access")).toBeNull();
    expect(within(card("blog")).getByText("Подключено")).toBeTruthy();
    expect(primaries()).toHaveLength(0);
  });

  it("раздел сайта (настроено, не подключено): строка не раскрыта как текущий шаг, синей кнопки нет, сводка «Шаги пройдены» (решение 804)", async () => {
    await show({ ...baseMe, site: { ...site, engine: "tilda", blog_place: "path", blog_url: "https://ventprom.example/blog/", metrika_counter_id: "111", webmaster_host_id: "https:ventprom.example:443" } }, "/connect", {
      getBlog: vi.fn().mockResolvedValue({ configured: false, state: "not_configured", host: null }),
    });
    expect(await screen.findByRole("heading", { name: /^Шаги пройдены, настроено: 1/, level: 2 })).toBeTruthy();
    expect(within(card("blog")).getByText("Настроено")).toBeTruthy();
    expect(within(card("blog")).queryByText("Подключено")).toBeNull();
    expect(card("blog").classList.contains("is-open")).toBe(false);
    expect(primaries()).toHaveLength(0);
  });

  it("Тильда: синяя кнопка раскрытой строки блога ведет в помощник на шаге «Доступ», а не на step=blog", async () => {
    await show({ ...baseMe, site: { ...site, engine: "tilda", blog_place: "subdomain", metrika_counter_id: "111", webmaster_host_id: "h" } }, "/connect", { getBlog: vi.fn().mockResolvedValue({ configured: false, state: "not_configured", host: null }) });
    await waitFor(() => expect(card("blog").classList.contains("is-open")).toBe(true));
    expect(within(card("blog")).getByRole("link", { name: "Подключить" }).getAttribute("href")).toBe("/connect?step=access&guided=1");
  });

  it("Тильда: кнопка строки блога ведет на шаг «Доступ» (там блог), а не в настройки", async () => {
    await show({ ...baseMe, site: { ...site, engine: "tilda", blog_place: "subdomain" } }, "/connect", { getBlog: vi.fn().mockResolvedValue({ configured: false, state: "not_configured", host: null }) });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await waitFor(() => expect(within(card("blog")).getByText("Не подключено")).toBeTruthy());
    expect(card("blog").querySelector("a[href^='/connect?step=access']")).toBeTruthy();
    expect(card("blog").querySelector("a[href='/settings']")).toBeNull();
  });

  it("пока открыто подтверждение отключения, кнопки «⋯» нет, а не пустое меню", async () => {
    await show({ ...baseMe, site: { ...site, metrika_counter_id: "111" } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await menuPick("metrika", "Отключить");
    await within(card("metrika")).findByRole("button", { name: "Да, отключить" });
    expect(within(card("metrika")).queryByRole("button", { name: /^Еще: / })).toBeNull();
    expect(screen.queryByRole("menu")).toBeNull();
    await userEvent.click(within(card("metrika")).getByRole("button", { name: "Отмена" }));
    expect(within(card("metrika")).getByRole("button", { name: /^Еще: / })).toBeTruthy();
  });

  it("у меню есть имя, Tab закрывает его и оставляет фокус на «⋯»", async () => {
    await show({ ...baseMe, site: { ...site, metrika_counter_id: "111" } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    const more = within(card("metrika")).getByRole("button", { name: /^Еще: / });
    await userEvent.click(more);
    expect(screen.getByRole("menu", { name: /^Действия: / })).toBeTruthy();
    await userEvent.keyboard("{End}");
    expect(document.activeElement?.getAttribute("role")).toBe("menuitem");
    await userEvent.keyboard("{Tab}");
    expect(screen.queryByRole("menu")).toBeNull();
    expect(document.activeElement).not.toBe(document.body);
    expect(document.activeElement?.getAttribute("role")).not.toBe("menuitem");
  });
});

describe("«Подключения» глазами сотрудника (Issue #1316)", () => {
  const staff: Me = { ...baseMe, platform_role: "admin", site };
  const order = () => [...document.querySelectorAll(".cx-wrap > *")].map((el) => (el.matches("details") ? el.querySelector("b") : el.querySelector("h2, h3"))?.textContent);
  const days = { getMetricPeriods: vi.fn(async (source: string) => ({ source, days: [{ day: "2026-12-01", state: "ok", values: null }] })) };

  it("пока Яндекс не подключен, первой стоит ссылка клиенту, а «Данные по дням» свернуты внизу", async () => {
    await show({ ...staff, connections: [] }, "/connect", days);
    expect(order()[0]).toBe("Запросить доступы у клиента");
    expect(order().at(-1)).toBe("Данные по дням");
    // синяя кнопка подключила бы сотруднику его собственный Яндекс
    const own = within(card("yandex")).getByRole("button", { name: /Подключить/ });
    expect(own.classList.contains("primary")).toBe(false);
    const folded = screen.getByText("Данные по дням").closest("details")!;
    expect(folded.open).toBe(false);
    expect(within(folded).getByText("Яндекс Метрика: 1 из 1, Яндекс Вебмастер: 1 из 1")).toBeTruthy();
  });

  it("клиент подтвердил доступ, пока экран открыт: карточка со ссылкой остается на месте", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let current: Me = { ...staff, connections: [] };
      let yandex = "pending";
      await show(current, "/connect", {
        me: vi.fn(async () => current),
        getAccessLink: vi.fn(async () => ({ active: true, domain: "ventprom.example", yandex, google: "pending", expires_at: "2030-01-01T00:00:00Z" })),
      });
      current = { ...current, connections: [ya] };
      yandex = "connected";
      await act(async () => { await vi.advanceTimersByTimeAsync(16000); });
      await waitFor(() => expect(within(card("yandex")).getByText("Подключено")).toBeTruthy());
      expect(order()[0]).toBe("Запросить доступы у клиента");
    } finally {
      vi.useRealTimers();
    }
  });

  it("просьба проверить допуск сайта в ответы ИИ стоит под Google и больше нигде (Issue #1670)", async () => {
    const google: Connection = { provider: "google", status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"], updated_at: null };
    await show({ ...staff, connections: [ya, google], google_available: true, site: { ...site, gsc_site_url: "sc-domain:ventprom.example" } }, "/connect", days);
    await waitFor(() => expect(card("google").querySelector('[data-note="google-ai"]')).toBeTruthy());
    expect(document.querySelectorAll('[data-note="google-ai"]')).toHaveLength(1);
  });

  it("с подключенным Яндексом первым стоит список; у клиента порядок прежний", async () => {
    await show(staff, "/connect", days);
    days.getMetricPeriods.mockClear();
    expect(order()[0]).toBe("Что подключено");
    expect(screen.queryByText(/Основные пароли мы не просим/)).toBeNull();
    document.body.innerHTML = "";
    await show({ ...staff, platform_role: "client", connections: [] }, "/connect", days);
    expect(order()[0]).toMatch(/Подключ/);
    expect(screen.getByText(/Основные пароли мы не просим/)).toBeTruthy();
    expect(document.querySelector("details.cx-days")).toBeNull();
    expect(days.getMetricPeriods).not.toHaveBeenCalled();
    expect(order()).not.toContain("Запросить доступы у клиента");
    expect(order()).not.toContain("Данные по дням");
  });

  describe("одно дело на сейчас (№1206, замечания 16 и 24)", () => {
    const row = (code: string, group = "act", reason: string | null = null) => ({ id: "c1", group, next: { code, who: "me", reason, count: null, date: null }, package: null, visits: null, services: {}, report: null, articles: { published: 0, in_review: 0 } });
    const mine: Me = { ...staff, projects: [{ id: "c1", name: "ВентПром", role: "owner", site_url: site.url }] } as Me;
    const setupView = { site: site.url, host: "ventprom.example", status: "active", busy: false, held: false, yandex: true, channel: "wordpress", consent: { at: null, version: "1", actions: [], source: "owner" }, offer: { version: "1", actions: [] }, steps: {}, values: {}, journal: [], checked_at: null, next_at: null, deadline_at: null, needs: [{ code: "check_account", reason: null, counters: [], url: null, connected: false, link: true }] };
    const primaries = () => [...document.querySelectorAll(".cx-wrap .btn.primary")].filter((x) => !x.closest("[hidden]")).map((x) => x.textContent);

    it("сверху шаг «Моих сайтов» с одной кнопкой, в списке синих кнопок нет", async () => {
      const siteSummary = vi.fn(async () => row("fill_company"));
      await show(mine, "/connect", { ...days, siteSummary });
      await waitFor(() => expect(order()[0]).toBe("Что сделать сейчас"));
      expect(siteSummary).toHaveBeenCalledWith("c1");
      expect(screen.getByText("Не заполнены сведения о компании")).toBeTruthy();
      expect(primaries()).toEqual(["Заполнить"]);
      expect(document.querySelector(".cx-list .is-open")).toBeNull();
    });

    it("дело делают в «Настройке сайта»: первой стоит она сама, второй плашки о том же нет", async () => {
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => row("site_setup", "act", "check_account")), getSiteSetup: vi.fn(async () => setupView), sitePluginUrl: () => "#" });
      await waitFor(() => expect(order()[0]).toBe("Настройка сайта"));
      expect(document.querySelector("[data-next-step]")).toBeNull();
      expect(primaries()).toEqual(["Это аккаунт клиента"]);
    });

    it("дело сделать ссылку клиенту: ее кнопка единственная синяя", async () => {
      await show({ ...mine, connections: [] }, "/connect", { ...days, siteSummary: vi.fn(async () => row("ask_access")) });
      await waitFor(() => expect(primaries()).toEqual(["Запросить доступы"]));
      expect(order()[0]).toBe("Запросить доступы у клиента");
      expect(document.querySelector("[data-next-step]")).toBeNull();
    });

    it.each([["wait_merge", "wait", null], ["wait_access", "wait", "waiting"], ["wait_helper", "wait", null]])("%s: дело не за сотрудником, кнопка не синяя", async (code, group, reason) => {
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => row(code, group, reason)) });
      await screen.findAllByText(/Сейчас от вас ничего не нужно|Запросить доступы у клиента/);
      await waitFor(() => expect(document.querySelector(".cx-list .is-open")).toBeNull());
      expect(screen.queryByText("Что сделать сейчас")).toBeNull();
      expect(primaries()).toEqual([]);
    });

    it("работы остановлены: так и пишем, а не «ничего не нужно»", async () => {
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => row("suspended", "stopped")) });
      await waitFor(() => expect(order()[0]).toBe("Работы остановлены"));
      expect(primaries()).toEqual([]);
    });

    it.each(["ok", "scheduled"])("подключение сломалось (%s): шаг назван делом", async (code) => {
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => ({ ...row(code, "run"), services: { telegram: "act" } })) });
      await waitFor(() => expect(order()[0]).toBe("Что сделать сейчас"));
      expect(primaries()).toEqual(["Проверить"]);
    });

    it("ждем вход клиента, а Google сломан: дело названо сверху, кнопка ссылки не синяя", async () => {
      await show({ ...mine, connections: [] }, "/connect", { ...days, siteSummary: vi.fn(async () => ({ ...row("wait_access", "wait", "waiting"), services: { yandex: "act", google: "act" } })) });
      await waitFor(() => expect(order()[0]).toBe("Что сделать сейчас"));
      expect(primaries()).toEqual(["Проверить"]);
    });

    it.each([["ask_access", true], ["ask_access_again", true], ["wait_access", false], ["site_setup", false]] as const)("подзаголовок просит отправить ссылку, только пока ее не отправили (%s)", async (code, asks) => {
      await show({ ...mine, connections: [] }, "/connect", { ...days, siteSummary: vi.fn(async () => row(code, code === "wait_access" ? "wait" : "act", code === "wait_access" ? "waiting" : null)) });
      await waitFor(() => expect(order().length).toBeGreaterThan(1));
      await waitFor(() => expect(document.querySelector(".cx-wrap, main, body")?.textContent?.includes("Отправьте клиенту одну ссылку. Когда он")).toBe(asks));
    });

    it("сводка не прочиталась: подзаголовок по-прежнему просит отправить ссылку", async () => {
      await show({ ...mine, connections: [] }, "/connect", { ...days, siteSummary: vi.fn().mockRejectedValue(new Error("нет связи")) });
      expect(await screen.findByText(/Отправьте клиенту одну ссылку\. Когда он/)).toBeTruthy();
    });

    it("сводка зависла: через восемь секунд экран работает без нее", async () => {
      vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"], shouldAdvanceTime: true });
      try {
        await show({ ...mine, connections: [] }, "/connect", { ...days, siteSummary: vi.fn(() => new Promise(() => {})) });
        expect(screen.queryByText(/Отправьте клиенту одну ссылку\. Когда он/)).toBeNull();
        await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
        expect(screen.getByText(/Отправьте клиенту одну ссылку\. Когда он/)).toBeTruthy();
      } finally {
        vi.useRealTimers();
      }
    });

    it("клиент подтвердил доступ, пока экран открыт: карточка настройки не первая, синяя кнопка одна, у плашки сверху", async () => {
      await show({ ...mine, connections: [] }, "/connect", { ...days, siteSummary: vi.fn(async () => row("site_setup", "act", "check_account")), getSiteSetup: vi.fn(async () => setupView), sitePluginUrl: () => "#" });
      await screen.findByRole("button", { name: "Это аккаунт клиента" });
      await waitFor(() => expect(primaries()).toEqual(["Что сделать"]));
    });

    it.each([["install_plugin", /Скачать плагин/], ["site_closed", /Проверить/]])("шаг не про настройку (%s): главная кнопка идущей настройки не синяя", async (code, button) => {
      const needs = [{ code, reason: null, counters: [], url: null, connected: false, link: false }];
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => row("fill_company")), getSiteSetup: vi.fn(async () => ({ ...setupView, needs })), sitePluginUrl: () => "#" });
      await waitFor(() => expect([...document.querySelectorAll("#site-setup .btn")].some((x) => button.test(x.textContent ?? ""))).toBe(true));
      await waitFor(() => expect(primaries()).toEqual(["Заполнить"]));
    });

    it.each([[{ need: "check_account" }, "Да, это аккаунт клиента"], [{ need: "install_code", tag: '<meta name="google-site-verification" content="abcdefghijklmnop" />' }, "Код вставлен, проверить"], [{ need: "reconnect" }, "Подключить Google заново"], [{ status: "off", can_start: true }, "Добавить"]])("«Сайт в Google» не спорит с делом сверху: %o", async (over, button) => {
      const google = { provider: "google", status: "connected", scopes: [], updated_at: null, services: { gsc: true, ga4: true } };
      const getGoogleSiteAdd = vi.fn(async () => ({ status: "active", need: null, busy: false, can_start: false, tag: null, site: site.url, channel: "tilda", by_link: false, version: "v1", checked_at: null, ...over }));
      await show({ ...mine, site: { ...site, gsc_site_url: null }, google_available: true, google_site_add: true, connections: [...mine.connections, google] } as Me, "/connect", { ...days, siteSummary: vi.fn(async () => row("fill_company")), getGoogleSiteAdd });
      await screen.findByRole("button", { name: button });
      await waitFor(() => expect(primaries()).toEqual(["Заполнить"]));
    });

    it("ждем код Google: строка Google повторяет шаг карточки, а не зовет выбирать сайт (№1206, замечание 53)", async () => {
      const google = { provider: "google", status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters"], updated_at: null, services: { gsc: true, ga4: true } };
      const getGoogleSiteAdd = vi.fn(async () => ({ status: "active", need: "install_code", busy: false, can_start: false, tag: '<meta name="google-site-verification" content="abcdefghijklmnop" />', site: site.url, channel: "tilda", by_link: false, version: "v1", checked_at: null }));
      await show({ ...mine, site: { ...site, gsc_site_url: null }, google_available: true, google_site_add: true, connections: [...mine.connections, google] } as Me, "/connect", { ...days, siteSummary: vi.fn(async () => row("fill_company")), getGoogleSiteAdd });
      await waitFor(() => expect(document.querySelector('[data-service="google"]')?.textContent).toContain("Поставьте код Google на сайт"));
      expect(document.body.textContent).not.toContain("осталось выбрать сайт Search Console");
    });

    it("ответ о прежнем или чужом сайте не показываем", async () => {
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => ({ ...row("fill_company"), id: "c2" })) });
      await waitFor(() => expect(document.querySelector(".cx-list .is-open")).toBeTruthy());
      expect(screen.queryByText("Не заполнены сведения о компании")).toBeNull();
    });

    it("шаг не про настройку: кнопка запуска настройки не спорит с ним", async () => {
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => row("fill_company")), getSiteSetup: vi.fn(async () => ({ ...setupView, status: "off", consent: null, needs: [], can: true })), sitePluginUrl: () => "#" });
      await screen.findByRole("button", { name: /настроить сайт|Настроить/i });
      expect(primaries()).toEqual(["Заполнить"]);
    });

    it("сводка читается один раз, пока карточки грузятся; сбой повторного чтения шаг не стирает", async () => {
      const siteSummary = vi.fn().mockResolvedValueOnce(row("fill_company")).mockRejectedValue(new Error("сбой"));
      await show(mine, "/connect", { ...days, siteSummary, getSiteSetup: vi.fn(() => new Promise((done) => setTimeout(() => done(setupView), 60))), sitePluginUrl: () => "#" });
      await screen.findByText("Проверьте, что доступ дал клиент");
      expect(siteSummary).toHaveBeenCalledTimes(1);
      act(() => setupChanged("invite"));
      await waitFor(() => expect(siteSummary).toHaveBeenCalledTimes(2));
      expect(screen.getByText("Не заполнены сведения о компании")).toBeTruthy();
    });

    it("ход настройки не прочитан: шаг назван сверху, а не спрятан в карточке со сбоем", async () => {
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => row("site_setup", "act", "check_account")), getSiteSetup: vi.fn().mockRejectedValue(new Error("сбой")), sitePluginUrl: () => "#" });
      await waitFor(() => expect(document.querySelector("[data-next-step]")).toBeTruthy());
    });

    it("ничего не нужно: так и пишем, без кнопки; ответа нет: первый неподключенный раскрыт, как раньше", async () => {
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => row("setup_running", "run")) });
      await waitFor(() => expect(order()[0]).toBe("Сейчас от вас ничего не нужно"));
      expect(primaries()).toEqual([]);
      cleanup();
      await show(mine, "/connect", { ...days, siteSummary: vi.fn().mockRejectedValue(new Error("сбой")) });
      await waitFor(() => expect(document.querySelector(".cx-list .is-open")).toBeTruthy());
      expect(document.querySelector("[data-next-step]")).toBeNull();
    });

    it("клиенту сводка не запрашивается, экран прежний", async () => {
      const siteSummary = vi.fn();
      await show({ ...mine, platform_role: "client" }, "/connect", { ...days, siteSummary });
      expect(order()[0]).toMatch(/^Подключено/);
      expect(siteSummary).not.toHaveBeenCalled();
      // каналы отдельным блоком строк: в счет «Подключено N из M» они не входят
      expect(card("telegram").closest("section")!.querySelector("h2")!.textContent).toBe("Анонсы и отчет");
    });

    const tgState = (over: object) => vi.fn().mockResolvedValue({ status: "active", reason: null, bot: "echo_ai_bot", add_url: null, channel: "kuhni", channel_title: "Кухни", checked_at: null, pending: null, autopost: true, autopost_version: "1", site: null, consent_version: "", problem: null, ...over });
    const found = { state: "found", expires_at: "2099-01-01T00:00:00Z", found_at: "2026-12-24T10:00:00Z", channel: "kuhni", channel_title: "Кухни", site: null };
    it.each([
      ["анонсы идут", {}, "Включено", "Кухни (@kuhni)", false],
      ["анонсы выключены", { autopost: false }, "На паузе", "Кухни (@kuhni)", false],
      ["бот потерял право", { status: "needs_action", reason: "no_post_right" }, "Нужно действие", "Кухни (@kuhni)", true],
      ["канал нашли, ждем ответа", { status: "none", channel: null, channel_title: null, pending: found }, "Нужно действие", "Нашли канал, ответьте, ваш ли он", true],
      ["отключен с причиной", { status: "none", channel: null, channel_title: null, reason: "bot_removed" }, "Не подключено", "Анонсы статей, по желанию", true],
      ["отключил сам клиент", { status: "none", channel: null, channel_title: null, reason: "client" }, "Не подключено", "Анонсы статей, по желанию", false],
    ])("строка канала говорит правду, вопрос и причину клиент видит сразу: %s", async (_name, over, badge, note, opened) => {
      for (const who of ["client", mine.platform_role] as const) {
        await show({ ...mine, platform_role: who }, "/connect", { ...days, siteSummary: vi.fn(async () => row("ok", "run")), getTelegramAccess: tgState(over) });
        const line = card("telegram");
        await waitFor(() => expect(line.querySelector(":scope > .badge, :scope > .cx-switch")!.textContent).toBe(badge));
        expect(line.querySelector(".cx-note")!.textContent).toBe(note);
        expect(line.querySelector<HTMLElement>("#b-telegram")!.hidden).toBe(!(opened && who === "client"));
        if (who !== "client") expect(within(line).getByRole("button", { name: "Telegram-канал: открыть" }).textContent).toBe(badge === "Не подключено" ? "Подключить" : "Открыть");
        cleanup();
      }
    });

    it("канал не загрузился: клиент сразу видит ошибку и «Повторить», строка сотрудника свернута", async () => {
      for (const who of ["client", mine.platform_role] as const) {
        await show({ ...mine, platform_role: who }, "/connect", { ...days, siteSummary: vi.fn(async () => row("ok", "run")), getTelegramAccess: vi.fn().mockRejectedValue(new Error("сбой")) });
        await waitFor(() => expect(card("telegram").querySelector(".badge")!.textContent).toBe("Нет данных"));
        expect(card("telegram").querySelector<HTMLElement>("#b-telegram")!.hidden).toBe(who !== "client");
        expect(card("telegram").textContent).toContain("Повторить");
        cleanup();
      }
    });

    it("название подключенного канала в свернутой строке ведет на канал, без открытого адреса это просто текст", async () => {
      const vk = (group_url: string | null) => vi.fn().mockResolvedValue({ status: "active", reason: null, group: "Кухни", group_url, checked_at: null, autopost: true, available: true, consent_version: "", problem: null });
      const link = (id: string) => card(id).querySelector<HTMLAnchorElement>(".cx-note a");
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => row("ok", "run")), getTelegramAccess: tgState({}), getVkAccess: vk("https://vk.ru/club1") });
      await waitFor(() => expect(link("telegram")?.getAttribute("href")).toBe("https://t.me/kuhni"));
      expect(link("vk")?.getAttribute("href")).toBe("https://vk.ru/club1");
      expect(link("vk")?.getAttribute("rel")).toContain("noopener");
      cleanup();
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => row("ok", "run")), getTelegramAccess: tgState({ channel: null }), getVkAccess: vk(null) });
      await waitFor(() => expect(card("telegram").querySelector(".cx-note")!.textContent).toBe("Кухни"));
      await waitFor(() => expect(card("vk").querySelector(".cx-note")!.textContent).toBe("Кухни"));
      expect(link("telegram")).toBeNull();
      expect(link("vk")).toBeNull();
    });

    it.each([
      ["telegram", "Telegram-канал: анонсы"],
      ["vk", "Сообщество ВКонтакте: анонсы"],
    ] as const)("%s: анонсы ставят на паузу и включают прямо в строке, не открывая ее", async (id, name) => {
      const tg = { status: "active", reason: null, bot: "echo_ai_bot", add_url: "https://t.me/x", channel: "kuhni", channel_title: "Кухни", checked_at: null, autopost: true, autopost_version: "v1", consent_version: "", problem: null, pending: null };
      const vk = { status: "active", reason: null, group: "Кухни", group_url: null, checked_at: null, autopost: true, available: true, consent_version: "", problem: null };
      const setTelegramAutopost = vi.fn(async (autopost: boolean) => ({ ...tg, autopost })), setVkAutopost = vi.fn(async (autopost: boolean) => ({ ...vk, autopost }));
      await show(mine, "/connect", {
        ...days, siteSummary: vi.fn(async () => row("ok", "run")), getTelegramAccess: vi.fn().mockResolvedValue(tg), getVkAccess: vi.fn().mockResolvedValue(vk), setTelegramAutopost, setVkAutopost,
        getDzenAccess: vi.fn().mockResolvedValue({ url: "https://dzen.ru/kuhni", telegram: "kuhni", setup: { site: null, via: null, tag: null, tag_seen_at: null, site_confirmed: false, subscribers: null, status: null, status_at: null } }),
      });
      const line = card(id), save = id === "vk" ? setVkAutopost : setTelegramAutopost;
      const toggle = await within(line).findByRole("switch", { name });
      expect([toggle.getAttribute("aria-checked"), toggle.textContent]).toEqual(["true", "Включено"]);
      await userEvent.click(toggle);
      await waitFor(() => expect(within(line).getByRole("switch").textContent).toBe("На паузе"));
      expect(save.mock.calls[0][0]).toBe(false);
      expect(line.querySelector<HTMLElement>(`#b-${id}`)!.hidden).toBe(true);
      // Дзен берет посты из Telegram: своего выключателя у него нет, пауза видна и там
      expect(within(card("dzen")).queryByRole("switch")).toBeNull();
      expect(card("dzen").querySelector(".badge")!.textContent).toBe(id === "telegram" ? "На паузе" : "Адрес указан");
      await userEvent.click(within(line).getByRole("switch"));
      await waitFor(() => expect(within(line).getByRole("switch").textContent).toBe("Включено"));
      expect(save.mock.calls[1][0]).toBe(true);
    });

    it("Дзен принял ленту: пауза Telegram его не касается", async () => {
      const tg = { status: "active", reason: null, bot: "echo_ai_bot", add_url: "https://t.me/x", channel: "kuhni", channel_title: "Кухни", checked_at: null, autopost: false, autopost_version: "v1", consent_version: "", problem: null, pending: null };
      await show(mine, "/connect", {
        ...days, siteSummary: vi.fn(async () => row("ok", "run")), getTelegramAccess: vi.fn().mockResolvedValue(tg),
        getDzenFeed: vi.fn().mockRejectedValue(new ApiRequestError("busy", 503)),
        getDzenAccess: vi.fn().mockResolvedValue({ url: "https://dzen.ru/kuhni", telegram: "kuhni", setup: { site: "kuhni.ru", via: "blog", tag: null, tag_seen_at: null, site_confirmed: true, subscribers: 10, status: "accepted", status_at: "2026-12-30T10:00:00Z" } }),
      });
      await waitFor(() => expect(card("dzen").querySelector(".badge")!.textContent).toBe("Статьи лентой"));
      expect(card("telegram").querySelector(".cx-switch")!.textContent).toBe("На паузе");
    });

    it.each([
      ["dzen_tag", "Метатег стоит на сайте, нажмите «Проверить» в Студии Дзена"],
      ["dzen_ready", "Лента готова, можно подать заявку"],
      ["dzen_down", "Лента на сайте не открывается больше суток"],
    ])("Дзену нужен шаг клиента (%s): строка говорит, какой", async (ask, text) => {
      await show(mine, "/connect", {
        ...days, siteSummary: vi.fn(async () => row("ok", "run")), getDzenFeed: vi.fn().mockRejectedValue(new ApiRequestError("busy", 503)),
        getDzenAccess: vi.fn().mockResolvedValue({ url: "https://dzen.ru/kuhni", telegram: null, setup: { site: "kuhni.ru", via: "blog", tag: null, tag_seen_at: null, site_confirmed: true, subscribers: 10, status: null, status_at: null, ask } }),
      });
      await waitFor(() => expect(card("dzen").querySelector(".badge")!.textContent).toBe("Нужно действие"));
      expect(card("dzen").querySelector(".cx-note")!.textContent).toBe(text);
    });

    it("отказ сервера: выключатель остается как был, причину видно и при свернутой строке; в поддержке выключателя нет", async () => {
      const vk = { status: "active", reason: null, group: "Кухни", group_url: null, checked_at: null, autopost: true, available: true, consent_version: "", problem: null };
      const setVkAutopost = vi.fn().mockRejectedValue(new ApiRequestError("server_error", 500));
      const over = { ...days, siteSummary: vi.fn(async () => row("ok", "run")), getVkAccess: vi.fn().mockResolvedValue(vk), setVkAutopost };
      render(<ToastHost />);
      await show(mine, "/connect", over);
      await userEvent.click(await within(card("vk")).findByRole("switch"));
      const said = await screen.findAllByText("Не получилось. Повторите позже.");
      expect(said.some((e) => !card("vk").contains(e))).toBe(true);
      expect(within(card("vk")).getByRole("switch").getAttribute("aria-checked")).toBe("true");
      cleanup();
      await show({ ...mine, support: { expires_at: "2026-12-28T13:00:00Z" } }, "/connect", { ...over, getVkAccess: vi.fn().mockResolvedValue({ ...vk, autopost: false }) });
      await waitFor(() => expect(card("vk").querySelector(":scope > .badge")!.textContent).toBe("На паузе"));
      expect(within(card("vk")).queryByRole("switch")).toBeNull();
    });

    it("Дзен: адрес канала сохраняется, строка ведет на канал и не говорит «Подключено»", async () => {
      const url = "https://dzen.ru/kuhni";
      const setup = { site: "blog.kuhni.ru", via: "blog", tag: null, tag_seen_at: null, site_confirmed: false, subscribers: null, status: null, status_at: null };
      const saveDzenAccess = vi.fn().mockRejectedValueOnce(new ApiRequestError("bad_url", 422)).mockResolvedValue({ url, telegram: "kuhni", setup });
      const removeDzenAccess = vi.fn().mockResolvedValue({ url: null, telegram: "kuhni", setup });
      await show(mine, "/connect#dzen", { ...days, siteSummary: vi.fn(async () => row("ok", "run")), getDzenAccess: vi.fn().mockResolvedValue({ url: null, telegram: null, setup }), saveDzenAccess, removeDzenAccess });
      const line = card("dzen");
      expect(await within(line).findByText(/Сначала подключите открытый Telegram-канал/)).toBeTruthy();
      expect(line.querySelector(".badge")!.textContent).toBe("Не подключено");
      await userEvent.type(within(line).getByLabelText("Адрес канала в Дзене"), "dzen.ru/a/1");
      await userEvent.click(within(line).getByRole("button", { name: "Сохранить адрес" }));
      expect(await within(line).findByText(/Ссылка на статью не подойдет/)).toBeTruthy();
      await userEvent.click(within(line).getByRole("button", { name: "Сохранить адрес" }));
      await waitFor(() => expect(line.querySelector(".cx-note a")?.getAttribute("href")).toBe(url));
      expect(line.querySelector(".badge")!.textContent).toBe("Адрес указан");
      expect(within(line).queryByText(/Сначала подключите открытый/)).toBeNull();
      await userEvent.click(within(line).getByRole("button", { name: "Убрать адрес" }));
      await waitFor(() => expect(line.querySelector(".badge")!.textContent).toBe("Не подключено"));
    });

    it("ВКонтакте: выключенные анонсы и потерянный доступ видны в строке", async () => {
      const vk = (over: object) => vi.fn().mockResolvedValue({ status: "active", reason: null, group: "Кухни", group_url: null, checked_at: null, autopost: true, available: true, consent_version: "", problem: null, ...over });
      const client = { ...mine, platform_role: "client" as const };
      await show(client, "/connect", { ...days, getVkAccess: vk({ autopost: false }) });
      await waitFor(() => expect(within(card("vk")).getByRole("switch").textContent).toBe("На паузе"));
      expect(card("vk").querySelector<HTMLElement>("#b-vk")!.hidden).toBe(true);
      cleanup();
      await show(client, "/connect", { ...days, getVkAccess: vk({ status: "needs_action", reason: "token_invalid" }) });
      await waitFor(() => expect(card("vk").querySelector(".badge")!.textContent).toBe("Нужно действие"));
      expect(card("vk").querySelector<HTMLElement>("#b-vk")!.hidden).toBe(false);
      expect(card("vk").querySelector(".cx-ico")!.className).toContain("warn");
      cleanup();
      // не подключен: «анонсы выключены» не говорим
      await show(client, "/connect", { ...days, getVkAccess: vk({ status: "none", group: null, autopost: false }) });
      await waitFor(() => expect(card("vk").querySelector(".badge")!.textContent).toBe("Не подключено"));
      expect(within(card("vk")).getByRole("button", { name: "Сообщество ВКонтакте: открыть" }).textContent).toBe("Подключить");
      expect(card("vk").hidden).toBe(false);
      cleanup();
      // новые подключения закрыты: пустой строки нет
      await show(client, "/connect", { ...days, getVkAccess: vk({ status: "none", group: null, autopost: false, available: false }) });
      await waitFor(() => expect(card("vk").hidden).toBe(true));
    });

    it("Telegram и ВКонтакте строками того же списка: состояние видно свернутым, карточка раскрывается на месте и по ссылке", async () => {
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => row("ok", "run")) });
      const tg = card("telegram");
      await waitFor(() => expect(within(tg).getByText("Не подключено")).toBeTruthy());
      expect(tg.querySelector<HTMLElement>("#b-telegram")!.hidden).toBe(true);
      await userEvent.click(within(tg).getByRole("button", { name: "Telegram-канал: открыть" }));
      expect(tg.querySelector<HTMLElement>("#b-telegram")!.hidden).toBe(false);
      cleanup();
      await show(mine, "/connect#vk", { ...days, siteSummary: vi.fn(async () => row("ok", "run")) });
      await waitFor(() => expect(card("vk").querySelector<HTMLElement>("#b-vk")!.hidden).toBe(false));
    });

    const groups = (...chats: object[]) => vi.fn(async () => ({ week_start: "2026-12-14", week_end: "2026-12-20", waiting: null, bot: true, lines: ["Echo AI: отчет за неделю", "Сайт: example.ru", "Визиты: 5"], chats }));
    const chat = (over: object) => ({ id: "c1", type: "group", title: "Кухни", weekly: true, state: "active", sent: null, ...over });

    it("группа для отчета стоит рядом с каналом: подключается здесь же, числа недели не повторяются", async () => {
      const siteReport = groups(), connectReportGroup = vi.fn(async () => ({ id: "k1", link: "https://t.me/echo_ai_bot?startgroup=k", expires_at: "2026-12-24T13:00:00Z" }));
      await show(mine, "/connect#report-group", { ...days, siteSummary: vi.fn(async () => row("ok", "run")), siteReport, connectReportGroup, reportGroupState: vi.fn(async () => ({ state: "waiting", chat: null })) });
      expect([...document.querySelectorAll("[data-service]")].map((e) => e.getAttribute("data-service")).slice(-5)).toEqual(["telegram", "report-group", "vk", "threads", "dzen"]);
      const line = card("report-group");
      await waitFor(() => expect(within(line).getByText("Не подключено")).toBeTruthy());
      expect(within(line).getByText("Отчеты клиенту за неделю и месяц, по желанию")).toBeTruthy();
      expect(line.querySelector<HTMLElement>("#b-report-group")!.hidden).toBe(false);
      expect(within(line).queryByText("Визиты: 5")).toBeNull(); // отправлять пока некуда
      expect(within(line).queryByRole("button", { name: "Скачать PDF" })).toBeNull();
      expect(within(line).queryByRole("button", { name: "Закрыть" })).toBeNull();
      await userEvent.click(within(line).getByRole("button", { name: "Подключить группу" }));
      expect((await within(line).findByRole("link", { name: "Добавить бота в группу" })).getAttribute("href")).toContain("startgroup=k");
      expect(connectReportGroup).toHaveBeenCalledWith(mine.client.id);
      expect(siteReport).toHaveBeenCalledWith(mine.client.id);
    });

    it("название группы ведет в группу, если у нее есть адрес", async () => {
      const url = "https://t.me/c/1234567890/1";
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => row("ok", "run")), siteReport: groups(chat({ type: "supergroup", url })) });
      await waitFor(() => expect(card("report-group").querySelector(".cx-note a")?.getAttribute("href")).toBe(url));
    });

    it.each([
      ["группа с отчетом", [chat({})], "Подключено", "Кухни"],
      ["большая группа (супергруппа)", [chat({ type: "supergroup" })], "Подключено", "Кухни"],
      ["группа на паузе", [chat({ state: "paused" })], "Подключено", "Кухни, на паузе"],
      ["рабочая группа важнее заблокированной", [chat({ id: "c0", title: "Старая", state: "blocked" }), chat({})], "Подключено", "Кухни"],
      ["только месячный отчет", [chat({ weekly: false, monthly: true })], "Подключено", "Кухни"],
      ["канал группой не считается", [chat({ type: "channel" })], "Не подключено", "Отчеты клиенту за неделю и месяц, по желанию"],
      ["бота удалили", [chat({ state: "blocked" })], "Нужно действие", "Кухни"],
      ["личный чат и группа без отчета группой отчета не считаются", [chat({ type: "private" }), chat({ id: "c2", weekly: false })], "Отчеты выключены", "Кухни, отчеты выключены"],
    ])("строка группы говорит правду: %s", async (_name, chats, badge, note) => {
      await show(mine, "/connect", { ...days, siteSummary: vi.fn(async () => row("ok", "run")), siteReport: groups(...chats) });
      const line = card("report-group");
      await waitFor(() => expect(line.querySelector(".badge")!.textContent).toBe(badge));
      expect(line.querySelector(".cx-note")!.textContent).toBe(note);
    });

    it("в режиме поддержки группу не предлагаем: сервер откажет", async () => {
      const siteReport = groups();
      await show({ ...mine, support: { expires_at: "2026-12-24T13:00:00Z" } }, "/connect", { ...days, siteSummary: vi.fn(async () => row("ok", "run")), siteReport });
      await screen.findAllByText("Telegram-канал"); // список уже на экране
      expect(document.querySelector('[data-service="report-group"]')).toBeNull();
      expect(document.querySelector("#report-group")).toBeNull();
      expect(siteReport).not.toHaveBeenCalled();
    });

    it("карточку группы видит только владелец сайта вне поддержки", () => {
      expect(reportGroupShown(mine)).toBe(true);
      expect(reportGroupShown({ ...mine, membership_role: "member" })).toBe(false);
      expect(reportGroupShown({ ...mine, support: { expires_at: "2026-12-24T13:00:00Z" } })).toBe(false);
      expect(reportGroupShown({ ...mine, site: null })).toBe(false);
    });

    it("клиент-владелец подключает группу строкой рядом с каналом, ссылка на канал раскрывает строку", async () => {
      await show({ ...mine, platform_role: "client" }, "/connect#report-group", { ...days, siteReport: groups(chat({})) });
      expect([...card("telegram").parentElement!.children].map((e) => e.getAttribute("data-service"))).toEqual(["telegram", "report-group", "vk", "threads", "dzen"]);
      expect(card("telegram").querySelector<HTMLElement>("#b-telegram")!.hidden).toBe(true);
      const box = card("report-group").querySelector<HTMLElement>("#b-report-group:not([hidden])")!;
      expect(await within(box).findByText("Группа «Кухни»")).toBeTruthy();
      expect(within(box).getByText("Подключена")).toBeTruthy();
      expect(within(box).getByRole("button", { name: "Подключить другую группу" })).toBeTruthy();
      cleanup();
      await show({ ...mine, platform_role: "client" }, "/connect", { ...days, siteReport: groups() });
      expect(await screen.findByText("Не подключена")).toBeTruthy();
      cleanup();
      await show({ ...mine, platform_role: "client" }, "/connect", { ...days, siteReport: groups(chat({ state: "blocked" })) });
      const stopped = document.querySelector<HTMLElement>("#report-group")!;
      expect(await within(stopped).findByText("Нужно действие")).toBeTruthy();
    });
  });

  it("клиент видит карточку ссылки, только если доступ выдан по ней или к ней ведет плашка", async () => {
    const client: Me = { ...staff, platform_role: "client" };
    await show({ ...client, connections: [{ ...ya, delegated: true }] });
    expect(order()).toContain("Запросить доступы у клиента");
    document.body.innerHTML = "";
    await show({ ...client, connections: [ya, { ...ya, provider: "google", delegated: true }] });
    expect(order()).toContain("Запросить доступы у клиента");
    document.body.innerHTML = "";
    await show({ ...client, connections: [ya] }, "/connect#access-invite");
    expect(order()).toContain("Запросить доступы у клиента");
    document.body.innerHTML = "";
    await show({ ...client, connections: [ya] });
    expect(order()).not.toContain("Запросить доступы у клиента");
    expect(screen.queryByRole("link", { name: "Отправить ссылку владельцу" })).toBeNull();
    document.body.innerHTML = "";
    // свой Яндекс подключен, а Google сервер предлагает и он не подключен: ссылка нужна для него
    await show({ ...client, connections: [ya], google_available: true });
    expect(screen.getByRole("link", { name: "Отправить ссылку владельцу" })).toBeTruthy();
    document.body.innerHTML = "";
    await show({ ...client, connections: [ya, { ...ya, provider: "google" }], google_available: true });
    expect(screen.queryByRole("link", { name: "Отправить ссылку владельцу" })).toBeNull();
    document.body.innerHTML = "";
    // ссылка, созданная раньше, еще действует: ее можно отозвать
    await show({ ...client, connections: [] }, "/connect", { getAccessLink: vi.fn(async () => ({ active: true, domain: "ventprom.example", yandex: "pending", google: "pending", expires_at: "2030-01-01T00:00:00Z" })) });
    await waitFor(() => expect(order()).toContain("Запросить доступы у клиента"));
    expect(screen.getByRole("button", { name: "Отозвать ссылку" })).toBeTruthy();
    document.body.innerHTML = "";
    // после отзыва карточка остается: видно, что ссылка больше не действует
    let active = true;
    await show({ ...client, connections: [] }, "/connect", {
      getAccessLink: vi.fn(async () => ({ active, domain: "ventprom.example", yandex: "pending", google: "pending", expires_at: active ? "2030-01-01T00:00:00Z" : null })),
      revokeAccessLink: vi.fn(async () => { active = false; }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Отозвать ссылку" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, отозвать" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Отозвать ссылку" })).toBeNull());
    expect(order()).toContain("Запросить доступы у клиента");
    document.body.innerHTML = "";
    // участнику карточку не открыть: и ссылки на нее нет
    await show({ ...client, membership_role: "member", connections: [] });
    expect(screen.queryByRole("link", { name: "Отправить ссылку владельцу" })).toBeNull();
    document.body.innerHTML = "";
    // счетчик у другого человека: карточку открывает сам клиент
    await show({ ...client, connections: [] });
    expect(order()).not.toContain("Запросить доступы у клиента");
    await userEvent.click(screen.getByRole("link", { name: "Отправить ссылку владельцу" }));
    expect(order()).toContain("Запросить доступы у клиента");
  });
});

describe("шаг «Вебмастер» при неподтвержденных правах (Issue #454)", () => {
  beforeEach(() => window.localStorage.clear());
  const wm = { ...site, metrika_counter_id: "111", webmaster_host_id: "https:ventprom.example:443" };

  const status = { site: "https://ventprom.example", host_id: "https:ventprom.example:443", host_url: "https://ventprom.example", host_mismatch: false, state: null, method: null, fail_reason: null, fail_text: null, checked_at: null, instructions: null };
  const refused = { ...baseMe, site: { ...wm, webmaster_rights: "needs_confirm" as const } };

  it("сайт подтвержден, а Яндекс не дает читать данные: один вывод, шаги, без противоречащих плашек", async () => {
    await show(refused, "/connect?step=webmaster", { webmasterStatus: vi.fn().mockResolvedValue(status), webmasterCheck: vi.fn() });
    expect(await screen.findByText(/Сайт подтвержден в Вебмастере, но Яндекс не дает нам читать его данные/)).toBeTruthy();
    // причина не доказана: названы возможные, первый шаг переподключение, Яндекс ID владельца сайта
    expect(screen.getByText(/Точную причину Яндекс не называет. Возможные:/)).toBeTruthy();
    expect(screen.getByText(/раздел «Управление доступом»/)).toBeTruthy();
    // предупреждение о последствиях смены Яндекс ID: сайт сбрасывается, Метрика читается новым ID
    expect(screen.getByText(/выбор сайта в Вебмастере сбросится.*Метрика тоже будет читаться этим Яндекс ID/)).toBeTruthy();
    expect(screen.queryByText(/Чаще всего|Права доступа/)).toBeNull();
    expect(screen.getByRole("button", { name: "Подключить Яндекс заново" })).toBeTruthy();
    // последний шаг: «Проверить права» читает сайт так же, как ежедневный сбор, результат на экране (Issue #758)
    expect(screen.getByText(/кнопка проверит подтверждение сайта и прочитает сводку сайта у Яндекса, как начало ежедневного сбора/)).toBeTruthy();
    // общей желтой плашки рядом с этим выводом нет (один вывод)
    expect(screen.queryByText(/Нет доступа к данным сайта в Вебмастере/)).toBeNull();
    expect(screen.queryByText(/Проверить права можно кнопкой ниже/)).toBeNull();
    expect(screen.queryByText(/Результат появится на этом экране/)).toBeNull();
    // синей плашки «подтвержден» и «Нет данных» рядом нет
    expect(screen.queryByText("Ваш сайт есть в Вебмастере и подтвержден.")).toBeNull();
    expect(await screen.findByText("Еще не проверяли")).toBeTruthy();
    expect(screen.queryByText("Нет данных")).toBeNull();
    // главное действие «Проверить права», «Сохранить» (в мастере «Дальше») второстепенное
    expect((await screen.findByRole("button", { name: "Проверить права" })).className).toContain("primary");
    expect(screen.getByRole("button", { name: "Сохранить" }).className).not.toContain("primary");
  });

  const wizard = "/connect?step=webmaster&guided=1";
  const stepper = async () => within(await screen.findByRole("list", { name: "Шаги подключения" }));
  const listed = vi.fn().mockResolvedValue({ metrika: { status: "none", items: [] }, webmaster: { status: "ok", items: [{ id: "https:ventprom.example:443", url: "https://ventprom.example", verified: true, suggested: true, fits: true, selected: true }] } });

  it.each([["needs_confirm", "нужно действие"], ["host_missing", "нужно действие"], ["checking", "в процессе"], ["unavailable", "нет данных"]] as const)("полоса мастера при правах %s: не «подключено», а то же, что в «Подключениях»", async (webmaster_rights, label) => {
    const m: Me = { ...baseMe, site: { ...wm, webmaster_rights } };
    await show(m, "/connect?step=metrika&guided=1", { webmasterStatus: vi.fn().mockResolvedValue(status) });
    const step = (await stepper()).getByRole("button", { name: `Вебмастер, ${label}` });
    expect(step.closest("li")!.className).toBe("warn");
    expect((await stepper()).getByRole("button", { name: "Метрика, подключено" })).toBeTruthy();
    document.body.innerHTML = "";
    await show(m, "/connect");
    expect(within(card("webmaster")).getByText(new RegExp(`^${label}$`, "i"))).toBeTruthy();
  });

  it("полоса мастера: права подтверждены или о них нет данных, шаг выполнен", async () => {
    for (const webmaster_rights of ["ok", null] as const) {
      document.body.innerHTML = "";
      await show({ ...baseMe, site: { ...wm, webmaster_rights } }, wizard, { discover: listed, webmasterStatus: vi.fn().mockResolvedValue(status) });
      await screen.findByText("Ваш сайт есть в Вебмастере и подтвержден.");
      expect((await stepper()).getByRole("button", { name: "Вебмастер, подключено" })).toBeTruthy();
    }
  });

  it("доступ к Яндексу отозван: ни Метрика, ни Вебмастер в полосе не «подключено»", async () => {
    await show({ ...baseMe, connections: [{ provider: "yandex", status: "revoked", scopes: [], updated_at: null }], site: { ...wm, webmaster_rights: "ok" } }, "/connect?step=site&guided=1");
    for (const name of ["Метрика", "Вебмастер"]) expect((await stepper()).getByRole("button", { name: `${name}, нужно действие` })).toBeTruthy();
    document.body.innerHTML = "";
    await show({ ...baseMe, membership_role: "member", connections: [{ provider: "yandex", status: "revoked", scopes: [], updated_at: null }], site: { ...wm, webmaster_rights: "ok" } });
    expect(await screen.findByText("Метрика: счетчик 111. Доступ к Яндексу отозван: подключите Яндекс заново")).toBeTruthy();
    expect(screen.getByText("Вебмастер: ventprom.example. Доступ к Яндексу отозван: подключите Яндекс заново")).toBeTruthy();
  });

  it.each([["action_required", "нужно действие"], ["error", "ошибка"], ["revoked", "не подключено"]] as const)("Google со статусом %s: шаг не «подключено», даже если сайт или ресурс выбран (№1206)", async (state, label) => {
    const scopes = ["https://www.googleapis.com/auth/webmasters.readonly", "https://www.googleapis.com/auth/analytics.readonly"];
    const g = (st: string) => [...baseMe.connections, { provider: "google", status: st, scopes, updated_at: null }] as Me["connections"];
    for (const picked of [{ gsc_site_url: "sc-domain:ventprom.example" }, { ga4_property_id: "123" }]) {
      const m: Me = { ...baseMe, google_available: true, connections: g(state), site: { ...wm, webmaster_rights: "ok", ...picked } };
      await show(m, "/connect?step=site&guided=1");
      expect((await stepper()).getByRole("button", { name: `Google, ${label}` })).toBeTruthy();
      document.body.innerHTML = "";
      await show({ ...m, connections: g("connected") }, "/connect?step=site&guided=1");
      // только GA4 без Search Console: «подключено частично», как в карточке «Подключений»
      expect((await stepper()).getByRole("button", { name: "gsc_site_url" in picked ? "Google, подключено" : "Google, подключено частично" })).toBeTruthy();
      document.body.innerHTML = "";
      if (state === "revoked") continue;
      // итог мастера говорит то же, что карточка, а не «Search Console: сайт …»
      await show(m, "/connect?step=done&guided=1");
      expect(await screen.findByText(/^Google: .*подключит/)).toBeTruthy();
      expect(screen.queryByText(/^Search Console: /)).toBeNull();
      document.body.innerHTML = "";
    }
  });

  it("«Проверить права» в мастере: после подтверждения шаг выполнен", async () => {
    let current: Me = refused;
    const check = vi.fn().mockImplementation(async () => {
      current = { ...baseMe, site: { ...wm, webmaster_rights: "ok" } };
      return { ...status, state: "verified", read: "ok" };
    });
    await show(refused, wizard, { me: vi.fn().mockImplementation(async () => current), webmasterStatus: vi.fn().mockResolvedValue(status), webmasterCheck: check });
    expect((await stepper()).getByRole("button", { name: "Вебмастер, нужно действие" })).toBeTruthy();
    await userEvent.click(await screen.findByRole("button", { name: "Проверить права" }));
    await waitFor(async () => expect((await stepper()).getByRole("button", { name: "Вебмастер, подключено" })).toBeTruthy());
  });

  it("проверка прав не прошла: состояние шага обновляется без перезагрузки", async () => {
    let current: Me = { ...baseMe, site: { ...wm, webmaster_rights: "unavailable" } };
    const check = vi.fn().mockImplementation(async () => {
      current = refused;
      throw new ApiRequestError("webmaster_forbidden", 403);
    });
    await show(current, wizard, { me: vi.fn().mockImplementation(async () => current), webmasterStatus: vi.fn().mockResolvedValue(status), webmasterCheck: check });
    expect((await stepper()).getByRole("button", { name: "Вебмастер, нет данных" })).toBeTruthy();
    await userEvent.click(await screen.findByRole("button", { name: "Проверить права" }));
    await waitFor(async () => expect((await stepper()).getByRole("button", { name: "Вебмастер, нужно действие" })).toBeTruthy());
  });

  it("проверка прав еще идет: шаг говорит то же, что блок проверки", async () => {
    let current: Me = refused;
    const check = vi.fn().mockImplementation(async () => {
      current = { ...baseMe, site: { ...wm, webmaster_rights: "checking" } };
      return { ...status, state: "checking" };
    });
    await show(refused, wizard, { me: vi.fn().mockImplementation(async () => current), webmasterStatus: vi.fn().mockResolvedValue(status), webmasterCheck: check });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить права" }));
    await waitFor(async () => expect((await stepper()).getByRole("button", { name: "Вебмастер, в процессе" })).toBeTruthy());
  });

  it("итог мастера и перечень участника говорят о правах рядом с адресом", async () => {
    await show(refused, "/connect?step=done&guided=1");
    expect(await screen.findByText(/Вебмастер: ventprom\.example\. Нет доступа к данным сайта/)).toBeTruthy();
    document.body.innerHTML = "";
    await show({ ...refused, membership_role: "member" });
    expect(await screen.findByText(/Вебмастер: ventprom\.example\. Нет доступа к данным сайта/)).toBeTruthy();
  });

  it("«Подключить Яндекс заново» в плашке: владелец идет в Яндекс", async () => {
    const api = await show(refused, "/connect?step=webmaster", { webmasterStatus: vi.fn().mockResolvedValue(status) });
    await userEvent.click(await screen.findByRole("button", { name: "Подключить Яндекс заново" }));
    await waitFor(() => expect(api.startConnect).toHaveBeenCalled());
  });

  it("«Проверить права»: Яндекс снова отказал, результат на экране словами про права доступа", async () => {
    const check = vi.fn().mockRejectedValue(new ApiRequestError("webmaster_forbidden", 403));
    await show(refused, "/connect?step=webmaster", { webmasterStatus: vi.fn().mockResolvedValue(status), webmasterCheck: check });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить права" }));
    expect(await screen.findByText(/Проверили только что: Яндекс отказал в проверке из кабинета. Возможная причина/)).toBeTruthy();
    expect(screen.queryByText(/разрешение добавить сайт/)).toBeNull();
    // без категорического «права доступа» как причины отказа кнопки: причина названа возможной, повторять не советуем
    expect(screen.queryByText(/по-прежнему/)).toBeNull();
    expect(screen.getByText(/Повторять проверку без изменений не нужно/)).toBeTruthy();
    expect(check).toHaveBeenCalledOnce();
  });

  it("«Проверить права»: Яндекс подтвердил, результат остается на экране после перечитывания", async () => {
    const check = vi.fn().mockResolvedValue({ ...status, state: "verified" });
    await show(refused, "/connect?step=webmaster", { webmasterStatus: vi.fn().mockResolvedValue(status), webmasterCheck: check });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить права" }));
    expect(await screen.findByText(/Проверили только что: сайт в Вебмастере подтвержден. Смогут ли читаться данные сайта, покажет ближайший ежедневный сбор/)).toBeTruthy();
    expect(check).toHaveBeenCalledOnce();
  });

  it("«Проверить права» с чтением сайта (read): ok сообщает про данные, refused оставляет подсказку", async () => {
    const check = vi.fn().mockResolvedValueOnce({ ...status, state: "verified", read: "refused" }).mockResolvedValueOnce({ ...status, state: "verified", read: "ok" });
    await show(refused, "/connect?step=webmaster", { webmasterStatus: vi.fn().mockResolvedValue(status), webmasterCheck: check });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить права" }));
    expect(await screen.findByText(/Яндекс снова отказал в чтении сайта/)).toBeTruthy();
    // сервер все еще говорит needs_confirm: плашка с шагами на месте
    expect(screen.getByText(/Сайт подтвержден в Вебмастере, но Яндекс не дает нам читать его данные/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Проверить права" }));
    expect(await screen.findByText(/сайт подтвержден, и Яндекс отдал сводку по сайту. Остальные числа соберет/)).toBeTruthy();
    expect(screen.queryByText(/снова отказал в чтении сайта/)).toBeNull();
  });

  it("после «подтвержден» сервер дает права ok: плашка «не дает читать» уходит, итог остается", async () => {
    let current: Me = refused;
    const ok: Me = { ...baseMe, site: { ...wm, webmaster_rights: "ok" as const } };
    const check = vi.fn(async () => {
      current = ok;
      return { ...status, state: "verified" };
    });
    await show(refused, "/connect?step=webmaster", { me: vi.fn(async () => current), webmasterStatus: vi.fn().mockResolvedValue(status), webmasterCheck: check });
    expect(await screen.findByText(/Сайт подтвержден в Вебмастере, но Яндекс не дает нам читать его данные/)).toBeTruthy();
    await userEvent.click(await screen.findByRole("button", { name: "Проверить права" }));
    expect(await screen.findByText(/Проверили только что: сайт в Вебмастере подтвержден/)).toBeTruthy();
    await waitFor(() => expect(screen.queryByText(/Сайт подтвержден в Вебмастере, но Яндекс не дает нам читать его данные/)).toBeNull());
    expect(screen.queryByText(/Нет доступа к данным сайта в Вебмастере/)).toBeNull();
    expect(await screen.findByText("Ваш сайт есть в Вебмастере и подтвержден.")).toBeTruthy();
  });

  it("повторное нажатие: итог прошлого нажатия убирается, рядом со свежей ошибкой его нет", async () => {
    const check = vi.fn().mockRejectedValueOnce(new ApiRequestError("webmaster_forbidden", 403)).mockRejectedValueOnce(new ApiRequestError("network", 0));
    await show(refused, "/connect?step=webmaster", { webmasterStatus: vi.fn().mockResolvedValue(status), webmasterCheck: check });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить права" }));
    expect(await screen.findByText(/Проверили только что: Яндекс отказал в проверке из кабинета/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Проверить права" }));
    await waitFor(() => expect(check).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByText(/Проверили только что/)).toBeNull());
  });

  it("сайт еще не подтвержден (not_started), хотя список Яндекса отмечает его: нет «подтвержден, но не читается»", async () => {
    const notStarted = { ...status, state: "not_started", checked_at: "2026-12-16T10:00:00Z" };
    await show(refused, "/connect?step=webmaster", { webmasterStatus: vi.fn().mockResolvedValue(notStarted) });
    expect(await screen.findByText("Сайт еще не подтвержден в Вебмастере")).toBeTruthy();
    expect(screen.queryByText(/Сайт подтвержден в Вебмастере, но Яндекс не дает нам читать его данные/)).toBeNull();
    expect(screen.getByText(/Права на сайт в Вебмастере не подтверждены/)).toBeTruthy(); // отказа в чтении не было (Issue #771)
    expect(screen.queryByText(/Яндекс не дал их прочитать/)).toBeNull();
  });

  it("Яндекс еще проверяет права (checking): «подтвержден, но не читается» не показываем (Issue #771)", async () => {
    await show(refused, "/connect?step=webmaster", { webmasterStatus: vi.fn().mockResolvedValue({ ...status, state: "checking", checked_at: "2026-12-16T10:00:00Z" }) });
    expect(await screen.findByText(/Яндекс еще проверяет права на сайт\. Проверить права можно кнопкой ниже/)).toBeTruthy();
    expect(screen.queryByText(/Сайт подтвержден в Вебмастере, но Яндекс не дает/)).toBeNull();
  });

  it("состояние подтверждения еще не загружено: сайт подтвержденным не называем (Issue #771)", async () => {
    await show(refused, "/connect?step=webmaster", { webmasterStatus: vi.fn(() => new Promise(() => {})) });
    await screen.findByRole("heading", { name: "Яндекс Вебмастер" });
    expect(screen.queryByText(/Сайт подтвержден в Вебмастере, но Яндекс не дает/)).toBeNull();
  });

  it("после нажатия «не подтвердил» (failed) плашка «подтвержден, но не читается» не появляется", async () => {
    const check = vi.fn().mockResolvedValue({ ...status, state: "failed", checked_at: "2026-12-16T10:00:00Z" });
    await show(refused, "/connect?step=webmaster", { webmasterStatus: vi.fn().mockResolvedValue(status), webmasterCheck: check });
    expect(await screen.findByText(/Сайт подтвержден в Вебмастере, но Яндекс не дает нам читать его данные/)).toBeTruthy();
    await userEvent.click(await screen.findByRole("button", { name: "Проверить права" }));
    expect(await screen.findByText(/Проверили только что: Яндекс не подтвердил права на сайт/)).toBeTruthy();
    expect(screen.queryByText(/Сайт подтвержден в Вебмастере, но Яндекс не дает нам читать его данные/)).toBeNull();
  });

  it("сайта нет в списке Яндекса и права needs_confirm: одна плашка «нет сайта», без «нет доступа»", async () => {
    const absent = { status: "ok", items: [{ id: "https:other.example:443", url: "https://other.example", verified: true, suggested: false, fits: false, selected: false }] };
    await show(refused, "/connect?step=webmaster", { discover: vi.fn().mockResolvedValue({ ...discover, webmaster: absent }), webmasterStatus: vi.fn().mockResolvedValue(status) });
    expect(await screen.findByText(/Вашего сайта в Вебмастере на этом аккаунте нет/)).toBeTruthy();
    expect(screen.queryByText(/Нет доступа к данным сайта в Вебмастере/)).toBeNull();
    expect(screen.queryByText(/Сайт подтвержден в Вебмастере, но Яндекс не дает/)).toBeNull();
  });

  it.each(["checking", "unavailable"] as const)("права %s при подтвержденном сайте в списке: синей «подтвержден» нет, плашка прав одна", async (rights) => {
    await show({ ...baseMe, site: { ...wm, webmaster_rights: rights } }, "/connect?step=webmaster", { webmasterStatus: vi.fn().mockResolvedValue(status) });
    await screen.findByText("Сайты в Вебмастере");
    expect(await screen.findByText(/Проверить права можно кнопкой ниже/)).toBeTruthy();
    expect(screen.queryByText("Ваш сайт есть в Вебмастере и подтвержден.")).toBeNull();
    expect(screen.queryByText(/Сайт подтвержден в Вебмастере, но Яндекс не дает/)).toBeNull();
  });

  it("список Яндекса не нашел сайт среди подтвержденных: плашка списка одна, без второго «нет доступа»", async () => {
    const unverified = { status: "ok", items: [{ id: "https:ventprom.example:443", url: "https://ventprom.example", verified: false, suggested: true, fits: true, selected: false }] };
    const api = await show(refused, "/connect?step=webmaster", { discover: vi.fn().mockResolvedValue({ ...discover, webmaster: unverified }), webmasterStatus: vi.fn().mockResolvedValue(status) });
    expect(api.discover).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(/но он еще не подтвержден, поэтому читать данные мы не сможем/)).toBeTruthy();
    expect(screen.queryByText(/Нет доступа к данным сайта в Вебмастере/)).toBeNull();
    expect(screen.queryByText(/Сайт подтвержден в Вебмастере, но Яндекс не дает/)).toBeNull();
  });

  it("список сайтов не загрузился: кнопка «Проверить права» все равно есть", async () => {
    await show(refused, "/connect?step=webmaster", { discover: vi.fn().mockRejectedValue(new Error("сбой")), webmasterStatus: vi.fn().mockResolvedValue(status) });
    expect(await screen.findByRole("button", { name: "Проверить права" })).toBeTruthy();
    expect(screen.getByText(/Нет доступа к данным сайта в Вебмастере/)).toBeTruthy();
  });

  it("права в порядке: лишней плашки и кнопки нет", async () => {
    await show({ ...baseMe, site: { ...wm, webmaster_rights: "ok" } }, "/connect?step=webmaster");
    await screen.findByText("Сайты в Вебмастере");
    expect(screen.queryByText(/Проверить права можно кнопкой ниже/)).toBeNull();
    expect(screen.queryByText(/Яндекс не дает нам читать его данные/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Проверить права" })).toBeNull();
  });
});
