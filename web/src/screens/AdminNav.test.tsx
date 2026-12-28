import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Engine, Me } from "../api/types";
import { RequireAuth, SessionProvider } from "../auth/session";
import Layout, { ADMIN_NAV, manageNav, visibleAdminItems } from "./Layout";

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
function Address() {
  const { pathname, search } = useLocation();
  return <span data-testid="at">{pathname + search}</span>;
}
/** Меню управления: подписи по порядку и адреса. */
const manage = () => Array.from(screen.queryByRole("navigation", { name: "Управление" })?.querySelectorAll("a") ?? []);
const labels = () => manage().map((x) => x.textContent);
const active = () => manage().filter((x) => x.classList.contains("active")).map((x) => x.textContent);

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
                <Route path="admin/:section/*" element={<span>{start === "/" ? "экран" : "уведомления"}</span>} />
                <Route path="settings" element={<Where />} />
                <Route path="notifications" element={<span>уведомления</span>} />
                {/* вкладки разделов: /brief, /published, /strategy */}
                <Route path="*" element={<span>уведомления</span>} />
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

describe("меню управления (Issue #1671)", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });

  it("клиент его не видит, технических экранов в меню тоже нет", async () => {
    await show("client");
    expect(manage()).toEqual([]);
    expect(screen.getAllByRole("link", { name: /Аналитика/ }).length).toBeGreaterThan(0);
    // технические экраны клиенту в меню не показываются (решение 134): группа «Работа по сайту» только у команды
    expect(screen.queryByRole("group", { name: /Работа по сайту/ })).toBeNull();
    expect(screen.queryByRole("link", { name: "Здоровье сайта" })).toBeNull();
  });

  it.each([
    ["владелец", "super_admin", [], ["Клиенты", "Финансы", "Продажи", "Команда", "Настройки"]],
    ["менеджер", "admin", ["clients", "service_packages", "tariffs", "receipts", "leads"], ["Клиенты", "Продажи", "Настройки"]],
    ["совладелец", "admin", ["clients", "finance_view", "leads"], ["Клиенты", "Финансы", "Продажи", "Настройки"]],
    ["технический специалист", "admin", ["ai_keys", "audit"], ["Мои сайты", "Настройки"]],
    ["без разделов", "admin", [], ["Мои сайты", "Настройки"]],
    ["раздел без экрана управления", "admin", ["articles"], ["Мои сайты", "Настройки"]],
    ["«Команда» админу не открывается и ключом", "admin", ["finance", "team"], ["Мои сайты", "Финансы", "Настройки"]],
    ["только поступления", "admin", ["receipts"], ["Мои сайты", "Поступления", "Настройки"]],
  ] as const)("%s: только открытое ему, одной строкой", async (_who, role, sections, expected) => {
    await show(role, [...sections], undefined, "/admin/clients");
    expect(labels()).toEqual(expected);
  });

  it("у каждого экрана управления подсвечен ровно один пункт, при любом наборе прав", () => {
    const sections = [...new Set(ADMIN_NAV.map((x) => x.section).filter((x): x is string => Boolean(x)))];
    const on = (path: string, to: string) => path === to || path.startsWith(`${to}/`);
    for (let mask = 0; mask < 2 ** sections.length; mask++) {
      const who = me("admin", sections.filter((_, i) => mask & (1 << i)));
      const nav = manageNav(who);
      expect(nav.length).toBeLessThanOrEqual(5);
      for (const { to } of visibleAdminItems(who)) {
        const lit = nav.filter((x) => on(to, x.to) || x.also?.some((a) => on(to, a)));
        expect(lit.map((x) => x.label), `${who.admin_sections.join()} ${to}`).toHaveLength(1);
      }
    }
  });

  it("«Финансы» совладельца ведут на просмотр, с полным правом тоже", async () => {
    const to = () => manage().find((x) => x.textContent === "Финансы")?.getAttribute("href");
    await show("admin", ["finance_view"], undefined, "/admin/clients");
    expect(to()).toBe("/admin/finance/view");
    cleanup();
    await show("admin", ["finance", "finance_view"], undefined, "/admin/clients");
    expect(to()).toBe("/admin/finance/view");
  });

  it.each([
    ["/admin/leads", "Продажи"], ["/admin/site-audit", "Продажи"], ["/admin/telegram-bot", "Настройки"], ["/admin/vk-key", "Настройки"], ["/admin/audit", "Настройки"],
    ["/admin/security", "Настройки"], ["/admin/settings", "Настройки"], ["/admin/finance/tariffs", "Финансы"], ["/admin/finance", "Финансы"], ["/admin/finance/view/account", "Финансы"], ["/admin/team", "Команда"],
  ])("на %s подсвечен пункт «%s»", async (path, label) => {
    await show("super_admin", [], undefined, path);
    expect(active()).toEqual([label]);
  });

  it("полосы «Сайт отключен» и «Подключить заново» стоят на экранах этого сайта, а в управлении их нет", async () => {
    const off: Me = { ...me("super_admin"), client: { id: "c", name: "К", slug: "k", site_off: { at: "2026-12-19T10:00:00Z" } } as Me["client"],
      connections: [{ provider: "yandex", status: "action_required", scopes: [], updated_at: null }] as unknown as Me["connections"] };
    await show("super_admin", undefined, off, "/analytics");
    expect(screen.getByText(/Сайт отключен/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Подключить заново" })).toBeTruthy();
    cleanup();
    await show("super_admin", undefined, off, "/admin/clients");
    expect(screen.queryByText(/Сайт отключен/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Подключить заново" })).toBeNull();
  });

  it("кабинет сайта у админа без меню управления: шапка клиента и кнопка «В управление»", async () => {
    await show("admin", ["clients", "finance"], undefined, "/analytics");
    expect(document.querySelector(".v10-managed")).toBeNull();
    expect(manage()).toEqual([]);
    expect(screen.queryByRole("link", { name: "Финансы" })).toBeNull();
    expect(screen.getByRole("navigation", { name: "Разделы кабинета" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "В управление" }).getAttribute("href")).toBe("/admin/clients");
  });

  it("меню стоит в шапке на любой ширине: боковой панели, кнопки «Открыть меню» и выбора сайта в управлении нет", async () => {
    await show("super_admin", [], undefined, "/admin/clients");
    expect(screen.getByRole("navigation", { name: "Управление" }).closest(".v10-header")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Открыть меню|Сменить сайт/ })).toBeNull();
    expect(screen.getAllByRole("button", { name: /Иван Петров/ })).toHaveLength(1);
    expect(document.body.textContent).not.toContain("Админка");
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
    expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: "Добавить аккаунт" }));
    await user.keyboard("{ArrowDown}");
    expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: "Выйти" }));
    await user.keyboard("{ArrowUp}{ArrowUp}{ArrowUp}");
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

  it("шесть разделов по порядку: Обзор, Аналитика, Статьи, Нейросети, Подключения, Настройки", async () => {
    await show("client");
    const nav = sideLinks();
    const names = nav.getAllByRole("link").map((a) => [a.textContent, a.getAttribute("href")]);
    expect(names).toEqual([
      ["Обзор", "/"],
      ["Аналитика", "/analytics"],
      ["Статьи", "/articles"],
      ["Нейросети", "/ai"],
      ["Подключения", "/connect"],
      ["Настройки", "/settings"],
    ]);
    for (const old of ["Главная", "Вышедшие", "Стратегия", "О компании", "План оптимизации", "Безопасная правка", "Аудит сайта", "Здоровье сайта"]) expect(nav.queryByRole("link", { name: old })).toBeNull();
    expect(document.querySelector(".nav-soon")).toBeNull();
  });

  for (const [path, label] of [["/brief", "Настройки"], ["/published", "Статьи"], ["/strategy", "Статьи"]] as const) {
    it(`на ${path} подсвечен раздел «${label}»`, async () => {
      await show("client", undefined, undefined, path);
      const link = sideLinks().getByRole("link", { name: label });
      expect(link.className).toContain("active");
      expect(link.getAttribute("aria-current")).toBe("page");
    });
  }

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

  const workLinks = async () => {
    await userEvent.click(screen.getByRole("button", { name: /Иван Петров/ }));
    const group = screen.queryByRole("group", { name: "Работа по сайту" });
    return group && within(group).getAllByRole("menuitem").map((a) => a.getAttribute("href"));
  };
  for (const role of ["admin", "super_admin"] as const) {
    it(`${role} находит «Работу по сайту» в меню аккаунта: здоровье, план оптимизации, аудит, у WordPress и правка`, async () => {
      const site = (engine: Engine) => ({ ...me(role), site: { url: "https://a.example", engine, metrika_counter_id: null, webmaster_host_id: null } });
      await show(role, undefined, site("wordpress"), "/analytics");
      expect(await workLinks()).toEqual(["/health", "/plan", "/edit", "/audit"]);
      cleanup();
      await show(role, undefined, site("tilda"), "/analytics");
      expect(await workLinks()).toEqual(["/health", "/plan", "/audit"]);
    });
  }

  it("режим поддержки видит «Работу по сайту», клиент нет", async () => {
    const who = { ...me("client", []), support: { expires_at: new Date(Date.now() + 600_000).toISOString() } } as Me;
    await show("client", [], who);
    expect(await workLinks()).toHaveLength(3);
    cleanup();
    await show("client");
    expect(await workLinks()).toBeNull();
  });

  it("чужой кабинет: сказано, кто ведет сайт, инструментов команды нет; в своем плашки нет", async () => {
    const led = { ...me("admin", ["clients"]), membership_role: "member", view_only: true,
      projects: [{ id: "c", name: "ВентПром", slug: "v", role: "team_viewer", lead: "Анна", site_url: null, current: true }] } as Me;
    await show("admin", [], led, "/overview");
    expect(screen.getByText(/Сайт ведет Анна\. Изменения вносит только тот, кто ведет сайт/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "В управление" })).toBeTruthy();
    expect(await workLinks()).toBeNull();
    cleanup();
    await show("admin", [], led, "/admin/clients");
    expect(screen.queryByText(/Вы видите то же, что клиент/)).toBeNull();
    cleanup();
    await show("admin", ["clients"], undefined, "/overview");
    expect(screen.queryByText(/Вы видите то же, что клиент/)).toBeNull();
  });

  it("карточка сайта: имя клиента и адрес (сайт не указан)", async () => {
    await show("client");
    const bar = within(document.querySelector(".v10-project-bar") as HTMLElement);
    expect(bar.getByText("ВентПром")).toBeTruthy();
    await userEvent.setup().click(bar.getByRole("button", { name: /Сайт: ВентПром/ }));
    expect(within(screen.getByRole("menu", { name: "Сайты" })).getByText("сайт не указан")).toBeTruthy();
  });

  it("клиент видит все разделы в верхней навигации без пустого меню", async () => {
    await show("client");
    expect(screen.queryByRole("button", { name: "Открыть меню" })).toBeNull();
    expect(sideLinks().getAllByRole("link").map((link) => link.textContent)).toEqual(["Обзор", "Аналитика", "Статьи", "Нейросети", "Подключения", "Настройки"]);
  });

  for (const path of ["/strategy", "/published"]) {
    it(`верхняя навигация: на ${path} подсвечены «Статьи»`, async () => {
      await show("client", undefined, undefined, path);
      const link = sideLinks().getByRole("link", { name: "Статьи" });
      expect(link.className).toContain("active");
      expect(link.getAttribute("aria-current")).toBe("page");
    });
  }

  it("админ без «Клиентов» видит в управлении «Мои сайты», разделов кабинета там нет", async () => {
    await show("admin", undefined, undefined, "/admin/clients");
    expect(manage()[0].getAttribute("href")).toBe("/sites");
    expect(screen.queryByRole("navigation", { name: "Разделы кабинета" })).toBeNull();
  });

  it("сотрудник с разделом «Клиенты» идет к своим сайтам одним пунктом «Клиенты»", async () => {
    await show("admin", ["clients"], undefined, "/admin/clients");
    const header = within(document.querySelector(".v10-header") as HTMLElement);
    expect(header.getByRole("link", { name: /на главную/ }).getAttribute("href")).toBe("/admin/clients");
    // кнопки с названием чужого сайта в шапке управления нет: сайт открывают из «Клиентов» (просьба владельца 28.12.2026)
    expect(header.queryByRole("link", { name: /В кабинет/ })).toBeNull();
    // сайты стоят на экране «Клиенты»: второго пункта для них нет
    expect(screen.queryByRole("link", { name: /Мои сайты/ })).toBeNull();
  });

  it("в кабинете выбор сайта стоит над содержимым", async () => {
    await show("admin", ["clients"], undefined, "/overview");
    expect(screen.getByRole("button", { name: /Сменить сайт/ }).closest(".v10-project-bar")).toBeTruthy();
  });

  describe("«В кабинет» и «В управление» возвращают туда, где человек был (Issue #1671)", () => {
    const go = (name: RegExp | string) => userEvent.click(screen.getByRole("link", { name }));
    const at = () => screen.getByTestId("at").textContent;
    const site = { url: "https://ventprom.example", engine: "unknown", metrika_counter_id: null, webmaster_host_id: null } as Me["site"];
    function Go({ to }: { to: string }) {
      const navigate = useNavigate();
      return <button onClick={() => navigate(to)}>{to}</button>;
    }
    async function open(who: Me, start: string, ...links: string[]) {
      render(
        <ApiProvider api={{ me: vi.fn().mockResolvedValue(who) } as unknown as Api}>
          <SessionProvider><MemoryRouter initialEntries={[start]}><Routes><Route element={<RequireAuth />}><Route element={<Layout />}>
            <Route path="*" element={<><Address />{links.map((to) => <Go key={to} to={to} />)}</>} />
          </Route></Route></Routes></MemoryRouter></SessionProvider>
        </ApiProvider>,
      );
      await screen.findByTestId("at");
    }
    const staff = (id: string, over: Partial<Me> = {}): Me => ({ ...me("admin", ["leads"]), user: { ...me("admin").user, id }, site, ...over });
    const press = (name: string) => userEvent.click(screen.getByRole("button", { name }));

    it("вкладка кабинета, поиск и отборы управления сохраняются", async () => {
      await open(staff("a"), "/admin/clients?tab=stalls&q=vent", "/admin/leads", "/analytics?tab=pages", "/help", "/sites?add=1", "/admin/finance/payments/c2?pay=1&from=invite");
      expect(screen.getByRole("link", { name: /В кабинет.*ventprom\.example/ }).getAttribute("href")).toBe("/overview");
      await press("/analytics?tab=pages");
      await go("В управление");
      expect(at()).toBe("/admin/clients?tab=stalls&q=vent");
      await press("/admin/leads");
      await go(/В кабинет/);
      expect(at()).toBe("/analytics?tab=pages");
      // справка это не вкладка кабинета, форма добавления не открывается второй раз
      await press("/help");
      await press("/sites?add=1");
      expect(screen.getByRole("link", { name: /В кабинет/ }).getAttribute("href")).toBe("/analytics?tab=pages");
      await press("/analytics?tab=pages");
      expect(screen.getByRole("link", { name: "В управление" }).getAttribute("href")).toBe("/sites");
      await press("/admin/finance/payments/c2?pay=1&from=invite");
      await press("/analytics?tab=pages");
      expect(screen.getByRole("link", { name: "В управление" }).getAttribute("href")).toBe("/admin/finance/payments/c2?from=invite");
    });

    it("у другого сайта и у другого человека чужое место не подставляется", async () => {
      await open(staff("b"), "/articles", "/admin/leads");
      await press("/admin/leads");
      expect(screen.getByRole("link", { name: /В кабинет/ }).getAttribute("href")).toBe("/articles");
      cleanup();
      await open(staff("b", { client: { id: "other", name: "Другой", slug: "o" } }), "/admin/clients");
      expect(screen.getByRole("link", { name: /В кабинет/ }).getAttribute("href")).toBe("/overview");
      cleanup();
      await open(staff("b"), "/admin/leads", "/overview");
      cleanup();
      await open(staff("c", { admin_sections: ["clients"] }), "/overview");
      expect(screen.getByRole("link", { name: "В управление" }).getAttribute("href")).toBe("/admin/clients");
    });

    it("с разделом «Клиенты» кнопка есть только у проекта без адреса: из списка его не открыть", async () => {
      const both = { admin_sections: ["clients"] } as Partial<Me>;
      await open(staff("e", both), "/admin/clients");
      expect(screen.queryByRole("link", { name: /В кабинет/ })).toBeNull();
      cleanup();
      await open(staff("e", { ...both, site: null, projects: [{ id: "c", name: "Клиент", slug: "v", role: "owner", team_shared: true, site_url: null, current: true }] }), "/admin/clients");
      expect(screen.getByRole("link", { name: /В кабинет/ }).getAttribute("href")).toBe("/overview");
    });

    it("свой пустой проект сотрудника кабинетом не считается", async () => {
      const empty = staff("d", { site: null, projects: [{ id: "c", name: "Иван", slug: "v", role: "owner", site_url: null, current: true }] });
      await open(empty, "/admin/clients");
      expect(screen.queryByRole("link", { name: /В кабинет/ })).toBeNull();
    });

    it("логотип управления ведет на выбранную стартовую страницу; в меню аккаунта есть ее настройка", async () => {
      await open(staff("e", { admin_sections: ["clients"], start_page: "clients" }), "/admin/leads");
      expect(screen.getAllByRole("link", { name: /на главную/ }).map((x) => x.getAttribute("href"))).toEqual(["/"]);
      await userEvent.click(screen.getAllByRole("button", { name: /Иван Петров/ })[0]);
      expect(screen.getByRole("menuitem", { name: "Стартовая страница" }).getAttribute("href")).toBe("/settings#start-page");
    });
  });

  it("обзор сайта активен по адресу /overview, возврат один, «В управление»", async () => {
    await show("admin", ["clients"], undefined, "/overview");
    const nav = within(screen.getByRole("navigation", { name: "Разделы кабинета" }));
    const overview = nav.getByRole("link", { name: "Обзор" });
    expect(overview.getAttribute("href")).toBe("/overview");
    expect(overview.getAttribute("aria-current")).toBe("page");
    expect(screen.getAllByRole("link", { name: /В управление|Клиенты/ }).map((a) => a.getAttribute("href"))).toEqual(["/admin/clients"]);
  });

  it.each([
    ["admin", "/"], ["client", "/overview"],
  ] as const)("на втором адресе обзора у %s активен Обзор и нет повтора паузы", async (role, path) => {
    const who = me(role);
    who.projects = [{ ...who.client, current: true, role: "owner", promotion: "paused", site_url: null }];
    await show(role, [], who, path);
    const nav = within(screen.getByRole("navigation", { name: "Разделы кабинета" }));
    expect(nav.getByRole("link", { name: "Обзор" }).getAttribute("aria-current")).toBe("page");
    expect(screen.queryByText(/Продвижение приостановлено/)).toBeNull();
  });

  it("на обзоре сайта администратор видит информацию о завершении срока", async () => {
    const who = me("admin", ["finance"]);
    who.projects = [{ ...who.client, current: true, role: "owner", promotion: "finishing", site_url: null }];
    await show("admin", [], who, "/overview");
    expect(screen.getByText(/Срок продвижения завершен/)).toBeTruthy();
  });

  it("без разделов логотип ведет к «Настройкам»", async () => {
    await show("admin", [], undefined, "/admin/security");
    expect(screen.getByRole("link", { name: /на главную/ }).getAttribute("href")).toBe("/admin/settings");
  });

  it("без выбранного проекта управление не показывает переход к сайту", async () => {
    const who = me("admin", ["clients"]);
    who.client.id = "";
    await show("admin", [], who, "/admin/clients");
    expect(screen.queryByRole("link", { name: /Мои сайты/ })).toBeNull();
    expect(screen.queryByRole("link", { name: /В кабинет/ })).toBeNull();
    expect(labels()).toEqual(["Клиенты", "Продажи", "Настройки"]);
  });

  it("поддержка видит кабинет клиента без панели управления", async () => {
    const who = { ...me("admin", ["finance"]), support: { expires_at: new Date(Date.now() + 600_000).toISOString() } } as Me;
    await show("admin", [], who);
    expect(manage()).toEqual([]);
    expect(screen.queryByRole("link", { name: "В управление" })).toBeNull();
    expect(screen.getByText(/режим поддержки: только просмотр/)).toBeTruthy();
  });

});

describe("экран кода администратора", () => {
  const gated = (role: Me["platform_role"] = "admin"): Me => ({ ...me(role, ["clients"]), admin_mfa: "verify" });

  async function gate(path: string) {
    window.scrollTo = vi.fn();
    const switchAccount = vi.fn().mockResolvedValue(undefined);
    const logout = vi.fn().mockResolvedValue(undefined);
    const api = {
      me: vi.fn().mockResolvedValue(gated()), logout, switchAccount,
      browserAccounts: vi.fn().mockResolvedValue([{ key: "k2", name: "Второй", hint: null, role: "client", current: false }]),
    } as unknown as Api;
    render(
      <ApiProvider api={api}><SessionProvider><MemoryRouter initialEntries={[path]}><Routes>
        <Route element={<RequireAuth />}><Route element={<Layout />}>
          <Route path="help" element={<span>справка</span>} />
          <Route path="*" element={<span>закрытый экран</span>} />
        </Route></Route>
      </Routes></MemoryRouter></SessionProvider></ApiProvider>,
    );
    return { logout, switchAccount };
  }

  it("до кода нет разделов и сайтов, но можно выйти, сменить аккаунт и открыть помощь", async () => {
    const { logout } = await gate("/overview");
    expect(await screen.findByRole("button", { name: "Войти в админку" })).toBeTruthy();
    expect(document.querySelector(".content")?.contains(screen.getByRole("button", { name: "Войти в админку" }))).toBe(true);
    expect(screen.queryByText("закрытый экран")).toBeNull();
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(document.body.textContent).not.toMatch(/ВентПром|Мои сайты/);
    await userEvent.click(screen.getByRole("button", { name: /Иван Петров/ }));
    const menu = within(screen.getByRole("menu", { name: "Меню аккаунта" }));
    expect(await menu.findByRole("menuitem", { name: /Перейти: Второй/ })).toBeTruthy();
    expect(menu.getByRole("menuitem", { name: "Добавить аккаунт" })).toBeTruthy();
    await userEvent.click(menu.getByRole("menuitem", { name: "Выйти" }));
    expect(logout).toHaveBeenCalledTimes(1);
  });

  it("помощь открывается до кода, остальные экраны нет", async () => {
    await gate("/overview");
    await screen.findByRole("button", { name: "Войти в админку" });
    await userEvent.click(screen.getByRole("link", { name: "Нужна помощь" }));
    expect(await screen.findByText("справка")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Войти в админку" })).toBeNull();
  });
});
