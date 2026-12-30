import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { createMockApi } from "../api/mock";
import { SessionProvider, useSession } from "../auth/session";
import { normalizeInsights } from "../api/client";
import { demoContribution, demoMarkers, demoFresh, demoPeriods, demoSeries, demoTrafficSources, type MockAnalyticsState } from "../api/mockAnalytics";
import type { Api, InsightChange, Insights, MetricPeriod, Site } from "../api/types";
import Analytics from "./Analytics";
import { WhatChanged, WhatChangedBody, forSystem } from "./WhatChanged";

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
  not_compared: [{ source: "goals", system: "yandex", title: "Яндекс Метрика", reason: "history_short", status: "no_data", text: "числа есть только с 10.10.2026: для периода истории мало" }],
  context: { articles_published: 2, text: "В эти даты: вышло статей Echo AI: 2. Совпадение по времени не доказывает причину." },
  actions: [
    { code: "lead_goals", kind: "client", system: "yandex", text: "Отметьте в Метрике цели, которые считаются заявками.", link: "/settings#lead-goals", link_text: "Выбрать цели-заявки" },
    { code: "drop_check", kind: "check", system: "yandex", text: "Переходы из поиска Яндекса снизились на 50%. Причину по собранным данным определить нельзя.", link: "/analytics?tab=indexing", link_text: "Открыть «Индексацию»" },
  ],
  google_hidden: false, nothing_to_do: false, ...over,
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

  it("четвертое заметное изменение не называется «без заметных изменений» (С3)", () => {
    const many = [0, 1, 2, 3].map((i) => change({ metric: `m${i}`, text: `Изменение ${i}: снизилось на 50%.` }));
    draw(body({ changes: many }));
    expect(screen.queryByText(/Остальное без заметных изменений/)).toBeNull();
    const rest = document.querySelector('[data-role="rest"]') as HTMLElement;
    expect(within(rest).getByText("Еще изменения и остальное (1)")).toBeTruthy();
    expect(rest.querySelector('[data-trend="down"] .wc-down')).toBeTruthy();
    expect(document.querySelectorAll(".wc-grid > div:first-child > .wc-list > li")).toHaveLength(3);
  });

  it("ни изменений, ни шагов: одна строка вместо двух колонок; без данных или с несравненным источником так не пишем", () => {
    const flat = [change({ trend: "flat", text: "Переходы: без заметных изменений." })];
    const quiet = () => document.querySelector('[data-role="quiet"]');
    const over = { changes: flat, not_compared: [], actions: [], nothing_to_do: true };
    const { unmount } = draw(body(over));
    expect(quiet()?.textContent).toMatch(/Заметных изменений нет, делать ничего не нужно\./);
    expect(quiet()?.textContent).toMatch(/Совпадение по времени не доказывает причину/);
    expect(screen.getByText("Остальное без заметных изменений (1)")).toBeTruthy();
    unmount();
    for (const other of [{ changes: [] }, { changes: [change({})] }, { not_compared: body().not_compared }, { nothing_to_do: false }]) {
      const view = draw(body({ ...over, ...other }));
      expect(quiet()).toBeNull();
      view.unmount();
    }
  });

  it("что делать: от клиента и что проверить, со ссылками", () => {
    draw(body());
    const items = document.querySelectorAll(".wc-actions > li");
    expect([...items].map((li) => li.getAttribute("data-kind"))).toEqual(["client", "check"]);
    expect(screen.getByText("Нужно от вас")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Выбрать цели-заявки" }).getAttribute("href")).toBe("/settings#lead-goals");
  });

  it("клиенту только «Нужно от вас»: наши проверки и ссылки на служебные вкладки не показываем", () => {
    render(<MemoryRouter><WhatChangedBody data={body()} team={false} /></MemoryRouter>);
    expect(screen.getByRole("heading", { name: "Нужно от вас" })).toBeTruthy();
    expect(document.querySelectorAll(".wc-actions li").length).toBe(body().actions.filter((a) => a.kind === "client").length);
    expect(document.querySelector('[data-kind="check"]')).toBeNull();
    expect(document.body.innerHTML).not.toContain("tab=indexing");
    cleanup();
    render(<MemoryRouter><WhatChangedBody data={{ ...body(), actions: body().actions.filter((a) => a.kind === "check") }} team={false} /></MemoryRouter>);
    // от клиента ничего не нужно: колонки нет, изменения во всю ширину, несравненное под раскрытием
    expect(screen.queryByRole("heading", { name: "Нужно от вас" })).toBeNull();
    expect(document.querySelector(".wc-grid")).toBeNull();
    expect(document.querySelector('[data-role="not-compared"]')!.tagName).toBe("DETAILS");
    cleanup();
    render(<MemoryRouter><WhatChangedBody data={{ ...body(), actions: [], not_compared: [{ ...body().not_compared[0], status: "error" }] }} team={false} /></MemoryRouter>);
    // сбой источника у клиента не прячем под раскрытие
    const failed = document.querySelector('[data-role="not-compared"]')!;
    expect(failed.tagName).toBe("P");
    expect(failed.textContent).toContain(body().not_compared[0].title);
    cleanup();
    draw(body({ actions: [], not_compared: [{ ...body().not_compared[0], status: "error" }] }));
    expect(screen.getByText(/часть чисел сейчас не читается/)).toBeTruthy();
  });

  it("свои даты: пометка «на сегодня» только у шагов не про падение (Х3, Д2)", () => {
    const custom = { period: "custom" as const, range: { from: "2025-11-01", to: "2025-11-14" } };
    const note = () => document.querySelector('[data-role="actions-today"]')?.textContent ?? null;
    const drop = body().actions[1];
    const goals = body().actions[0];
    // DO-2 и DO-3: пометка с оговоркой про проверку падения
    let v = draw(body(custom));
    expect(note()).toBe("Шаги, кроме проверки падения, по состоянию на сегодня, а не на выбранные даты.");
    v.unmount();
    // только DO-2: пометка без оговорки
    v = draw(body({ ...custom, actions: [goals] }));
    expect(note()).toBe("Шаги по состоянию на сегодня, а не на выбранные даты.");
    v.unmount();
    // только DO-3: он посчитан за выбранные даты, пометки нет
    v = draw(body({ ...custom, actions: [drop] }));
    expect(note()).toBeNull();
    v.unmount();
    // 28 дней и свои даты без шагов: пометки нет
    v = draw(body());
    expect(note()).toBeNull();
    v.unmount();
    draw(body({ ...custom, actions: [], nothing_to_do: true }));
    expect(note()).toBeNull();
  });

  it("система Google: только Google, Яндекс не смешивается", () => {
    const g = forSystem(body(), "google");
    expect(g.changes.map((c) => c.system)).toEqual(["google"]);
    expect(g.actions).toEqual([]);
    expect(g.not_compared).toEqual([]);
  });

  it("одна система: «ничего делать не нужно» и «пока нечего» считаются по ней, не по общему ответу (З2)", () => {
    // Google сравнен, пункты только у Яндекса: для Google поводов нет, а не «нужны числа за полный период»
    const g = forSystem(body(), "google");
    expect(g.nothing_to_do).toBe(true);
    // у Яндекса поводов нет, а Google только «не сравнивали»: для Google «ничего делать не нужно» не пишем
    const onlyMiss = body({
      actions: [], nothing_to_do: true,
      not_compared: [{ source: "google_search", system: "google", title: "Поиск Google", reason: "history_short", status: "no_data", text: "мало" }],
      changes: [change({ trend: "flat", pct: 2 })],
    });
    expect(forSystem(onlyMiss, "google").nothing_to_do).toBe(false);
    expect(forSystem(onlyMiss, "yandex").nothing_to_do).toBe(true);
  });

  it("источник в сбое: не «ничего делать не нужно», а «часть чисел не читается»", () => {
    const b = forSystem(body({
      actions: [], changes: [change({ trend: "flat", pct: 2 })],
      not_compared: [{ source: "goals", system: "yandex", title: "Яндекс Метрика", reason: "forbidden", status: "error", text: "числа не прочитаны" }],
    }), "all");
    expect(b.nothing_to_do).toBe(false);
    draw(b);
    expect(screen.getByText(/часть чисел сейчас не читается/)).toBeTruthy();
  });

  it("пунктов больше трех: на экране три и «и еще N» по выбранной системе", () => {
    const a = body().actions[1];
    const many = body({ actions: [a, { ...a, code: "x1" }, { ...a, code: "x2" }, { ...a, code: "x3" }, { ...a, code: "g", system: "google" }] });
    draw(forSystem(many, "yandex"));
    expect(document.querySelectorAll(".wc-actions > li")).toHaveLength(3);
    expect(screen.getByText("И еще 1.")).toBeTruthy();
  });

  it("нет поводов: прямо пишем, что делать ничего не нужно", () => {
    draw(forSystem(body({ actions: [], nothing_to_do: true, changes: [change({ trend: "flat", pct: 2, text: "без заметных изменений" })] }), "all"));
    expect(screen.getByText("Заметных изменений нет.")).toBeTruthy();
    expect(screen.getByText(/Ничего делать не нужно/)).toBeTruthy();
  });

  it("чисел нет: не «без изменений», а «сравнивать нечего»", () => {
    draw(forSystem(body({ changes: [], actions: [], not_compared: [], status: "no_data", nothing_to_do: false }), "all"));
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
      google_hidden: true, nothing_to_do: false,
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
      getSearchSplit: vi.fn(async () => ({ yandex: null, google: null })), getFreshNumbers: vi.fn(async () => demoFresh(state)),
      getMetricHistory: vi.fn(async (s, w) => demoSeries(state, s, w)),
      getTrafficSources: vi.fn(async (d) => demoTrafficSources(state, d)),
      getArticlesContribution: vi.fn(async (p) => demoContribution(state, p)),
      getChartMarkers: vi.fn(async (p, r) => demoMarkers(state, p, r)),
      getInsights,
    };
    render(<MemoryRouter initialEntries={["/analytics"]}><ApiProvider api={api as unknown as Api}><Analytics /></ApiProvider></MemoryRouter>);
    await screen.findByLabelText("Что изменилось и что делать");
    await waitFor(() => expect(getInsights).toHaveBeenCalledWith("28", undefined));
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(getInsights).toHaveBeenCalledWith("90", undefined));
  });
});

function Ready({ children }: { children: React.ReactNode }) {
  return useSession().state.status === "ready" ? <>{children}</> : null;
}

describe("Приглашенный клиент (Issue #2009)", () => {
  it("пункты, доступные только владельцу, не показаны: колонки «Нужно от вас» нет", async () => {
    const m = new Map<string, string>();
    const storage = { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v), removeItem: (k: string) => void m.delete(k) } as unknown as Storage;
    const base = createMockApi(storage, "?mock=connected&mock_login=1");
    const api: Api = { ...base, getInsights: vi.fn().mockResolvedValue(body()), me: async () => ({ ...(await base.me())!, platform_role: "client", membership_role: "member", decides: true }) };
    render(
      <ApiProvider api={api}>
        <SessionProvider>
          <Ready>
            <MemoryRouter>
              <WhatChanged period="28" system="all" />
            </MemoryRouter>
          </Ready>
        </SessionProvider>
      </ApiProvider>,
    );
    expect(await screen.findByText(/снизились на 50%/)).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Нужно от вас" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Выбрать цели-заявки" })).toBeNull();
  });
});
