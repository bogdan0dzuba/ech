import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeInsights } from "../api/client";
import { demoPeriods, demoSeries, type MockAnalyticsState } from "../api/mockAnalytics";
import type { Api, InsightChange, Insights, MetricPeriod, Site } from "../api/types";
import Analytics from "./Analytics";
import { WhatChangedBody, forSystem } from "./WhatChanged";

const change = (over: Partial<InsightChange>): InsightChange => ({
  code: "volume", source: "search", system: "yandex", metric: "clicks", label: "Переходы из поиска Яндекса", now: 560, before: 1120,
  delta: -560, pct: -50, trend: "down", text: "Переходы из поиска Яндекса снизились на 50%: было 1 120, стало 560.", from: "2026-11-18", to: "2026-12-15", ...over,
});

const body = (over: Partial<Insights> = {}): Insights => ({
  period: "28", caption: "за 28 дней к прошлым 28 дням", status: "ok",
  changes: [
    change({}),
    change({ source: "google_search", system: "google", label: "Переходы из поиска Google", trend: "flat", pct: 2.5, text: "Переходы из поиска Google: без заметных изменений (+2,5%, было 400, стало 410)." }),
  ],
  not_compared: [{ source: "goals", system: "yandex", title: "Яндекс Метрика", reason: "history_short", text: "числа есть только с 10.10.2026: для периода истории мало" }],
  context: { articles_published: 2, text: "В эти даты: вышло статей Echo AI: 2. Совпадение по времени не доказывает причину." },
  actions: [
    { code: "lead_goals", kind: "client", system: "yandex", text: "Отметьте в Метрике цели, которые считаются заявками.", link: "/settings", link_text: "Выбрать цели-заявки" },
    { code: "drop_check", kind: "check", system: "yandex", text: "Переходы из поиска Яндекса снизились на 50%. Причину по собранным данным определить нельзя.", link: "/analytics?tab=indexing", link_text: "Открыть «Индексацию»" },
  ],
  actions_more: 0, google_hidden: false, nothing_to_do: false, ...over,
});

const draw = (data: Insights) => render(<MemoryRouter><WhatChangedBody data={data} /></MemoryRouter>);

describe("Что изменилось и что делать", () => {
  it("заметное изменение строкой, остальное свернуто, не сравненное с причиной, события без причины", () => {
    draw(body());
    const list = document.querySelector(".wc-list") as HTMLElement;
    expect(within(list).getByText(/снизились на 50%/)).toBeTruthy();
    expect(list.querySelector('[data-trend="down"] .wc-down')).toBeTruthy();
    expect(screen.getByText("Остальное без заметных изменений (1)")).toBeTruthy();
    expect(screen.getByText(/Не сравнивали: Яндекс Метрика \(числа есть только с 10\.10\.2026/)).toBeTruthy();
    expect(screen.getByText(/Совпадение по времени не доказывает причину/)).toBeTruthy();
  });

  it("что делать: от клиента и что проверить, со ссылками", () => {
    draw(body());
    const items = document.querySelectorAll(".wc-actions > li");
    expect([...items].map((li) => li.getAttribute("data-kind"))).toEqual(["client", "check"]);
    expect(screen.getByText("Нужно от вас")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Выбрать цели-заявки" }).getAttribute("href")).toBe("/settings");
  });

  it("система Google: только Google, Яндекс не смешивается", () => {
    const g = forSystem(body(), "google");
    expect(g.changes.map((c) => c.system)).toEqual(["google"]);
    expect(g.actions).toEqual([]);
    expect(g.not_compared).toEqual([]);
  });

  it("нет поводов: прямо пишем, что делать ничего не нужно", () => {
    draw(body({ actions: [], nothing_to_do: true, changes: [change({ trend: "flat", pct: 2, text: "без заметных изменений" })] }));
    expect(screen.getByText("Заметных изменений нет.")).toBeTruthy();
    expect(screen.getByText(/Ничего делать не нужно/)).toBeTruthy();
  });

  it("чисел нет: не «без изменений», а «сравнивать нечего»", () => {
    draw(body({ changes: [], actions: [], status: "no_data", nothing_to_do: false }));
    expect(screen.getByText(/Сравнивать пока нечего/)).toBeTruthy();
    expect(screen.getByText(/сначала нужны числа за полный период/)).toBeTruthy();
  });

  it("разбор ответа: пункт без чисел или с неизвестным видом отбрасывается, null не становится нулем", () => {
    const raw = {
      period: "90", caption: "x", status: "ok",
      changes: [{ ...change({}) }, { ...change({}), now: null }, { ...change({}), trend: "weird" }],
      not_compared: [{ source: "goals", system: "yandex", title: "t", reason: "r", text: "x" }, { source: "goals" }],
      context: null,
      actions: [{ code: "a", kind: "client", system: "yandex", text: "t", link: null, link_text: null }, { code: "b", kind: "other", text: "t" }],
      actions_more: 1, google_hidden: true, nothing_to_do: false,
    };
    const n = normalizeInsights(raw, "28");
    expect(n.period).toBe("90");
    expect(n.changes).toHaveLength(1);
    expect(n.not_compared).toHaveLength(1);
    expect(n.actions.map((a) => a.code)).toEqual(["a"]);
    expect(n.context).toBeNull();
    expect(() => normalizeInsights({}, "28")).toThrow();
  });

  it("на «Обзоре» блок идет за выбранным периодом: смена периода запрашивает выводы того же периода", async () => {
    const state: MockAnalyticsState = { scenario: "connected", site: {} as Site, connection: "connected", google: null };
    const getInsights = vi.fn(async (p: MetricPeriod) => body({ period: p }));
    const api = {
      getMetricPeriods: vi.fn(async (s, p) => demoPeriods(state, s, p)),
      getMetricHistory: vi.fn(async (s, w) => demoSeries(state, s, w)),
      getInsights,
    };
    render(<MemoryRouter initialEntries={["/analytics"]}><ApiProvider api={api as unknown as Api}><Analytics /></ApiProvider></MemoryRouter>);
    await screen.findByLabelText("Что изменилось и что делать");
    await waitFor(() => expect(getInsights).toHaveBeenCalledWith("28"));
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(getInsights).toHaveBeenCalledWith("90"));
  });
});
