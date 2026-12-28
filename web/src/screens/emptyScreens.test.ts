import { describe, expect, it } from "vitest";
import { indexingNotes, pastDaysNote } from "./analyticsModel";
import type { MetricSeries } from "../api/types";
import { botsEmptyText, BOTS_STATE_TEXT } from "./aiVisibilityModel";
import { briefEmpty, planEmptyText } from "./strategyModel";

// Пустые экраны Лиды 18.12: «нет данных» оставляем, но с причиной и следующим шагом (не сбой).
const d = (iso: string) => iso.split("-").reverse().join(".");

describe("индексация: пояснения без сбоя", () => {
  const line = (ys: Array<[string, number | null]>) => ({ key: "pages", label: "x", color: "#000", points: ys.map(([x, y]) => ({ x, y })) });
  it("статей Echo AI нет: строки про статьи без чисел объяснены", () => {
    const n = indexingNotes({ items: [{ key: "articles_published", label: "", value: 0, text: null, unit: "шт." }] }, [], d);
    expect(n.card).toContain("Статей Echo AI на сайте пока нет");
    expect(n.chart).toBeNull();
  });
  it("статьи есть или числа нет: без пояснения (нет данных не равно нулю)", () => {
    expect(indexingNotes({ items: [{ key: "articles_published", label: "", value: 3, text: null, unit: "шт." }] }, [], d).card).toBeNull();
    expect(indexingNotes({ items: [{ key: "articles_published", label: "", value: null, text: null, unit: "шт." }] }, [], d).card).toBeNull();
    expect(indexingNotes(undefined, [], d).card).toBeNull();
  });
  it("одна точка на графике: с какого дня копится", () => {
    const n = indexingNotes(undefined, [line([["2026-12-17", null], ["2026-12-18", 385]]), line([["2026-12-18", null]])], d);
    expect(n.chart).toContain("первая запись 18.12.2026");
  });
  it("дни из истории Вебмастера: сказано, почему в них нет статей", () => {
    const series = (origin: "observed" | "backfilled" | null, values: Record<string, number | null> | null) =>
      ({ status: "ok", points: [{ day: "2026-12-17", origin, values, period: null, fetched_at: null }] }) as unknown as MetricSeries;
    expect(pastDaysNote(series("backfilled", { pages_in_search: 0 }))).toContain("из истории Яндекс Вебмастера");
    expect(pastDaysNote(series("observed", { pages_in_search: 5 }))).toBeNull();
    expect(pastDaysNote(series("backfilled", null))).toBeNull();
    expect(pastDaysNote({ ...series("backfilled", { pages_in_search: 5 }), status: "error" } as MetricSeries)).toBeNull();
    expect(pastDaysNote(null)).toBeNull();
  });
  it("две точки и больше: пояснения нет", () => {
    expect(indexingNotes(undefined, [line([["2026-12-17", 380], ["2026-12-18", 385]])], d).chart).toBeNull();
    // одна точка в каждом ряду, но в разные дни: дней два
    expect(indexingNotes(undefined, [line([["2026-12-17", 380]]), line([["2026-12-18", 1]])], d).chart).toBeNull();
  });
});

describe("роботы: статьи в разделе сайта клиента", () => {
  it("раздел сайта: причина вместо «поддомен еще не запущен»", () => {
    for (const st of ["no_blog", "blog_not_live"] as const) {
      const t = botsEmptyText(st, "path", "https://lida-ai.ru/blog/");
      expect(t).toContain("Статьи выходят в разделе вашего сайта (https://lida-ai.ru/blog/)");
      expect(t).not.toContain("еще не запущен");
    }
    expect(botsEmptyText("blog_not_live", "path", null)).toContain("разделе вашего сайта:");
  });
  it("поддомен или ответа нет: прежние тексты", () => {
    expect(botsEmptyText("blog_not_live", "subdomain", null)).toBe(BOTS_STATE_TEXT.blog_not_live);
    expect(botsEmptyText("no_blog", null, null)).toBe(BOTS_STATE_TEXT.no_blog);
    expect(botsEmptyText("no_collector", "path", null)).toBe(BOTS_STATE_TEXT.no_collector);
  });
});

describe("план месяца: анкета и набор тем", () => {
  it("анкета пуста только если пусты все поля", () => {
    expect(briefEmpty({ goal: { value: null }, regions: { value: "" } })).toBe(true);
    expect(briefEmpty({ goal: { value: null }, regions: { value: "Москва" } })).toBe(false);
    expect(briefEmpty({})).toBe(false);
  });
  it("набор тем не загружен: кто готовит и что нужно от клиента", () => {
    expect(planEmptyText("набор тем еще не загружен", true)).toMatch(/Темы подбирает команда Echo AI.*Сначала нужна заполненная анкета\.$/);
    expect(planEmptyText("набор тем еще не загружен", false)).toMatch(/От вас ничего не нужно\.$/);
  });
  it("другие причины без приписки", () => {
    expect(planEmptyText("нет тарифа", true)).toBe("Плана нет: нет тарифа.");
    expect(planEmptyText(null, false)).toBe("Плана нет: нет данных.");
  });
});
