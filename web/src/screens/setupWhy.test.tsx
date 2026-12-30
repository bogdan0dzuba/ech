import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { demoFresh, demoPeriods, type MockAnalyticsState } from "../api/mockAnalytics";
import type { Api, HealthSource, Me, Site, SiteSetup } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Analytics from "./Analytics";
import SiteHealthScreen from "./SiteHealth";

const URL = "https://example.ru";
const meOf = (site: Partial<Site>, google = "not_connected"): Me => ({
  user: { id: "u", display_name: "Д", yandex_login: "d", email: null, yandex_linked: true }, client: { id: "c", name: "К", slug: "k" },
  platform_role: "admin", membership_role: "owner", admin_sections: ["clients"],
  connections: [{ provider: "yandex", status: "connected", scopes: ["metrika:read", "metrika:write", "webmaster:verify"], delegated: true }, { provider: "google", status: google, scopes: [] }],
  site: { url: URL, engine: "other", metrika_counter_id: null, webmaster_host_id: null, ...site },
}) as unknown as Me;
const setupOf = (over: Partial<SiteSetup> = {}, needs: string[] = []): SiteSetup => ({
  site: URL, host: "example.ru", status: "active", busy: false, held: false, yandex: true, channel: null,
  consent: { at: null, version: "1", actions: ["counter_create", "webmaster_add"], source: "owner" }, offer: { version: "1", actions: [] },
  steps: { counter: false, webmaster: false, code: false, data: false }, needs: needs.map((code) => ({ code, reason: null, counters: [], url: null, connected: false, link: true })),
  values: {}, checked_at: null, next_at: null, deadline_at: null, journal: [], ...over,
}) as unknown as SiteSetup;
const src = (key: string, reason: string, status = "action_required"): HealthSource =>
  ({ key, title: key, origin: "Яндекс", status, reason, note: null, observed_at: null, period: null, items: [] }) as HealthSource;

function show(screen_: "health" | "analytics", me: Me, setup: SiteSetup | null | Error | Promise<SiteSetup | null>, sources: HealthSource[] = [], path = "/analytics", over: Record<string, unknown> = {}) {
  const demo: MockAnalyticsState = { scenario: "connected", site: {} as Site, connection: "connected", google: null };
  const never = () => new Promise(() => {});
  const api = {
    me: vi.fn().mockResolvedValue(me),
    getSiteSetup: vi.fn(() => (setup instanceof Error ? Promise.reject(setup) : Promise.resolve(setup))),
    getSiteHealth: vi.fn().mockResolvedValue({ generated_at: "2026-12-16T10:00:00Z", site: URL, sources }),
    getMetricPeriods: vi.fn(async (s, p, o) => demoPeriods(demo, s, p, o)), getSearchSplit: vi.fn(async () => ({ yandex: null, google: null })), getFreshNumbers: vi.fn(async () => demoFresh(demo)),
    getMetricHistory: vi.fn(never), getInsights: vi.fn(never), getTrafficSources: vi.fn(never), getArticlesContribution: vi.fn(never), getChartMarkers: vi.fn(never), listPublished: vi.fn(never), getPostResults: vi.fn(never), getPageWatch: vi.fn(never), getPageEdit: vi.fn(never), getPageMerge: vi.fn(never), getSitePages: vi.fn(never), listPublishedResults: vi.fn(never), ...over,
  };
  const Ready = () => (useSession().state.status === "ready" ? screen_ === "health" ? <SiteHealthScreen /> : <Analytics /> : null);
  render(<MemoryRouter initialEntries={[path]}><ApiProvider api={api as unknown as Api}><SessionProvider><Ready /></SessionProvider></ApiProvider></MemoryRouter>);
  return api;
}
const card = (key: string) => document.querySelector(`[data-source="${key}"]`);
const link = (key: string) => card(key)?.querySelector("a")?.getAttribute("href");

describe("«Здоровье сайта» во время настройки (№1206, замечание 30)", () => {
  const picked = { metrika_counter_id: "11", webmaster_host_id: "https:example.ru:443", webmaster_rights: "needs_confirm" } as Partial<Site>;

  it("права Вебмастера подтвердим сами после кода: не просим подтверждать", async () => {
    show("health", meOf(picked), setupOf({}, ["install_code"]), [src("indexing", "verification_needed")]);
    await waitFor(() => expect(card("indexing")?.textContent).toContain("Ждем код на сайте"));
    expect(card("indexing")?.textContent).not.toContain("Подтвердите");
    expect(link("indexing")).toBe("/connect#site-setup");
  });

  it("счетчик и сайт Вебмастера еще ведет настройка: выбирать не просим", async () => {
    show("health", meOf({}), setupOf(), [src("goals", "counter_not_selected"), src("indexing", "host_not_selected")]);
    await waitFor(() => expect(card("goals")?.textContent).toContain("Счетчик найдем или создадим сами."));
    expect(card("indexing")?.textContent).toContain("Сайт добавим в Вебмастер сами.");
    expect(document.body.textContent).not.toMatch(/Выберите его/);
  });

  it("настройки нет, она не прочиталась или причина другая: действуют прежние слова", async () => {
    for (const answer of [null, new Error("нет связи")]) {
      show("health", meOf(picked), answer, [src("indexing", "verification_needed")]);
      await waitFor(() => expect(card("indexing")?.textContent).toContain("Подтвердите их на странице «Подключения»"));
      expect(link("indexing")).toBe("/connect");
      cleanup();
    }
    const api = show("health", meOf(picked), setupOf(), [src("search", "token_rejected")]);
    await waitFor(() => expect(card("search")?.textContent).toContain("Яндекс не принял доступ"));
    expect(api.getSiteSetup).not.toHaveBeenCalled();
  });
});

describe("«Аналитика» во время настройки (№1206, замечание 30)", () => {
  const LINE = "Числа появятся после настройки счетчика.";

  it.each(["/analytics", "/analytics?tab=sources"])("счетчик заводит настройка (%s): одна строка со ссылкой на шаг, фильтров и просьб выбрать нет", async (path) => {
    const api = show("analytics", meOf({}), setupOf({}, ["check_account"]), [], path);
    expect((await screen.findByText(LINE, { exact: false })).querySelector("a")?.getAttribute("href")).toBe("/connect#site-setup");
    expect(screen.queryByRole("toolbar")).toBeNull();
    expect(screen.getAllByRole("tab").length).toBeGreaterThan(3);
    expect(document.body.textContent).not.toMatch(/[Вв]ыберите/);
    expect(api.getMetricPeriods).not.toHaveBeenCalled();
  });

  it("сайт в Вебмастере добавлен, но не подтвержден: чисел оттуда нет, строка остается", async () => {
    show("analytics", meOf({ webmaster_host_id: "https:example.ru:443", webmaster_rights: "needs_confirm" } as Partial<Site>), setupOf());
    expect(await screen.findByText(LINE, { exact: false })).toBeTruthy();
  });

  it("«Страницы и статьи» не прячем: от счетчика они не зависят", async () => {
    const api = show("analytics", meOf({}), setupOf(), [], "/analytics?tab=pages");
    expect(await screen.findByText("Статьи Echo AI: что стало после выхода")).toBeTruthy();
    await waitFor(() => expect(api.getSiteSetup).toHaveBeenCalled());
    expect(screen.queryByText(LINE, { exact: false })).toBeNull();
  });

  it("ответ о настройке завис: через восемь секунд экран прежний", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"], shouldAdvanceTime: true });
    try {
      const api = show("analytics", meOf({}), new Promise(() => {}));
      await screen.findByLabelText("Загружаем аналитику");
      await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
      expect(api.getMetricPeriods).toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("ответа о настройке ждем без мелькания пустых плиток", async () => {
    const api = show("analytics", meOf({}), new Promise(() => {}));
    await screen.findByLabelText("Загружаем аналитику");
    expect(api.getMetricPeriods).not.toHaveBeenCalled();
  });

  it.each([
    ["настройка не идет", meOf({}), null], ["ход настройки не прочитан", meOf({}), new Error("нет связи")],
    ["счетчик выбирает человек", meOf({}), setupOf({}, ["choose_counter"])],
    ["счетчик выбран", meOf({ metrika_counter_id: "11" }), setupOf()], ["подключен Google", meOf({}, "connected"), setupOf()],
    ["числа поиска идут из Вебмастера", meOf({ webmaster_host_id: "https:example.ru:443", webmaster_rights: "ok" } as Partial<Site>), setupOf()],
    ["права подтверждены, отказал один запрос Вебмастера", meOf({ webmaster_host_id: "https:example.ru:443", webmaster_rights: "needs_confirm" } as Partial<Site>), setupOf({ steps: { counter: false, webmaster: true, code: false, data: false } })],
    ...(["host_missing", "checking", "unavailable"] as const).map((rights) => [`права Вебмастера ${rights}: числа могли быть собраны`, meOf({ webmaster_host_id: "https:example.ru:443", webmaster_rights: rights } as Partial<Site>), setupOf()] as const),
  ] as const)("%s: экран прежний", async (_name, me, setup) => {
    const api = show("analytics", me, setup);
    await waitFor(() => expect(api.getMetricPeriods).toHaveBeenCalled());
    expect(screen.queryByText(LINE, { exact: false })).toBeNull();
    if (me.site?.metrika_counter_id) expect(api.getSiteSetup).not.toHaveBeenCalled(); // выбранный счетчик ответа не ждет
  });

  it("вкладка «Индексация» говорит то же, что «Здоровье сайта»", async () => {
    show("analytics", meOf({}), setupOf(), [src("indexing", "host_not_selected")], "/analytics?tab=indexing");
    await waitFor(() => expect(card("indexing")?.textContent).toContain("Сайт добавим в Вебмастер сами."));
  });
});

describe("«Аналитика»: блоки, которые ждут настройку (№1206, замечания 34 и 35)", () => {
  const stop = (reason: string, status = "no_data") => ({ status, reason, origin: "Яндекс Метрика", rows: [], groups: [], notes: [], points: [], metrics: [], ai: [], total: null, period: null, range: null, previous_range: null });
  const from = (reason: string, status?: string) => vi.fn().mockResolvedValue(stop(reason, status));
  const periods = (reason: string) => vi.fn(async (source: string, period: string) => ({ source, title: "", origin: "", period, status: "no_data", reason, metrics: [], current: null, previous: null, changes: null, compare_reason: null, no_control: null }));
  const chosen = { metrika_counter_id: "11", webmaster_host_id: "https:example.ru:443", webmaster_rights: "ok" } as Partial<Site>;
  const CODE = "Числа появятся, когда счетчик заработает на сайте.";
  const text = () => document.getElementById("an-panel")?.textContent ?? "";

  it("«Страницы и статьи»: счетчик заводит настройка, выбирать не просим", async () => {
    show("analytics", meOf({}), setupOf({}, ["check_account"]), [], "/analytics?tab=pages", { getSitePages: from("counter_not_selected", "action_required") });
    expect((await screen.findByRole("link", { name: "Что сделать" })).getAttribute("href")).toBe("/connect#site-setup");
    expect(text()).toContain("Счетчик найдем или создадим сами");
    expect(text()).not.toContain("Выберите его");
  });

  it("«Индексация»: и карточка, и график говорят, что сайт добавит настройка", async () => {
    show("analytics", meOf({}), setupOf(), [src("indexing", "host_not_selected")], "/analytics?tab=indexing", { getMetricHistory: from("host_not_selected", "action_required") });
    await waitFor(() => expect(text().split("Сайт добавим в Вебмастер сами.").length).toBe(3));
    expect(text()).not.toContain("Выберите его");
  });

  it.each([
    ["pages", { getSitePages: from("not_collected_yet") }], ["sources", { getTrafficSources: from("not_collected_yet") }],
    ["overview", { getTrafficSources: from("not_collected_yet") }], ["overview", { getMetricPeriods: periods("not_collected_yet") }],
    ["indexing", { getMetricHistory: from("not_collected_yet") }],
  ])("вкладка %s: счетчик есть, кода на сайте нет, ждем код, а не сбор", async (tab, over) => {
    show("analytics", meOf({ ...chosen, webmaster_rights: null }), setupOf(), [], `/analytics?tab=${tab}`, over);
    await waitFor(() => expect(text()).toContain(CODE));
    expect(text()).not.toMatch(/первый сбор|в течение суток/);
  });

  it.each([
    ["код уже стоит", setupOf({ steps: { counter: true, webmaster: false, code: true, data: false } })], ["настройки нет", null], ["ход настройки не прочитан", new Error("нет связи")],
  ])("%s: прежние слова про сбор", async (_name, setup) => {
    const api = show("analytics", meOf(chosen), setup, [], "/analytics?tab=pages", { getSitePages: from("not_collected_yet") });
    await waitFor(() => expect(api.getSiteSetup).toHaveBeenCalled());
    await waitFor(() => expect(text()).toContain("в течение суток"));
    expect(text()).not.toContain(CODE);
  });

  it("права в Вебмастере подтверждены: его числа кода не ждут", async () => {
    const api = show("analytics", meOf(chosen), setupOf({ steps: { counter: true, webmaster: true, code: false, data: false } }), [], "/analytics?tab=indexing", { getMetricHistory: from("not_collected_yet") });
    await waitFor(() => expect(api.getSiteSetup).toHaveBeenCalled());
    await waitFor(() => expect(text()).toContain("первый сбор не прошел"));
    expect(text()).not.toContain(CODE);
  });

  it("ход настройки еще читается: сбора не обещаем", async () => {
    show("analytics", meOf(chosen), new Promise(() => {}), [], "/analytics?tab=pages", { getSitePages: from("not_collected_yet") });
    await waitFor(() => expect(text()).toContain("Проверяем ход настройки сайта."));
    expect(text()).not.toContain("в течение суток");
  });

  it("у Google свой первый сбор: о счетчике не говорим", async () => {
    const api = show("analytics", { ...meOf({ ...chosen, gsc_site_url: "https://example.ru/" }, "connected") }, setupOf(), [], "/analytics", { getMetricPeriods: periods("not_collected_yet") });
    await waitFor(() => expect(text()).toContain(CODE));
    expect(api.getMetricPeriods.mock.calls.some(([s]) => s === "google_search")).toBe(true);
    const notes = [...document.querySelectorAll('[data-role="source-notes"] li')].map((x) => x.textContent ?? "");
    expect(notes.find((x) => x.includes("Google"))).not.toContain(CODE);
    const ours = [...document.querySelectorAll('[data-role="source-notes"] li')].find((x) => x.textContent?.includes(CODE));
    expect(ours?.querySelector("a")?.getAttribute("href")).toBe("/connect#site-setup");
  });

  it("«Сейчас на сайте» при подключенном Google: счетчик и сайт заводит настройка, выбирать не просим", async () => {
    const fresh = (source: string, reason: string) => ({ source, title: "", origin: source, status: "action_required", reason, metrics: [], today: null, yesterday: null, week: null, days: [], fetched_at: null, last_error: null, latest_settled_day: null, settled_through: null });
    show("analytics", meOf({}, "connected"), setupOf({}, ["check_account"]), [], "/analytics", { getSearchSplit: vi.fn(async () => ({ yandex: null, google: null })), getFreshNumbers: vi.fn().mockResolvedValue({ today: "2026-12-18", generated_at: "2026-12-18T10:00:00Z", refreshing: false, sources: [fresh("goals", "counter_not_selected"), fresh("search", "host_not_selected")] }) });
    const line = (key: string) => document.querySelector(`[data-fresh-source="${key}"]`);
    await waitFor(() => expect(line("goals")?.textContent).toContain("Счетчик найдем или создадим сами"));
    expect(line("search")?.textContent).toContain("Сайт добавим в Вебмастер сами");
    expect(line("goals")?.querySelector("a")?.getAttribute("href")).toBe("/connect#site-setup");
    expect(line("goals")?.textContent).toMatch(/\. Что сделать$/); // точка в конце причины и подпись ссылки шага
    expect(document.querySelector('[data-role="fresh-now"]')?.textContent).not.toMatch(/выберите/i);
  });

  describe("«Сейчас на сайте»: счетчик есть, свежих визитов нет (замечание 36)", () => {
    const now = (reason: string, source = "goals", status = "no_data") => ({ getSearchSplit: vi.fn(async () => ({ yandex: null, google: null })), getFreshNumbers: vi.fn().mockResolvedValue({ today: "2026-12-18", generated_at: "2026-12-18T10:00:00Z", refreshing: false, sources: [
      { source, title: "", origin: source, status, reason, metrics: [], today: null, yesterday: null, week: null, days: [], fetched_at: null, last_error: null, latest_settled_day: null, settled_through: null }] }) });
    const line = () => document.querySelector("[data-fresh-source]");

    it.each(["fresh_not_loaded", "fresh_no_visits"])("%s: кода на сайте нет, ждем код, а не обновление страницы", async (reason) => {
      show("analytics", meOf(chosen, "connected"), setupOf(), [], "/analytics", now(reason));
      await waitFor(() => expect(line()?.textContent).toContain(CODE));
      expect(line()?.textContent).not.toMatch(/обновите страницу|Проверьте счетчик/);
      expect(line()?.querySelector("a")?.getAttribute("href")).toBe("/connect#site-setup");
    });

    it("код на сайте или настройки нет: слова источника прежние, ссылки нет", async () => {
      for (const setup of [setupOf({ steps: { counter: true, webmaster: false, code: true, data: false } } as Partial<SiteSetup>), null]) {
        show("analytics", meOf(chosen, "connected"), setup, [], "/analytics", now("fresh_not_loaded"));
        await waitFor(() => expect(line()?.textContent).toContain("обновите страницу через несколько минут"));
        expect(line()?.querySelector("a")).toBeNull();
        cleanup();
      }
    });

    it("сбой, загрузка и Google без строк о коде не говорят", async () => {
      for (const [reason, source, status, text] of [["rate_limited", "goals", "error", "попросил подождать"], ["fresh_loading", "goals", "pending", "Загружаем свежие числа"], ["fresh_no_rows", "google_search", "no_data", "данных не прислал"]]) {
        show("analytics", meOf(chosen, "connected"), setupOf(), [], "/analytics", now(reason, source, status));
        await waitFor(() => expect(line()?.textContent).toContain(text));
        expect(line()?.textContent).not.toContain(CODE);
        cleanup();
      }
    });

    it.each([["fresh_not_loaded", chosen], ["counter_not_selected", {}]])("%s, ход настройки еще читается: ведем в «Подключения»", async (reason, site) => {
      show("analytics", meOf(site, "connected"), new Promise<SiteSetup | null>(() => {}), [], "/analytics", now(reason));
      await waitFor(() => expect(line()?.textContent).toContain("Проверяем ход настройки сайта."));
      expect(line()?.querySelector("a")?.getAttribute("href")).toBe("/connect");
    });
  });
});
