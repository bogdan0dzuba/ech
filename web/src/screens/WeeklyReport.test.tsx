import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { demoWeeklyReport, demoWeeklyReports, DEMO_WEEK } from "../api/mockWeekly";
import type { MockAnalyticsState } from "../api/mockAnalytics";
import { ApiRequestError, type Api, type Connection, type Me, type Site, type WeeklyReport, type WeeklyReports } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import WeeklyReportPage, { WeeklyReportList } from "./WeeklyReport";
import { articlesYandexText, isWeekKey, noteFor, pendingText, ruleTitle, signalText, weekDelta, weekLabel } from "./weeklyReportModel";
import { normalizeWeeklyReport } from "../api/client";
import { dayWords } from "./monthlyReportModel";

afterEach(cleanup);

const st = (over: Partial<MockAnalyticsState> = {}): MockAnalyticsState => ({ scenario: "connected", site: {} as Site, connection: "connected", google: { status: "connected" } as Connection, ...over });
const demo = (over: Partial<MockAnalyticsState> = {}, opts = {}) => demoWeeklyReport(st(over), DEMO_WEEK, opts)!;
const me = (over: Partial<Me>): Me => ({ client: { id: "demo", name: "Сайт" }, platform_role: "client", membership_role: "owner", support: null, site: null, connections: [], ...over }) as unknown as Me;

function Ready({ children }: { children: React.ReactNode }) {
  return useSession().state.status === "ready" ? <>{children}</> : null;
}
function show(path: string, api: Partial<Record<keyof Api, unknown>>, who?: Me) {
  const routes = (
    <Routes>
      <Route path="/analytics" element={<WeeklyReportList />} />
      <Route path="/analytics/weeks/:week" element={<WeeklyReportPage />} />
    </Routes>
  );
  const all = who ? { me: vi.fn(async () => who), ...api } : api;
  render(
    <MemoryRouter initialEntries={[path]}>
      <ApiProvider api={all as unknown as Api}>{who ? <SessionProvider><Ready>{routes}</Ready></SessionProvider> : routes}</ApiProvider>
    </MemoryRouter>,
  );
}
const page = (r: WeeklyReport, who?: Me) => show(`/analytics/weeks/${r.week_start}`, { getWeeklyReport: vi.fn(async () => r) }, who);
const list = (r: WeeklyReports) => show("/analytics", { listWeeklyReports: vi.fn(async () => r) });
const text = () => document.body.textContent ?? "";

describe("тексты отчета за неделю", () => {
  it("неделя словами, в том числе через границу месяца и года", () => {
    expect(weekLabel("2027-02-08")).toBe("8-14 февраля 2027");
    expect(weekLabel("2027-01-25")).toBe("25-31 января 2027");
    expect(weekLabel("2027-03-29")).toBe("29 марта - 4 апреля 2027");
    expect(weekLabel("2026-12-28")).toBe("28 декабря 2026 - 3 января 2027");
    expect([isWeekKey("2027-02-08"), isWeekKey("2027-02-09"), isWeekKey("2027-02-30"), isWeekKey("abc")]).toEqual([true, false, false, false]);
  });
  it("малая прошлая неделя: без процента, с «было»", () => {
    const d = weekDelta("leads", "int", { now: 7, before: 4, delta: 3, pct: null, reason: "small_base" })!;
    expect([d.text, d.trend]).toEqual(["было 4", "neutral"]);
    expect(d.title).toContain("мало данных для процентов");
    expect(weekDelta("clicks", "int", { now: null, before: 4, delta: null, pct: null, reason: "no_data_week" })).toBeNull();
  });
  it("ждем отчет: три причины разными словами", () => {
    const p = (state: "waiting" | "error", reason: string | null) => pendingText({ week_start: "2027-02-08", state, reason });
    expect(p("waiting", "no_data_yet")).toContain("соберется в среду");
    expect(p("waiting", "sources_incomplete")).toContain("ждем числа");
    expect(p("error", "not_built")).toContain("задерживается");
  });
  it("Яндекс по статьям: предварительные дни не называются итогом недели; о выключенном сборе клиенту не пишем", () => {
    const y = demo().articles!.yandex;
    const s = articlesYandexText(y, false, dayWords)!;
    expect(s).toContain("предварительно");
    expect(s).toContain("это не итог недели");
    expect(s).toContain("с 8 февраля 2027 по 11 февраля 2027");
    const off = { ...y, status: "no_data" as const, reason: "monitoring_not_enabled" };
    expect(articlesYandexText(off, false, dayWords)).toBeNull();
    expect(articlesYandexText(off, true, dayWords)).toContain("не включен");
    for (const team of [false, true]) expect(articlesYandexText({ ...off, reason: "days_missing" }, team, dayWords)).toContain("за часть дней недели чисел нет");
  });
  it("у наблюдения только числа, по которым оно сработало", () => {
    const item = demo().signals.items.find((i) => i.rule === "near_top")!;
    expect(signalText(item, () => "")).toBe("Средняя позиция 11,4, показов за 28 дней: 86. До первой десятки недалеко.");
  });
  it("у запроса срок показов это даты снимка, а не 28 дней; без начала срок не называем", () => {
    const item = demo().signals.items.find((i) => i.rule === "low_ctr")!;
    expect(signalText(item, () => "")).toContain("показов с 8 февраля 2027 по 14 февраля 2027: 140");
    const open = signalText({ ...item, numbers: { ...item.numbers, window: { from: null, to: "2027-02-14" } } }, () => "");
    expect(open).toContain("показов: 140");
    expect(open).not.toContain("28 дней");
  });
  it("место внутри первой десятки не называем «почти в десятке»", () => {
    const item = demo().signals.items.find((i) => i.rule === "near_top")!;
    const at = (position: number) => ({ ...item.numbers, position });
    expect(ruleTitle("near_top", at(8.4))).toBe("Внизу первой десятки");
    expect(signalText({ ...item, numbers: at(8.4) }, () => "")).toContain("Это нижняя часть первой десятки.");
    expect(signalText({ ...item, numbers: at(10) }, () => "")).not.toContain("недалеко");
    expect(ruleTitle("near_top", at(10.4))).toBe("Почти в первой десятке");
  });
});

describe("список отчетов по неделям", () => {
  it("недели ссылками с проектом, пропущенная без ссылки", async () => {
    list(demoWeeklyReports(st()));
    const link = await screen.findByRole("link", { name: "8-14 февраля 2027" });
    expect(link.getAttribute("href")).toBe("/analytics/weeks/2027-02-08?project=demo");
    expect(screen.getByText("неделя пропущена")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "25-31 января 2027" })).toBeNull();
    expect(text()).toContain("новых наблюдений: 3");
  });
  it("новый проект: отчетов нет, сказано, когда ждать", async () => {
    list(demoWeeklyReports(st({ scenario: "fresh" })));
    await screen.findByText(/Отчетов по неделям пока нет/);
    // сервер называет прошлую неделю, а она может быть раньше первой собираемой: ее и день не обещаем
    expect(text()).toContain("после первой полной недели");
    expect(text()).not.toContain("8-14 февраля");
  });
  it("сбой загрузки не выдается за «отчетов нет»", async () => {
    show("/analytics", { listWeeklyReports: vi.fn(async () => { throw new ApiRequestError("boom", 500); }) });
    await screen.findByText("Не удалось загрузить отчеты по неделям");
    expect(screen.queryByText(/пока нет/)).toBeNull();
  });
});

describe("страница недели", () => {
  it("наполненный отчет: числа, «по данным на», без контрольного сравнения, наблюдения", async () => {
    page(demo());
    await screen.findByRole("heading", { level: 1, name: "Отчет за неделю 8-14 февраля 2027" });
    await screen.findByRole("region", { name: "Весь сайт: Яндекс" });
    expect(text()).toContain("по данным на");
    expect(text()).toContain("без контрольного сравнения");
    expect(document.querySelector('[data-source="goals"][data-metric="leads"]')!.textContent).toContain("было 4");
    expect(screen.getByRole("region", { name: "Что заметили" }).textContent).toContain("Почти в первой десятке");
    expect(screen.getByRole("link", { name: "Как выбрать вентиляцию для производственного цеха" })).toBeTruthy();
  });
  it("клиент не видит служебное и находки команды, команда видит", async () => {
    page(demo({}, { team: true }), me({}));
    await screen.findByRole("region", { name: "Весь сайт: Яндекс" });
    for (const name of ["Для команды", "Индексация в Яндексе"]) expect(screen.queryByRole("region", { name })).toBeNull();
    expect(document.querySelector('[data-role="robots"]')).toBeNull();
    cleanup();
    page(demo({}, { team: true }), me({ platform_role: "admin" }));
    await screen.findByRole("region", { name: "Для команды" });
    expect(screen.getByRole("region", { name: "Индексация в Яндексе" })).toBeTruthy();
    expect(screen.getByRole("region", { name: "Что заметили" }).textContent).toContain("Проблемы сайта в Вебмастере");
    expect(document.querySelector('[data-role="robots"]')!.textContent).toContain("18");
  });
  it("поддержка не видит ни одного числа Google", async () => {
    const r = demo({}, { team: true, hideGoogle: true });
    expect(r.google_hidden).toBe(true);
    expect([r.google, r.articles!.google, r.team.sources.some((s) => s.key.startsWith("google_"))]).toEqual([[], null, false]);
    page(r, me({ platform_role: "admin", support: { expires_at: "2099-01-01T00:00:00Z" } } as Partial<Me>));
    const google = await screen.findByRole("region", { name: "Весь сайт: Google" });
    expect(google.textContent).toContain("Числа Google видит только тот, кто ведет сайт.");
    expect(document.querySelector('[data-source^="google_"]')).toBeNull();
    expect(document.querySelector('[data-metric^="google_"]')).toBeNull();
    expect(text()).not.toContain("Search Console");
  });
  it("сбой источника: «это не ноль», а не нули", async () => {
    page(demo({ scenario: "failing" }));
    const yandex = await screen.findByRole("region", { name: "Весь сайт: Яндекс" });
    expect(yandex.textContent).toContain("Это не ноль");
    expect(yandex.querySelector("[data-metric]")).toBeNull();
    expect(screen.getByRole("region", { name: "Откуда пришли люди" }).textContent).toContain("Это не ноль");
    expect(screen.queryByText("Правила за эту неделю ничего не заметили.")).toBeNull();
  });
  it("пропущенная неделя, чужая и неверная ссылка", async () => {
    page(demoWeeklyReport(st(), "2027-01-25")!);
    await screen.findByText("Эта неделя пропущена");
    cleanup();
    show("/analytics/weeks/2027-02-01", { getWeeklyReport: vi.fn(async () => { throw new ApiRequestError("report_not_found", 404); }) });
    await screen.findByText("Такого отчета нет");
    cleanup();
    const get = vi.fn();
    show("/analytics/weeks/2027-02-09", { getWeeklyReport: get });
    await screen.findByText("Такого отчета нет");
    expect(get).not.toHaveBeenCalled();
  });
  it("ссылка другого проекта переключает проект; нет доступа говорится прямо, чужая неделя не открывается", async () => {
    const get = vi.fn(async () => demo());
    const selectProject = vi.fn(async () => { throw new ApiRequestError("project_not_found", 404); });
    show(`/analytics/weeks/${DEMO_WEEK}?project=other`, { getWeeklyReport: get, selectProject }, me({}));
    await screen.findByText("Нет доступа к этому отчету");
    expect(selectProject).toHaveBeenCalledWith("other");
    expect(get).not.toHaveBeenCalled();
  });
  it("ссылка проекта переключает сайт, а свой выбор сайта потом не отменяет", async () => {
    let selected = "demo";
    const who = (id: string) => me({ client: { id, name: id } } as unknown as Partial<Me>);
    const api = {
      me: vi.fn(async (id?: string) => who(id ?? selected)),
      selectProject: vi.fn(async (id: string) => { selected = id; }),
      getWeeklyReport: vi.fn(async () => demo()),
    };
    let pick: (id: string) => Promise<boolean> = async () => false;
    // как в Layout: смена сайта пересоздает экран
    function Keyed() {
      const { state, switchProject } = useSession();
      pick = switchProject;
      if (state.status !== "ready") return null;
      return (
        <Routes key={state.me.client!.id}>
          <Route path="/analytics" element={<p>список</p>} />
          <Route path="/analytics/weeks/:week" element={<WeeklyReportPage />} />
        </Routes>
      );
    }
    render(
      <MemoryRouter initialEntries={[`/analytics/weeks/${DEMO_WEEK}?project=other`]}>
        <ApiProvider api={api as unknown as Api}><SessionProvider><Keyed /></SessionProvider></ApiProvider>
      </MemoryRouter>,
    );
    await screen.findByRole("region", { name: "Весь сайт: Яндекс" });
    expect(api.selectProject).toHaveBeenCalledWith("other");
    await act(async () => { await pick("third"); });
    await screen.findByText("список");
    expect(selected).toBe("third");
  });
  it("отключенному сайту отчет не обещаем", async () => {
    const off = me({ site: { url: "https://ventprom.example" }, client: { id: "demo", name: "Сайт", site_off: true } } as unknown as Partial<Me>);
    show("/analytics", { listWeeklyReports: vi.fn(async () => demoWeeklyReports(st({ scenario: "fresh" }))) }, off);
    await screen.findByText(/Пока сайт отключен/);
    expect(text()).not.toContain("в среду");
    cleanup();
    const ready = demoWeeklyReports(st());
    const waiting = { ...ready, pending: { week_start: "2027-02-15", state: "waiting" as const, reason: "sources_incomplete" } };
    show("/analytics", { listWeeklyReports: vi.fn(async () => waiting) }, off);
    await screen.findByRole("link", { name: "8-14 февраля 2027" });
    expect(text()).not.toContain("ждем числа");
  });
  it("поддержка по ссылке другого сайта проект не переключает", async () => {
    const selectProject = vi.fn(), get = vi.fn();
    show(`/analytics/weeks/${DEMO_WEEK}?project=fourth`, { getWeeklyReport: get, selectProject }, me({ platform_role: "admin", support: { expires_at: "2099-01-01T00:00:00Z" } } as Partial<Me>));
    await screen.findByText(/Режим поддержки открыт только для этого/);
    expect([selectProject.mock.calls.length, get.mock.calls.length]).toEqual([0, 0]);
  });
  it("скрытые находки Google: команде только число, клиенту ничего", async () => {
    const r = demo();
    const hidden = { ...r, signals: { ...r.signals, google_counts: [{ rule: "site_drop", count: 2 }], complete: false } };
    page(hidden, me({ platform_role: "admin" }));
    await screen.findByText(/Наблюдений по Google: 2/);
    cleanup();
    page(hidden, me({}));
    await screen.findByRole("region", { name: "Весь сайт: Яндекс" });
    expect(text()).not.toContain("Наблюдений по Google");
  });
  it("сеть оборвалась при переходе на сайт отчета: это не «нет доступа», есть повтор", async () => {
    const selectProject = vi.fn(async () => { throw new ApiRequestError("network", 0); });
    // свой номер сайта: у MemoryRouter ключ первой записи один на все тесты, и прежний переход «уже открывали»
    show(`/analytics/weeks/${DEMO_WEEK}?project=third`, { getWeeklyReport: vi.fn(), selectProject }, me({}));
    await screen.findByText("Не удалось открыть отчет");
    fireEvent.click(screen.getByRole("button", { name: /Повторить/ }));
    await waitFor(() => expect(selectProject.mock.calls.length).toBeGreaterThan(2));
  });
  it("список раскрывается целиком", async () => {
    const r = demoWeeklyReports(st());
    const many = { ...r, weeks: Array.from({ length: 6 }, (_, i) => ({ ...r.weeks[0], week_start: new Date(Date.parse("2027-02-08") - i * 7 * 86400_000).toISOString().slice(0, 10) })) };
    list(many);
    await screen.findByRole("link", { name: "8-14 февраля 2027" });
    const links = () => within(screen.getByRole("region", { name: "Отчеты по неделям" })).getAllByRole("link");
    expect(links()).toHaveLength(4);
    fireEvent.click(screen.getByRole("button", { name: "Показать все" }));
    await waitFor(() => expect(links()).toHaveLength(6));
  });
});

describe("чего нельзя сказать клиенту", () => {
  const raw = (over: { parts?: Record<string, unknown>; signals?: Record<string, unknown> }) =>
    normalizeWeeklyReport({ week_start: DEMO_WEEK, status: "ok", built_at: "2027-02-17T07:10:00+00:00", parts: over.parts ?? {}, signals: over.signals ?? { status: "not_available" } });
  const rule = (reason: string | null) => ({ rule: "site_drop", system: "google", status: "counted", reason });
  it("«ничего не заметили» только когда правда ничего: не при находках команды и не при скрытых находках Google", () => {
    expect(raw({ signals: { status: "ok", rules: [rule(null)], items: [] } }).signals.complete).toBe(true);
    expect(raw({ signals: { status: "ok", rules: [rule("team_review")], items: [] } }).signals.complete).toBe(false);
    const hidden = raw({ signals: { status: "ok", rules: [rule(null)], items: [], google_counts: [{ rule: "site_drop", count: 2 }] } }).signals;
    expect([hidden.complete, hidden.google_counts]).toEqual([false, [{ rule: "site_drop", count: 2 }]]);
  });
  it("часть не собралась по нашей ошибке: сказано прямо, страница не пустая", async () => {
    const broken = { status: "no_data", body: { reason: "internal" } };
    page(raw({ parts: { summary_yandex: broken, traffic: broken, articles: broken } }));
    await screen.findByText(/Не удалось собрать: числа Яндекса по всему сайту, источники визитов, статьи Echo AI/);
  });
  it("прошлая неделя статей, посчитанная не по всем страницам, не выдается за точное число", () => {
    const r = raw({ parts: { articles: { status: "ok", body: { published_week: 0, published_total: 1, contribution: {
      status: "ok", values: { visits: 10 }, site: {}, share: {}, previous: { visits: 3 }, changes: { visits: { now: 10, before: null } } } } } } });
    expect(r.articles!.metrika_previous.visits).toBeNull();
  });
  it("оговорка Метрики клиенту не отсылает на экран команды", () => {
    const note = { code: "metrika", text: "заявки «Здоровья сайта»" };
    expect(noteFor(note, false)).not.toContain("Здоровья сайта");
    expect(noteFor(note, true)).toBe(note.text);
  });
});

describe("служебное и оговорки о неполных числах", () => {
  it("«не считалось» видит команда, а не клиент", async () => {
    const r = demo();
    const skipped = { ...r, signals: { ...r.signals, not_counted: [{ rule: "site_drop", system: "yandex", text: "не хватает дней" }] } };
    page(skipped, me({ platform_role: "admin" }));
    await screen.findByText(/не считалось, не хватает дней/);
    cleanup();
    page(skipped, me({}));
    await screen.findByRole("region", { name: "Весь сайт: Яндекс" });
    expect(text()).not.toContain("не считалось");
  });
  it("визиты статей при неназванных страницах это «не меньше», а не точное число", async () => {
    const r = demo();
    const unnamed = { ...r, articles: { ...r.articles!, metrika: { ...r.articles!.metrika!, status: "ok" as const, unnamed: { visits: 4, leads: 0 } } } };
    page(unnamed);
    await screen.findByRole("region", { name: "Весь сайт: Яндекс" });
    expect(document.querySelector('[data-source="articles"][data-metric="visits"] .kpi-val')!.textContent).toContain("не меньше");
  });
  it("доля упоминаний только у замера с выводом", () => {
    const runs = [false, true].map((conclusion) => ({ system: "alice", kind: "search", measured_on: "2027-02-09", conclusion, mention_share: 0.4 }));
    const r = normalizeWeeklyReport({ week_start: DEMO_WEEK, status: "ok", parts: { ai: { status: "ok", body: { citation: { status: "ok", runs } } } } });
    expect(r.ai!.runs.map((x) => x.mention_share)).toEqual([null, 0.4]);
  });
});
