import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { demoContribution, demoPeriods, demoSeries, demoTrafficSources, type MockAnalyticsState } from "../api/mockAnalytics";
import { ApiRequestError, type Api, type Connection, type MetricPeriod, type MetricPeriods, type Site } from "../api/types";
import Analytics from "./Analytics";
import { SessionProvider, useSession } from "../auth/session";
import type { Me } from "../api/types";

const st = (over: Partial<MockAnalyticsState> = {}): MockAnalyticsState => ({ scenario: "connected", site: {} as Site, connection: "connected", google: null, ...over });

function show(opts: { state?: MockAnalyticsState; path?: string; api?: Partial<Record<string, unknown>> } = {}) {
  const state = opts.state ?? st();
  const api = {
    getMetricPeriods: vi.fn(async (s, p) => demoPeriods(state, s, p)),
    getMetricHistory: vi.fn(async (s, w) => demoSeries(state, s, w)),
    getTrafficSources: vi.fn(async (d) => demoTrafficSources(state, d)),
    getArticlesContribution: vi.fn(async (p) => demoContribution(state, p)),
    getSiteHealth: vi.fn(async () => ({ generated_at: "2026-12-16T10:00:00Z", site: "https://example.ru", sources: [] })),
    listPublished: vi.fn(async () => ({ items: [] })),
    listPublishedResults: vi.fn(async () => ({ google: "not_connected", min_age_days: 7, items: [] })),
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
  it("шапка, фильтры и вкладки", async () => {
    show();
    expect(screen.getByRole("heading", { name: "Аналитика" })).toBeTruthy();
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Обзор", "Источники и заявки", "Страницы и статьи", "Индексация"]);
    for (const g of ["Период", "Система", "Страницы"]) expect(screen.getByRole("group", { name: g })).toBeTruthy();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
  });

  it("свои даты пока не поддерживаются: причина словами, период не меняется", async () => {
    const api = show();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    expect(screen.getByText(/Выбор своих дат появится/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "28 дней" }).getAttribute("aria-pressed")).toBe("true");
    expect(api.getMetricPeriods.mock.calls.every((c) => c[1] === "28")).toBe(true);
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

  it("Google без подключения: одна плитка без чисел, причина словами и ссылка", async () => {
    show();
    await waitFor(() => expect(tile("google_search")).toBeTruthy());
    expect(tile("google_search")!.getAttribute("data-blocked")).toBe("true");
    expect(document.querySelectorAll('[data-source="google_search"]')).toHaveLength(1);
    expect(val("google_search", "clicks")).toBeNull();
    expect(notes()).toMatch(/Google не подключен/);
    expect(screen.getAllByRole("link", { name: "Открыть «Подключения»" }).length).toBeGreaterThan(0);
  });

  it("режим поддержки: числа Google скрыты с причиной", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly", "https://www.googleapis.com/auth/analytics.readonly"] } as unknown as Connection;
    show({ state: st({ google, support: true }) });
    await waitFor(() => expect(notes()).toMatch(/режиме поддержки/));
    expect(val("google_search", "clicks")).toBeNull();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
  });

  it("«С начала работы»: средний месяц к срезу, без пунктира", async () => {
    show();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "С начала работы" }));
    await waitFor(() => expect(within(chart()).getByText(/С начала работы: пунктира нет/)).toBeTruthy());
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

  it("Google выбран: плитки и график только Google, блоки Метрики говорят, что Google их не показывает", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] } as unknown as Connection;
    const api = show({ state: st({ google }) });
    await waitFor(() => expect(val("google_search", "clicks")).toBeTruthy());
    await waitFor(() => expect(api.getTrafficSources).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: "Google" }));
    await waitFor(() => expect(within(chart()).getByRole("heading").textContent).toBe("Переходы из Google по дням"));
    expect(tile("search")).toBeNull();
    expect(tile("goals")).toBeNull();
    expect(notes()).toMatch(/Визиты и заявки/);
    const src = screen.getByRole("region", { name: "Откуда пришли" });
    expect(within(src).getByText(/у Google такого разреза здесь нет/)).toBeTruthy();
    expect(src.querySelector("[data-row]")).toBeNull();
    const top = screen.getByRole("region", { name: "Лучшие статьи Echo AI" });
    await waitFor(() => expect(within(top).getAllByRole("columnheader").map((h) => h.textContent?.replace(/[↑↓↕]/g, ""))).toEqual(["Статья", "Вышла", "Показы в Google", "Переходы из Google"]));
    expect(api.getTrafficSources).toHaveBeenCalledTimes(1);
  });

  it("материалы Echo AI: итоги периода по статьям, график по дням явно не поддерживается", async () => {
    const api = show();
    await waitFor(() => expect(val("search", "clicks")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Материалы Echo AI" }));
    await waitFor(() => expect(val("metrika", "visits")).toBeTruthy());
    expect(tile("metrika", "visits")!.textContent).toMatch(/от визитов из поиска/);
    expect(within(chart()).getByText(/график по дням пока не строим/)).toBeTruthy();
    expect(notes()).toMatch(/Показы и переходы Яндекса по отдельным страницам пока не собираем/);
    fireEvent.click(screen.getByRole("button", { name: "Остальные страницы" }));
    const c = (await api.getArticlesContribution.mock.results[0].value) as { metrika: { site: Record<string, number>; values: Record<string, number> } };
    await waitFor(() => expect(val("metrika", "visits")).toBe((c.metrika.site.visits - c.metrika.values.visits).toLocaleString("ru-RU")));
  });

  it("метка публикации в периоде ведет на статью", async () => {
    const state = st();
    const days = demoPeriods(state, "search", "28").days!;
    const day = days[10].day;
    show({ state, api: { listPublished: vi.fn(async () => ({ site_host: null, items: [{ article_id: "a1", title: "Статья о сметах", channel: "wordpress", manual: false, published_at: `${day}T09:00:00Z`, url: null, host: null, withdrawn: false }] })) } });
    const link = await screen.findByRole("link", { name: "Статья о сметах" });
    expect(link.getAttribute("href")).toBe("/articles/a1");
  });

  it("неполный период: итога нет (причина словами), а дни с числами на графике; пропуск не ноль", async () => {
    const state = st();
    const short = (p: MetricPeriod): MetricPeriods => {
      const base = demoPeriods(state, "goals", p);
      const days = (base.days ?? []).map((d, i) => (i < 10 ? { day: d.day, state: "empty" as const, values: null } : d));
      return { ...base, status: "no_data", reason: "history_short", data_from: days[10].day, current: null, previous: null, changes: null, days };
    };
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p) => (s === "goals" ? short(p) : demoPeriods(state, s, p))) } });
    await waitFor(() => expect(notes()).toMatch(/Сервис присылает числа только с/));
    expect(val("goals", "visits_no_robots")).toBe("нет данных");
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

  it("источники: период 90 дней запрашивает 90 дней", async () => {
    const api = show({ path: "/analytics?tab=sources" });
    await screen.findByText("Все источники");
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(api.getTrafficSources).toHaveBeenLastCalledWith(90));
    expect(api.getTrafficSources).toHaveBeenCalledWith(28);
  });

  it("источники при выборе Google: таблицы Яндекса нет, сказано прямо", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] } as unknown as Connection;
    const api = show({ state: st({ google }), path: "/analytics?tab=sources" });
    await screen.findByText("Все источники");
    fireEvent.click(screen.getByRole("button", { name: "Google" }));
    expect(await screen.findByText("Для Google этого разреза нет")).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
    expect(api.getTrafficSources).toHaveBeenCalledTimes(1);
  });

  it("вкладка из ?tab= открывается", async () => {
    show({ path: "/analytics?tab=sources" });
    expect(screen.getByRole("tab", { name: "Источники и заявки" }).getAttribute("aria-selected")).toBe("true");
    expect(await screen.findByText("Все источники")).toBeTruthy();
    expect(screen.getByText("Нейросети по системам", { exact: false })).toBeTruthy();
    expect(screen.getAllByText(/Заявка считается один раз, по источнику визита/)).toHaveLength(1);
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
    expect(api.getTrafficSources).toHaveBeenLastCalledWith(28);
  });

  it("источники: нет визитов, причина словами и без таблицы", async () => {
    const state = st();
    const empty = { ...demoTrafficSources(state, 28), status: "no_data" as const, reason: "no_visits_yet", total: null, rows: [], ai: [], period: null };
    show({ path: "/analytics?tab=sources", api: { getTrafficSources: vi.fn(async () => empty) } });
    expect(await screen.findByText(/Визитов на сайте пока нет/)).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("клиент без сайта: Обзор без чисел, с причиной", async () => {
    show({ state: st({ site: null }) });
    await waitFor(() => expect(notes()).toMatch(/Адрес сайта не указан/));
    const values = [...document.querySelectorAll(".kpi-val")].map((e) => e.textContent);
    expect(values.length).toBeGreaterThan(0);
    expect(values.every((v) => v === "нет данных")).toBe(true);
  });

  it("индексация: карточка и график", async () => {
    show({ path: "/analytics?tab=indexing" });
    expect(await screen.findByText("Сколько страниц и статей в поиске")).toBeTruthy();
    await waitFor(() => expect(screen.getByRole("img", { name: /Страницы сайта и статьи в поиске/ })).toBeTruthy());
    expect(screen.getByText(/состояние на этот день/)).toBeTruthy();
  });

  it("страницы и статьи: пустой список", async () => {
    show({ path: "/analytics?tab=pages" });
    expect(await screen.findByText("Пока ничего не вышло")).toBeTruthy();
  });
});

// как в приложении: экран монтируется только после ответа /api/me (RequireAuth)
function WhenReady() {
  return useSession().state.status === "ready" ? <Analytics /> : null;
}

describe("Аналитика в режиме поддержки", () => {
  it("источники визитов и результаты статей не запрашиваются (вне ALLOWED_GET), сказано словами", async () => {
    const who = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "c", name: "ВентПром", slug: "v" },
      platform_role: "admin",
      connections: [],
      support: { expires_at: new Date(Date.now() + 600_000).toISOString() },
    } as unknown as Me;
    const api = { me: vi.fn().mockResolvedValue(who), getTrafficSources: vi.fn(), listPublishedResults: vi.fn(), listPublished: vi.fn() };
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
      await screen.findByText("В режиме поддержки не показываются");
      unmount();
    }
    expect(api.getTrafficSources).not.toHaveBeenCalled();
    expect(api.listPublishedResults).not.toHaveBeenCalled();
    expect(api.listPublished).not.toHaveBeenCalled();
  });

  it("обзор: адреса Google не запрашиваются (решение 110), Яндекс виден", async () => {
    const who = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "c", name: "ВентПром", slug: "v" },
      platform_role: "admin",
      google_available: true,
      connections: [{ provider: "google", status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly"], updated_at: null }],
      support: { expires_at: new Date(Date.now() + 600_000).toISOString() },
    } as unknown as Me;
    const state = st();
    const api = {
      me: vi.fn().mockResolvedValue(who),
      getMetricPeriods: vi.fn(async (s, p) => demoPeriods(state, s, p)),
      getMetricHistory: vi.fn(async (s, w) => demoSeries(state, s, w)),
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
    expect(api.getMetricPeriods.mock.calls.map((c) => c[0]).filter((k) => String(k).startsWith("google"))).toEqual([]);
    // Google в переключателе выключен с причиной, разделение по материалам тоже
    fireEvent.click(screen.getByRole("button", { name: "Google" }));
    expect(screen.getByText("В режиме поддержки числа Google не показываются.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Материалы Echo AI" }).getAttribute("aria-disabled")).toBe("true");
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
      getMetricHistory: vi.fn(async (s, w) => demoSeries(state, s, w)),
      getSiteHealth: vi.fn(async () => ({ generated_at: "2026-12-16T10:00:00Z", site: "https://example.ru", sources: [] })),
      getTrafficSources: vi.fn(async (d) => demoTrafficSources(state, d)),
      getArticlesContribution: vi.fn(async (p) => demoContribution(state, p)),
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
    const state = st();
    const api = {
      me: vi.fn().mockResolvedValue(who(ga4)),
      getMetricPeriods: vi.fn(async (s, p) => demoPeriods(state, s, p)),
      getMetricHistory: vi.fn(async (s, w) => demoSeries(state, s, w)),
      getSiteHealth: vi.fn(async () => ({ generated_at: "2026-12-16T10:00:00Z", site: "https://example.ru", sources: [] })),
      getTrafficSources: vi.fn(async (d) => demoTrafficSources(state, d)),
      getArticlesContribution: vi.fn(async (p) => demoContribution(state, p)),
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
