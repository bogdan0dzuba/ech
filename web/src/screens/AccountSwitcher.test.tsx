import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ACCOUNT_HEADER, expectedAccount, onAccountChanged, setExpectedAccount } from "../api/account";
import { createHttpApi, normalizeBrowserAccounts } from "../api/client";
import { ApiProvider } from "../api/context";
import { activeProject, setActiveProject } from "../api/project";
import { ApiRequestError, type Api, type BrowserAccount, type Me } from "../api/types";
import { pageNav } from "../auth/accountSwitch";
import { RequireAuth, SessionProvider } from "../auth/session";
import { ToastHost } from "../ui/kit";
import Layout from "./Layout";
import Login from "./Login";

const me: Me = {
  user: { id: "u-client", display_name: "Клиент", yandex_login: null, email: "client@mail.ru", yandex_linked: false },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};
const current: BrowserAccount = { key: "a".repeat(20), name: null, hint: "c•••@m•••.ru", role: "client", method: "email", current: true };
const admin: BrowserAccount = { key: "b".repeat(20), name: "Богдан", hint: "bo•••", role: "super_admin", method: "yandex", current: false };

let home: ReturnType<typeof vi.fn>;
let reload: ReturnType<typeof vi.fn>;

function makeApi(over: Record<string, unknown> = {}) {
  return {
    me: vi.fn().mockResolvedValue(me),
    logout: vi.fn().mockResolvedValue(undefined),
    browserAccounts: vi.fn().mockResolvedValue([current, admin]),
    switchAccount: vi.fn().mockResolvedValue(undefined),
    logoutBrowser: vi.fn().mockResolvedValue(undefined),
    authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true, password: false }),
    startLogin: vi.fn().mockResolvedValue("https://oauth.yandex.ru/authorize?x=1"),
    startEmailLogin: vi.fn().mockResolvedValue({ resend_after: 60, expires_in: 900 }),
    verifyEmailLogin: vi.fn().mockResolvedValue({ created: false, password_offer: false }),
    ...over,
  };
}

function show(api: ReturnType<typeof makeApi>, start = "/") {
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[start]}>
          <ToastHost />
          <Routes>
            <Route path="/login" element={<Login />} />
            <Route element={<RequireAuth />}>
              <Route element={<Layout />}>
                <Route index element={<span>экран</span>} />
              </Route>
            </Route>
          </Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}

const accountButton = () => screen.getAllByRole("button", { name: /Клиент/ })[0];

beforeEach(() => {
  window.scrollTo = vi.fn();
  home = vi.fn();
  reload = vi.fn();
  vi.spyOn(pageNav, "home").mockImplementation(home as unknown as () => void);
  vi.spyOn(pageNav, "reload").mockImplementation(reload as unknown as () => void);
  setActiveProject(null);
  setExpectedAccount(null);
});
afterEach(() => vi.restoreAllMocks());

describe("смена аккаунта в меню аккаунта", () => {
  it("показывает другие аккаунты браузера с маской и ролью, текущего в списке нет", async () => {
    const user = userEvent.setup();
    show(makeApi());
    await screen.findByText("экран");
    await user.click(accountButton());
    const item = await screen.findByRole("menuitem", { name: /Перейти: Богдан/ });
    expect(item.textContent).toContain("bo•••");
    expect(item.textContent).toContain("Суперадмин");
    expect(screen.queryByRole("menuitem", { name: /c•••@m•••\.ru/ })).toBeNull();
    expect(screen.getByRole("menuitem", { name: "Добавить аккаунт" }).getAttribute("href")).toBe("/login?add=1");
    expect(screen.getByRole("menuitem", { name: "Выйти из всех аккаунтов" })).toBeTruthy();
  });

  it("смена: запрос серверу, вкладка забывает проект и аккаунт, страница загружается заново", async () => {
    const user = userEvent.setup();
    const api = makeApi();
    show(api);
    await screen.findByText("экран");
    expect(expectedAccount()).toBe("u-client");
    expect(activeProject()).toBe("c");
    await user.click(accountButton());
    await user.click(await screen.findByRole("menuitem", { name: /Перейти: Богдан/ }));
    await waitFor(() => expect(home).toHaveBeenCalledTimes(1));
    expect(api.switchAccount).toHaveBeenCalledWith(admin.key);
    expect(activeProject()).toBeNull();
    expect(expectedAccount()).toBeNull();
    expect(localStorage.getItem("echo.accountChanged")).not.toBeNull();
  });

  it("закончившийся вход: понятное сообщение, страница не перезагружается", async () => {
    const user = userEvent.setup();
    show(makeApi({ switchAccount: vi.fn().mockRejectedValue(new ApiRequestError("account_not_found", 404)) }));
    await screen.findByText("экран");
    await user.click(accountButton());
    await user.click(await screen.findByRole("menuitem", { name: /Перейти: Богдан/ }));
    expect(await screen.findByText(/Этот вход закончился/)).toBeTruthy();
    expect(home).not.toHaveBeenCalled();
    expect(expectedAccount()).toBe("u-client");
  });

  it("одного аккаунта: только «Добавить аккаунт», без «Выйти из всех»", async () => {
    const user = userEvent.setup();
    show(makeApi({ browserAccounts: vi.fn().mockResolvedValue([current]) }));
    await screen.findByText("экран");
    await user.click(accountButton());
    await screen.findByRole("menuitem", { name: "Добавить аккаунт" });
    expect(screen.queryByRole("menuitem", { name: "Выйти из всех аккаунтов" })).toBeNull();
    expect(screen.queryByRole("menuitem", { name: /Перейти:/ })).toBeNull();
  });

  it("«Выйти из всех аккаунтов» выходит и ведет на вход", async () => {
    const user = userEvent.setup();
    const api = makeApi();
    show(api);
    await screen.findByText("экран");
    await user.click(accountButton());
    const outAll = await screen.findByRole("menuitem", { name: "Выйти из всех аккаунтов" });
    api.browserAccounts.mockResolvedValue([]); // после выхода в браузере аккаунтов нет
    await user.click(outAll);
    await screen.findByRole("heading", { name: "Вход в кабинет" });
    expect(api.logoutBrowser).toHaveBeenCalled();
    expect(activeProject()).toBeNull();
  });

  it("сервер ответил 409 account_changed: вкладка перезагружается", async () => {
    show(makeApi());
    await screen.findByText("экран");
    const f = vi.fn().mockResolvedValue(new Response(JSON.stringify({ error: "account_changed" }), { status: 409 }));
    await expect(createHttpApi("https://api.test", f as unknown as typeof fetch).listProjects()).rejects.toBeInstanceOf(ApiRequestError);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(activeProject()).toBeNull();
  });

  it("смена аккаунта в другой вкладке (событие storage) перезагружает эту", async () => {
    show(makeApi());
    await screen.findByText("экран");
    window.dispatchEvent(new StorageEvent("storage", { key: "echo.accountChanged", newValue: "1" }));
    expect(reload).toHaveBeenCalledTimes(1);
  });
});

describe("экран входа и несколько аккаунтов", () => {
  it("после выхода предлагает продолжить как другой аккаунт браузера", async () => {
    const user = userEvent.setup();
    const api = makeApi({ me: vi.fn().mockResolvedValue(null), browserAccounts: vi.fn().mockResolvedValue([admin]) });
    show(api, "/login");
    await screen.findByRole("heading", { name: "Продолжить как" });
    await user.click(screen.getByRole("button", { name: /Богдан/ }));
    await waitFor(() => expect(home).toHaveBeenCalled());
    expect(api.switchAccount).toHaveBeenCalledWith(admin.key);
  });

  it("«Добавить аккаунт» открывает вход поверх входа и после входа загружает страницу заново", async () => {
    const user = userEvent.setup();
    const api = makeApi();
    show(api, "/login?add=1");
    await screen.findByRole("heading", { name: "Добавить аккаунт" });
    expect(screen.queryByRole("heading", { name: "Продолжить как" })).toBeNull();
    await screen.findByRole("button", { name: "Получить код" });
    await user.click(screen.getByRole("checkbox", { name: /Согласен/ }));
    await user.type(screen.getByLabelText("Почта"), "second@mail.ru");
    await user.click(screen.getByRole("button", { name: "Получить код" }));
    await user.type(await screen.findByLabelText("Код из письма"), "123456");
    await user.click(screen.getByRole("button", { name: "Войти" }));
    await waitFor(() => expect(home).toHaveBeenCalledTimes(1));
    expect(api.me).toHaveBeenCalledTimes(1); // сессию не перечитывали поверх прежнего состояния
    expect(activeProject()).toBeNull();
  });

  it("без add=1 вошедший уходит с экрана входа, как раньше", async () => {
    show(makeApi(), "/login");
    await screen.findByText("экран");
  });
});

describe("заголовок аккаунта вкладки", () => {
  it("идет с запросами /api и не идет с маршрутами входа", async () => {
    setExpectedAccount("u1");
    const f = vi.fn().mockImplementation(async () => new Response(JSON.stringify({ accounts: [] }), { status: 200 }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await api.browserAccounts();
    await api.listProjects().catch(() => undefined);
    await api.logout().catch(() => undefined);
    await api.switchAccount("a".repeat(20)).catch(() => undefined);
    const headers = f.mock.calls.map((c) => (c[1] as RequestInit).headers as Record<string, string>);
    expect(headers[0][ACCOUNT_HEADER]).toBeUndefined();
    expect(headers[1][ACCOUNT_HEADER]).toBe("u1");
    expect(headers[2][ACCOUNT_HEADER]).toBe("u1"); // выход из вкладки под прежним аккаунтом сервер отклонит
    expect(headers[3][ACCOUNT_HEADER]).toBeUndefined();
  });

  it("событие 409 сбрасывает ожидаемый аккаунт", () => {
    setExpectedAccount("u1");
    const seen = vi.fn();
    const off = onAccountChanged(seen);
    return createHttpApi("https://api.test", (async () => new Response(JSON.stringify({ error: "account_changed" }), { status: 409 })) as unknown as typeof fetch)
      .me()
      .catch(() => {
        expect(seen).toHaveBeenCalled();
        expect(expectedAccount()).toBeNull();
        off();
      });
  });

  it("разбор списка отбрасывает записи с чужим видом ключа и неизвестной ролью", () => {
    const list = normalizeBrowserAccounts({
      accounts: [admin, { ...admin, key: "x" }, { ...admin, role: "root" }, { ...current, name: "  " }, null],
    });
    expect(list.map((a) => a.key)).toEqual([admin.key, current.key]);
    expect(list[1].name).toBeNull();
  });
});
