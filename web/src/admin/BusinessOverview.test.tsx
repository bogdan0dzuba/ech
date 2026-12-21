import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type AdminAttention, type Api, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import BusinessOverview from "./BusinessOverview";

const sections = ["finance", "leads", "clients"];
const finance = {
  today: "2026-12-19",
  commerce: { paying: 7, mrr_minor: 210000, avg_minor: 30000, price_missing: 0, expected_30d_minor: 60000, internal: 0,
    business: { covered_today: 5, paid_organizations: 3, covered_without_organization: 1, expected_missing: 0,
      annual_minor: 2520000, estimated_month_minor: 120000, estimated_debt_minor: 60000, estimate_missing: 0,
      marked_minor: 150000, marked_count: 5, statement_minor: null, statement_complete: false,
      unassigned_minor: null, difference_minor: null } },
};
const leads = { counts: { new: 19, in_work: 2, done: 3, total: 24 } };
const queue: AdminAttention = {
  counts: { unknown: 9, unknown_needs_human: 4, failed: 6, awaiting_needs_human: 5,
    revision_requested: 10, rejected: 7, blog_files: 11 },
  publications: [], articles: [], files: [], limit: 2,
  exhausted: ["a", "b"].map((slug) => ({ slug, client_id: "one", client_name: "Проект", title: "Заголовок" })),
};
const me = (rights: string[], id = "u"): Me => ({
  user: { id, display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "Компания", slug: "k" }, platform_role: "admin", membership_role: "owner",
  admin_sections: rights, connections: [], site: null,
});

function Screen() {
  const session = useSession();
  return session.state.status === "ready" ? <>
    <button onClick={() => void session.refreshQuiet()}>Проверить права</button>
    <BusinessOverview />
  </> : null;
}

async function show(rights: string[], configure?: (api: ReturnType<typeof mockApi>) => void) {
  const api = mockApi(rights);
  configure?.(api);
  await act(async () => {
    render(
      <ApiProvider api={api as unknown as Api}>
        <SessionProvider><MemoryRouter><Screen /></MemoryRouter></SessionProvider>
      </ApiProvider>,
    );
  });
  return api;
}

function mockApi(rights: string[]) {
  return {
    me: vi.fn().mockResolvedValue(me(rights)),
    listPaymentClients: vi.fn().mockResolvedValue(finance),
    getSales: vi.fn().mockResolvedValue({ enabled: false }),
    listAuditLeads: vi.fn().mockResolvedValue(leads),
    listAttention: vi.fn().mockResolvedValue(queue),
  };
}

async function click(name: string) {
  await act(async () => { fireEvent.click(screen.getByRole("button", { name })); });
}

function visible(rights: string[]) {
  expect(!!screen.queryByLabelText("Основные показатели")).toBe(rights.includes("finance"));
  expect(!!screen.queryByRole("region", { name: "Заявки аудита" })).toBe(rights.includes("leads"));
  expect(!!screen.queryByRole("region", { name: "Требует внимания" })).toBe(rights.includes("clients"));
  expect(!!screen.queryByRole("link", { name: "Все клиенты" })).toBe(rights.includes("clients"));
  expect(!!screen.queryByRole("link", { name: "Организации" })).toBe(rights.includes("finance"));
}

describe("Обзор бизнеса", () => {
  it.each([0, 1, 2, 3, 4, 5, 6, 7])("запрашивает только разрешенные разделы и убирает отозванные, набор %s", async (mask) => {
    const rights = sections.filter((_, n) => mask & (1 << n));
    const api = await show(rights);
    visible(rights);
    expect(api.listPaymentClients).toHaveBeenCalledTimes(Number(rights.includes("finance")));
    expect(api.getSales).toHaveBeenCalledTimes(Number(rights.includes("leads")));
    expect(api.listAuditLeads).toHaveBeenCalledTimes(Number(rights.includes("leads")));
    expect(api.listAttention).toHaveBeenCalledTimes(Number(rights.includes("clients")));
    const next = sections.filter((right) => !rights.includes(right));
    api.me.mockResolvedValue(me(next));
    await click("Проверить права");
    visible(next);
    if (!next.length) expect(screen.getByText("Раздел закрыт")).toBeTruthy();
  });

  it("показывает отдельные финансовые показатели и ведет в доступные разделы", async () => {
    await show(["finance", "clients"]);
    const metrics = screen.getByLabelText("Основные показатели");
    expect(within(metrics).getByRole("link", { name: /Платящие клиенты/ }).getAttribute("href")).toBe("/admin/finance/organizations");
    expect(within(metrics).getByRole("link", { name: /Выручка в месяц/ }).getAttribute("href")).toBe("/admin/finance");
    expect(within(metrics).getByRole("link", { name: /Поступило за месяц/ }).textContent).toContain("нет данных");
    const receipts = screen.getByRole("region", { name: "Поступления с начала месяца" });
    expect(within(receipts).getByText("По выпискам").parentElement?.textContent).toContain("нет данных");
    expect(within(receipts).getByText(/По отмеченным оплатам/).parentElement?.textContent).toContain("1 500,00");
    expect(screen.queryByRole("link", { name: "Аудит сайта" })).toBeNull();
  });

  it("рисует накопительные поступления только для полного сверенного ряда", async () => {
    const business = { ...finance.commerce.business, statement_complete: true, statement_minor: 125,
      unassigned_minor: 0, statement_daily: [{ date: "2026-12-01", amount_minor: 100 }, { date: "2026-12-04", amount_minor: 25 }] };
    const api = await show(["finance"], (a) => a.listPaymentClients.mockResolvedValue({
      ...finance, commerce: { ...finance.commerce, business },
    }));
    expect(screen.getByLabelText("Накопительные поступления")).toBeTruthy();
    expect(screen.getByLabelText(/19\.12\.2026 · 1,25/)).toBeTruthy();
    api.listPaymentClients.mockResolvedValue({ ...finance, commerce: { ...finance.commerce,
      business: { ...business, statement_minor: 126 } } });
    await click("Обновить финансы");
    expect(screen.queryByLabelText("Накопительные поступления")).toBeNull();
    api.listPaymentClients.mockResolvedValue({ ...finance, commerce: { ...finance.commerce,
      business: { ...business, unassigned_minor: 1 } } });
    await click("Обновить финансы");
    expect(screen.queryByLabelText("Накопительные поступления")).toBeNull();
  });

  it.each([
    { today: "2026-12-19", date: "2026-12-20", reason: "будущий день" },
    { today: "2026-12-19", date: "2026-11-30", reason: "прошлый месяц" },
    { today: "2026-02-30", date: "2026-02-01", reason: "несуществующий текущий день" },
  ])("не показывает график для неверного периода · $reason", async ({ today, date }) => {
    await show(["finance"], (api) => api.listPaymentClients.mockResolvedValue({
      ...finance, today, commerce: { ...finance.commerce, business: {
        ...finance.commerce.business, statement_complete: true, statement_minor: 100,
        unassigned_minor: 0, statement_daily: [{ date, amount_minor: 100 }],
      } },
    }));
    expect(screen.queryByLabelText("Накопительные поступления")).toBeNull();
  });

  it("не показывает график при непривязанных поступлениях даже при совпадении суммы", async () => {
    await show(["finance"], (api) => api.listPaymentClients.mockResolvedValue({
      ...finance, commerce: { ...finance.commerce, business: {
        ...finance.commerce.business, statement_complete: true, statement_minor: 100,
        unassigned_minor: 1, statement_daily: [{ date: "2026-12-01", amount_minor: 100 }],
      } },
    }));
    expect(screen.queryByLabelText("Накопительные поступления")).toBeNull();
    expect(screen.getByText(/Есть поступления без привязки к проекту/)).toBeTruthy();
  });

  it("не выдает число подтвержденных организаций за полное число клиентов", async () => {
    const business = finance.commerce.business;
    await show(["finance"], (api) => api.listPaymentClients.mockResolvedValue({
      ...finance, commerce: { ...finance.commerce, business: {
        ...business, covered_today: 1, paid_organizations: 0, covered_without_organization: 1,
      } },
    }));
    const metric = within(screen.getByLabelText("Основные показатели")).getByRole("link", { name: /Платящие клиенты/ });
    expect(metric.textContent).toContain("нет данных");
    expect(metric.textContent).toContain("Оплачено сайтов · 1");
    expect(metric.textContent).toContain("подтверждено организаций · 0");
  });

  it("показывает нижнюю границу при неполной группировке", async () => {
    await show(["finance"]);
    const metric = within(screen.getByLabelText("Основные показатели")).getByRole("link", { name: /Платящие клиенты/ });
    expect(metric.textContent).toContain("не менее 3");
    expect(metric.textContent).toContain("Оплачено сайтов · 5");
  });

  it("ведет к аудиту текущего сайта и ко всем заявкам при выключенной доске", async () => {
    await show(["leads"], (api) => api.me.mockResolvedValue({
      ...me(["leads"]), site: { url: "https://example.test" } as Me["site"],
    }));
    expect(screen.getByRole("link", { name: "Аудит сайта" }).getAttribute("href")).toBe("/audit");
    expect(screen.getByRole("link", { name: "Все заявки" }).getAttribute("href")).toBe("/admin/leads");
    expect(screen.queryByRole("link", { name: "Доска" })).toBeNull();
  });

  it("не предлагает аудит без текущего сайта", async () => {
    await show(["leads", "audit"]);
    expect(screen.queryByRole("link", { name: "Аудит сайта" })).toBeNull();
  });

  it("использует счетчики доски продаж, а не неотфильтрованный список заявок", async () => {
    const api = await show(["leads"], (a) => a.getSales.mockResolvedValue({ enabled: true,
      page: { counts: { new: 1, in_work: 2, done: 3, total: 6 } } }));
    const panel = screen.getByRole("region", { name: "Заявки и продажи" });
    expect(within(panel).getByText("Новые").parentElement?.textContent).toBe("Новые1");
    expect(within(panel).getByText("В работе").parentElement?.textContent).toBe("В работе2");
    expect(within(panel).getByText("Обработанные").parentElement?.textContent).toBe("Обработанные3");
    expect(api.listAuditLeads).not.toHaveBeenCalled();
  });

  it("не смешивает публикации, статьи и файлы, учитывает ограничение списка и вложенный счетчик", async () => {
    const api = await show(["clients"]);
    expect(screen.getByText(/Неясно, вышли ли — 9, из них требуют проверки сотрудником — 4/)).toBeTruthy();
    expect(screen.getByText(/Не вышли — 6 · Ожидают публикации и требуют решения — 5/)).toBeTruthy();
    expect(screen.getByText(/На доработке — 10 · Отклонено — 7/)).toBeTruthy();
    expect(screen.getByText("Файлы блога").parentElement?.textContent).toBe("Файлы блога11");
    expect(screen.getByText(/после выпуска всего объема — не менее 2/)).toBeTruthy();
    api.listAttention.mockResolvedValue({ ...queue, limit: 200 });
    await click("Обновить очередь");
    expect(screen.getByText(/после выпуска всего объема — 2/)).toBeTruthy();
    api.listAttention.mockResolvedValue({ ...queue, exhausted: undefined });
    await click("Обновить очередь");
    expect(screen.getByText(/после выпуска всего объема — нет данных/)).toBeTruthy();
  });

  it("повторяет только неудачный запрос каждого раздела, не подменяет пропуски нулями", async () => {
    const api = await show(sections, (a) => {
      a.listPaymentClients.mockResolvedValueOnce({ ...finance, commerce: null });
      a.listAuditLeads.mockResolvedValueOnce({ counts: { new: -1 } });
      a.listAttention.mockRejectedValueOnce(new ApiRequestError("network", 0));
    });
    const retry = async (title: string) => {
      const alert = screen.getByText(title).closest('[role="alert"]');
      if (!alert) throw new Error(title);
      await act(async () => { fireEvent.click(within(alert as HTMLElement).getByRole("button", { name: "Повторить" })); });
    };
    expect(screen.queryByRole("region", { name: "Заявки аудита" })).toBeNull();
    await retry("Не удалось загрузить очередь");
    expect(api.listPaymentClients).toHaveBeenCalledTimes(1);
    expect(api.listAuditLeads).toHaveBeenCalledTimes(1);
    await retry("Нет данных по заявкам");
    await retry("Нет данных для полной финансовой сводки");
    visible(sections);
    for (const request of [api.listAttention, api.listAuditLeads, api.listPaymentClients]) expect(request).toHaveBeenCalledTimes(2);
  });

  it("после отказа сервера скрывает прежние значения и не запрашивает заявки в обход отказа", async () => {
    const api = await show(sections);
    visible(sections);
    const denied = new ApiRequestError("section_closed", 403);
    api.listPaymentClients.mockRejectedValue(denied);
    api.getSales.mockRejectedValue(denied);
    api.listAttention.mockRejectedValue(denied);
    await click("Обновить финансы");
    await click("Обновить заявки");
    await click("Обновить очередь");
    visible([]);
    expect(api.listAuditLeads).toHaveBeenCalledTimes(1);
  });

  it("игнорирует отложенные ответы после отзыва прав и смены сотрудника", async () => {
    let finish!: (value: { enabled: false }) => void;
    const api = await show(sections, (a) => a.getSales.mockReturnValue(new Promise((resolve) => { finish = resolve; })));
    api.me.mockResolvedValue(me(["finance"], "other"));
    api.listPaymentClients.mockRejectedValue(new ApiRequestError("admin_only", 403));
    await click("Проверить права");
    await act(async () => { finish({ enabled: false }); });
    visible([]);
    expect(api.listAuditLeads).not.toHaveBeenCalled();
    expect(api.listPaymentClients).toHaveBeenCalledTimes(2);
  });
});
