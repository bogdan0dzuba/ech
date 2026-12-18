import { describe, expect, it } from "vitest";
import { createHttpApi, normalizeArticlesContribution, normalizeInsights, normalizeMetricPeriods, normalizeMetricSeries, normalizeTrafficSources } from "./client";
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

describe("normalizeArticlesContribution (решение 864)", () => {
  const block = (over: Record<string, unknown> = {}) => ({
    source: "Яндекс Метрика", status: "ok", reason: null, from: "2026-11-21", to: "2026-12-18", fetched_at: "2026-12-18T03:00:00Z", stale: false, articles: 4,
    values: { visits: 257, leads: 7 }, site: { visits: 1000, leads: 1000 }, share: { visits: 25.7, leads: 0.7 }, ...over,
  });
  it("доля как у сервера в процентах 0..100; за пределами и не число = нет данных", () => {
    const c = normalizeArticlesContribution({ period: "28", status: "ok", metrika: block({ share: { visits: 25.7, leads: 0.7, a: 100, b: 100.1, c: -1, d: "5" } }), google_search: null, top: [] }, "28");
    expect(c.metrika!.share).toEqual({ visits: 25.7, leads: 0.7, a: 100, b: null, c: null, d: null });
  });
  it("числа только у ok: у закрытого блока ни значений, ни основы, ни доли; причина сохраняется", () => {
    const c = normalizeArticlesContribution({ period: "28", status: "ok", google_search: block({ source: "Google Search Console", status: "no_data", reason: "no_permission" }), metrika: block({ status: "error", reason: "error" }), top: [] }, "28");
    // toEqual по полям: пустой объект в toMatchObject совпал бы с любыми числами
    for (const b of [c.google_search!, c.metrika!]) {
      expect(b.values).toEqual({});
      expect(b.site).toEqual({});
      expect(b.share).toEqual({});
    }
    expect(c.google_search).toMatchObject({ status: "no_data", reason: "no_permission" });
    expect(c.metrika).toMatchObject({ status: "error", reason: "error" });
    expect(normalizeArticlesContribution({ metrika: block({ status: "weird" }) }, "28").metrika!.status).toBe("no_data");
  });
  it("отрицательное число = нет данных; leads_reason и stale только знакомые значения", () => {
    const c = normalizeArticlesContribution({ metrika: block({ values: { visits: -3, leads: 2 }, leads_reason: "not_chosen", stale: "yes" }), google_search: block({ leads_reason: "zzz", stale: true }) }, "90");
    expect(c.metrika!.values).toEqual({ visits: null, leads: 2 });
    expect(c.metrika!.leads_reason).toBe("not_chosen");
    expect(c.metrika!.stale).toBeNull();
    expect(c.google_search!.leads_reason).toBeUndefined();
    expect(c.google_search!.stale).toBe(true);
    expect(c.period).toBe("90");
  });
  it("строка лучших статей без адреса отбрасывается", () => {
    const c = normalizeArticlesContribution({ status: "ok", top: [{ publication_id: "p1", url: "https://e.ru/a", title: "A", visits: 3 }, { publication_id: "p2", url: "", visits: 9 }, { url: "https://e.ru/b" }] }, "28");
    expect(c.top.map((t) => t.publication_id)).toEqual(["p1"]);
  });
});


describe("запросы аналитики (решение 879)", () => {
  const capture = () => {
    const urls: string[] = [];
    const api = createHttpApi("https://api.test", (async (u: string) => {
      urls.push(String(u));
      return new Response(JSON.stringify({ status: "no_data", rows: [], ai: [], notes: [] }), { status: 200, headers: { "Content-Type": "application/json" } });
    }) as unknown as typeof fetch);
    return { api, urls };
  };

  it("источники визитов: свой диапазон без days (вместе сервер отвечает 422 bad_range), система в source", async () => {
    const { api, urls } = capture();
    await api.getTrafficSources(28, { range: { from: "2026-11-01", to: "2026-11-14" }, source: "google" });
    await api.getTrafficSources(90, { source: "all" });
    const a = new URL(urls[0]).searchParams;
    expect(a.has("days")).toBe(false);
    expect([a.get("from"), a.get("to"), a.get("source")]).toEqual(["2026-11-01", "2026-11-14", "google"]);
    const b = new URL(urls[1]).searchParams;
    expect([b.get("days"), b.has("from"), b.has("source")]).toEqual(["90", false, false]);
  });
  it("«Что изменилось»: свои даты как period=custom с from и to (без них сервер отвечает 422 bad_range), 28 дней без дат", async () => {
    const { api, urls } = capture();
    await api.getInsights("custom", { from: "2026-11-01", to: "2026-11-14" }).catch(() => undefined);
    await api.getInsights("28").catch(() => undefined);
    const a = new URL(urls[0]);
    expect(a.pathname).toBe("/api/site/health/insights");
    expect([a.searchParams.get("period"), a.searchParams.get("from"), a.searchParams.get("to")]).toEqual(["custom", "2026-11-01", "2026-11-14"]);
    const b = new URL(urls[1]).searchParams;
    expect([b.get("period"), b.has("from"), b.has("to")]).toEqual(["28", false, false]);
  });
});

describe("normalizeInsights", () => {
  it("свои даты: period custom и range разбираются, битый range отбрасывается", () => {
    const base = { caption: "за выбранные даты", status: "ok", changes: [], actions: [], not_compared: [] };
    const ok = normalizeInsights({ ...base, period: "custom", range: { from: "2026-11-01", to: "2026-11-14" } }, "custom");
    expect(ok.period).toBe("custom");
    expect(ok.range).toEqual({ from: "2026-11-01", to: "2026-11-14" });
    const bad = normalizeInsights({ ...base, period: "custom", range: { from: "1 ноября", to: "2026-11-14" } }, "custom");
    expect(bad.range).toBeUndefined();
    expect(normalizeInsights({ ...base, period: "чужое" }, "90").period).toBe("90");
  });
});

describe("вклад статей за свои даты", () => {
  it("вклад статей: свои даты как period=custom с from и to; поля days_missing, data_from и range разбираются", async () => {
    const urls: string[] = [];
    const body = { period: "custom", status: "no_data", reason: "days_missing", range: { from: "2026-11-01", to: "2026-11-14" }, data_from: "2026-11-03", data_to: "2026-11-12",
      metrika: { source: "Яндекс Метрика", status: "no_data", reason: "days_missing", days_missing: 2, values: { visits: 5 } }, google_search: null, top: [] };
    const api = createHttpApi("https://api.test", (async (u: string) => {
      urls.push(String(u));
      return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    }) as unknown as typeof fetch);
    const c = await api.getArticlesContribution("custom", { from: "2026-11-01", to: "2026-11-14" });
    const q = new URL(urls[0]).searchParams;
    expect([q.get("period"), q.get("from"), q.get("to")]).toEqual(["custom", "2026-11-01", "2026-11-14"]);
    expect(c.range).toEqual({ from: "2026-11-01", to: "2026-11-14" });
    expect(c.data_from).toBe("2026-11-03");
    expect(c.data_to).toBe("2026-11-12");
    expect(c.metrika!.days_missing).toBe(2);
    expect(c.metrika!.values).toEqual({}); // числа только у ok: неполная сумма не попадает на экран
  });
});
