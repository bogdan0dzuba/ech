// Разбор ответов финансов (раздел finance, Issue #69): счета, статьи, операции, ДДС, приходы по клиентам, импорты.
// Деньги только целым числом копеек: иное это сбой ответа (bad_response), а не ноль. null в сумме и остатке
// сохраняется как null («нет данных»), не превращается в ноль.
import {
  ApiRequestError,
  type CoverageState,
  type DdsAccount,
  type DdsCurrency,
  type DdsFlow,
  type DdsPrevious,
  type DdsReport,
  type DdsSectionKey,
  type FinAccount,
  type FinAccountBank,
  type FinAccountKind,
  type FinBalance,
  type FinCategory,
  type FinCategoryDirection,
  type FinCoverage,
  type FinImport,
  type FinImportPreview,
  type FinOverview,
  type IncomeReport,
  type IncomeRow,
  type LedgerPage,
  type LedgerStatus,
  type LedgerTx,
} from "./types";

const bad = () => new ApiRequestError("bad_response", 502);
const obj = (raw: unknown): Record<string, unknown> => {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw bad();
  return raw as Record<string, unknown>;
};
const list = (v: unknown): unknown[] => {
  if (!Array.isArray(v)) throw bad();
  return v;
};
const str = (v: unknown): string => (typeof v === "string" ? v : "");
const strOrNull = (v: unknown): string | null => (typeof v === "string" ? v : null);
const id = (v: unknown): string => {
  if (typeof v !== "string" || !v) throw bad();
  return v;
};
/** Копейки: целое безопасное число, иначе сбой ответа. */
export const money = (v: unknown): number => {
  if (typeof v !== "number" || !Number.isSafeInteger(v)) throw bad();
  return v;
};
/** Копейки или null (нет данных). */
export const moneyOrNull = (v: unknown): number | null => (v === null || v === undefined ? null : money(v));
const count = (v: unknown): number => (typeof v === "number" && Number.isSafeInteger(v) && v >= 0 ? v : 0);
const pick = <T extends string>(v: unknown, allowed: readonly T[], fallback: T): T => (allowed.includes(v as T) ? (v as T) : fallback);
const ranges = (v: unknown): [string, string][] =>
  Array.isArray(v) ? v.filter((r): r is [string, string] => Array.isArray(r) && r.length === 2 && typeof r[0] === "string" && typeof r[1] === "string") : [];

const DIRECTIONS: FinCategoryDirection[] = ["in", "out", "transfer"];
const SECTIONS: DdsSectionKey[] = ["operating", "investing", "financing"];
const KINDS: FinAccountKind[] = ["bank", "cash", "payment_system"];
const COVERAGE: CoverageState[] = ["full", "partial", "none", "future", "closed"];
const STATUSES: LedgerStatus[] = ["new", "categorized", "confirmed"];

export function normalizeFinCategory(raw: unknown): FinCategory {
  const o = obj(raw);
  return {
    id: id(o.id),
    name: str(o.name),
    // неизвестное направление: «перевод», чтобы статья не попала в разметку прихода или расхода по ошибке
    direction: pick(o.direction, DIRECTIONS, "transfer"),
    dds_section: pick(o.dds_section, SECTIONS, "operating"),
    sort: count(o.sort),
    is_active: o.is_active === true,
    used: count(o.used),
  };
}

function normalizeBank(raw: unknown): FinAccountBank {
  const o = obj(raw);
  return { last4: str(o.last4), read_at: strOrNull(o.read_at), error: strOrNull(o.error), balance_minor: moneyOrNull(o.balance_minor) };
}

export function normalizeFinAccount(raw: unknown): FinAccount {
  const o = obj(raw);
  return {
    id: id(o.id),
    name: str(o.name),
    kind: pick(o.kind, KINDS, "bank"),
    currency: str(o.currency),
    is_active: o.is_active === true,
    closed_on: strOrNull(o.closed_on),
    opening_date: strOrNull(o.opening_date),
    opening_balance_minor: moneyOrNull(o.opening_balance_minor),
    bank: o.bank && typeof o.bank === "object" ? normalizeBank(o.bank) : null,
  };
}

export function normalizeCoverage(raw: unknown): FinCoverage {
  const o = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  // неизвестное покрытие считаем отсутствием выписки, а не полнотой
  return { state: pick(o.state, COVERAGE, "none"), until: strOrNull(o.until), gaps: ranges(o.gaps), error_ranges: ranges(o.error_ranges) };
}

export function normalizeBalance(raw: unknown): FinBalance {
  const o = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  return {
    amount_minor: moneyOrNull(o.amount_minor),
    reason: strOrNull(o.reason),
    ...(typeof o.as_of === "string" ? { as_of: o.as_of } : {}),
    ...(Array.isArray(o.gaps) ? { gaps: ranges(o.gaps) } : {}),
  };
}

const flow = (raw: unknown): DdsFlow => {
  const o = obj(raw);
  return { in_minor: moneyOrNull(o.in_minor), out_minor: moneyOrNull(o.out_minor), count: count(o.count) };
};
/** Источники-импорты цифры (раздел 6 ADMIN.md). */
const sourceList = (v: unknown) =>
  Array.isArray(v)
    ? v.map((s) => {
        const x = obj(s);
        return { id: id(x.id), filename: str(x.filename), period_from: str(x.period_from), period_to: str(x.period_to), rows_error: count(x.rows_error) };
      })
    : [];

export function normalizeOverview(raw: unknown): FinOverview {
  const r = obj(raw);
  const month = obj(r.month);
  return {
    accounts: list(r.accounts).map(normalizeFinAccount),
    today: str(r.today),
    balances: list(r.balances).map((b) => {
      const o = obj(b);
      return {
        id: id(o.id),
        closing: normalizeBalance(o.closing),
        latest: { ...normalizeBalance(o.latest), end_of: o.latest && typeof o.latest === "object" ? strOrNull((o.latest as Record<string, unknown>).end_of) : null },
        last_statement: strOrNull(o.last_statement),
        coverage: normalizeCoverage(o.coverage),
        leftover_minor: moneyOrNull(o.leftover_minor),
      };
    }),
    month: {
      period: str(month.period),
      currencies: list(month.currencies).map((c) => {
        const o = obj(c);
        return { currency: str(o.currency), in_minor: moneyOrNull(o.in_minor), out_minor: moneyOrNull(o.out_minor), net_minor: moneyOrNull(o.net_minor), uncategorized: flow(o.uncategorized), complete: o.complete === true, no_data: o.no_data === true };
      }),
    },
    to_label: count(r.to_label),
    imports_parsed: count(r.imports_parsed),
    bank: r.bank && typeof r.bank === "object" ? { read_at: strOrNull(obj(r.bank).read_at), error: strOrNull(obj(r.bank).error) } : null,
  };
}

function normalizeDdsCurrency(raw: unknown): DdsCurrency {
  const o = obj(raw);
  const transfers = obj(o.transfers);
  return {
    currency: str(o.currency),
    sections: list(o.sections).map((s) => {
      const x = obj(s);
      return {
        key: pick(x.key, SECTIONS, "operating"),
        in_minor: moneyOrNull(x.in_minor),
        out_minor: moneyOrNull(x.out_minor),
        net_minor: moneyOrNull(x.net_minor),
        categories: list(x.categories).map((c) => {
          const y = obj(c);
          return { id: id(y.id), name: str(y.name), direction: pick(y.direction, DIRECTIONS, "transfer"), is_active: y.is_active === true, in_minor: money(y.in_minor), out_minor: money(y.out_minor), count: count(y.count) };
        }),
      };
    }),
    uncategorized: flow(o.uncategorized),
    transfers: { ...flow(transfers), net_minor: moneyOrNull(transfers.net_minor) },
    in_minor: moneyOrNull(o.in_minor),
    out_minor: moneyOrNull(o.out_minor),
    net_minor: moneyOrNull(o.net_minor),
    no_data: o.no_data === true,
    opening_minor: moneyOrNull(o.opening_minor),
    closing_minor: moneyOrNull(o.closing_minor),
    accounts: count(o.accounts),
    complete: o.complete === true,
  };
}

function normalizeDdsAccount(raw: unknown): DdsAccount {
  const o = obj(raw);
  return {
    id: id(o.id),
    name: str(o.name),
    currency: str(o.currency),
    is_active: o.is_active === true,
    coverage: normalizeCoverage(o.coverage),
    last_statement: strOrNull(o.last_statement),
    in_minor: moneyOrNull(o.in_minor),
    out_minor: moneyOrNull(o.out_minor),
    foreign_rows: count(o.foreign_rows),
    opening: normalizeBalance(o.opening),
    closing: normalizeBalance(o.closing),
    sources: sourceList(o.sources),
  };
}

function normalizePrevious(raw: unknown): DdsPrevious | null {
  if (raw === null || raw === undefined) return null;
  const o = obj(raw);
  return {
    period: str(o.period),
    from: str(o.from),
    to: str(o.to),
    currencies: list(o.currencies).map((c) => {
      const x = obj(c);
      const cats: Record<string, { in_minor: number; out_minor: number }> = {};
      const raw = x.categories && typeof x.categories === "object" ? (x.categories as Record<string, unknown>) : {};
      for (const [k, v] of Object.entries(raw)) {
        const y = obj(v);
        cats[k] = { in_minor: money(y.in_minor), out_minor: money(y.out_minor) };
      }
      return { currency: str(x.currency), in_minor: moneyOrNull(x.in_minor), out_minor: moneyOrNull(x.out_minor), net_minor: moneyOrNull(x.net_minor), complete: x.complete === true, no_data: x.no_data === true, categories: cats };
    }),
  };
}

export function normalizeDds(raw: unknown): DdsReport {
  const r = obj(raw);
  return {
    period: str(r.period),
    kind: pick(r.kind, ["month", "quarter", "year"] as const, "month"),
    from: str(r.from),
    to: str(r.to),
    today: str(r.today),
    currencies: list(r.currencies).map(normalizeDdsCurrency),
    accounts: list(r.accounts).map(normalizeDdsAccount),
    previous: normalizePrevious(r.previous),
  };
}

function normalizeIncomeRow(raw: unknown): IncomeRow {
  const o = obj(raw);
  const months = list(o.months).map(money);
  if (months.length !== 12) throw bad();
  return { client_id: strOrNull(o.client_id), client_name: strOrNull(o.client_name), months, total_minor: money(o.total_minor), count: count(o.count), last_on: strOrNull(o.last_on) };
}

export function normalizeIncome(raw: unknown): IncomeReport {
  const r = obj(raw);
  return {
    year: count(r.year),
    today: str(r.today),
    currencies: list(r.currencies).map((c) => {
      const o = obj(c);
      const months = list(o.months).map(money);
      if (months.length !== 12) throw bad();
      return {
        currency: str(o.currency),
        rows: list(o.rows).map(normalizeIncomeRow),
        unlabeled: o.unlabeled ? normalizeIncomeRow(o.unlabeled) : null,
        months,
        total_minor: money(o.total_minor),
        unlabeled_minor: money(o.unlabeled_minor),
      };
    }),
    accounts: list(r.accounts).map((a) => {
      const o = obj(a);
      return { id: id(o.id), name: str(o.name), currency: str(o.currency), coverage: normalizeCoverage(o.coverage), last_statement: strOrNull(o.last_statement), sources: sourceList(o.sources) };
    }),
  };
}

export function normalizeLedgerTx(raw: unknown): LedgerTx {
  const o = obj(raw);
  return {
    id: id(o.id),
    account_id: str(o.account_id),
    account_name: str(o.account_name),
    account_currency: strOrNull(o.account_currency),
    import_id: strOrNull(o.import_id),
    occurred_on: str(o.occurred_on),
    direction: o.direction === "out" ? "out" : o.direction === "in" ? "in" : (() => { throw bad(); })(),
    amount_minor: money(o.amount_minor),
    currency: str(o.currency),
    counterparty_name: str(o.counterparty_name),
    counterparty_inn: str(o.counterparty_inn),
    purpose: str(o.purpose),
    bank_ref: str(o.bank_ref),
    category_id: strOrNull(o.category_id),
    category_name: strOrNull(o.category_name),
    client_id: strOrNull(o.client_id),
    client_name: strOrNull(o.client_name),
    status: pick(o.status, STATUSES, "new"),
    needs_check: o.needs_check === true,
    note: str(o.note),
    is_manual: o.is_manual === true,
    payment_id: strOrNull(o.payment_id),
  };
}

export function normalizeLedgerPage(raw: unknown): LedgerPage {
  const r = obj(raw);
  return {
    total: count(r.total),
    unlabeled: count(r.unlabeled),
    sums: list(r.sums).map((s) => {
      const o = obj(s);
      return { currency: str(o.currency), direction: o.direction === "out" ? "out" : "in", amount_minor: money(o.amount_minor), count: count(o.count) };
    }),
    items: list(r.items).map(normalizeLedgerTx),
  };
}

const IMPORT_STATUSES = ["parsed", "confirmed", "rejected"] as const;

export function normalizeFinImport(raw: unknown): FinImport {
  const o = obj(raw);
  return {
    id: id(o.id),
    account_id: str(o.account_id),
    filename: str(o.filename),
    status: pick(o.status, IMPORT_STATUSES, "parsed"),
    uploaded_at: str(o.uploaded_at),
    period_from: strOrNull(o.period_from),
    period_to: strOrNull(o.period_to),
    rows_total: count(o.rows_total),
    rows_new: count(o.rows_new),
    rows_duplicate: count(o.rows_duplicate),
    rows_error: count(o.rows_error),
    source: o.source === "api" ? "api" : "file",
  };
}

export function normalizeFinImportPreview(raw: unknown): FinImportPreview {
  const o = obj(raw);
  return {
    ...normalizeFinImport(o),
    income_minor: money(o.income_minor),
    expense_minor: money(o.expense_minor),
    errors: Array.isArray(o.errors) ? o.errors.map((e) => ({ line: count(obj(e).line), code: str(obj(e).code) })) : [],
  };
}

/** Строка запроса для фильтров операций: пустые поля не передаются. */
export function ledgerQuery(filters: Record<string, string | undefined>, extra: Record<string, string | number> = {}): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(filters)) if (v) q.set(k, v);
  for (const [k, v] of Object.entries(extra)) q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : "";
}
