import type { ReactNode } from "react";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import MyAccount from "./MyAccount";
import Settings, { scopesText } from "./Settings";

const emailUser: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: null, email: "ivan@example.ru", yandex_linked: false },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};
const yandexUser: Me = { ...emailUser, user: { ...emailUser.user, yandex_login: "ivan", email: null, yandex_linked: true } };
const NO_THREADS = { status: "none", reason: null, profile: null, profile_url: null, checked_at: null, autopost: false, available: false, ready: false, consent_version: "", problem: null };
const assign = vi.fn();

function Ready() {
  const { state } = useSession();
  const loc = useLocation();
  if (state.status !== "ready") return null;
  return (
    <>
      <span data-testid="search">{loc.search}</span>
      <Settings />
    </>
  );
}

function Loaded({ children }: { children: ReactNode }) {
  return useSession().state.status === "ready" ? <>{children}</> : null;
}

async function show(me: Me, path = "/settings", over: Record<string, unknown> = {}, ready = "Способы входа") {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    listProjects: vi.fn().mockResolvedValue({ projects: [], current: me.client.id, limit: 10 }),
    sitesOverview: vi.fn().mockResolvedValue([]),
    authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true }),
    getPackage: vi.fn().mockResolvedValue({ package: null, ends_on: null, months: [], totals: null, after_term: null, pipeline: null, reasons: [], previous: [], plans: [] }),
    getPackageHistory: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    linkYandex: vi.fn().mockResolvedValue("https://oauth.yandex.ru/authorize?link=1"),
    startAccountEmail: vi.fn().mockResolvedValue({ resend_after: 60, expires_in: 900 }),
    verifyAccountEmail: vi.fn().mockResolvedValue({ merged: false }),
    getDeletionRequest: vi.fn().mockResolvedValue({ request: null, response_working_days: 10, backup_retention_days: 56 }),
    getVkAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, group: null, group_url: null, checked_at: null, autopost: false, available: true, consent_version: "", problem: null }),
    getThreadsAccess: vi.fn().mockResolvedValue(NO_THREADS),
    getTelegramAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, bot: "echo_ai_bot", add_url: null, channel: null, channel_title: null, checked_at: null, pending: null, consent_version: "", problem: null }),
    getPublishing: vi.fn().mockResolvedValue({ site: null, paused: null, limits: { site_per_day: 2, channel_per_day: 1 }, channels: [] }),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: ready });
  return api;
}

describe("настройки: способы входа", () => {
  it("по ссылке из обзора раскрывает способы входа и прокручивает к ним", async () => {
    const original = HTMLElement.prototype.scrollIntoView;
    const scroll = vi.fn();
    HTMLElement.prototype.scrollIntoView = scroll;
    try {
      await show(yandexUser, "/settings#login-methods");
      const target = document.getElementById("login-methods")!;
      // заголовок рисуется сразу, а раскрывает группу эффект после отрисовки: на занятой машине он чуть позже
      await waitFor(() => expect(target.closest("details")?.open).toBe(true));
      await waitFor(() => expect(scroll.mock.contexts).toContain(target));
    } finally {
      HTMLElement.prototype.scrollIntoView = original;
    }
  });

  beforeEach(() => {
    assign.mockReset();
    Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
  });

  it("по ссылке «Выбрать цели-заявки» раскрывает строку «Заявки с сайта»", async () => {
    await show(yandexUser, "/settings#lead-goals");
    const row = document.querySelector<HTMLDetailsElement>('details[data-setting="lead-goals"]')!;
    await waitFor(() => expect(row.open).toBe(true));
  });

  it("свернутые строки называют то, что требует внимания", async () => {
    const broken = { ...yandexUser, connections: [{ provider: "yandex" as const, status: "action_required" as const, scopes: [], checked_at: null, updated_at: "2026-12-21T10:00:00Z" }] };
    await show(broken, "/settings", {
      getDeletionRequest: vi.fn().mockResolvedValue({ request: { status: "new", created_at: "2026-12-20T10:00:00Z", due_on: "2027-01-05", can_withdraw: true, note: null, decided_at: null }, response_working_days: 10, backup_retention_days: 56 }),
    });
    const summary = (name: string) => document.querySelector(`details[data-setting="${name}"] > summary`)!.textContent;
    await waitFor(() => expect(summary("danger")).toContain("На рассмотрении"));
    expect(summary("connections")).toContain("Нужно действие: Яндекс");
  });

  it("сбой чтения в свернутых строках это «Нет данных», а не пусто", async () => {
    const fail = () => vi.fn().mockRejectedValue(new ApiRequestError("network", 0));
    await show(yandexUser, "/settings", { getPublishing: fail(), getDeletionRequest: fail(), getPackage: fail() });
    const summary = (name: string) => document.querySelector(`details[data-setting="${name}"] > summary`)!.textContent;
    await waitFor(() => expect(summary("publishing")).toBe("Пауза публикацийНет данных"));
    await waitFor(() => expect(summary("danger")).toBe("Удалить аккаунт и данныеНет данных"));
    await waitFor(() => expect(summary("package")).toBe("Тариф и статьиНет данных"));
  });

  it.each([["revoked", false], ["action_required", true], ["error", true]] as const)("Google в состоянии %s: пометка действия %s; намеренное отключение действия не требует", async (status, warn) => {
    const me = { ...yandexUser, google_available: true, connections: [{ provider: "google" as const, status, scopes: [], checked_at: null, updated_at: "2026-12-21T10:00:00Z" }] };
    await show(me);
    const text = document.querySelector('details[data-setting="connections"] > summary')!.textContent!;
    expect(text.includes("Нужно действие: Google")).toBe(warn);
  });

  it("отозванный Яндекс требует действия, скрытый Google пометки не дает", async () => {
    const at = { scopes: [], checked_at: null, updated_at: "2026-12-21T10:00:00Z" };
    await show({ ...yandexUser, google_available: false, connections: [{ provider: "yandex", status: "revoked", ...at }] });
    expect(document.querySelector('details[data-setting="connections"] > summary')!.textContent).toBe("ЯндексНужно действие: Яндекс");
  });

  it("возврат с привязки Яндекс ID раскрывает «Способы входа»", async () => {
    await show(yandexUser, "/settings?linked=yandex");
    await waitFor(() => expect(document.querySelector<HTMLDetailsElement>('details[data-setting="login-methods"]')!.open).toBe(true));
  });

  it("отключенный сайт виден строкой, даже когда адреса уже нет", async () => {
    await show({ ...yandexUser, site: null, client: { ...yandexUser.client, site_off: { at: "2026-12-20T10:00:00Z", reason: null, comment: null } as unknown as NonNullable<Me["client"]["site_off"]> } });
    expect(document.querySelector('details[data-setting="site-off"] > summary')!.textContent).toBe("Сайт отключенОтключен 20.12.2026");
  });

  it("число целей в строке, «Правки записей» только у WordPress, в поддержке нет ни «Моих сайтов», ни личного", async () => {
    const site = (engine: string) => ({ url: "https://ventprom.example", engine, metrika_counter_id: "1", webmaster_host_id: null, lead_goal_ids: [1, 2] }) as unknown as Me["site"];
    const row = (id: string) => document.querySelector(`[data-setting="${id}"]`);
    const api = {
      getProbe: vi.fn().mockResolvedValue(null),
      getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
      getRepoAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, consent_version: "v" }),
      getPublishConnection: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)),
      listLeadGoals: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)),
    };
    await show({ ...yandexUser, site: site("wordpress") }, "/settings", api);
    expect(row("lead-goals")!.querySelector("summary")!.textContent).toContain("Целей: 2");
    expect(row("site-edits")).toBeTruthy();
    expect(row("my-sites")).toBeTruthy();
    cleanup();
    await show({ ...yandexUser, site: site("tilda"), support: { expires_at: "2030-01-01T00:00:00Z" } as Me["support"] }, "/settings", api, "Настройки сайта");
    expect(row("site-edits")).toBeNull();
    expect(row("my-sites")).toBeNull();
    expect(row("profile")).toBeNull();
  });

  it("в чужом кабинете только сайт клиента: ни имени, входов и устройств смотрящего, ни отключения и удаления", async () => {
    await show({ ...yandexUser, platform_role: "admin", membership_role: "member", view_only: true }, "/settings", {}, "Настройки сайта");
    for (const id of ["profile", "login-methods", "sessions", "start-page", "my-sites"]) expect(document.querySelector(`[data-setting="${id}"]`)).toBeNull();
    expect(document.body.textContent).not.toMatch(/Способы входа|Привяжите почту/);
    expect(document.querySelector('[data-setting="project"]')).toBeTruthy();
    expect(screen.queryByText("Отключение и удаление")).toBeNull();
    cleanup();
    await show(yandexUser);
    expect(screen.getByText("Отключение и удаление")).toBeTruthy();
  });

  it.each(["linked=yandex&merged=1", "link_error=already_linked"])("в чужом кабинете возврат с привязки (%s) уходит в «Мой аккаунт» вместе с сообщением", async (query) => {
    const me = { ...yandexUser, platform_role: "admin" as const, membership_role: "member" as const, view_only: true };
    render(
      <ApiProvider api={{ me: vi.fn().mockResolvedValue(me), authMethods: vi.fn().mockResolvedValue({ yandex: true, email: false }) } as unknown as Api}>
        <SessionProvider>
          <MemoryRouter initialEntries={[`/settings?${query}`]}>
            <Loaded>
              <Routes>
                <Route path="/settings" element={<Settings />} />
                <Route path="/account" element={<MyAccount />} />
              </Routes>
            </Loaded>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    expect(await screen.findByRole("heading", { name: "Мой аккаунт" })).toBeTruthy();
    expect(await screen.findByText(query.startsWith("linked") ? /мы объединили их/ : /Яндекс ID/, { selector: ".banner, .banner *" })).toBeTruthy();
    expect(screen.queryByText("Настройки сайта")).toBeNull();
  });

  it("участнику отзыв доступа к Яндексу не показан", async () => {
    const connected = { provider: "yandex" as const, status: "connected" as const, scopes: [], checked_at: null, updated_at: "2026-12-21T10:00:00Z" };
    await show({ ...yandexUser, membership_role: "member", connections: [connected] });
    expect(screen.queryByRole("button", { name: "Отозвать доступ" })).toBeNull();
  });

  it("без заявки и сбоев в свернутых строках нет пометок", async () => {
    await show({ ...yandexUser, connections: [{ provider: "yandex", status: "connected", scopes: [], checked_at: null, updated_at: "2026-12-21T10:00:00Z" }] });
    expect(document.querySelector('details[data-setting="danger"] > summary')!.textContent).toBe("Удалить аккаунт и данные");
    expect(document.querySelector('details[data-setting="connections"] > summary')!.textContent).toBe("ЯндексПодключено: Яндекс");
  });

  it.each([
    ["не подключен", { status: "none" }, "Не подключен"],
    ["подключен", { status: "active", channel: "ventprom", channel_title: "ВентПром" }, "ВентПром"],
    ["сломан", { status: "needs_action", reason: "bot_removed" }, "Нужно действие"],
  ])("Telegram-канал %s: состояние в строке, владельца ведет в «Подключения»", async (_n, state, text) => {
    await show(yandexUser, "/settings", { getTelegramAccess: vi.fn().mockResolvedValue({ reason: null, channel: null, channel_title: null, ...state }) });
    const row = document.querySelector('[data-setting="telegram"]')!;
    await waitFor(() => expect(row.textContent).toBe(`Telegram-канал${text}`));
    expect(row.querySelector("a")!.getAttribute("href")).toBe("/connect#telegram");
  });

  it("Telegram-канал: сбой чтения это «Нет данных», участнику ссылки нет", async () => {
    await show({ ...yandexUser, membership_role: "member" }, "/settings", { getTelegramAccess: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    const row = document.querySelector('[data-setting="telegram"]')!;
    await waitFor(() => expect(row.textContent).toBe("Telegram-каналНет данных"));
    expect(row.querySelector("a")).toBeNull();
  });

  it.each([
    ["подключен", { status: "active", profile: "echo.ai" }, "@echo.ai"],
    ["сломан", { status: "needs_action", reason: "token_invalid", profile: "echo.ai" }, "Нужно действие"],
    ["можно подключить", { available: true, ready: true }, "Не подключено"],
  ])("профиль Threads %s: состояние в строке, владельца ведет в «Подключения»", async (_n, state, text) => {
    await show(yandexUser, "/settings", { getThreadsAccess: vi.fn().mockResolvedValue({ ...NO_THREADS, ...state }) });
    await waitFor(() => expect(document.querySelector('[data-setting="threads"]')?.textContent).toBe(`Профиль Threads${text}`));
    expect(document.querySelector('[data-setting="threads"] a')!.getAttribute("href")).toBe("/connect#threads");
  });

  it("Threads закрыт и не подключен: строки нет; участнику без ссылки", async () => {
    await show(yandexUser);
    await waitFor(() => expect(document.querySelector('[data-setting="vk"]')).toBeTruthy());
    expect(document.querySelector('[data-setting="threads"]')).toBeNull();
    cleanup();
    await show({ ...yandexUser, membership_role: "member" }, "/settings", { getThreadsAccess: vi.fn().mockResolvedValue({ ...NO_THREADS, status: "active", profile: "echo.ai" }) });
    await waitFor(() => expect(document.querySelector('[data-setting="threads"]')).toBeTruthy());
    expect(document.querySelector('[data-setting="threads"] a')).toBeNull();
  });

  it("свернутые строки показывают паузу, тариф и состояние блога", async () => {
    const site = { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } as Me["site"];
    await show({ ...yandexUser, site }, "/settings", {
      getPublishing: vi.fn().mockResolvedValue({ site: null, paused: { at: "2026-12-20T10:00:00Z", reason: "ремонт", by: "client" }, limits: { site_per_day: 2, channel_per_day: 1 }, channels: [] }),
      getProbe: vi.fn().mockResolvedValue(null),
      getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
      getRepoAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, consent_version: "v" }),
      getPublishConnection: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)),
    });
    const value = (id: string) => document.querySelector(`[data-setting="${id}"] .set-value`)!.textContent;
    await waitFor(() => expect(value("publishing")).toBe("На паузе"));
    await waitFor(() => expect(value("package")).toBe("Тариф не назначен"));
    await waitFor(() => expect(value("blog-connect")).toBe("Нет данных"));
  });

  it("почтовый пользователь: Яндекс не привязан, почта показана, логина нет", async () => {
    await show(emailUser);
    expect(await screen.findByText("Не привязан")).toBeTruthy();
    expect(screen.getAllByText(/ivan@example\.ru/).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Привязать Яндекс ID" })).toBeTruthy();
    expect((await screen.findByRole("button", { name: "Сменить почту" }))).toBeTruthy();
    expect(screen.getByText(/войдите в Яндекс ID на следующем шаге/)).toBeTruthy();
  });

  it("аккаунт: код проекта (slug клиента) показан (Issue #457, #569)", async () => {
    await show(emailUser);
    expect(screen.getByText("Код проекта для поддержки")).toBeTruthy();
    expect(screen.getByText(emailUser.client.slug, { selector: "code" })).toBeTruthy();
  });

  it("права Яндекса словами, без кодов; незнакомый код как есть (Issue #569)", () => {
    expect(scopesText(["login:info", "metrika:read", "webmaster:hostinfo"])).toBe("имя и логин, чтение Метрики, чтение Вебмастера");
    expect(scopesText(["metrika:write"])).toBe("создание счетчика Метрики, учет чтения статей и цели для заявок в нем"); // №1206, замечание 51
    expect(scopesText(["some:new"])).toBe("some:new");
    expect(scopesText([])).toBe("нет данных");
  });

  it("привязка Яндекс ID: просит адрес у сервера и переходит по нему", async () => {
    const api = await show(emailUser);
    await userEvent.click(screen.getByRole("button", { name: "Привязать Яндекс ID" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://oauth.yandex.ru/authorize?link=1"));
    expect(api.linkYandex).toHaveBeenCalled();
  });

  it("already_linked от сервера показывается понятным текстом, перехода нет", async () => {
    await show(emailUser, "/settings", { linkYandex: vi.fn().mockRejectedValue(new ApiRequestError("already_linked", 409)) });
    await userEvent.click(screen.getByRole("button", { name: "Привязать Яндекс ID" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("уже привязан"));
    expect(assign).not.toHaveBeenCalled();
  });

  it("Яндекс-пользователь: кнопки привязки Яндекса нет, почту можно привязать", async () => {
    await show(yandexUser);
    expect(screen.queryByRole("button", { name: "Привязать Яндекс ID" })).toBeNull();
    expect((await screen.findByRole("button", { name: "Привязать почту" }))).toBeTruthy();
    expect(screen.queryByText(/войдите в Яндекс ID на следующем шаге/)).toBeNull();
  });

  it("вход по почте выключен на сервере: кнопки привязки почты нет", async () => {
    const api = await show(yandexUser, "/settings", { authMethods: vi.fn().mockResolvedValue({ yandex: true, email: false }) });
    await waitFor(() => expect(api.authMethods).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Привязать почту" })).toBeNull();
  });

  it("возврат ?linked=yandex&merged=1: говорит про объединение и убирает параметры", async () => {
    await show(emailUser, "/settings?linked=yandex&merged=1");
    await waitFor(() => expect(screen.getByText(/мы объединили их/)).toBeTruthy());
    await waitFor(() => expect(screen.getByTestId("search").textContent).toBe(""));
  });

  it("возврат ?linked=yandex: баннер, параметр убран из адреса, сессия перечитана", async () => {
    const api = await show(emailUser, "/settings?linked=yandex");
    await waitFor(() => expect(screen.getByText(/Яндекс ID привязан к аккаунту/)).toBeTruthy());
    await waitFor(() => expect(screen.getByTestId("search").textContent).toBe(""));
    expect(api.me.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it.each([
    ["denied", "не дали доступ"],
    ["already_linked", "уже привязан"],
    ["merge_needs_support", "объединим вручную"],
    ["session_expired", "Время привязки вышло"],
    ["oauth_failed", "не получилось"],
    ["weird", "weird"],
  ])("возврат ?link_error=%s: баннер с текстом, параметр убран", async (code, text) => {
    await show(emailUser, `/settings?link_error=${code}`);
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain(text));
    await waitFor(() => expect(screen.getByTestId("search").textContent).toBe(""));
  });

  it("привязка почты: адрес, код, готово и сессия перечитана", async () => {
    const api = await show(yandexUser);
    await userEvent.click((await screen.findByRole("button", { name: "Привязать почту" })));
    await userEvent.type(screen.getByLabelText("Почта"), "new@example.ru");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await userEvent.type(await screen.findByLabelText("Код из письма"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить почту" }));
    await waitFor(() => expect(screen.getByText("Почта привязана.")).toBeTruthy());
    expect(api.startAccountEmail).toHaveBeenCalledWith("new@example.ru");
    expect(api.verifyAccountEmail).toHaveBeenCalledWith("123456");
    expect(api.me.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it("merged=true: говорит про объединение", async () => {
    await show(yandexUser, "/settings", { verifyAccountEmail: vi.fn().mockResolvedValue({ merged: true }) });
    await userEvent.click((await screen.findByRole("button", { name: "Привязать почту" })));
    await userEvent.type(screen.getByLabelText("Почта"), "merge@example.ru");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await userEvent.type(await screen.findByLabelText("Код из письма"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить почту" }));
    await waitFor(() => expect(screen.getByText(/мы объединили их/)).toBeTruthy());
  });

  it("merge_needs_support: просит написать в поддержку", async () => {
    await show(yandexUser, "/settings", { verifyAccountEmail: vi.fn().mockRejectedValue(new ApiRequestError("merge_needs_support", 409)) });
    await userEvent.click((await screen.findByRole("button", { name: "Привязать почту" })));
    await userEvent.type(screen.getByLabelText("Почта"), "taken@example.ru");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await userEvent.type(await screen.findByLabelText("Код из письма"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить почту" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("объединим вручную"));
  });

  it("same_email при запросе кода: понятный текст", async () => {
    await show(emailUser, "/settings", { startAccountEmail: vi.fn().mockRejectedValue(new ApiRequestError("same_email", 409)) });
    await userEvent.click((await screen.findByRole("button", { name: "Сменить почту" })));
    await userEvent.type(screen.getByLabelText("Почта"), "ivan@example.ru");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("уже привязана"));
  });
});

describe("настройки: выход со всех устройств", () => {
  it("с подтверждением закрывает все сессии и перечитывает сессию", async () => {
    const logoutAll = vi.fn().mockResolvedValue(undefined);
    const api = await show(yandexUser, "/settings", { logoutAll });
    await userEvent.click(screen.getByRole("button", { name: "Выйти на всех устройствах" }));
    expect(logoutAll).not.toHaveBeenCalled(); // сначала подтверждение
    await userEvent.click(screen.getByRole("button", { name: "Да, выйти везде" }));
    await waitFor(() => expect(logoutAll).toHaveBeenCalledOnce());
    await waitFor(() => expect(api.me).toHaveBeenCalledTimes(2));
  });

  it("сбой: понятная ошибка, кнопка снова доступна", async () => {
    await show(yandexUser, "/settings", { logoutAll: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    await userEvent.click(screen.getByRole("button", { name: "Выйти на всех устройствах" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, выйти везде" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Нет связи"));
    expect(screen.getByRole("button", { name: "Да, выйти везде" }).hasAttribute("disabled")).toBe(false);
  });
});

describe("настройки: подсказка про Google при отказе слияния аккаунтов", () => {
  beforeEach(() => {
    assign.mockReset();
    Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
  });

  it("возврат ?link_error=merge_needs_support: при настроенном Google совет «сначала отключите Google»", async () => {
    await show({ ...yandexUser, google_available: true }, "/settings?link_error=merge_needs_support");
    await waitFor(() => expect(screen.getByText(/сначала отключите его/)).toBeTruthy());
  });

  it("Google в кабинете нет: совета нет", async () => {
    await show(yandexUser, "/settings?link_error=merge_needs_support");
    await waitFor(() => expect(screen.getByText(/объединим вручную/)).toBeTruthy());
    expect(screen.queryByText(/Google/)).toBeNull();
  });

  it("карточка Google стоит в настройках, когда Google настроен", async () => {
    await show({ ...yandexUser, google_available: true });
    expect(screen.getByRole("heading", { name: "Google: Search Console и GA4" })).toBeTruthy();
  });
});

describe("настройки приглашенного клиента (Issue #2009)", () => {
  const seat: Me = { ...emailUser, membership_role: "member", decides: true, site: { url: "https://example.ru", engine: "wordpress" } as Me["site"] };

  it("видит свое и одну строку про менеджера, чужих блоков нет", async () => {
    await show(seat);
    expect(screen.getByTestId("seat-settings").textContent).toMatch(/ведет ваш менеджер Echo AI/);
    for (const id of ["login-methods", "sessions", "package", "telegram"]) expect(document.querySelector(`[data-setting="${id}"]`), id).toBeTruthy();
    for (const id of ["my-sites", "blog-connect", "publishing", "connections", "lead-goals", "site-off", "danger"]) expect(document.querySelector(`[data-setting="${id}"]`), id).toBeNull();
    expect(screen.queryByText(/только владелец|Попросите его/)).toBeNull();
  });
  it("владелец видит все прежние блоки и не видит строку про менеджера", async () => {
    const none = () => new Promise(() => undefined);
    await show({ ...seat, membership_role: "owner", decides: true }, "/settings", { getProbe: none, getPublishConnection: none, getRepoAccess: none, getWordPressAccess: none, getBlog: none });
    expect(screen.queryByTestId("seat-settings")).toBeNull();
    for (const id of ["my-sites", "publishing", "connections", "lead-goals", "danger"]) expect(document.querySelector(`[data-setting="${id}"]`), id).toBeTruthy();
  });
});
