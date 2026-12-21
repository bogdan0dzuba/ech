import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { emitUnauthorized } from "../api/events";
import type { Api, Me } from "../api/types";
import { clearReturn, rememberReturn } from "./returnTo";
import { RequireAuth, SessionProvider, siteOverviewPath, useSession } from "./session";

const me: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};

function Out() {
  const { logout } = useSession();
  return <button onClick={() => void logout().catch(() => {})}>выйти</button>;
}

function setup(api: Partial<Api>) {
  render(
    <ApiProvider api={api as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={["/"]}>
          <Routes>
            <Route path="/login" element={<p>экран входа</p>} />
            <Route element={<RequireAuth />}>
              <Route index element={<Out />} />
              <Route path="admin/team" element={<p>экран команды</p>} />
            </Route>
          </Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}

describe("возврат после повторного входа (решение 112)", () => {
  it("после входа на «/» открывается страница админки, с которой человек ушел, один раз", async () => {
    clearReturn();
    rememberReturn("/admin/team");
    setup({ me: vi.fn().mockResolvedValue(me) });
    expect(await screen.findByText("экран команды")).toBeTruthy();
    clearReturn();
  });

  it("запись возврата не срабатывает на других страницах, только после входа на «/»", async () => {
    clearReturn();
    rememberReturn("/admin/team");
    render(
      <ApiProvider api={{ me: vi.fn().mockResolvedValue(me) } as unknown as Api}>
        <SessionProvider>
          <MemoryRouter initialEntries={["/settings"]}>
            <Routes>
              <Route element={<RequireAuth />}>
                <Route path="settings" element={<p>настройки</p>} />
                <Route path="admin/team" element={<p>экран команды</p>} />
              </Route>
            </Routes>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    expect(await screen.findByText("настройки")).toBeTruthy();
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByText("экран команды")).toBeNull();
    expect(sessionStorage.getItem("echo.returnTo")).not.toBeNull(); // запись ждет входа на «/»
    clearReturn();
  });

  it("без записи остается на «/»", async () => {
    clearReturn();
    setup({ me: vi.fn().mockResolvedValue(me) });
    expect(await screen.findByText("выйти")).toBeTruthy();
    expect(screen.queryByText("экран команды")).toBeNull();
  });

  it("успешный выход забывает возврат", async () => {
    clearReturn();
    setup({ me: vi.fn().mockResolvedValue(me), logout: vi.fn().mockResolvedValue(undefined) });
    const exit = await screen.findByText("выйти");
    await act(async () => {}); // кнопка видна раньше, чем RequireAuth заберет запись: иначе он уведет на экран команды (Issue #783)
    rememberReturn("/admin/team"); // запись появилась уже после загрузки: ее заберет только выход
    expect(sessionStorage.getItem("echo.returnTo")).not.toBeNull();
    await userEvent.click(exit);
    await screen.findByText("экран входа");
    expect(sessionStorage.getItem("echo.returnTo")).toBeNull();
  });
});

describe("сессия", () => {
  it("аноним попадает на экран входа", async () => {
    setup({ me: vi.fn().mockResolvedValue(null) });
    expect(await screen.findByText("экран входа")).toBeTruthy();
  });

  it("неудачный выход оставляет пользователя внутри: сессия на сервере жива", async () => {
    setup({ me: vi.fn().mockResolvedValue(me), logout: vi.fn().mockRejectedValue(new Error("network")) });
    await userEvent.click(await screen.findByText("выйти"));
    await waitFor(() => expect(screen.queryByText("экран входа")).toBeNull());
    expect(screen.getByText("выйти")).toBeTruthy();
  });

  it("успешный выход ведет на экран входа", async () => {
    setup({ me: vi.fn().mockResolvedValue(me), logout: vi.fn().mockResolvedValue(undefined) });
    await userEvent.click(await screen.findByText("выйти"));
    expect(await screen.findByText("экран входа")).toBeTruthy();
  });

  it("401 посреди работы возвращает на экран входа", async () => {
    setup({ me: vi.fn().mockResolvedValue(me) });
    await screen.findByText("выйти");
    emitUnauthorized();
    expect(await screen.findByText("экран входа")).toBeTruthy();
  });
});

describe("Переход на обзор сайта", () => {
  it("учитывает режим поддержки администратора", () => {
    const admin: Me = { ...me, platform_role: "admin" };
    expect(siteOverviewPath(admin)).toBe("/overview");
    expect(siteOverviewPath({ ...admin, support: { expires_at: "2030-01-01" } })).toBe("/");
    expect(siteOverviewPath(me)).toBe("/");
  });
});
