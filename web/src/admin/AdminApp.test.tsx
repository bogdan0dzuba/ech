import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { RequireAdmin, RequireAuth, SessionProvider } from "../auth/session";
import { visibleAdminItems } from "../screens/Layout";
import AdminApp from "./AdminApp";

const me = (role: Me["platform_role"], sections: string[]): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: role,
  membership_role: "owner",
  admin_sections: sections,
  connections: [],
  site: null,
});

function Where() {
  const { pathname, hash } = useLocation();
  return <span data-testid="where">{pathname + hash}</span>;
}

async function open(path: string, role: Me["platform_role"], sections: string[], more: Partial<Me> = {}, calls: Partial<Api> = {}) {
  const api = {
    me: vi.fn().mockResolvedValue({ ...me(role, sections), ...more }),
    listAuditLeads: vi.fn().mockResolvedValue({ counts: { new: 2, in_work: 3, done: 1 } }),
    listAttention: vi.fn().mockResolvedValue({ publications: [], articles: [], files: [], formats: [], limit: 200 }),
    listProjects: vi.fn().mockResolvedValue({ limit: 10, projects: [] }),
    sitesOverview: vi.fn().mockResolvedValue([]),
    listTariffs: vi.fn().mockResolvedValue([]),
    teamSetting: vi.fn().mockResolvedValue({ project_id: null }),
    getSales: vi.fn().mockResolvedValue({ enabled: false }),
    listClients: vi.fn().mockResolvedValue({ total: 0, with_site: 0, yandex_connected: 0, matched: 0, counts: { registered: 0, site_added: 0, connecting: 0, analytics_connected: 0, problem: 0, no_email: 0, views: { all: 0, mine: 0, stalls: 0 } }, items: [] }),
    listDeletionRequests: vi.fn().mockResolvedValue({ counts: { new: 0, approved: 0, done: 0, declined: 0, withdrawn: 0 }, response_working_days: 10, can_decide: false, items: [] }),
    listPaymentClients: vi.fn().mockResolvedValue({ total: 0, active: 0, status_unset: 0, paid_now: 0, expiring: 0, expired: 0, upcoming: 0, no_data: 0, today: "2026-12-11", items: [] }),
    getFinanceViewProfit: vi.fn(() => new Promise<never>(() => {})),
    getReceiptsWaiting: vi.fn().mockResolvedValue({ total: 0, read_failed: false }),
    getReceipts: vi.fn().mockResolvedValue({ account: "ECHO AI", today: "2026-12-11", total: 0, read_at: null, read_failed: false, items: [], clients: [] }),
    listLeadAttribution: vi.fn().mockResolvedValue({ enabled: true, total: 0, linked: 0, credited: 0, items: [] }),
    getReconciliation: vi.fn().mockResolvedValue({ waiting: { total: 0, items: [] }, no_period: { total: 0, items: [] }, mismatch: { total: 0, items: [] } }),
    listAiKeys: vi.fn().mockResolvedValue({ items: [], fresh_until: null }),
    getFinanceOverview: vi.fn().mockResolvedValue({ accounts: [], today: "2026-12-11", balances: [], month: { period: "2026-12", currencies: [] }, to_label: 0, imports_parsed: 0 }),
    listAdmins: vi.fn().mockResolvedValue({ items: [], invites: [], catalog: [], fresh_until: null }),
    getSignup: vi.fn().mockResolvedValue({ mode: "closed", mode_source: "interface", server_allowlist_count: 0, allowlist: [], fresh_until: null }),
    ...calls,
  } as unknown as Api & Record<string, ReturnType<typeof vi.fn>>;
  render(
    <ApiProvider api={api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Where />
          <Routes>
            <Route element={<RequireAuth />}>
              <Route path="admin/*" element={<RequireAdmin />}>
                <Route path="*" element={<AdminApp />} />
              </Route>
            </Route>
          </Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}

const CLOSED = "Суперадмин не открыл вам этот раздел. Попросите доступ у владельца.";
const where = () => screen.getByTestId("where").textContent;

describe("закрытые разделы админки", () => {
  it("прямой заход админа в закрытый раздел: «Раздел закрыт», запросов к API раздела нет", async () => {
    const api = await open("/admin/ai-keys", "admin", ["finance"]);
    await screen.findByText("Раздел закрыт");
    expect(screen.getByText(CLOSED)).toBeTruthy();
    expect(api.listAiKeys).not.toHaveBeenCalled();
  });

  it("финансы закрыты админу без finance, запрос обзора не уходит", async () => {
    const api = await open("/admin/finance", "admin", ["audit"]);
    await screen.findByText("Раздел закрыт");
    expect(api.listPaymentClients).not.toHaveBeenCalled();
  });

  it("открытый раздел показывается", async () => {
    await open("/admin/finance", "admin", ["finance"]);
    await screen.findByRole("heading", { name: "Финансы" });
    expect(screen.queryByText("Раздел закрыт")).toBeNull();
    await screen.findByText("Клиентов пока нет");
    const tabs = within(screen.getByRole("navigation", { name: "Финансы" })).getAllByRole("link");
    expect(tabs.map((t) => t.textContent)).toEqual(["Прибыль по клиентам", "Движение по счету", "Оплаты", "Тарифы", "Еще"]);
  });

  it("редкие экраны открываются с «Еще», «Первые оплаты» только с заявками и клиентами", async () => {
    const api = await open("/admin/finance/more", "admin", ["finance"]);
    expect((await screen.findByRole("link", { name: "Сверка оплат" })).getAttribute("href")).toBe("/admin/finance/reconciliation");
    expect(screen.queryByRole("link", { name: "Первые оплаты" })).toBeNull();
    expect(api.listLeadAttribution).not.toHaveBeenCalled(); // без нужных разделов и не спрашиваем
    fireEvent.click(screen.getByRole("link", { name: "Счета и остатки" }));
    await screen.findByText("Счетов нет"); // без счетов: пусто, не ноль
    expect(screen.getByRole("link", { name: "Еще" }).getAttribute("aria-current")).toBe("page");
    cleanup();
    await open("/admin/finance/more", "admin", ["finance", "leads", "clients"]);
    expect(await screen.findByRole("link", { name: "Первые оплаты" })).toBeTruthy();
    cleanup();
    // привязка выключена на сервере: строки, которая ведет в пустой экран, нет
    const off = await open("/admin/finance/more", "admin", ["finance", "leads", "clients"], {}, { listLeadAttribution: vi.fn().mockResolvedValue({ enabled: false }) });
    await waitFor(() => expect(off.listLeadAttribution).toHaveBeenCalled());
    await screen.findByRole("link", { name: "Счета и остатки" });
    await act(async () => {}); // ответ пришел, а строки все равно нет
    expect(screen.queryByRole("link", { name: "Первые оплаты" })).toBeNull();
    cleanup();
    // ответа еще нет: строка не мигает
    await open("/admin/finance/more", "admin", ["finance", "leads", "clients"], {}, { listLeadAttribution: vi.fn(() => new Promise<never>(() => {})) });
    await screen.findByRole("link", { name: "Счета и остатки" });
    expect(screen.queryByRole("link", { name: "Первые оплаты" })).toBeNull();
    cleanup();
    // не узнали, включена ли привязка: строка остается
    await open("/admin/finance/more", "admin", ["finance", "leads", "clients"], {}, { listLeadAttribution: vi.fn().mockRejectedValue(new Error("сбой")) });
    expect(await screen.findByRole("link", { name: "Первые оплаты" })).toBeTruthy();
  });

  it("оплаты клиентов: только с разделом finance, запрос не уходит без него", async () => {
    const closed = await open("/admin/finance/payments", "admin", ["clients"]);
    await screen.findByText("Раздел закрыт");
    expect(closed.listPaymentClients).not.toHaveBeenCalled();
  });

  it("оплаты клиентов открыты вкладкой финансов", async () => {
    const api = await open("/admin/finance/payments", "admin", ["finance"]);
    await screen.findByRole("heading", { name: "Финансы" });
    expect(screen.getByRole("link", { name: "Оплаты" }).getAttribute("aria-current")).toBe("page");
    await waitFor(() => expect(api.listPaymentClients).toHaveBeenCalled());
  });

  it("ссылка «Регистрация» из «Настроек» прокручивает к карточке в «Команде»", async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    try {
      await open("/admin/team#registration", "super_admin", []);
      await waitFor(() => expect(scroll).toHaveBeenCalled());
      expect((scroll.mock.contexts[0] as HTMLElement).getAttribute("aria-labelledby")).toBe("t-signup-h");
    } finally {
      delete (Element.prototype as Partial<Element>).scrollIntoView;
    }
  });

  it("ключи ИИ открыты админу с ai_keys", async () => {
    const api = await open("/admin/ai-keys", "admin", ["ai_keys"]);
    await screen.findByRole("heading", { name: "Ключи ИИ" });
    await waitFor(() => expect(api.listAiKeys).toHaveBeenCalled()); // заголовок рисуется раньше запроса из эффекта
  });

  it("индекс /admin ведет на первый доступный раздел в порядке меню", async () => {
    await open("/admin", "admin", ["ai_keys", "audit"]);
    await waitFor(() => expect(where()).toBe("/admin/audit"));
    await screen.findByRole("heading", { name: "Журнал действий" });
  });

  it("индекс для админа без разделов: «Раздел закрыт», без перехода", async () => {
    await open("/admin", "admin", []);
    await screen.findByText("Раздел закрыт");
    expect(where()).toBe("/admin");
  });

  it("суперадмин открыл раздел, пока экран был открыт: уведомление перечитывает доступы и пускает в раздел", async () => {
    const api = await open("/admin/ai-keys", "admin", []);
    (api.me as ReturnType<typeof vi.fn>).mockResolvedValue(me("admin", ["ai_keys"]));
    await waitFor(() => expect(api.listAiKeys).toHaveBeenCalled());
    expect(screen.queryByText("Раздел закрыт")).toBeNull();
  });

  it("раздел открыт, но экрана у него нет (Статьи): «Экраны разделов готовятся», а не «Раздел закрыт»", async () => {
    await open("/admin", "admin", ["articles"]);
    await screen.findByText("Экраны разделов готовятся");
    expect(screen.queryByText("Раздел закрыт")).toBeNull();
    expect(where()).toBe("/admin");
  });

  it.each([
    ["super_admin", [], "/admin/clients"], ["admin", ["finance", "clients", "leads"], "/admin/clients"],
    ["admin", ["finance", "leads"], "/admin/finance/view"], ["admin", ["leads"], "/admin/leads"], ["admin", ["audit"], "/admin/audit"],
  ] as const)("%s с разделами %j: и /admin, и прежний «Обзор бизнеса» ведут на %s", async (role, sections, home) => {
    for (const path of ["/admin", "/admin/overview"]) {
      await open(path, role, [...sections]);
      await waitFor(() => expect(where()).toBe(home));
      cleanup();
    }
  });

  it("прежний «Обзор бизнеса» у того, кто ведет несколько сайтов без раздела «Клиенты», ведет на «Мои сайты», как вход", async () => {
    const mine = ["a", "b"].map((id) => ({ id, name: id, site_url: null, role: "owner" })) as Me["projects"];
    await open("/admin/overview", "admin", ["finance"], { projects: mine });
    await waitFor(() => expect(where()).toBe("/sites"));
  });

  it("прежний адрес «Ждет решения» ведет на «Клиенты», без раздела закрыт", async () => {
    await open("/admin/attention", "admin", ["clients"]);
    await waitFor(() => expect(where()).toBe("/admin/clients#decisions"));
    cleanup();
    const api = await open("/admin/attention", "admin", ["finance"]);
    await screen.findByText("Раздел закрыт");
    expect(api.listAttention).not.toHaveBeenCalled();
  });

  it("прежний адрес «Улучшение статей» ведет на «Клиенты», пункта в меню нет", async () => {
    await open("/admin/article-rules", "admin", ["clients"]);
    await waitFor(() => expect(where()).toBe("/admin/clients"));
    expect(visibleAdminItems(me("super_admin", [])).map((item) => item.label)).not.toContain("Улучшение статей");
  });

  it("«Бизнес» в «Финансах»: деньги и заявки; без раздела «Финансы» закрыт и продавцу", async () => {
    const api = await open("/admin/finance/business", "super_admin", []);
    const leads = await screen.findByRole("region", { name: "Заявки аудита" });
    expect(within(leads).getByText("Новые").parentElement?.textContent).toBe("Новые2");
    expect(api.listPaymentClients).toHaveBeenCalled();
    cleanup();
    const closed = await open("/admin/finance/business", "admin", ["leads"]);
    await screen.findByText("Раздел закрыт");
    expect(closed.listPaymentClients).not.toHaveBeenCalled();
  });

  it("«Создание тарифов» без «Финансов»: открыт только список тарифов, остальные «Финансы» закрыты", async () => {
    const api = await open("/admin", "admin", ["tariffs"]);
    await screen.findByRole("heading", { name: "Тарифы", level: 1 });
    expect(where()).toBe("/admin/finance/tariffs");
    await waitFor(() => expect(api.listTariffs).toHaveBeenCalled()); // запрос уходит после первой отрисовки заголовка
    expect(screen.queryByRole("navigation", { name: "Финансы" })).toBeNull();
    for (const path of ["/admin/finance", "/admin/finance/transactions", "/admin/finance/profitability"]) {
      cleanup();
      const closed = await open(path, "admin", ["tariffs", "service_packages"]);
      await screen.findByText("Раздел закрыт");
      expect(closed.listPaymentClients).not.toHaveBeenCalled();
    }
    cleanup();
    await open("/admin/finance/tariffs", "admin", ["clients", "service_packages"]);
    await screen.findByText("Раздел закрыт");
  });

  it("неизвестный адрес ведет через индекс на первый доступный раздел", async () => {
    await open("/admin/neizvestno", "admin", ["audit"]);
    await waitFor(() => expect(where()).toBe("/admin/audit"));
  });

  it("«Команда» для админа: «Раздел только для суперадмина» даже при ключе team, список не грузится", async () => {
    const api = await open("/admin/team", "admin", ["team"]);
    await screen.findByText("Раздел только для суперадмина");
    expect(api.listAdmins).not.toHaveBeenCalled();
  });
});

it("«Тарифы» отдельным пунктом только у того, кому «Финансы» закрыты", () => {
  const labels = (role: "admin" | "super_admin", sections: string[]) => visibleAdminItems(me(role, sections)).map((item) => item.label);
  expect(labels("admin", ["clients", "tariffs"])).toContain("Тарифы");
  expect(labels("admin", ["clients", "service_packages"])).not.toContain("Тарифы");
  expect(labels("admin", ["finance", "tariffs"])).not.toContain("Тарифы");
  expect(labels("super_admin", [])).not.toContain("Тарифы");
});

it("пунктов «Обзор бизнеса» и «Ждет решения» в меню больше нет", () => {
  const items = visibleAdminItems(me("super_admin", []));
  expect(items[0].label).toBe("Клиенты");
  for (const old of ["/admin/overview", "/admin/attention"]) expect(items.map((item) => item.to)).not.toContain(old);
});
