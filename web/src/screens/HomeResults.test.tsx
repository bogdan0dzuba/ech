import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me, MetricDaySource, MetricPeriod, MetricPeriods, PackageView } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import Home from "./Home";
import { homeStubs } from "./homeStubs";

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
  await screen.findByRole("heading", { name: /Здравствуйте/ });
  return api;
}
const tile = (id: string) => document.querySelector(`[data-tile="${id}"]`) as HTMLElement | null;
const tileReady = (id: string) => waitFor(() => expect(tile(id)?.querySelector(".skel")).toBeFalsy());

describe("Главная: результаты продвижения", () => {
  beforeEach(() => window.localStorage.clear());

  it("null у числа: «нет данных», не 0; есть число: формат ru-RU и изменение со знаком", async () => {
    await show(base, {
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) =>
        Promise.resolve(s === "search" ? ok(s, p, { clicks: null, impressions: 17245 }) : ok(s, p, { visits_no_robots: 1561, leads: 0 }))),
    });
    await tileReady("ya_clicks");
    const clicks = tile("ya_clicks")!;
    expect(within(clicks).getByText("нет данных")).toBeTruthy();
    expect(clicks.textContent).not.toMatch(/\b0\b/);
    // изменения у неизвестного числа нет: не «+0%»
    expect(clicks.textContent).not.toMatch(/%/);
    const shows = tile("ya_shows")!;
    expect(shows.textContent).toContain((17245).toLocaleString("ru-RU"));
    expect(shows.textContent).toContain("+12,5% к прошлым 28 дням");
    // настоящий ноль заявок это ноль, а не «нет данных»
    expect(within(tile("leads")!).getByText("0")).toBeTruthy();
    // Google не настроен на сервере: его плиток нет совсем
    expect(tile("g_clicks")).toBeNull();
  });

  it("Google без подключения: причина и ссылка, а не число; Яндекс и Google не складываются", async () => {
    const me: Me = { ...base, google_available: true };
    const api = await show(me, {
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) =>
        Promise.resolve(s.startsWith("google") ? closed(s, p, "no_data", "google_not_connected") : ok(s, p, { clicks: 576, impressions: 100, visits_no_robots: 5, leads: 1 }))),
    });
    await tileReady("g_clicks");
    const g = tile("g_clicks")!;
    expect(within(g).getByText(/Google не подключен/)).toBeTruthy();
    expect(within(g).getByRole("link").getAttribute("href")).toBe("/connect?step=google");
    expect(g.querySelector(".home-val")).toBeNull();
    expect(g.textContent).not.toMatch(/\d/);
    expect(tile("ya_clicks")!.textContent).toContain("576");
    expect(api.getMetricPeriods).toHaveBeenCalledWith("google_search", "28");
  });

  it("«С начала работы»: подпись «без контрольного сравнения», среднее за месяц, никакого «наш рост»; нет нулевой точки: причина словами", async () => {
    await show(withGoogle, {
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) =>
        Promise.resolve(
          s === "google_search" && p === "start"
            ? ok(s, p, { clicks: 40, impressions: 900 }, { previous: null, changes: null, compare_reason: "no_baseline" })
            : ok(s, p, { clicks: 30, impressions: 800, visits_no_robots: 50, leads: 2 }),
        )),
    });
    const btn = screen.getByRole("button", { name: "С начала работы" });
    expect(btn.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(btn);
    expect(btn.getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByTestId("start-note").textContent).toMatch(/в среднем за месяц, к исходному срезу до начала работы, без контрольного сравнения/);
    await waitFor(() => expect(tile("ya_clicks")!.textContent).toContain("к исходному срезу до начала работы"));
    expect(tile("ya_clicks")!.textContent).toContain("в среднем за месяц");
    await waitFor(() => expect(tile("g_clicks")!.textContent).toContain("сравнения нет: для Google исходного среза нет, в него входят только Яндекс и Метрика"));
    expect(document.body.textContent).not.toMatch(/наш рост|благодаря нам/i);
  });

  it("причины без чисел простыми словами: дата начала не назначена, меньше 28 дней, нет сбора, сбой источника, Google скрыт", async () => {
    await show(withGoogle, {
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) =>
        Promise.resolve(
          s === "search" ? closed(s, p, "no_data", p === "start" ? "start_unknown" : "not_collected_yet")
          : s === "goals" ? closed(s, p, p === "start" ? "no_data" : "error", p === "start" ? "too_early" : "internal")
          : closed(s, p, "no_data", "support_hidden"),
        )),
    });
    await tileReady("ya_clicks");
    expect(within(tile("ya_clicks")!).getByText("Числа появятся после первого сбора")).toBeTruthy();
    expect(within(tile("visits")!).getByText("Источник не ответил")).toBeTruthy();
    expect(within(tile("g_shows")!).getByText("Числа Google скрыты в режиме поддержки")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "С начала работы" }));
    await waitFor(() => expect(within(tile("ya_clicks")!).getByText("Дата начала работы не назначена")).toBeTruthy());
    await waitFor(() => expect(within(tile("leads")!).getByText("Меньше 28 дней с начала работы")).toBeTruthy());
  });

  it("сбой getMetricPeriods не роняет экран: «Нет данных: не удалось загрузить» и повтор; остальные блоки на месте", async () => {
    const getMetricPeriods = vi.fn().mockRejectedValue(new Error("500"));
    await show(base, { getMetricPeriods, getMetricHistory: vi.fn(() => { throw new Error("нет метода"); }) });
    await waitFor(() => expect(within(tile("ya_clicks")!).getByText("Нет данных: не удалось загрузить.")).toBeTruthy());
    expect(screen.getByRole("heading", { name: "Оплаченный пакет" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "План следующего месяца" })).toBeTruthy();
    expect(await screen.findByText("Пакет еще не назначен.")).toBeTruthy();
    // график: исключение при вызове тоже сбой блока
    await waitFor(() => expect(screen.getByText(/график Яндекса не загрузился/)).toBeTruthy());
    getMetricPeriods.mockImplementation((s: MetricDaySource, p: MetricPeriod) => Promise.resolve(ok(s, p, { clicks: 7, impressions: 9, visits_no_robots: 3, leads: 1 })));
    fireEvent.click(within(tile("ya_clicks")!).getByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(tile("ya_clicks")!.textContent).toContain("7"));
  });

  it("сайта нет: одна строка вместо плиток, числа не запрашиваются", async () => {
    const api = await show({ ...base, site: null });
    expect(await screen.findByTestId("results-no-site")).toBeTruthy();
    expect(api.getMetricPeriods).not.toHaveBeenCalled();
    expect(document.querySelector("[data-tile]")).toBeNull();
  });
});

describe("Главная: график переходов", () => {
  beforeEach(() => window.localStorage.clear());
  const day = (d: string, clicks: number | null) => ({ day: d, state: clicks === null ? ("empty" as const) : ("ok" as const), values: clicks === null ? null : { clicks } });

  it("две линии по дням периода, тот же период, что у плиток; Google не подключен: линии нет, причина", async () => {
    await show({ ...base, google_available: true }, {
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) =>
        Promise.resolve(s === "search" ? ok(s, p, { clicks: 12, impressions: 90 }, { days: [day("2026-12-01", 5), day("2026-12-02", null), day("2026-12-03", 7)] })
          : s === "google_search" ? closed(s, p, "no_data", "google_not_connected") : closed(s, p, "no_data", "not_collected_yet"))),
    });
    await screen.findByText("переходов за день");
    expect(screen.getByText("Яндекс", { selector: "figcaption span" })).toBeTruthy();
    expect(screen.queryByText("Google", { selector: "figcaption span" })).toBeNull();
    expect(document.querySelector('[data-block="search-chart"] [data-role="chart-note"]')!.textContent).toMatch(/^01\.12 – 03\.12, те же дни, что у чисел выше/);
    // название системы в причине с заглавной (#760): «google не подключен» было ошибкой
    const note = document.querySelector('[data-chart-note="Google"]');
    expect(note?.textContent).toMatch(/^Google: линии нет, Google не подключен\./);
    // пропуск рвет линию: точка-одиночка и отрезок, не ноль
    expect(document.querySelectorAll("figure polyline").length + document.querySelectorAll("figure circle").length).toBe(2);
  });

  it("смена периода меняет дни графика вместе с плитками (Issue #808), ряд окна сборщика не запрашивается", async () => {
    const days = (n: number) => Array.from({ length: n }, (_, i) => day(new Date(Date.UTC(2026, 8, 1) + i * 86_400_000).toISOString().slice(0, 10), i));
    const api = await show(base, {
      getMetricPeriods: vi.fn((s: MetricDaySource, p: MetricPeriod) =>
        Promise.resolve(s === "search" ? ok(s, p, { clicks: 12, impressions: 90 }, { days: days(p === "90" ? 90 : 28) }) : closed(s, p, "no_data", "not_collected_yet"))),
    });
    const rows = () => document.querySelectorAll('[data-block="search-chart"] tbody tr').length;
    await waitFor(() => expect(rows()).toBe(28));
    fireEvent.click(screen.getByRole("button", { name: "90 дней" }));
    await waitFor(() => expect(rows()).toBe(90));
    expect(api.getMetricHistory).not.toHaveBeenCalled();
  });
});

describe("Главная: пакет, статьи, план, нейросети", () => {
  beforeEach(() => window.localStorage.clear());
  const pkg: PackageView = {
    package: { title: "Старт", articles_per_month: 4, term_months: 3, started_on: "2026-11-01", opening_balance: 0, closed: false, closed_reason: null },
    ends_on: "2027-01-31",
    months: [
      { n: 1, from: "2026-11-01", to: "2026-11-30", state: "past", paid: 4, carried_in: 0, due: 4, prepared: 4, approved: 3, published: 3, shortfall: 1, carried_out: 1 },
      { n: 2, from: "2026-12-01", to: "2026-12-31", state: "current", paid: 4, carried_in: 1, due: 5, prepared: 2, approved: 1, published: 1, shortfall: null, carried_out: null },
      { n: 3, from: "2027-01-01", to: "2027-01-31", state: "future", paid: 4, carried_in: null, due: null, prepared: null, approved: null, published: null, shortfall: null, carried_out: null },
    ],
    totals: { paid: 12, opening_balance: 0, obligation: 12, published: 4, published_in_term: 4, remaining: 8 },
    after_term: null, pipeline: null, reasons: ["waiting_client_approval"], previous: [], plans: [],
  };

  it("без тарифа: одна строка «Пакет еще не назначен», без нулей", async () => {
    await show(base);
    const sec = (await screen.findByText("Пакет еще не назначен.")).closest("section")!;
    expect(sec.textContent).not.toMatch(/\b0\b/);
    expect(sec.querySelector(".home-months")).toBeNull();
  });

  it("тариф назначен: «Вышло X из Y статей» за весь срок из ответа сервера, полоса по месяцам, будущий месяц без нуля", async () => {
    await show(base, { getPackage: vi.fn().mockResolvedValue(pkg), listArticles: vi.fn().mockResolvedValue([{ id: "a", slug: "a", title: "Т", status: "in_review", publish_at: null, updated_at: "2026-12-01T00:00:00Z", publish_target: null }]) });
    expect((await screen.findByTestId("package-done")).textContent).toBe("Вышло 4 из 12 статей");
    const months = screen.getByRole("list", { name: "Статьи по месяцам пакета" });
    expect(within(months).getAllByRole("listitem")).toHaveLength(3);
    expect(within(months).getByText("Месяц 3: еще не начался")).toBeTruthy();
    expect(screen.getByText("Статьи ждут вашего согласования.")).toBeTruthy();
    // старая строка «Обзора» о статьях на решении осталась
    await screen.findByText(/Ждут вашего решения: 1\./);
  });

  it("лучшие статьи: до пяти по кликам Google за 28 дней после выхода, «рано судить» не ноль и не в списке", async () => {
    const w = (status: string, clicks: number | null) => ({ status, from: "2026-10-01", to: "2026-10-28", impressions: clicks === null ? null : 100, clicks, ctr: null, position: null, fetched_at: null, source: "Google Search Console" });
    const item = (id: string, clicks: number | null, status = "ok") => ({
      publication_id: id, article_id: id, url: `https://ventprom.example/${id}/`, published_on: "2026-10-01", age_days: 70, too_early: status === "too_early",
      indexing: { source: "", state: null, checked_at: null },
      windows: { before7: w("no_rows", null), after7: w("ok", 1), before28: w("no_rows", null), after28: w(status, clicks) },
    });
    const items = [item("a", 3), item("b", 40), item("c", null, "too_early"), item("d", 0), item("e", 12), item("f", 9), item("g", 5)];
    const titles = items.map((i) => ({ id: i.article_id, slug: i.article_id, title: `Статья ${i.article_id} с очень длинным названием про вентиляцию склада и выбор оборудования`, status: "published", publish_at: null, updated_at: "2026-10-01T00:00:00Z", publish_target: null }));
    await show(base, { listPublishedResults: vi.fn().mockResolvedValue({ google: "ok", min_age_days: 14, items }), listArticles: vi.fn().mockResolvedValue(titles) });
    const list = await screen.findByRole("list", { name: "Статьи по переходам из Google" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(5);
    expect(rows[0].textContent).toContain("Статья b");
    expect(rows[0].textContent).toContain("40");
    expect(list.textContent).not.toContain("Статья c");
    expect(screen.getByRole("link", { name: "Все вышедшие" }).getAttribute("href")).toBe("/published");
    expect(screen.getByText(/по данным Search Console/)).toBeTruthy();
  });

  it("лучшие статьи: сервер Google не предлагает, ссылки на подключение Google нет", async () => {
    const item = { publication_id: "a", article_id: "a", url: "https://ventprom.example/a/", published_on: "2026-10-01", age_days: 70, too_early: false, indexing: { source: "", state: null, checked_at: null }, windows: {} };
    const api = await show(base, { listPublishedResults: vi.fn().mockResolvedValue({ google: "not_connected", min_age_days: 14, items: [item] }) });
    const sec = (await screen.findByText("Нет данных: переходы по каждой статье пока не считаются.")).closest("section")!;
    expect(sec.querySelector('a[href*="step=google"]')).toBeNull();
    expect(sec.textContent).not.toMatch(/Google/);
    expect(tile("g_clicks")).toBeFalsy();
    expect(api.getMetricPeriods).not.toHaveBeenCalledWith("google_search", "28");
  });

  it("план: сколько тем и ждет ли согласования; кнопка на /strategy", async () => {
    const strategy = { site: "x", stale: [], versions: [], topic_set: null, vetoes: [], builds_left: 3, strategy: { version: 2, built_at: null, plan_sha: "s", approved: false, approved_at: null, result: { month_plan: { status: "ok", reason: null, month_articles: 4, topics: ["t1", "t2", "t3"] }, topics: [{ key: "t1" }, { key: "t2" }, { key: "t3" }] } } };
    await show(base, { getStrategy: vi.fn().mockResolvedValue(strategy) });
    expect((await screen.findByText(/В плане 3 темы/)).textContent).toContain("Ждет вашего согласования.");
    expect(screen.getByRole("link", { name: "Открыть план" }).getAttribute("href")).toBe("/strategy");
  });

  it("план не собран и замера нейросетей не было: честные пустые состояния", async () => {
    await show(base);
    expect(await screen.findByText("План еще не собран.")).toBeTruthy();
    expect(await screen.findByText("Результаты появятся после первого замера.")).toBeTruthy();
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
    expect(line.textContent).toBe("Алиса AI: упомянули сайт в 1 из 2 ответов (замер 14.12.2026)");
    expect(document.querySelector('[data-ai-system="perplexity"]')).toBeNull();
  });

  it("режим поддержки: замеры нейросетей и результаты статей не запрашиваются (сервер ответил бы 403)", async () => {
    const api = await show({ ...withGoogle, support: { expires_at: "2026-12-16T12:00:00Z" } });
    await screen.findByRole("heading", { name: "Нейросети" });
    expect(screen.getAllByText("В режиме поддержки не показываются.")).toHaveLength(2);
    expect(api.getAiResults).not.toHaveBeenCalled();
    expect(api.listPublishedResults).not.toHaveBeenCalled();
    expect(api.getPackage).toHaveBeenCalled();
    // числа Google поддержке не видны (решение 110): адреса google_* не запрашиваются вовсе
    await waitFor(() => expect(api.getMetricPeriods).toHaveBeenCalled());
    expect(api.getMetricPeriods.mock.calls.map((c: unknown[]) => c[0])).not.toContain("google_search");
    expect(api.getMetricHistory.mock.calls.map((c: unknown[]) => c[0])).not.toContain("google_search");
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
    expect(screen.getByText("Сайт ventprom.example.")).toBeTruthy();
    expect(screen.getByTestId("conn-summary").textContent).toMatch(/^Подключения: /);
  });

  it("обязательный шаг не сделан: карточка «Запуск» с числом выполненных", async () => {
    await show(base, { getBrief: vi.fn().mockResolvedValue({ data: {}, updated_at: null }) });
    await screen.findByRole("heading", { name: "Запуск" });
    expect(screen.getByTestId("launch-progress").textContent).toBe("выполнено 5 из 6");
  });
});
