import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, ArticleSummary, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Home from "./Home";
import { emptyHomeResults, homeStubs, pcStub } from "./homeStubs";

// Первый экран «Обзора» v10 (решение о сверке с макетом): действия, остановки и ошибки видны без раскрытия.

const site = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: "1", webmaster_host_id: "https:ventprom.example:443", gsc_site_url: null, ga4_property_id: null };
const me: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
  site,
};

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <Home /> : null;
}

/** «Здоровье сайта» и пункт «Проверить» видит только команда. */
const team = vi.fn().mockResolvedValue({ ...me, platform_role: "admin" });

async function show(over: Record<string, unknown> = {}) {
  const api = {
    ...homeStubs(),
    me: vi.fn().mockResolvedValue(me),
    getBrief: vi.fn().mockResolvedValue({ data: { company: "К", services: "У", regions: "Р" }, updated_at: null }),
    listArticles: vi.fn().mockResolvedValue([]),
    getSitePlan: vi.fn().mockResolvedValue({ site: null, running: false, started_at: null, finished_at: null, plan: null, outdated: false, retry_after: 0, waiting: false }),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "connected" }),
    getPublishConnection: vi.fn().mockResolvedValue(pcStub("connected", "wordpress")),
    getPublishing: vi.fn().mockResolvedValue({ paused: null }),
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

const more = () => document.querySelector('[data-testid="home-more"]') as HTMLElement;
const outside = (el: Element) => !more().contains(el);

const failed = { site: "https://ventprom.example", running: false, started_at: null, finished_at: null, plan: { status: "no_data", reason: "Сайт не ответил вовремя", items: [], coverage: [] }, outdated: false, retry_after: 0, waiting: false, retry_at: null };

describe("Обзор: первый экран без раскрытия", () => {
  it("пауза выпуска видна сразу", async () => {
    await show({ getPublishing: vi.fn().mockResolvedValue({ paused: { by: "admin" } }) });
    const note = await screen.findByTestId("home-publish-notes");
    expect(note.textContent).toContain("приостановлен");
    expect(outside(note)).toBe(true);
  });

  const siteLine = () => document.querySelector('[data-need-extra="site_check"]');

  it("сайт не открылся и сервер больше не повторит: причина и проверка в «Нужно от вас» (№1206, замечание 33)", async () => {
    await show({ getSitePlan: vi.fn().mockResolvedValue(failed) });
    await waitFor(() => expect(siteLine()?.textContent).toContain("Причина: сайт не ответил вовремя. Убедитесь, что сайт открывается"));
    expect(siteLine()?.querySelector("a")?.getAttribute("href")).toBe("/plan");
    expect(outside(siteLine()!)).toBe(true);
  });

  it.each([
    ["сервер повторит сам", { retry_at: "2030-01-01T00:00:00Z" }], ["проверка идет", { running: true }], ["проверка ждет запуска", { waiting: true }],
    ["итог прежнего адреса", { outdated: true }], ["сайт проверен", { plan: { ...failed.plan, status: "ok" } }], ["проверки не было", { plan: null }],
  ])("%s: о проверке сайта не просим", async (_name, over) => {
    const api = await show({ getSitePlan: vi.fn().mockResolvedValue({ ...failed, ...over }) });
    await waitFor(() => expect(api.getSitePlan).toHaveBeenCalled());
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(siteLine()).toBeNull();
  });

  it("проверка несколько раз обрывалась: о повторном запуске просим один раз", async () => {
    const reason = "Проверка сайта несколько раз подряд прервалась. Запустите ее заново кнопкой или напишите нам";
    await show({ getSitePlan: vi.fn().mockResolvedValue({ ...failed, plan: { ...failed.plan, reason } }) });
    await waitFor(() => expect(siteLine()?.textContent).toContain("Причина: проверка сайта несколько раз подряд прервалась. Убедитесь"));
    expect(siteLine()?.textContent?.match(/запустите/gi)).toHaveLength(1);
  });

  it.each(["Сайт не ответил!", "Сайт не ответил?"])("причина «%s» режется по своему знаку, совет после нее не повторяем", async (first) => {
    await show({ getSitePlan: vi.fn().mockResolvedValue({ ...failed, plan: { ...failed.plan, reason: `${first} Запустите заново` } }) });
    await waitFor(() => expect(siteLine()?.textContent).toContain("Причина: сайт не ответил"));
    expect(siteLine()?.textContent).not.toMatch(/запустите заново/i);
  });

  it("состояние проверки сайта не прочиталось: «ничего не нужно» не пишем", async () => {
    await show({ getSitePlan: vi.fn().mockRejectedValue(new Error("500")) });
    expect(await screen.findByTestId("home-need-unknown")).toBeTruthy();
    expect(screen.queryByTestId("home-calm")).toBeNull();
  });

  it("сотруднику тот же путь уже назвал сервер: второй строки нет", async () => {
    const row = { id: "c1", group: "act", next: { code: "prepare_stuck", who: "me", reason: "pages", count: null, date: null }, package: null, visits: null, services: {}, report: null, articles: { published: 0, in_review: 0 } };
    await show({ me: vi.fn().mockResolvedValue({ ...me, platform_role: "admin", projects: [{ id: "c1", name: "ВентПром", role: "owner", site_url: site.url }] }), siteSummary: vi.fn().mockResolvedValue(row), getSitePlan: vi.fn().mockResolvedValue(failed) });
    expect((await screen.findByRole("link", { name: "Проверить сайт" })).getAttribute("href")).toBe("/plan");
    expect(siteLine()).toBeNull();
  });

  it("не владелец проверку не запускает: не просим", async () => {
    await show({ me: vi.fn().mockResolvedValue({ ...me, membership_role: "member" }), getSitePlan: vi.fn().mockResolvedValue(failed) });
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(siteLine()).toBeNull();
  });

  it("без остановки плашки нет", async () => {
    await show();
    await waitFor(() => expect(more().querySelector('[data-testid="package-now"]')).toBeTruthy());
    expect(screen.queryByTestId("home-publish-notes")).toBeNull();
  });

  it("сбой сводки виден сразу и повторяется", async () => {
    await show({ getHomeResults: vi.fn().mockRejectedValue(new Error("500")) });
    const text = await screen.findByText("Нет данных: не удалось загрузить часть сводки.");
    expect(outside(text)).toBe(true);
  });

  it("статьи на согласовании видны, когда первым стоит другое действие", async () => {
    const review: ArticleSummary = { id: "r", slug: "r", title: "Черновик", status: "in_review", publish_at: null, updated_at: "2026-12-20T12:00:00Z" };
    await show({ listArticles: vi.fn().mockResolvedValue([review]), getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }), getPublishConnection: vi.fn().mockResolvedValue(pcStub("action_required", "wordpress")) });
    const row = await waitFor(() => {
      const el = document.querySelector('[data-need-extra="review"]');
      expect(el).toBeTruthy();
      return el!;
    });
    expect(row.textContent).toContain("Статьи ждут вашего решения: 1");
    expect(outside(row)).toBe(true);
  });

  it("статья, которая выйдет сама, решения на Главной не просит", async () => {
    const own: ArticleSummary = { id: "r", slug: "r", title: "Ждет клиента", status: "in_review", publish_at: null, updated_at: "2026-12-20T12:00:00Z" };
    const auto: ArticleSummary = { ...own, id: "s", slug: "s", title: "Выйдет сама", auto_accept: true };
    await show({ listArticles: vi.fn().mockResolvedValue([own, auto]), getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }), getPublishConnection: vi.fn().mockResolvedValue(pcStub("action_required", "wordpress")) });
    await waitFor(() => expect(document.querySelector('[data-need-extra="review"]')?.textContent).toContain("Статьи ждут вашего решения: 1"));
  });

  it("без чисел периода свежие числа стоят над раскрытием, с числами внутри", async () => {
    await show();
    await waitFor(() => expect(outside(screen.getByRole("region", { name: "Сейчас на сайте" }))).toBe(true));
  });

  it("клиенту «Здоровья сайта» нет, и оно не запрашивается", async () => {
    const getSiteHealth = vi.fn();
    await show({ getSiteHealth });
    await screen.findByRole("region", { name: "Статьи" });
    expect(screen.queryByRole("region", { name: "Здоровье сайта" })).toBeNull();
    expect(getSiteHealth).not.toHaveBeenCalled();
  });

  it("аудит и план оптимизации у команды открываются прямо с «Обзора», у клиента ссылок нет", async () => {
    await show();
    expect(screen.queryByRole("navigation", { name: "Работа по сайту" })).toBeNull();
    cleanup();
    await show({ me: team });
    const links = within(screen.getByRole("navigation", { name: "Работа по сайту" }));
    expect(links.getByRole("link", { name: "Аудит сайта" }).getAttribute("href")).toBe("/audit");
    expect(links.getByRole("link", { name: "План оптимизации" }).getAttribute("href")).toBe("/plan");
    cleanup();
    // на паузе продвижения у команды ссылки тоже есть
    cleanup();
    await show({ me: vi.fn().mockResolvedValue({ ...me, platform_role: "admin", projects: [{ id: "c1", name: "ВентПром", slug: "v", current: true, role: "owner", site_url: site.url, promotion: "paused" }] }) });
    expect(within(screen.getByRole("navigation", { name: "Работа по сайту" })).getByRole("link", { name: "Аудит сайта" })).toBeTruthy();
    cleanup();
    // адреса сайта нет: аудиту и плану нечего открывать
    await show({ me: vi.fn().mockResolvedValue({ ...me, platform_role: "admin", site: null }) });
    expect(screen.queryByRole("navigation", { name: "Работа по сайту" })).toBeNull();
  });

  it("пункт «Проверить» в «Что изменилось» видит команда, клиент нет", async () => {
    const insights = { getInsights: vi.fn().mockResolvedValue({ period: "28", caption: "", status: "ok", changes: [], not_compared: [], context: null, google_hidden: false, nothing_to_do: false, actions: [{ code: "drop_check", kind: "check", system: "yandex", text: "Переходы упали: проверьте вкладку.", link: "/analytics?tab=indexing", link_text: "Открыть «Индексацию»" }] }) };
    await show({ ...insights, me: team });
    expect(await screen.findByText(/Переходы упали/)).toBeTruthy();
    document.body.innerHTML = "";
    const api = await show(insights);
    await screen.findByRole("region", { name: "Статьи" });
    await waitFor(() => expect(api.getInsights).toHaveBeenCalledTimes(2));
    await act(async () => {});
    expect(screen.queryByText(/Переходы упали/)).toBeNull();
  });

  it("в здоровье сайта сразу видны только сбои", async () => {
    await show({ me: team, getSiteHealth: vi.fn().mockResolvedValue({ generated_at: "2026-12-20T12:00:00Z", site: "https://ventprom.example", sources: [
      { key: "goals", title: "Цели и визиты", status: "error", observed_at: null },
      { key: "speed", title: "Скорость", status: "no_data", observed_at: null },
      { key: "search", title: "Поиск Яндекса", status: "ok", observed_at: null },
    ] }) });
    const section = await screen.findByRole("region", { name: "Здоровье сайта" });
    const details = await within(section).findByTestId("health-ok");
    expect(details.textContent).toContain("Данные свежие: 1 · другие состояния: 1");
    expect(details.contains(within(section).getByText("Цели и визиты"))).toBe(false);
    expect(details.contains(within(section).getByText("Скорость"))).toBe(true);
  });
});

describe("Обзор: замечания приемки «сломай»", () => {
  const source = (key: string, title: string, status: string, items: { key: string; label: string; value: number }[] = []) => ({ key, title, status, observed_at: null, items });
  const health = (sources: unknown[]) => ({ getSiteHealth: vi.fn().mockResolvedValue({ generated_at: "2026-12-20T12:00:00Z", site: "https://ventprom.example", sources }) });
  const numbers = (status: string, reason: string | null) => vi.fn(async (name: string, period: string) => {
    const window = { from: "2026-11-18", to: "2026-12-15", days: 28, values: { visits_no_robots: 10, leads: 1, clicks: 5, impressions: 50 } };
    const empty = name === "goals" && status !== "ok";
    return {
      source: name, title: "", origin: "Яндекс", period, status: empty ? status : "ok", reason: empty ? reason : null, metrics: [], current: empty ? null : window, previous: null, changes: null, compare_reason: null, no_control: null,
      days: empty ? [] : [{ day: "2026-12-14", state: "ok", values: window.values }, { day: "2026-12-15", state: "ok", values: window.values }],
    };
  });

  it("фатальные проблемы диагностики видны сразу, даже когда данные свежие", async () => {
    await show({ me: team, ...health([source("diagnostics", "Диагностика сайта", "ok", [{ key: "problems_fatal", label: "Фатальные проблемы", value: 3 }]), source("search", "Поиск Яндекса", "ok")]) });
    const section = await screen.findByRole("region", { name: "Здоровье сайта" });
    const details = await within(section).findByTestId("health-ok");
    expect(details.textContent).toContain("Данные свежие: 1");
    expect(details.contains(within(section).getByText("Диагностика сайта"))).toBe(false);
    expect(section.textContent).toContain("Фатальные проблемы: 3");
  });

  it("причина на плитке зовет в «Сейчас на сайте»: блок стоит над раскрытием", async () => {
    await show({ getMetricPeriods: numbers("no_data", "metrika_no_visits"), getHomeResults: vi.fn().mockResolvedValue(emptyHomeResults("28")) });
    await waitFor(() => expect(outside(screen.getByRole("region", { name: "Сейчас на сайте" }))).toBe(true));
  });

  it("план без согласования виден в «Нужно от вас»", async () => {
    await show({ getStrategy: vi.fn().mockResolvedValue({ strategy: { approved: false, approved_at: null, result: { topics: [{ key: "a" }], month_plan: { status: "ok", reason: null, topics: ["a"] } } }, stale: [] }) });
    const row = await waitFor(() => {
      const el = document.querySelector('[data-need-extra="plan"]');
      expect(el).toBeTruthy();
      return el!;
    });
    expect(row.textContent).toContain("План тем ждет вашего согласования");
    expect(outside(row)).toBe(true);
  });

  it("устаревший несогласованный план виден: его надо собрать заново", async () => {
    await show({ getStrategy: vi.fn().mockResolvedValue({ strategy: { approved: false, approved_at: null, result: { topics: [{ key: "a" }], month_plan: { status: "ok", reason: null, topics: ["a"] } } }, stale: ["brief"] }) });
    const row = await waitFor(() => {
      const el = document.querySelector('[data-need-extra="plan"]');
      expect(el).toBeTruthy();
      return el!;
    });
    expect(row.textContent).toContain("План тем нужно собрать заново");
    expect(outside(row)).toBe(true);
  });

  it("устаревший план без тем на месяц тоже виден: его надо собрать заново", async () => {
    await show({ getStrategy: vi.fn().mockResolvedValue({ strategy: { approved: false, approved_at: null, result: { topics: [], month_plan: { status: "no_data", reason: "мало данных", topics: [] } } }, stale: ["brief"] }) });
    const row = await waitFor(() => {
      const el = document.querySelector('[data-need-extra="plan"]');
      expect(el).toBeTruthy();
      return el!;
    });
    expect(row.textContent).toContain("План тем нужно собрать заново");
  });

  it.each([[[]], [["brief"]]])("согласованный план (stale %j) в «Нужно от вас» не попадает", async (stale) => {
    await show({ getStrategy: vi.fn().mockResolvedValue({ strategy: { approved: true, approved_at: "2026-12-01T00:00:00Z", result: { topics: [{ key: "a" }], month_plan: { status: "ok", reason: null, topics: ["a"] } } }, stale }) });
    await waitFor(() => expect(document.querySelector('[data-block="plan"] [data-plan="approved"]')).toBeTruthy());
    expect(document.querySelector('[data-need-extra="plan"]')).toBeNull();
  });

  it.each([[[]], [["brief"]]])("план согласует система (stale %j): в «Нужно от вас» о нем ничего нет", async (stale) => {
    await show({ getStrategy: vi.fn().mockResolvedValue({ auto_approve: true, strategy: { approved: false, approved_at: null, result: { topics: [{ key: "a" }], month_plan: { status: "ok", reason: null, topics: ["a"] } } }, stale }) });
    await waitFor(() => expect(document.querySelector('[data-block="plan"] [data-plan]')).toBeTruthy());
    expect(document.querySelector('[data-need-extra="plan"]')).toBeNull();
  });

  it("остановка публикатора видна сразу", async () => {
    await show({ getPublishConnection: vi.fn().mockResolvedValue({ ...pcStub("connected", "wordpress"), publisher: "hold" }) });
    const note = await screen.findByTestId("home-publish-notes");
    expect(outside(note)).toBe(true);
  });
});

describe("Обзор: числа есть", () => {
  it("свежие числа внутри раскрытия", async () => {
    const window = { from: "2026-11-18", to: "2026-12-15", days: 28, values: { visits_no_robots: 10, leads: 1, clicks: 5, impressions: 50 } };
    const getMetricPeriods = vi.fn(async (source: string, period: string) => ({
      source, title: "", origin: "Яндекс", period, status: "ok", reason: null, metrics: [], current: window, previous: null, changes: null, compare_reason: null, no_control: null,
      days: [{ day: "2026-12-14", state: "ok", values: window.values }, { day: "2026-12-15", state: "ok", values: window.values }],
    }));
    await show({ getMetricPeriods, getHomeResults: vi.fn().mockResolvedValue(emptyHomeResults("28")) });
    await waitFor(() => expect(more().contains(screen.getByRole("region", { name: "Сейчас на сайте" }))).toBe(true));
  });
});

describe("Обзор: что будет дальше (Issue 1966)", () => {
  const results = (queue: { title: string; state: "scheduled"; after: string }[]) => {
    const r = emptyHomeResults("28");
    return { ...r, today: "2026-12-29", planned: { ...r.planned, package: true, queue, queue_total: queue.length } };
  };

  it("ничего не вышло, дата есть: говорим, когда выйдет первая статья", async () => {
    await show({ getHomeResults: vi.fn().mockResolvedValue(results([{ title: "а", state: "scheduled", after: "2027-01-05" }])) });
    expect((await screen.findByTestId("first-article")).textContent).toBe("Первая статья выйдет 05.01, делать ничего не нужно.");
  });

  const dated = () => vi.fn().mockResolvedValue(results([{ title: "а", state: "scheduled", after: "2027-01-05" }]));
  const review = { id: "r", title: "На согласовании", status: "in_review", auto_accept: false, publish_target: { ready: true } } as unknown as ArticleSummary;

  it("очередь пуста: дата из согласованного плана, а при остановке выпуска ее нет", async () => {
    const view = { schedule: { basis: "approved" }, reserve: [], swap: false, items: [{ key: "a", stage: "queued", date: "2027-01-12", date_kind: "plan", late: false, article_id: null, url: null }] };
    const getStrategy = vi.fn().mockResolvedValue({ auto_approve: true, stale: [], strategy: { approved: true, approved_at: "2026-12-01T00:00:00Z", result: { topics: [{ key: "a" }], month_plan: { status: "ok", reason: null, topics: ["a"] } }, plan: view } });
    await show({ getHomeResults: vi.fn().mockResolvedValue(results([])), getStrategy });
    expect((await screen.findByTestId("first-article")).textContent).toContain("12.01");
    cleanup();
    await show({ getHomeResults: vi.fn().mockResolvedValue(results([])), getStrategy, getAutoAccept: vi.fn().mockResolvedValue({ enabled: true, turned_off: false, stopped: "index" }) });
    expect(await screen.findByText("Опубликованных статей пока нет.")).toBeTruthy();
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByTestId("first-article")).toBeNull();
  });

  it("даты нет: строки с датой нет", async () => {
    await show({ getHomeResults: vi.fn().mockResolvedValue(results([])) });
    expect(await screen.findByText("Опубликованных статей пока нет.")).toBeTruthy();
    expect(screen.queryByTestId("first-article")).toBeNull();
  });

  it.each([
    ["выпуск на паузе", { getPublishing: vi.fn().mockResolvedValue({ paused: { by: "admin" } }) }],
    ["каждую статью принимает владелец сайта", { getAutoAccept: vi.fn().mockResolvedValue({ enabled: true, turned_off: false, stopped: "merge" }) }],
    ["выпуск новых статей стоит из-за Google", { getAutoAccept: vi.fn().mockResolvedValue({ enabled: true, turned_off: false, stopped: "index" }) }],
    ["статьи согласует сам клиент", { getAutoAccept: vi.fn().mockResolvedValue({ enabled: false, turned_off: true, stopped: null }) }],
    ["причину остановки проверить не удалось", { getAutoAccept: vi.fn().mockRejectedValue(new Error("нет связи")) }],
    ["паузу проверить не удалось", { getPublishing: vi.fn().mockRejectedValue(new Error("нет связи")) }],
    ["от клиента что-то нужно", { getSitePlan: vi.fn().mockResolvedValue(failed) }],
    ["статья ждет решения другого человека", { listArticles: vi.fn().mockResolvedValue([review]), me: vi.fn().mockResolvedValue({ ...me, membership_role: "member" }) }],
  ])("дата в очереди есть, но %s: строки с датой нет", async (_name, over) => {
    await show({ getHomeResults: dated(), ...over });
    expect(await screen.findByText("Опубликованных статей пока нет.")).toBeTruthy();
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByTestId("first-article")).toBeNull();
  });
});
