import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { demoWeeklyReports } from "../api/mockWeekly";
import { demoContribution, demoFresh, demoInsights, demoMarkers, demoPeriods, demoSeries, demoSitePages, demoTrafficSources, type MockAnalyticsState } from "../api/mockAnalytics";
import { fmtDate } from "../ui/kit";
import { demoPageEdit } from "../api/mockPageEdit";
import { demoPageWatch } from "../api/mockPageWatch";
import { ApiRequestError, type AnalyticsPeriod, type Api, type Connection, type DateRange, type MetricPeriod, type MetricPeriods, type Site } from "../api/types";
import Analytics from "./Analytics";
import { homeRangeError as rangeError, weekEnd } from "./home/V10Period";
import { SessionProvider, useSession } from "../auth/session";
import type { Me } from "../api/types";

const st = (over: Partial<MockAnalyticsState> = {}): MockAnalyticsState => ({ scenario: "connected", site: {} as Site, connection: "connected", google: null, ...over });

function show(opts: { state?: MockAnalyticsState; path?: string; api?: Partial<Record<string, unknown>> } = {}) {
  const state = opts.state ?? st();
  const api = {
    listWeeklyReports: vi.fn(async () => demoWeeklyReports(state)),
    getMetricPeriods: vi.fn(async (s, p, o) => demoPeriods(state, s, p, o)),
    getSearchSplit: vi.fn(async () => ({ yandex: null, google: null })), getFreshNumbers: vi.fn(async () => demoFresh(state)),
    getInsights: vi.fn(async (p: AnalyticsPeriod, r?: DateRange) => demoInsights(state, p, r)),
    getMetricHistory: vi.fn(async (s, w) => demoSeries(state, s, w)),
    getTrafficSources: vi.fn(async (d, o) => demoTrafficSources(state, d, o)),
    getChartMarkers: vi.fn(async (p, r) => demoMarkers(state, p, r)),
    getArticlesContribution: vi.fn(async (p, r) => demoContribution(state, p, r)),
    getSitePages: vi.fn(async (p, r) => demoSitePages(state, p, r)),
    getPageWatch: vi.fn(async () => ({ ...demoPageWatch(true, undefined), problems: [] })),
    getPageEdit: vi.fn(async () => demoPageEdit({ available: false, reason: "no_access", enabled: false, edits: [] })),
    getSiteHealth: vi.fn(async () => ({ generated_at: "2026-12-16T10:00:00Z", site: "https://example.ru", sources: [] })),
    listPublished: vi.fn(async () => ({ items: [] })),
    getArticleWorks: vi.fn(async () => ({ status: "no_data", articles: 0, need: 20, more: [], less: [] })), listPublishedResults: vi.fn(async () => ({ google: "not_connected", min_age_days: 7, items: [] })),
    getPostResults: vi.fn(async () => ({ channels: [], age_days: 7, min_posts: 4, next: "2027-01-04" })),
    ...opts.api,
  };
  render(
    <MemoryRouter initialEntries={[opts.path ?? "/analytics"]}>
      <ApiProvider api={api as unknown as Api}>
        <Analytics />
      </ApiProvider>
    </MemoryRouter>,
  );
  return api;
}
/** Плитка показателя (Issue 865): data-source и data-metric; закрытый источник одной плиткой с data-blocked. */
const tile = (source: string, metric?: string) => document.querySelector(metric ? `[data-source="${source}"][data-metric="${metric}"]` : `[data-source="${source}"]`) as HTMLElement | null;
const val = (source: string, metric: string) => tile(source, metric)?.querySelector(".kpi-val")?.textContent ?? null;
const delta = (source: string, metric: string) => tile(source, metric)?.querySelector(".delta")?.textContent ?? null;
const notes = () => document.querySelector('[data-role="source-notes"]')?.textContent ?? "";
const chart = () => screen.getByRole("region", { name: "График" });
const chartRows = () => chart().querySelectorAll("tbody tr");

describe("Аналитика", () => {
  it("7 дней передает точный диапазон во все источники и возвращается к фиксированному периоду", async () => {
    const api = show();
    const to = weekEnd();
    const from = new Date(Date.parse(to) - 6 * 86400_000).toISOString().slice(0, 10);
    fireEvent.click(screen.getByRole("button", { name: "7 дней" }));
    await waitFor(() => expect(api.getMetricPeriods).toHaveBeenCalledWith("search", "custom", { range: { from, to } }));
    await waitFor(() => expect(api.getTrafficSources).toHaveBeenLastCalledWith(28, { range: { from, to }, source: "all" }));
    expect(api.getArticlesContribution).toHaveBeenLastCalledWith("custom", { from, to });
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(api.getMetricPeriods).toHaveBeenCalledWith("goals", "90", undefined));
  });
  it("шапка, фильтры и вкладки", async () => {
    show();
    expect(screen.getByRole("heading", { name: "Аналитика" })).toBeTruthy();
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Обзор", "Сравнить визиты", "Страницы и статьи", "Индексация", "Отчеты по месяцам"]);
    for (const g of ["Период", "Система", "Страницы"]) expect(screen.getByRole("group", { name: g })).toBeTruthy();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
  });

  it("свои даты: неверный диапазон не отправляется; выбранный уходит во все блоки с from и to", async () => {
    const api = show();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    // пока даты не выбраны, числа прежнего периода остаются, запросов custom нет, и это сказано строкой
    expect(screen.getByText("Пока даты не выбраны, показан период «28 дней».")).toBeTruthy();
    const form = screen.getByRole("form", { name: "Свои даты" });
    const [from, to] = within(form).getAllByDisplayValue("") as HTMLInputElement[];
    fireEvent.change(from, { target: { value: "2026-12-10" } });
    fireEvent.change(to, { target: { value: "2026-12-01" } });
    fireEvent.submit(form);
    expect(within(form).getByRole("alert").textContent).toMatch(/Первая дата позже второй/);
    expect(api.getMetricPeriods.mock.calls.some((c) => c[1] === "custom")).toBe(false);
    const last = demoPeriods(st(), "search", "28").current!.to;
    const first = new Date(Date.parse(`${last}T00:00:00Z`) - 13 * 86_400_000).toISOString().slice(0, 10);
    fireEvent.change(from, { target: { value: first } });
    fireEvent.change(to, { target: { value: last } });
    fireEvent.submit(form);
    await waitFor(() => expect(api.getMetricPeriods).toHaveBeenCalledWith("search", "custom", { range: { from: first, to: last } }));
    expect(api.getMetricPeriods).toHaveBeenCalledWith("goals", "custom", { range: { from: first, to: last } });
    expect(api.getChartMarkers).toHaveBeenLastCalledWith("custom", { from: first, to: last });
    // «Что изменилось» за те же даты (остаток Issue 865): запрос с диапазоном, блок на месте, подпись про свои даты
    await waitFor(() => expect(api.getInsights).toHaveBeenLastCalledWith("custom", { from: first, to: last }));
    await waitFor(() => expect(screen.getByRole("region", { name: "Что изменилось и что делать" }).textContent).toMatch(/за выбранные даты/));
    await waitFor(() => expect(api.getTrafficSources).toHaveBeenLastCalledWith(28, { range: { from: first, to: last }, source: "all" }));
    await waitFor(() => expect(chartRows()).toHaveLength(14));
    expect(screen.getByText(/Период: С /)).toBeTruthy();
    // 14 дней короче 28: сравнивать со срезом нечего ни у одного источника, пустого блока нет
    expect(screen.queryByRole("region", { name: "Сравнение с исходным срезом" })).toBeNull();
    // вклад статей за свои даты суммой дней (остаток Issue 865): запрос с диапазоном, таблица лучших статей есть
    await waitFor(() => expect(api.getArticlesContribution).toHaveBeenLastCalledWith("custom", { from: first, to: last }));
    await waitFor(() => expect(screen.getByRole("region", { name: "Лучшие статьи Echo AI" }).querySelector("table")).toBeTruthy());
  });

  it("сравнение с исходным срезом при 28 и 90 днях; у «С начала работы» блока нет", async () => {
    show();
    const base = () => screen.queryByRole("region", { name: "Сравнение с исходным срезом" });
    await waitFor(() => expect(base()?.querySelector('[data-baseline="search"] [data-metric="clicks"]')).toBeTruthy());
    expect(base()!.textContent).toMatch(/в среднем за месяц/);
    expect(base()!.textContent).toMatch(/до нашей первой статьи на сайте/);
    // без раскрытия «?»: изменение это наблюдение, а не доказанный результат нашей работы
    expect(base()!.textContent).toMatch(/изменение могло случиться и по другим причинам/);
    expect(base()!.querySelector('[data-baseline="search"] [data-metric="clicks"]')!.textContent).toMatch(/→/);
    fireEvent.click(screen.getByRole("button", { name: "С начала работы" }));
    await waitFor(() => expect(base()).toBeNull());
  });

  it("null показывается как «нет данных», а не нулем", async () => {
    const state = st();
    const base = demoPeriods(state, "search", "28");
    const broken: MetricPeriods = { ...base, current: { ...base.current!, values: { impressions: 0, clicks: null, avg_position: null } }, changes: { impressions: { delta: null, pct: null }, clicks: { delta: null, pct: null }, avg_position: { delta: null, pct: null } } };
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p) => (s === "search" ? broken : demoPeriods(state, s, p))) } });
    await waitFor(() => expect(val("search", "impressions")).toBe("0"));
    expect(val("search", "clicks")).toBe("нет данных");
    expect(val("search", "avg_position")).toBe("нет данных");
  });

  it("Google без подключения: плитки нет, причина словами и ссылка", async () => {
    show();
    await waitFor(() => expect(notes()).toMatch(/Google не подключен/));
    expect(tile("google_search")).toBeNull();
    expect(tile("google_traffic")).toBeNull();
    expect(screen.getAllByRole("link", { name: "Открыть «Подключения»" }).length).toBeGreaterThan(0);
    fireEvent.click(within(chart()).getByRole("button", { name: "Как считаем" }));
    expect(within(chart()).getByRole("tooltip").textContent).toMatch(/Плашки: к прошлому периоду той же длины/);
    fireEvent.click(screen.getByRole("button", { name: "Google" }));
    await waitFor(() => expect(tile("search")).toBeNull());
    expect(screen.queryByLabelText("Показатели за период")).toBeNull();
    expect(notes()).toMatch(/Google не подключен/);
  });

  it("режим поддержки: числа Google скрыты с причиной", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly", "https://www.googleapis.com/auth/analytics.readonly"] } as unknown as Connection;
    show({ state: st({ google, support: true }) });
    await waitFor(() => expect(notes()).toMatch(/только тот, кто ведет сайт/));
    expect(val("google_search", "clicks")).toBeNull();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
  });

  it("Google подключен, а сайт в Search Console не выбран: плитка остается с причиной", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] } as unknown as Connection;
    const state = st({ google });
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p) => ({ ...demoPeriods(state, s, p), ...(s === "google_search" ? { status: "no_data", reason: "gsc_not_selected", current: null, previous: null, changes: null, days: [], previous_days: [] } : {}) }) as MetricPeriods) } });
    await waitFor(() => expect(tile("google_search")?.getAttribute("data-blocked")).toBe("true"));
    expect(notes()).toMatch(/Не выбран сайт в Google/);
  });

  it("«С начала работы»: средний месяц к срезу, без пунктира", async () => {
    show();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "С начала работы" }));
    await waitFor(() => expect(within(chart()).getByText(/пунктира прошлого периода здесь нет/)).toBeTruthy());
    expect(tile("search", "clicks")!.textContent).toMatch(/в среднем за месяц/);
    expect(chart().querySelector('[data-role="previous"]')).toBeNull();
    expect(within(chart()).getByText(/срезу до начала, без контрольного сравнения/)).toBeTruthy();
  });

  it("ответ старого периода не затирает новый", async () => {
    const state = st();
    let release28: (v: MetricPeriods) => void = () => {};
    const getMetricPeriods = vi.fn((s, p) => (p === "28" && s === "search" ? new Promise<MetricPeriods>((r) => { release28 = r; }) : Promise.resolve(demoPeriods(state, s, p))));
    show({ state, api: { getMetricPeriods } });
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    const shown = tile("search", "clicks")!.textContent;
    release28(demoPeriods(state, "search", "28"));
    await new Promise((r) => setTimeout(r, 20));
    expect(tile("search", "clicks")!.textContent).toBe(shown);
  });

  it("график по дням выбранного периода: плитка выбирает показатель, 28 и 90 дней из одного ответа, пунктир прошлого периода", async () => {
    const api = show();
    await waitFor(() => expect(chartRows()).toHaveLength(28));
    expect(within(chart()).getByRole("heading").textContent).toBe("Переходы из Яндекса по дням");
    expect(tile("search", "clicks")!.getAttribute("aria-pressed")).toBe("true");
    const res = (await api.getMetricPeriods.mock.results[0].value) as MetricPeriods;
    expect(chart().querySelector("tbody tr th")!.textContent).toBe(res.current!.from);
    expect(chart().querySelector('[data-role="previous"]')).toBeTruthy();
    fireEvent.click(tile("search", "impressions")!);
    expect(within(chart()).getByRole("heading").textContent).toBe("Показы в Яндексе по дням");
    expect(tile("search", "impressions")!.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(chartRows()).toHaveLength(90));
    expect(within(chart()).getByRole("heading").textContent).toBe("Показы в Яндексе по дням");
    const calls = api.getMetricPeriods.mock.calls.map((c) => `${c[0]}:${c[1]}`);
    expect(calls.filter((c) => c === "search:90")).toHaveLength(1);
    expect(calls.filter((c) => c === "search:28")).toHaveLength(1);
    expect(api.getMetricHistory).not.toHaveBeenCalled();
  });

  it("Google выбран: плитки и график только Google, источники визитов только строкой поиска Google", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] } as unknown as Connection;
    show({ state: st({ google }) });
    await waitFor(() => expect(val("google_search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Google" }));
    await waitFor(() => expect(within(chart()).getByRole("heading").textContent).toBe("Переходы из Google по дням"));
    expect(tile("search")).toBeNull();
    expect(tile("goals")).toBeNull();
    expect(notes()).toMatch(/по всем источникам вместе/);
    const src = screen.getByRole("region", { name: "Откуда пришли" });
    await waitFor(() => expect(src.querySelector('[data-row="search_google"]')).toBeTruthy());
    expect([...src.querySelectorAll("[data-row]")].map((r) => r.getAttribute("data-row"))).toEqual(["search_google"]);
    expect(within(src).getByText(/визиты людей из поиска Google/)).toBeTruthy();
    const top = screen.getByRole("region", { name: "Лучшие статьи Echo AI" });
    await waitFor(() => expect(within(top).getAllByRole("columnheader").map((h) => h.textContent?.replace(/[↑↓↕]/g, ""))).toEqual(["Статья", "Вышла", "Показы в Google", "Переходы из Google"]));
  });

  it("Яндекс выбран: строки Google нигде нет, визиты и заявки Метрики только при «Все системы»", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] } as unknown as Connection;
    show({ state: st({ google }) });
    await waitFor(() => expect(val("goals", "visits_no_robots")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Яндекс" }));
    await waitFor(() => expect(tile("goals")).toBeNull());
    expect(tile("google_search")).toBeNull();
    const src = screen.getByRole("region", { name: "Откуда пришли" });
    await waitFor(() => expect(src.querySelector("[data-row]")).toBeTruthy());
    expect([...src.querySelectorAll("[data-row]")].map((r) => r.getAttribute("data-row"))).toEqual(["search_yandex"]);
    // в «Лучших статьях» нет визитов Метрики: они по всем поисковым системам, в них входит и Google
    const top = screen.getByRole("region", { name: "Лучшие статьи Echo AI" });
    await waitFor(() => expect(top.querySelector('[data-role="unsupported"]')!.textContent).toMatch(/видны при «Все системы»/));
    expect(top.querySelector("table")).toBeNull();
  });

  it("материалы Echo AI: итоги периода по статьям с основой доли, график по дням явно не поддерживается", async () => {
    const api = show();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    await waitFor(() => expect(val("metrika", "visits")).toBeTruthy());
    const c = (await api.getArticlesContribution.mock.results[0].value) as { metrika: { site: Record<string, number>; values: Record<string, number> } };
    expect(tile("metrika", "visits")!.textContent).toContain(`от ${c.metrika.site.visits.toLocaleString("ru-RU")} визитов из поиска`);
    expect(within(chart()).getByText(/график по дням пока не строим/)).toBeTruthy();
    expect(notes()).toMatch(/Яндекс Вебмастер: Показы и клики Яндекса по адресам статей пока не собираются/);
    fireEvent.click(screen.getByRole("button", { name: "Остальные страницы" }));
    await waitFor(() => expect(val("metrika", "visits")).toBe((c.metrika.site.visits - c.metrika.values.visits).toLocaleString("ru-RU")));
  });

  it("Метрика назвала не все страницы: статьи «не меньше», остальные страницы без числа", async () => {
    const state = st({});
    const c = demoContribution(state, "28");
    const m = { ...c.metrika!, unnamed: { visits: 5, leads: 0 } };
    show({ state, api: { getArticlesContribution: vi.fn(async () => ({ ...c, metrika: m })) } });
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    await waitFor(() => expect(val("metrika", "visits")).toMatch(/^не меньше \d/));
    fireEvent.click(screen.getByRole("button", { name: "Остальные страницы" }));
    await waitFor(() => expect(val("metrika", "visits")).toBe("нет данных"));
    expect(tile("metrika", "visits")!.textContent).toMatch(/не называет страницы/);
  });

  it("остальные страницы: у Google только переходы (решение 879); статей больше итога сайта = нет данных, не ноль", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] } as unknown as Connection;
    const state = st({ google });
    const odd = (p: MetricPeriod) => {
      const c = demoContribution(state, p);
      return { ...c, metrika: { ...c.metrika!, values: { ...c.metrika!.values, visits: (c.metrika!.site.visits ?? 0) + 5 } } };
    };
    show({ state, api: { getArticlesContribution: vi.fn(async (p) => odd(p)) } });
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Остальные страницы" }));
    await waitFor(() => expect(val("google_search", "clicks")).toBeTruthy());
    expect(tile("google_search", "impressions")).toBeNull();
    expect(notes()).toMatch(/Показы остальных страниц в Google: не считаем/);
    expect(val("metrika", "visits")).toBe("нет данных");
  });

  it("материалы Echo AI при «Яндекс»: визиты через статьи не делятся по системам, сказано словами", async () => {
    show();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    fireEvent.click(screen.getByRole("button", { name: "Яндекс" }));
    await waitFor(() => expect(notes()).toMatch(/по всем поисковым системам вместе/));
    expect(tile("metrika", "visits")).toBeNull();
    // таблица ниже не противоречит плиткам: столбцов Метрики при «Яндекс» нет и здесь
    const top = screen.getByRole("region", { name: "Лучшие статьи Echo AI" });
    expect(top.querySelector("table")).toBeNull();
    expect(top.textContent).not.toMatch(/Визиты из поиска/);
  });

  it("Яндекс по статьям: охват (не вошло статей) и с какого дня данные; подпись плиток по группе", async () => {
    const state = st();
    const base = demoPeriods(state, "search", "28");
    const echo: MetricPeriods = { ...base, scope: { key: "echo", supported: true, reason: null, text: null, basis: "yandex_webmaster_queries_by_page", unsupported_metrics: [], articles: 5, not_covered: 2, data_from: base.days![3].day, data_to: base.days![20].day } };
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p, o) => (s === "search" && o?.scope === "echo" ? echo : demoPeriods(state, s, p))) } });
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    await waitFor(() => expect(notes()).toMatch(/не вошло статей: 2 из 5/));
    expect(notes()).toMatch(/хотя бы один окончательный день периода/);
    expect(notes()).toMatch(/без их дней вне охвата/);
    expect(notes()).toMatch(/данные по статьям с \d{2}\.\d{2}\.\d{4}/);
    expect(notes()).toMatch(/числа по статьям по \d{2}\.\d{2}\.\d{4}: данные последних дней Яндекс еще уточняет/);
    expect(screen.getAllByText("Переходы на статьи из Яндекса").length).toBeGreaterThan(0);
  });

  it("Яндекс по статьям без чисел: причина источника и ссылка вместо «пока не собираем»; сбой фильтра это сбой", async () => {
    const state = st();
    const base = demoPeriods(state, "search", "28");
    // так сервер отвечает при неподключенном Яндексе (analytics_scope._yandex_echo): статус и причина сайта, текста нет
    const scope = { key: "echo" as const, supported: true, reason: "not_connected", text: null, basis: null, unsupported_metrics: [] };
    let answer: MetricPeriods = { ...base, status: "not_connected", reason: "not_connected", current: null, previous: null, changes: null, days: [], scope };
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p, o) => (s === "search" && o?.scope === "echo" ? answer : demoPeriods(state, s, p))) } });
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    await waitFor(() => expect(notes()).toMatch(/Яндекс Вебмастер:/));
    expect(notes()).not.toMatch(/пока не собираем/);
    expect(notes()).toMatch(/Яндекс не подключен/);
    const li = [...document.querySelectorAll('[data-role="source-notes"] li')].find((e) => e.textContent!.startsWith("Яндекс Вебмастер"))!;
    expect(li.querySelector('a[href="/connect"]')).toBeTruthy();
    // сбой фильтра на сервере: status error, reason internal, текста нет
    answer = { ...answer, status: "error", reason: "internal", scope: { ...scope, reason: null } };
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(notes()).toMatch(/из-за сбоя на нашей стороне/));
  });

  it("«С момента подключения» без единого числа не показываем: при «Google» и под группами страниц блока нет", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] } as unknown as Connection;
    show({ state: st({ google }) });
    const base = () => screen.queryByRole("region", { name: "Сравнение с исходным срезом" });
    await waitFor(() => expect(base()?.querySelector('[data-baseline="search"]')).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Google" }));
    await waitFor(() => expect(base()).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Все системы" }));
    await waitFor(() => expect(base()?.querySelector('[data-baseline="search"]')).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    await waitFor(() => expect(base()).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Весь сайт" }));
    await waitFor(() => expect(base()?.querySelector('[data-baseline="search"]')).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "С начала работы" }));
    await waitFor(() => expect(base()).toBeNull());
  });

  it("смена своих дат перезапрашивает плитки, график и отметки по новому диапазону", async () => {
    const api = show();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    const last = demoPeriods(st(), "search", "28").current!.to;
    const back = (n: number) => new Date(Date.parse(`${last}T00:00:00Z`) - n * 86_400_000).toISOString().slice(0, 10);
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    const apply = (from: string) => {
      const form = screen.getByRole("form", { name: "Свои даты" });
      const [a, b] = within(form).getAllByDisplayValue(/^(\d{4}-\d{2}-\d{2})?$/) as HTMLInputElement[];
      fireEvent.change(a, { target: { value: from } });
      fireEvent.change(b, { target: { value: last } });
      fireEvent.submit(form);
    };
    apply(back(13));
    await waitFor(() => expect(chartRows()).toHaveLength(14));
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    apply(back(6));
    const r2 = { from: back(6), to: last };
    await waitFor(() => expect(chartRows()).toHaveLength(7));
    expect(api.getMetricPeriods).toHaveBeenCalledWith("search", "custom", { range: r2 });
    expect(api.getChartMarkers).toHaveBeenLastCalledWith("custom", r2);
    await waitFor(() => expect(api.getTrafficSources).toHaveBeenLastCalledWith(28, { range: r2, source: "all" }));
  });

  it("«Что изменилось» перезапрашивается при смене своих дат", async () => {
    const api = show();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    const last = demoPeriods(st(), "search", "28").current!.to;
    const back = (n: number) => new Date(Date.parse(`${last}T00:00:00Z`) - n * 86_400_000).toISOString().slice(0, 10);
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    const apply = (from: string, to = last) => {
      const form = screen.getByRole("form", { name: "Свои даты" });
      const [a, b] = within(form).getAllByDisplayValue(/^(\d{4}-\d{2}-\d{2})?$/) as HTMLInputElement[];
      fireEvent.change(a, { target: { value: from } });
      fireEvent.change(b, { target: { value: to } });
      fireEvent.submit(form);
    };
    apply(back(13));
    await waitFor(() => expect(api.getInsights).toHaveBeenLastCalledWith("custom", { from: back(13), to: last }));
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    apply(back(6));
    await waitFor(() => expect(api.getInsights).toHaveBeenLastCalledWith("custom", { from: back(6), to: last }));
    // Х2 «сломай»: меняется только конечная дата, блок тоже перезапрашивается
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    apply(back(6), back(1));
    await waitFor(() => expect(api.getInsights).toHaveBeenLastCalledWith("custom", { from: back(6), to: back(1) }));
  });

  it("«Свои даты» без выбранных дат: показан прежний период (90 дней) и это сказано", async () => {
    const api = show();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(api.getMetricPeriods).toHaveBeenCalledWith("search", "90", undefined));
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    expect(screen.getByRole("form", { name: "Свои даты" })).toBeTruthy();
    expect(api.getMetricPeriods.mock.calls.at(-1)![1]).toBe("90");
  });

  it("смена системы перезапрашивает источники визитов с source= и на «Обзоре», и на вкладке источников", async () => {
    const api = show();
    await waitFor(() => expect(api.getTrafficSources).toHaveBeenCalledWith(28, { range: undefined, source: "all" }));
    fireEvent.click(screen.getByRole("button", { name: "Яндекс" }));
    await waitFor(() => expect(api.getTrafficSources).toHaveBeenLastCalledWith(28, { range: undefined, source: "yandex" }));
    fireEvent.click(screen.getByRole("tab", { name: "Сравнить визиты" }));
    fireEvent.click(screen.getByRole("button", { name: "Все системы" }));
    await waitFor(() => expect(api.getTrafficSources).toHaveBeenLastCalledWith(28, { range: undefined, source: "all" }));
    fireEvent.click(screen.getByRole("button", { name: "Яндекс" }));
    await waitFor(() => expect(api.getTrafficSources).toHaveBeenLastCalledWith(28, { range: undefined, source: "yandex" }));
  });

  it("при «Google» под «Материалами Echo AI» плиток Яндекса нет, даже если его числа по статьям есть", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] } as unknown as Connection;
    const state = st({ google });
    const base = demoPeriods(state, "search", "28");
    const echo: MetricPeriods = { ...base, scope: { key: "echo", supported: true, reason: null, text: null, basis: "yandex_webmaster_queries_by_page", unsupported_metrics: [], articles: 3, not_covered: 0, data_from: null } };
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p, o) => (s === "search" && o?.scope === "echo" ? echo : demoPeriods(state, s, p))) } });
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    await waitFor(() => expect(document.querySelector('[data-source="search"][data-scope="echo"]')).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Google" }));
    await waitFor(() => expect(document.querySelector('[data-source="search"][data-scope="echo"]')).toBeNull());
    expect(notes()).not.toMatch(/Яндекс Вебмастер/);
  });

  it("у каждой статьи есть день вне охвата Яндекса: итог «нет данных», а не 0; дни остаются на графике", async () => {
    const state = st();
    const base = demoPeriods(state, "search", "28");
    const zero = { ...base.current!, values: { impressions: 0, clicks: 0, ctr: null, avg_position: null } };
    const echo: MetricPeriods = { ...base, current: zero, scope: { key: "echo", supported: true, reason: null, text: null, basis: "yandex_webmaster_queries_by_page", unsupported_metrics: [], articles: 5, not_covered: 5, data_from: null } };
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p, o) => (s === "search" && o?.scope === "echo" ? echo : demoPeriods(state, s, p))) } });
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    const t = () => document.querySelector('[data-source="search"][data-metric="impressions"][data-scope="echo"] .kpi-val')?.textContent;
    await waitFor(() => expect(t()).toBe("нет данных"));
    expect(notes()).toMatch(/у каждой из 5 статей есть хотя бы один окончательный день периода/);
    expect(notes()).not.toMatch(/последний/);
    expect(chartRows().length).toBeGreaterThan(0);
  });

  it("блока «С момента подключения» нет при «С начала работы», даже если сервер прислал срез", async () => {
    const state = st();
    const api = show({ state, api: { getMetricPeriods: vi.fn(async (s, p) => ({ ...demoPeriods(state, s, p === "start" ? "28" : p), period: p })) } });
    const base = () => screen.queryByRole("region", { name: "Сравнение с исходным срезом" });
    await waitFor(() => expect(base()).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "С начала работы" }));
    await waitFor(() => expect(api.getMetricPeriods).toHaveBeenCalledWith("search", "start", undefined));
    await waitFor(() => expect(base()).toBeNull());
  });

  it("позиция в сравнении со срезом сравнивается с порогом показов: при достаточных показах это не «мало показов»", async () => {
    show();
    const row = () => document.querySelector('[data-baseline="search"] [data-metric="avg_position"]');
    await waitFor(() => expect(row()).toBeTruthy());
    expect(row()!.textContent).not.toMatch(/мало показов/);
  });

  it("проверка своих дат как у сервера: не в будущем, не длиннее 366 дней", () => {
    expect(rangeError("2026-01-01", "2026-12-19", "2026-12-18")).toMatch(/сегодняшнего/);
    expect(rangeError("2026-12-18", "2026-12-18", "2026-12-18")).toBeNull();
    expect(rangeError("2025-12-18", "2026-12-18", "2026-12-18")).toBeNull(); // 366 дней
    expect(rangeError("2025-12-17", "2026-12-18", "2026-12-18")).toMatch(/366/); // 367
    expect(rangeError("2026-12-10", "2026-12-01", "2026-12-18")).toMatch(/Первая дата позже/);
  });

  it("форма своих дат без встроенной проверки браузера: свои тексты ошибок и aria-invalid", async () => {
    show();
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    const form = screen.getByRole("form", { name: "Свои даты" }) as HTMLFormElement;
    expect(form.noValidate).toBe(true);
    fireEvent.submit(form);
    const [a] = within(form).getAllByDisplayValue("") as HTMLInputElement[];
    expect(a.getAttribute("aria-invalid")).toBe("true");
    expect(a.getAttribute("aria-describedby")).toBe("v10-range-err");
    expect(document.getElementById("v10-range-err")!.textContent).toMatch(/Укажите обе даты/);
  });

  it("пока идут числа Яндекса по статьям, под фильтром групп видна загрузка", async () => {
    const state = st();
    show({ state, api: { getMetricPeriods: vi.fn((s, p, o) => (s === "search" && o?.scope === "echo" ? new Promise(() => {}) : Promise.resolve(demoPeriods(state, s, p)))) } });
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    await waitFor(() => expect(screen.getByRole("status", { name: "Загружаем числа Яндекса по статьям" })).toBeTruthy());
  });

  it("отметок больше, чем отдал сервер (truncated): под графиком сказано, что показаны не все", async () => {
    const state = st();
    const days = demoPeriods(state, "search", "28").days!;
    show({ state, api: { getChartMarkers: vi.fn(async () => ({ status: "ok", reason: null, from: days[0].day, to: days[27].day, truncated: true, markers: [] })) } });
    await waitFor(() => expect(within(chart()).getByText(/показаны не все/)).toBeTruthy());
  });

  it("отметки графика с сервера: выход статьи и правка ведут на статью, вне периода не показываются", async () => {
    const state = st();
    const days = demoPeriods(state, "search", "28").days!;
    const mk = (kind: "publication" | "optimization", id: string, title: string, day: string, field: "title" | "excerpt" | null = null) => ({ kind, day, title, url: null, article_id: id, field });
    const api = show({ state, api: { getChartMarkers: vi.fn(async () => ({ status: "ok", reason: null, from: days[0].day, to: days[27].day, truncated: false, markers: [
      mk("publication", "a1", "Статья о сметах", days[10].day),
      mk("optimization", "a2", "Чек-лист", days[12].day, "title"),
      mk("publication", "a4", "Давняя статья", "2020-01-01"),
    ] })) } });
    const link = await screen.findByRole("link", { name: "Вышла статья: Статья о сметах" });
    expect(link.getAttribute("href")).toBe("/articles/a1");
    expect(screen.getByRole("link", { name: "Правка заголовка: Чек-лист" }).getAttribute("href")).toBe("/articles/a2");
    expect(screen.queryByRole("link", { name: /Давняя статья/ })).toBeNull();
    expect(chart().querySelector('[data-kind="optimization"]')).toBeTruthy();
    expect(within(chart()).getByText("Правки")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(api.getChartMarkers).toHaveBeenLastCalledWith("90", undefined));
  });

  it("неполный период: дату начала говорит сама плитка, строки о том же нет; дни с числами на графике; пропуск не ноль", async () => {
    const state = st();
    const short = (p: MetricPeriod): MetricPeriods => {
      const base = demoPeriods(state, "goals", p);
      const days = (base.days ?? []).map((d, i) => (i < 10 ? { day: d.day, state: "empty" as const, values: null } : d));
      return { ...base, status: "no_data", reason: "history_short", data_from: days[10].day, current: null, previous: null, changes: null, days };
    };
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p) => (s === "goals" ? short(p) : demoPeriods(state, s, p))) } });
    await waitFor(() => expect(tile("goals", "visits_no_robots")).toBeTruthy());
    expect(notes()).not.toMatch(/Метрика:/);
    const since = short("28");
    const sum = since.days!.slice(10).reduce((a, d) => a + d.values!.visits_no_robots!, 0);
    expect(val("goals", "visits_no_robots")!.replace(/\s/g, "")).toBe(String(sum));
    expect(tile("goals", "visits_no_robots")!.textContent).toContain(`с ${since.data_from!.split("-").reverse().join(".")}`);
    fireEvent.click(tile("goals", "visits_no_robots")!);
    await waitFor(() => expect(within(chart()).getByRole("heading").textContent).toBe("Визиты людей по дням"));
    const cells = [...chartRows()].map((tr) => tr.querySelector("td")!.textContent);
    expect(cells).toHaveLength(28);
    expect(cells.slice(0, 10).every((c) => c === "нет данных")).toBe(true);
    expect(cells.slice(10).every((c) => c !== "нет данных")).toBe(true);
    expect(cells).not.toContain("0");
  });

  it("сбой источника не роняет соседей, повтор работает", async () => {
    const state = st();
    const fn = vi.fn().mockImplementation(async (s, p) => { if (s === "search") throw new ApiRequestError("boom", 500); return demoPeriods(state, s, p); });
    show({ state, api: { getMetricPeriods: fn } });
    await waitFor(() => expect(screen.getByText("Часть чисел не загрузилась")).toBeTruthy());
    await waitFor(() => expect(val("goals", "visits_no_robots")).toBeTruthy());
    expect(tile("search", "clicks")!.textContent).toMatch(/не загрузилось/);
    fn.mockImplementation(async (s, p) => demoPeriods(state, s, p));
    fireEvent.click(screen.getByRole("button", { name: /Повторить/ }));
    await waitFor(() => expect(val("search", "clicks")).not.toBe("нет данных"));
  });

  it("позиция сравнивается только при 50 показах в обоих периодах; процент на малой базе не показывается", async () => {
    const state = st();
    const small = (s: string, p: MetricPeriod): MetricPeriods => {
      const d = demoPeriods(state, s as never, p);
      if (s !== "search") return d;
      return {
        ...d,
        current: { ...d.current!, values: { impressions: 40, clicks: 4, avg_position: 7.5 } },
        previous: { ...d.previous!, values: { impressions: 60, clicks: 1, avg_position: 9 } },
        changes: { impressions: { delta: -20, pct: -33.3 }, clicks: { delta: 3, pct: 300 }, avg_position: { delta: -1.5, pct: null } },
      };
    };
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p) => small(s, p)) } });
    await waitFor(() => expect(val("search", "clicks")).toBe("4"));
    expect(delta("search", "avg_position")).toMatch(/мало показов/);
    expect(delta("search", "clicks")).toMatch(/^было 1/);
    expect(delta("search", "impressions")).toMatch(/^было 60/);
    for (const k of ["avg_position", "clicks", "impressions"]) expect(tile("search", k)!.querySelector(".delta")!.getAttribute("data-trend")).toBe("neutral");
    expect(tile("search", "clicks")!.textContent).not.toMatch(/300/);
  });

  it("доли с сервера в процентах (round(part*100/whole, 1)): «25,7%» и «0,7%», у остальных 100 минус доля", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] } as unknown as Connection;
    const state = st({ google });
    const server = (p: MetricPeriod) => {
      const c = demoContribution(state, p);
      return {
        ...c,
        metrika: { ...c.metrika!, values: { visits: 257, leads: 7 }, site: { visits: 1000, leads: 1000 }, share: { visits: 25.7, leads: 0.7 } },
      };
    };
    show({ state, api: { getArticlesContribution: vi.fn(async (p) => server(p)) } });
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    await waitFor(() => expect(val("metrika", "visits")).toBe("257"));
    expect(tile("metrika", "visits")!.textContent).toContain("25,7% от 1\u00a0000 визитов из поиска");
    expect(tile("metrika", "leads")!.textContent).toContain("0,7% от 1\u00a0000 заявок из поиска");
    fireEvent.click(screen.getByRole("button", { name: "Остальные страницы" }));
    await waitFor(() => expect(val("metrika", "visits")).toBe("743"));
    expect(tile("metrika", "visits")!.textContent).toContain("74,3% от 1\u00a0000");
    expect(tile("metrika", "leads")!.textContent).toContain("99,3% от 1\u00a0000");
  });

  it("причины сервера по источнику: Google и Яндекс своими словами, ссылка на «Подключения»", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] } as unknown as Connection;
    const state = st({ google });
    const closed = (src: string, reason: string) => ({ source: src, status: "no_data" as const, reason, from: null, to: null, fetched_at: null, stale: null, articles: null, values: {}, site: {}, share: {} });
    const body = (p: MetricPeriod, g: string, m: string) => ({ ...demoContribution(state, p), google_search: closed("Google Search Console", g), metrika: closed("Яндекс Метрика", m), top: [] });
    const cases: [string, string, RegExp, RegExp][] = [
      ["not_connected", "not_connected", /Google Search Console: Google не подключен/, /Яндекс Метрика: Яндекс не подключен/],
      ["no_permission", "counter_not_selected", /Нет права читать Search Console/, /Счетчик Метрики не выбран/],
      ["no_site", "action_required", /Сайт в Search Console не выбран/, /Нужно заново войти в Яндекс/],
      ["action_required", "site_missing", /Нужно заново войти в Google/, /Адрес сайта не указан/],
    ];
    for (const [g, m, gre, mre] of cases) {
      cleanup();
      show({ state, api: { getArticlesContribution: vi.fn(async (p) => body(p, g, m)) } });
      fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
      await waitFor(() => expect(notes()).toMatch(gre));
      expect(notes()).toMatch(mre);
      expect(notes()).not.toMatch(/Данных пока нет/);
      expect(screen.getAllByRole("link", { name: "Открыть «Подключения»" }).length).toBeGreaterThan(0);
    }
  });

  it("лучшие статьи: столбцы по выбранной системе; при «Остальных страницах» сказано, что таблица про статьи", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] } as unknown as Connection;
    show({ state: st({ google }) });
    const top = () => screen.getByRole("region", { name: "Лучшие статьи Echo AI" });
    const heads = () => [...top().querySelectorAll("thead th")].map((th) => th.textContent?.replace(/[↑↓↕]/g, "").trim());
    await waitFor(() => expect(top().querySelector("table")).toBeTruthy());
    expect(heads()).toEqual(["Статья", "Вышла", "Показы в Google", "Переходы из Google", "Визиты из поиска", "Заявки"]);
    fireEvent.click(screen.getByRole("button", { name: "Google" }));
    await waitFor(() => expect(heads()).toEqual(["Статья", "Вышла", "Показы в Google", "Переходы из Google"]));
    expect(top().querySelector("td")!.getAttribute("data-label")).toBe("Вышла");
    fireEvent.click(screen.getByRole("button", { name: "Яндекс" }));
    await waitFor(() => expect(top().querySelector("table")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Все системы" }));
    await waitFor(() => expect(heads()).toEqual(["Статья", "Вышла", "Показы в Google", "Переходы из Google", "Визиты из поиска", "Заявки"]));
    fireEvent.click(screen.getByRole("button", { name: "Остальные страницы" }));
    await waitFor(() => expect(top().querySelector('[data-role="scope-note"]')!.textContent).toMatch(/только статьи Echo AI/));
  });

  it("«Материалы Echo AI» за свои даты: суммы дней; недостающие дни названы словами, не ноль; дни до первой статьи", async () => {
    const state = st();
    let mode: "ok" | "missing" | "not_final" = "ok";
    const contrib = vi.fn(async (p: AnalyticsPeriod, r?: DateRange) => {
      const c = demoContribution(state, p, r);
      if (p !== "custom") return c;
      if (mode === "ok") return { ...c, data_from: r!.from, data_to: r!.to };
      if (mode === "not_final") return { ...c, status: "no_data" as const, reason: "range_not_final", metrika: null, google_search: null, top: [] };
      const miss = { ...c.metrika!, status: "no_data" as const, reason: "days_missing", values: {}, site: {}, share: {}, days_missing: 2 };
      return { ...c, status: "no_data" as const, reason: "days_missing", metrika: miss, google_search: { ...miss, source: "Google Search Console" }, top: [] };
    });
    const api = show({ state, api: { getArticlesContribution: contrib } });
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    const last = demoPeriods(st(), "search", "28").current!.to;
    const first = new Date(Date.parse(`${last}T00:00:00Z`) - 13 * 86_400_000).toISOString().slice(0, 10);
    const form = screen.getByRole("form", { name: "Свои даты" });
    const [a, b] = within(form).getAllByDisplayValue("") as HTMLInputElement[];
    fireEvent.change(a, { target: { value: first } });
    fireEvent.change(b, { target: { value: last } });
    fireEvent.submit(form);
    await waitFor(() => expect(api.getArticlesContribution).toHaveBeenLastCalledWith("custom", { from: first, to: last }));
    await waitFor(() => expect(val("metrika", "visits")).toBeTruthy());
    expect(notes()).not.toMatch(/для своего диапазона/);
    expect(notes()).toMatch(/со дня выхода первой статьи/);
    expect(notes()).toMatch(/данные последних дней сервисы еще уточняют/);
    mode = "missing";
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    const nextForm = screen.getByRole("form", { name: "Свои даты" });
    const nextFrom = nextForm.querySelector("input")!;
    fireEvent.change(nextFrom, { target: { value: new Date(Date.parse(`${last}T00:00:00Z`) - 6 * 86_400_000).toISOString().slice(0, 10) } });
    fireEvent.submit(nextForm);
    await waitFor(() => expect(notes()).toMatch(/еще собираются по дням/));
    expect(val("metrika", "visits")).toBeNull();
    // весь диапазон в последних днях: честная причина, а не «добавятся в ближайшие запуски»
    mode = "not_final";
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    const finalForm = screen.getByRole("form", { name: "Свои даты" });
    fireEvent.change(finalForm.querySelector("input")!, { target: { value: new Date(Date.parse(`${last}T00:00:00Z`) - 1 * 86_400_000).toISOString().slice(0, 10) } });
    fireEvent.submit(finalForm);
    await waitFor(() => expect(notes()).toMatch(/последних трех дней сервисы еще уточняют/));
  });

  it("вклад статей перезапрашивается при смене периода", async () => {
    const api = show();
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    await waitFor(() => expect(api.getArticlesContribution).toHaveBeenCalledWith("28", undefined));
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(api.getArticlesContribution).toHaveBeenLastCalledWith("90", undefined));
  });

  it("«Откуда пришли» на Обзоре: 90 дней запрашивают 90; при материалах Echo AI не поддерживается словами; «С начала» с пометкой", async () => {
    const api = show();
    const mini = () => screen.getByRole("region", { name: "Откуда пришли" });
    await waitFor(() => expect(api.getTrafficSources).toHaveBeenCalledWith(28, { range: undefined, source: "all" }));
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(api.getTrafficSources).toHaveBeenLastCalledWith(90, { range: undefined, source: "all" }));
    fireEvent.click(screen.getByRole("button", { name: "С начала работы" }));
    await waitFor(() => expect(within(mini()).getByRole("note").textContent).toMatch(/показаны 28 дней/));
    expect(api.getTrafficSources).toHaveBeenLastCalledWith(28, { range: undefined, source: "all" });
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    await waitFor(() => expect(mini().querySelector('[data-role="unsupported"]')!.textContent).toMatch(/только для всего сайта/));
  });

  it("неполный период: плитка без дней остается на месте с «нет данных», источник не схлопывается", async () => {
    const state = st();
    const part = (p: MetricPeriod): MetricPeriods => {
      const base = demoPeriods(state, "goals", p);
      const days = (base.days ?? []).map((d) => (d.values ? { ...d, values: { ...d.values, leads: null } } : d));
      return { ...base, status: "no_data", reason: "history_short", data_from: days[10].day, current: null, previous: null, changes: null, days };
    };
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p) => (s === "goals" ? part(p) : demoPeriods(state, s, p))) } });
    await waitFor(() => expect(tile("goals", "visits_no_robots")).toBeTruthy());
    expect(val("goals", "leads")).toBe("нет данных");
    expect(document.querySelector('[data-source="goals"][data-blocked]')).toBeNull();
    // у одной плитки дней нет: причину говорит строка под плитками
    expect(notes()).toMatch(/Яндекс Метрика: Числа есть только с/);
  });

  it("числа начались внутри периода: на плитке их сумма с датой начала, день виден на графике", async () => {
    const state = st();
    const base = demoPeriods(state, "goals", "28");
    const days = (base.days ?? []).map((d, i, a) => i === a.length - 1
      ? { ...d, state: "ok" as const, values: { visits_no_robots: 26 } }
      : { ...d, state: "empty" as const, values: null });
    const last = days[days.length - 1].day;
    const [year, month, date] = last.split("-");
    const partial: MetricPeriods = { ...base, status: "no_data", reason: "history_short",
      data_from: last, current: null, previous: null, changes: null, days };
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p) => s === "goals" ? partial : demoPeriods(state, s, p)) } });
    await waitFor(() => expect(tile("goals", "visits_no_robots")).toBeTruthy());
    expect(document.body.textContent).not.toMatch(/доступные дни/);
    fireEvent.click(tile("goals", "visits_no_robots")!);
    expect(within(chart()).getByRole("heading").textContent).toBe("Визиты людей по дням");
    expect(val("goals", "visits_no_robots")).toBe("26");
    expect(tile("goals", "visits_no_robots")!.textContent).toContain(`с ${date}.${month}.${year}`);
    expect(chart().querySelector('[data-role="single-point"]')?.textContent).toContain(`${date}.${month}: Визиты людей — 26`);
    fireEvent.focus(chart().querySelector("svg")!);
    expect(within(chart()).getByRole("status").textContent).toContain("Визиты людей: 26");
  });

  it("источники: период 90 дней запрашивает 90 дней", async () => {
    const api = show({ path: "/analytics?tab=sources" });
    await screen.findByText("Все источники");
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(api.getTrafficSources).toHaveBeenLastCalledWith(90, { range: undefined, source: "all" }));
    expect(api.getTrafficSources).toHaveBeenCalledWith(28, { range: undefined, source: "all" });
  });

  it("источники при выборе Google: только строка поиска Google, без итога и строк Яндекса", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] } as unknown as Connection;
    show({ state: st({ google }), path: "/analytics?tab=sources" });
    await screen.findByText("Все источники");
    fireEvent.click(screen.getByRole("button", { name: "Google" }));
    await waitFor(() => expect(screen.queryByText("Все источники")).toBeNull());
    expect([...document.querySelectorAll("tr[data-row]")].map((r) => r.getAttribute("data-row"))).toEqual(["search_google"]);
    expect(screen.getByText(/Только визиты из поиска Google по Метрике/)).toBeTruthy();
  });

  it("«Что изменилось» после показателей и графика; при «Материалы Echo AI» его нет (числа всего сайта)", async () => {
    show();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    const panel = document.getElementById("an-panel")!;
    const summary = panel.querySelector(".wc")!;
    await waitFor(() => expect(summary.textContent).toMatch(/Заметных изменений нет, делать ничего не нужно/));
    const tiles = panel.querySelector('[data-source="search"]')!;
    expect(tiles.compareDocumentPosition(summary) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    await waitFor(() => expect(panel.querySelector('[data-role="wc-note"]')!.textContent).toMatch(/считается по всему сайту/));
    expect(screen.queryByRole("region", { name: "Что изменилось и что делать" })).toBeNull();
  });

  it("«Что изменилось» идет за переключателем системы: при «Яндекс» строк Google нет", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] } as unknown as Connection;
    const state = st({ google });
    const base = demoInsights(state, "28");
    const both = { ...base, changes: [
      { ...base.changes[0], system: "yandex", label: "Строка Яндекса", text: "Строка Яндекса", trend: "up" },
      { ...base.changes[0], system: "google", label: "Строка Google", text: "Строка Google", trend: "up" },
    ] };
    show({ state, api: { getInsights: vi.fn(async () => both) } });
    const wc = await screen.findByRole("region", { name: "Что изменилось и что делать" });
    await waitFor(() => expect(wc.textContent).toMatch(/Строка Google/));
    fireEvent.click(screen.getByRole("button", { name: "Яндекс" }));
    await waitFor(() => expect(wc.textContent).not.toMatch(/Строка Google/));
    expect(wc.textContent).toMatch(/Строка Яндекса/);
  });

  it("страницы и статьи: последний день «7 дней» еще не собран, показаны семь дней по последний собранный", async () => {
    const api = show({ path: "/analytics?tab=pages" });
    await waitFor(() => expect(document.querySelector('[data-role="site-pages"]')).toBeTruthy());
    const end = weekEnd();
    const before = (n: number) => new Date(Date.parse(`${end}T00:00:00Z`) - n * 86400_000).toISOString().slice(0, 10);
    const known = { from: before(100), to: before(1) };
    api.getSitePages.mockImplementation(async (p, r) => (r && r.to > known.to
      ? { ...demoSitePages(st(), "28"), status: "no_data", reason: "incomplete_window", total: null, range: null, days: known }
      : { ...demoSitePages(st(), "28"), period: p, range: r ?? null }));
    fireEvent.click(screen.getByRole("button", { name: "7 дней" }));
    await waitFor(() => expect(document.querySelector('[data-role="week-late"]')!.textContent).toBe(`Страницы за ${fmtDate(end)} еще не собраны: здесь показаны 7 дней по ${fmtDate(before(1))}.`));
    expect(api.getSitePages).toHaveBeenLastCalledWith("custom", { from: before(7), to: before(1) });
    // те же даты, выбранные вручную, не подменяются: сказано, какие дни есть
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    const [from, to] = within(screen.getByRole("form", { name: "Свои даты" })).getAllByDisplayValue("") as HTMLInputElement[];
    fireEvent.change(from, { target: { value: before(6) } });
    fireEvent.change(to, { target: { value: end } });
    fireEvent.submit(screen.getByRole("form", { name: "Свои даты" }));
    expect(await screen.findByText(/собраны не за каждый день/)).toBeTruthy();
    expect(document.querySelector('[data-role="week-late"]')).toBeNull();
  });

  it("страницы и статьи: только период, переключателя системы нет; 7 дней и свои даты уходят на сервер (Issue #760)", async () => {
    const api = show({ path: "/analytics?tab=pages" });
    expect(screen.getByRole("group", { name: "Период" })).toBeTruthy();
    expect(screen.queryByRole("group", { name: "Система" })).toBeNull();
    expect(screen.queryByRole("group", { name: "Страницы" })).toBeNull();
    await waitFor(() => expect(api.getSitePages).toHaveBeenCalledWith("28"));
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(api.getSitePages).toHaveBeenLastCalledWith("90"));
    fireEvent.click(screen.getByRole("button", { name: "7 дней" }));
    await waitFor(() => expect(api.getSitePages).toHaveBeenLastCalledWith("custom", expect.objectContaining({ from: expect.any(String) })));
    const week = api.getSitePages.mock.calls.at(-1)![1]!;
    expect((Date.parse(week.to) - Date.parse(week.from)) / 86400_000).toBe(6);
    await waitFor(() => expect(document.querySelector('[data-role="site-pages"]')).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    const form = screen.getByRole("form", { name: "Свои даты" });
    const last = demoPeriods(st(), "search", "28").current!.to;
    const [from, to] = within(form).getAllByDisplayValue("") as HTMLInputElement[];
    fireEvent.change(from, { target: { value: last } });
    fireEvent.change(to, { target: { value: last } });
    fireEvent.submit(form);
    await waitFor(() => expect(api.getSitePages).toHaveBeenLastCalledWith("custom", { from: last, to: last }));
    await waitFor(() => expect(document.querySelector('[data-role="site-pages"] p')!.textContent).toContain(`Период: ${fmtDate(last)} - ${fmtDate(last)}`));
    // даты раньше собранных: чисел нет, сказано, какие дни есть
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    const again = within(screen.getByRole("form", { name: "Свои даты" })).getAllByDisplayValue(last) as HTMLInputElement[];
    fireEvent.change(again[0], { target: { value: "2020-01-01" } });
    fireEvent.change(again[1], { target: { value: "2020-01-05" } });
    fireEvent.submit(screen.getByRole("form", { name: "Свои даты" }));
    expect(await screen.findByText(/страницы собраны не за каждый день.*Сейчас есть дни/)).toBeTruthy();
    expect(document.querySelector('[data-role="site-pages"]')).toBeNull();
  });

  it("вкладка из ?tab= открывается", async () => {
    show({ path: "/analytics?tab=sources" });
    expect(screen.getByRole("tab", { name: "Сравнить визиты" }).getAttribute("aria-selected")).toBe("true");
    expect(await screen.findByText("Все источники")).toBeTruthy();
    expect(screen.getByText("Нейросети по системам", { exact: false })).toBeTruthy();
    expect(screen.getAllByText(/Заявка считается один раз, по источнику визита/)).toHaveLength(1);
    expect(screen.getAllByText(/Яндекс Метрика, визиты без роботов/)).toHaveLength(1);
    expect(screen.getAllByText(/Последний сбор:/)).toHaveLength(1);
    expect(screen.getAllByText(/Период для сравнения:/)).toHaveLength(1);
  });

  it("сбой getTrafficSources не роняет вкладку, повтор работает", async () => {
    const state = st();
    const fn = vi.fn().mockRejectedValueOnce(new ApiRequestError("boom", 500)).mockImplementation(async (d) => demoTrafficSources(state, d));
    show({ state, path: "/analytics?tab=sources", api: { getTrafficSources: fn } });
    expect(await screen.findByText("Не удалось загрузить источники и заявки")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Обзор" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Повторить/ }));
    expect(await screen.findByText("Все источники")).toBeTruthy();
  });

  it("источники: «с начала» недоступно, показаны 28 дней", async () => {
    const api = show({ path: "/analytics?tab=sources" });
    fireEvent.click(screen.getByRole("button", { name: "С начала работы" }));
    expect(screen.getByRole("note").textContent).toMatch(/недоступен/);
    await screen.findByText("Все источники");
    expect(api.getTrafficSources).toHaveBeenLastCalledWith(28, { range: undefined, source: "all" });
  });

  it("источники: нет визитов, причина словами и без таблицы", async () => {
    const state = st();
    const empty = { ...demoTrafficSources(state, 28), status: "no_data" as const, reason: "no_visits_yet", total: null, rows: [], ai: [], period: null };
    show({ path: "/analytics?tab=sources", api: { getTrafficSources: vi.fn(async () => empty) } });
    expect(await screen.findByText(/Визитов на сайте пока нет/)).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("обзор: неизвестную разбивку не называет отсутствием визитов", async () => {
    const data = demoTrafficSources(st(), 28);
    const missing = { ...data, rows: [], total: data.total ? { ...data.total, visits: null } : null };
    show({ api: { getTrafficSources: vi.fn(async () => missing) } });
    expect(await screen.findByText("Нет данных о распределении визитов по источникам.")).toBeTruthy();
    expect(screen.queryByText("За этот период визитов нет.")).toBeNull();
  });

  it("обзор: неподключенная Метрика предлагает открыть подключения", async () => {
    const data = demoTrafficSources(st(), 28);
    const blocked = { ...data, status: "not_connected" as const, reason: null, total: null, rows: [] };
    show({ api: { getTrafficSources: vi.fn(async () => blocked) } });
    const region = await screen.findByRole("region", { name: "Откуда пришли" });
    await waitFor(() => expect(within(region).getByRole("link", { name: "Открыть «Подключения»" }).getAttribute("href")).toBe("/connect"));
  });

  it("клиент без сайта: Обзор без чисел, причина одной строкой сверху", async () => {
    show({ state: st({ site: null }) });
    expect(await screen.findByText("Чисел пока нет")).toBeTruthy();
    expect(screen.getAllByText(/Адрес сайта не указан/)).toHaveLength(1);
    expect(document.querySelectorAll(".kpi-val")).toHaveLength(0);
  });

  describe("сотрудник ведет сайт, клиент смотрит: чисел нет", () => {
    const closedAs = (reason: (s: string) => string, days = false) => vi.fn(async (s: Parameters<Api["getMetricPeriods"]>[0], p: MetricPeriod) => {
      const base = demoPeriods(st(), s, p);
      return { ...base, status: "no_data", reason: reason(s), current: null, previous: null, changes: null, days: days ? base.days : [], previous_days: [] } as MetricPeriods;
    });
    function seat(getMetricPeriods: unknown) {
      const who = { user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true }, client: { id: "c", name: "ВентПром", slug: "v" }, platform_role: "client", membership_role: "member", decides: true, admin_sections: [], connections: [] } as unknown as Me;
      const state = st();
      const api = {
        me: vi.fn().mockResolvedValue(who), getMetricPeriods, getSearchSplit: vi.fn(async () => ({ yandex: null, google: null })), getFreshNumbers: vi.fn(async () => demoFresh(state)),
        getTrafficSources: vi.fn(async (d, o) => demoTrafficSources(state, d, o)), getChartMarkers: vi.fn(async (p, r) => demoMarkers(state, p, r)),
        getInsights: vi.fn(async (p: AnalyticsPeriod, r?: DateRange) => demoInsights(state, p, r)), getArticlesContribution: vi.fn(async () => null),
      };
      render(
        <MemoryRouter initialEntries={["/analytics"]}>
          <ApiProvider api={api as unknown as Api}>
            <SessionProvider>
              <WhenReady />
            </SessionProvider>
          </ApiProvider>
        </MemoryRouter>,
      );
    }

    it("причина одна: сказана один раз вместо блоков", async () => {
      seat(closedAs(() => "not_collected_yet"));
      expect(await screen.findByText("Чисел пока нет")).toBeTruthy();
      expect(document.querySelectorAll(".kpi-val")).toHaveLength(0);
    });

    it.each([
      ["причины разные", closedAs((s) => (s === "goals" ? "not_collected_yet" : "host_not_selected"))],
      ["период неполный, но дни с числами есть", closedAs(() => "history_short", true)],
    ])("%s: плитки и блоки остаются", async (_name, get) => {
      seat(get);
      await waitFor(() => expect(document.querySelector('[data-source="search"]')).toBeTruthy());
      await new Promise((r) => setTimeout(r, 30));
      expect(screen.queryByText("Чисел пока нет")).toBeNull();
    });
  });

  it("индексация: карточка и график", async () => {
    show({ path: "/analytics?tab=indexing" });
    expect(await screen.findByText("Сколько страниц и статей в поиске")).toBeTruthy();
    await waitFor(() => expect(screen.getByRole("img", { name: /Страницы сайта и статьи в поиске/ })).toBeTruthy());
    expect(screen.getByText(/состояние на этот день/)).toBeTruthy();
  });

  it("страницы и статьи: существующие страницы сайта и статьи Echo AI отдельно, результаты статей ниже", async () => {
    const api = show({ path: "/analytics?tab=pages" });
    await waitFor(() => expect(document.querySelector('[data-role="site-pages"]')).toBeTruthy());
    expect(api.getSitePages).toHaveBeenCalledWith("28");
    const groups = [...document.querySelectorAll("[data-group]")].map((e) => e.getAttribute("data-group"));
    expect(groups).toContain("blog");
    expect(document.querySelector('tr[data-row="/blog/kak-vybrat-crm"]')!.getAttribute("data-group")).toBe("blog");
    expect(document.querySelector('tr[data-row="/blog/integraciya-s-telefoniej"]')!.getAttribute("data-group")).toBe("echo");
    expect(screen.getByText("Как выбрать CRM для отдела продаж")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /^Статьи Echo AI/ }));
    expect(document.querySelectorAll("tbody tr[data-row]").length).toBe(2);
    expect(document.querySelector('tr[data-row="/ceny"]')).toBeNull();
    expect(await screen.findByText("Пока ничего не вышло")).toBeTruthy(); // результаты статей после выхода
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(api.getSitePages).toHaveBeenLastCalledWith("90"));
  });

  it("страницы и статьи: «с начала работы» без даты начала сказано словами", async () => {
    show({ path: "/analytics?tab=pages" });
    await waitFor(() => expect(document.querySelector('[data-role="site-pages"]')).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "С начала работы" }));
    expect(await screen.findByText(/Дата начала работы неизвестна/)).toBeTruthy();
  });

  it("страницы и статьи: сбой загрузки не роняет вкладку, повтор работает", async () => {
    const state = st();
    const fn = vi.fn().mockRejectedValueOnce(new ApiRequestError("boom", 500)).mockImplementation(async (p) => demoSitePages(state, p));
    show({ state, path: "/analytics?tab=pages", api: { getSitePages: fn } });
    fireEvent.click(await screen.findByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(document.querySelector('[data-role="site-pages"]')).toBeTruthy());
  });

  it("страницы и статьи: без счетчика нет таблицы и есть путь в «Подключения»", async () => {
    show({ state: st({ connection: "revoked" }), path: "/analytics?tab=pages" });
    expect(await screen.findByText("Нет данных о страницах сайта")).toBeTruthy();
    expect(document.querySelector("tbody tr[data-row]")).toBeNull();
  });
});

// как в приложении: экран монтируется только после ответа /api/me (RequireAuth)
function WhenReady() {
  return useSession().state.status === "ready" ? <Analytics /> : null;
}

describe("Аналитика в режиме поддержки", () => {
  it("источники визитов и страницы сайта видны, результаты статей не запрашиваются (вне ALLOWED_GET), про Google сказано (Issue #761)", async () => {
    const who = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "c", name: "ВентПром", slug: "v" },
      platform_role: "admin",
      connections: [],
      support: { expires_at: new Date(Date.now() + 600_000).toISOString() },
    } as unknown as Me;
    const pages = vi.fn(async (p: MetricPeriod) => demoSitePages(st(), p));
    const state = st();
    const traffic = vi.fn(async (d, o) => demoTrafficSources(state, d, o));
    const api = { me: vi.fn().mockResolvedValue({ ...who, google_available: true }), getTrafficSources: traffic, getArticleWorks: vi.fn(), listPublishedResults: vi.fn(), getPostResults: vi.fn(), listPublished: vi.fn(), getSitePages: pages, getPageEdit: vi.fn(async () => demoPageEdit()) };
    for (const tab of ["sources", "pages"]) {
      const { unmount } = render(
        <MemoryRouter initialEntries={[`/analytics?tab=${tab}`]}>
          <ApiProvider api={api as unknown as Api}>
            <SessionProvider>
              <WhenReady />
            </SessionProvider>
          </ApiProvider>
        </MemoryRouter>,
      );
      if (tab === "sources") await screen.findByRole("columnheader", { name: "Источник" });
      else await screen.findByText("В режиме поддержки не показываются");
      expect(screen.getByText("Числа Google в режиме поддержки скрыты.")).toBeTruthy();
      unmount();
    }
    expect(traffic).toHaveBeenCalled(); // сервер открыл маршрут поддержке (решение 149, п. 7)
    expect(api.listPublishedResults).not.toHaveBeenCalled();
    expect(api.getPostResults).not.toHaveBeenCalled();
    expect(api.listPublished).not.toHaveBeenCalled();
    expect(pages).toHaveBeenCalled(); // страницы сайта это числа Метрики: поддержке видны (решение 872)
  });

  it("Google не предлагается и не подключен: строки про скрытые числа нет", async () => {
    const who = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "c", name: "ВентПром", slug: "v" }, platform_role: "admin", connections: [],
      support: { expires_at: new Date(Date.now() + 600_000).toISOString() },
    } as unknown as Me;
    const state = st();
    const api = { me: vi.fn().mockResolvedValue(who), getTrafficSources: vi.fn(async (d, o) => demoTrafficSources(state, d, o)) };
    render(
      <MemoryRouter initialEntries={["/analytics?tab=sources"]}>
        <ApiProvider api={api as unknown as Api}>
          <SessionProvider>
            <WhenReady />
          </SessionProvider>
        </ApiProvider>
      </MemoryRouter>,
    );
    await screen.findByRole("columnheader", { name: "Источник" });
    expect(screen.queryByText("Числа Google в режиме поддержки скрыты.")).toBeNull();
  });

  it.each([false, true])("обзор: адреса Google не запрашиваются (решение 110), Яндекс виден; чужой кабинет на чтение: %s", async (viewOnly) => {
    const who = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "c", name: "ВентПром", slug: "v" },
      platform_role: "admin",
      google_available: true,
      connections: [{ provider: "google", status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"], updated_at: null }],
      ...(viewOnly ? { view_only: true, membership_role: "member" } : { support: { expires_at: new Date(Date.now() + 600_000).toISOString() } }),
    } as unknown as Me;
    const state = st();
    const api = {
      me: vi.fn().mockResolvedValue(who),
      getTrafficSources: vi.fn().mockRejectedValue(new Error("нет")),
      getMetricPeriods: vi.fn(async (s, p) => demoPeriods(state, s, p)),
      getSearchSplit: vi.fn(async () => ({ yandex: null, google: null })), getFreshNumbers: vi.fn(async () => demoFresh(state)),
      getInsights: vi.fn(async (p: AnalyticsPeriod, r?: DateRange) => {
        const data = demoInsights(state, p, r);
        return { ...data, changes: [...data.changes, { code: "volume" as const, source: "google_search", system: "google" as const, metric: "clicks", label: "Google", now: 987654, before: 1, delta: 987653, pct: null, trend: "up" as const, text: "Google 987654", from: null, to: null }] };
      }),
      getMetricHistory: vi.fn(async (s, w) => demoSeries(state, s, w)),
      getArticlesContribution: vi.fn(async () => null),
      // отметки поддержке открыты (префикс /api/site/health): числа Google в них не участвуют
      getChartMarkers: vi.fn(async (p, r) => demoMarkers(state, p, r)),
    };
    render(
      <MemoryRouter initialEntries={["/analytics"]}>
        <ApiProvider api={api as unknown as Api}>
          <SessionProvider>
            <WhenReady />
          </SessionProvider>
        </ApiProvider>
      </MemoryRouter>,
    );
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    await screen.findByText("Заметных изменений нет, делать ничего не нужно.");
    expect(screen.queryByText("Google 987654")).toBeNull();
    expect(api.getMetricPeriods.mock.calls.map((c) => c[0]).filter((k) => String(k).startsWith("google"))).toEqual([]);
    // Google в переключателе выключен с причиной, разделение по материалам тоже
    fireEvent.click(screen.getByRole("button", { name: "Google" }));
    expect(screen.getByText("Числа Google видит только тот, кто ведет сайт.")).toBeTruthy();
    // строка про поддержку только в поддержке: в чужом кабинете на чтение ее нет
    expect(screen.queryByText("Числа Google в режиме поддержки скрыты.") === null).toBe(viewOnly);
    expect(api.getTrafficSources).toHaveBeenCalled(); // «Откуда пришли» открыто и поддержке (Issue #761)
    expect(screen.getByRole("button", { name: "Материалы Echo AI" }).getAttribute("aria-disabled") === "true").toBe(!viewOnly);
    expect(api.getMetricHistory.mock.calls.map((c) => c[0]).filter((k) => String(k).startsWith("google"))).toEqual([]);
  });
});

describe("Аналитика: сервер Google не предлагает", () => {
  it("плиток и ряда Google нет, переключателя систем нет, ряд Google не запрашивается", async () => {
    const who = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "c", name: "ВентПром", slug: "v" },
      platform_role: null,
      google_available: false,
      connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
    } as unknown as Me;
    const state = st();
    const api = {
      me: vi.fn().mockResolvedValue(who),
      getMetricPeriods: vi.fn(async (s, p) => demoPeriods(state, s, p)),
      getSearchSplit: vi.fn(async () => ({ yandex: null, google: null })), getFreshNumbers: vi.fn(async () => demoFresh(state)),
      getInsights: vi.fn(async (p: AnalyticsPeriod, r?: DateRange) => demoInsights(state, p, r)),
      getMetricHistory: vi.fn(async (s, w) => demoSeries(state, s, w)),
      getSiteHealth: vi.fn(async () => ({ generated_at: "2026-12-16T10:00:00Z", site: "https://example.ru", sources: [] })),
      getTrafficSources: vi.fn(async (d) => demoTrafficSources(state, d)),
      getArticlesContribution: vi.fn(async (p) => demoContribution(state, p)),
      getChartMarkers: vi.fn(async (p, r) => demoMarkers(state, p, r)),
      listPublished: vi.fn(async () => ({ site_host: null, items: [] })),
    };
    render(
      <MemoryRouter initialEntries={["/analytics"]}>
        <ApiProvider api={api as unknown as Api}>
          <SessionProvider>
            <WhenReady />
          </SessionProvider>
        </ApiProvider>
      </MemoryRouter>,
    );
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    expect(tile("google_search")).toBeNull();
    expect(tile("google_traffic")).toBeNull();
    expect(screen.queryByRole("group", { name: "Система" })).toBeNull();
    expect(screen.queryByText(/Google не подключен/)).toBeNull();
    expect(document.querySelector('a[href*="step=google"]')).toBeNull();
    expect(api.getMetricPeriods.mock.calls.map((c) => c[0])).not.toContain("google_search");
    expect(api.getMetricHistory.mock.calls.map((c) => c[0])).not.toContain("google_search");
  });
});

describe("Аналитика: GA4 только при выбранном ресурсе (решение 802)", () => {
  const who = (ga4: string | null) =>
    ({
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "c", name: "ВентПром", slug: "v" },
      platform_role: null,
      google_available: true,
      google_offered: ["gsc", "ga4"],
      site: { url: "https://example.ru", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null, gsc_site_url: "sc-domain:example.ru", ga4_property_id: ga4 },
      connections: [
        { provider: "yandex", status: "connected", scopes: [], updated_at: null },
        { provider: "google", status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly", "https://www.googleapis.com/auth/analytics.readonly"], updated_at: null },
      ],
    }) as unknown as Me;
  async function render802(ga4: string | null) {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly", "https://www.googleapis.com/auth/analytics.readonly"] } as unknown as Connection;
    const state = st({ google });
    const api = {
      me: vi.fn().mockResolvedValue(who(ga4)),
      getMetricPeriods: vi.fn(async (s, p) => demoPeriods(state, s, p)),
      getSearchSplit: vi.fn(async () => ({ yandex: null, google: null })), getFreshNumbers: vi.fn(async () => demoFresh(state)),
      getInsights: vi.fn(async (p: AnalyticsPeriod, r?: DateRange) => demoInsights(state, p, r)),
      getMetricHistory: vi.fn(async (s, w) => demoSeries(state, s, w)),
      getSiteHealth: vi.fn(async () => ({ generated_at: "2026-12-16T10:00:00Z", site: "https://example.ru", sources: [] })),
      getTrafficSources: vi.fn(async (d) => demoTrafficSources(state, d)),
      getArticlesContribution: vi.fn(async (p) => demoContribution(state, p)),
      getChartMarkers: vi.fn(async (p, r) => demoMarkers(state, p, r)),
      listPublished: vi.fn(async () => ({ site_host: null, items: [] })),
    };
    render(
      <MemoryRouter initialEntries={["/analytics"]}>
        <ApiProvider api={api as unknown as Api}>
          <SessionProvider>
            <WhenReady />
          </SessionProvider>
        </ApiProvider>
      </MemoryRouter>,
    );
    await waitFor(() => expect(tile("google_search")).toBeTruthy());
    return api;
  }
  it("право GA4 выдано, ресурс не выбран: плитки GA4 нет и ее числа не запрашиваются", async () => {
    const api = await render802(null);
    expect(tile("google_traffic")).toBeNull();
    expect(api.getMetricPeriods.mock.calls.map((c) => c[0])).not.toContain("google_traffic");
  });
  it("ресурс GA4 выбран: плитка GA4 есть", async () => {
    await render802("123456789");
    await waitFor(() => expect(tile("google_traffic")).toBeTruthy());
  });
});

describe("Аналитика отключенного сайта (№1206, замечание 46)", () => {
  const NOW = "2026-12-24T00:00:00Z";
  const me = (off: boolean, connection: string | null, counter: string | null) => ({
    user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
    client: { id: "c", name: "ВентПром", slug: "v", site_off: off ? { at: NOW } : null }, platform_role: null, role: "owner",
    google_available: true, connections: connection ? [{ provider: "yandex", status: connection, scopes: [], updated_at: null }] : [],
    site: { site_url: "https://v.example", metrika_counter_id: counter, webmaster_host_id: null },
  }) as unknown as Me;
  const ask = /подключите|не подключен|«Подключени|выберите(?! «Весь сайт)|выдайте|войти|заново|появ[ия]тся|появятся|покажем|добавятся|первый сбор|накоп|причина|проверьте|Что делать|Нужно от вас|Разреш/i;
  const states = [
    { name: "не подключен", status: "not_connected", reason: "yandex_not_connected", connection: null, counter: null },
    { name: "нужен вход", status: "action_required", reason: "refresh_rejected", connection: "action_required", counter: "1" },
    { name: "счетчик не выбран", status: "no_data", reason: "counter_not_selected", connection: "connected", counter: null },
    { name: "первый сбор", status: "no_data", reason: "not_collected_yet", connection: "connected", counter: "1" },
  ];
  const api = (who: Me, status: string, reason: string) => {
    const base = st();
    const closed = { status, reason };
    return {
      me: vi.fn().mockResolvedValue(who),
      getSiteSetup: vi.fn().mockResolvedValue(null),
      getMetricPeriods: vi.fn(async (s, p, o) => ({ ...demoPeriods(base, s, p, o), ...closed, current: null, previous: null, changes: null, days: [], baseline: null, scope: null })),
      getSearchSplit: vi.fn(async () => ({ yandex: null, google: null })), getFreshNumbers: vi.fn(async () => demoFresh(base)),
      getInsights: vi.fn(async (p: AnalyticsPeriod, r?: DateRange) => ({ ...demoInsights(base, p, r), changes: [], not_compared: [{ source: "goals", system: "yandex", title: "Яндекс Метрика", ...closed, text: "подключите Яндекс" }], actions: [{ kind: "client", code: "x", system: "yandex", text: "Подключите Яндекс", link: "/connect", link_text: "Открыть" }], nothing_to_do: false })),
      getMetricHistory: vi.fn(async (s, w) => ({ ...demoSeries(base, s, w), ...closed, points: [], series: [] })),
      getTrafficSources: vi.fn(async (d, o) => ({ ...demoTrafficSources(base, d, o), ...closed, total: null, rows: [], ai: [] })),
      getChartMarkers: vi.fn(async (p, r) => demoMarkers(base, p, r)),
      getArticlesContribution: vi.fn(async (p, r) => ({ ...demoContribution(base, p, r), ...closed, reason: reason === "yandex_not_connected" ? "not_connected" : reason, google_search: null, metrika: null })),
      getSitePages: vi.fn(async (p) => ({ ...demoSitePages(base, p), ...closed, rows: [], groups: [] })),
      getPageWatch: vi.fn(async () => ({ ...demoPageWatch(true, undefined), not_ready: "google_not_connected", indexed: null })),
      getPageEdit: vi.fn(async () => demoPageEdit({ available: true, enabled: false, edits: [] })),
      getSiteHealth: vi.fn(async () => ({ generated_at: NOW, site: "https://v.example", sources: [{ key: "indexing", title: "Индексация", origin: "Яндекс Вебмастер", ...closed, observed_at: null, period: null, note: null, items: [] }] })),
      listPublished: vi.fn(async () => ({ site_host: "v.example", items: [{ article_id: "a1", title: "Расчет", channel: "site", manual: false, published_at: "2026-12-10T09:00:00Z", url: "https://v.example/a/", host: "v.example", withdrawn: false }] })),
      getArticleWorks: vi.fn(async () => ({ status: "no_data", articles: 0, need: 20, more: [], less: [] })), listPublishedResults: vi.fn(async () => ({ google: "not_connected", min_age_days: 7, items: [] })),
      getPostResults: vi.fn(async () => ({ channels: [], age_days: 7, min_posts: 4, next: "2027-01-04" })),
    };
  };
  function Ready() {
    const { state } = useSession();
    return state.status === "ready" ? <Analytics /> : null;
  }
  const open = async (tab: string, who: Me, status: string, reason: string, scope?: string) => {
    const a = api(who, status, reason);
    render(<MemoryRouter initialEntries={[`/analytics?tab=${tab}`]}><ApiProvider api={a as unknown as Api}><SessionProvider><Ready /></SessionProvider></ApiProvider></MemoryRouter>);
    await screen.findByRole("heading", { name: "Аналитика" });
    if (scope) fireEvent.click(await screen.findByRole("button", { name: scope }));
    await waitFor(() => expect(document.querySelector("[aria-busy='true'], .sk, .skeleton")).toBeNull());
    await new Promise((r) => setTimeout(r, 30));
    const panel = document.querySelector("#an-panel")!;
    const out = { text: panel.textContent!, links: panel.querySelectorAll("a[href^='/connect']").length, api: a };
    cleanup();
    return out;
  };
  const tabs = [["overview"], ["overview", "Материалы Echo AI"], ["sources"], ["pages"], ["indexing"]];
  it.each(["overview", "sources"])("клиенту, чей сайт ведет сотрудник, %s: причина без указаний, что нажать", async (tab) => {
    const who = { ...me(false, "connected", "1"), membership_role: "member", role: "member", decides: true } as Me;
    const seat = await open(tab, who, "no_data", "google_scope_not_granted");
    expect(seat.text).toContain("Этим занимается ваш менеджер Echo AI");
    expect(seat.text).not.toContain("Как добавить этот доступ");
    expect(seat.text).not.toContain("Открыть «Подключения»");
  });
  it.each(states.flatMap((s) => tabs.map(([tab, scope]) => ({ ...s, tab, scope }))))("$name, $tab $scope: ничего не просит и сроков не обещает", async ({ status, reason, connection, counter, tab, scope }) => {
    const works = await open(tab, me(false, connection, counter), status, reason, tab === "overview" && reason === "counter_not_selected" ? undefined : scope);
    expect(works.text).toMatch(ask); // у работающего сайта просьбы на месте
    const off = await open(tab, me(true, connection, counter), status, reason, scope);
    expect(off.text.match(ask)?.[0] ?? null, off.text).toBeNull();
    expect(off.links).toBe(0);
    expect(off.text).toMatch(/нет данных|Нет данных/);
    expect(off.api.getFreshNumbers).not.toHaveBeenCalled();
    expect(off.api.getSiteSetup).not.toHaveBeenCalled();
  });

  // через три дня паузы сбор устаревает: собранное остается на экране
  const seen = async (tab: string, over: Record<string, unknown>) => {
    const a = { ...api(me(true, "connected", "1"), "ok", ""), ...over };
    render(<MemoryRouter initialEntries={[`/analytics?tab=${tab}`]}><ApiProvider api={a as unknown as Api}><SessionProvider><Ready /></SessionProvider></ApiProvider></MemoryRouter>);
    await screen.findByRole("heading", { name: "Аналитика" });
    await waitFor(() => expect(document.querySelector("[aria-busy='true'], .sk, .skeleton")).toBeNull());
    await new Promise((r) => setTimeout(r, 30));
    return document.querySelector("#an-panel")!;
  };
  const leads = "не настроены: число появится после ближайшего сбора, выберите цели заново";

  it.each(["stale", "error", "action_required"])("индексация %s с числом: число на месте, просьбы и отметки статуса нет", async (status) => {
    const src = { key: "indexing", title: "Индексация", origin: "Яндекс Вебмастер", status, reason: status === "stale" ? null : "refresh_rejected", observed_at: "2026-12-10T00:00:00Z", period: null, note: "обновится завтра", items: [{ key: "pages_in_search", label: "Страниц в поиске", value: 123, unit: null }] };
    const panel = await seen("indexing", { getSiteHealth: vi.fn(async () => ({ generated_at: NOW, site: "https://v.example", sources: [src] })) });
    expect(panel.textContent).toContain("123");
    expect(panel.textContent).not.toMatch(ask);
    expect(panel.textContent).not.toContain("обновится завтра");
    expect(panel.querySelector("a[href^='/connect'], [data-source='indexing'] .badge")).toBeNull();
  });

  it.each(["sources", "overview"])("источники визитов устарели (%s): строки на месте", async (tab) => {
    const traffic = vi.fn(async (d, o) => ({ ...demoTrafficSources(st(), d, o), status: "stale", reason: null, leads: "changed", leads_text: leads }));
    const panel = await seen(tab, { getTrafficSources: traffic });
    expect(panel.textContent).toContain("Прямые заходы");
    expect(panel.textContent).not.toMatch(/ближайшего сбора|заново/);
  });

  it("список статей: готовое число на месте, срока «ждем до» нет", async () => {
    const win = (over: object) => ({ from: "2026-12-10", to: "2026-12-16", impressions: null, clicks: null, ctr: null, position: null, fetched_at: null, source: "Google Search Console", ...over });
    const item = { publication_id: "p", article_id: "a1", url: "https://v.example/a/", published_on: "2026-12-10", age_days: 14, too_early: false, indexing: { source: "Яндекс Вебмастер", state: "in_search", checked_at: NOW },
      windows: { after7: win({ status: "ok", impressions: 4321, clicks: 7, position: 5 }), after28: win({ status: "pending", ready_on: "2027-01-07" }) }, yandex_windows: {} };
    const panel = await seen("pages", { getArticleWorks: vi.fn(async () => ({ status: "no_data", articles: 0, need: 20, more: [], less: [] })), listPublishedResults: vi.fn(async () => ({ google: "ok", yandex: "ok", min_age_days: 7, items: [item] })) });
    const list = panel.querySelector("[aria-label='Вышедшие материалы']")!;
    expect(list.querySelector("[data-label='Показы, переходы, позиция Google']")!.textContent).toBe("нет данных");
    expect(list.textContent).not.toMatch(/ждем до|07\.01\.2027/);
    fireEvent.click(within(screen.getByRole("group", { name: "Период после выхода" })).getByRole("button", { name: "7 дней" }));
    await waitFor(() => expect(list.querySelector("[data-label='Показы Google']")!.textContent!.replace(/\s/g, "")).toContain("4321"));
  });

  it("страницы сайта устарели: таблица на месте, без «обновятся», «проверьте» и «если укажете»", async () => {
    const pages = vi.fn(async (p) => ({ ...demoSitePages(st(), p), status: "stale", reason: "no_visits_in_window", blog_by: null, leads: "changed", leads_text: leads }));
    const panel = await seen("pages", { getSitePages: pages });
    expect(panel.querySelector("[data-role='site-pages']")!.textContent).toContain("Данные устарели");
    expect(panel.textContent).toContain("За этот период визитов не было");
    expect(panel.textContent).toContain("Заявки: нет данных.");
    expect(panel.textContent).not.toMatch(/Обновятся|Проверьте|Если укажете|ближайшего сбора/);
  });
});
