import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me } from "../api/types";
import { RequireAuth, SessionProvider } from "../auth/session";
import AdminApp from "./AdminApp";
import type { FinanceViewAccount, FinanceViewProfit } from "./profitabilityTypes";
import { todayMsk } from "./ServicePackage";

const NOW = todayMsk().slice(0, 7);
const me = (sections: string[], role: Me["platform_role"] = "admin"): Me => ({
  user: { id: "u", display_name: "Совладелец", yandex_login: "v", email: null, yandex_linked: true }, client: { id: "c", name: "К", slug: "k" },
  platform_role: role, membership_role: "owner", admin_sections: sections, connections: [], site: null,
});
const row = (id: string, accrued: number | null, cost: number | null): FinanceViewProfit["rows"][number] => ({
  id, name: `Клиент ${id}`, site_url: `https://${id}.ru`, accrued_minor: accrued, accrual_state: accrued === null ? "price_missing" : "estimated",
  cost_minor: cost, profit_minor: accrued === null || cost === null ? null : accrued - cost, cost_incomplete: false,
});
const profit: FinanceViewProfit = {
  month: NOW, today: `${NOW}-19`, through: `${NOW}-19`, rows: [row("a", 2_400_000, 2_700_000), row("b", 3_600_000, 1_800_000), row("c", null, null)],
  accrued: { amount_minor: 6_000_000, known: 2 }, cost: { amount_minor: 4_500_000, known: 2, incomplete: 1 },
  profit: { amount_minor: 1_500_000, known: 2, accrued_minor: 6_000_000 }, shared_minor: 70_000, shared_incomplete: false,
};
const account: FinanceViewAccount = {
  month: NOW, today: `${NOW}-19`, account: { name: "ECHO AI, …4821", currency: "RUB", read_at: null }, complete: true, foreign_rows: 0, mismatch: false,
  opening: { amount_minor: 5_400_000, reason: null }, closing: { amount_minor: null, reason: "no_statement" }, in_minor: 3_600_000, out_minor: 1_000_000,
  lines: [
    { day: `${NOW}-05`, direction: "in", amount_minor: 3_600_000, title: "ВентПром", category: "Оплата от клиента" },
    { day: null, direction: "out", amount_minor: 1_000_000, title: "Вывод владельцу", category: null },
  ],
};

async function open(path: string, who: Me, over: Partial<Api> = {}) {
  const api = {
    me: vi.fn().mockResolvedValue(who), getFinanceViewProfit: vi.fn().mockResolvedValue(profit), getFinanceViewAccount: vi.fn().mockResolvedValue(account), ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}><SessionProvider>
      <MemoryRouter initialEntries={[path]}><Routes><Route element={<RequireAuth />}><Route path="/admin/*" element={<AdminApp />} /></Route></Routes></MemoryRouter>
    </SessionProvider></ApiProvider>,
  );
  await vi.waitFor(() => expect(screen.queryByText(/Загружаем/)).toBeNull());
  return api;
}

describe("Просмотр прибыли и счета (совладелец)", () => {
  it("открывается первым экраном, считает маржу и говорит, по скольким клиентам собраны суммы", async () => {
    const api = await open("/admin", me(["finance_view"]));
    expect(await screen.findByText("Прибыль до налогов")).toBeTruthy();
    expect(api.getFinanceViewProfit).toHaveBeenCalledWith(NOW);
    expect(screen.getByText("Прибыль до налогов").parentElement!.textContent).toMatch(/15\s000\s₽по 2 из 3 клиентов/);
    expect(screen.getByText("по 2 из 3 клиентов, ждут сверки: 1")).toBeTruthy();
    expect(screen.getAllByText(/^25\s%$/)).toHaveLength(1);
    const rows = screen.getAllByRole("row").slice(1).map((r) => r.textContent);
    expect(rows[0]).toMatch(/-3\s000\s₽.*-12,5\s%/);
    expect(rows[2]).toContain("Не задана цена");
    expect(rows[2]).toContain("не внесены");
    expect(rows[2]).not.toMatch(/\b0\s[₽%]/);
    expect(screen.getByText(/Общая подписка 700\s₽ по клиентам не распределена/)).toBeTruthy();
    // карточки клиентов закрыты: ссылок в чужой раздел нет; ни одной кнопки записи
    expect(screen.queryByRole("link", { name: "Клиент a" })).toBeNull();
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    const tabs = within(screen.getByRole("navigation", { name: "Финансы" })).getAllByRole("link");
    expect(tabs.map((x) => x.textContent)).toEqual(["Прибыль по клиентам", "Движение по счету"]);
    expect(screen.queryByRole("link", { name: "Внести расходы" })).toBeNull();
  });

  it("месяц общий для обеих вкладок, остаток без выписки не ноль", async () => {
    const api = await open("/admin/finance/view", me(["finance_view", "clients"]));
    expect(await screen.findByRole("link", { name: "Клиент a" })).toBeTruthy();
    const select = screen.getByRole("combobox", { name: "Месяц" }) as HTMLSelectElement;
    const previous = select.options[1].value;
    await userEvent.selectOptions(select, previous);
    expect(api.getFinanceViewProfit).toHaveBeenLastCalledWith(previous);
    await userEvent.click(screen.getByRole("link", { name: "Движение по счету" }));
    expect(await screen.findByText("Счет ECHO AI, …4821")).toBeTruthy();
    expect(api.getFinanceViewAccount).toHaveBeenCalledWith(previous);
    expect(screen.getByText("нет данных: не хватает выписок")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Разметить операции" })).toBeNull();
    const lines = screen.getAllByRole("listitem");
    expect(lines[0].textContent).toMatch(/^05\.\d\dВентПромОплата от клиента\+36\s000\s₽$/);
    expect(lines[1].textContent).toMatch(/^Вывод владельцу-10\s000\s₽$/);
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });

  it("счет не выбран и неполная выписка сказаны словами", async () => {
    await open("/admin/finance/view/account", me(["finance_view"]), { getFinanceViewAccount: vi.fn().mockRejectedValue(new ApiRequestError("account_not_chosen", 409)) });
    expect(await screen.findByText("Счет Echo AI не выбран")).toBeTruthy();
    expect(screen.getByText(/Владелец выбирает его/)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Выбрать счет" })).toBeNull();
    cleanup();
    await open("/admin/finance/view/account", me([], "super_admin"), { getFinanceViewAccount: vi.fn().mockRejectedValue(new ApiRequestError("account_not_chosen", 409)) });
    expect((await screen.findByRole("link", { name: "Выбрать счет" })).getAttribute("href")).toBe("/admin/telegram-bot#bank");
    cleanup();
    await open("/admin/finance/view/account?month=2999-01", me(["finance_view"]), { getFinanceViewAccount: vi.fn().mockResolvedValue({ ...account, complete: false, mismatch: true, foreign_rows: 2, in_minor: null, out_minor: null, lines: [] }) });
    expect(await screen.findByText(/Выписка есть не за все дни/)).toBeTruthy();
    expect(screen.getByText(/не совпал с остатком в банке/)).toBeTruthy();
    expect(screen.getByText(/Операций в другой валюте: 2/)).toBeTruthy();
    expect(screen.getByText("Выписки за этот месяц нет.")).toBeTruthy();
    expect(within(screen.getByText("Поступило").parentElement!).getByText("нет данных")).toBeTruthy();
  });

  it("право на просмотр не открывает остальные «Финансы», а «Финансы» открывают просмотр", async () => {
    for (const [path, sections] of [["/admin/finance", ["finance_view"]], ["/admin/finance/profitability", ["finance_view"]], ["/admin/finance/viewer", ["finance_view"]], ["/admin/finance/view", ["clients", "tariffs"]]] as const) {
      const api = await open(path, me([...sections]));
      expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
      expect(api.getFinanceViewProfit).not.toHaveBeenCalled();
      cleanup();
    }
    await open("/admin/finance/view", me(["finance"]));
    expect((await screen.findByRole("link", { name: "Внести расходы" })).getAttribute("href")).toBe("/admin/finance/profitability");
    const select = screen.getByRole("combobox", { name: "Месяц" }) as HTMLSelectElement;
    const previous = select.options[1].value;
    await userEvent.selectOptions(select, previous);
    expect(screen.getByRole("link", { name: "Внести расходы" }).getAttribute("href")).toBe(`/admin/finance/profitability?month=${previous}`);
    await userEvent.click(screen.getByRole("link", { name: "Движение по счету" }));
    expect((await screen.findByRole("link", { name: "Разметить операции" })).getAttribute("href")).toBe("/admin/finance/transactions");
  });
});
