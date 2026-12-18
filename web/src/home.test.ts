import { describe, expect, it } from "vitest";
import type { SetupStep } from "./setup";
import type { AiResults, AiRunRow, MetricWindow } from "./api/types";

const win = (values: Record<string, number | null>): MetricWindow => ({ from: "2026-11-01", to: "2026-11-28", days: 28, values });
import { aiSummary, alignPoints, planSummary, changeText, launchMode, launchProgress, monthFill, periodReason, rangeText, reasonInline, signed, siteHost, valueText } from "./home";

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
    expect(changeText({ period: "28", changes: { clicks: { pct: -4.2, delta: -3 } }, compare_reason: null, previous: win({ clicks: 71 }) }, "clicks")).toBe("−4,2% к прошлым 28 дням");
    expect(changeText({ period: "90", changes: { clicks: { pct: null, delta: 7 } }, compare_reason: null }, "clicks")).toBe("+7 к прошлым 90 дням");
    expect(changeText({ period: "28", changes: null, compare_reason: "no_previous_period" }, "clicks")).toBe("сравнения нет: за прошлый такой же период данных нет");
    expect(changeText({ period: "start", changes: null, compare_reason: "no_baseline" }, "clicks")).toBe("сравнения нет: точка до начала работы не снята");
    expect(changeText({ period: "start", changes: null, compare_reason: "no_baseline", source: "google_search" }, "clicks")).toBe("сравнения нет: для Google исходного среза нет, в него входят только Яндекс и Метрика");
    expect(changeText({ period: "start", changes: { clicks: { pct: 20, delta: 5 } }, compare_reason: null, previous: win({ clicks: 25 }) }, "clicks")).toBe("+20% к исходному срезу до начала работы");
  });

  it("процент только при базе не меньше MIN_BASE (решение 163, п. 3), граница порога", () => {
    const at = (prev: number | null, cur: number, key = "clicks") =>
      changeText({ period: "28", changes: { [key]: { pct: prev ? ((cur - prev) / prev) * 100 : null, delta: prev === null ? null : cur - prev } }, compare_reason: null, previous: win({ [key]: prev }), current: win({ [key]: cur }) }, key);
    expect(at(1, 4)).toBe("было 1 за прошлые 28 дней, стало 4; для процента мало данных");
    expect(at(19, 38)).toBe("было 19 за прошлые 28 дней, стало 38; для процента мало данных");
    expect(at(20, 40)).toBe("+100% к прошлым 28 дням");
    expect(at(99, 120, "impressions")).toMatch(/^было 99 /);
    expect(at(100, 120, "impressions")).toBe("+20% к прошлым 28 дням");
    expect(at(4, 8, "leads")).toMatch(/^было 4 /);
    expect(at(5, 10, "leads")).toBe("+100% к прошлым 28 дням");
    expect(at(19, 38, "visits_no_robots")).toMatch(/^было 19 /);
    // базы нет (прошлое значение неизвестно): процента нет, только разница, если она есть
    expect(changeText({ period: "28", changes: { clicks: { pct: 50, delta: 10 } }, compare_reason: null, previous: null }, "clicks")).toBe("+10 к прошлым 28 дням");
  });

  it("причины без чисел и ссылка в «Подключения»", () => {
    expect(periodReason({ status: "no_data", reason: "google_not_connected", source: "google_search" })).toEqual({ text: "Google не подключен", link: "/connect?step=google" });
    expect(periodReason({ status: "error", reason: "internal", source: "goals" })).toEqual({ text: "Источник не ответил", link: null });
    expect(periodReason({ status: "error", reason: "forbidden", source: "search" })).toEqual({ text: "Нет доступа к данным", link: "/connect" });
    expect(periodReason({ status: "not_connected", reason: null, source: "search" })).toEqual({ text: "Яндекс не подключен", link: "/connect" });
    expect(periodReason({ status: "not_connected", reason: null, source: "google_search" })).toEqual({ text: "Google не подключен", link: "/connect?step=google" });
    expect(periodReason({ status: "action_required", reason: "refresh_rejected", source: "search" }).link).toBe("/connect");
    expect(periodReason({ status: "no_data", reason: "something_new", source: "search" }).text).toBe("Нет данных");
  });

  it("причина внутри фразы: строчная буква, кроме названий систем (#760)", () => {
    expect(reasonInline("Google не подключен")).toBe("Google не подключен");
    expect(reasonInline("Доступ к Search Console не выдан")).toBe("доступ к Search Console не выдан");
    expect(reasonInline("Яндекс не подключен")).toBe("Яндекс не подключен");
    expect(reasonInline("Вебмастер не ответил")).toBe("Вебмастер не ответил");
    expect(reasonInline("Метрика: счетчик не выбран")).toBe("Метрика: счетчик не выбран");
    expect(reasonInline("Числа появятся после первого сбора")).toBe("числа появятся после первого сбора");
    expect(reasonInline("Не выбран сайт в Вебмастере")).toBe("не выбран сайт в Вебмастере");
    expect(reasonInline("")).toBe("");
    expect(reasonInline("Выдайте доступ на странице «Подключения».")).toBe("выдайте доступ на странице «Подключения»");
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

describe("aiSummary", () => {
  const run = (measured_on: string, conclusion = true): AiRunRow => ({
    planned_for: measured_on, measured_on, status: "done", panel_version: 1, conclusion, mention_share: conclusion ? 0.5 : null, link_share: null,
    note: conclusion ? null : "small_sample", general_total: 2, general_answered: 2, branded: { total: 0, answered: 0, linked: 0 }, series_break: false,
  });
  const ans = (system: string, kind: "search" | "model", mentioned: boolean | null) => ({ system, kind, status: "ok" as const, mentioned, linked: null });
  const base: AiResults = {
    panel_version: 1,
    next_planned: null,
    systems: [
      { system: "alice", kind: "search", model: null, model_version: null, region_applied: null, history: [run("2026-12-10")] },
      { system: "chatgpt", kind: "search", model: null, model_version: null, region_applied: null, history: [run("2026-12-14")] },
      { system: "chatgpt", kind: "model", model: null, model_version: null, region_applied: null, history: [run("2026-12-15")] },
    ],
    questions: [
      { key: "q1", kind: "general", text: "?", answers: [ans("alice", "search", true), ans("chatgpt", "search", false), ans("chatgpt", "model", true)] },
      { key: "q2", kind: "general", text: "?", answers: [ans("alice", "search", false), ans("chatgpt", "search", null), ans("chatgpt", "model", true)] },
      { key: "q3", kind: "branded", text: "?", answers: [ans("alice", "search", true)] },
    ],
  };

  it("считает по каждой системе отдельно, со своей датой, без знаний модели", () => {
    const s = aiSummary(base);
    expect(s).toEqual({
      kind: "ok",
      rows: [
        { system: "alice", title: "Алиса AI", mentioned: 1, total: 2, date: "2026-12-10" },
        { system: "chatgpt", title: "ChatGPT", mentioned: 0, total: 1, date: "2026-12-14" },
      ],
    });
  });

  it("только знания модели: сводки нет", () => {
    expect(aiSummary({ ...base, systems: base.systems.filter((s) => s.kind === "model") })).toEqual({ kind: "none" });
  });

  it("у систем с поиском нет вывода: без вывода с последней датой замера с поиском", () => {
    const systems = base.systems.map((s) => (s.kind === "search" ? { ...s, history: [run(s.history[0].measured_on, false)] } : s));
    expect(aiSummary({ ...base, systems })).toEqual({ kind: "no_conclusion", date: "2026-12-14" });
  });
});

describe("planSummary", () => {
  it("считает только темы плана, которые есть в списке тем стратегии", () => {
    const st = {
      stale: [],
      strategy: { approved: false, approved_at: null, result: { month_plan: { status: "ok", reason: null, topics: ["a", "b", "пропала"] }, topics: [{ key: "a" }, { key: "b" }] } },
    } as unknown as Parameters<typeof planSummary>[0];
    expect(planSummary(st)).toEqual({ kind: "ok", topics: 2, approved: false, approvedAt: null, stale: false });
  });
});
