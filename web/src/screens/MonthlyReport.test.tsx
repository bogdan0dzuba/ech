import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { normalizeMonthlyReport, normalizeMonthlyReports } from "../api/client";
import { ApiProvider } from "../api/context";
import { demoMonthlyReport, demoMonthlyReports } from "../api/mockMonthly";
import type { MockAnalyticsState } from "../api/mockAnalytics";
import { ApiRequestError, type Api, type Connection, type ContributionBlock, type Me, type MonthChange, type MonthlyReport, type MonthlyReports, type MonthSource, type MonthTrafficLine, type Site } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Analytics from "./Analytics";
import MonthlyReportPage from "./MonthlyReport";
import { aiLine, articlesView, lineDelta, materialRows, monthBlock, monthDelta, monthLabel, monthScale, nextText, topNumbers } from "./monthlyReportModel";

afterEach(cleanup);

const st = (over: Partial<MockAnalyticsState> = {}): MockAnalyticsState => ({ scenario: "connected", site: {} as Site, connection: "connected", google: { status: "connected" } as Connection, ...over });
const demo = (month = "2027-01", over: Partial<MockAnalyticsState> = {}) => demoMonthlyReport(st(over), month)!;

function show(path: string, api: Partial<Record<keyof Api, unknown>>) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <ApiProvider api={api as unknown as Api}>
        <Routes>
          <Route path="/analytics" element={<Analytics />} />
          <Route path="/analytics/months/:month" element={<MonthlyReportPage />} />
        </Routes>
      </ApiProvider>
    </MemoryRouter>,
  );
}
const page = (r: MonthlyReport) => show(`/analytics/months/${r.month}`, { getMonthlyReport: vi.fn(async () => r) });
const tile = (source: string, metric: string) => document.querySelector(`[data-source="${source}"][data-metric="${metric}"]`);
const c = (over: Partial<MonthChange>): MonthChange => ({ now: null, before: null, delta: null, pct: null, reason: null, ...over });

describe("тексты отчета за месяц", () => {
  it("месяц и срок словами", () => {
    expect(monthLabel("2027-01")).toBe("январь 2027");
    expect(monthLabel("2027-13")).toBe("");
    for (const [state, text] of [["later", /соберется 3 февраля 2027, .*не позже 10 февраля 2027/], ["collecting", /как только они придут, не позже 10 февраля 2027\. Если в «Подключениях» просят войти заново/], ["delayed", /задерживается/], ["no_data", /Отчитываться пока не о чем/], ["held", /новые отчеты не собираются/]] as const) {
      expect(nextText({ month: "2027-01", state, from: "2027-02-03", to: "2027-02-10" })).toMatch(text);
    }
  });
  it("процент берется у сервера (по среднему за день), а не из сумм", () => {
    // 1000 за 31 день против 903,2 за 28 дней: суммы +10,7%, по среднему за день 0
    expect(monthDelta("visits", "int", c({ now: 1000, before: 903, delta: 97, pct: 0 })).text).toBe("без изменений");
    const up = monthDelta("visits", "int", c({ now: 2000, before: 1000, delta: 1000, pct: 80.6 }));
    expect([up.text, up.trend]).toEqual(["+80,6%", "good"]);
    expect(up.title).toContain("по среднему за день");
    expect(monthDelta("visits", "int", c({ now: 105, before: 100, delta: 5, pct: 5 })).trend).toBe("neutral");
    // падение до нуля и почти до нуля: красное, не «обычные колебания»
    for (const now of [0, 1]) {
      const down = monthDelta("visits", "int", c({ now, before: 3100, delta: now - 3100, pct: -100 }));
      expect([down.text, down.trend]).toEqual(["\u2212100%", "bad"]);
      expect(down.title).not.toContain("колебаний");
    }
    // колебания считаются от прошлого месяца, приведенного к длине этого
    expect(monthScale({ from: "2027-02-01", to: "2027-02-28" }, { from: "2027-01-01", to: "2027-01-31" })).toBeCloseTo(28 / 31);
    const feb = c({ now: 460, before: 440, delta: 20, pct: 15.7 });
    expect([monthDelta("visits", "int", feb).trend, monthDelta("visits", "int", feb, 28 / 31).trend]).toEqual(["neutral", "good"]);
  });
  it("нет данных не ноль; малая база без процента; позиция только разницей", () => {
    expect(monthDelta("leads", "int", c({ reason: "no_data_month" })).text).toBe("нет данных");
    expect(monthDelta("leads", "int", c({ now: 5, reason: "no_data_previous" })).text).toBe("нет сравнения");
    expect(monthDelta("leads", "int", c({ now: 5, before: 2, delta: 3, reason: "small_base" })).text).toBe("было 2");
    expect(monthDelta("leads", "int", c({ now: 5, reason: "leads_not_comparable" })).title).toMatch(/Набор целей/);
    expect(monthDelta("avg_position", "dec", c({ now: 14.2, before: 16.9, delta: -2.7 }))).toMatchObject({ text: "\u22122,7", trend: "good" });
    expect(monthDelta("avg_position", "dec", c({ now: 3, before: 9, reason: "small_base" })).text).toBe("мало показов");
  });
  it("материал на нескольких площадках одной строкой; незнакомая площадка не ломает список", () => {
    const rows = materialRows([
      { channel: "site", title: "А", url: "https://a.ru/", day: "2027-01-01" },
      { channel: "tg", title: "А", url: null, day: "2027-01-02" },
      { channel: "new", title: "Б", url: null, day: "2027-01-03" },
      { channel: "site", title: "А", url: "https://a.ru/2", day: "2027-01-04" },
    ]);
    expect(rows.map((r) => [r.title, r.places.map((p) => p.label).join("+")])).toEqual([["А", "Сайт+Telegram"], ["Б", "Другая площадка"], ["А", "Сайт"]]);
  });
  it("оба месяца по нулям: плашки в таблице нет; прошлый месяц не ноль: есть", () => {
    const l = (now: number, before: number) => ({ key: "ads", label: "Реклама", visits: now, leads: null, change: { visits: c({ now, before, delta: now - before, reason: "small_base" }), leads: null } }) as unknown as MonthTrafficLine;
    expect(lineDelta(l(0, 0), "visits")).toBeNull();
    expect(lineDelta(l(0, 3), "visits")?.text).toBe("было 3");
  });
  it("генеративный поиск без чисел: молчим, если нет и основного Google; есть основной: причина видна", () => {
    const src = (key: string, values: object | null) => ({ key, title: key, origin: key, status: values ? "ok" : "no_data", reason: values ? null : "days_missing", values, changes: {} }) as unknown as MonthSource;
    const main = { impressions: 10, clicks: 1, avg_position: 5 };
    expect(monthBlock([src("google_search", null), src("google_genai", null)], "google").notes.map((n) => n.source)).toEqual(["google_search"]);
    expect(monthBlock([src("google_search", main), src("google_genai", null)], "google").notes.map((n) => n.source)).toEqual(["google_genai"]);
  });
  it("необязательные источники Google без подключения не упоминаются, основной с причиной", () => {
    const b = monthBlock(demo("2027-01", { google: null }).google, "google");
    expect(b.tiles).toEqual([]);
    expect(b.notes).toHaveLength(1);
    expect(b.notes[0].text).toMatch(/Google не подключен/);
  });
});

describe("часть чисел источника пуста", () => {
  const src = (over: object) => ({ key: "search", title: "", origin: "Яндекс Вебмастер", status: "partial" as const, reason: "no_numbers", values: null, changes: {}, ...over });
  it.each([["ok", null], ["partial", "no_numbers"]])("ноль показов (%s): нет позиции, а не «источник не передал ни одного числа»", (status, reason) => {
    const b = monthBlock([src({ status, reason, values: { impressions: 0, clicks: 0, avg_position: null } })], "yandex");
    expect(b.tiles.map((t) => t.value)).toEqual(["0", "0", "нет данных"]);
    expect(b.notes).toEqual([{ source: "Средняя позиция", text: "показов за месяц не было, поэтому позиции нет." }]);
  });
  it("заявки не посчитаны; цели не выбраны: одна причина, не две", () => {
    const goals = { key: "goals", origin: "Яндекс Метрика", values: { visits_no_robots: 1500, visits: 1600, leads: null } };
    expect(monthBlock([src(goals)], "yandex").notes.map((n) => n.text)).toEqual([expect.stringMatching(/не посчитаны по выбранным целям/)]);
    const none = monthBlock([src({ ...goals, changes: { leads: c({ reason: "leads_not_chosen" }) } })], "yandex").notes;
    expect(none.map((n) => n.text)).toEqual([expect.stringMatching(/не выбраны цели/)]);
  });
});

describe("разбор ответа сервера", () => {
  it("битое число = null, опасная ссылка убрана, чужой адрес обновления заменен", () => {
    const r = normalizeMonthlyReport({
      month: "2027-01", built_at: "x", late: "да",
      parts: {
        materials: { body: { items: [{ channel: "site", title: "Т", url: "javascript:alert(1)", day: "2027-01-01" }, { title: "без дня" }] } },
        summary_yandex: { body: { sources: [{ key: "search", status: "partial", current: { values: { clicks: "12", impressions: 0 } }, changes: { clicks: { now: "1" } } }, null] } },
        summary_google: { status: "no_data", reason: "support_hidden", body: null },
        traffic: { body: { status: "ok", lines: [{ key: "direct", label: "Прямые", visits: null }, 5], total: null } },
        notes: { body: { notes: [{ text: "Т" }, {}], updates: { events: [{ id: "u", link: "https://evil.example/" }] } } },
      },
    });
    expect(r.materials.items).toEqual([{ channel: "site", title: "Т", url: null, day: "2027-01-01" }]);
    expect(r.yandex[0].values).toEqual({ clicks: null, impressions: 0 });
    expect([r.late, r.google_hidden, r.yandex.length, r.traffic.lines[0].visits, r.updates[0].link]).toEqual([false, true, 1, null, "/obnovleniya/"]);
    expect(() => normalizeMonthlyReport({ month: "2027-1", parts: {} })).toThrow();
    expect(() => normalizeMonthlyReports({})).toThrow();
    expect(normalizeMonthlyReports({ months: [{ month: "bad" }], next: { month: "2027-01", state: "odd" } })).toEqual({ months: [], next: null });
  });
});

describe("вкладка «Отчеты по месяцам»", () => {
  const list = (v: MonthlyReports | Error) => show("/analytics?tab=months", { listMonthlyReports: v instanceof Error ? vi.fn().mockRejectedValue(v) : vi.fn(async () => v) });
  it("список со ссылками, пометка опоздания и срок следующего; фильтров периода нет", async () => {
    list(demoMonthlyReports(st()));
    const link = await screen.findByRole("link", { name: "Январь 2027" });
    expect(link.getAttribute("href")).toBe("/analytics/months/2027-01");
    expect(screen.getByText(/собран позже срока/)).toBeTruthy();
    expect(document.querySelector('[data-role="next-report"]')?.textContent).toMatch(/февраль 2027 соберется 3 марта 2027, .*не позже 10 марта 2027/);
    expect(screen.queryByRole("toolbar", { name: "Фильтры аналитики" })).toBeNull();
  });
  it("отчетов еще нет: сказано, когда появится", async () => {
    list({ months: [], next: { month: "2027-01", state: "later", from: "2027-02-03", to: "2027-02-10" } });
    expect(await screen.findByText(/соберется 3 февраля 2027/)).toBeTruthy();
  });
  it("сбой загрузки с повтором", async () => {
    list(new Error("500"));
    expect(await screen.findByRole("button", { name: "Повторить" })).toBeTruthy();
  });
});

describe("страница отчета", () => {
  it("материалы, числа, источники, оговорки", async () => {
    page(demo());
    expect(await screen.findByRole("heading", { level: 1, name: "Отчет за январь 2027" })).toBeTruthy();
    const out = screen.getByRole("region", { name: "Что вышло" });
    expect(within(out).getByText("2 материала")).toBeTruthy();
    const tg = within(out).getByRole("link", { name: /^Telegram: Как выбрать/ });
    expect([tg.getAttribute("href"), tg.getAttribute("rel")]).toEqual(["https://t.me/example/12", "noopener noreferrer"]);
    expect(out.querySelector('[data-channel="dzen"] a')).toBeNull();
    expect(out.textContent).toContain("вышло 2 из 24");
    expect(tile("goals", "visits_no_robots")?.textContent).toContain("1");
    expect(tile("goals", "visits")).toBeNull(); // визиты с роботами в отчет не выносим
    expect(tile("google_search", "clicks")?.textContent).toContain("148");
    const rows = screen.getByRole("region", { name: "Откуда пришли люди" });
    expect(rows.querySelector('[data-row="total"] [data-col="leads"]')?.textContent).toContain("26");
    expect(rows.textContent).toContain("Из нейросетей: ChatGPT 6, Perplexity 3");
    expect(screen.getByRole("link", { name: "Пример обновления поиска" }).getAttribute("href")).toBe("https://echo-ai.tech/obnovleniya/google/#demo-update");
  });
  it("первый месяц: сравнения нет, и это сказано", async () => {
    page(demo("2026-12"));
    await screen.findByText("В этом месяце материалы не выходили.");
    expect(document.querySelectorAll(".delta")).toHaveLength(0);
    expect(screen.getAllByText("сравнить с прошлым месяцем пока нельзя").length).toBeGreaterThan(0);
    expect(screen.getByText(/Чисел за прошлый месяц нет/)).toBeTruthy();
  });
  it("источники визитов не собраны за весь месяц: причина, не ноль; цели не выбраны: столбца заявок нет", async () => {
    const r = demo();
    page({ ...r, traffic: { ...r.traffic, status: "no_data", reason: "incomplete_month", total: null, lines: [] } });
    expect((await screen.findByRole("region", { name: "Откуда пришли люди" })).textContent).toMatch(/неполная сумма была бы занижена/);
    cleanup();
    page({ ...r, traffic: { ...r.traffic, leads: "not_chosen" } });
    const t = await screen.findByRole("region", { name: "Откуда пришли люди" });
    expect(within(t).queryByRole("columnheader", { name: "Заявки" })).toBeNull();
    expect(t.textContent).toContain("не выбраны цели Метрики");
  });
  it("визиты есть не с начала месяца; материалы без даты выхода названы", async () => {
    const r = demo();
    page({ ...r, traffic: { ...r.traffic, data_from: "2027-01-12" }, materials: { ...r.materials, date_unknown: 2 } });
    expect((await screen.findByRole("region", { name: "Откуда пришли люди" })).textContent).toMatch(/Визиты есть с 12/);
    expect(screen.getByRole("region", { name: "Что вышло" }).textContent).toMatch(/Еще у 2 материалов дата выхода неизвестна/);
    cleanup();
    page(r);
    expect((await screen.findByRole("region", { name: "Откуда пришли люди" })).textContent).not.toContain("Визиты есть с");
    expect(screen.getByRole("region", { name: "Что вышло" }).textContent).not.toContain("неизвестна");
  });
  it("строка о разборе чужих материалов: сколько посмотрели и какие темы добавили", async () => {
    const r = demo();
    page({ ...r, materials: { ...r.materials, research: { materials: 2, topics: ["А", "Б", "В", "Г", "Д", "Е"] } } });
    const text = (await screen.findByRole("region", { name: "Что вышло" })).textContent;
    expect(text).toContain("изучили 2 свежих материала других авторов по вашей теме. В список");
    expect(text).toContain("В список тем добавили: «А», «Б», «В», «Г», «Д» и еще 1.");
    cleanup();
    page({ ...r, materials: { ...r.materials, research: null } });
    expect((await screen.findByRole("region", { name: "Что вышло" })).textContent).not.toContain("Перед выбором тем");
    expect(normalizeMonthlyReport({ month: "2027-01", parts: { materials: { body: { research: { materials: 12, topics: ["Т", 5] } } } } }).materials.research).toEqual({ materials: 12, topics: ["Т"] });
    expect(normalizeMonthlyReport({ month: "2027-01", parts: { materials: { body: {} } } }).materials.research).toBeNull();
  });
  it("поддержка: чисел Google нет, сказано почему", async () => {
    page({ ...demo(), google: [], google_hidden: true });
    expect(await screen.findByText("Числа Google видит только тот, кто ведет сайт.")).toBeTruthy();
    expect(document.querySelector('[data-source^="google"]')).toBeNull();
  });
  it("сервер Google не предлагает: блока Google нет; предлагает: причина видна", async () => {
    const WhenReady = () => (useSession().state.status === "ready" ? <Routes><Route path="/analytics/months/:month" element={<MonthlyReportPage />} /></Routes> : null);
    for (const offered of [false, true]) {
      const who = { user: { id: "u" }, client: { id: "c", name: "В", slug: "v" }, platform_role: null, google_available: offered, connections: [] } as unknown as Me;
      const api = { me: vi.fn().mockResolvedValue(who), getMonthlyReport: vi.fn(async () => demo("2027-01", { google: null })) };
      render(<MemoryRouter initialEntries={["/analytics/months/2027-01"]}><ApiProvider api={api as unknown as Api}><SessionProvider><WhenReady /></SessionProvider></ApiProvider></MemoryRouter>);
      await screen.findByRole("region", { name: "Откуда пришли люди" });
      expect(Boolean(screen.queryByRole("region", { name: "Поиск Google" }))).toBe(offered);
      cleanup();
    }
  });
  it("404 и неверный адрес: отчета нет, без кнопки повтора; иной сбой с повтором", async () => {
    show("/analytics/months/2027-01", { getMonthlyReport: vi.fn().mockRejectedValue(new ApiRequestError("report_not_found", 404)) });
    expect(await screen.findByText("Такого отчета нет")).toBeTruthy();
    cleanup();
    const api = { getMonthlyReport: vi.fn() };
    show("/analytics/months/2027-13", api);
    expect(await screen.findByText("Такого отчета нет")).toBeTruthy();
    expect(api.getMonthlyReport).not.toHaveBeenCalled();
    cleanup();
    show("/analytics/months/2027-01", { getMonthlyReport: vi.fn().mockRejectedValue(new Error("сеть")) });
    await waitFor(() => expect(screen.getByRole("button", { name: "Повторить" })).toBeTruthy());
  });
});

describe("что сделали статьи и что ответили нейросети (Issue #2081)", () => {
  const block = (over: Partial<ContributionBlock> = {}): ContributionBlock => ({ source: "", status: "ok", reason: null, from: "2027-01-01", to: "2027-01-31", fetched_at: null, stale: null, articles: null, values: { visits: 12, leads: 1 }, site: { visits: 240, leads: 4 }, share: { visits: 5, leads: 25 }, ...over });
  const none = (reason: string) => block({ status: "no_data", reason, from: null, to: null, values: {}, site: {}, share: {} });
  const jan = { from: "2027-01-01", to: "2027-01-31" };
  const view = (metrika: ContributionBlock, google: ContributionBlock | null = null) => articlesView({ metrika, google, top: [] }, jan);

  it("обе части на странице: числа, доля сайта, лучшие статьи ссылкой, ответы по системам", async () => {
    page(demo());
    const s = await screen.findByRole("region", { name: "Что сделали наши статьи" });
    expect(tile("articles", "visits")?.textContent).toMatch(/не меньше 46.*не меньше 11,4% от 402 визитов из поиска/);
    expect(tile("articles", "leads")?.textContent).toContain("33,3% от 9 заявок из поиска");
    expect(tile("articles", "google_clicks")?.textContent).toContain("19");
    expect(s.textContent).toContain("когда вышла первая статья");
    const [first] = within(s).getAllByRole("listitem");
    expect(within(first).getByRole("link").getAttribute("href")).toBe("https://ventprom.example/blog/obsluzhivanie/");
    expect(first.textContent).toContain("заявки: 2, визиты из поиска: не меньше 17, переходы из Google: 6");
    const ai = screen.getByRole("region", { name: "Что отвечают нейросети" });
    expect(ai.querySelector('[data-system="alice"]')?.textContent).toContain("назвали в 4 из 15 ответов");
    expect(ai.querySelector('[data-system="chatgpt"]')?.textContent).toContain("Ни в одном из 14 ответов");
    expect(ai.querySelector('[data-system="perplexity"]')?.textContent).toContain("Мало ответов для вывода: 7 из 15.");
    expect(ai.textContent).not.toContain("%");
  });
  it("отчет, собранный раньше: новых частей нет, остальное на месте", async () => {
    const old = normalizeMonthlyReport({ month: "2027-01", built_at: "2027-02-03T00:00:00Z", parts: { header: { body: {} }, materials: { body: { items: [] } } } });
    expect([old.articles, old.ai_answers]).toEqual([null, null]);
    page({ ...demo(), articles: null, ai_answers: null });
    await screen.findByRole("region", { name: "Откуда пришли люди" });
    expect(screen.queryByRole("region", { name: "Что сделали наши статьи" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Что отвечают нейросети" })).toBeNull();
  });
  it("статей и замеров не было: причина словами", async () => {
    page(demo("2026-12"));
    expect((await screen.findByRole("region", { name: "Что сделали наши статьи" })).textContent).toContain("не нашлось наших статей");
    const ai = screen.getByRole("region", { name: "Что отвечают нейросети" });
    expect(ai.textContent).toContain("замер ответов нейросетей не был включен");
    expect(ai.textContent).not.toContain("не замеряли");
  });
  it.each([true, null])("замер включен (%s), но в этом месяце его не было: сказано именно это", async (ai_enabled) => {
    page({ ...demo("2026-12"), ai_enabled });
    const ai = await screen.findByRole("region", { name: "Что отвечают нейросети" });
    expect(ai.textContent).toContain("В этом месяце мы не замеряли ответы нейросетей");
    expect(ai.textContent).not.toContain("не был включен");
  });
  it("включен ли замер, берем из отчета; прежний отчет об этом молчит", () => {
    const enabled = (body: object) => normalizeMonthlyReport({ month: "2027-01", built_at: "2027-02-03T00:00:00Z", parts: { ai_answers: { status: "no_data", body } } }).ai_enabled;
    expect([enabled({ systems: [], enabled: false }), enabled({ systems: [], enabled: true }), enabled({ systems: [] })]).toEqual([false, true, null]);
  });
  it("нет данных это причина, а не ноль", () => {
    expect(view(none("days_missing"))).toEqual({ tiles: [], from: null, notes: ["Яндекс Метрика: За часть дней месяца чисел нет, поэтому итог не показан: неполная сумма была бы занижена. Это не ноль."] });
    expect(view(none("not_connected")).notes).toEqual(["Яндекс Метрика: Яндекс не подключен."]);
    const hidden = view(block({ values: { visits: null, leads: null }, share: {}, unnamed: { visits: 9, leads: 1 } }));
    expect(hidden.tiles.map((t) => t.value)).toEqual(["нет данных", "нет данных"]);
    expect(hidden.notes[0]).toMatch(/ни одной нашей статьи в этом месяце не назвала\. Это не ноль\./);
    expect(view(block()).notes).toEqual(["Показов и переходов Яндекса по отдельным статьям в отчете пока нет."]);
  });
  it("заявки: цели не выбраны, плитки нет; посчитаны не за все дни, сказано", () => {
    expect(view(block({ leads_reason: "not_chosen" })).tiles.map((t) => t.metric)).toEqual(["visits"]);
    expect(view(block({ leads_reason: "no_data", values: { visits: 12, leads: null } })).tiles[1]).toMatchObject({ value: "нет данных", warn: "за часть дней не посчитаны" });
  });
  it("о заявках сноска говорит, только если Метрика скрыла и заявки", () => {
    const note = (unnamed: Record<string, number>, over: Partial<ContributionBlock> = {}) => view(block({ unnamed, ...over })).notes[0];
    expect(note({ visits: 9, leads: 0 })).toMatch(/поэтому визитов у статей/);
    expect(note({ visits: 9, leads: 1 })).toMatch(/поэтому визитов и заявок у статей/);
    expect(note({ visits: 9, leads: 1 }, { leads_reason: "not_chosen" })).toMatch(/поэтому визитов у статей/);
  });
  it("Google: о закрытом доступе говорит его часть, о чужом сайте и недостающих днях эта", () => {
    const google = (reason: string) => view(block(), none(reason)).notes.filter((n) => n.startsWith("Google"));
    expect(google("not_connected")).toEqual([]);
    expect(google("other_site")[0]).toMatch(/не входят в сайт/);
    expect(google("days_missing")[0]).toMatch(/неполная сумма/);
  });
  it("начало чисел только если первая статья вышла среди месяца", () => {
    expect(view(block()).from).toBeNull();
    expect(view(block({ from: "2027-01-12" })).from).toBe("2027-01-12");
  });
  it("строка лучшей статьи без пустых чисел; замер оборван: без доли", () => {
    const a = { title: "Т", url: "https://a.example/", published_on: null, visits: 3, leads: 0, clicks: null };
    expect(topNumbers(a, undefined)).toBe("визиты из поиска: 3");
    expect(aiLine({ system: "alice", kind: "search", measured_on: "2027-01-02", named: null, answered: 3, total: 15, note: "limit" })).toEqual({ title: "Алиса AI", text: "Замер прерван, данных для вывода нет." });
  });
  it("разбор: порядок лучших из части Google, если она есть; опасная ссылка и битый замер отброшены", () => {
    const top = (u: string) => [{ url: u, title: "Т", visits: 1, leads: -1 }, { url: "javascript:alert(1)", title: "x" }];
    const parts = { articles: { status: "ok", body: { values: { visits: 1 }, top: top("https://m.example/") } }, articles_google: { status: "ok", body: { values: { clicks: 1 }, top: top("https://g.example/") } }, ai_answers: { status: "ok", body: { systems: [{ system: "alice", kind: "search", measured_on: "вчера" }, { system: "chatgpt", kind: "x", measured_on: "2027-01-05", named: "3", answered: 5, total: 5, note: "?" }] } } };
    const r = normalizeMonthlyReport({ month: "2027-01", parts });
    expect(r.articles?.top).toEqual([{ url: "https://g.example/", title: "Т", published_on: null, visits: 1, leads: null, clicks: null }]);
    expect(r.ai_answers).toEqual([{ system: "chatgpt", kind: "search", measured_on: "2027-01-05", named: null, answered: 5, total: 5, note: null }]);
    const hidden = normalizeMonthlyReport({ month: "2027-01", parts: { ...parts, articles_google: { status: "no_data", reason: "support_hidden", body: null } } });
    expect(normalizeMonthlyReport({ month: "2027-01", parts: { ai_answers: { status: "no_data", reason: "support_hidden", body: null } } }).ai_answers).toBeNull();
    expect([hidden.articles?.google, hidden.articles?.top[0].url]).toEqual([null, "https://m.example/"]);
  });
});

describe("чего обычно ждать (Issue #2203)", () => {
  it("строка сервера стоит в отчете; у отчета, собранного раньше, ее нет", async () => {
    const r = demo();
    page(r);
    await screen.findByText(/Что вышло/);
    expect(document.querySelector('[data-role="outlook"]')!.textContent).toBe(`На конец месяца. ${r.outlook}`);
    cleanup();
    page({ ...r, outlook: null });
    await screen.findByText(/Что вышло/);
    expect(document.querySelector('[data-role="outlook"]')).toBeNull();
  });
});
