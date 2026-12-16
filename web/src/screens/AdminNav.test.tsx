import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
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

function Where() {
  return <span data-testid="where">{useLocation().pathname}</span>;
}
const ADMIN_GROUP = "Управление · для админов";

async function show(role: Me["platform_role"], sections: string[] = ["finance", "audit", "ai_keys"], who: Me = me(role, sections), start = "/") {
  const logout = vi.fn().mockResolvedValue(undefined);
  const api = { me: vi.fn().mockResolvedValue(who), logout } as unknown as Api;
  render(
    <ApiProvider api={api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[start]}>
          <Routes>
            <Route element={<RequireAuth />}>
              <Route element={<Layout />}>
                <Route index element={<span>экран</span>} />
                <Route path="settings" element={<Where />} />
                <Route path="notifications" element={<span>уведомления</span>} />
              </Route>
            </Route>
          </Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByText(start === "/" ? "экран" : "уведомления");
  return { logout };
}

describe("пункт «Ключи ИИ» в меню", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });

  it("клиент без роли его не видит и админского блока нет", async () => {
    await show("client");
    expect(screen.queryByRole("link", { name: /Ключи и боты/ })).toBeNull();
    expect(screen.queryByRole("group", { name: ADMIN_GROUP })).toBeNull();
    expect(screen.getAllByRole("link", { name: /О компании/ }).length).toBeGreaterThan(0);
  });

  for (const role of ["admin", "super_admin"] as const) {
    it(`${role} видит его в сером блоке «${ADMIN_GROUP}» с замком, без слова «Админка»`, async () => {
      await show(role);
      const group = screen.getByRole("group", { name: ADMIN_GROUP });
      expect(group.textContent).toContain(ADMIN_GROUP);
      expect(group.querySelector("svg.ico")).toBeTruthy();
      expect(document.body.textContent).not.toContain("Админка");
      expect(document.querySelector(".admin-badge")).toBeNull();
      const link = screen.getByRole("link", { name: /Ключи и боты/ });
      expect(group.contains(link)).toBe(true);
      expect(link.getAttribute("href")).toBe("/admin/ai-keys");
      // «Telegram-бот» не отдельный пункт: он вкладка внутри «Ключи и боты»
      expect(screen.queryByRole("link", { name: /Telegram-бот/ })).toBeNull();
    });
  }
});

describe("пункт «Команда» в меню", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });

  it("суперадмин видит его в админском блоке", async () => {
    await show("super_admin");
    const group = screen.getByRole("group", { name: ADMIN_GROUP });
    const link = screen.getByRole("link", { name: /Команда/ });
    expect(group.contains(link)).toBe(true);
    expect(link.getAttribute("href")).toBe("/admin/team");
  });

  it("админ его не видит, но «Ключи и боты» остаются", async () => {
    await show("admin");
    expect(screen.queryByRole("link", { name: /Команда/ })).toBeNull();
    expect(screen.getByRole("link", { name: /Ключи и боты/ })).toBeTruthy();
  });

  it("клиент не видит ни пункта, ни админского блока", async () => {
    await show("client");
    expect(screen.queryByRole("link", { name: /Команда/ })).toBeNull();
    expect(screen.queryByRole("group", { name: ADMIN_GROUP })).toBeNull();
  });
});

describe("кнопка аккаунта и меню аккаунта", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });
  const account = () => screen.getByRole("button", { name: /Иван Петров/ });

  it("вошел через Яндекс: имя и логин на разных строках", async () => {
    await show("client");
    const btn = within(account());
    expect(btn.getByText("Иван Петров")).toBeTruthy();
    expect(btn.getByText("ivan")).toBeTruthy();
    expect(btn.getByText("И")).toBeTruthy();
  });

  it("вошел по почте (логин Яндекса null): имя и почта, без «null»", async () => {
    await show("client", undefined, emailMe);
    const btn = within(account());
    expect(btn.getByText("ivan@example.ru")).toBeTruthy();
    expect(document.body.textContent).not.toContain("null");
  });

  it("клиент: роли в кнопке нет, пакета и тарифа нигде нет", async () => {
    await show("client");
    expect(within(account()).queryByText(/Админ|Суперадмин/)).toBeNull();
    expect(document.body.textContent).not.toMatch(/Пакет|Тариф/);
  });

  it("admin и super_admin: третьей строкой роль", async () => {
    await show("admin");
    expect(within(account()).getByText("Админ")).toBeTruthy();
  });

  it("super_admin: третьей строкой «Суперадмин»", async () => {
    await show("super_admin");
    expect(within(account()).getByText("Суперадмин")).toBeTruthy();
  });

  it("меню закрыто по умолчанию, по клику открывается: шапка, «Настройки аккаунта», «Выйти»", async () => {
    const user = userEvent.setup();
    await show("client");
    expect(account().getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("menu")).toBeNull();
    await user.click(account());
    expect(account().getAttribute("aria-expanded")).toBe("true");
    const menu = within(screen.getByRole("menu"));
    expect(menu.getByText("Иван Петров")).toBeTruthy();
    expect(menu.getByText(/^Яндекс ID привязан/)).toBeTruthy();
    expect(menu.getByRole("menuitem", { name: "Настройки аккаунта" })).toBeTruthy();
    expect(menu.getByRole("menuitem", { name: "Выйти" })).toBeTruthy();
    // фокус сразу на первом пункте: меню доступно с клавиатуры
    expect(document.activeElement).toBe(menu.getByRole("menuitem", { name: "Настройки аккаунта" }));
  });

  it("вход по почте: в шапке «Яндекс ID не привязан»", async () => {
    const user = userEvent.setup();
    await show("client", undefined, emailMe);
    await user.click(account());
    expect(within(screen.getByRole("menu")).getByText("Яндекс ID не привязан")).toBeTruthy();
  });

  it("«Настройки аккаунта» ведет на /settings и закрывает меню", async () => {
    const user = userEvent.setup();
    await show("client");
    await user.click(account());
    const link = screen.getByRole("menuitem", { name: "Настройки аккаунта" });
    expect(link.getAttribute("href")).toBe("/settings");
    await user.click(link);
    expect(screen.getByTestId("where").textContent).toBe("/settings");
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("«Выйти» вызывает выход", async () => {
    const user = userEvent.setup();
    const { logout } = await show("client");
    await user.click(account());
    await user.click(screen.getByRole("menuitem", { name: "Выйти" }));
    expect(logout).toHaveBeenCalledTimes(1);
  });

  it("закрывается по Escape и возвращает фокус на кнопку", async () => {
    const user = userEvent.setup();
    await show("client");
    await user.click(account());
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).toBeNull();
    expect(document.activeElement).toBe(account());
  });

  it("закрывается по клику вне меню", async () => {
    const user = userEvent.setup();
    await show("client");
    await user.click(account());
    await user.click(screen.getByText("экран"));
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("стрелки вниз и вверх двигают фокус по пунктам", async () => {
    const user = userEvent.setup();
    await show("client");
    await user.click(account());
    await user.keyboard("{ArrowDown}");
    expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: "Уведомления" }));
    await user.keyboard("{ArrowDown}");
    expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: "Выйти" }));
    await user.keyboard("{ArrowUp}{ArrowUp}");
    expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: "Настройки аккаунта" }));
  });

  it("«Уведомления» в меню аккаунта, а не в списке разделов", async () => {
    await show("client");
    expect(within(screen.getByRole("navigation", { name: "Разделы кабинета" })).queryByRole("link", { name: "Уведомления" })).toBeNull();
    await userEvent.setup().click(account());
    expect(screen.getByRole("menuitem", { name: "Уведомления" }).getAttribute("href")).toBe("/notifications");
  });
});

describe("меню клиента: подписи и пункты", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });
  const sideLinks = () => within(screen.getByRole("navigation", { name: "Разделы кабинета" }));

  it("Обзор, Статьи, Подключения, О компании ведут на свои адреса; старых подписей нет", async () => {
    await show("client");
    const nav = sideLinks();
    expect(nav.getByRole("link", { name: "Обзор" }).getAttribute("href")).toBe("/");
    expect(nav.getByRole("link", { name: "Статьи" }).getAttribute("href")).toBe("/articles");
    expect(nav.getByRole("link", { name: "Подключения" }).getAttribute("href")).toBe("/connect");
    expect(nav.getByRole("link", { name: "О компании" }).getAttribute("href")).toBe("/brief");
    for (const old of ["Блог", "Подключение", "Бриф"]) expect(nav.queryByRole("link", { name: old })).toBeNull();
  });

  it("на «Уведомлениях» подсвечены «Настройки»", async () => {
    await show("client", undefined, undefined, "/notifications");
    const link = sideLinks().getByRole("link", { name: /Настройки/ });
    expect(link.className).toContain("active");
    expect(link.getAttribute("aria-current")).toBe("page");
  });

  it("«Настройки» последним пунктом меню клиента (решение 134), «Настройки аккаунта» остаются и в меню аккаунта", async () => {
    await show("client");
    const link = sideLinks().getByRole("link", { name: /Настройки/ });
    expect(link.getAttribute("href")).toBe("/settings");
  });

  it("«Аналитика» с пометкой «скоро»: не ссылка и не кнопка; «Нейросети» ссылкой (Issue #610); «Диагностика» не показывается (есть «План оптимизации»)", async () => {
    await show("client");
    const nav = sideLinks();
    expect(nav.queryByText("Диагностика")).toBeNull();
    expect(nav.getByRole("link", { name: "Нейросети" }).getAttribute("href")).toBe("/ai");
    expect(nav.getByText("Нейросети").closest(".nav-soon")).toBeNull();
    for (const label of ["Аналитика"]) {
      expect(nav.queryByRole("link", { name: new RegExp(label) })).toBeNull();
      const item = nav.getByText(label).closest(".nav-soon");
      expect(item).toBeTruthy();
      expect(item?.tagName).not.toBe("A");
      expect(item?.querySelector("a, button")).toBeNull();
      expect(item?.textContent).toContain("скоро");
    }
  });

  it("карточка сайта: имя клиента и адрес (сайт не указан)", async () => {
    await show("client");
    const side = within(document.querySelector(".side") as HTMLElement);
    expect(side.getByText("ВентПром")).toBeTruthy();
    expect(side.getByText("сайт не указан")).toBeTruthy();
  });

  it("мобильная панель: Обзор, Статьи, Подключения, Меню", async () => {
    await show("client");
    const bar = within(screen.getByRole("navigation", { name: "Быстрые разделы" }));
    expect(bar.getAllByRole("link").map((a) => a.textContent)).toEqual(["Обзор", "Статьи", "Подключения"]);
    expect(bar.getByRole("button", { name: "Меню" })).toBeTruthy();
  });

  it("«Меню» открывает лист с тем же содержимым и кнопкой аккаунта", async () => {
    const user = userEvent.setup();
    await show("admin");
    await user.click(within(screen.getByRole("navigation", { name: "Быстрые разделы" })).getByRole("button", { name: "Меню" }));
    const sheet = within(screen.getByRole("dialog", { name: "Меню кабинета" }));
    expect(sheet.getByRole("link", { name: "Статьи" })).toBeTruthy();
    expect(sheet.getByRole("group", { name: ADMIN_GROUP })).toBeTruthy();
    expect(sheet.getByRole("button", { name: /Иван Петров/ })).toBeTruthy();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("пункты меню по открытым разделам", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });
  const names = ["Финансы", "Журнал", "Ключи и боты", "Команда"];
  const visible = () => names.filter((n) => screen.queryByRole("link", { name: new RegExp(n) }));

  it("админ видит только открытые ему разделы", async () => {
    await show("admin", ["ai_keys"]);
    expect(visible()).toEqual(["Ключи и боты"]);
  });

  it("админ с finance и audit: два пункта, «Команда» не видна даже при ключе team", async () => {
    await show("admin", ["finance", "audit", "team"]);
    expect(visible()).toEqual(["Финансы", "Журнал"]);
  });

  it("админ без разделов: в блоке только «Защита входа»", async () => {
    await show("admin", []);
    expect(screen.getByRole("group", { name: ADMIN_GROUP })).toBeTruthy();
    expect(visible()).toEqual([]);
    expect(screen.getByRole("link", { name: /Защита входа/ })).toBeTruthy();
  });

  it("админ с разделом без экрана админки (статьи): в блоке только «Защита входа»", async () => {
    await show("admin", ["articles"]);
    expect(visible()).toEqual([]);
    expect(screen.getByRole("link", { name: /Защита входа/ })).toBeTruthy();
  });

  it("суперадмин видит все пункты, даже если admin_sections пуст", async () => {
    await show("super_admin", []);
    expect(visible()).toEqual(names);
  });

  it("клиент с admin_sections в ответе пунктов не видит", async () => {
    await show("client", ["finance"]);
    expect(visible()).toEqual([]);
    expect(screen.queryByRole("group", { name: ADMIN_GROUP })).toBeNull();
  });
});
