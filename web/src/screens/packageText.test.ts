import { describe, expect, it } from "vitest";
import { normalizePackageView, normalizePlans } from "../api/client";
import type { PackageMonth, PackageView } from "../api/types";
import { AWAITS_ARTICLE, awaitsText, carryText, countText, planLabel, remainingText, shortText } from "./packageText";

const month = (over: Partial<PackageMonth> = {}): PackageMonth => ({
  n: 1, from: "2026-10-01", to: "2026-10-31", state: "past", paid: 3, carried_in: 0, due: 3,
  prepared: 3, approved: 3, published: 3, shortfall: 0, carried_out: 0, ...over,
});

describe("Пакет услуги: тексты", () => {
  it("свернутая строка: вышло и всего, без счета числа нет", () => {
    const totals = { paid: 9, opening_balance: 0, obligation: 9, published: 4, published_in_term: 4, remaining: 5 };
    const view = (t: unknown) => ({ totals: t }) as PackageView;
    expect(shortText(view(totals))).toBe("Вышло 4 из 9");
    expect(shortText(view({ ...totals, published: null }))).toBe("Назначен");
    expect(shortText(view(null))).toBe("Назначен");
  });

  it("срок ждет первой статьи: будущая договоренная дата названа, прошедшая нет", () => {
    expect(awaitsText("2026-12-11")).toBe(AWAITS_ARTICLE);
    expect(awaitsText("2126-01-15")).toBe("Срок начнется в день выхода первой статьи на сайте, не раньше 15.01.2126.");
  });

  it("нет данных это не ноль", () => {
    expect(countText(null)).toBe("нет данных");
    expect(countText(0)).toBe("0");
  });

  it("перенос называет обе стороны и молчит у будущего месяца", () => {
    expect(carryText(month())).toBe("");
    expect(carryText(month({ n: 2, carried_in: 2, carried_out: 1 }))).toBe("перенесено из прошлого месяца: 2; переходит на следующий месяц: 1");
    expect(carryText(month({ state: "future", carried_in: null, due: null, carried_out: null }))).toBe("");
    expect(carryText(month({ n: 1, carried_in: 4, carried_out: 0 }))).toBe("остаток прежнего тарифа: 4");
    expect(carryText(month({ n: 2, state: "current", carried_out: null, carried_in: 2 }))).toBe("перенесено из прошлого месяца: 2");
  });

  it("итог: без начала счета, в срок, после срока", () => {
    const base = normalizePackageView({});
    expect(remainingText(base)).toMatch(/еще не начался/);
    const running = normalizePackageView({ totals: { paid: 9, opening_balance: 0, obligation: 9, published: 6, published_in_term: 6, remaining: 3 } });
    expect(remainingText(running)).toBe("Вышло 6 из 9, осталось 3.");
    const after = normalizePackageView({
      totals: { paid: 9, opening_balance: 0, obligation: 9, published: 6, published_in_term: 6, remaining: 3 },
      after_term: { from: "2027-01-01", remaining_at_end: 3, published_after: 0, remaining: 3 },
    });
    expect(remainingText(after)).toMatch(/осталось выпустить 3 из 3.*без доплаты/);
    const full = normalizePackageView({
      totals: { paid: 9, opening_balance: 0, obligation: 9, published: 9, published_in_term: 9, remaining: 0 },
    });
    expect(remainingText(full)).toBe("Вышли все 9 статей пакета.");
  });

  it("подпись тарифа", () => {
    expect(planLabel("Старт", 30, 3)).toBe("Старт: 30 в месяц, 3 мес.");
  });
});

describe("Пакет услуги: разбор ответа", () => {
  it("не объект это ошибка ответа, а пустой объект дает пакет null без выдуманных чисел", () => {
    expect(() => normalizePackageView(null)).toThrow("bad_response");
    const v = normalizePackageView({});
    expect(v.package).toBeNull();
    expect(v.totals).toBeNull();
    expect(v.months).toEqual([]);
    expect(v.reasons).toEqual([]);
  });

  it("месяц без счетчиков остается null, неверные числа не становятся нулем счетчика", () => {
    const v = normalizePackageView({
      months: [{ n: 2, state: "future", paid: 3, carried_in: 0, due: 3, prepared: null, published: "7", shortfall: -1 }],
      reasons: ["waiting_site_merge", "придуманная"],
    });
    expect(v.months[0].published).toBeNull();
    expect(v.months[0].shortfall).toBeNull();
    expect(v.months[0].prepared).toBeNull();
    expect(v.reasons).toEqual(["waiting_site_merge"]);
  });

  it("тарифы: неверные записи отбрасываются", () => {
    expect(normalizePlans([{ id: "a", title: "T", articles_per_month: 3, term_months: 2, active: true }, 5, null])).toHaveLength(1);
    expect(normalizePlans("x")).toEqual([]);
  });
});
