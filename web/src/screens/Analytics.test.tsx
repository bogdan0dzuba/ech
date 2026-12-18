import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { demoInsights, demoPeriods, demoSeries, demoSitePages, demoTrafficSources, type MockAnalyticsState } from "../api/mockAnalytics";
import { ApiRequestError, type Api, type Connection, type MetricPeriod, type MetricPeriods, type Site } from "../api/types";
import Analytics from "./Analytics";
import { SessionProvider, useSession } from "../auth/session";
import type { Me } from "../api/types";

const st = (over: Partial<MockAnalyticsState> = {}): MockAnalyticsState => ({ scenario: "connected", site: {} as Site, connection: "connected", google: null, ...over });

function show(opts: { state?: MockAnalyticsState; path?: string; api?: Partial<Record<string, unknown>> } = {}) {
  const state = opts.state ?? st();
  const api = {
    getMetricPeriods: vi.fn(async (s, p) => demoPeriods(state, s, p)),
    getInsights: vi.fn(async (p: MetricPeriod) => demoInsights(state, p)),
    getMetricHistory: vi.fn(async (s, w) => demoSeries(state, s, w)),
    getTrafficSources: vi.fn(async (d) => demoTrafficSources(state, d)),
    getSitePages: vi.fn(async (p) => demoSitePages(state, p)),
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
const tile = (source: string) => document.querySelector(`[data-source="${source}"]`) as HTMLElement;

describe("Аналитика", () => {
  it("шапка и вкладки, Запросов нет", async () => {
    show();
    expect(screen.getByRole("heading", { name: "Аналитика" })).toBeTruthy();
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Обзор", "Источники и заявки", "Страницы и статьи", "Индексация"]);
    await waitFor(() => expect(tile("search")).toBeTruthy());
  });

  it("null показывается как «нет данных», а не нулем", async () => {
    const state = st();
    const base = demoPeriods(state, "search", "28");
    const broken: MetricPeriods = { ...base, current: { ...base.current!, values: { impressions: 0, clicks: null, avg_position: null } }, changes: { impressions: { delta: null, pct: null }, clicks: { delta: null, pct: null }, avg_position: { delta: null, pct: null } } };
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p) => (s === "search" ? broken : demoPeriods(state, s, p))) } });
    const t = await waitFor(() => {
      const el = tile("search");
      expect(el.querySelector('[data-metric="clicks"]')).toBeTruthy();
      return el;
    });
    expect(within(t.querySelector('[data-metric="clicks"]') as HTMLElement).getByText("нет данных", { selector: ".an-val" })).toBeTruthy();
    expect(within(t.querySelector('[data-metric="avg_position"]') as HTMLElement).getByText("нет данных", { selector: ".an-val" })).toBeTruthy();
    expect(t.querySelector('[data-metric="impressions"] .an-val')!.textContent).toBe("0");
  });

  it("Google без подключения: без чисел, причина словами", async () => {
    show();
    await waitFor(() => expect(tile("google_search")).toBeTruthy());
    const g = tile("google_search");
    expect(within(g).getByText(/Google не подключен/)).toBeTruthy();
    expect(g.querySelector(".an-val")).toBeNull();
    expect(within(g).getByText(/это «нет данных», а не ноль/)).toBeTruthy();
  });

  it("режим поддержки: числа Google скрыты с причиной", async () => {
    const google = { status: "connected", scopes: ["https://www.googleapis.com/auth/webmasters.readonly", "https://www.googleapis.com/auth/analytics.readonly"] } as unknown as Connection;
    show({ state: st({ google, support: true }) });
    await waitFor(() => expect(tile("google_search")).toBeTruthy());
    expect(within(tile("google_search")).getByText(/режиме поддержки/)).toBeTruthy();
    expect(tile("google_search").querySelector(".an-val")).toBeNull();
    // Яндекс при этом виден
    await waitFor(() => expect(tile("search").querySelector(".an-val")).toBeTruthy());
  });

  it("«С начала работы»: пометка «без контрольного сравнения»", async () => {
    show();
    await waitFor(() => expect(tile("search")?.querySelector(".an-val")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "С начала работы" }));
    await waitFor(() => expect(tile("search")?.querySelector(".an-val")).toBeTruthy());
    expect(within(tile("search")).getByText(/в среднем за месяц, к исходному срезу до начала работы, без контрольного сравнения/)).toBeTruthy();
  });

  it("ответ старого периода не затирает новый", async () => {
    const state = st();
    let release28: (v: MetricPeriods) => void = () => {};
    const getMetricPeriods = vi.fn((s, p) => (p === "28" && s === "search" ? new Promise<MetricPeriods>((r) => { release28 = r; }) : Promise.resolve(demoPeriods(state, s, p))));
    show({ state, api: { getMetricPeriods } });
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(tile("search")?.querySelector(".an-val")).toBeTruthy());
    const shown = tile("search").textContent;
    release28(demoPeriods(state, "search", "28"));
    await Promise.resolve();
    await new Promise((r) => setTimeout(r, 20));
    expect(tile("search").textContent).toBe(shown);
  });

  it("график по дням выбранного периода (Issue #808): 28 и 90 дней дают разные ряды, карточки и график из одного ответа", async () => {
    const api = show();
    const chart = () => screen.getByRole("region", { name: "График" });
    const rows = () => chart().querySelectorAll("tbody tr").length;
    await waitFor(() => expect(rows()).toBe(28));
    expect(within(chart()).getByRole("heading").textContent).toBe("Переходы по дням");
    expect(within(chart()).getByText(/каждый день периода 28 дней, те же дни, что у чисел выше/)).toBeTruthy();
    const cur28 = (await api.getMetricPeriods.mock.results[0].value as MetricPeriods).current!;
    expect(chart().querySelector("tbody tr th")!.textContent).toBe(cur28.from);
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(rows()).toBe(90));
    // один запрос на источник и период: карточки и график читают один ответ; ряд окна сборщика Обзор не запрашивает
    const calls = api.getMetricPeriods.mock.calls.map((c) => `${c[0]}:${c[1]}`);
    expect(calls.filter((c) => c === "search:90")).toHaveLength(1);
    expect(calls.filter((c) => c === "search:28")).toHaveLength(1);
    expect(api.getMetricHistory).not.toHaveBeenCalled();
  });

  it("неполный период: итога нет (причина словами), а дни с числами на графике; пропуск не ноль", async () => {
    const state = st();
    const short = (p: MetricPeriod): MetricPeriods => {
      const base = demoPeriods(state, "goals", p);
      const days = (base.days ?? []).map((d, i) => (i < 10 ? { day: d.day, state: "empty" as const, values: null } : d));
      return { ...base, status: "no_data", reason: "history_short", data_from: days[10].day, current: null, previous: null, changes: null, days };
    };
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p) => (s === "goals" ? short(p) : demoPeriods(state, s, p))) } });
    await waitFor(() => expect(tile("goals").textContent).toMatch(/Сервис присылает числа только с/));
    fireEvent.click(screen.getByRole("button", { name: "Посещения" }));
    const chart = screen.getByRole("region", { name: "График" });
    await waitFor(() => expect(chart.querySelectorAll("tbody tr")).toHaveLength(28));
    const cells = [...chart.querySelectorAll("tbody tr td")].map((td) => td.textContent);
    expect(cells.slice(0, 10).every((c) => c === "нет данных")).toBe(true);
    expect(cells.slice(10).every((c) => c !== "нет данных")).toBe(true);
    expect(cells).not.toContain("0");
  });

  it("сбой источника не роняет соседей", async () => {
    const state = st();
    show({ state, api: { getMetricPeriods: vi.fn(async (s, p) => { if (s === "search") throw new ApiRequestError("boom", 500); return demoPeriods(state, s, p); }) } });
    await waitFor(() => expect(screen.getByText("Не удалось загрузить числа")).toBeTruthy());
    await waitFor(() => expect(tile("goals")?.querySelector(".an-val")).toBeTruthy());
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
    await waitFor(() => expect(tile("search")?.querySelector(".an-val")).toBeTruthy());
    const cell = (k: string) => tile("search").querySelector(`[data-metric="${k}"] [data-role="change"]`)!.textContent;
    expect(cell("avg_position")).toMatch(/мало показов/);
    expect(cell("clicks")).toBe("было 1, стало 4; для процента мало данных");
    expect(cell("impressions")).toMatch(/^было 60,/);
    expect(tile("search").textContent).not.toMatch(/300/);
  });

  it("источники: период 90 дней запрашивает 90 дней", async () => {
    const api = show({ path: "/analytics?tab=sources" });
    await screen.findByText("Все источники");
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(api.getTrafficSources).toHaveBeenLastCalledWith(90));
    expect(api.getTrafficSources).toHaveBeenCalledWith(28);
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
    await waitFor(() => expect(screen.getAllByText(/Адрес сайта не указан/).length).toBeGreaterThan(0));
    expect(document.querySelector(".an-val")).toBeNull();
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
  it("источники визитов и результаты статей не запрашиваются (вне ALLOWED_GET), страницы сайта видны", async () => {
    const who = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "c", name: "ВентПром", slug: "v" },
      platform_role: "admin",
      connections: [],
      support: { expires_at: new Date(Date.now() + 600_000).toISOString() },
    } as unknown as Me;
    const pages = vi.fn(async (p: MetricPeriod) => demoSitePages(st(), p));
    const api = { me: vi.fn().mockResolvedValue(who), getTrafficSources: vi.fn(), listPublishedResults: vi.fn(), listPublished: vi.fn(), getSitePages: pages };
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
    expect(pages).toHaveBeenCalled(); // страницы сайта это числа Метрики: поддержке видны (решение 872)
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
      getInsights: vi.fn(async (p: MetricPeriod) => demoInsights(state, p)),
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
    await waitFor(() => expect(tile("search")?.querySelector(".an-val")).toBeTruthy());
    expect(api.getMetricPeriods.mock.calls.map((c) => c[0]).filter((k) => String(k).startsWith("google"))).toEqual([]);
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
      getInsights: vi.fn(async (p: MetricPeriod) => demoInsights(state, p)),
      getMetricHistory: vi.fn(async (s, w) => demoSeries(state, s, w)),
      getSiteHealth: vi.fn(async () => ({ generated_at: "2026-12-16T10:00:00Z", site: "https://example.ru", sources: [] })),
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
    await waitFor(() => expect(tile("search")?.querySelector(".an-val")).toBeTruthy());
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
      getInsights: vi.fn(async (p: MetricPeriod) => demoInsights(state, p)),
      getMetricHistory: vi.fn(async (s, w) => demoSeries(state, s, w)),
      getSiteHealth: vi.fn(async () => ({ generated_at: "2026-12-16T10:00:00Z", site: "https://example.ru", sources: [] })),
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
