import { describe, expect, it } from "vitest";
import type { SetupStep } from "./setup";
import { alignPoints, changeText, launchMode, launchProgress, monthFill, periodReason, rangeText, signed, siteHost, valueText } from "./home";

const step = (id: SetupStep["id"], state: SetupStep["state"], optional = false): SetupStep => ({ id, title: id, state, optional, note: "" });

describe("home.ts", () => {
  it("число: null и не число = «нет данных», ноль это ноль", () => {
    expect(valueText(null)).toBe("нет данных");
    expect(valueText(undefined)).toBe("нет данных");
    expect(valueText(Number.NaN)).toBe("нет данных");
    expect(valueText(0)).toBe("0");
    expect(valueText(17245)).toBe((17245).toLocaleString("ru-RU"));
  });

  it("изменение со знаком: проценты, иначе разница, иначе причина словами", () => {
    expect(signed(5.25)).toBe("+5,3");
    expect(signed(-3)).toBe("−3");
    expect(signed(0)).toBe("0");
    expect(changeText({ period: "28", changes: { clicks: { pct: -4.2, delta: -3 } }, compare_reason: null }, "clicks")).toBe("−4,2% к прошлым 28 дням");
    expect(changeText({ period: "90", changes: { clicks: { pct: null, delta: 7 } }, compare_reason: null }, "clicks")).toBe("+7 к прошлым 90 дням");
    expect(changeText({ period: "28", changes: null, compare_reason: "no_previous_period" }, "clicks")).toBe("сравнения нет: за прошлый такой же период данных нет");
    expect(changeText({ period: "start", changes: null, compare_reason: "no_baseline" }, "clicks")).toBe("сравнения нет: точка до начала работы не снята");
    expect(changeText({ period: "start", changes: { clicks: { pct: 20, delta: 5 } }, compare_reason: null }, "clicks")).toBe("+20% к месяцу до начала работы");
  });

  it("причины без чисел и ссылка в «Подключения»", () => {
    expect(periodReason({ status: "no_data", reason: "google_not_connected", source: "google_search" })).toEqual({ text: "Google не подключен", link: "/connect?step=google" });
    expect(periodReason({ status: "error", reason: "internal", source: "goals" })).toEqual({ text: "Источник не ответил", link: null });
    expect(periodReason({ status: "not_connected", reason: null, source: "search" })).toEqual({ text: "Яндекс не подключен", link: "/connect" });
    expect(periodReason({ status: "action_required", reason: "refresh_rejected", source: "search" }).link).toBe("/connect");
    expect(periodReason({ status: "no_data", reason: "something_new", source: "search" }).text).toBe("Нет данных");
  });

  it("ряды на одну ось дат: недостающий день = null", () => {
    const [a, b] = alignPoints([
      [{ x: "2026-12-02", y: 2 }, { x: "2026-12-01", y: 1 }],
      [{ x: "2026-12-03", y: 3 }],
    ]);
    expect(a.map((p) => p.y)).toEqual([1, 2, null]);
    expect(b.map((p) => p.x)).toEqual(["2026-12-01", "2026-12-02", "2026-12-03"]);
    expect(b.map((p) => p.y)).toEqual([null, null, 3]);
  });

  it("запуск: карточку держат только обязательные шаги; пока идут ответы, решения нет", () => {
    const done = [step("login", "done"), step("site", "done"), step("metrika", "todo", true), step("access", "skipped"), step("brief", "done")];
    expect(launchMode(done, false)).toBe("line");
    expect(launchMode(done, true)).toBe("loading");
    expect(launchMode([...done.slice(0, 4), step("brief", "todo")], true)).toBe("card");
    expect(launchMode([...done.slice(0, 4), step("brief", "unknown")], false)).toBe("card");
    expect(launchProgress([...done, step("ga4", "not_offered", true)])).toEqual({ done: 3, total: 5 });
  });

  it("пакет: доля месяца; будущий месяц без счетчика, не ноль", () => {
    expect(monthFill({ due: 4, published: 3 })).toBe(0.75);
    expect(monthFill({ due: null, published: null })).toBeNull();
    expect(monthFill({ due: 4, published: 9 })).toBe(1);
  });

  it("мелочи: адрес сайта и даты окна", () => {
    expect(siteHost("https://ventprom.example/")).toBe("ventprom.example");
    expect(siteHost("ventprom.example")).toBe("ventprom.example");
    expect(rangeText("2026-11-18", "2026-12-15")).toBe("18.11 – 15.12");
    expect(rangeText("2025-12-20", "2026-01-16")).toBe("20.12.2025 – 16.01.2026");
  });
});
