import { describe, expect, it } from "vitest";
import type { SetupStep } from "./setup";
import type { AiResults, AiRunRow, HomeResults } from "./api/types";
import { emptyHomeResults } from "./screens/homeStubs";

import { aiSummary, compareSplit, doneText, monthText, neverCollected, planSummary, launchMode, periodReason, queueText, rangeText, reasonInline, resultTiles, siteHost, workTiles } from "./home";

const step = (id: SetupStep["id"], state: SetupStep["state"], optional = false): SetupStep => ({ id, title: id, state, optional, note: "" });

describe("home.ts", () => {
  it("причины без чисел и ссылка в «Подключения»", () => {
    expect(periodReason({ status: "no_data", reason: "google_not_connected", source: "google_search" })).toEqual({ text: "Google не подключен", link: "/connect?step=google" });
    // новый сайт в Вебмастере: ожидание, а не «Источник не ответил» (№1206, замечание 50)
    expect(periodReason({ status: "no_data", reason: "wm_not_loaded", source: "search" })).toEqual({ text: "Яндекс еще собирает данные по сайту, от вас ничего не нужно", link: null });
    expect(neverCollected({ status: "no_data", reason: "wm_not_indexed" })).toBe(true);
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

  it("запуск: карточку держат только обязательные шаги; пока идут ответы, решения нет", () => {
    const done = [step("login", "done"), step("site", "done"), step("metrika", "todo", true), step("access", "skipped"), step("brief", "done")];
    expect(launchMode(done, false)).toBe("line");
    expect(launchMode(done, true)).toBe("loading");
    expect(launchMode([...done.slice(0, 4), step("brief", "todo")], true)).toBe("card");
    expect(launchMode([...done.slice(0, 4), step("brief", "unknown")], false)).toBe("card");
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

  it("только знания модели: замеры есть, но не с поиском, а не «не запущены» (приемка PR 947, Н5)", () => {
    const s = aiSummary({ ...base, systems: base.systems.filter((x) => x.kind === "model") });
    expect(s.kind).toBe("no_search");
  });

  it("замеров нет совсем: сводки нет", () => {
    expect(aiSummary({ ...base, systems: [] })).toEqual({ kind: "none" });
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
    expect(planSummary(st)).toEqual({ kind: "ok", topics: 2, approved: false, approvedAt: null, stale: false, auto: false });
  });
});

describe("сводка Главной (решение 880)", () => {
  const base = () => emptyHomeResults("28");
  const tile = (list: { id: string }[], id: string) => list.find((t) => t.id === id) as ReturnType<typeof workTiles>[number];

  it("ничего не вышло: 0 статей как факт, в поиске и результате причина словами, не ноль", () => {
    const r = base();
    const w = workTiles(r, true);
    expect(tile(w, "published").value).toBe("0");
    expect(tile(w, "in_search_yandex").value).toBeNull();
    expect(tile(w, "in_search_yandex").why?.text).toBe("Статей на сайте пока нет");
    const res = resultTiles(r, true);
    expect(tile(res, "visits").value).toBeNull();
    expect(tile(res, "visits").why?.text).toBe("Статей на сайте пока нет");
  });

  it("«с начала» без даты начала: число статей периода «нет данных» с причиной", () => {
    const w = workTiles(emptyHomeResults("start"), false);
    expect(tile(w, "published").value).toBeNull();
    expect(tile(w, "published").why?.text).toMatch(/Дата начала работы/);
  });

  it("правки сайта не включены или недоступны: клиенту плитки «Улучшено статей» нет, команде есть; с числом и при сбое видят все", () => {
    const ids = (improved: Partial<ReturnType<typeof base>["work"]["improved"]>, team: boolean) => {
      const r = base();
      return workTiles({ ...r, work: { ...r.work, improved: { ...r.work.improved, ...improved } } }, true, team).map((t) => t.id);
    };
    for (const reason of ["not_enabled", "not_available"]) {
      expect(ids({ status: "no_data", reason }, false)).not.toContain("improved");
      expect(ids({ status: "no_data", reason }, true)).toContain("improved");
    }
    expect(ids({ status: "no_data", reason: "failed" }, false)).toContain("improved");
    expect(ids({ status: "ok", reason: null, period: 2 }, false)).toContain("improved");
  });

  it("Google без подключения: плиток Google нет вовсе; подключен: число из N", () => {
    const r = base();
    expect(workTiles(r, false).map((t) => t.id)).not.toContain("in_search_google");
    expect(resultTiles(r, false).map((t) => t.id)).not.toContain("gclicks");
    const ok: HomeResults = { ...r, work: { ...r.work, in_search: { ...r.work.in_search, google: { ...r.work.in_search.google, status: "ok", reason: null, shown: 3, checked: 4 } } } };
    expect(tile(workTiles(ok, true), "in_search_google").value).toBe("3 из 4");
  });

  it("результат статей: визиты, доля от визитов из поиска, цели-заявки не выбраны", () => {
    const r = base();
    r.results.articles = {
      ...r.results.articles, status: "ok", reason: null,
      metrika: { source: "Яндекс Метрика", status: "ok", reason: null, from: "2026-11-15", to: "2026-12-12", fetched_at: null, stale: false, articles: 3, values: { visits: 1200, leads: null }, site: { visits: 10000, leads: null }, share: { visits: 12, leads: null }, leads_reason: "not_chosen" },
    };
    const res = resultTiles(r, false);
    expect(tile(res, "visits").value).toBe("1\u00a0200");
    expect(tile(res, "visits").foot).toMatch(/15\.11 – 12\.12; 12% всех визитов из поиска/);
    expect(tile(res, "leads").value).toBeNull();
    expect(tile(res, "leads").why).toMatchObject({ text: "Цели-заявки не выбраны", link: "/settings#lead-goals" });
  });

  it("Метрика назвала не все страницы: «не меньше», а без чисел причина, не ноль", () => {
    const r = base();
    const block = { source: "Яндекс Метрика", status: "ok" as const, reason: null, from: "2026-11-15", to: "2026-12-12", fetched_at: null, stale: false, articles: 3, values: { visits: 12, leads: null }, site: { visits: 40, leads: 2 }, share: { visits: 30, leads: null }, unnamed: { visits: 8, leads: 2 } };
    r.results.articles = { ...r.results.articles, status: "ok", reason: null, metrika: block };
    const res = resultTiles(r, false);
    expect(tile(res, "visits").value).toBe("не меньше 12");
    expect(tile(res, "visits").foot).toContain("не меньше 30% всех визитов из поиска");
    expect(tile(res, "leads").value).toBeNull();
    expect(tile(res, "leads").why?.text).toMatch(/не называет страницы/);
    r.results.articles.metrika = { ...block, values: { visits: 12, leads: 0 }, unnamed: { visits: 0, leads: 0 } };
    expect(tile(resultTiles(r, false), "visits").value).toBe("12");
    expect(tile(resultTiles(r, false), "leads").value).toBe("0");
  });

  it("Яндекс по адресам статей: только при ok или partial, с охватом дней", () => {
    const r = base();
    expect(resultTiles(r, false).map((t) => t.id)).not.toContain("yclicks");
    r.results.yandex = { ...r.results.yandex, status: "partial", reason: null, clicks: 6, impressions: 14, days: 2, days_total: 28, from: "2026-11-15", to: "2026-12-12" };
    expect(tile(resultTiles(r, false), "yclicks").foot).toMatch(/за 2 из 28 дней/);
  });

  it("сравнение «статьи / остальной сайт»: только на одной основе, часть не больше целого", () => {
    expect(compareSplit(64, 812)).toEqual({ ours: 64, rest: 748, share: 7.9 });
    expect(compareSplit(null, 812)).toBeNull();
    expect(compareSplit(5, 0)).toBeNull();
    expect(compareSplit(900, 812)).toBeNull();
  });

  it("выполнено и дальше простыми словами", () => {
    expect(doneText({ kind: "published", day: "2026-12-10", title: "Т", url: "https://x/", channels: ["site", "tg"] }).text).toBe("Вышла статья на сайте и в Telegram");
    expect(doneText({ kind: "improved", day: "2026-12-10", title: "Т", field: "title" }).text).toBe("Улучшен заголовок статьи");
    expect(doneText({ kind: "improved", day: "2026-12-10", title: "Т", field: "trash" }).text).toBe("Ненужная статья убрана в корзину сайта");
    expect(doneText({ kind: "improved", day: "2026-12-10", title: "Т", field: "merge" }).text).toContain("ее адрес ведет на другую");
    expect(doneText({ kind: "plan_approved", day: "2026-12-10", version: 2 }).text).toBe("Согласован план тем, версия 2");
    expect(queueText({ title: "a", state: "scheduled", after: "2026-12-21" })).toBe("выйдет 21.12");
    expect(queueText({ title: "a", state: "scheduled", after: "2026-12-21", stopped: "index" })).toBe("готова, выпуск приостановлен");
    expect(queueText({ title: "a", state: "scheduled", after: "2026-12-21", stopped: "merge" })).toBe("придет запросом в GitHub 21.12");
    expect(queueText({ title: "a", state: "awaiting_merge", after: null })).toMatch(/слияния/);
    expect(monthText({ from: "2026-12-04", to: "2027-01-03", due: 4, published: 2, remaining: 2 })).toBe("По плану до 03.01 осталось 2 статьи: вышло 2 из 4.");
    expect(monthText({ from: "2026-12-04", to: "2027-01-03", due: 4, published: 5, remaining: 0 })).toMatch(/План месяца выполнен/);
    expect(monthText(null)).toBeNull();
    expect(monthText({ from: "a", to: "b", due: null, published: null, remaining: null })).toBeNull();
  });
});
