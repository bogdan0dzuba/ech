import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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

async function show(start: string, who: Me = me) {
  const api = { me: vi.fn().mockResolvedValue(who), logout: vi.fn() } as unknown as Api;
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
                  <Route path="articles/x" element={<span>карточка статьи</span>} />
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

describe("«Меню» в админке", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });
  it("у админа разделы «Управления» и «Работы по сайту» лежат в листе: «Меню» подсвечено", async () => {
    for (const path of ["/admin/clients", "/health"]) {
      document.body.innerHTML = "";
      await show(path, { ...me, platform_role: "admin", admin_sections: ["clients"] });
      expect(bar().getByRole("button", { name: "Меню" }).className, path).toContain("active");
    }
  });

  it("у клиента этих пунктов в листе нет: «Меню» не подсвечено", async () => {
    for (const path of ["/admin/clients", "/health"]) {
      document.body.innerHTML = "";
      await show(path);
      expect(bar().getByRole("button", { name: "Меню" }).className, path).not.toContain("active");
    }
  });
});

describe("вкладки раздела «Статьи»", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });
  afterEach(() => {
    delete (HTMLElement.prototype as unknown as Record<string, unknown>).scrollWidth;
    delete (HTMLElement.prototype as unknown as Record<string, unknown>).clientWidth;
    delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetLeft;
    delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetWidth;
    delete (HTMLElement.prototype as unknown as Record<string, unknown>).scrollTo;
  });

  it("вкладки остаются ссылками раздела, выбранная отмечена", async () => {
    await show("/strategy");
    const tabs = within(screen.getByRole("navigation", { name: "Статьи" }));
    expect(tabs.getAllByRole("link").map((a) => a.textContent)).toEqual(["На согласовании и в работе", "План месяца", "Вышли"]);
    expect(tabs.getByRole("link", { name: "План месяца" }).getAttribute("aria-current")).toBe("page");
    expect(document.querySelector(".stabs-arrow")).toBeNull(); // помещаются: стрелок нет
  });

  it("вкладка «На согласовании» не отмечена текущей на вложенном адресе (end)", async () => {
    await show("/articles/x");
    const tabs = within(screen.getByRole("navigation", { name: "Статьи" }));
    expect(tabs.getByRole("link", { name: "На согласовании и в работе" }).getAttribute("aria-current")).toBeNull();
  });

  it("после перехода внутри раздела активная вкладка снова прокручивается в вид", async () => {
    Object.defineProperty(HTMLElement.prototype, "scrollWidth", { configurable: true, get: () => 600 });
    Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => 300 });
    Object.defineProperty(HTMLElement.prototype, "offsetLeft", { configurable: true, get: () => 200 });
    const scrollTo = vi.fn();
    HTMLElement.prototype.scrollTo = scrollTo as unknown as typeof HTMLElement.prototype.scrollTo;
    await show("/published");
    scrollTo.mockClear();
    fireEvent.click(within(screen.getByRole("navigation", { name: "Статьи" })).getByRole("link", { name: "План месяца" }));
    await screen.findByText("план");
    expect(scrollTo).toHaveBeenCalledWith({ left: 176 });
  });

  it("вкладка в фокусе, видимая частично (под стрелкой), прокручивается в вид; видимая целиком нет", async () => {
    Object.defineProperty(HTMLElement.prototype, "scrollWidth", { configurable: true, get: () => 600 });
    Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => 300 });
    Object.defineProperty(HTMLElement.prototype, "offsetWidth", { configurable: true, get: () => 100 });
    await show("/articles");
    const nav = screen.getByRole("navigation", { name: "Статьи" });
    const link = within(nav).getByRole("link", { name: "План месяца" });
    const scrollTo = vi.fn();
    nav.scrollTo = scrollTo as unknown as typeof nav.scrollTo;
    Object.defineProperty(link, "offsetLeft", { configurable: true, get: () => 280 }); // 280-380 при полосе 0-300: край под стрелкой
    link.focus();
    expect(scrollTo).toHaveBeenCalledWith({ left: 380 - 300 + 24 });
    scrollTo.mockClear();
    Object.defineProperty(link, "offsetLeft", { configurable: true, get: () => 100 }); // 100-200: целиком в виде
    link.blur();
    link.focus();
    expect(scrollTo).not.toHaveBeenCalled();
  });

  it("не помещаются: справа стрелка, после прокрутки появляется и левая", async () => {
    Object.defineProperty(HTMLElement.prototype, "scrollWidth", { configurable: true, get: () => 600 });
    Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => 300 });
    await show("/articles");
    // стрелки скрыты от чтения с экрана и вне порядка Tab: на краю кнопка исчезает, фокус бы потерялся
    const arrow = (side: "l" | "r") => document.querySelector<HTMLButtonElement>(`.stabs-arrow.${side}`);
    await waitFor(() => expect(arrow("r")).not.toBeNull());
    const right = arrow("r")!;
    expect(right.getAttribute("tabindex")).toBe("-1");
    expect(right.getAttribute("aria-hidden")).toBe("true");
    expect(arrow("l")).toBeNull();
    const list = screen.getByRole("navigation", { name: "Статьи" });
    const scrollBy = vi.fn();
    list.scrollBy = scrollBy;
    fireEvent.click(right);
    expect(scrollBy.mock.calls[0][0].left).toBeGreaterThan(0); // вправо это плюс
    list.scrollLeft = 120;
    fireEvent.scroll(list);
    await waitFor(() => expect(arrow("l")).not.toBeNull());
    fireEvent.click(arrow("l")!);
    expect(scrollBy.mock.calls[1][0].left).toBeLessThan(0);
    expect(list.parentElement?.getAttribute("data-left")).toBe("true");
  });
});
