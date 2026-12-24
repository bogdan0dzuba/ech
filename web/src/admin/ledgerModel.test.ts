import { describe, expect, it } from "vitest";
import { normalizeDds, normalizeFinImport, normalizeLedgerTx, normalizeOverview } from "../api/ledger";
import { ApiRequestError, type FinCategory } from "../api/types";
import { assignable, balanceText, coverageText, cumulative, currentKey, filtersFrom, ledgerLink, parseSignedRubles, periodTitle, share, shiftPeriod } from "./ledgerModel";

const cat = (id: string, direction: FinCategory["direction"], is_active = true): FinCategory => ({ id, name: id, direction, dds_section: "operating", sort: 0, is_active, used: 0 });

describe("финансы: логика экранов", () => {
  it("периоды: соседние, через год, заголовки", () => {
    expect(shiftPeriod("2026-01", -1)).toBe("2025-12");
    expect(shiftPeriod("2026-12", 1)).toBe("2027-01");
    expect(shiftPeriod("2026-Q1", -1)).toBe("2025-Q4");
    expect(shiftPeriod("2026", 1)).toBe("2027");
    expect(currentKey("quarter", "2026-12-14")).toBe("2026-Q4");
    expect(currentKey("month", "2026-02-01")).toBe("2026-02");
    expect(periodTitle("2026-12")).toBe("декабрь 2026");
    expect(periodTitle("2026-Q4")).toBe("4 квартал 2026");
  });

  it("нет данных не превращается в ноль", () => {
    expect(balanceText({ amount_minor: null, reason: "no_statement" }, "RUB")).toBe("нет данных: не хватает выписок");
    expect(balanceText({ amount_minor: 0, reason: null }, "RUB")).toMatch(/^0,00\s₽$/);
    expect(balanceText({ amount_minor: -150, reason: null }, "USD")).toMatch(/^-1,50\sUSD$/);
    expect(share(0, 0)).toBeNull();
    expect(share(1, 3)).toBe("33,3 %");
    expect(cumulative([1, 0, 2])).toEqual([1, 1, 3]);
  });

  it("сведения банка не теряются при разборе ответа", () => {
    const bank = { last4: "1111", read_at: "2026-12-14T09:00:00Z", error: "refused", balance_minor: 5 };
    const raw = { accounts: [{ id: "a", bank }, { id: "b", bank: null }], today: "2026-12-14", balances: [], month: { period: "2026-12", currencies: [] }, bank: { read_at: null, error: "tls" } };
    const ov = normalizeOverview(raw);
    expect(ov.accounts.map((a) => a.bank)).toEqual([bank, null]);
    expect(ov.bank).toEqual({ read_at: null, error: "tls" });
    expect(normalizeOverview({ ...raw, bank: null }).bank).toBeNull();
    expect(normalizeFinImport({ id: "i", source: "api" }).source).toBe("api");
    expect(normalizeFinImport({ id: "i" }).source).toBe("file");
  });

  it("покрытие выписками: подписи", () => {
    expect(coverageText({ state: "none", until: "2026-12-14", gaps: [["2026-12-01", "2026-12-14"]], error_ranges: [] }).tone).toBe("crit");
    const p = coverageText({ state: "partial", until: "2026-12-14", gaps: [["2026-12-14", "2026-12-14"]], error_ranges: [["2026-12-01", "2026-12-05"]] });
    expect(p.label).toContain("нет выписки: 14.12.2026");
    expect(p.label).toContain("непринятые строки: 01.12.2026 – 05.12.2026");
  });

  it("разметка: статьи по направлению, перевод подходит всем, выключенные не предлагаются", () => {
    const all = [cat("in", "in"), cat("out", "out"), cat("tr", "transfer"), cat("off", "in", false)];
    expect(assignable(all, new Set(["in"])).map((c) => c.id)).toEqual(["in", "tr"]);
    expect(assignable(all, new Set(["in", "out"])).map((c) => c.id)).toEqual(["tr"]);
  });

  it("фильтры адреса и ссылки на источник цифры", () => {
    expect(filtersFrom(new URLSearchParams("category_id=none&x=1&q=a"))).toEqual({ category_id: "none", q: "a" });
    expect(ledgerLink({ date_from: "2026-12-01", category_id: "c1" })).toBe("/admin/finance/transactions?date_from=2026-12-01&category_id=c1");
    expect(ledgerLink({})).toBe("/admin/finance/transactions");
  });

  it("начальный остаток: со знаком, без округления", () => {
    expect(parseSignedRubles("-1 500,5")).toBe(-150050);
    expect(parseSignedRubles("0")).toBe(0);
    expect(parseSignedRubles("1,555")).toBeNull();
    expect(parseSignedRubles("1e3")).toBeNull();
  });

  it("ответ сервера: дробные деньги это сбой, null остается null", () => {
    const tx = { id: "t", direction: "in", amount_minor: 10.5, currency: "RUB" };
    expect(() => normalizeLedgerTx(tx)).toThrow(ApiRequestError);
    expect(() => normalizeLedgerTx({ ...tx, amount_minor: 10, direction: "sideways" })).toThrow(ApiRequestError);
    const ov = normalizeOverview({ accounts: [], today: "2026-12-14", balances: [{ id: "a", closing: { amount_minor: null, reason: "no_opening" }, coverage: { state: "weird" } }], month: { period: "2026-12", currencies: [] } });
    expect(ov.balances[0].closing.amount_minor).toBeNull();
    expect(ov.balances[0].coverage.state).toBe("none"); // неизвестное покрытие не выдается за полное
    const dds = normalizeDds({ period: "2026-12", kind: "month", from: "2026-12-01", to: "2026-12-31", today: "2026-12-14", currencies: [], accounts: [], previous: null });
    expect(dds.previous).toBeNull();
  });
});
