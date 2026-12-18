import { describe, expect, it } from "vitest";
import { normalizeMetricPeriods, normalizeMetricSeries, normalizeTrafficSources } from "./client";
import { demoPeriods, demoSeries, demoTrafficSources } from "./mockAnalytics";
import { GSC_SCOPE } from "../google";
import type { Connection, Site } from "./types";

const site = { url: "https://example.ru" } as Site;

describe("normalizeMetricPeriods", () => {
  it("число не число = null, не ноль; неизвестный статус без чисел", () => {
    const ok = normalizeMetricPeriods(
      { source: "search", status: "ok", period: "28", metrics: [{ key: "clicks", label: "Клики", unit: "шт." }], current: { from: "2026-11-01", to: "2026-11-28", days: 28, values: { clicks: "12", impressions: 300 } }, changes: { clicks: { delta: "x", pct: 5 } } },
      "28",
    );
    expect(ok.current?.values.clicks).toBeNull();
    expect(ok.current?.values.impressions).toBe(300);
    expect(ok.changes?.clicks).toEqual({ delta: null, pct: 5 });
    const odd = normalizeMetricPeriods({ source: "search", status: "strange", current: { from: "a", to: "b", days: 1, values: { clicks: 5 } } }, "90");
    expect(odd.status).toBe("no_data");
    expect(odd.current).toBeNull();
    expect(odd.period).toBe("90");
  });
  it("без source: ошибка ответа", () => {
    expect(() => normalizeMetricPeriods({}, "28")).toThrow();
  });
  it("дни графика (Issue #808): пропуск не ноль, мусор отброшен, неизвестный статус без дней; data_from доходит до экрана", () => {
    const p = normalizeMetricPeriods({
      source: "goals", status: "no_data", reason: "history_short", data_from: "2026-10-10", period: "90",
      days: [
        { day: "2026-10-11", state: "ok", values: { visits: 0 } },
        { day: "2026-10-10", state: "ok", values: { visits: "5" } },
        { day: "2026-10-09", state: "empty", values: { visits: 3 } },
        { day: "2026-10-11", state: "ok", values: { visits: 9 } },
        { day: "вчера", state: "ok", values: { visits: 1 } },
        { day: "2026-10-12", state: "strange", values: { visits: 1 } },
      ],
    }, "90");
    expect(p.data_from).toBe("2026-10-10");
    expect(p.days).toEqual([
      { day: "2026-10-09", state: "empty", values: null },
      { day: "2026-10-10", state: "missing", values: null },
      { day: "2026-10-11", state: "ok", values: { visits: 0 } },
      { day: "2026-10-12", state: "missing", values: null },
    ]);
    expect(normalizeMetricPeriods({ source: "goals", status: "strange", days: [{ day: "2026-10-11", state: "ok", values: { visits: 1 } }] }, "28").days).toEqual([]);
    expect(normalizeMetricPeriods({ source: "goals", status: "ok", data_from: "10.10.2026" }, "28").data_from).toBeUndefined();
  });
});

describe("normalizeMetricSeries", () => {
  it("точка без чисел = пропуск", () => {
    const s = normalizeMetricSeries({ source: "search", status: "ok", kind: "window", points: [{ day: "2026-12-01", values: { clicks: null } }, { day: "2026-12-02", values: { clicks: 7 } }, { nope: 1 }] });
    expect(s.points).toHaveLength(2);
    expect(s.points[0].values).toBeNull();
    expect(s.points[1].values?.clicks).toBe(7);
  });
  it("не ok: значения не показываются", () => {
    const s = normalizeMetricSeries({ source: "google_search", status: "no_data", reason: "support_hidden", points: [{ day: "2026-12-02", values: { clicks: 7 } }] });
    expect(s.points[0].values).toBeNull();
  });
});

describe("normalizeTrafficSources", () => {
  it("битая строка пропускается, заявки null остаются null", () => {
    const t = normalizeTrafficSources({ status: "ok", days: 28, rows: [{ key: "ads", label: "Реклама", visits: 10, leads: null }, { label: "без ключа" }], ai: [], total: { key: "total", label: "Все", visits: 10, leads: null } }, 28);
    expect(t.rows).toHaveLength(1);
    expect(t.rows[0].leads).toBeNull();
    expect(t.total?.visits).toBe(10);
  });
});

describe("демо-данные", () => {
  const google: Connection = { status: "connected", scopes: [GSC_SCOPE] } as unknown as Connection;
  it("новый клиент: нет данных, а не ноль", () => {
    const p = demoPeriods({ scenario: "fresh", site, connection: "connected", google: null }, "search", "28");
    expect(p.status).toBe("no_data");
    expect(p.current).toBeNull();
  });
  it("Google без подключения: причина google_not_connected", () => {
    expect(demoPeriods({ scenario: "connected", site, connection: "connected", google: null }, "google_search", "28").reason).toBe("google_not_connected");
    expect(demoPeriods({ scenario: "connected", site, connection: "connected", google }, "google_search", "28").status).toBe("ok");
  });
  it("«с начала»: без контрольного сравнения", () => {
    const p = demoPeriods({ scenario: "connected", site, connection: "connected", google: null }, "search", "start");
    expect(p.no_control).toBe(true);
    expect(p.current?.scale).toBe("month");
  });
  it("ряд с пропусками сбора и источники визитов", () => {
    const s = demoSeries({ scenario: "connected", site, connection: "connected", google: null }, "search", 13);
    expect(s.points).toHaveLength(91);
    expect(s.points.some((p) => p.values === null)).toBe(true);
    const t = demoTrafficSources({ scenario: "connected", site, connection: "connected", google: null }, 28);
    expect(t.rows.length).toBeGreaterThan(0);
  });
});
