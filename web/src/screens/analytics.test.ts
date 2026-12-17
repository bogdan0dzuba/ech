import { describe, expect, it } from "vitest";
import type { MetricPeriods, MetricSeries, TrafficSources } from "../api/types";
import { blockedText, chartLines, chartSources, compareCaption, fmtChange, fmtValue, gapsText, hasNumbers, indexingLines, lineFor, periodNotes, tilesFor, trafficBlocked, trafficNotes, unionDays } from "./analytics";
import { reasonByCode } from "./siteHealth";

const series = (source: string, rows: (Record<string, number | null> | null)[], over: Partial<MetricSeries> = {}): MetricSeries => ({
  source, title: source, origin: "", status: "ok", reason: null, kind: "window", weeks: 13, from: null, to: null, metrics: [],
  points: rows.map((values, i) => ({ day: `2026-12-0${i + 1}`, values, period: null, fetched_at: null, origin: null })), ...over,
});
const nbsp = (s: string) => s.replace(/\s/g, " ");

describe("fmtValue", () => {
  it("null и неизвестное это «нет данных», ноль остается нулем", () => {
    expect(fmtValue(null)).toBe("нет данных");
    expect(fmtValue(undefined)).toBe("нет данных");
    expect(fmtValue(NaN)).toBe("нет данных");
    expect(fmtValue(0)).toBe("0");
  });
  it("числа по-русски", () => {
    expect(nbsp(fmtValue(17245))).toBe("17 245");
    expect(fmtValue(11.43, "dec")).toBe("11,4");
    expect(fmtValue(3.5, "pct")).toBe("3,50 %");
  });
});

describe("fmtChange", () => {
  it("процент со знаком и разница", () => {
    expect(nbsp(fmtChange({ delta: 345, pct: 12.3 }))).toBe("+12,3% (+345)");
    expect(nbsp(fmtChange({ delta: -20, pct: -4 }))).toBe("−4% (−20)");
  });
  it("процент только при базе не меньше MIN_BASE (решение 163, п. 3), как на Главной", () => {
    expect(nbsp(fmtChange({ delta: 3, pct: 300 }, "int", { key: "clicks", prev: 1, cur: 4 }))).toBe("было 1, стало 4; для процента мало данных");
    expect(nbsp(fmtChange({ delta: 19, pct: 100 }, "int", { key: "clicks", prev: 19, cur: 38 }))).toMatch(/^было 19,/);
    expect(nbsp(fmtChange({ delta: 20, pct: 100 }, "int", { key: "clicks", prev: 20, cur: 40 }))).toBe("+100% (+20)");
    expect(nbsp(fmtChange({ delta: 4, pct: 100 }, "int", { key: "leads", prev: 4, cur: 8 }))).toMatch(/^было 4,/);
    expect(nbsp(fmtChange({ delta: 5, pct: 100 }, "int", { key: "leads", prev: 5, cur: 10 }))).toBe("+100% (+5)");
    expect(nbsp(fmtChange({ delta: 10, pct: 50 }, "int", { key: "visits", prev: null, cur: 30 }))).toBe("+10 (без процента)");
  });
  it("нет сравнения: «нет данных», не 0", () => {
    expect(fmtChange(undefined)).toBe("нет данных");
    expect(fmtChange({ delta: null, pct: null })).toBe("нет данных");
    expect(fmtChange({ delta: null, pct: null }, "dec")).toBe("нет данных");
  });
  it("процента нет, разница есть", () => {
    expect(fmtChange({ delta: 3, pct: null })).toBe("+3 (без процента)");
  });
  it("позиция: только разница", () => {
    expect(fmtChange({ delta: -1.2, pct: null }, "dec")).toBe("−1,2");
  });
});

describe("подписи периода", () => {
  it("дни без данных", () => {
    expect(gapsText(null)).toBeNull();
    expect(gapsText({ from: "", to: "", days: 28, values: {} })).toBeNull();
    expect(gapsText({ from: "", to: "", days: 28, values: {}, days_missing: 2, days_empty: 1 })).toMatch(/2 дн\. не собраны.*1 дн\./);
  });
  it("с начала: без контрольного сравнения", () => {
    expect(compareCaption({ period: "start", no_control: true, previous: null })).toMatch(/без контрольного сравнения/);
    expect(compareCaption({ period: "28", no_control: null, previous: null })).toBe("к прошлому периоду той же длины");
  });
});

describe("причины", () => {
  it("новые коды переведены, незнакомый нет", () => {
    for (const c of ["not_collected_yet", "start_unknown", "too_early", "start_before_history", "incomplete_period", "no_previous_period", "no_baseline", "no_visits_yet", "no_visits_in_window", "subject_changed"]) {
      expect(reasonByCode(c)).toBeTruthy();
    }
    expect(reasonByCode("zzz")).toBeNull();
    expect(blockedText("no_data", "zzz", "search")).toBe("Данных пока нет.");
  });
  it("support_hidden и неподключенный Google словами", () => {
    expect(blockedText("no_data", "support_hidden", "google_search")).toMatch(/режиме поддержки/);
    expect(blockedText("no_data", "google_not_connected", "google_traffic")).toMatch(/Google не подключен/);
  });
  it("periodNotes: числа есть, сравнения нет", () => {
    const p = { source: "google_search", status: "ok", reason: null, period: "start", current: { from: "", to: "", days: 30, values: {} }, previous: null, changes: null, compare_reason: "no_baseline" } as unknown as MetricPeriods;
    const n = periodNotes(p);
    expect(n.blocked).toBeNull();
    expect(n.compare).toMatch(/[Ии]сходного среза/);
  });
  it("periodNotes: источник закрыт", () => {
    const p = { source: "search", status: "no_data", reason: "too_early", current: null, changes: null } as unknown as MetricPeriods;
    expect(periodNotes(p).blocked).toMatch(/меньше 28 дней/);
  });
  it("periodNotes: числа есть не за весь период (решение 805) и дни еще не собраны", () => {
    const p = { source: "goals", status: "no_data", reason: "history_short", data_from: "2026-10-16", current: { from: "2026-09-18", to: "2026-12-14", days: 90, values: {} }, changes: null } as unknown as MetricPeriods;
    const p90 = { ...p, period: "90" } as unknown as MetricPeriods;
    expect(periodNotes(p90).blocked).toMatch(/только с 16\.10\.2026.*Выберите период 28 дней/);
    // числа меньше 28 дней: совета «короче» нет, его нечем выполнить (приемка PR 805, Д3)
    const late = { ...p90, data_from: "2026-12-01" } as unknown as MetricPeriods;
    expect(periodNotes(late).blocked).toMatch(/только с 01\.12\.2026/);
    expect(periodNotes(late).blocked).not.toMatch(/28 дней/);
    const p28 = { ...p, period: "28", data_from: "2026-12-01", current: { from: "2026-11-17", to: "2026-12-14", days: 28, values: {} } } as unknown as MetricPeriods;
    expect(periodNotes(p28).blocked).toMatch(/Итог появится/);
    const q = { ...p, reason: "history_short", data_from: undefined } as unknown as MetricPeriods;
    expect(periodNotes(q).blocked).toMatch(/не за весь период/);
    expect(blockedText("no_data", "days_not_collected_yet", "search")).toMatch(/раз в сутки/);
    expect(blockedText("error", "forbidden", "search")).not.toMatch(/еще не собирались/);
  });
  it("trafficNotes и trafficBlocked", () => {
    const t = { status: "ok", reason: null, total: { key: "total" }, data_from: "2026-12-01", leads: "not_chosen", leads_text: null, previous_reason: "before_first_visit" } as unknown as TrafficSources;
    const notes = trafficNotes(t, (d) => d);
    expect(notes.join(" ")).toMatch(/Данные с 2026-12-01/);
    expect(notes.join(" ")).toMatch(/Цели-заявки не выбраны/);
    expect(notes.join(" ")).toMatch(/первого визита/);
    expect(trafficBlocked(t)).toBeNull();
    expect(trafficBlocked({ ...t, status: "no_data", reason: "no_visits_yet", total: null })).toMatch(/Визитов на сайте пока нет/);
  });
});

describe("ряды графика", () => {
  const ys = series("search", [{ clicks: 10 }, null, { clicks: 30 }]);
  const gs = series("google_search", [{ clicks: 5 }, { clicks: 6 }, { clicks: null }]);
  const gl = series("goals", [{ visits_no_robots: 40 }, { visits_no_robots: 41 }, { visits_no_robots: 42 }]);
  it("пропуск остается null, не ноль", () => {
    const l = lineFor(ys, "clicks", unionDays([ys]), "Я", "red", "y");
    expect(l.points.map((p) => p.y)).toEqual([10, null, 30]);
  });
  it("Яндекс и Google отдельными линиями на общей оси", () => {
    const lines = chartLines("clicks", "all", { search: ys, google: gs, goals: gl });
    expect(lines.map((l) => l.key)).toEqual(["yandex", "google"]);
    expect(lines[1].points.map((p) => p.y)).toEqual([5, 6, null]);
  });
  it("выбор системы", () => {
    expect(chartLines("impressions", "yandex", { search: ys, google: gs, goals: gl }).map((l) => l.key)).toEqual(["yandex"]);
    expect(chartLines("clicks", "google", { search: ys, google: gs, goals: gl }).map((l) => l.key)).toEqual(["google"]);
  });
  it("посещения: только Метрика, у Google пусто", () => {
    expect(chartLines("visits", "all", { search: ys, google: gs, goals: gl }).map((l) => l.key)).toEqual(["goals"]);
    expect(chartLines("visits", "google", { search: ys, google: gs, goals: gl })).toEqual([]);
    expect(chartSources("visits", "google")).toEqual([]);
    expect(chartSources("clicks", "all")).toEqual(["search", "google_search"]);
  });
  it("закрытый источник не рисуется нулями", () => {
    const closed = series("google_search", [null, null, null], { status: "no_data", reason: "google_not_connected" });
    const lines = chartLines("clicks", "all", { search: ys, google: closed, goals: null });
    expect(lines.find((l) => l.key === "google")!.points.every((p) => p.y === null)).toBe(true);
    expect(hasNumbers(lines.find((l) => l.key === "google")!)).toBe(false);
    expect(hasNumbers(lines[0])).toBe(true);
  });
  it("индексация", () => {
    const ix = series("indexing", [{ pages_in_search: 280, articles_in_search: 8 }], { kind: "snapshot" });
    expect(indexingLines(ix).map((l) => l.key)).toEqual(["pages", "articles"]);
    expect(indexingLines(null)).toEqual([]);
  });
  it("плитки по системе", () => {
    expect(tilesFor("all")).toHaveLength(4);
    expect(tilesFor("google").map((t) => t.source)).toEqual(["google_search", "google_traffic"]);
    expect(tilesFor("yandex").map((t) => t.source)).toEqual(["search", "goals"]);
  });
});
