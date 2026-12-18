import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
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

async function show(me: Me, path = "/settings", over: Record<string, unknown> = {}) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true }),
    getPackage: vi.fn().mockResolvedValue({ package: null, ends_on: null, months: [], totals: null, after_term: null, pipeline: null, reasons: [], previous: [], plans: [] }),
    getPackageHistory: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    linkYandex: vi.fn().mockResolvedValue("https://oauth.yandex.ru/authorize?link=1"),
    startAccountEmail: vi.fn().mockResolvedValue({ resend_after: 60, expires_in: 900 }),
    verifyAccountEmail: vi.fn().mockResolvedValue({ merged: false }),
    getDeletionRequest: vi.fn().mockResolvedValue({ request: null, response_working_days: 10, backup_retention_days: 56 }),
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
  await screen.findByRole("heading", { name: "Способы входа" });
  return api;
}

describe("настройки: способы входа", () => {
  beforeEach(() => {
    assign.mockReset();
    Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
  });

  it("почтовый пользователь: Яндекс не привязан, почта показана, логина нет", async () => {
    await show(emailUser);
    expect(screen.getByText("не привязан")).toBeTruthy();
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
    expect(scopesText(["metrika:write"])).toBe("metrika:write");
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

describe("настройки: защитные элементы и состав групп (Issue 865, П7)", () => {
  const yaConnected = { provider: "yandex" as const, status: "connected" as const, scopes: ["metrika:read"], updated_at: null };
  const owner: Me = { ...yandexUser, connections: [yaConnected] };

  it("владелец: выход везде, отзыв доступа Яндекса и запрос удаления на месте; удаление данных последней карточкой, вне групп", async () => {
    await show(owner);
    expect(await screen.findByRole("button", { name: "Выйти на всех устройствах" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Отозвать доступ" })).toBeTruthy();
    const del = await screen.findByRole("button", { name: "Запросить удаление данных" });
    const root = document.querySelector(".scr-settings")!;
    const last = root.lastElementChild as HTMLElement;
    expect(last.contains(del)).toBe(true);
    expect(last.classList.contains("grp")).toBe(false);
    expect(within(last).getByRole("heading", { name: "Удаление данных" })).toBeTruthy();
  });

  it("группы: доступ к Яндексу среди доступов к сервисам, не среди входа; группы подписаны, карточки остаются h2", async () => {
    await show(owner);
    const group = (name: string) => screen.getByRole("group", { name });
    const access = group("Доступы к сервисам");
    expect(within(access).getByRole("heading", { name: "Яндекс ID", level: 2 })).toBeTruthy();
    expect(within(access).getByRole("heading", { name: "Заявки на сайте", level: 2 })).toBeTruthy();
    const login = group("Вход и безопасность");
    expect(within(login).queryByRole("heading", { name: "Яндекс ID" })).toBeNull();
    for (const h of ["Аккаунт", "Способы входа", "Сессии"]) expect(within(login).getByRole("heading", { name: h, level: 2 })).toBeTruthy();
    const pub = group("Публикации и тариф");
    for (const h of ["Публикации", "Тариф и статьи"]) expect(await within(pub).findByRole("heading", { name: h, level: 2 })).toBeTruthy();
  });

  it("участник: кнопки «Отозвать доступ» нет, остальные защитные элементы на месте", async () => {
    await show({ ...owner, membership_role: "member" });
    expect(await screen.findByRole("button", { name: "Выйти на всех устройствах" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Отозвать доступ" })).toBeNull();
    // карточка удаления на месте и последняя, но заявку подает только владелец: кнопки нет, сказано почему
    expect(await screen.findByRole("heading", { name: "Удаление данных" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Запросить удаление данных" })).toBeNull();
    expect(screen.getByText("Заявку на удаление подает и отзывает только владелец клиента.")).toBeTruthy();
  });

  it("все карточки экрана на месте и удаление данных в конце (сайт WordPress)", async () => {
    const wp: Me = { ...owner, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } };
    await show(wp, "/settings", {
      getBlog: vi.fn().mockResolvedValue({ configured: false, state: "not_configured", host: null }),
      getProbe: vi.fn().mockResolvedValue(null),
      getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
      getRepoAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, consent_version: "v" }),
      getPublishConnection: vi.fn().mockResolvedValue({ state: "action_required", kind: "blog", reason: "place_unknown", fix: "place_unknown", handoff: null, handoff_at: null, blog_place: null, blog_url: null }),
      listLeadGoals: vi.fn().mockResolvedValue({ status: "no_goals", goals: [], chosen: [] }),
    });
    for (const h of ["Аккаунт", "Способы входа", "Сессии", "Яндекс ID", "Заявки на сайте", "Правки наших записей на сайте", "Тариф и статьи", "Публикации", "Подключение блога", "Удаление данных"])
      expect((await screen.findAllByRole("heading", { name: h, level: 2 })).length, h).toBeGreaterThan(0);
    const heads = [...document.querySelectorAll(".scr-settings h2")].map((h) => h.textContent);
    expect(heads[heads.length - 1]).toBe("Удаление данных");
  });
});
