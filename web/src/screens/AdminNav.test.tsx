import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { RequireAuth, SessionProvider } from "../auth/session";
import Layout from "./Layout";

const me = (role: Me["platform_role"], sections: string[] = []): Me => ({
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: role,
  membership_role: "owner",
  admin_sections: sections,
  connections: [],
  site: null,
});

const emailMe: Me = { ...me("client"), user: { id: "u", display_name: "Иван Петров", yandex_login: null, email: "ivan@example.ru", yandex_linked: false } };

async function show(role: Me["platform_role"], sections: string[] = ["finance", "audit", "ai_keys"], who: Me = me(role, sections)) {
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
    await show("client", undefined, emailMe);
    expect(screen.getByText("Иван Петров · ivan@example.ru")).toBeTruthy();
    expect(document.body.textContent).not.toContain("null");
  });
});

describe("пункты меню по открытым разделам", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });
  const names = ["Финансы", "Журнал", "Ключи ИИ", "Команда"];
  const visible = () => names.filter((n) => screen.queryByRole("link", { name: new RegExp(n) }));

  it("админ видит только открытые ему разделы", async () => {
    await show("admin", ["ai_keys"]);
    expect(visible()).toEqual(["Ключи ИИ"]);
  });

  it("админ с finance и audit: два пункта, «Команда» не видна даже при ключе team", async () => {
    await show("admin", ["finance", "audit", "team"]);
    expect(visible()).toEqual(["Финансы", "Журнал"]);
  });

  it("админ без разделов: блока «Админка» нет", async () => {
    await show("admin", []);
    expect(screen.queryByRole("group", { name: "Админка" })).toBeNull();
    expect(visible()).toEqual([]);
  });

  it("админ с разделами без экранов админки (клиенты, статьи): блока «Админка» нет", async () => {
    await show("admin", ["clients", "articles"]);
    expect(screen.queryByRole("group", { name: "Админка" })).toBeNull();
  });

  it("суперадмин видит все пункты, даже если admin_sections пуст", async () => {
    await show("super_admin", []);
    expect(visible()).toEqual(names);
  });

  it("клиент с admin_sections в ответе пунктов не видит", async () => {
    await show("client", ["finance"]);
    expect(visible()).toEqual([]);
    expect(screen.queryByRole("group", { name: "Админка" })).toBeNull();
  });
});
