import { describe, expect, it } from "vitest";
import { ApiRequestError, type ClientPayment, type FinCommerce, type PaymentState } from "../api/types";
import { nextPeriodFrom, commerceSummaryText, financeText, fmtDay, fmtMoney, overlapping, parseRubles, paymentErrorText, plusMonthsMinusDay, stateText, STATUS_LABEL, STATUSES } from "./paymentsModel";

const st = (over: Partial<PaymentState>): PaymentState => ({ state: "no_data", period_from: null, period_to: null, days_left: null, days_overdue: null, next_from: null, next_to: null, last: null, ...over });

describe("оплаты: разбор и форматы", () => {
  it("рубли в копейки без округления", () => {
    expect(parseRubles("15000")).toBe(1500000);
    expect(parseRubles("1 500,5")).toBe(150050);
    expect(parseRubles("1500.05")).toBe(150005);
    expect(parseRubles("0,01")).toBe(1);
    for (const bad of ["", "0", "0,00", "-5", "10,555", "1e3", "abc", "12,", "99999999999"]) expect(parseRubles(bad)).toBeNull();
  });

  it("копейки в рубли, другая валюта кодом", () => {
    expect(fmtMoney(1500050, "RUB")).toBe("15 000,50 ₽");
    expect(fmtMoney(1, "RUB")).toBe("0,01 ₽");
    expect(fmtMoney(1200, "USD")).toBe("12,00 USD");
  });

  it("даты без часовых поясов", () => {
    expect(fmtDay("2026-12-01")).toBe("01.12.2026");
    expect(fmtDay(null)).toBe("нет данных");
    expect(plusMonthsMinusDay("2026-12-01", 3)).toBe("2027-02-28");
    expect(plusMonthsMinusDay("2027-01-31", 1)).toBe("2027-02-27");
    expect(plusMonthsMinusDay("2026-12-15", 12)).toBe("2027-12-14");
  });

  it("состояние: нет данных не ноль и не «просрочен»", () => {
    expect(stateText(st({})).label).toBe("Нет данных");
    expect(stateText(st({ state: "paid", period_to: "2027-02-28" })).label).toBe("Оплачен до 28.02.2027");
    expect(stateText(st({ state: "expiring", days_left: 3 })).label).toBe("Истекает через 3 дн.");
    expect(stateText(st({ state: "expired", period_to: "2026-11-30" })).label).toBe("Просрочен с 01.12.2026");
    expect(stateText(st({ state: "expired", period_to: "2026-11-30", next_from: "2027-02-01" })).label).toBe("Просрочен с 01.12.2026, оплачен снова с 01.02.2027");
  });

  it("пересечение только с действующими оплатами", () => {
    const p = (from: string, to: string, voided: string | null = null) => ({ period_from: from, period_to: to, voided_at: voided }) as ClientPayment;
    const list = [p("2026-12-01", "2026-12-31"), p("2027-01-01", "2027-01-31", "2026-12-05T00:00:00Z")];
    expect(overlapping(list, "2026-12-31", "2027-01-15")).toHaveLength(1);
    expect(overlapping(list, "2027-01-01", "2027-01-15")).toHaveLength(0);
  });
});

describe("заглушка удаленного клиента (Issue #627)", () => {
  it("deleted подписан, но не предлагается в выборе статуса", () => {
    expect(STATUS_LABEL.deleted).toBe("Данные удалены");
    expect(STATUSES).not.toContain("deleted");
    expect(paymentErrorText(new ApiRequestError("client_deleted", 409))).toContain("удалены");
  });
});

describe("финансовый статус (решение 945)", () => {
  const c = (over: object) => ({ finance_status: "paid", price_minor: null, paid_until: "2027-02-28", days_paid_left: 79, next_payment_on: null, last_paid_on: "2026-12-01", ...over }) as Parameters<typeof financeText>[0];
  it("подписи без выдумок", () => {
    expect(financeText(null).label).toBe("Нет данных");
    expect(financeText(c({ finance_status: "no_tariff" })).label).toBe("Тариф не назначен");
    expect(financeText(c({})).label).toBe("Оплачено до 28.02.2027");
    expect(financeText(c({ finance_status: "free" })).label).toBe("Бесплатно");
    expect(financeText(c({ finance_status: "ended" })).label).toBe("Договор завершен");
    expect(financeText(c({ finance_status: "ended", paid_beyond_term_until: "2027-02-28" })).beyond).toBe("Оплачено сверх срока договора до 28.02.2027");
    expect(financeText(c({})).beyond).toBeUndefined();
    expect(financeText(c({ finance_status: "overdue", next_payment_on: "2026-12-01" })).next).toBe("Следующий платеж: 01.12.2026");
  });
  it("показатели: средний без данных не ноль", () => {
    expect(commerceSummaryText(null)).toBeNull();
    const t = commerceSummaryText({ paying: 0, mrr_minor: 0, avg_minor: null, expected_30d_minor: 0, price_missing: 0, internal: 0 });
    expect(t).toMatch(/средняя цена сайта: нет данных/);
    expect(t).toMatch(/Сайтов с действующим договором: 0/);
    expect(t).not.toMatch(/Платящих клиентов/);
    expect(t).not.toMatch(/цена не задана/);
  });
});

describe("тариф ждет первой статьи", () => {
  const waiting = { finance_status: "paid", paid_until: null, next_payment_on: null, paid_beyond_term_until: null, awaits_first_article: true } as FinCommerce;
  const paid = st({ state: "paid", period_from: "2026-12-23", period_to: "2027-03-22", days_left: 89 });
  it("вместо условных дат пишет, что срок начнется с первой статьи", () => {
    expect(financeText(waiting).label).toBe("Оплачен, срок начнется с первой статьи");
    expect(stateText(paid, waiting).label).toBe("Оплачен, срок начнется с первой статьи");
  });
  it("вторую оплату ставит после первой, а истекшую и аннулированную не считает", () => {
    const p = (period_to: string, voided_at: string | null = null) => ({ period_to, voided_at }) as ClientPayment;
    const from = (payments: ClientPayment[], commerce: FinCommerce | null = waiting) => nextPeriodFrom({ today: "2026-12-23", commerce, payments });
    expect(from([p("2027-02-28"), p("2027-01-10")])).toBe("2027-03-01");
    expect(from([p("2026-12-23")])).toBe("2026-12-24");
    expect(from([p("2026-12-22"), p("2027-01-10", "2026-12-12T00:00:00Z")])).toBe("2026-12-23");
    expect(from([])).toBe("2026-12-23");
    expect(from([p("2027-02-28")], { ...waiting, awaits_first_article: false, next_payment_on: "2027-01-05" })).toBe("2027-01-05");
    expect(from([p("2027-02-28")], null)).toBe("2026-12-23");
  });
  it("без оплаты и после начала срока показывает прежнее", () => {
    expect(financeText({ ...waiting, finance_status: "awaiting_payment" }).label).toBe("Ожидается оплата");
    expect(stateText(paid, { ...waiting, awaits_first_article: false }).label).toBe("Оплачен до 22.03.2027");
  });
});
