import { render, screen, waitFor, within } from "@testing-library/react";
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
  return <span data-testid="where">{useLocation().pathname}</span>;
}

async function open(path: string, role: Me["platform_role"], sections: string[], support = false) {
  const api = {
    me: vi.fn().mockResolvedValue({ ...me(role, sections), support: support ? { expires_at: "2026-12-21T11:00:00Z" } : null }),
    getEngineStatus: vi.fn().mockResolvedValue({
      generated_at: "2026-12-21T10:00:00Z", clients: { total: 5, active: 3 }, connections: { yandex_active: 3 },
      sites: { total: 6, enabled: 4, unique_domains: 3, without_data_24h: 1, published_30d: 2 },
      analytics: { sites_with_data: 3, latest_at: null }, articles: { total: 10, published: 2 },
      queue: { queued: 4, running: 1 }, errors: { publications: 0, analytics: 1 },
      capacity: { publisher_clients_per_run: 100 },
      resources: { cpu_load_1m: 1.25, cpu_visible: 4, ram_available_bytes: 1073741824, ram_total_bytes: 2147483648, disk_free_bytes: null, disk_total_bytes: null },
    }),
    listAuditLeads: vi.fn().mockResolvedValue({ counts: { new: 2, in_work: 3, done: 1 } }),
    listAttention: vi.fn().mockResolvedValue({ counts: { revision_requested: 1, rejected: 0, failed: 2, blog_files: 0 } }),
    listClients: vi.fn().mockResolvedValue({ total: 0, with_site: 0, yandex_connected: 0, matched: 0, counts: { registered: 0, site_added: 0, connecting: 0, analytics_connected: 0, problem: 0, no_email: 0 }, items: [] }),
    listDeletionRequests: vi.fn().mockResolvedValue({ counts: { new: 0, approved: 0, done: 0, declined: 0, withdrawn: 0 }, response_working_days: 10, can_decide: false, items: [] }),
    listPaymentClients: vi.fn().mockResolvedValue({ total: 0, active: 0, status_unset: 0, paid_now: 0, expiring: 0, expired: 0, upcoming: 0, no_data: 0, today: "2026-12-11", items: [] }),
    listAiKeys: vi.fn().mockResolvedValue({ items: [], fresh_until: null }),
    getFinanceOverview: vi.fn().mockResolvedValue({ accounts: [], today: "2026-12-11", balances: [], month: { period: "2026-12", currencies: [] }, to_label: 0, imports_parsed: 0 }),
    listAdmins: vi.fn().mockResolvedValue({ items: [], invites: [], catalog: [], fresh_until: null }),
    getSignup: vi.fn().mockResolvedValue({ mode: "closed", mode_source: "interface", server_allowlist_count: 0, allowlist: [], fresh_until: null }),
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
    expect(api.getFinanceOverview).not.toHaveBeenCalled();
  });

  it("открытый раздел показывается", async () => {
    await open("/admin/finance", "admin", ["finance"]);
    await screen.findByRole("heading", { name: "Финансы" });
    expect(screen.queryByText("Раздел закрыт")).toBeNull();
    await screen.findByText("Счетов нет"); // обзор без счетов: пусто, не ноль
    for (const tab of ["ДДС", "По клиентам", "Операции", "Загрузка", "Настройки"]) expect(screen.getAllByRole("link", { name: tab }).length).toBeGreaterThan(0);
  });

  it("оплаты клиентов: только с разделом finance, запрос не уходит без него", async () => {
    const closed = await open("/admin/finance/payments", "admin", ["clients"]);
    await screen.findByText("Раздел закрыт");
    expect(closed.listPaymentClients).not.toHaveBeenCalled();
  });

  it("оплаты клиентов открыты вкладкой финансов", async () => {
    const api = await open("/admin/finance/payments", "admin", ["finance"]);
    await screen.findByRole("heading", { name: "Финансы" });
    expect(screen.getByRole("link", { name: "Оплаты клиентов" }).getAttribute("aria-current")).toBe("page");
    await waitFor(() => expect(api.listPaymentClients).toHaveBeenCalled());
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

  it("суперадмин начинает с обзора, включая финансы, заявки и очередь", async () => {
    const api = await open("/admin", "super_admin", []);
    await screen.findByRole("heading", { name: "Обзор бизнеса" });
    expect(where()).toBe("/admin/overview");
    const leads = await screen.findByRole("region", { name: "Заявки аудита" });
    expect(within(leads).getByText("Новые").parentElement?.textContent).toBe("Новые2");
    await screen.findByText(/На доработке — 1/);
    expect(api.listPaymentClients).toHaveBeenCalled();
  });

  it("прямая ссылка на обзор не дает продавцу сведения об оплатах и клиентах", async () => {
    const api = await open("/admin/overview", "admin", ["leads"]);
    const leads = await screen.findByRole("region", { name: "Заявки аудита" });
    expect(within(leads).getByText("Новые").parentElement?.textContent).toBe("Новые2");
    expect(api.listPaymentClients).not.toHaveBeenCalled();
    expect(api.listAttention).not.toHaveBeenCalled();
  });

  it("неизвестный адрес ведет через индекс на первый доступный раздел", async () => {
    await open("/admin/neizvestno", "admin", ["audit"]);
    await waitFor(() => expect(where()).toBe("/admin/audit"));
  });

  it("состояние движка недоступно админу даже по прямой ссылке", async () => {
    const api = await open("/admin/engine-status", "admin", ["clients", "finance"]);
    await screen.findByText("Раздел только для суперадмина");
    expect(api.getEngineStatus).not.toHaveBeenCalled();
    expect(visibleAdminItems(me("admin", ["clients", "finance"])).map((item) => item.to)).not.toContain("/admin/engine-status");
  });

  it("режим поддержки не открывает сводку движка", async () => {
    const api = await open("/admin/engine-status", "super_admin", [], true);
    await screen.findByText("Раздел только для суперадмина");
    expect(api.getEngineStatus).not.toHaveBeenCalled();
    expect(visibleAdminItems({ ...me("super_admin", []), support: { expires_at: "2026-12-21T11:00:00Z" } }).map((item) => item.to)).not.toContain("/admin/engine-status");
  });

  it("владелец видит сводку движка и ссылки на детализацию", async () => {
    const api = await open("/admin/engine-status", "super_admin", []);
    await screen.findByRole("heading", { name: "Состояние движка" });
    await screen.findByText("Уникальные домены активных сайтов");
    expect(api.getEngineStatus).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Клиенты с активным подключением Яндекса").nextElementSibling?.textContent).toBe("3");
    expect(screen.getByRole("link", { name: "Все клиенты" }).getAttribute("href")).toBe("/admin/clients");
    expect(screen.getByRole("link", { name: "Публикации, требующие решения" }).getAttribute("href")).toBe("/admin/attention");
    expect(visibleAdminItems(me("super_admin", [])).map((item) => item.to)).toContain("/admin/engine-status");
  });

  it("«Команда» для админа: «Раздел только для суперадмина» даже при ключе team, список не грузится", async () => {
    const api = await open("/admin/team", "admin", ["team"]);
    await screen.findByText("Раздел только для суперадмина");
    expect(api.listAdmins).not.toHaveBeenCalled();
  });
});

it("показывает обзор по любому доступному блоку без открытия финансов продавцу", () => {
  const links = (sections: string[]) => visibleAdminItems(me("admin", sections)).map((item) => item.to);
  for (const section of ["clients", "finance", "leads"]) expect(links([section])).toContain("/admin/overview");
  expect(links(["leads"])).not.toContain("/admin/finance");
  expect(links(["audit"])).not.toContain("/admin/overview");
  expect(links([])).not.toContain("/admin/overview");
});
