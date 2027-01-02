import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me, PackageView } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Home from "./Home";
import { emptyHomeResults, homeStubs, pcStub } from "./homeStubs";

// Главная, блок «Ваш пакет и ход работы» (приоритет 6, 18.12): за что платит, что вышло, что делаем, что ждет согласия,
// когда следующая публикация. Нет данных не ноль; сбой пакета не роняет остальной экран.

const site = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: "1", webmaster_host_id: "https:ventprom.example:443", gsc_site_url: null, ga4_property_id: null };
const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
  site,
};

const pkg: PackageView = {
  package: { title: "Рост", articles_per_month: 4, term_months: 6, started_on: "2026-12-04", opening_balance: 0, closed: false, closed_reason: null },
  ends_on: "2027-06-03",
  months: [{ n: 1, from: "2026-12-04", to: "2027-01-03", state: "current", paid: 4, carried_in: 0, due: 4, prepared: 3, approved: 3, published: 2, shortfall: 2, carried_out: null }],
  totals: { paid: 24, opening_balance: 0, obligation: 24, published: 2, published_in_term: 2, remaining: 22 },
  after_term: null,
  pipeline: { waiting_client: 1, revision: 0, awaiting_site_merge: 0, publish_problem: 0, queued: 1 },
  reasons: [],
  previous: [],
  plans: [],
};

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <Home /> : null;
}
async function show(over: Record<string, unknown> = {}, me: Me = base) {
  const results = emptyHomeResults("28");
  results.planned = { month: { from: "2026-12-04", to: "2027-01-03", due: 4, published: 2, remaining: 2 }, package: true, queue: [{ title: "Монтаж вентиляции", state: "scheduled", after: "2026-12-21" }], queue_total: 1, revising: 0, edits_waiting: 2 };
  results.today = "2026-12-18";
  const api = {
    ...homeStubs(),
    getHomeResults: vi.fn().mockResolvedValue(results),
    getPackage: vi.fn().mockResolvedValue(pkg),
    me: vi.fn().mockResolvedValue(me),
    getBrief: vi.fn().mockResolvedValue({ data: { company: "К", services: "У", regions: "Р" }, updated_at: null }),
    listArticles: vi.fn().mockResolvedValue([{ id: "a1", title: "Статья", status: "in_review" }]),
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
const fact = (id: string) => document.querySelector(`[data-fact="${id}"]`) as HTMLElement | null;

describe("Главная: ваш пакет и ход работы", () => {
  beforeEach(() => window.localStorage.clear());

  it.each([
    { membership_role: "member" as const },
    { membership_role: "member" as const, support: { expires_at: "2026-12-18T20:00:00Z" } },
  ])("не просит участника или поддержку согласовать материалы", async (role) => {
    await show({}, { ...base, ...role });
    await waitFor(() => expect(fact("approve")).toBeTruthy());
    expect(fact("approve")!.textContent).toContain("На согласовании");
    expect(fact("approve")!.textContent).not.toContain("вашего согласия");
    expect(fact("approve")!.querySelector("a")).toBeNull();
    expect(document.querySelector('[data-need="review"]')).toBeNull();
    expect(document.querySelector('[data-need-extra="edits"]')).toBeNull();
  });

  it("за 10 секунд: пакет, вышло, делаем, согласовать, следующая публикация", async () => {
    await show();
    await waitFor(() => expect(fact("plan")).toBeTruthy());
    expect(screen.getByRole("heading", { name: "Ваш пакет и ход работы" })).toBeTruthy();
    expect(fact("plan")!.textContent).toContain("Рост: 4 статьи в месяц");
    expect(fact("plan")!.textContent).not.toMatch(/₽|руб/);
    expect(fact("done")!.textContent).toContain("Вышло 2 из 24");
    const bar = within(fact("done")!).getByRole("progressbar");
    expect(bar.getAttribute("aria-valuenow")).toBe("2");
    expect(bar.getAttribute("aria-valuemax")).toBe("24");
    expect(fact("now")!.textContent).toContain("в очереди на выход: 1");
    await waitFor(() => expect(fact("approve")).toBeTruthy());
    expect(fact("approve")!.textContent).toContain("1 статья на согласовании, 2 правки статей");
    await waitFor(() => expect(fact("next")).toBeTruthy());
    expect(fact("next")!.textContent).toContain("21.12");
    expect(fact("next")!.textContent).toContain("Монтаж вентиляции");
    // Пакет идет после показателей сайта.
    const metrics = screen.getByTestId("v10-metrics");
    expect(Boolean(metrics.compareDocumentPosition(fact("plan")!) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true);
  });

  it("тариф не назначен: так и написано, без нулей и без «сделано»", async () => {
    await show({ getPackage: vi.fn().mockResolvedValue({ ...pkg, package: null, ends_on: null, totals: null, pipeline: null, months: [] }) });
    await waitFor(() => expect(fact("plan")).toBeTruthy());
    expect(fact("plan")!.textContent).toContain("Действующего тарифа нет");
    expect(fact("done")).toBeNull();
    expect(fact("now")).toBeNull();
  });

  it("сбой пакета: «нет данных» с повтором, остальные строки и экран живы", async () => {
    await show({ getPackage: vi.fn().mockRejectedValue(new Error("сбой")) });
    const sec = (await screen.findByRole("heading", { name: "Ваш пакет и ход работы" })).closest("section")!;
    expect(await within(sec).findByText(/Нет данных: не удалось загрузить пакет/)).toBeTruthy();
    expect(within(sec).getByRole("button", { name: "Повторить" })).toBeTruthy();
    expect(fact("plan")).toBeNull();
    // статьи на согласовании и ближайшая публикация известны без пакета
    await waitFor(() => expect(fact("next")).toBeTruthy());
    expect(fact("approve")!.textContent).toContain("1 статья на согласовании");
    expect(screen.getByRole("heading", { name: "Работа и результаты" })).toBeTruthy();
  });

  it("сводка не загрузилась: правки и расписание «нет данных», не «ничего» и не «не запланирована»", async () => {
    await show({ getHomeResults: vi.fn().mockRejectedValue(new Error("сбой")), listArticles: vi.fn().mockResolvedValue([]) });
    await waitFor(() => expect(fact("next")).toBeTruthy());
    expect(fact("next")!.textContent).toContain("Нет данных");
    expect(fact("approve")!.textContent).toContain("Нет данных");
    expect(fact("approve")!.textContent).not.toContain("Ничего");
  });

  it("выпуск приостановлен клиентом в первый месяц (reasons пуст): вместо даты причина", async () => {
    await show({ getPublishing: vi.fn().mockResolvedValue({ site: null, paused: { at: "2026-12-17T10:00:00Z", reason: "ждем", by: "client" }, limits: { site_per_day: 3, channel_per_day: 3 }, channels: [] }) });
    await waitFor(() => expect(fact("next")).toBeTruthy());
    expect(fact("next")!.textContent).toContain("Сейчас не выходит");
    expect(fact("next")!.textContent).toContain("приостановлен с вашей стороны");
    expect(fact("next")!.textContent).not.toContain("21.12");
  });

  it("площадка публикации не готова: вместо даты причина; сайт отключен: тоже", async () => {
    await show({ getPublishConnection: vi.fn().mockResolvedValue(pcStub("action_required", "wordpress", { fix: "no_access" })) });
    await waitFor(() => expect(fact("next")).toBeTruthy());
    expect(fact("next")!.textContent).toContain("Сейчас не выходит");
    expect(fact("next")!.textContent).toContain("некуда выпускать");
  });

  it("публикатор остановлен или раздел сайта ставит клиент: вместо даты причина (приемка PR 947, С1)", async () => {
    await show({ getPublishConnection: vi.fn().mockResolvedValue(pcStub("connected", "wordpress", { publisher: "hold" })) });
    await waitFor(() => expect(fact("next")).toBeTruthy());
    expect(fact("next")!.textContent).toContain("Автопубликация остановлена после восстановления базы");
    expect(fact("next")!.textContent).not.toContain("21.12");
  });

  it("раздел сайта без доступа: статьи ставит клиент, даты нет", async () => {
    await show({ getPublishConnection: vi.fn().mockResolvedValue(pcStub("manual", "wordpress")) });
    await waitFor(() => expect(fact("next")).toBeTruthy());
    expect(fact("next")!.textContent).toContain("ставите вы сами");
  });

  it("сайт отключен владельцем: причина вместо даты", async () => {
    await show({}, { ...base, client: { ...base.client, site_off: { at: "2026-12-17T10:00:00Z" } } });
    await waitFor(() => expect(fact("next")).toBeTruthy());
    expect(fact("next")!.textContent).toContain("Сайт отключен владельцем проекта");
  });

  it("сайт отключен: просить нечего, ни «Нужно от вас», ни запуска, ни хода анализа (№1206, замечание 41)", async () => {
    const getAnalysis = vi.fn().mockResolvedValue({ stages: [{ key: "company", state: "action", reason: "brief_empty", at: null, detail: {} }], candidates: [] });
    const over = { getAnalysis, getPublishConnection: vi.fn().mockResolvedValue(pcStub("action_required", "wordpress", { fix: "no_access" })) };
    const bare = { ...base, connections: [], site: { ...base.site!, metrika_counter_id: null } } as Me;
    await show(over, bare);
    await waitFor(() => expect(document.querySelector(".hm-need")).toBeTruthy());
    await waitFor(() => expect(screen.getByTestId("analysis-steps")).toBeTruthy());
    await waitFor(() => expect(document.querySelector("[data-launch='card']")).toBeTruthy());
    cleanup();
    getAnalysis.mockClear();
    await show(over, { ...bare, client: { ...base.client, site_off: { at: "2026-12-17T10:00:00Z" } } });
    await waitFor(() => expect(screen.getByTestId("home-next")).toBeTruthy());
    expect(document.querySelector(".hm-need, [data-launch='card'], [data-testid='analysis-steps'], [data-testid='home-calm'], [data-testid='home-need-unknown']")).toBeNull();
    expect(getAnalysis).not.toHaveBeenCalled();
    expect(document.body.textContent).not.toMatch(/Подключите|шагов до запуска|Аналитика не подключена|статей осталось|Аналитика: нужно/);
    expect(document.body.textContent).toContain("Сайт ventprom.example.");
  });

  // Запуск здесь показан строкой, а не карточкой: сайт, анкета и WordPress на месте, мешает только Яндекс
  const stops = [
    { state: "not_connected", connections: [], counter: null },
    { state: "action_required", connections: [{ provider: "yandex", status: "action_required", scopes: [], updated_at: null }], counter: "1" },
    { state: "counter_not_selected", connections: base.connections, counter: null },
  ];
  it.each(stops)("сайт отключен, Яндекс $state: весь «Обзор» ничего не просит (№1206, замечание 41)", async ({ state, connections, counter }) => {
    const status = state === "counter_not_selected" ? "no_data" : state;
    const fresh = (source: string) => ({ source, title: "", origin: "Яндекс", status, reason: state, today: null, yesterday: null, week: null, fetched_at: null, metrics: [] });
    const getFreshNumbers = vi.fn().mockResolvedValue({ today: "2026-12-18", generated_at: "2026-12-18T10:00:00Z", refreshing: false, sources: [fresh("goals"), fresh("search")] });
    const over = {
      getFreshNumbers,
      getMetricPeriods: vi.fn((source: string, period: string) => Promise.resolve({ source, title: "", origin: "", period, status, reason: state, metrics: [], current: null, previous: null, changes: null, compare_reason: null, no_control: null })),
      getInsights: vi.fn((period: string) => Promise.resolve({ period, caption: "", status: "ok", changes: [], not_compared: [], context: null, actions: [{ kind: "check", code: "x", text: "проверьте счетчик", link: "/connect", link_text: "Открыть" }], google_hidden: false, nothing_to_do: false })),
      getStrategy: vi.fn().mockResolvedValue({ site: null, strategy: { approved: false, approved_at: null, result: { topics: [{ key: "t" }], month_plan: { status: "ok", topics: ["t"] } } }, versions: [], topic_set: null, vetoes: [], stale: ["brief"], builds_left: 30 }),
    };
    const me = { ...base, connections, site: { ...base.site!, metrika_counter_id: counter } } as Me;
    const asks = /подключ|выберите|не выбран|действи|вашего|Отметьте|проверьте|заново|21\.12|ночного/i;
    await show(over, me);
    await waitFor(() => expect(screen.getByTestId("home-next").textContent).toContain("выйдет 21.12"));
    await waitFor(() => expect(fact("approve")?.textContent).toContain("Ждет вашего согласия"));
    expect(document.querySelector("[data-launch='line']")).toBeTruthy();
    expect(document.querySelector(".home")!.textContent).toMatch(asks);
    cleanup();
    const offFresh = vi.fn(() => getFreshNumbers());
    await show({ ...over, getFreshNumbers: offFresh }, { ...me, client: { ...base.client, site_off: { at: "2026-12-17T10:00:00Z" } } });
    await waitFor(() => expect(screen.getByTestId("home-next").textContent).toContain("Монтаж вентиляции выйдет после включения сайта"));
    await waitFor(() => expect(fact("approve")?.textContent).toContain("1 статья на согласовании, 2 правки статей"));
    await waitFor(() => expect(document.querySelector("[data-tile='site_visits']")?.textContent).toContain("Нет данных"));
    await waitFor(() => expect(document.querySelector("[data-block='plan'] .btn")).toBeTruthy());
    await waitFor(() => expect(document.querySelector("[data-block='plan'] [role='status']")).toBeNull());
    const home = document.querySelector(".home")!;
    expect(home.textContent).not.toMatch(asks);
    expect(home.querySelectorAll("a[href^='/connect'], [data-fact='approve'] a, [data-launch], [data-ready], [data-fresh-source]")).toHaveLength(0);
    expect(offFresh).not.toHaveBeenCalled();
    // экран паузы, а не первый экран работающего сайта
    expect(screen.queryByTestId("v10-home-head")).toBeNull();
    expect(document.body.textContent).toContain("Сайт ventprom.example.");
  });

  it("сайт отключен, работа еще не начиналась: сроков начала, выхода и замеров не обещаем", async () => {
    const results = emptyHomeResults("28");
    results.planned = { ...results.planned, month: { from: "2026-12-04", to: "2027-01-03", due: 4, published: 2, remaining: 2 }, package: true };
    const ai = (systems: unknown[]) => vi.fn().mockResolvedValue({ panel_version: null, next_planned: null, systems, questions: [] });
    const over = { getHomeResults: vi.fn().mockResolvedValue(results), getPackage: vi.fn().mockResolvedValue({ ...pkg, months: [], totals: null, pipeline: null }), getAiResults: ai([]) };
    const promise = /По плану до|начинается|начнется|появятся|Готовим|Делаем сейчас|Первого замера/;
    await show(over);
    await waitFor(() => expect(fact("now")).toBeTruthy());
    for (const id of ["done-empty", "home-next"]) expect(screen.getByTestId(id).textContent).toMatch(promise);
    expect([fact("done")!, fact("now")!].every((x) => promise.test(x.textContent!))).toBe(true);
    await waitFor(() => expect(document.querySelector("[data-ai='none']")?.textContent).toContain("Первого замера еще не было."));
    cleanup();
    await show(over, { ...base, client: { ...base.client, site_off: { at: "2026-12-17T10:00:00Z" } } });
    await waitFor(() => expect(fact("done")?.textContent).toContain("Пакет еще не начался"));
    await waitFor(() => expect(document.querySelector("[data-ai='none']")?.textContent).toContain("Замеров пока нет."));
    await waitFor(() => expect(screen.getByTestId("home-next").textContent).toContain("Вышло по плану месяца: 2 из 4."));
    expect(document.querySelector(".home")!.textContent).not.toMatch(promise);
  });

  it("«Нейросети», замер без вывода: следующий замер обещаем только у работающего сайта", async () => {
    const run = { measured_on: "2026-12-10", conclusion: false };
    const over = { getAiResults: vi.fn().mockResolvedValue({ panel_version: 1, next_planned: null, systems: [{ system: "x", kind: "search", history: [run] }], questions: [] }) };
    const text = () => document.querySelector("[data-ai='no_conclusion']")?.textContent;
    await show(over);
    await waitFor(() => expect(text()).toContain("после следующего замера"));
    cleanup();
    await show(over, { ...base, client: { ...base.client, site_off: { at: "2026-12-17T10:00:00Z" } } });
    await waitFor(() => expect(text()).toContain("слишком мало."));
    expect(text()).not.toContain("следующего замера");
  });

  it("сайт отключен, сводка не ответила: «нужно ли что-то от вас» не гадаем", async () => {
    await show({ getInsights: vi.fn().mockRejectedValue(new Error("сбой")) }, { ...base, client: { ...base.client, site_off: { at: "2026-12-17T10:00:00Z" } } });
    await waitFor(() => expect(fact("next")).toBeTruthy());
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId("home-need-unknown")).toBeNull();
  });

  it("адреса нет, а отметка отключения осталась: «Обзор» по-прежнему зовет подключить сайт", async () => {
    await show({}, { ...base, site: null, client: { ...base.client, site_off: { at: "2026-12-17T10:00:00Z" } } });
    expect(await screen.findByRole("link", { name: "Подключить сайт" })).toBeTruthy();
    expect(document.querySelector("[data-launch]")).toBeTruthy();
    expect(document.body.textContent).toContain("Осталось шагов до запуска");
  });

  it("сайт отключен: план без причины «почему не собран», числа «на паузе», слияние на сайте клиента не наше", async () => {
    const results = emptyHomeResults("28");
    results.planned = { ...results.planned, queue: [{ title: "Ждет клиента", state: "awaiting_merge", after: null }], queue_total: 1 };
    const over = {
      getHomeResults: vi.fn().mockResolvedValue(results),
      getStrategy: vi.fn().mockResolvedValue({ site: null, strategy: { approved: false, approved_at: null, result: { topics: [], month_plan: { status: "no_data", reason: "заполните анкету", topics: [] } } }, versions: [], topic_set: null, vetoes: [], stale: [], builds_left: 30 }),
    };
    await show(over, { ...base, client: { ...base.client, site_off: { at: "2026-12-17T10:00:00Z" } } });
    await waitFor(() => expect(document.querySelector("[data-block='plan']")?.textContent).toContain("План еще не собран."));
    expect(document.querySelector("[data-block='plan']")!.textContent).not.toContain("аполните анкету");
    await waitFor(() => expect(fact("result")?.textContent).toContain("Сбор чисел на паузе."));
    expect(screen.getByTestId("home-next").textContent).toContain("Ждет клиента ждет слияния в репозитории сайта");
  });

  it("пауза не прочиталась: дата с оговоркой, что пауза не проверена", async () => {
    await show({ getPublishing: vi.fn().mockRejectedValue(new Error("сбой")) });
    await waitFor(() => expect(fact("next")).toBeTruthy());
    expect(fact("next")!.textContent).toContain("21.12");
    expect(fact("next")!.textContent).toContain("Не удалось проверить: пауза выпуска");
  });

  it("режим поддержки: пауза не запрашивается, строка об этом говорит", async () => {
    const api = await show({}, { ...base, support: { expires_at: "2026-12-18T20:00:00Z" } });
    await waitFor(() => expect(fact("next")).toBeTruthy());
    expect(api.getPublishing).not.toHaveBeenCalled();
    expect(fact("next")!.textContent).toContain("Не удалось проверить: пауза выпуска");
  });

  it("без сайта: правок нет по определению, «ничего» не ждет, блока результатов нет", async () => {
    await show({ listArticles: vi.fn().mockResolvedValue([]) }, { ...base, site: null });
    await waitFor(() => expect(fact("approve")).toBeTruthy());
    expect(fact("approve")!.textContent).toContain("Ничего");
    expect(fact("next")).toBeNull();
  });

  it("мини-блок «Нейросети»: замеры только без поиска не называются «не запущены» (приемка PR 947, Н5)", async () => {
    const run = { planned_for: "2026-12-14", measured_on: "2026-12-14", status: "done", panel_version: 1, conclusion: true, mention_share: 0.4, link_share: null, note: null, general_total: 3, general_answered: 3, branded: { total: 0, answered: 0, linked: 0 }, series_break: false };
    await show({ getAiResults: vi.fn().mockResolvedValue({ panel_version: 1, next_planned: null, systems: [{ system: "chatgpt", kind: "model", model: "m", model_version: null, region_applied: null, history: [run] }], questions: [] }) });
    const block = (await screen.findByRole("heading", { name: "Нейросети" })).closest("section")!;
    await waitFor(() => expect(block.querySelector('[data-ai="no_search"]')).toBeTruthy());
    expect(block.textContent).not.toContain("не запущены");
  });
});

describe("Главная: чего обычно ждать (Issue #2203)", () => {
  beforeEach(() => window.localStorage.clear());

  it("строка сервера стоит на обзоре; без нее блока нет", async () => {
    const text = "Статьи выходят 10 дней, статей на сайте: 2. Обычно в первый месяц поиск только находит статьи, людей из поиска может еще не быть.";
    await show({ getHomeResults: vi.fn(async () => ({ ...emptyHomeResults("28"), outlook: text })) });
    expect((await screen.findByTestId("home-outlook")).textContent).toBe(text);
    cleanup();
    await show();
    expect(screen.queryByTestId("home-outlook")).toBeNull();
  });
});
