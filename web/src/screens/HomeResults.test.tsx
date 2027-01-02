import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, ArticleSummary, HomeResults, Me, MetricDaySource, MetricPeriod, MetricPeriods } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import { numbersWait } from "../home";
import Home from "./Home";
import { homeRangeError, weekEnd } from "./home/V10Period";
import { emptyHomeResults, homeStubs, pcStub } from "./homeStubs";

// Главная владельца бизнеса (B14.11, решение 134): нет данных не ноль, Google отдельно, «с начала» без контрольного сравнения,
// сбой блока не роняет экран, без тарифа нет нулей, закрытые в поддержке маршруты не запрашиваются.

const site = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: "1", webmaster_host_id: "https:ventprom.example:443", gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: "7" };
const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
  site,
};
const withGoogle: Me = { ...base, google_available: true, connections: [...base.connections, { provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: null }] };

describe("Обзор: последние публикации", () => {
  const article = (id: string, status: ArticleSummary["status"], publish_at: string | null): ArticleSummary => ({
    id, slug: id, title: `Материал ${id}`, status, publish_at, updated_at: "2026-12-20T12:00:00Z",
  });

  it("показывает три вышедшие статьи по времени публикации, день по Москве", async () => {
    await show(base, { listArticles: vi.fn().mockResolvedValue([
      article("старый", "published", "2026-12-01T10:00:00Z"),
      article("план", "scheduled", "2026-12-31T12:00:00Z"),
      article("без-даты", "published", null),
      article("первый", "published", "2026-12-20T22:30:00Z"),
      article("третий", "published", "2026-12-19T12:00:00Z"),
      article("второй", "published", "2026-12-21T00:00:00+03:00"),
    ]) });
    const section = await screen.findByRole("region", { name: "Статьи" });
    await within(section).findByRole("link", { name: "Материал первый" });
    expect(within(section).getAllByRole("link").slice(1).map((link) => link.textContent)).toEqual([
      "Материал первый", "Материал второй", "Материал третий",
    ]);
    expect(within(section).getAllByText("21.12")).toHaveLength(2);
    expect(within(section).queryByText("Материал план")).toBeNull();
    expect(within(section).queryByText("Материал старый")).toBeNull();
  });

  it("не выдумывает день при пустой или некорректной дате", async () => {
    await show(base, { listArticles: vi.fn().mockResolvedValue([
      article("пусто", "published", null),
      article("ошибка", "published", "не дата"),
      article("дата", "published", "2026-12-01T12:00:00Z"),
    ]) });
    const section = await screen.findByRole("region", { name: "Статьи" });
    expect(await within(section).findByText("Материал дата")).toBeTruthy();
    expect(within(section).getAllByText("—")).toHaveLength(2);
    expect(within(section).getAllByRole("listitem")[0].textContent).toContain("Материал дата");
  });

  it("не показывает материалы без статуса published", async () => {
    await show(base, { listArticles: vi.fn().mockResolvedValue([
      article("черновик", "draft", "2026-12-01T12:00:00Z"),
      article("ожидание", "awaiting_page", "2026-12-02T12:00:00Z"),
    ]) });
    expect(await screen.findByText("Опубликованных статей пока нет.")).toBeTruthy();
    expect(screen.queryByText("Материал черновик")).toBeNull();
    expect(screen.queryByText("Материал ожидание")).toBeNull();
  });
});

describe("Обзор: источники здоровья сайта", () => {
  const health = {
    generated_at: "2026-12-20T12:00:00Z", site: "https://example.test",
    sources: [
      { key: "search", title: "Поиск Яндекса", status: "ok", observed_at: null },
      { key: "google_search", title: "Поиск Google", status: "ok", observed_at: null },
      { key: "google_traffic", title: "Визиты Google", status: "ok", observed_at: null },
    ],
  };

  it("скрывает Google без подключения", async () => {
    await show({ ...base, platform_role: "admin" }, { getSiteHealth: vi.fn().mockResolvedValue(health) });
    const section = await screen.findByRole("region", { name: "Здоровье сайта" });
    expect(await within(section).findByText("Поиск Яндекса")).toBeTruthy();
    expect(within(section).queryByText("Поиск Google")).toBeNull();
    expect(within(section).queryByText("Визиты Google")).toBeNull();
  });

  it.each([
    { offered: "gsc" as const, scope: GSC_SCOPE, shown: "Поиск Google", hidden: "Визиты Google" },
    { offered: "ga4" as const, scope: GA4_SCOPE, shown: "Визиты Google", hidden: "Поиск Google" },
  ])("показывает только доступный источник Google: $offered", async ({ offered, scope, shown, hidden }) => {
    const partial: Me = {
      ...withGoogle, platform_role: "admin", google_offered: [offered],
      connections: [...base.connections, { provider: "google", status: "connected", scopes: [scope], updated_at: null }],
    };
    await show(partial, { getSiteHealth: vi.fn().mockResolvedValue(health) });
    const section = await screen.findByRole("region", { name: "Здоровье сайта" });
    expect(await within(section).findByText(shown)).toBeTruthy();
    expect(within(section).queryByText(hidden)).toBeNull();
  });

  it("показывает подключенные источники Google", async () => {
    await show({ ...withGoogle, platform_role: "admin" }, { getSiteHealth: vi.fn().mockResolvedValue(health) });
    const section = await screen.findByRole("region", { name: "Здоровье сайта" });
    expect(await within(section).findByText("Поиск Google")).toBeTruthy();
    expect(within(section).getByText("Визиты Google")).toBeTruthy();
  });
});

describe("Обзор: границы периода и режим поддержки", () => {
  it("«7 дней» кончаются днем, за который числа уже собраны", () => {
    // суточный сбор в 06:30 МСК берет дни по «сегодня минус 3»; до 07:00 МСК таких чисел еще нет
    expect(weekEnd(Date.parse("2026-12-21T12:00:00+03:00"))).toBe("2026-12-18");
    expect(weekEnd(Date.parse("2026-12-21T07:00:00+03:00"))).toBe("2026-12-18");
    expect(weekEnd(Date.parse("2026-12-21T06:59:00+03:00"))).toBe("2026-12-17");
    expect(weekEnd(Date.parse("2026-12-21T00:00:00+03:00"))).toBe("2026-12-17");
    expect(weekEnd(Date.parse("2027-01-02T12:00:00+03:00"))).toBe("2026-12-30");
  });
  it("не принимает будущие даты и диапазон длиннее 366 дней", () => {
    expect(homeRangeError("2025-01-01", "2026-01-01", "2026-12-20")).toBeNull();
    expect(homeRangeError("2024-12-31", "2026-01-01", "2026-12-20")).toBe("Диапазон длиннее 366 дней.");
    expect(homeRangeError("2026-12-20", "2026-12-21", "2026-12-20")).toBe("Выберите даты не позже сегодняшнего дня.");
  });

  it("поддержка: сохраненный набор не берется, источники визитов видны, про Google сказано (Issue #761)", async () => {
    window.localStorage.setItem("echo.home.metrics.v1:c1:u", JSON.stringify(["goals:leads"]));
    try {
      const getTrafficSources = vi.fn().mockResolvedValue(null);
      await show({ ...base, google_available: true, support: { expires_at: "2027-01-01T00:00:00Z" } }, { getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) => Promise.resolve(ok(s, p, { visits_no_robots: 12, clicks: 8 }))), getTrafficSources });
      const metrics = screen.getByTestId("v10-metrics");
      expect(await within(metrics).findByText("Визиты людей")).toBeTruthy();
      expect(within(metrics).queryByText("Настроить показатели")).toBeNull();
      await waitFor(() => expect(getTrafficSources).toHaveBeenCalled());
      expect(screen.getByText("Числа Google в режиме поддержки скрыты.")).toBeTruthy();
    } finally {
      window.localStorage.removeItem("echo.home.metrics.v1:c1:u");
    }
  });
});

const win = (values: Record<string, number | null>) => ({ from: "2026-11-18", to: "2026-12-15", days: 28, values });
function ok(source: MetricDaySource, period: MetricPeriod, values: Record<string, number | null>, over: Partial<MetricPeriods> = {}): MetricPeriods {
  return {
    source, title: "", origin: source === "goals" ? "Яндекс Метрика" : source === "search" ? "Яндекс Вебмастер" : "Google Search Console", period, status: "ok", reason: null, metrics: [],
    current: win(values), previous: win(Object.fromEntries(Object.entries(values).map(([k, v]) => [k, v === null ? null : Math.round(v / 1.125)]))), changes: Object.fromEntries(Object.keys(values).map((k) => [k, { delta: 10, pct: 12.5 }])), compare_reason: null, no_control: period === "start" ? true : null,
    ...over,
  };
}
const closed = (source: MetricDaySource, period: MetricPeriod, status: MetricPeriods["status"], reason: string): MetricPeriods => ({
  source, title: "", origin: "", period, status, reason, metrics: [], current: null, previous: null, changes: null, compare_reason: null, no_control: null,
});

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <Home /> : null;
}
async function show(me: Me, over: Record<string, unknown> = {}) {
  const api = {
    ...homeStubs(),
    me: vi.fn().mockResolvedValue(me),
    getBrief: vi.fn().mockResolvedValue({ data: { company: "К", services: "У", regions: "Р" }, updated_at: null }),
    listArticles: vi.fn().mockResolvedValue([]),
    getSitePlan: vi.fn().mockResolvedValue({ site: null, running: false, started_at: null, finished_at: null, plan: null, outdated: false, retry_after: 0, waiting: false }),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "connected" }),
    getPublishConnection: vi.fn().mockResolvedValue(pcStub("connected", "wordpress")),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { level: 1 });
  return api;
}
const tile = (id: string) => document.querySelector(`[data-tile="${id}"]`) as HTMLElement | null;

const res28 = (over: (r: HomeResults) => void = () => {}): HomeResults => {
  const r = emptyHomeResults("28");
  r.work.published = { period: 4, site: 4, total: 6 };
  r.work.in_search.yandex = { ...r.work.in_search.yandex, status: "ok", reason: null, in_search: 4, checked: 6, total: 6 };
  r.work.in_search.google = { ...r.work.in_search.google, status: "ok", reason: null, shown: 3, checked: 4, total: 6 };
  r.work.improved = { status: "ok", reason: null, period: 1, total: 2 };
  r.results.articles = {
    period: "28", status: "ok", reason: null,
    google_search: { source: "Google Search Console", status: "ok", reason: null, from: "2026-11-15", to: "2026-12-12", fetched_at: null, stale: false, articles: 6, values: { impressions: 2140, clicks: 37 }, site: { impressions: 26800, clicks: 402 }, share: { impressions: 8, clicks: 9.2 } },
    metrika: { source: "Яндекс Метрика", status: "ok", reason: null, from: "2026-11-15", to: "2026-12-12", fetched_at: null, stale: false, articles: 6, values: { visits: 64, leads: 3 }, site: { visits: 812, leads: 21 }, share: { visits: 7.9, leads: 14.3 } },
    top: [{ publication_id: "p1", title: "Как выбрать вентиляцию", url: "https://ventprom.example/a/", published_on: "2026-11-20", impressions: 900, clicks: 19, visits: 28, leads: 2 }],
  };
  r.history = [{ month: "2026-11", published: 2, cumulative: 2, before: null }, { month: "2026-12", published: 4, cumulative: 6, before: null }];
  r.done = [{ kind: "published", day: "2026-12-10", title: "Как выбрать вентиляцию", url: "https://ventprom.example/a/", channels: ["site"] }];
  r.done_total = 1;
  r.planned = { month: { from: "2026-12-04", to: "2027-01-03", due: 4, published: 2, remaining: 2 }, package: true, queue: [{ title: "Монтаж вентиляции", state: "scheduled", after: "2026-12-21" }], queue_total: 1, revising: 0, edits_waiting: 0 };
  over(r);
  return r;
};

describe("Главная: что сделал Echo AI и результат статей (решение 880)", () => {
  beforeEach(() => window.localStorage.clear());

  it("числа работы и результата из сводки; «нет данных» не ноль; сравнение статей с остальным сайтом", async () => {
    await show(withGoogle, { getHomeResults: vi.fn().mockResolvedValue(res28((r) => { r.results.articles.metrika!.values.leads = null; r.results.articles.metrika!.leads_reason = "not_chosen"; })) });
    await waitFor(() => expect(tile("published")).toBeTruthy());
    expect(tile("published")!.textContent).toContain("4");
    expect(tile("published")!.textContent).toContain("всего 6");
    expect(tile("in_search_yandex")!.textContent).toContain("4 из 6");
    expect(tile("in_search_google")!.textContent).toContain("3 из 4");
    expect(tile("visits")!.textContent).toContain("64");
    expect(tile("leads")!.textContent).toContain("Цели-заявки не выбраны");
    expect(tile("leads")!.textContent).not.toMatch(/\b0\b/);
    expect(screen.getByTestId("home-split").textContent).toMatch(/Статьи Echo AI: 64 \(7,9%\).*Остальные страницы сайта: 748/);
    expect(screen.getByTestId("home-done").textContent).toContain("Вышла статья на сайте");
    expect(screen.getByTestId("home-next").textContent).toContain("По плану до 03.01 осталось 2 статьи");
    // цели-заявки не выбраны: у лучших статей только визиты, без заявок
    expect(screen.getByTestId("home-top").textContent).toContain("визиты из поиска 28");
    expect(screen.getByTestId("home-top").textContent).not.toContain("заявки");
    // визиты Метрики называются визитами, клики поисковиков переходами с названием поисковика (как в «Аналитике»):
    // одно слово не обозначает две методики
    expect(tile("visits")!.textContent).toContain("Визиты из поиска через статьи");
    expect(tile("visits")!.textContent).not.toMatch(/[Пп]ереход/);
    expect(tile("leads")!.textContent).not.toMatch(/[Пп]ереход/);
    expect(tile("gclicks")!.textContent).toContain("Переходы из Google по статьям");
    expect(tile("improved")!.textContent).toContain("Улучшено статей");
  });

  it("Google не подключен: плиток Google нет ни в работе, ни в результате, ни у всего сайта", async () => {
    await show({ ...base, google_available: true }, { getHomeResults: vi.fn().mockResolvedValue(res28()) });
    await waitFor(() => expect(tile("published")).toBeTruthy());
    expect(tile("in_search_google")).toBeNull();
    expect(tile("gclicks")).toBeNull();
    expect(tile("site_g_clicks")).toBeNull();
    // о Google говорит только шаг запуска «по желанию», в сводке и у всего сайта повторов нет
    const sum = screen.getByRole("heading", { name: "Работа и результаты" }).closest("section")!;
    expect(sum.textContent).not.toMatch(/Google/);
  });

  it("один период на экран: смена периода перечитывает сводку, весь сайт и выводы за тот же период", async () => {
    const api = await show(base, { getHomeResults: vi.fn((p: MetricPeriod) => Promise.resolve({ ...res28(), period: p })) });
    await waitFor(() => expect(tile("published")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(api.getHomeResults).toHaveBeenCalledWith("90"));
    await waitFor(() => expect(api.getInsights).toHaveBeenCalledWith("90"));
    expect(api.getMetricPeriods.mock.calls.filter((c: unknown[]) => c[1] === "90").map((c: unknown[]) => c[0]).sort()).toEqual(["goals", "search"]);
  });

  it("весь сайт: число, плашка изменения по правилам колебаний, причина без числа", async () => {
    await show(base, {
      getHomeResults: vi.fn().mockResolvedValue(res28()),
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) =>
        Promise.resolve(s === "search" ? ok(s, p, { clicks: 576, impressions: 17245 }) : closed(s, p, "no_data", "counter_not_selected"))),
    });
    await waitFor(() => expect(tile("site_ya_clicks")?.textContent).toContain("576"));
    expect(tile("site_ya_clicks")!.querySelector(".delta")).toBeTruthy();
    await waitFor(() => expect(tile("site_visits")!.textContent).toContain("Не выбран счетчик Метрики"));
    // Главная не повторяет графики «Аналитики»: у плиток всего сайта нет мини-графика
    expect(tile("site_ya_clicks")!.querySelector("svg")).toBeNull();
    expect(tile("site_ya_clicks")!.textContent).not.toContain("без контрольного сравнения");
  });

  it("числа есть не за весь период: дату говорит плитка, строки о том же нет; нет дней хотя бы у одной плитки, причина названа", async () => {
    const short = (s: MetricDaySource, p: MetricPeriod, leads: number | null): MetricPeriods => ({
      ...closed(s, p, "no_data", "history_short"), title: "Яндекс Метрика", data_from: "2026-12-10",
      current: null, days: ["2026-12-09", "2026-12-10", "2026-12-11"].map((day, i) => (i ? { day, state: "ok" as const, values: { visits_no_robots: 7, leads } } : { day, state: "empty" as const, values: null })),
    });
    const draw = (leads: number | null) => show(base, {
      getHomeResults: vi.fn().mockResolvedValue(res28()),
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) => Promise.resolve(s === "goals" ? short(s, p, leads) : ok(s, p, { clicks: 576 }))),
    });
    await draw(1);
    await waitFor(() => expect(tile("site_visits")!.textContent).toContain("14"));
    expect(tile("site_visits")!.textContent).toContain("с 10.12");
    expect(document.querySelector('[data-note="goals"]')).toBeNull();
    cleanup();
    await draw(null);
    await waitFor(() => expect(document.querySelector('[data-note="goals"]')?.textContent).toContain("Числа есть только с 10.12.2026"));
  });

  it("«с начала работы»: изменение всего сайта подписано «без контрольного сравнения» (решения 148, 864)", async () => {
    await show(base, {
      getHomeResults: vi.fn((p: MetricPeriod) => Promise.resolve({ ...res28(), period: p })),
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) => Promise.resolve(ok(s, p, s === "search" ? { clicks: 576 } : { visits_no_robots: 1561, leads: 12 }))),
    });
    await waitFor(() => expect(tile("site_ya_clicks")?.textContent).toContain("576"));
    fireEvent.click(screen.getByRole("button", { name: "С начала работы" }));
    for (const id of ["site_ya_clicks", "site_visits", "site_leads"]) {
      await waitFor(() => expect(tile(id)!.textContent).toContain("без контрольного сравнения"));
    }
  });

  it("сбой сводки не роняет экран: «Нет данных» и повтор, весь сайт и план на месте", async () => {
    const getHomeResults = vi.fn().mockRejectedValue(new Error("500"));
    await show(base, { getHomeResults });
    await waitFor(() => expect(screen.getByText("Нет данных: не удалось загрузить результаты.")).toBeTruthy());
    expect(screen.getByTestId("v10-metrics")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "План следующего месяца" })).toBeTruthy();
    getHomeResults.mockResolvedValue(res28());
    const results = screen.getByRole("heading", { name: "Работа и результаты" }).closest("section")!;
    fireEvent.click(within(results).getByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(tile("published")).toBeTruthy());
  });

  it("сайта нет: одна строка вместо сводки, числа не запрашиваются", async () => {
    const api = await show({ ...base, site: null });
    expect(await screen.findByTestId("results-no-site")).toBeTruthy();
    expect(api.getHomeResults).not.toHaveBeenCalled();
    expect(api.getMetricPeriods).not.toHaveBeenCalled();
    expect(document.querySelector("[data-tile]")).toBeNull();
  });

  it("правки сайта не включены: плитку «Улучшено статей» видит команда, клиент нет", async () => {
    const off = { getHomeResults: vi.fn().mockResolvedValue(res28((r) => { r.work.improved = { status: "no_data", reason: "not_enabled", period: null, total: null }; })) };
    await show({ ...base, platform_role: "admin" }, off);
    await waitFor(() => expect(tile("improved")).toBeTruthy());
    document.body.innerHTML = "";
    await show(base, off);
    await waitFor(() => expect(tile("published")).toBeTruthy());
    expect(tile("improved")).toBeNull();
  });

  it("от клиента ничего не нужно: прямо пишем, что Echo AI продолжает работу сам", async () => {
    await show(base, { getHomeResults: vi.fn().mockResolvedValue(res28()) });
    expect(await screen.findByTestId("home-calm")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Нужно от вас" })).toBeNull();
  });

  it("сайт отключен: «Echo AI продолжает работу сам» не пишем (№1206, замечание 41)", async () => {
    await show({ ...base, client: { ...base.client, site_off: { at: "2026-12-17T10:00:00Z" } } } as Me, { getHomeResults: vi.fn().mockResolvedValue(res28()) });
    await waitFor(() => expect(screen.getByTestId("home-next")).toBeTruthy());
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId("home-calm")).toBeNull();
  });

  it("выводы не загрузились: не пишем «ничего не нужно», а говорим «нет данных» (приемка С4)", async () => {
    await show(base, { getHomeResults: vi.fn().mockResolvedValue(res28()), getInsights: vi.fn().mockRejectedValue(new Error("boom")) });
    expect(await screen.findByTestId("home-need-unknown")).toBeTruthy();
    expect(screen.queryByTestId("home-calm")).toBeNull();
  });

  it("приглашенному клиенту плитка заявок без ссылки на цели: этой строки в «Настройках» у него нет", async () => {
    await show({ ...base, membership_role: "member", decides: true }, {
      getHomeResults: vi.fn().mockResolvedValue(res28()),
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) =>
        Promise.resolve(s === "goals" ? ok(s, p, { visits_no_robots: 1561, leads: null }) : ok(s, p, { clicks: 576 }))),
    });
    await waitFor(() => expect(tile("site_leads")?.textContent).toContain("цели-заявки не отмечены"));
    expect(within(tile("site_leads")!).queryByRole("link")).toBeNull();
  });

  it("цели-заявки выбрал сервис: плитка без числа не зовет выбирать их заново", async () => {
    await show({ ...base, site: { ...base.site!, lead_goals_state: "auto" } }, {
      getHomeResults: vi.fn().mockResolvedValue(res28()),
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) =>
        Promise.resolve(s === "goals" ? ok(s, p, { visits_no_robots: 1561, leads: null }) : ok(s, p, { clicks: 576 }))),
    });
    await waitFor(() => expect(tile("site_leads")?.textContent).toContain("посчитаны не за все дни"));
    expect(within(tile("site_leads")!).queryByRole("link")).toBeNull();
  });

  it("ноль заявок это число, а не причина", async () => {
    await show(base, {
      getHomeResults: vi.fn().mockResolvedValue(res28()),
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) => Promise.resolve(s === "goals" ? ok(s, p, { visits_no_robots: 1561, leads: 0 }) : ok(s, p, { clicks: 576 }))),
    });
    await waitFor(() => expect(tile("site_leads")?.textContent).toMatch(/\b0\b/));
    expect(tile("site_leads")!.textContent).not.toContain("Нет данных");
  });

  it("заявки всего сайта без числа: причина со ссылкой, не «0» (приемка F8)", async () => {
    await show(base, {
      getHomeResults: vi.fn().mockResolvedValue(res28()),
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) =>
        Promise.resolve(s === "goals" ? ok(s, p, { visits_no_robots: 1561, leads: null }) : ok(s, p, { clicks: 576 }))),
    });
    await waitFor(() => expect(tile("site_leads")?.textContent).toContain("цели-заявки не отмечены"));
    expect(tile("site_leads")!.textContent).not.toMatch(/\b0\b/);
    expect(within(tile("site_leads")!).getByRole("link").getAttribute("href")).toBe("/settings#lead-goals");
  });

  it("цели-заявки не выбраны: у лучших статей заявок нет вовсе, даже нулем (приемка F9)", async () => {
    await show(base, {
      getHomeResults: vi.fn().mockResolvedValue(res28((r) => {
        r.results.articles.metrika!.values.leads = null;
        r.results.articles.metrika!.leads_reason = "not_chosen";
        r.results.articles.top[0].leads = 0;
      })),
    });
    await waitFor(() => expect(screen.getByTestId("home-top")).toBeTruthy());
    expect(screen.getByTestId("home-top").textContent).not.toContain("заявки");
  });

  it("нет вышедших статей: плитки Метрики показывают причину, а не числа (приемка F21)", async () => {
    await show(base, { getHomeResults: vi.fn().mockResolvedValue(res28((r) => { r.results.articles.reason = "no_articles"; })) });
    await waitFor(() => expect(tile("visits")).toBeTruthy());
    expect(tile("visits")!.textContent).not.toContain("64");
    expect(tile("leads")!.textContent).not.toMatch(/\b3\b/);
  });

  it("честные оговорки на месте: рост сайта не приписывается, статьи входят в число сайта, «на сайте N», «до начала работы» (F12, F15, F17, F24, F25)", async () => {
    await show(base, {
      getHomeResults: vi.fn().mockResolvedValue(res28((r) => {
        r.work.published = { period: 4, site: 3, total: 6 };
        r.work.improved = { status: "ok", reason: null, period: 1, total: 2 };
        r.history = [{ month: "2026-11", published: 2, cumulative: 3, before: 1 }, { month: "2026-12", published: 3, cumulative: 6, before: null }];
      })),
    });
    await waitFor(() => expect(tile("published")).toBeTruthy());
    const sum = screen.getByRole("heading", { name: "Работа и результаты" }).closest("section")!;
    expect(sum.textContent).toContain("рост остального сайта нам не приписывается");
    const split = screen.getByTestId("home-split");
    fireEvent.click(within(split).getByRole("button"));
    expect(split.textContent).toContain("входят в это число, а не добавляются");
    expect(tile("published")!.textContent).toContain("на сайте 3");
    expect(tile("improved")!.querySelector(".kpi-value, .hm-value, strong")?.textContent ?? tile("improved")!.textContent).toContain("1");
    expect(tile("improved")!.textContent).toContain("всего 2");
    expect(document.body.textContent).toContain("1 до начала работы");
    await waitFor(() => expect(screen.getByTestId("home-top").textContent).toContain("визиты из поиска 28, заявки 2"));
  });

  it("«Нужно от вас» одним блоком: цели-заявки из выводов и правки, ждущие согласия; спокойной строки нет", async () => {
    await show(base, {
      getHomeResults: vi.fn().mockResolvedValue(res28((r) => { r.planned.edits_waiting = 2; })),
      getInsights: vi.fn((p: MetricPeriod) => Promise.resolve({ period: p, caption: "", status: "ok", changes: [], not_compared: [], context: null, google_hidden: false, nothing_to_do: false,
        actions: [{ code: "lead_goals", kind: "client", system: "yandex", text: "Отметьте в Метрике цели, которые считаются заявками.", link: "/settings#lead-goals", link_text: "Выбрать цели-заявки" }] })),
    });
    const need = (await screen.findByRole("heading", { name: "Нужно от вас" })).closest("section")!;
    expect(within(need).getByText("Отметьте цели-заявки")).toBeTruthy();
    expect(within(need).getByText("Правки статей ждут вашего согласия: 2")).toBeTruthy();
    expect(within(need).getByRole("link", { name: "Открыть правки" }).getAttribute("href")).toBe("/edit");
    await waitFor(() => expect(screen.getByTestId("home-next")).toBeTruthy());
    expect(screen.queryByTestId("home-calm")).toBeNull();
  });

  it("режим поддержки: числа Google не запрашиваются, замеры нейросетей и результаты статей тоже", async () => {
    const api = await show({ ...withGoogle, support: { expires_at: "2026-12-16T12:00:00Z" } }, { getHomeResults: vi.fn().mockResolvedValue(res28()) });
    await screen.findByRole("heading", { name: "Нейросети" });
    expect(api.getAiResults).not.toHaveBeenCalled();
    expect(api.listPublishedResults).not.toHaveBeenCalled();
    await waitFor(() => expect(api.getMetricPeriods).toHaveBeenCalled());
    expect(api.getMetricPeriods.mock.calls.map((c: unknown[]) => c[0])).not.toContain("google_search");
    expect(tile("in_search_google")).toBeNull();
  });
});

describe("Главная: план и нейросети", () => {
  beforeEach(() => window.localStorage.clear());
  it("план: сколько тем и ждет ли согласования; кнопка на /strategy", async () => {
    const strategy = { site: "x", stale: [], versions: [], topic_set: null, vetoes: [], builds_left: 3, strategy: { version: 2, built_at: null, plan_sha: "s", approved: false, approved_at: null, result: { month_plan: { status: "ok", reason: null, month_articles: 4, topics: ["t1", "t2", "t3"] }, topics: [{ key: "t1" }, { key: "t2" }, { key: "t3" }] } } };
    await show(base, { getStrategy: vi.fn().mockResolvedValue(strategy) });
    expect((await screen.findByText(/В плане 3 темы/)).textContent).toContain("Ждет вашего согласования.");
    expect(screen.getByRole("link", { name: "Открыть план" }).getAttribute("href")).toBe("/strategy");
  });

  it("план согласует система: от клиента ничего не нужно", async () => {
    const strategy = { site: "x", auto_approve: true, stale: [], versions: [], topic_set: null, vetoes: [], builds_left: 3, strategy: { version: 2, built_at: null, plan_sha: "s", approved: false, approved_at: null, result: { month_plan: { status: "ok", reason: null, month_articles: 4, topics: ["t1"] }, topics: [{ key: "t1" }] } } };
    await show(base, { getStrategy: vi.fn().mockResolvedValue(strategy) });
    const text = (await screen.findByText(/В плане 1 тема/)).textContent;
    expect(text).toContain("Согласуем его сами");
    expect(text).not.toContain("Ждет вашего");
  });

  it("план не собран и замера нейросетей не было: честные пустые состояния", async () => {
    await show(base);
    expect(await screen.findByText("План еще не собран.")).toBeTruthy();
    expect(await screen.findByText("Первого замера еще не было.")).toBeTruthy();
  });

  it("нейросети: «упомянули в X из Y ответов» только по системам с выводом", async () => {
    const run = (conclusion: boolean) => ({ planned_for: "2026-12-14", measured_on: "2026-12-14", status: "done", panel_version: 1, conclusion, mention_share: null, link_share: null, note: null, general_total: 3, general_answered: 3, branded: { total: 0, answered: 0, linked: 0 }, series_break: false });
    const ans = (system: string, mentioned: boolean | null) => ({ system, kind: "search", status: mentioned === null ? "no_answer" : "ok", mentioned, linked: false });
    const ai = {
      panel_version: 1, next_planned: null,
      systems: [{ system: "alice", kind: "search", model: null, model_version: null, region_applied: null, history: [run(true)] }, { system: "perplexity", kind: "search", model: null, model_version: null, region_applied: null, history: [run(false)] }],
      questions: [
        { key: "g1", kind: "general", text: "", answers: [ans("alice", true), ans("perplexity", true)] },
        { key: "g2", kind: "general", text: "", answers: [ans("alice", false), ans("perplexity", true)] },
        { key: "g3", kind: "general", text: "", answers: [ans("alice", null), ans("perplexity", true)] },
        { key: "b1", kind: "branded", text: "", answers: [ans("alice", true), ans("perplexity", true)] },
      ],
    };
    await show(base, { getAiResults: vi.fn().mockResolvedValue(ai) });
    const line = await waitFor(() => {
      const el = document.querySelector('[data-ai-system="alice"]');
      expect(el).toBeTruthy();
      return el!;
    });
    expect(line.textContent).toBe("Алиса AI: упомянули сайт в 1 из 2 ответов 14.12.2026");
    expect(document.querySelector('[data-ai-system="perplexity"]')).toBeNull();
  });

  it("участник без прав владельца: план «ждет согласования владельцем проекта»", async () => {
    const strategy = { site: "x", stale: [], versions: [], topic_set: null, vetoes: [], builds_left: 3, strategy: { version: 2, built_at: null, plan_sha: "s", approved: false, approved_at: null, result: { month_plan: { status: "ok", reason: null, month_articles: 4, topics: ["t1"] }, topics: [{ key: "t1" }] } } };
    await show({ ...base, membership_role: "member" }, { getStrategy: vi.fn().mockResolvedValue(strategy) });
    expect((await screen.findByText(/В плане 1 тема/)).textContent).toContain("Ждет согласования владельцем проекта.");
  });
});
describe("Главная: запуск", () => {
  beforeEach(() => window.localStorage.clear());

  it("обязательные шаги пройдены: одна строка подключений, подзаголовок про сайт; шаги по желанию карточку не держат", async () => {
    await show({ ...base, google_available: true });
    await waitFor(() => expect(document.querySelector('[data-launch="line"]')).toBeTruthy());
    expect(screen.queryByRole("heading", { name: "Запуск" })).toBeNull();
    expect(screen.getByRole("heading", { name: "ventprom.example" })).toBeTruthy();
    expect(screen.getByTestId("conn-summary").textContent).toMatch(/^Подключения: /);
  });

  it("обязательный шаг не сделан: карточка «Запуск», счетчик на ней один (Issue #1778, п. 13)", async () => {
    await show(base, { getBrief: vi.fn().mockResolvedValue({ data: {}, updated_at: null }) });
    await screen.findByRole("heading", { name: "Запуск" });
    const card = document.querySelector('[data-launch="card"]')!;
    expect(card.textContent).not.toMatch(/выполнено/);
    expect(card.querySelectorAll('[data-testid="conn-summary"]')).toHaveLength(1);
  });
});

describe("Главная: график показателей", () => {
  it("за период нет данных: график это поясняет", async () => {
    await show(base, {
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) => Promise.resolve(closed(s, p, "no_data", "incomplete_period"))),
    });
    const chart = await screen.findByTestId("v10-chart");
    expect(await within(chart).findByText("За этот период нет данных по дням")).toBeTruthy();
    expect(within(chart).queryByRole("checkbox")).toBeNull();
    expect(screen.queryByTestId("v10-wait")).toBeNull();
  });

  const setup = (code: boolean, status = "active", needs: string[] = []) => ({ site: "https://ventprom.example", yandex: true, held: false, status, steps: { counter: true, webmaster: false, code, data: false }, needs: needs.map((code) => ({ code })), consent: null, offer: { version: "1", actions: [] } });
  const never = (reason: string) => vi.fn((s: MetricDaySource, p: MetricPeriod) => Promise.resolve(closed(s, p, reason === "first_collect" ? "pending" : "no_data", reason)));
  it.each([
    ["счетчика на сайте нет", "not_collected_yet", {}, setup(false), "Числа появятся, когда счетчик заработает на сайте.", false],
    ["счетчик не выбран, его ведет настройка", "counter_not_selected", { metrika_counter_id: null }, setup(false), "Числа появятся после настройки счетчика.", false],
    ["счетчик не выбран, настройка ждет https", "counter_not_selected", { metrika_counter_id: null }, setup(false, "active", ["site_no_https"]), "Числа появятся после настройки счетчика.", false],
    ["подходящих счетчиков два, выбирает человек", "counter_not_selected", { metrika_counter_id: null }, setup(false, "active", ["choose_counter"]), "Числа появятся, когда вы выберете счетчик Метрики. Выбрать счетчик", false],
    ["счетчик не выбран, настройка остановилась", "counter_not_selected", { metrika_counter_id: null }, setup(false, "expired"), "Числа появятся, когда вы выберете счетчик Метрики. Выбрать счетчик", false],
    ["счетчик не выбран, настройка не идет", "counter_not_selected", { metrika_counter_id: null }, setup(false, "off"), "Числа появятся, когда вы выберете счетчик Метрики. Выбрать счетчик", false],
    ["счетчик стоит", "not_collected_yet", {}, setup(true), "Числа появятся после первого сбора, он идет раз в сутки.", true],
    ["счетчик выбран руками, настройка не идет", "not_collected_yet", {}, setup(false, "off"), "Числа появятся после первого сбора, он идет раз в сутки.", true],
    ["идет первый сбор", "first_collect", {}, setup(false), "Собираем первые числа, обычно это несколько минут.", true],
  ])("чисел еще не было, %s: одна строка вместо пустых плиток (Issue #1206)", async (_name, reason, site, ready, text, fresh) => {
    await show({ ...base, site: { ...base.site!, ...site } }, { getMetricPeriods: never(reason), getSiteSetup: vi.fn().mockResolvedValue(ready) });
    expect((await screen.findByTestId("v10-wait")).textContent).toBe(text);
    expect(screen.queryByTestId("v10-chart")).toBeNull();
    expect(screen.queryByText("Настроить показатели")).toBeNull();
    expect(screen.queryAllByRole("heading", { name: "Сейчас на сайте" }).length > 0).toBe(fresh);
  });

  it("Яндекс не подключен: строка зовет подключить его, ход настройки не спрашиваем", async () => {
    const getSiteSetup = vi.fn();
    await show({ ...base, connections: [] }, { getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) => Promise.resolve(closed(s, p, "not_connected", "not_connected"))), getSiteSetup });
    expect((await screen.findByTestId("v10-wait")).textContent).toBe("Числа появятся после подключения Яндекса.");
    expect(getSiteSetup).not.toHaveBeenCalled();
  });

  it("доступ Яндекса отвалился до первого сбора: это неполадка, а не ожидание", async () => {
    await show({ ...base, connections: [{ ...base.connections[0], provider: "yandex", status: "action_required", reason: "refresh_rejected" }] }, { getMetricPeriods: never("not_collected_yet") });
    expect(await screen.findByText("Собираем первые данные")).toBeTruthy();
    expect(screen.queryByTestId("v10-wait")).toBeNull();
  });

  it("Google подключен, Яндекса нет: числам Google нужен только первый сбор", async () => {
    await show({ ...withGoogle, connections: withGoogle.connections.filter((c) => c.provider === "google"), site: { ...base.site!, gsc_site_url: "sc-domain:ventprom.example" } }, {
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) => Promise.resolve(s.startsWith("google_") ? closed(s, p, "no_data", "not_collected_yet") : closed(s, p, "not_connected", "not_connected"))) });
    expect((await screen.findByTestId("v10-wait")).textContent).toBe("Числа появятся после первого сбора, он идет раз в сутки.");
  });

  it("другой период: строка не мигает пустыми плитками, пока идет запрос", async () => {
    const load = never("not_collected_yet");
    await show(base, { getMetricPeriods: load, getSiteSetup: vi.fn().mockResolvedValue(setup(false)) });
    await screen.findByTestId("v10-wait");
    load.mockImplementation(() => new Promise(() => undefined));
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(load).toHaveBeenCalledWith("goals", "90"));
    expect(screen.getByTestId("v10-wait").textContent).toBe("Числа появятся, когда счетчик заработает на сайте.");
    expect(screen.queryByTestId("v10-chart")).toBeNull();
  });

  it("настройка остановилась по сроку без счетчика; данные уже шли; прежние числа есть", async () => {
    await show(base, { getMetricPeriods: never("not_collected_yet"), getSiteSetup: vi.fn().mockResolvedValue(setup(false, "expired")) });
    expect((await screen.findByTestId("v10-wait")).textContent).toBe("Числа появятся, когда счетчик заработает на сайте.");
    expect(screen.queryByText("Сейчас на сайте")).toBeTruthy(); // код могли поставить без настройки: свежие визиты не прячем
    const flowing = setup(false);
    expect(numbersWait(base, { ...flowing, steps: { ...flowing.steps, data: true } } as never)).toBe("collect");
    cleanup();
    await show(base, { getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) => Promise.resolve({ ...ok(s, p, { visits_no_robots: 5, clicks: 2 }), status: "no_data", reason: "not_collected_yet" })) });
    expect(await screen.findByText("Собираем первые данные")).toBeTruthy();
    expect(screen.queryByTestId("v10-wait")).toBeNull();
  });

  it("у одного источника числа есть или он в сбое: экран прежний", async () => {
    await show(base, { getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) => Promise.resolve(s === "goals" ? closed(s, p, "no_data", "not_collected_yet") : closed(s, p, "error", "forbidden"))) });
    expect(await screen.findByTestId("v10-chart")).toBeTruthy();
    expect((await screen.findAllByText("Нет доступа к данным", { exact: false })).length).toBe(2); // у переходов и у показов
    expect(screen.queryByTestId("v10-wait")).toBeNull();
  });

  it("выбор плитки меняет график, пропуск дня остается пропуском", async () => {
    await show(base, {
      getMetricPeriods: vi.fn((source: MetricDaySource, period: MetricPeriod) => Promise.resolve(ok(source, period,
        source === "goals" ? { visits_no_robots: 12, leads: 2 } : { clicks: 8, impressions: 20 }, {
          days: [
            { day: "2026-11-18", state: "ok", values: { visits_no_robots: 12, leads: 2, clicks: 8, impressions: 20 } },
            { day: "2026-11-19", state: "missing", values: null },
          ],
        }))),
      getChartMarkers: vi.fn().mockResolvedValue({ markers: [], truncated: false }),
    });
    const metrics = screen.getByTestId("v10-metrics");
    const visits = await within(metrics).findByRole("button", { name: /Визиты людей/ });
    expect(visits.getAttribute("aria-pressed")).toBe("true");
    const leads = within(metrics).getByRole("button", { name: /Заявки/ });
    fireEvent.click(leads);
    expect(leads.getAttribute("aria-pressed")).toBe("true");
    expect(visits.getAttribute("aria-pressed")).toBe("false");
    const chart = screen.getByTestId("v10-chart");
    expect(within(chart).getByRole("heading", { name: "Заявки по дням" })).toBeTruthy();
    expect(chart.querySelector('[data-role="gap"]')).toBeTruthy();
    expect(within(chart).getByText(/Пока есть данные за один день/)).toBeTruthy();
  });

  it("в поддержке не запрашивает показатели Google", async () => {
    const api = await show({ ...withGoogle, support: { admin_id: "admin", expires_at: "2027-01-01T00:00:00Z" } } as Me);
    await waitFor(() => expect(api.getMetricPeriods).toHaveBeenCalled());
    expect(api.getMetricPeriods.mock.calls.every((c: unknown[]) => c[0] === "search" || c[0] === "goals")).toBe(true);
    expect(screen.queryByRole("button", { name: /Переходы из Google/ })).toBeNull();
  });
});

describe("Главная: источники визитов", () => {
  it("показывает доли из ответа и повторяет запрос после сбоя", async () => {
    const line = (key: string, label: string, visits: number | null) => ({ key, label, visits, leads: null, previous: null, change: null });
    const getTrafficSources = vi.fn().mockRejectedValueOnce(new Error("сбой")).mockResolvedValue({
      status: "ok", reason: null, days: 28, period: { from: "2026-11-18", to: "2026-12-15" },
      total: line("total", "Все визиты", 100),
      rows: [line("search_yandex", "Яндекс", 20), line("search_google", "Google", 10), line("search_other", "Другие", 0), line("direct", "Прямые заходы", 70)],
      ai: [], notes: [],
    });
    await show(base, { getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) => Promise.resolve(ok(s, p, { visits_no_robots: 12, clicks: 8 }))), getTrafficSources });
    const traffic = screen.getByTestId("v10-traffic");
    fireEvent.click(await within(traffic).findByRole("button", { name: "Повторить" }));
    await within(traffic).findByText("30%");
    expect(within(traffic).getByText("70%")).toBeTruthy();
    expect(getTrafficSources).toHaveBeenCalledWith(28);
    expect(getTrafficSources).toHaveBeenCalledTimes(2);
  });
});

describe("Главная: периоды показателей", () => {
  it("свои даты применяются только после проверки, сводка остается за отдельный период", async () => {
    const getTrafficSources = vi.fn().mockResolvedValue(null);
    const api = await show(base, { getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) => Promise.resolve(ok(s, p, { visits_no_robots: 12, clicks: 8 }))), getTrafficSources });
    await waitFor(() => expect(api.getMetricPeriods).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByRole("button", { name: "Свои даты" }));
    const form = screen.getByRole("form", { name: "Свои даты" });
    fireEvent.click(within(form).getByRole("button", { name: "Показать" }));
    expect(within(form).getByRole("alert")).toBeTruthy();
    expect(api.getMetricPeriods).toHaveBeenCalledTimes(2);
    fireEvent.change(within(form).getByLabelText("С"), { target: { value: "2025-01-01" } });
    fireEvent.change(within(form).getByLabelText("По"), { target: { value: "2025-01-14" } });
    fireEvent.click(within(form).getByRole("button", { name: "Показать" }));
    const range = { from: "2025-01-01", to: "2025-01-14" };
    await waitFor(() => expect(api.getMetricPeriods).toHaveBeenCalledWith("goals", "custom", { range }));
    expect(api.getMetricPeriods).toHaveBeenCalledTimes(4);
    expect(getTrafficSources).toHaveBeenCalledWith(28, { range });
    expect(api.getHomeResults).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("home-summary-period").textContent).toContain("28 дней");
  });

  it("7 дней передаются как диапазон по Москве", async () => {
    const api = await show(base, { getTrafficSources: vi.fn().mockResolvedValue(null) });
    fireEvent.click(screen.getByRole("button", { name: "7 дней" }));
    await waitFor(() => expect(api.getMetricPeriods).toHaveBeenCalledWith("goals", "custom", { range: expect.any(Object) }));
    const calls = api.getMetricPeriods.mock.calls as unknown as unknown[][];
    const call = calls.find((c) => c[1] === "custom")!;
    const r = (call[2] as { range: { from: string; to: string } }).range;
    expect((Date.parse(r.to) - Date.parse(r.from)) / 86400_000).toBe(6);
    expect(r.to).toBe(weekEnd());
  });
});

describe("«Обзор» с Google, пока счетчик заводит настройка (№1206)", () => {
  const me = { ...withGoogle, connections: [{ provider: "yandex", status: "connected", scopes: ["metrika:read", "metrika:write", "webmaster:verify"], delegated: true, updated_at: null }, withGoogle.connections[1]], site: { ...site, metrika_counter_id: null, webmaster_host_id: null } } as unknown as Me;
  const setup = (needs: string[]) => ({
    site: site.url, host: "ventprom.example", status: "active", busy: false, held: false, yandex: true, channel: null, consent: { at: null, version: "1", actions: ["counter_create", "webmaster_add"], source: "owner" }, offer: { version: "1", actions: [] },
    steps: { counter: false, webmaster: false, code: false, data: false }, needs: needs.map((code) => ({ code, reason: null, counters: [], url: null, connected: false, link: true })), values: {}, checked_at: null, next_at: null, deadline_at: null, journal: [],
  });
  const getMetricPeriods = vi.fn(async (s: MetricDaySource, p: MetricPeriod) => (s === "goals" ? closed(s, p, "action_required", "counter_not_selected") : s === "search" ? closed(s, p, "action_required", "host_not_selected") : google(s, p)));
  const google = (s: MetricDaySource, p: MetricPeriod) => ok(s, p, { clicks: 5, impressions: 50, position: 4, ctr: 10 }, { days: [{ day: "2026-12-10", state: "ok", values: { clicks: 5, impressions: 50, avg_position: 4 } }] });
  /** Google подключен, но и его чисел нет. */
  const noGoogle = vi.fn(async (s: MetricDaySource, p: MetricPeriod) => (s.startsWith("google_") ? closed(s, p, "no_data", "no_rows") : getMetricPeriods(s, p)));
  const getTrafficSources = vi.fn().mockResolvedValue({ status: "action_required", reason: "counter_not_selected", rows: [], ai: [], notes: [], total: null, period: null });
  const numbers = () => screen.getByTestId("v10-metrics").textContent ?? "";

  it("плитки, пояснения и источники визитов называют шаг настройки, выбирать не просят", async () => {
    await show(me, { getMetricPeriods: noGoogle, getTrafficSources, getSiteSetup: vi.fn().mockResolvedValue(setup(["check_account"])) });
    await waitFor(() => expect(tile("site_visits")?.textContent).toContain("Счетчик найдем или создадим сами"));
    expect(tile("site_visits")?.querySelector("a")?.getAttribute("href")).toBe("/connect#site-setup");
    expect(tile("site_ya_clicks")?.textContent).toContain("Сайт добавим в Вебмастер сами");
    // у четвертой плитки та же причина, под плитками ее не повторяем, график не советует другой период
    expect(tile("site_ya_impressions")?.textContent).toContain("Сайт добавим в Вебмастер сами");
    expect(document.querySelector("[data-note]")).toBeNull();
    expect(screen.getByTestId("v10-chart").textContent).toContain("чего они ждут, сказано в показателях выше");
    expect(numbers()).not.toMatch(/ыберите (его|другой)/);
    expect(document.querySelector(".v10-traffic")?.textContent).toContain("Счетчик найдем или создадим сами");
  });

  it("счетчик есть, кода на сайте нет: плитка ждет код и ведет на шаг настройки", async () => {
    const counted = { ...me, site: { ...me.site, metrika_counter_id: "11" } } as unknown as Me;
    const waiting = vi.fn(async (s: MetricDaySource, p: MetricPeriod) => (s === "goals" ? closed(s, p, "no_data", "not_collected_yet") : closed(s, p, "no_data", "no_rows")));
    await show(counted, { getMetricPeriods: waiting, getTrafficSources, getSiteSetup: vi.fn().mockResolvedValue(setup([])) });
    await waitFor(() => expect(tile("site_visits")?.textContent).toContain("Числа появятся, когда счетчик заработает на сайте"));
    expect(tile("site_visits")?.querySelector("a")?.textContent).toBe("Что сделать");
  });

  it("настройки нет: слова прежние", async () => {
    await show(me, { getMetricPeriods: noGoogle, getTrafficSources, getSiteSetup: vi.fn().mockResolvedValue(null) });
    await waitFor(() => expect(numbers()).toMatch(/Не выбран счетчик Метрики\./));
    expect(numbers()).not.toContain("создадим сами");
    expect(screen.getByTestId("v10-chart").textContent).toContain("Выберите другой период");
  });

  describe("чисел Яндекса нет, у Google есть (замечание 37)", () => {
    const labels = () => [...document.querySelectorAll('[data-testid="v10-metrics"] .kpi')].map((x) => x.querySelector(".kpi-label")?.textContent?.trim());
    const key = "echo.home.metrics.v1:c1:u";
    const over = (periods = getMetricPeriods) => ({ getMetricPeriods: periods, getTrafficSources, getSiteSetup: vi.fn().mockResolvedValue(setup(["check_account"])) });

    it("показаны переходы и показы Google с графиком, а почему молчит Яндекс, сказано по строке на источник", async () => {
      await show(me, over());
      await waitFor(() => expect(labels()).toEqual(["Показы в Google", "Переходы из Google"]));
      expect(screen.getByTestId("v10-chart").textContent).toContain("Показы в Google по дням");
      await waitFor(() => expect(document.querySelector('[data-note="goals"]')?.textContent).toContain("Счетчик найдем или создадим сами"));
      expect(document.querySelector('[data-note="goals"] a')?.getAttribute("href")).toBe("/connect#site-setup");
      expect(document.querySelectorAll("[data-note]")).toHaveLength(2);
      fireEvent.click(screen.getByText("Настроить показатели"));
      expect((screen.getByRole("checkbox", { name: "Показы в Google" }) as HTMLInputElement).checked).toBe(true);
      expect((screen.getByRole("checkbox", { name: "Визиты людей" }) as HTMLInputElement).checked).toBe(false);
    });

    it("свой набор человека не трогаем", async () => {
      window.localStorage.setItem(key, JSON.stringify(["goals:leads"]));
      try {
        await show(me, over());
        await waitFor(() => expect(tile("site_leads")).toBeTruthy());
        expect(labels()).toEqual(["Заявки"]);
        await waitFor(() => expect(tile("site_leads")?.textContent).toContain("Счетчик найдем или создадим сами"));
        expect(document.querySelector("[data-note]")).toBeNull();
        cleanup();
        window.localStorage.setItem(key, JSON.stringify(["search:avg_position"]));
        await show(me, over());
        await waitFor(() => expect(tile("search:avg_position")?.textContent).toContain("Сайт добавим в Вебмастер сами"));
      } finally { window.localStorage.removeItem(key); }
    });

    it("Яндекс не подключен: одна строка со ссылкой на «Подключения»", async () => {
      const off = vi.fn(async (s: MetricDaySource, p: MetricPeriod) => (s === "goals" || s === "search" ? closed(s, p, "not_connected", "yandex_not_connected") : getMetricPeriods(s, p)));
      await show({ ...me, connections: [me.connections[1]] } as unknown as Me, over(off));
      await waitFor(() => expect(labels()).toContain("Показы в Google"));
      const notes = document.querySelectorAll("[data-note]");
      expect(notes).toHaveLength(1);
      expect(notes[0].textContent).toBe("Яндекс не подключен: без него нет данных Метрики и Вебмастера. Подключения");
      expect(notes[0].querySelector("a")?.getAttribute("href")).toBe("/connect");
    });

    it("источники Яндекса молчат по-разному: строк две, одинаково по вине счетчика: одна", async () => {
      const differ = vi.fn(async (s: MetricDaySource, p: MetricPeriod) => (s === "goals" ? closed(s, p, "action_required", "refresh_rejected") : s === "search" ? closed(s, p, "error", "forbidden") : getMetricPeriods(s, p)));
      await show(me, over(differ));
      await waitFor(() => expect(document.querySelectorAll("[data-note]")).toHaveLength(2));
      cleanup();
      const both = vi.fn(async (s: MetricDaySource, p: MetricPeriod) => (s === "goals" || s === "search" ? closed(s, p, "no_data", "not_collected_yet") : getMetricPeriods(s, p)));
      await show({ ...me, site: { ...me.site, metrika_counter_id: "11", webmaster_host_id: "h" } } as unknown as Me, { ...over(both), getSiteSetup: vi.fn().mockResolvedValue(setup([])) });
      await waitFor(() => expect(document.querySelector("[data-note]")?.textContent).toBe("Яндекс: Числа появятся, когда счетчик заработает на сайте. Что сделать"));
      expect(document.querySelectorAll("[data-note]")).toHaveLength(1);
    });

    it("у Google не все дни периода (замечание 38): плитки и график его, причина под ними; дни Яндекса без строк не мешают", async () => {
      const part = vi.fn(async (s: MetricDaySource, p: MetricPeriod) => (s === "google_search" ? { ...google(s, p), status: "no_data" as const, reason: "incomplete_period", current: null }
        : { ...closed(s, p, "action_required", "counter_not_selected"), days: [{ day: "2026-12-10", state: "empty" as const, values: null }] }));
      await show(me, over(part));
      await waitFor(() => expect(labels()).toEqual(["Показы в Google", "Переходы из Google"]));
      expect(screen.getByTestId("v10-chart").textContent).toContain("Показы в Google по дням");
      expect(document.querySelector('[data-note="google_search"]')?.textContent?.length).toBeGreaterThan(20);
    });

    // так сервер отвечает за неполный период: current есть, но числа в нем пустые
    const partly = (s: MetricDaySource, p: MetricPeriod, values: Record<string, number | null> | null): MetricPeriods => ({
      ...ok(s, p, { visits_no_robots: null, leads: null, clicks: null, impressions: null }), status: "no_data", reason: "incomplete_period", changes: null,
      days: [{ day: "2026-12-10", state: values ? "ok" : "empty", values }],
    });
    const counted = { ...me, site: { ...me.site, metrika_counter_id: "11", webmaster_host_id: "h" } } as unknown as Me;
    const answers = (goals: Record<string, number | null> | null, gsc?: Record<string, number | null> | null) => vi.fn(async (s: MetricDaySource, p: MetricPeriod) =>
      (s === "goals" ? partly(s, p, goals) : s === "search" ? partly(s, p, null) : s === "google_search" && gsc !== undefined ? partly(s, p, gsc) : google(s, p)));

    it.each([
      ["Яндекс подключен, но пуст", answers(null), "Показы в Google"],
      ["у Метрики один день, итог есть только у Google", answers({ visits_no_robots: 3 }), "Показы в Google"],
      ["итогов нет ни у кого, дни есть у обоих", answers({ visits_no_robots: 3 }, { impressions: 9 }), "Визиты людей"],
      ["итогов нет ни у кого, дни только у Google", answers(null, { impressions: 9 }), "Показы в Google"],
    ])("%s", async (_name, periods, first) => {
      await show(counted, { ...over(periods as unknown as typeof getMetricPeriods), getSiteSetup: vi.fn().mockResolvedValue(null) });
      await waitFor(() => expect(screen.getByTestId("v10-chart").textContent).toContain(`${first} по дням`));
      expect(labels()[0]).toBe(first);
    });

    // замечание 44: сумма с даты начала чисел это тоже итог
    const started = (s: MetricDaySource, p: MetricPeriod, values: Record<string, number>): MetricPeriods => ({
      ...ok(s, p, {}), status: "no_data", reason: "history_short", data_from: "2026-12-10", current: { ...ok(s, p, {}).current!, values: { visits_no_robots: null, impressions: null, clicks: null } }, changes: null,
      days: [{ day: "2026-12-09", state: "empty", values: null }, { day: "2026-12-10", state: "ok", values }],
    });
    it("новый счетчик: визиты с даты начала важнее полного итога Google", async () => {
      const periods = vi.fn(async (s: MetricDaySource, p: MetricPeriod) => (s === "goals" ? started(s, p, { visits_no_robots: 3 }) : s === "search" ? partly(s, p, null) : google(s, p)));
      await show(counted, { ...over(periods as unknown as typeof getMetricPeriods), getSiteSetup: vi.fn().mockResolvedValue(null) });
      await waitFor(() => expect(tile("site_visits")?.textContent).toContain("с 10.12.2026"));
      expect(labels()[0]).toBe("Визиты людей");
    });
    it("новый сайт в Google: на плитке один период, с даты начала", async () => {
      const periods = vi.fn(async (s: MetricDaySource, p: MetricPeriod) => (s === "google_search" ? started(s, p, { impressions: 9, clicks: 2 }) : partly(s, p, null)));
      await show(counted, { ...over(periods as unknown as typeof getMetricPeriods), getSiteSetup: vi.fn().mockResolvedValue(null) });
      await waitFor(() => expect(tile("site_g_clicks")?.textContent).toContain("с 10.12.2026"));
      expect(tile("site_g_clicks")?.textContent).not.toMatch(/ · .*\d{4} - /);
    });

    // Вебмастер у Яндекса считается наравне с Метрикой; число при отказе источника итогом не считается
    const silent = (s: MetricDaySource, p: MetricPeriod) => partly(s, p, null);
    it.each([
      ["итог есть у Вебмастера, у Метрики пусто", (s: MetricDaySource, p: MetricPeriod) => ok(s, p, { clicks: 4, impressions: 40 }), google, false],
      ["итогов нет, дни есть у Вебмастера и Google", (s: MetricDaySource, p: MetricPeriod) => partly(s, p, { clicks: 4, impressions: 40 }), (s: MetricDaySource, p: MetricPeriod) => partly(s, p, { impressions: 9 }), false],
      ["у Вебмастера числа при отказе источника", (s: MetricDaySource, p: MetricPeriod) => ({ ...ok(s, p, { clicks: 4, impressions: 40 }), status: "error" as const, reason: "forbidden" }), google, true],
    ])("%s", async (_name, wm, gsc, isGoogle) => {
      const periods = vi.fn(async (s: MetricDaySource, p: MetricPeriod) => (s === "search" ? wm(s, p) : s === "google_search" ? gsc(s, p) : silent(s, p)));
      await show(counted, { ...over(periods as unknown as typeof getMetricPeriods), getSiteSetup: vi.fn().mockResolvedValue(null) });
      await waitFor(() => expect(labels().length).toBeGreaterThan(1));
      await waitFor(() => expect(labels().includes("Показы в Google")).toBe(isGoogle));
      expect(labels().includes("Визиты людей")).toBe(!isGoogle);
    });

    it("дни у Google без чисел: набор прежний", async () => {
      await show(counted, { ...over(answers(null, { impressions: null, clicks: null }) as unknown as typeof getMetricPeriods), getSiteSetup: vi.fn().mockResolvedValue(null) });
      await waitFor(() => expect(tile("site_visits")).toBeTruthy());
      expect(labels()).not.toContain("Показы в Google");
    });

    it("смена периода: пока ждем ответ, набор Google не мелькает набором Яндекса", async () => {
      let hang = false;
      const slow = vi.fn((s: MetricDaySource, p: MetricPeriod) => (hang ? new Promise<MetricPeriods>(() => {}) : getMetricPeriods(s, p)));
      await show(me, over(slow as typeof getMetricPeriods));
      await waitFor(() => expect(labels()).toEqual(["Показы в Google", "Переходы из Google"]));
      hang = true;
      fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
      await waitFor(() => expect(slow.mock.calls.some(([, p]) => p === "90")).toBe(true));
      expect(labels()).toEqual(["Показы в Google", "Переходы из Google"]);
    });

    it("у Google есть только показы: пустой плитки переходов нет", async () => {
      const half = vi.fn(async (s: MetricDaySource, p: MetricPeriod) => (s === "google_search" ? ok(s, p, { clicks: null, impressions: 50 }) : getMetricPeriods(s, p)));
      await show(me, over(half));
      await waitFor(() => expect(labels()).toEqual(["Показы в Google"]));
    });

    it("визитов за период нет: «Сейчас на сайте» по-прежнему стоит над раскрытием", async () => {
      const quiet = vi.fn(async (s: MetricDaySource, p: MetricPeriod) => (s === "goals" ? closed(s, p, "no_data", "metrika_no_visits") : getMetricPeriods(s, p)));
      await show({ ...me, site: { ...me.site, metrika_counter_id: "11" } } as unknown as Me, over(quiet));
      await waitFor(() => expect(labels()).toContain("Показы в Google"));
      await waitFor(() => expect(screen.getByRole("region", { name: "Сейчас на сайте" }).closest("details")).toBeNull());
    });

    it("у Яндекса есть хоть одно число или он не ответил: набор прежний", async () => {
      for (const goals of [async (p: MetricPeriod) => ok("goals", p, { visits_no_robots: 5, leads: 1 }), async () => { throw new Error("500"); }]) {
        await show(me, over(vi.fn(async (s: MetricDaySource, p: MetricPeriod) => (s === "goals" ? goals(p) : getMetricPeriods(s, p)))));
        await waitFor(() => expect(tile("site_ya_clicks")).toBeTruthy());
        expect(labels()).not.toContain("Показы в Google");
        cleanup();
      }
    });
  });

  it("Google виден, но сервер предлагает только GA4: чисел Search Console не запрашиваем (Issue #761)", async () => {
    const getMetricPeriods = vi.fn((s: MetricDaySource, p: MetricPeriod) => Promise.resolve(ok(s, p, { visits_no_robots: 12, clicks: 8 })));
    await show({ ...withGoogle, google_offered: ["ga4"], connections: [...base.connections, { provider: "google", status: "connected", scopes: [GA4_SCOPE], updated_at: null }] }, { getMetricPeriods });
    await waitFor(() => expect(getMetricPeriods.mock.calls.map((c) => c[0])).toContain("search"));
    await waitFor(() => expect(screen.getByTestId("v10-metrics").querySelector('[data-source="search"][data-metric="clicks"]')!.textContent).toContain("8"));
    expect(getMetricPeriods.mock.calls.map((c) => c[0])).not.toContain("google_search");
    expect(screen.queryByText("Числа Google в режиме поддержки скрыты.")).toBeNull();
  });
});
