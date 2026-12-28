import { cleanup, fireEvent, render, waitFor, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type DdsReport, type FinCategory, type LedgerTx } from "../api/types";
import { Dds, FinanceOverview, FinanceSettings, Imports, Income, Transactions } from "./Ledger";

const at = (path: string, api: Partial<Api>) =>
  render(
    <ApiProvider api={api as Api}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/admin/finance" element={<FinanceOverview />} />
          <Route path="/admin/finance/dds" element={<Dds />} />
          <Route path="/admin/finance/clients" element={<Income />} />
          <Route path="/admin/finance/transactions" element={<Transactions />} />
          <Route path="/admin/finance/import" element={<Imports />} />
          <Route path="/admin/finance/settings" element={<FinanceSettings />} />
        </Routes>
      </MemoryRouter>
    </ApiProvider>,
  );

const account = { id: "a1", name: "Расчетный", kind: "bank" as const, currency: "RUB", is_active: true, closed_on: null, opening_date: null, opening_balance_minor: null, bank: null };
const overview = (over = {}) => ({ accounts: [account], today: "2026-12-14", balances: [], month: { period: "2026-12", currencies: [] }, to_label: 0, imports_parsed: 0, bank: null, ...over });
const cov = { state: "none" as const, until: "2026-12-14", gaps: [["2026-12-01", "2026-12-14"]] as [string, string][], error_ranges: [] };
const cat = (id: string, direction: FinCategory["direction"]): FinCategory => ({ id, name: `Статья ${id}`, direction, dds_section: "operating", sort: 0, is_active: true, used: 0 });
const tx = (id: string, direction: "in" | "out"): LedgerTx => ({
  id, account_id: "a1", account_name: "Расчетный", account_currency: "RUB", import_id: "i1", occurred_on: "2026-12-01", direction, amount_minor: 150050, currency: "RUB",
  counterparty_name: `Контрагент ${id}`, counterparty_inn: "", purpose: "оплата", bank_ref: id, category_id: null, category_name: null, client_id: null, client_name: null,
  status: "new", needs_check: false, note: "", is_manual: false, payment_id: null,
});

const report = (over: Partial<DdsReport> = {}): DdsReport => ({
  period: "2026-12", kind: "month", from: "2026-12-01", to: "2026-12-31", today: "2026-12-14",
  currencies: [{
    currency: "RUB",
    sections: [
      { key: "operating", in_minor: 1500000, out_minor: 99050, net_minor: 1400950, categories: [{ id: "c1", name: "Оплата от клиента", direction: "in", is_active: true, in_minor: 1500000, out_minor: 0, count: 1 }] },
      { key: "investing", in_minor: 0, out_minor: 0, net_minor: 0, categories: [] },
      { key: "financing", in_minor: 0, out_minor: 0, net_minor: 0, categories: [] },
    ],
    uncategorized: { in_minor: 0, out_minor: 99050, count: 1 },
    transfers: { in_minor: 30000, out_minor: 20000, count: 2, net_minor: 10000 },
    in_minor: 1500000, out_minor: 99050, net_minor: 1400950, no_data: false, opening_minor: null, closing_minor: null, accounts: 1, complete: false,
  }],
  accounts: [{ id: "a1", name: "Расчетный", currency: "RUB", is_active: true, coverage: { ...cov, state: "partial", gaps: [["2026-12-14", "2026-12-14"]] }, last_statement: "2026-12-13", in_minor: 1500000, out_minor: 99050, foreign_rows: 0,
    opening: { amount_minor: null, reason: "no_opening" }, closing: { amount_minor: null, reason: "no_opening" }, sources: [{ id: "i1", filename: "dec.csv", period_from: "2026-12-01", period_to: "2026-12-13", rows_error: 0 }] }],
  previous: null,
  ...over,
});

describe("Финансы (админка)", () => {
  it("обзор: остаток без начального остатка это «нет данных», не ноль", async () => {
    at("/admin/finance", { getFinanceOverview: vi.fn().mockResolvedValue(overview({ balances: [{ id: "a1", closing: { amount_minor: null, reason: "no_opening" }, latest: { amount_minor: null, reason: "no_opening", end_of: null }, last_statement: null, coverage: cov }], to_label: 3 })) });
    expect(await screen.findByText("нет данных: не задан начальный остаток")).toBeTruthy();
    expect(screen.getByText("нет выписок")).toBeTruthy();
    expect(screen.getByText("Нет выписки за период")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Разметить: 3" }).getAttribute("href")).toBe("/admin/finance/transactions?category_id=none");
  });

  it("раздел закрыт: «Раздел закрыт»", async () => {
    at("/admin/finance", { getFinanceOverview: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) });
    expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
  });

  it("ДДС: переводы отдельно, неполные данные видны, остатки «нет данных», статья ведет к операциям", async () => {
    const get = vi.fn().mockResolvedValue(report());
    at("/admin/finance/dds?period=2026-12", { getDds: get });
    expect(await screen.findByText(/Данные неполные/)).toBeTruthy();
    expect(get).toHaveBeenCalledWith("2026-12");
    expect(screen.getByText(/Переводы между своими счетами \(2\), в итоги не входят/)).toBeTruthy();
    expect(screen.getAllByText("нет данных").length).toBeGreaterThanOrEqual(2); // остаток на начало и конец
    expect(screen.getByRole("link", { name: "Оплата от клиента" }).getAttribute("href")).toBe("/admin/finance/transactions?date_from=2026-12-01&date_to=2026-12-31&category_id=c1");
    expect(screen.getByRole("link", { name: "dec.csv" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Предыдущий период" }));
    await vi.waitFor(() => expect(get).toHaveBeenLastCalledWith("2026-11"));
  });

  it("ДДС без выписок за период: итоги «нет данных», прошлый неполный период с пометкой", async () => {
    const base = report();
    const empty = { ...base.currencies[0], no_data: true, in_minor: null, out_minor: null, net_minor: null, uncategorized: { in_minor: null, out_minor: null, count: 0 },
      transfers: { in_minor: null, out_minor: null, count: 0, net_minor: null }, sections: base.currencies[0].sections.map((x) => ({ ...x, in_minor: null, out_minor: null, net_minor: null, categories: [] })) };
    at("/admin/finance/dds", { getDds: vi.fn().mockResolvedValue(report({ currencies: [empty], previous: { period: "2026-11", from: "2026-11-01", to: "2026-11-30",
      currencies: [{ currency: "RUB", in_minor: 500, out_minor: 0, net_minor: 500, complete: false, no_data: false, categories: {} }] } })) });
    expect(await screen.findByText(/Суммы неизвестны, это не ноль/)).toBeTruthy();
    expect(screen.queryByText(/^0,00\s₽$/)).toBeNull(); // ни одного нуля в итогах
    expect(screen.getAllByText(/5,00.₽ \(неполные\)/).length).toBe(2); // итого и чистый поток прошлого периода
  });

  it("обзор: последний известный остаток с датой", async () => {
    at("/admin/finance", { getFinanceOverview: vi.fn().mockResolvedValue(overview({ balances: [{ id: "a1", closing: { amount_minor: null, reason: "no_statement" },
      latest: { amount_minor: 150000, reason: null, end_of: "2026-12-10" }, last_statement: "2026-12-10", coverage: cov }],
      month: { period: "2026-12", currencies: [{ currency: "RUB", in_minor: null, out_minor: null, net_minor: null, uncategorized: { in_minor: null, out_minor: null, count: 0 }, complete: false, no_data: true }] } })) });
    expect(await screen.findByText(/на конец 10.12.2026, дальше выписок нет/)).toBeTruthy();
    expect(screen.getByText(/нет данных, принятых выписок за месяц нет/)).toBeTruthy();
  });

  describe("счет ведет банк", () => {
    const bank = { last4: "1111", read_at: "2026-12-14T09:00:00Z", error: null as string | null, balance_minor: 100000 as number | null };
    const full = { state: "full" as const, until: "2026-12-14", gaps: [], error_ranges: [] };
    const show = (over: Partial<typeof bank> = {}, end_of = "2026-12-14", feed: object | null = { read_at: "2026-12-14T09:00:00Z", error: null }) =>
      at("/admin/finance", { getFinanceOverview: async () => overview({
        bank: feed,
        accounts: [{ ...account, bank: { ...bank, ...over } }],
        balances: [{ id: "a1", closing: { amount_minor: 90000, reason: null }, latest: { amount_minor: 90000, reason: null, end_of }, last_statement: "2026-12-14", coverage: full }],
      }) });

    it("остаток разошелся с банком: видны обе суммы, время чтения по Москве", async () => {
      show();
      expect(await screen.findByText(/^в банке .*1.000,00.*разница \+100,00/)).toBeTruthy();
      expect(screen.getByText(/последний раз 14\.12\.2026, 12:00 МСК/)).toBeTruthy();
    });
    it.each([[{ balance_minor: 90000 }, "2026-12-14"], [{ balance_minor: null }, "2026-12-14"], [{}, "2026-12-13"], [{ error: "refused" }, "2026-12-14"]])(
      "сошлось или сравнить нельзя: разницы нет (%o, %s)", async (over, end) => {
        show(over, end);
        await screen.findByText("Расчетный");
        expect(screen.queryByText(/разница/)).toBeNull();
      });
    it.each([["refused", /банк не дает выписку/], ["bad_answer", /данные неполные/], ["missing", /больше нет в ответе банка/]])("беда одного счета названа: %s", async (error, text) => {
      show({ error }, "2026-12-14", { read_at: "2026-12-14T09:00:00Z", error: "account" });
      expect(await screen.findByText(text)).toBeTruthy();
      expect(screen.getByText(/не по всем счетам/)).toBeTruthy();
    });
    it.each([["rejected", /не принимает токен/], ["unavailable", /не ответил/], ["tls", /сертификат/], ["key_unreadable", /не читается/], ["new_code", /не так, как мы ждем/]])("беда чтения названа: %s", async (error, text) => {
      show({}, "2026-12-14", { read_at: "2026-12-14T09:00:00Z", error });
      expect(await screen.findByText(text)).toBeTruthy();
      expect(screen.queryByText(/последнее чтение/)).toBeNull();
    });
    it("банк подключен, чтения еще не было: счет руками добавлять не зовем", async () => {
      at("/admin/finance", { getFinanceOverview: async () => overview({ accounts: [], bank: { read_at: null, error: null } }) });
      expect(await screen.findByText(/появятся здесь в течение 10 минут/)).toBeTruthy();
      expect(screen.queryByText("Счетов нет")).toBeNull();
    });
    it("файл в такой счет не загрузить, операции банка не отменить", async () => {
      const imp = (id: string, source: "api" | "file") => ({ id, account_id: "a1", filename: `выписка ${id}`, status: "confirmed" as const, uploaded_at: "2026-12-14T09:00:00Z", period_from: "2026-12-01", period_to: "2026-12-14", rows_total: 1, rows_new: 1, rows_duplicate: 0, rows_error: 0, source });
      at("/admin/finance/import", {
        getFinanceOverview: async () => overview({ accounts: [{ ...account, bank }, { ...account, id: "a2", name: "Касса" }] }),
        listFinImports: async () => [imp("1", "api"), imp("2", "file")],
      });
      const options = within(await screen.findByLabelText("Счет")).getAllByRole("option").map((o) => o.textContent);
      expect(options).toEqual(["выберите счет", "Касса, RUB"]);
      expect(within(screen.getByText("выписка 1").closest("tr")!).queryByText("Отменить импорт")).toBeNull();
      expect(within(screen.getByText("выписка 2").closest("tr")!).getByText("Отменить импорт")).toBeTruthy();
    });
  });
  it("ДДС без счетов: «Нет данных»", async () => {
    at("/admin/finance/dds", { getDds: vi.fn().mockResolvedValue(report({ currencies: [], accounts: [] })) });
    expect(await screen.findByText(/Счетов и операций нет/)).toBeTruthy();
  });

  it("приходы по клиентам: строка «Без клиента» и доля", async () => {
    const months = (m: number, v: number) => Array.from({ length: 12 }, (_, i) => (i === m ? v : 0));
    at("/admin/finance/clients", {
      listLedger: vi.fn().mockResolvedValue({ total: 0, unlabeled: 0, sums: [], items: [] }),
      listFinCategories: vi.fn().mockResolvedValue([]),
      listPaymentClients: vi.fn().mockResolvedValue({ items: [] }),
      getIncome: vi.fn().mockResolvedValue({
        year: 2026, today: "2026-12-14", accounts: [{ id: "a1", name: "Расчетный", currency: "RUB", coverage: { ...cov, state: "full", gaps: [] }, last_statement: "2026-12-13", sources: [{ id: "i1", filename: "год.csv", period_from: "2026-01-01", period_to: "2026-12-13", rows_error: 0 }] }],
        currencies: [{ currency: "RUB", rows: [{ client_id: "c1", client_name: "ВентПром", months: months(2, 30000), total_minor: 30000, count: 2, last_on: "2026-03-01" },
          { client_id: null, client_name: "Скрытый проект", months: months(2, 0), total_minor: 0, count: 1, last_on: "2026-03-01" }],
          unlabeled: { client_id: null, client_name: null, months: months(2, 10000), total_minor: 10000, count: 1, last_on: "2026-03-02" }, months: months(2, 40000), total_minor: 40000, unlabeled_minor: 10000 }],
      }),
    });
    expect(await screen.findByText(/Без клиента: 100,00 ₽ \(25,0 % всех поступлений\)/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "ВентПром" })).toBeTruthy();
    expect(screen.getByText("Скрытый проект").closest("a")).toBeNull(); // без номера ссылка увела бы к чужим приходам
    expect(screen.getByRole("link", { name: "Расчетный" }).getAttribute("href")).toBe("/admin/finance/transactions?account_id=a1&date_from=2026-01-01&date_to=2026-12-31"); // источник цифр
    expect(screen.queryByRole("link", { name: "год.csv" })).toBeNull(); // не стена выписок
    expect(screen.getByRole("link", { name: "Без клиента" }).getAttribute("href")).toContain("client_id=none");
  });

  it("приходы по клиентам: платежи одного плательщика привязываются разом, переводы и безымянные не смешиваются", async () => {
    const months = Array.from({ length: 12 }, () => 0);
    const report = { year: 2026, today: "2026-12-14", accounts: [], currencies: [{ currency: "RUB", rows: [], unlabeled: { client_id: null, client_name: null, months, total_minor: 1, count: 1, last_on: "2026-03-02" }, months, total_minor: 1, unlabeled_minor: 1 }] };
    const pay = (id: string, over: Partial<LedgerTx> = {}) => ({ ...tx(id, "in"), counterparty_name: "ООО Ромашка", counterparty_inn: "7700000000", ...over });
    const getIncome = vi.fn().mockResolvedValue(report);
    const label = vi.fn().mockRejectedValueOnce(new ApiRequestError("client_already_set", 409)).mockResolvedValue(2);
    at("/admin/finance/clients", {
      getIncome,
      labelLedger: label,
      listLedger: vi.fn().mockResolvedValue({ total: 5, unlabeled: 5, sums: [], items: [pay("t1"), pay("t2"), pay("t3", { counterparty_name: "", counterparty_inn: "" }), pay("t4", { counterparty_name: "", counterparty_inn: "" }), pay("t5", { category_id: "move", counterparty_inn: "1" })] }),
      listFinCategories: vi.fn().mockResolvedValue([cat("move", "transfer")]),
      listPaymentClients: vi.fn().mockResolvedValue({ total: 2, items: [{ id: "cl1", name: "ВентПром" }, { id: "gone", name: "Удаленный", status: "deleted" }] }),
    });
    expect(await screen.findByText(/платежей: 2, последний 01\.12\.2026/)).toBeTruthy();
    expect(screen.getAllByRole("combobox")).toHaveLength(3); // Ромашка и два безымянных по одному; перевод не показан
    const button = screen.getAllByRole("button", { name: "Привязать" })[0] as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(screen.queryByRole("option", { name: "Удаленный" })).toBeNull();
    fireEvent.change(screen.getByRole("combobox", { name: "Клиент для «ООО Ромашка»" }), { target: { value: "cl1" } });
    fireEvent.click(button);
    await waitFor(() => expect(label).toHaveBeenCalledWith(["t1", "t2"], { client_id: "cl1", only_without_client: true }));
    await waitFor(() => expect(button.disabled).toBe(false)); // отказ: строка на месте
    expect(screen.getByRole("combobox", { name: "Клиент для «ООО Ромашка»" })).toBeTruthy();
    fireEvent.click(button);
    expect(await screen.findByText("Привязано платежей: 2. Клиент: ВентПром.")).toBeTruthy();
    expect(screen.queryByRole("combobox", { name: "Клиент для «ООО Ромашка»" })).toBeNull();
    await waitFor(() => expect(getIncome).toHaveBeenCalledTimes(3)); // открытие, отказ, привязка
  });

  it("приходы по клиентам: другое имя или валюта не объединяются, читаются все страницы приходов и клиентов", async () => {
    const months = Array.from({ length: 12 }, () => 0);
    const report = { year: 2026, today: "2026-12-14", accounts: [], currencies: [{ currency: "RUB", rows: [], unlabeled: null, months, total_minor: 1, unlabeled_minor: 0 }] };
    const pay = (id: string, over: Partial<LedgerTx> = {}) => ({ ...tx(id, "in"), counterparty_name: "Альфа", counterparty_inn: "77", ...over });
    const list = vi.fn().mockImplementation((_f, offset = 0) => Promise.resolve({ total: 101, unlabeled: 101, sums: [],
      items: offset === 0 ? [pay("t1"), pay("t2", { counterparty_name: "Бета" }), pay("t3", { currency: "USD" })] : [pay("t4", { counterparty_inn: "88" })] }));
    at("/admin/finance/clients", {
      getIncome: vi.fn().mockResolvedValue(report),
      listLedger: list,
      listFinCategories: vi.fn().mockResolvedValue([]),
      listPaymentClients: vi.fn().mockImplementation((offset = 0) => Promise.resolve({ total: 2, items: [offset === 0 ? { id: "cl1", name: "Первый" } : { id: "cl2", name: "Старый" }] })),
    });
    expect(await screen.findAllByRole("combobox")).toHaveLength(4);
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ client_id: "none" }), 100);
    expect(screen.getAllByRole("option", { name: "Старый" })).toHaveLength(4);
    expect(screen.getByRole("link", { name: "всех приходах за год" }).getAttribute("href")).toBe("/admin/finance/transactions?date_from=2026-01-01&date_to=2026-12-31&direction=in");
  });

  it("операции: разметка выбранных, статьи по направлению, ошибка сервера показана", async () => {
    const label = vi.fn().mockRejectedValueOnce(new ApiRequestError("transaction_linked", 409)).mockResolvedValue(1);
    const list = vi.fn().mockResolvedValue({ total: 2, unlabeled: 2, sums: [{ currency: "RUB", direction: "in", amount_minor: 150050, count: 1 }], items: [tx("t1", "in"), { ...tx("t2", "out"), needs_check: true }] });
    at("/admin/finance/transactions?category_id=none", {
      listLedger: list,
      labelLedger: label,
      getFinanceOverview: vi.fn().mockResolvedValue(overview()),
      listFinCategories: vi.fn().mockResolvedValue([cat("cin", "in"), cat("cout", "out"), cat("ctr", "transfer")]),
      listPaymentClients: vi.fn().mockResolvedValue({ items: [{ id: "cl1", name: "ВентПром" }] }),
    });
    await screen.findByText("Контрагент t1");
    expect(list.mock.calls[0][0]).toEqual({ category_id: "none" });
    expect(screen.getAllByText(/Банк исправил реквизиты/)).toHaveLength(1);
    fireEvent.click(screen.getByRole("checkbox", { name: "Выбрать все на странице" }));
    const panel = screen.getByRole("generic", { name: "Разметка" });
    const options = within(panel).getAllByRole("option").map((o) => o.textContent);
    expect(options).toContain("Статья ctr");
    expect(options).not.toContain("Статья cin"); // приход и расход вместе: только перевод
    fireEvent.change(within(panel).getByLabelText("Клиент"), { target: { value: "cl1" } });
    fireEvent.click(within(panel).getByRole("button", { name: "Применить" }));
    expect(await screen.findByText(/Операция связана с оплатой клиента/)).toBeTruthy();
    expect(label).toHaveBeenCalledWith(["t1", "t2"], { client_id: "cl1" });
  });

  it("загрузка: период выписки уходит на сервер, предпросмотр, подтверждение", async () => {
    const upload = vi.fn().mockResolvedValue({ id: "i9", account_id: "a1", filename: "dec.csv", status: "parsed", uploaded_at: "2026-12-14T10:00:00Z", period_from: "2026-12-01", period_to: "2026-12-13",
      rows_total: 3, rows_new: 2, rows_duplicate: 0, rows_error: 1, income_minor: 1500000, expense_minor: 0, errors: [{ line: 4, code: "amount" }] });
    const confirm = vi.fn().mockResolvedValue({});
    at("/admin/finance/import", { getFinanceOverview: vi.fn().mockResolvedValue(overview()), listFinImports: vi.fn().mockResolvedValue([]), uploadStatement: upload, confirmFinImport: confirm });
    fireEvent.change(await screen.findByLabelText("Счет"), { target: { value: "a1" } });
    const file = new File(["date,direction\n"], "dec.csv", { type: "text/csv" });
    fireEvent.change(screen.getByLabelText("Файл CSV (до 10 МБ)"), { target: { files: [file] } });
    fireEvent.change(screen.getByLabelText("Период выписки с (как в банке)"), { target: { value: "2026-12-01" } });
    expect((screen.getByRole("button", { name: "Проверить файл" }) as HTMLButtonElement).disabled).toBe(true); // нет даты «по»
    fireEvent.change(screen.getByLabelText("по"), { target: { value: "2026-12-13" } });
    fireEvent.click(screen.getByRole("button", { name: "Проверить файл" }));
    expect(await screen.findByText(/строка 4 \(сумма\)/)).toBeTruthy();
    expect(upload).toHaveBeenCalledWith("a1", file, "dec.csv", { from: "2026-12-01", to: "2026-12-13" });
    fireEvent.click(screen.getByRole("button", { name: "Подтвердить и записать" }));
    expect(await screen.findByText("Импорт подтвержден: записано операций 2.")).toBeTruthy();
    expect(confirm).toHaveBeenCalledWith("i9");
  });

  it("настройки: стартовый набор статей при пустом списке, ошибка свежего входа", async () => {
    const seed = vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403));
    at("/admin/finance/settings", { getFinanceOverview: vi.fn().mockResolvedValue(overview()), listFinCategories: vi.fn().mockResolvedValue([]), seedFinCategories: seed });
    fireEvent.click(await screen.findByRole("button", { name: "Создать стартовый набор" }));
    expect(await screen.findByText("Для изменений подтвердите вход кодом из приложения.")).toBeTruthy();
    expect(screen.getByLabelText("Код из приложения")).toBeTruthy();
    expect(screen.getByText(/Расчетный, RUB/)).toBeTruthy();
  });

  const ledger = (over = {}) => ({ total: 1, unlabeled: 0, sums: [], items: [tx("1", "in")], ...over });
  const ops = (over: Partial<Api>) => at("/admin/finance/transactions", { listFinCategories: vi.fn().mockResolvedValue([cat("c1", "in")]), listPaymentClients: vi.fn().mockResolvedValue({ items: [] }),
    getFinanceOverview: vi.fn().mockResolvedValue(overview()), listLedger: vi.fn().mockResolvedValue(ledger()), ...over });

  it("операции: сбой банка и неподтвержденные выписки видны, без них предупреждений нет", async () => {
    ops({ getFinanceOverview: vi.fn().mockResolvedValue(overview({ imports_parsed: 2, bank: { read_at: null, error: "rejected" } })) });
    expect(await screen.findByText(/Банк не принимает токен/)).toBeTruthy();
    expect(screen.getByText(/Выписок ждут подтверждения: 2/)).toBeTruthy();
    cleanup();
    ops({});
    await screen.findByText("Контрагент 1");
    expect(screen.queryByText(/Банк не|ждут подтверждения/)).toBeNull();
  });

  it("операции: вторая страница опустела после разметки, «Назад» остается", async () => {
    const list = vi.fn().mockResolvedValueOnce(ledger({ total: 101 })).mockResolvedValueOnce(ledger({ total: 100, items: [] })).mockResolvedValue(ledger({ total: 100 }));
    ops({ listLedger: list });
    fireEvent.click(await screen.findByText("Дальше"));
    expect(await screen.findByText(/остальные на предыдущей/)).toBeTruthy();
    fireEvent.click(screen.getByText("Назад"));
    expect(await screen.findByText("Контрагент 1")).toBeTruthy();
  });
});

describe("закрытый счет (Issue #1618)", () => {
  const bank = (over = {}) => ({ last4: "2222", read_at: null, error: "missing", balance_minor: null, ...over });
  const latest = (leftover_minor: number | null, end_of: string) => ({ id: "a1", leftover_minor, closing: { amount_minor: 0, reason: null }, latest: { amount_minor: 0, reason: null, end_of }, last_statement: end_of, coverage: { state: "closed" as const, until: end_of, gaps: [], error_ranges: [] } });

  it("обзор называет день закрытия вместо ошибки банка и показывает оставшиеся деньги", async () => {
    const closed = { ...account, closed_on: "2026-11-30", bank: bank() };
    const show = (amount: number) => at("/admin/finance", { getFinanceOverview: vi.fn().mockResolvedValue(overview({ accounts: [closed], balances: [latest(amount, "2026-11-30")] })) });
    const { unmount } = show(0);
    expect(await screen.findByText("закрыт 30.11.2026")).toBeTruthy();
    expect(screen.getByText("Счет закрыт 30.11.2026")).toBeTruthy();
    expect(screen.queryByText(/в ответе банка/)).toBeNull();
    expect(screen.queryByText(/дальше выписок нет/)).toBeNull();
    expect(screen.queryByText(/должен быть ноль/)).toBeNull();
    unmount();
    show(1500);
    expect(await screen.findByText(/у закрытого счета по операциям осталось 15,00.*должен быть ноль/)).toBeTruthy();
  });

  it("открытый счет, пропавший из банка, советует указать последний день", async () => {
    at("/admin/finance", { getFinanceOverview: vi.fn().mockResolvedValue(overview({ accounts: [{ ...account, bank: bank() }] })) });
    expect(await screen.findByText(/укажите его последний день/)).toBeTruthy();
  });

  it("последний день счета сохраняется и снимается", async () => {
    const updateFinAccount = vi.fn().mockResolvedValue(account);
    const page = (closed_on: string | null) => at("/admin/finance/settings", { getFinanceOverview: vi.fn().mockResolvedValue(overview({ accounts: [{ ...account, closed_on }] })), listFinCategories: vi.fn().mockResolvedValue([]), updateFinAccount });
    const { unmount } = page(null);
    fireEvent.click(await screen.findByRole("button", { name: "Изменить" }));
    fireEvent.change(screen.getByLabelText("Последний день счета, если он закрыт"), { target: { value: "2026-11-30" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить счет" }));
    await waitFor(() => expect(updateFinAccount).toHaveBeenCalledWith("a1", expect.objectContaining({ closed_on: "2026-11-30" })));
    unmount();
    page("2026-11-30");
    expect(await screen.findByText("(закрыт 30.11.2026)", { exact: false })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Изменить" }));
    fireEvent.change(screen.getByLabelText("Последний день счета, если он закрыт"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить счет" }));
    await waitFor(() => expect(updateFinAccount).toHaveBeenLastCalledWith("a1", expect.objectContaining({ closed_on: null })));
  });

  it("убрать можно только счет без номера, которого в банке больше нет, и после второго вопроса", async () => {
    const removeFinAccount = vi.fn().mockRejectedValue(new ApiRequestError("account_not_removable", 409));
    const accounts = [{ ...account, name: "Без номера", bank: bank({ last4: "" }) }, { ...account, id: "a2", bank: bank() }, { ...account, id: "a3", bank: bank({ last4: "", error: null }) }];
    at("/admin/finance/settings", { getFinanceOverview: vi.fn().mockResolvedValue(overview({ accounts })), listFinCategories: vi.fn().mockResolvedValue([]), removeFinAccount });
    fireEvent.click(await screen.findByRole("button", { name: "Убрать" }));
    expect(removeFinAccount).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Да, убрать" }));
    expect(await screen.findByText(/Убрать можно только счет без номера/)).toBeTruthy();
    expect(removeFinAccount).toHaveBeenCalledWith("a1");
  });
});
