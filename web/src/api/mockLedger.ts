// Демо финансов (Issue #69) для режима ?mock=admin: выдуманный счет и операции «ВентПром (демо)». Не боевой код,
// в боевую сборку не попадает. Расчеты упрощены: настоящий ДДС, остатки и покрытие считает сервер.
import {
  ApiRequestError,
  type Api,
  type DdsReport,
  type FinAccount,
  type FinCategory,
  type FinCoverage,
  type FinImport,
  type IncomeReport,
  type LedgerFilters,
  type LedgerTx,
} from "./types";

type LedgerApi = Pick<
  Api,
  | "getFinanceOverview"
  | "createFinAccount"
  | "updateFinAccount"
  | "removeFinAccount"
  | "listFinCategories"
  | "createFinCategory"
  | "updateFinCategory"
  | "seedFinCategories"
  | "listLedger"
  | "labelLedger"
  | "exportLedgerCsv"
  | "getDds"
  | "getIncome"
  | "listFinImports"
  | "uploadStatement"
  | "confirmFinImport"
  | "rejectFinImport"
  | "getStatementTemplate"
>;

const TODAY = "2026-12-11";
const STARTER: [string, FinCategory["direction"], FinCategory["dds_section"]?][] = [
  ["Оплата от клиента", "in"],
  ["Прочие поступления", "in"],
  ["Подписки и сервисы ИИ", "out"],
  ["Хостинг и домены", "out"],
  ["Налоги и взносы", "out"],
  ["Реклама и маркетинг", "out"],
  ["Подрядчики и услуги", "out"],
  ["Прочие расходы", "out"],
  ["Перевод между счетами", "transfer"],
  ["Проценты по счетам", "in"],
  ["Комиссии банка", "out"],
  ["Вывод владельцу", "out", "financing"],
  ["Взнос владельца", "in", "financing"],
];
const TEMPLATE = "date,direction,amount,currency,counterparty_name,counterparty_inn,purpose,bank_ref\n";

export function createLedgerMock(read: () => void, write: () => void, clients: () => { id: string; name: string }[]): LedgerApi {
  const accounts: FinAccount[] = [{ id: "acc-1", name: "Расчетный счет (демо)", kind: "bank", currency: "RUB", is_active: true, closed_on: null, opening_date: "2026-11-01", opening_balance_minor: 5000000, bank: null }];
  const categories: FinCategory[] = STARTER.map(([name, direction, section], i) => ({ id: `cat-${i + 1}`, name, direction, dds_section: section ?? "operating", sort: (i + 1) * 10, is_active: true, used: 0 }));
  const imports: FinImport[] = [
    { id: "imp-1", account_id: "acc-1", filename: "ноябрь.csv", status: "confirmed", uploaded_at: "2026-12-02T09:00:00Z", period_from: "2026-11-01", period_to: "2026-11-30", rows_total: 2, rows_new: 2, rows_duplicate: 0, rows_error: 0, source: "file" },
    { id: "imp-2", account_id: "acc-1", filename: "декабрь.csv", status: "confirmed", uploaded_at: "2026-12-11T09:00:00Z", period_from: "2026-12-01", period_to: "2026-12-10", rows_total: 3, rows_new: 3, rows_duplicate: 0, rows_error: 0, source: "file" },
  ];
  const tx = (id: string, imp: string, day: string, direction: "in" | "out", amount: number, name: string, purpose: string, cat: string | null, client: string | null): LedgerTx => ({
    id, account_id: "acc-1", account_name: accounts[0].name, account_currency: "RUB", import_id: imp, occurred_on: day, direction, amount_minor: amount, currency: "RUB",
    counterparty_name: name, counterparty_inn: "", purpose, bank_ref: id, category_id: cat, category_name: null, client_id: client, client_name: null,
    status: cat ? "categorized" : "new", needs_check: false, note: "", is_manual: false, payment_id: null,
  });
  const txs: LedgerTx[] = [
    tx("t1", "imp-1", "2026-11-05", "in", 4500000, "ООО ВентПром (демо)", "Оплата по счету 1", "cat-1", "c2"),
    tx("t2", "imp-1", "2026-11-20", "out", 99050, "Хостинг (демо)", "Оплата хостинга", "cat-4", null),
    tx("t3", "imp-2", "2026-12-02", "out", 250000, "Сервис ИИ (демо)", "Подписка", null, null),
    tx("t4", "imp-2", "2026-12-05", "in", 1500000, "ИП Демо", "Предоплата", null, null),
    tx("t5", "imp-2", "2026-12-08", "out", 100000, "Перевод (демо)", "Перевод на карту", "cat-9", null),
  ];
  const view = (t: LedgerTx): LedgerTx => ({
    ...t,
    category_name: categories.find((c) => c.id === t.category_id)?.name ?? null,
    client_name: t.client_id ? (clients().find((c) => c.id === t.client_id)?.name ?? "") : null,
  });
  const live = () => txs.filter((t) => imports.find((i) => i.id === t.import_id)?.status === "confirmed");
  const coverage = (accountId: string, from: string, to: string): FinCoverage => {
    const closed = accounts.find((a) => a.id === accountId)?.closed_on ?? TODAY;
    const passed = to < TODAY ? to : TODAY;
    if (passed < from) return { state: "future", until: null, gaps: [], error_ranges: [] };
    const until = closed < passed ? closed : passed;
    if (until < from) return { state: "closed", until, gaps: [], error_ranges: [] };
    const mine = imports.filter((i) => i.account_id === accountId && i.status === "confirmed" && i.period_from && i.period_to && i.period_from <= until && i.period_to >= from);
    if (!mine.length) return { state: "none", until, gaps: [[from, until]], error_ranges: [] };
    const last = mine.reduce((m, i) => ((i.period_to ?? "") > m ? (i.period_to ?? "") : m), "");
    return last >= until ? { state: "full", until, gaps: [], error_ranges: [] } : { state: "partial", until, gaps: [[nextDay(last), until]], error_ranges: [] };
  };
  const filtered = (f: LedgerFilters) =>
    live()
      .filter((t) => (!f.account_id || t.account_id === f.account_id) && (!f.date_from || t.occurred_on >= f.date_from) && (!f.date_to || t.occurred_on <= f.date_to))
      .filter((t) => (!f.category_id ? true : f.category_id === "none" ? !t.category_id : t.category_id === f.category_id))
      .filter((t) => (!f.client_id ? true : f.client_id === "none" ? !t.client_id : t.client_id === f.client_id))
      .filter((t) => (!f.status || t.status === f.status) && (!f.direction || t.direction === f.direction) && (!f.import_id || t.import_id === f.import_id))
      .filter((t) => !f.q || `${t.counterparty_name} ${t.purpose}`.toLowerCase().includes(f.q.toLowerCase()))
      .sort((a, b) => b.occurred_on.localeCompare(a.occurred_on));
  const dds = (from: string, to: string) => {
    const rows = live().filter((t) => t.occurred_on >= from && t.occurred_on <= to);
    const lines = new Map<string, { id: string; name: string; direction: FinCategory["direction"]; is_active: boolean; in_minor: number; out_minor: number; count: number }>();
    const unc = { in_minor: 0, out_minor: 0, count: 0 };
    const tr = { in_minor: 0, out_minor: 0, count: 0, net_minor: 0 };
    for (const t of rows) {
      const c = categories.find((x) => x.id === t.category_id);
      const key = t.direction === "in" ? "in_minor" : "out_minor";
      if (!c) {
        unc[key] += t.amount_minor;
        unc.count += 1;
      } else if (c.direction === "transfer") {
        tr[key] += t.amount_minor;
        tr.count += 1;
      } else {
        const l = lines.get(c.id) ?? { id: c.id, name: c.name, direction: c.direction, is_active: c.is_active, in_minor: 0, out_minor: 0, count: 0 };
        l[key] += t.amount_minor;
        l.count += 1;
        lines.set(c.id, l);
      }
    }
    tr.net_minor = tr.in_minor - tr.out_minor;
    const cats = [...lines.values()];
    const sin = cats.reduce((s, l) => s + l.in_minor, 0);
    const sout = cats.reduce((s, l) => s + l.out_minor, 0);
    const before = (day: string) => {
      const a = accounts[0];
      if (!a.opening_date || a.opening_balance_minor === null || day < a.opening_date) return null;
      return live().filter((t) => t.occurred_on < day).reduce((s, t) => s + (t.direction === "in" ? t.amount_minor : -t.amount_minor), a.opening_balance_minor);
    };
    const cov = coverage("acc-1", from, to);
    const closingDay = nextDay(to < TODAY ? to : TODAY);
    const closing = cov.state === "full" || cov.state === "closed" ? before(closingDay) : null;
    return {
      currency: {
        currency: "RUB",
        sections: [
          { key: "operating" as const, in_minor: sin, out_minor: sout, net_minor: sin - sout, categories: cats },
          { key: "investing" as const, in_minor: 0, out_minor: 0, net_minor: 0, categories: [] },
          { key: "financing" as const, in_minor: 0, out_minor: 0, net_minor: 0, categories: [] },
        ],
        uncategorized: unc,
        transfers: tr,
        in_minor: sin + unc.in_minor,
        out_minor: sout + unc.out_minor,
        net_minor: sin + unc.in_minor - sout - unc.out_minor,
        opening_minor: before(from),
        closing_minor: closing,
        accounts: 1,
        complete: cov.state === "full" || cov.state === "closed",
        no_data: false,
      },
      account: {
        id: "acc-1", name: accounts[0].name, currency: "RUB", is_active: true, coverage: cov, last_statement: "2026-12-10",
        in_minor: cov.state === "none" ? null : rows.filter((t) => t.direction === "in").reduce((s, t) => s + t.amount_minor, 0),
        out_minor: cov.state === "none" ? null : rows.filter((t) => t.direction === "out").reduce((s, t) => s + t.amount_minor, 0),
        foreign_rows: 0,
        opening: { amount_minor: before(from), reason: before(from) === null ? "before_opening" : null },
        closing: { amount_minor: closing, reason: closing === null ? "no_statement" : null, as_of: closingDay },
        sources: imports.filter((i) => i.status === "confirmed" && (i.period_from ?? "") <= to && (i.period_to ?? "") >= from).map((i) => ({ id: i.id, filename: i.filename, period_from: i.period_from ?? "", period_to: i.period_to ?? "", rows_error: i.rows_error })),
      },
    };
  };
  const bounds = (period: string): [string, string, DdsReport["kind"], string] => {
    const m = /^(\d{4})-(\d{2})$/.exec(period);
    if (m) {
      const y = Number(m[1]);
      const mo = Number(m[2]);
      const prev = mo === 1 ? `${y - 1}-12` : `${y}-${String(mo - 1).padStart(2, "0")}`;
      return [`${period}-01`, new Date(Date.UTC(y, mo, 0)).toISOString().slice(0, 10), "month", prev];
    }
    const q = /^(\d{4})-Q([1-4])$/.exec(period);
    if (q) {
      const y = Number(q[1]);
      const n = Number(q[2]);
      return [`${y}-${String(3 * n - 2).padStart(2, "0")}-01`, new Date(Date.UTC(y, 3 * n, 0)).toISOString().slice(0, 10), "quarter", n === 1 ? `${y - 1}-Q4` : `${y}-Q${n - 1}`];
    }
    const yr = /^(\d{4})$/.exec(period);
    if (yr) return [`${period}-01-01`, `${period}-12-31`, "year", String(Number(period) - 1)];
    throw new ApiRequestError("bad_period", 400);
  };
  return {
    async getFinanceOverview() {
      read();
      const month = dds("2026-12-01", "2026-12-31");
      return {
        accounts: accounts.map((a) => ({ ...a })),
        today: TODAY,
        balances: [{ id: "acc-1", closing: month.account.closing, latest: { amount_minor: dds("2026-12-01", "2026-12-10").currency.closing_minor, reason: null, end_of: "2026-12-10" }, last_statement: "2026-12-10", coverage: month.account.coverage, leftover_minor: accounts[0].closed_on ? dds("2026-12-01", "2026-12-10").currency.closing_minor : null }],
        month: { period: "2026-12", currencies: [{ currency: "RUB", in_minor: month.currency.in_minor, out_minor: month.currency.out_minor, net_minor: month.currency.net_minor, uncategorized: month.currency.uncategorized, complete: month.currency.complete, no_data: false }] },
        to_label: live().filter((t) => !t.category_id).length,
        imports_parsed: imports.filter((i) => i.status === "parsed").length,
        bank: null,
      };
    },
    async createFinAccount(input) {
      write();
      const a: FinAccount = { id: `acc-${accounts.length + 1}`, name: input.name, kind: input.kind, currency: input.currency, is_active: true, closed_on: null, opening_date: input.opening_date, opening_balance_minor: input.opening_date ? input.opening_balance_minor : null, bank: null };
      accounts.push(a);
      return { ...a };
    },
    async updateFinAccount(accountId, patch) {
      write();
      const a = accounts.find((x) => x.id === accountId);
      if (!a) throw new ApiRequestError("not_found", 404);
      Object.assign(a, patch);
      if (!a.opening_date) a.opening_balance_minor = null;
      return { ...a };
    },
    async removeFinAccount() {
      write();
      throw new ApiRequestError("account_not_removable", 409);
    },
    async listFinCategories() {
      read();
      return categories.map((c) => ({ ...c, used: live().filter((t) => t.category_id === c.id).length }));
    },
    async createFinCategory(input) {
      write();
      if (categories.some((c) => c.name.toLowerCase() === input.name.trim().toLowerCase())) throw new ApiRequestError("name_taken", 409);
      const c: FinCategory = { id: `cat-${categories.length + 1}`, ...input, name: input.name.trim(), is_active: true, used: 0 };
      categories.push(c);
      return { ...c };
    },
    async updateFinCategory(categoryId, patch) {
      write();
      const c = categories.find((x) => x.id === categoryId);
      if (!c) throw new ApiRequestError("not_found", 404);
      Object.assign(c, patch);
      return { ...c };
    },
    async seedFinCategories() {
      write();
      throw new ApiRequestError("categories_exist", 409);
    },
    async listLedger(filters, offset = 0) {
      read();
      const rows = filtered(filters);
      const sums = new Map<string, { currency: string; direction: "in" | "out"; amount_minor: number; count: number }>();
      for (const t of rows) {
        const k = `${t.currency}|${t.direction}`;
        const s = sums.get(k) ?? { currency: t.currency, direction: t.direction, amount_minor: 0, count: 0 };
        s.amount_minor += t.amount_minor;
        s.count += 1;
        sums.set(k, s);
      }
      return { total: rows.length, unlabeled: live().filter((t) => !t.category_id).length, sums: [...sums.values()], items: rows.slice(offset, offset + 100).map(view) };
    },
    async labelLedger(ids, input) {
      write();
      const rows = txs.filter((t) => ids.includes(t.id));
      const cat = input.category_id ? categories.find((c) => c.id === input.category_id) : null;
      if (input.only_without_client && rows.some((t) => t.client_id && t.client_id !== input.client_id)) throw new ApiRequestError("client_already_set", 409);
      if (cat && cat.direction !== "transfer" && rows.some((t) => t.direction !== cat.direction)) throw new ApiRequestError("category_direction", 409);
      for (const t of rows) {
        if ("category_id" in input) {
          t.category_id = input.category_id ?? null;
          t.status = t.category_id ? "categorized" : "new";
        }
        if ("client_id" in input) t.client_id = input.client_id ?? null;
        if (input.note !== undefined) t.note = input.note;
      }
      return rows.length;
    },
    async exportLedgerCsv(filters) {
      read();
      const lines = filtered(filters).map((t) => [t.occurred_on, t.direction, (t.amount_minor / 100).toFixed(2), t.currency].join(";"));
      return new Blob(["date;direction;amount;currency\n" + lines.join("\n")], { type: "text/csv" });
    },
    async getDds(period = "2026-12") {
      read();
      const [from, to, kind, prevKey] = bounds(period);
      const cur = dds(from, to);
      const [pf, pt] = bounds(prevKey);
      const prev = dds(pf, pt);
      return {
        period, kind, from, to, today: TODAY, currencies: [cur.currency], accounts: [cur.account],
        previous: { period: prevKey, from: pf, to: pt, currencies: [{ currency: "RUB", in_minor: prev.currency.in_minor, out_minor: prev.currency.out_minor, net_minor: prev.currency.net_minor, complete: prev.currency.complete, no_data: prev.account.coverage.state === "none", categories: Object.fromEntries(prev.currency.sections.flatMap((s) => s.categories).map((l) => [l.id, { in_minor: l.in_minor, out_minor: l.out_minor }])) }] },
      };
    },
    async getIncome(year = 2026): Promise<IncomeReport> {
      read();
      const rows = live().filter((t) => t.direction === "in" && t.occurred_on.startsWith(String(year)) && categories.find((c) => c.id === t.category_id)?.direction !== "transfer");
      const byClient = new Map<string | null, { client_id: string | null; client_name: string | null; months: number[]; total_minor: number; count: number; last_on: string | null }>();
      const months = Array(12).fill(0) as number[];
      for (const t of rows) {
        const r = byClient.get(t.client_id) ?? { client_id: t.client_id, client_name: t.client_id ? (clients().find((c) => c.id === t.client_id)?.name ?? "") : null, months: Array(12).fill(0) as number[], total_minor: 0, count: 0, last_on: null };
        const m = Number(t.occurred_on.slice(5, 7)) - 1;
        r.months[m] += t.amount_minor;
        r.total_minor += t.amount_minor;
        r.count += 1;
        r.last_on = !r.last_on || t.occurred_on > r.last_on ? t.occurred_on : r.last_on;
        months[m] += t.amount_minor;
        byClient.set(t.client_id, r);
      }
      const unlabeled = byClient.get(null) ?? null;
      byClient.delete(null);
      const total = months.reduce((s, x) => s + x, 0);
      return {
        year, today: TODAY,
        currencies: total ? [{ currency: "RUB", rows: [...byClient.values()], unlabeled, months, total_minor: total, unlabeled_minor: unlabeled?.total_minor ?? 0 }] : [],
        accounts: [{ id: "acc-1", name: accounts[0].name, currency: "RUB", coverage: coverage("acc-1", `${year}-01-01`, `${year}-12-31`), last_statement: "2026-12-10", sources: [] }],
      };
    },
    async listFinImports() {
      read();
      return imports.map((i) => ({ ...i })).reverse();
    },
    async uploadStatement(accountId, file, filename, period) {
      write();
      const text = await file.text();
      if (!text.startsWith("date,direction,amount")) throw new ApiRequestError("needs_profile", 422);
      const n = text.trim().split("\n").length - 1;
      const imp: FinImport = { id: `imp-${imports.length + 1}`, account_id: accountId, filename, status: "parsed", uploaded_at: new Date().toISOString(), period_from: period?.from ?? null, period_to: period?.to ?? null, rows_total: n, rows_new: n, rows_duplicate: 0, rows_error: 0, source: "file" };
      imports.push(imp);
      return { ...imp, income_minor: 0, expense_minor: 0, errors: [] };
    },
    async confirmFinImport(importId) {
      write();
      const i = imports.find((x) => x.id === importId);
      if (!i) throw new ApiRequestError("not_found", 404);
      if (i.status !== "parsed") throw new ApiRequestError("not_parsed", 409);
      i.status = "confirmed";
      return { ...i };
    },
    async rejectFinImport(importId) {
      write();
      const i = imports.find((x) => x.id === importId);
      if (!i) throw new ApiRequestError("not_found", 404);
      if (i.status === "rejected") throw new ApiRequestError("already_rejected", 409);
      i.status = "rejected";
      return { ...i };
    },
    async getStatementTemplate() {
      read();
      return new Blob([TEMPLATE], { type: "text/csv" });
    },
  };
}

function nextDay(iso: string): string {
  return new Date(Date.parse(`${iso}T00:00:00Z`) + 86_400_000).toISOString().slice(0, 10);
}
