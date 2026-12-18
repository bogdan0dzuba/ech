import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { RequireAuth, SessionProvider } from "../auth/session";
import Layout from "./Layout";
import { ArticlesSection } from "./Sections";

/** Мобильная оболочка кабинета (Issue 865): шапка, нижняя панель, вкладки раздела с прокруткой. */

const me: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};

async function show(start: string) {
  const api = { me: vi.fn().mockResolvedValue(me), logout: vi.fn() } as unknown as Api;
  render(
    <ApiProvider api={api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[start]}>
          <Routes>
            <Route element={<RequireAuth />}>
              <Route element={<Layout />}>
                <Route index element={<span>главная</span>} />
                <Route element={<ArticlesSection />}>
                  <Route path="articles" element={<span>на согласовании</span>} />
                  <Route path="strategy" element={<span>план</span>} />
                  <Route path="published" element={<span>вышли</span>} />
                </Route>
                <Route path="*" element={<span>другой экран</span>} />
              </Route>
            </Route>
          </Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("navigation", { name: "Быстрые разделы" });
}

const bar = () => within(screen.getByRole("navigation", { name: "Быстрые разделы" }));

describe("нижняя панель телефона", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });

  it("на разделе вне панели (Нейросети, Настройки, Уведомления) подсвечено «Меню»", async () => {
    for (const path of ["/ai", "/settings", "/notifications", "/brief"]) {
      document.body.innerHTML = "";
      await show(path);
      expect(bar().getByRole("button", { name: "Меню" }).className, path).toContain("active");
    }
  });

  it("«Меню» отмечено и для чтения с экрана, у похожих адресов (/aix, /settingsx) нет", async () => {
    await show("/ai");
    expect(bar().getByRole("button", { name: "Меню" }).getAttribute("aria-current")).toBe("true");
    for (const path of ["/aix", "/settingsx", "/notificationsx"]) {
      document.body.innerHTML = "";
      await show(path);
      const menu = bar().getByRole("button", { name: "Меню" });
      expect(menu.className, path).not.toContain("active");
      expect(menu.getAttribute("aria-current"), path).toBeNull();
    }
  });

  it("на разделах панели «Меню» не подсвечено", async () => {
    for (const path of ["/", "/analytics", "/articles", "/strategy", "/connect"]) {
      document.body.innerHTML = "";
      await show(path);
      expect(bar().getByRole("button", { name: "Меню" }).className, path).not.toContain("active");
    }
  });
});

describe("шапка телефона", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });

  it("помощь остается ссылкой с понятным названием (на телефоне видна иконка), название сайта в шапке", async () => {
    await show("/");
    const help = screen.getByRole("link", { name: "Нужна помощь" });
    expect(help.querySelector("svg")).not.toBeNull();
    expect(help.className).toContain("tb-help");
    expect(document.querySelector(".topbar .tb-project")?.textContent).toBe("ВентПром");
  });
});

describe("вкладки раздела «Статьи»", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });
  afterEach(() => {
    delete (HTMLElement.prototype as unknown as Record<string, unknown>).scrollWidth;
    delete (HTMLElement.prototype as unknown as Record<string, unknown>).clientWidth;
  });

  it("вкладки остаются ссылками раздела, выбранная отмечена", async () => {
    await show("/strategy");
    const tabs = within(screen.getByRole("navigation", { name: "Статьи" }));
    expect(tabs.getAllByRole("link").map((a) => a.textContent)).toEqual(["На согласовании и в работе", "План месяца", "Вышли"]);
    expect(tabs.getByRole("link", { name: "План месяца" }).getAttribute("aria-current")).toBe("page");
    expect(screen.queryByRole("button", { name: /Прокрутить вкладки/ })).toBeNull(); // помещаются: стрелок нет
  });

  it("не помещаются: справа стрелка, после прокрутки появляется и левая", async () => {
    Object.defineProperty(HTMLElement.prototype, "scrollWidth", { configurable: true, get: () => 600 });
    Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => 300 });
    await show("/articles");
    expect(screen.getByRole("button", { name: "Прокрутить вкладки вправо" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Прокрутить вкладки влево" })).toBeNull();
    const list = screen.getByRole("navigation", { name: "Статьи" });
    list.scrollLeft = 120;
    fireEvent.scroll(list);
    expect(await screen.findByRole("button", { name: "Прокрутить вкладки влево" })).toBeTruthy();
    expect(list.parentElement?.getAttribute("data-left")).toBe("true");
  });
});
