import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { emitUnauthorized } from "../api/events";
import type { Api, Me } from "../api/types";
import { RequireAuth, SessionProvider, useSession } from "./session";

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
            </Route>
          </Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}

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
