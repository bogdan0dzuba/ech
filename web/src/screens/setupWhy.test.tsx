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

function show(screen_: "health" | "analytics", me: Me, setup: SiteSetup | null | Error | Promise<SiteSetup | null>, sources: HealthSource[] = [], path = "/analytics") {
  const demo: MockAnalyticsState = { scenario: "connected", site: {} as Site, connection: "connected", google: null };
  const never = () => new Promise(() => {});
  const api = {
    me: vi.fn().mockResolvedValue(me),
    getSiteSetup: vi.fn(() => (setup instanceof Error ? Promise.reject(setup) : Promise.resolve(setup))),
    getSiteHealth: vi.fn().mockResolvedValue({ generated_at: "2026-12-16T10:00:00Z", site: URL, sources }),
    getMetricPeriods: vi.fn(async (s, p, o) => demoPeriods(demo, s, p, o)), getFreshNumbers: vi.fn(async () => demoFresh(demo)),
    getMetricHistory: vi.fn(never), getInsights: vi.fn(never), getTrafficSources: vi.fn(never), getArticlesContribution: vi.fn(never), getChartMarkers: vi.fn(never), listPublished: vi.fn(never), getPageWatch: vi.fn(never), getPageEdit: vi.fn(never), getPageMerge: vi.fn(never), getSitePages: vi.fn(never), listPublishedResults: vi.fn(never),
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
