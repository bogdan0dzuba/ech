import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { RequireAuth, SessionProvider } from "../auth/session";
import Layout from "./Layout";


const me = (role: Me["platform_role"]): Me => ({
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true, has_password: false },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: role,
  membership_role: "owner",
  connections: [],
  site: null,
});

const emailMe: Me = { ...me("client"), user: { id: "u", display_name: "Иван Петров", yandex_login: null, email: "ivan@example.ru", yandex_linked: false, has_password: false } };

async function show(role: Me["platform_role"], who: Me = me(role)) {
  const api = { me: vi.fn().mockResolvedValue(who) } as unknown as Api;
  render(
    <ApiProvider api={api}>
      <SessionProvider>
        <MemoryRouter>
          <Routes>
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
  await screen.findByText("экран");
}

describe("пункт «Ключи ИИ» в меню", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });

  it("клиент без роли его не видит и блока «Админка» нет", async () => {
    await show("client");
    expect(screen.queryByRole("link", { name: /Ключи ИИ/ })).toBeNull();
    expect(screen.queryByRole("group", { name: "Админка" })).toBeNull();
    expect(screen.getAllByRole("link", { name: /Бриф/ }).length).toBeGreaterThan(0);
  });

  for (const role of ["admin", "super_admin"] as const) {
    it(`${role} видит его в отдельном блоке «Админка» со значком «Админ»`, async () => {
      await show(role);
      const group = screen.getByRole("group", { name: "Админка" });
      expect(group.textContent).toContain("Админ");
      const link = screen.getByRole("link", { name: /Ключи ИИ/ });
      expect(group.contains(link)).toBe(true);
      expect(link.getAttribute("href")).toBe("/admin/ai-keys");
    });
  }
});

describe("пункт «Команда» в меню", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });

  it("суперадмин видит его в блоке «Админка»", async () => {
    await show("super_admin");
    const group = screen.getByRole("group", { name: "Админка" });
    const link = screen.getByRole("link", { name: /Команда/ });
    expect(group.contains(link)).toBe(true);
    expect(link.getAttribute("href")).toBe("/admin/team");
  });

  it("админ его не видит, но «Ключи ИИ» остаются", async () => {
    await show("admin");
    expect(screen.queryByRole("link", { name: /Команда/ })).toBeNull();
    expect(screen.getByRole("link", { name: /Ключи ИИ/ })).toBeTruthy();
  });

  it("клиент не видит ни пункта, ни блока «Админка»", async () => {
    await show("client");
    expect(screen.queryByRole("link", { name: /Команда/ })).toBeNull();
    expect(screen.queryByRole("group", { name: "Админка" })).toBeNull();
  });
});

describe("подпись пользователя в меню", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });

  it("вошел через Яндекс: имя и логин", async () => {
    await show("client");
    expect(screen.getByText("Иван Петров · ivan")).toBeTruthy();
  });

  it("вошел по почте (логин Яндекса null): имя и почта, без «null»", async () => {
    await show("client", emailMe);
    expect(screen.getByText("Иван Петров · ivan@example.ru")).toBeTruthy();
    expect(document.body.textContent).not.toContain("null");
  });
});
