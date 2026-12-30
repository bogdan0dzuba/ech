import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { normalizeAiAnswers, normalizeAiBots, normalizeAiResults, normalizeArticlesAi, normalizeTrafficAi } from "../api/client";
import { ApiProvider } from "../api/context";
import { createMockApi } from "../api/mock";
import type { AiBots, AiResults, AiRunRow, Api, ArticlesAi, TrafficAi } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import AiVisibility from "./AiVisibility";
import { articlesAiNote, articlesAiText, botsTotals, flagText, headlines, hitsText, missing, modelText, notNamed, noteText, otherQuestions, pct, regionText, safeHref, systemTitle, trafficReasonText } from "./aiVisibilityModel";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}

function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}

function setup(scenario = "connected", wrap?: (api: Api) => Api, team = false) {
  const base = createMockApi(memoryStorage(), `?mock=${scenario}&mock_login=1`);
  const wrapped = wrap ? wrap(base) : base;
  // «Роботы на ваших статьях» видит только команда (roles.ts, isTeam)
  const api: Api = team ? { ...wrapped, me: async () => ({ ...(await wrapped.me())!, platform_role: "admin" }) } : wrapped;
  const { unmount } = render(
    <ApiProvider api={api}>
      <SessionProvider>
        <Ready>
          <MemoryRouter>
            <AiVisibility />
          </MemoryRouter>
        </Ready>
      </SessionProvider>
    </ApiProvider>,
  );
  return { ...api, unmount };
}

const open = setup;

/** Строка таблицы замеров по названию системы. */
const probe = async (name: string) => (await screen.findByText(name, { selector: "td b" })).closest("tr") as HTMLElement;
const withResults = (data: AiResults) => (api: Api): Api => ({ ...api, getAiResults: () => Promise.resolve(data) });

describe("Нейросети: экран", () => {
  it("замеры по системам: доля, ссылка, дата и модель; малая выборка без доли", async () => {
    setup();
    const alice = await probe("Алиса AI");
    expect(within(alice).getByText("43%")).toBeTruthy();
    expect(within(alice).getByText("14%")).toBeTruthy();
    expect(within(alice).getByText("Замер 16.12.2026.")).toBeTruthy();
    // модель и регион только в подробностях
    const more = screen.getByText("Подробнее о замерах: Алиса AI").closest("details") as HTMLElement;
    expect(within(more).getByText("Модель demo-model, регион Москва.")).toBeTruthy();
    expect(within(more).getByText("01.12.2026")).toBeTruthy();
    const pmore = screen.getByText("Подробнее о замерах: Perplexity").closest("details") as HTMLElement;
    expect(within(pmore).queryByRole("table")).toBeNull();
    const pp = await probe("Perplexity");
    expect(within(pp).getAllByText("нет данных")).toHaveLength(2);
    expect(within(pp).getByText(/Мало ответов для вывода: 9 из 15\./)).toBeTruthy();
    expect(screen.getByText(/Следующий замер: около 01\.01\.2027/)).toBeTruthy();
  });

  it("итог над таблицей: сколько ответов называют, как было, что делать; система без вывода не названа", async () => {
    setup();
    await probe("Алиса AI");
    const head = document.querySelector('[data-role="ai-headline"]') as HTMLElement;
    expect(within(head).getAllByRole("listitem").map((x) => x.textContent)).toEqual(["Алиса AI называет вас в 6 из 14 ответов, было в 5 из 14."]);
    const next = head.querySelector('[data-role="ai-next"]') as HTMLElement;
    expect(next.textContent).toMatch(/^Вопросы о нише, где вас не назвали: 8 из 14\./);
    expect(within(next).getByRole("link", { name: "плане статей" }).getAttribute("href")).toBe("/strategy");
  });

  it("вопросы: сначала те, где вас не назвали, все по кнопке", async () => {
    setup();
    const list = (await screen.findByText("Вопросы о вашей нише")).closest("details") as HTMLElement;
    const shown = () => list.querySelectorAll("[data-question]").length;
    const gaps = Number((within(list).getByText(/Где вас не назвали: \d+/).textContent as string).match(/\d+/)![0]);
    expect(gaps).toBeGreaterThan(0);
    expect(shown()).toBe(gaps);
    expect(gaps).toBeLessThan(15);
    await userEvent.click(within(list).getByRole("button", { name: "Все 15" }));
    expect(shown()).toBe(15);
    expect(within(list).queryByRole("button", { name: "Все 15" })).toBeNull();
  });

  it("вопрос раскрывается и показывает ответ целиком и источники ссылками", async () => {
    setup();
    await userEvent.click(await screen.findByRole("button", { name: "Все 15" }));
    const q = await screen.findByText(/Какие компании в Москве делают монтаж/);
    expect(within(q.closest("summary") as HTMLElement).getByText("Алиса AI: упоминает, ссылка на сайт")).toBeTruthy();
    await userEvent.click(q);
    const answer = await screen.findByText(/Демо-ответ системы alice/);
    expect(answer).toBeTruthy();
    const link = screen.getAllByRole("link", { name: "https://ventprom.example/uslugi" })[0];
    expect(link.getAttribute("rel")).toContain("noopener");
    expect(link.getAttribute("target")).toBe("_blank");
  });

  it("генеративный поиск: Google без подключения строкой без чисел, заготовки про Алису нет", async () => {
    setup();
    await screen.findByRole("heading", { name: "Ответы ИИ в поиске" });
    await screen.findByText("Google, генеративный поиск");
    const google = document.querySelector('[data-source="google_genai"]') as HTMLElement;
    expect(google.textContent).toContain("Google не подключен, это по желанию");
    expect(within(google).getByRole("link", { name: "Подключить" }).getAttribute("href")).toBe("/connect?step=google");
    expect(within(google).queryByText(/\d/)).toBeNull();
    expect(document.body.textContent).not.toMatch(/Алиса AI в поиске Яндекса/);
  });

  it("источника Google в ответе нет: пустого раздела «Ответы ИИ в поиске» нет, остальное на месте", async () => {
    setup("connected", (api) => ({ ...api, getSiteHealth: async () => {
      const h = await api.getSiteHealth();
      return { ...h, sources: h.sources.filter((s) => s.key !== "google_genai") };
    } }));
    await screen.findByRole("heading", { name: "Что отвечают нейросети" });
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Ответы ИИ в поиске" })).toBeNull());
  });

  it("Google подключен: карточка с числами; скрыт в поддержке или ресурс не выбран: карточка с причиной, а не «подключить»", async () => {
    const health = (over: object) => (api: Api): Api => ({ ...api, getSiteHealth: async () => {
      const h = await api.getSiteHealth();
      return { ...h, sources: h.sources.map((s) => (s.key === "google_genai" ? { ...s, ...over } : s)) };
    } });
    const item = { key: "impressions", label: "Показы в генеративном поиске", value: 180, unit: "шт." };
    for (const [over, text] of [[{ status: "ok", reason: null, items: [item] }, /180/], [{ status: "no_data", reason: "support_hidden", items: [] }, /видит только тот, кто ведет сайт/], [{ status: "no_data", reason: "gsc_not_selected", items: [] }, /Search Console/]] as const) {
      const { unmount } = setup("connected", health(over));
      const card = await screen.findByRole("article", { name: "Показы и клики в генеративном поиске Google" });
      expect(card.textContent).toMatch(text);
      // скрытые числа это не «данных нет»
      const hidden = over.reason === "support_hidden";
      expect(within(card).queryByText("Скрыто") !== null).toBe(hidden);
      if (hidden) expect(card.textContent).not.toMatch(/Нет данных|Данных пока нет/);
      expect(document.querySelector('.ai-lines [data-source="google_genai"]')).toBeNull();
      unmount();
    }
  });

  describe("статьи в ответах ИИ Google (Issue #2036)", () => {
    const row = (n: number, over: object = {}) => ({ publication_id: `p${n}`, title: `Статья ${n}`, url: `https://e.ru/${n}`, published_on: "2026-11-01", impressions: 2000 - n, clicks: n, ...over });
    const ok = (n: number, articles = n): ArticlesAi => ({ status: "ok", reason: null, from: "2026-11-15", to: "2026-12-12", fetched_at: "2026-12-15T03:00:00Z", stale: false, articles, shown: n, items: Array.from({ length: n }, (_, i) => row(i + 1)), last_error: null });
    const none = (over: Partial<ArticlesAi>): ArticlesAi => ({ ...ok(0), status: "no_data", from: null, to: null, fetched_at: null, stale: null, articles: null, shown: null, ...over });
    const google = (get: Api["getArticlesAi"], over: object = { status: "ok", reason: null }) => (api: Api): Api => ({ ...api, getArticlesAi: get, getSiteHealth: async () => {
      const h = await api.getSiteHealth();
      return { ...h, sources: h.sources.map((s) => (s.key === "google_genai" ? { ...s, ...over } : s)) };
    } });
    const block = async () => (await screen.findByRole("heading", { name: "Статьи в ответах ИИ Google" })).closest("[data-block]") as HTMLElement;

    it("сколько показано из скольких, первые десять сразу, остальные раскрываются, опасный адрес не ссылка", async () => {
      const d = ok(12, 21);
      d.items[1] = row(2, { url: "javascript:alert(1)", title: null });
      setup("connected", google(async () => d));
      const b = await block();
      expect(b.textContent).toContain("За 28 дней (15.11.2026 - 12.12.2026) Google показал в ответах ИИ 12 из 21 статьи.");
      const [first, rest] = within(b).getAllByRole("table", { hidden: true });
      expect(within(first).getAllByRole("row", { hidden: true })).toHaveLength(11);
      expect(within(rest).getAllByRole("row", { hidden: true })).toHaveLength(3);
      expect(within(b).getByText("Остальные статьи: 2").closest("details")!.open).toBe(false);
      const link = within(b).getByRole("link", { name: "Статья 1" });
      expect(link.getAttribute("href")).toBe("https://e.ru/1");
      expect(link.closest("tr")!.textContent!.replace(/\s/g, " ")).toBe("Статья 11 9991");
      expect(within(b).getByText("javascript:alert(1)").tagName).toBe("TD");
    });

    it("десять статей: раскрывать нечего", async () => {
      setup("connected", google(async () => ok(10)));
      expect(within(await block()).queryByText(/Остальные статьи/)).toBeNull();
    });

    it("ноль показов это ответ, таблицы нет; сбой загрузки можно повторить", async () => {
      const get = vi.fn().mockRejectedValueOnce(new Error("x")).mockResolvedValue({ ...ok(0), articles: 3 });
      setup("connected", google(get));
      await screen.findByText("Не удалось загрузить статьи");
      await userEvent.click(screen.getByRole("button", { name: /Повторить|Попробовать/ }));
      const b = await block();
      expect(b.textContent).toContain("пока не показывал ваши статьи в ответах ИИ. Мы проверили 3 статьи");
      expect(within(b).queryByRole("table")).toBeNull();
    });

    it("Google не подключен или закрыт: запроса или второго объяснения нет", async () => {
      const get = vi.fn(async () => none({ reason: "gsc_not_selected" }));
      const { unmount } = setup("connected", google(get, { status: "no_data", reason: "google_not_connected", items: [] }));
      await screen.findByText("Google, генеративный поиск");
      expect(get).not.toHaveBeenCalled();
      unmount();
      setup("connected", google(get, { status: "no_data", reason: "gsc_not_selected", items: [] }));
      await waitFor(() => expect(get).toHaveBeenCalled());
      await screen.findByRole("article", { name: "Показы и клики в генеративном поиске Google" });
      expect(screen.queryByRole("heading", { name: "Статьи в ответах ИИ Google" })).toBeNull();
    });

    it("у Google нет строк по всему сайту: одна согласованная фраза, без «это не ноль» рядом", async () => {
      setup("connected", google(async () => ({ ...ok(0), articles: 3 }), { status: "no_data", reason: "google_no_rows", items: [] }));
      const b = await block();
      expect(screen.getByText("Показов в ответах ИИ Google пока не видно. Проверяем раз в сутки.")).toBeTruthy();
      expect(b.textContent).toContain("Google пока не показывал ваши статьи");
      expect(document.body.textContent).not.toMatch(/Это не ноль/);
      expect(screen.queryByRole("link", { name: "Подключить" })).toBeNull();
    });

    it("режим поддержки статей не спрашивает", async () => {
      const get = vi.fn(async () => ok(1));
      setup("connected", (api) => ({ ...google(get)(api), me: async () => ({ ...(await api.me())!, support: { client_id: "c", name: "Клиент" } as never }) }));
      await screen.findByRole("article", { name: "Показы и клики в генеративном поиске Google" });
      expect(get).not.toHaveBeenCalled();
    });

    it("фразы к причинам и оговорки", () => {
      expect(articlesAiText(ok(1))).toContain("1 из 1 статьи.");
      expect(articlesAiText({ ...ok(0), articles: 1, from: null })).toContain("За 28 дней Google пока не показывал ваши статьи в ответах ИИ. Мы проверили 1 статью,");
      expect(articlesAiText(none({ status: "error", reason: "error", last_error: "unavailable" }))).toMatch(/не отдал числа/);
      for (const last_error of ["forbidden", "scope_missing", "token_rejected"]) expect(articlesAiText(none({ status: "error", reason: "error", last_error }))).toBeNull();
      expect(articlesAiText(none({ reason: "not_collected_yet" }))).toMatch(/после следующего сбора/);
      expect(articlesAiText(none({ reason: "other_site" }))).toMatch(/не на том сайте/);
      for (const reason of ["no_articles", "not_connected", "forbidden", null]) expect(articlesAiText(none({ reason }))).toBeNull();
      expect(articlesAiNote(ok(1))).toBeNull();
      expect(articlesAiNote({ ...ok(1), stale: true })).toBe("Числа могли устареть, обновим их сами.");
      expect(articlesAiNote({ ...ok(1), stale: true, last_error: "unavailable" })).toMatch(/Последнее обновление не удалось/);
      expect(articlesAiNote(none({ status: "error", last_error: "unavailable" }))).toBeNull();
    });

    it("разбор ответа: непонятные числа это «нет данных», а не «Google не показывал»", () => {
      const good = ok(2, 3);
      expect(normalizeArticlesAi(good)).toEqual(good);
      const empty = none({ from: good.from, to: good.to, fetched_at: good.fetched_at, stale: false });
      expect(normalizeArticlesAi({ ...good, items: [row(1)] })).toEqual(empty); // строк меньше, чем заявлено
      expect(normalizeArticlesAi({ ...good, items: [row(1), row(2, { clicks: -1 })] })).toEqual(empty);
      expect(normalizeArticlesAi({ ...good, articles: 1 })).toEqual(empty);
      expect(normalizeArticlesAi({ ...good, shown: 0, items: [], articles: 0 })).toEqual(empty);
      expect(normalizeArticlesAi({ ...good, articles: null })).toEqual(empty);
      expect(normalizeArticlesAi({ status: "weird" }).status).toBe("no_data");
      expect(normalizeArticlesAi({ status: "error", reason: "error", last_error: "x" })).toMatchObject({ status: "error", last_error: "x", items: [] });
    });
  });

  it("вопросы не составлены: одна фраза, без нулей", async () => {
    setup("fresh");
    expect(await screen.findByText(/Замер пока не запущен\./)).toBeTruthy();
    expect(screen.queryByText(/Составляем вопросы/)).toBeNull();
    expect(screen.queryByText("0%")).toBeNull();
  });

  it("замеров еще не было: даты не обещаем, список вопросов без значков", async () => {
    setup("empty");
    expect(await screen.findByText("Вопросы готовы, первого замера еще не было.")).toBeTruthy();
    expect(screen.getByText("Вопросы о вашей нише")).toBeTruthy();
    expect(screen.queryByText(/упоминает/)).toBeNull();
  });

  it("смена списка вопросов отмечается в прошлых замерах", async () => {
    const row = { status: "done" as const, conclusion: true, note: null, general_total: 15, general_answered: 15, branded: { total: 0, answered: 0, linked: 0 } };
    setup("connected", withResults({
      panel_version: 2,
      next_planned: null,
      questions: [],
      systems: [{ system: "neuro_x", kind: "model", model: null, model_version: null, region_applied: null, history: [
        { ...row, planned_for: "2026-12-16", measured_on: "2026-12-16", panel_version: 2, mention_share: 0.6, link_share: 0.1, series_break: true },
        { ...row, planned_for: "2026-12-01", measured_on: "2026-12-01", panel_version: 1, mention_share: 0.2, link_share: 0, series_break: false },
      ] }],
    }));
    const card = await probe("neuro_x без поиска");
    expect(within(screen.getByText("Подробнее о замерах: neuro_x без поиска").closest("details") as HTMLElement).getByText("(другие вопросы)")).toBeTruthy();
    expect(within(card).queryByText(/модель/)).toBeNull();
    expect(within(card).getByText("не спрашивали")).toBeTruthy(); // вопросов о компании не было: это не «нет данных»
    expect(within(card).queryByText(/Замер по прежнему списку вопросов\./)).toBeNull();
    expect(screen.queryByText(/Следующий замер/)).toBeNull();
  });

  it("последний замер по прежней версии вопросов помечен", async () => {
    setup("connected", withResults({
      panel_version: 2,
      next_planned: null,
      questions: [],
      systems: [{ system: "alice", kind: "search", model: "m-1", model_version: null, region_applied: "ru-RU", history: [
        { planned_for: "2026-12-01", measured_on: "2026-12-01", status: "done", conclusion: true, note: null, general_total: 15, general_answered: 15, branded: { total: 0, answered: 0, linked: 0 }, panel_version: 1, mention_share: 0.2, link_share: 0, series_break: false },
      ] }],
    }));
    const card = await probe("Алиса AI");
    expect(within(card).getByText(/Замер по прежнему списку вопросов\./)).toBeTruthy();
    expect(within(card).queryByText(/ru-RU/)).toBeNull();
  });

  it("дата замера по фактическому окончанию, а не по плану", async () => {
    setup("connected", withResults({
      panel_version: 1,
      next_planned: null,
      questions: [],
      systems: [{ system: "alice", kind: "search", model: null, model_version: null, region_applied: null, history: [
        { planned_for: "2026-12-07", measured_on: "2026-12-28", status: "done", conclusion: true, note: null, general_total: 15, general_answered: 15, branded: { total: 0, answered: 0, linked: 0 }, panel_version: 1, mention_share: 0.2, link_share: 0, series_break: false },
      ] }],
    }));
    const card = await probe("Алиса AI");
    expect(within(card).getByText(/Замер 28\.12\.2026/)).toBeTruthy();
    expect(within(card).queryByText(/07\.12\.2026/)).toBeNull();
  });

  it("итог без пробелов и без выводов: действия нет или итог неясен", async () => {
    const row = { status: "done" as const, conclusion: true, note: null, general_total: 15, general_answered: 15, branded: { total: 0, answered: 0, linked: 0 }, planned_for: "2026-12-16", measured_on: "2026-12-16", panel_version: 1, mention_share: 1, link_share: 0, series_break: false };
    const data = (history: AiRunRow[], mentioned: boolean | null): AiResults => ({ panel_version: 1, next_planned: null, systems: [{ system: "alice", kind: "search", model: null, model_version: null, region_applied: null, history }],
      questions: [{ key: "g01", kind: "general", text: "Вопрос о нише", answers: [{ system: "alice", kind: "search", status: "ok", mentioned, linked: mentioned }] }] });
    const all = setup("connected", withResults(data([row], true)));
    expect(await screen.findByText(/Делать ничего не нужно\./)).toBeTruthy();
    expect(screen.queryByText(/Подробнее о замерах/)).toBeNull(); // ни модели, ни прошлых замеров: раскрывать нечего
    all.unmount();
    setup("connected", withResults(data([{ ...row, conclusion: false, mention_share: null, link_share: null, note: "small_sample", general_answered: 5 }], null)));
    expect(await screen.findByText("Пока неясно, называют ли вас нейросети: полного замера еще не было.")).toBeTruthy();
    expect(screen.queryByText(/Делать ничего не нужно/)).toBeNull();
  });

  it("режим поддержки: замеры не запрашиваются", async () => {
    const getAiResults = vi.fn();
    setup("connected", (api) => ({
      ...api,
      getAiResults,
      me: async () => {
        const me = await api.me();
        return me ? { ...me, support: { expires_at: new Date(Date.now() + 600000).toISOString() } } : me;
      },
    }));
    expect(await screen.findAllByText("В режиме поддержки не показываются.")).toHaveLength(3);
    expect(getAiResults).not.toHaveBeenCalled();
  });
});

describe("Нейросети: правила текста и разбора ответа", () => {
  const run = (over: Partial<AiRunRow>): AiRunRow => ({ planned_for: "2026-12-16", measured_on: "2026-12-16", status: "done", panel_version: 1, conclusion: true, mention_share: 0.4, link_share: 0, note: null, general_total: 15, general_answered: 15, branded: { total: 0, answered: 0, linked: 0 }, series_break: false, ...over });
  const sys = (...history: AiRunRow[]) => ({ system: "alice", kind: "search" as const, model: null, model_version: null, region_applied: null, history });

  it("итог: только замеры с выводом, сравнение внутри одного списка вопросов", () => {
    const empty = run({ conclusion: false, mention_share: null, general_answered: 3, note: "small_sample" });
    expect(headlines([sys(empty)], 1)).toEqual([]);
    // последний замер без вывода: итог по прошлому, с его датой
    expect(headlines([sys(empty, run({ measured_on: "2026-12-01", mention_share: 0.2 }))], 1)).toMatchObject([{ named: 3, total: 15, was: null, olderDate: "2026-12-01" }]);
    // прошлый замер по другим вопросам не сравнивается, более ранний по тем же сравнивается
    expect(headlines([sys(run({}), run({ panel_version: 2, mention_share: 1 }))], 1)[0]).toMatchObject({ named: 6, was: null, olderDate: null });
    expect(headlines([sys(run({}), run({ conclusion: false, mention_share: null }), run({ mention_share: 0.07, general_answered: 14 }))], 1)[0].was).toEqual({ named: 1, total: 14 });
    expect(headlines([sys(run({ panel_version: 2 }))], 1)[0]).toMatchObject({ oldQuestions: true });
    expect(headlines([sys(run({ mention_share: 0 }))], 1)[0]).toMatchObject({ named: 0, total: 15 });
    // округленная доля дает точное число ответов при любой выборке панели
    for (let total = 1; total <= 30; total++) for (let named = 0; named <= total; named++) {
      expect(headlines([sys(run({ mention_share: Math.round((100 * named) / total) / 100, general_answered: total }))], 1)[0].named).toBe(named);
    }
  });

  it("вопрос без упоминания: не назвала хотя бы одна система; малая выборка, старые вопросы и нет данных не в счет", () => {
    const a = (mentioned: boolean | null, linked: boolean | null = false) => ({ system: "x", kind: "search" as const, status: "ok" as const, mentioned, linked });
    expect(notNamed({ answers: [a(false), a(null, null)] })).toBe(true);
    expect(notNamed({ answers: [a(false), a(true)] })).toBe(true);
    expect(notNamed({ answers: [a(false, true)] })).toBe(true); // ссылка в источниках это не название
    expect(notNamed({ answers: [a(true)] })).toBe(false);
    expect(notNamed({ answers: [a(null, null)] })).toBe(false);
    const q = (kind: "general" | "branded", ...answers: ReturnType<typeof a>[]) => ({ key: "k", kind, text: "t", answers });
    const x = (...history: AiRunRow[]) => ({ ...sys(...history), system: "x" });
    const on = (questions: ReturnType<typeof q>[], ...systems: ReturnType<typeof x>[]) => missing({ questions, systems, panel_version: 1 });
    expect(on([q("general", a(false)), q("general", a(true)), q("general"), q("general", a(null)), q("branded", a(false))], x(run({})))).toEqual({ missed: 1, asked: 2, systems: 1, allNamed: false });
    expect(on([q("general", a(true)), q("branded", a(false))], x(run({})))).toMatchObject({ missed: 0, allNamed: true });
    const few = run({ conclusion: false, mention_share: null, general_answered: 1, note: "small_sample" });
    for (const bad of [x(few, run({ mention_share: 0.2 })), x(run({ panel_version: 2 }))]) {
      expect(on([q("general", a(true))], bad)).toMatchObject({ missed: 0, asked: 0, allNamed: false });
      expect(on([q("general", a(false))], bad)).toMatchObject({ missed: 0, asked: 0, allNamed: false });
    }
    // у одной системы вывод «называют везде», у другой ответов мало: «ничего не нужно» только если и там все хорошо
    const y = (mentioned: boolean) => ({ ...a(mentioned), system: "alice" });
    expect(on([q("general", a(true), y(false))], x(run({})), sys(few))).toMatchObject({ missed: 0, asked: 1, allNamed: false });
    expect(on([q("general", a(true), y(true))], x(run({})), sys(few, run({ mention_share: 0.2 })))).toMatchObject({ missed: 0, allNamed: false });
    expect(on([q("general", a(true), y(false))], x(run({})), sys(run({})))).toMatchObject({ missed: 1, asked: 1, systems: 2 });
  });

  it("доля null это «нет данных», а не 0%", () => {
    expect(pct(null)).toBe("нет данных");
    expect(pct(0)).toBe("0%");
    expect(pct(0.425)).toBe("43%");
  });

  it("нет ответа не равно «не упоминает»", () => {
    expect(flagText({ status: "no_answer", mentioned: null, linked: null }).label).toBe("нет ответа");
    expect(flagText({ status: "partial", mentioned: null, linked: null }).label).toBe("ответ оборван");
    expect(flagText({ status: "limit", mentioned: null, linked: null }).label).toBe("нет ответа");
    expect(flagText({ status: "ok", mentioned: false, linked: false }).label).toBe("не упоминает");
    expect(flagText({ status: "ok", mentioned: true, linked: false })).toEqual({ label: "упоминает", tone: "ok" });
    expect(flagText({ status: "ok", mentioned: false, linked: true })).toEqual({ label: "ссылка на сайт", tone: "ok" });
  });

  it("причина без вывода", () => {
    const base = { conclusion: false, general_answered: 9, general_total: 15 };
    expect(noteText({ ...base, note: "limit" })).toBe("Замер прерван, данных для вывода нет.");
    expect(noteText({ ...base, note: "small_sample" })).toMatch(/9 из 15/);
    expect(noteText({ ...base, note: "not_done" })).toBe("Замер не завершен.");
    expect(noteText({ ...base, conclusion: true, note: null })).toBeNull();
  });

  it("подпись системы без технических слов, незнакомое имя как есть, знания модели отдельно", () => {
    expect(systemTitle({ system: "alice", kind: "search" })).toBe("Алиса AI");
    expect(systemTitle({ system: "deepseek", kind: "model" })).toBe("DeepSeek без поиска");
    expect(systemTitle({ system: "x1", kind: "search" })).toBe("x1");
    for (const name of ["alice", "chatgpt", "perplexity", "gemini", "deepseek"]) expect(systemTitle({ system: name, kind: "search" })).not.toMatch(/API/);
  });

  it("регион только словами, модель с версией", () => {
    expect(regionText("ru-RU")).toBe("");
    expect(regionText("213")).toBe("");
    expect(regionText("Москва")).toBe("Москва");
    expect(regionText(null)).toBe("");
    expect(modelText("m-1", "2026-12")).toBe("модель m-1, версия 2026-12");
    expect(modelText("m-1", null)).toBe("модель m-1");
    expect(modelText(null, "x")).toBe("");
  });

  it("каждый прошлый замер по другой версии вопросов помечен, не только стык", () => {
    expect(otherQuestions([{ panel_version: 2 }, { panel_version: 2 }, { panel_version: 1 }, { panel_version: 1 }])).toEqual([false, false, true, true]);
    expect(otherQuestions([])).toEqual([]);
  });

  it("ссылкой только http и https", () => {
    expect(safeHref("javascript:alert(1)")).toBeNull();
    expect(safeHref("data:text/html,x")).toBeNull();
    expect(safeHref("не адрес")).toBeNull();
    expect(safeHref("https://shop.ru/a")).toBe("https://shop.ru/a");
  });

  it("разбор ответа сервера: неизвестное и выход за пределы = нет данных", () => {
    const r = normalizeAiResults({
      panel_version: 1,
      next_planned: null,
      systems: [
        { system: "alice", kind: "search", history: [{ planned_for: "2026-12-01", status: "done", conclusion: true, mention_share: 1.7, link_share: 0.1, note: null }] },
        { system: "", kind: "search", history: [{ planned_for: "2026-12-01" }] },
        { system: "empty", kind: "search", history: [] },
      ],
      questions: [{ key: "g01", kind: "general", text: "Вопрос", answers: [{ system: "alice", kind: "search", status: "weird", mentioned: true, linked: true }] }],
    });
    expect(r.systems).toHaveLength(1);
    expect(r.systems[0].history[0]).toMatchObject({ conclusion: false, mention_share: null, link_share: null, note: "not_done" });
    expect(r.questions[0].answers[0]).toEqual({ system: "alice", kind: "search", status: "no_answer", mentioned: null, linked: null });
    const a = normalizeAiAnswers({ key: "g01", text: "Вопрос", answers: [{ system: "alice", status: "no_answer", text: "x", sources: ["https://a.ru"] }] });
    expect(a.answers[0]).toMatchObject({ text: null, sources: [], purged: false });
    expect(() => normalizeAiResults(null)).toThrow();
  });
});

const section = async (name: string) => {
  const h = await screen.findByRole("heading", { name });
  return h.closest("section") as HTMLElement;
};
const asSupport = (api: Api): Api => ({
  ...api,
  me: async () => {
    const me = await api.me();
    return me ? { ...me, support: { expires_at: new Date(Date.now() + 600000).toISOString() } } : me;
  },
});
const withBots = (data: Partial<AiBots>) => (api: Api): Api => ({ ...api, getAiBots: async () => ({ ...(await api.getAiBots()), ...data }) });
const withTraffic = (data: Partial<TrafficAi>) => (api: Api): Api => ({ ...api, getTrafficAi: async () => ({ ...(await api.getTrafficAi()), ...data }) });

describe("Нейросети: люди из нейросетей", () => {
  it("переходы, прежний период, заявки и системы; без вывода о причине", async () => {
    setup();
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText("Переходов из нейросетей")).toBeTruthy();
    expect(within(people).getByText("37")).toBeTruthy();
    expect(within(people).getByText("было 22 за 22.10.2026 - 18.11.2026")).toBeTruthy();
    expect(within(people).getByText("Заявок после таких переходов")).toBeTruthy();
    const chat = within(people).getByText("ChatGPT").closest("tr") as HTMLElement;
    expect(within(chat).getByText("25")).toBeTruthy();
    await userEvent.click(within(people).getByRole("button", { name: "Как считаем" }));
    expect(within(people).getByRole("tooltip").textContent).toMatch(/Сравнение двух периодов не доказывает, что изменение вызвала наша работа/);
    expect(within(people).queryByText(/рост|вырос|выросл/i)).toBeNull();
  });

  it("Яндекс не подключен: нет чисел и нулей, есть ссылка на подключения", async () => {
    setup("fresh");
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText("Яндекс не подключен")).toBeTruthy();
    expect(within(people).getByRole("link", { name: "Открыть «Подключения»" })).toBeTruthy();
    expect(within(people).queryByText("Переходов из нейросетей")).toBeNull();
    expect(within(people).queryByText("0")).toBeNull();
  });

  it("счетчик не выбран и сбой: причина простыми словами, чисел нет", async () => {
    setup("empty");
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText(/Не выбран счетчик Метрики/)).toBeTruthy();
    expect(within(people).queryByText("Переходов из нейросетей")).toBeNull();
  });

  it("нужно действие: числа не показываются, причина и ссылка", async () => {
    setup("expired");
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText("Нужно действие")).toBeTruthy();
    expect(within(people).getByText(/Доступ к Яндексу отозван или истек/)).toBeTruthy();
    expect(within(people).getByRole("link", { name: "Открыть «Подключения»" })).toBeTruthy();
  });

  it("переходов не было: измеренный результат без обещаний, без таблицы", async () => {
    setup("connected", withTraffic({ total: { key: "ai", label: "Нейросети", visits: 0, leads: 0, previous: { visits: 0, leads: 0 } }, systems: [] }));
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText(/переходов из нейросетей по ссылке не было/)).toBeTruthy();
    expect(within(people).getByText(/ответ может называть вас без ссылки/)).toBeTruthy();
    expect(within(people).queryByRole("table")).toBeNull();
  });

  it("падение до нуля: прежний период виден, не прячется", async () => {
    setup("connected", withTraffic({ total: { key: "ai", label: "Нейросети", visits: 0, leads: 0, previous: { visits: 22, leads: 1 } }, systems: [] }));
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText(/переходов из нейросетей по ссылке не было/)).toBeTruthy();
    expect(within(people).getByText("В прежний период (22.10.2026 - 18.11.2026) переходов было 22.")).toBeTruthy();
  });

  it("ноль и в прежнем периоде: прежний период не выдумывается", async () => {
    setup("connected", withTraffic({ total: { key: "ai", label: "Нейросети", visits: 0, leads: 0, previous: { visits: 0, leads: 0 } }, systems: [] }));
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText(/по ссылке не было/)).toBeTruthy();
    expect(within(people).queryByText(/В прежний период/)).toBeNull();
  });

  it("заявки: ok без числа заявок это нет данных, не 0", async () => {
    setup("connected", withTraffic({ leads: "ok", total: { key: "ai", label: "Нейросети", visits: 5, leads: null, previous: null }, previous_period: null, systems: [{ key: "chatgpt", label: "ChatGPT", visits: 5, leads: null, previous: null }] }));
    const people = await section("Люди из нейросетей");
    const dt = await within(people).findByText("Заявок после таких переходов");
    expect(within(dt.parentElement as HTMLElement).getByText("нет данных")).toBeTruthy();
    expect(within(people).queryByRole("columnheader", { name: "Заявок" })).toBeNull();
  });

  it("система без прежнего окна: нет данных, не 0", async () => {
    setup("connected", withTraffic({ systems: [{ key: "chatgpt", label: "ChatGPT", visits: 25, leads: 2, previous: null }] }));
    const people = await section("Люди из нейросетей");
    const row = (await within(people).findByText("ChatGPT")).closest("tr") as HTMLElement;
    expect(within(row).getByText("нет данных")).toBeTruthy();
  });

  it("счетчик без визитов в окне: просят проверить счетчик, не «ноль»", async () => {
    setup("connected", withTraffic({ reason: "no_visits_in_window", total: { key: "ai", label: "Нейросети", visits: 0, leads: 0, previous: null }, systems: [] }));
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText(/не насчитала ни одного визита/)).toBeTruthy();
    expect(within(people).queryByText(/по ссылке не было/)).toBeNull();
  });

  it("приглашенному клиенту про цели заявок без ссылки на «Настройки»: этой строки у него нет", async () => {
    const data = withTraffic({ leads: "not_chosen", leads_text: "Цели заявок не выбраны", total: { key: "ai", label: "Нейросети", visits: 37, leads: null, previous: null }, previous_period: null, systems: [{ key: "chatgpt", label: "ChatGPT", visits: 37, leads: null, previous: null }] });
    setup("connected", (api) => ({ ...data(api), me: async () => ({ ...(await api.me())!, platform_role: "client", membership_role: "member", decides: true }) }));
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText(/^Цели заявок не выбраны\./)).toBeTruthy();
    expect(within(people).queryByRole("link", { name: "«Настройках»" })).toBeNull();
  });

  it("цели заявок не выбраны: заявок нет данных, столбца нет", async () => {
    setup("connected", withTraffic({ leads: "not_chosen", leads_text: "Цели заявок не выбраны", total: { key: "ai", label: "Нейросети", visits: 37, leads: null, previous: null }, previous_period: null, systems: [{ key: "chatgpt", label: "ChatGPT", visits: 37, leads: null, previous: null }] }));
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText(/^Цели заявок не выбраны\./)).toBeTruthy();
    // следующий шаг: где отметить цели-заявки (Лида, 18.12)
    expect(within(people).getByRole("link", { name: "«Настройках»" }).getAttribute("href")).toBe("/settings#lead-goals");
    expect(within(people).getByText("нет данных")).toBeTruthy();
    expect(within(people).queryByRole("columnheader", { name: "Заявок" })).toBeNull();
    expect(within(people).queryByRole("columnheader", { name: "Было" })).toBeNull();
  });

  it("устаревшие данные помечены, числа остаются с датой", async () => {
    setup("connected", withTraffic({ status: "stale" }));
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText("Данные устарели")).toBeTruthy();
    expect(within(people).getByText("37")).toBeTruthy();
    expect(within(people).getByText(/Данные получены 16\.12\.2026/)).toBeTruthy();
  });

  it("ошибка запроса: свое сообщение, остальные блоки на месте", async () => {
    setup("connected", (api) => ({ ...api, getTrafficAi: () => Promise.reject(new Error("boom")) }), true);
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText("Не удалось загрузить")).toBeTruthy();
    const robots = await section("Роботы на ваших статьях");
    expect(await within(robots).findByText("Кто заходил")).toBeTruthy();
  });

  it("падение до нуля: строка системы с прежним периодом остается", async () => {
    setup("connected", withTraffic({ total: { key: "ai", label: "Нейросети", visits: 0, leads: 0, previous: { visits: 22, leads: 1 } }, systems: [{ key: "chatgpt", label: "ChatGPT", visits: 0, leads: 0, previous: { visits: 22, leads: 1 } }] }));
    const people = await section("Люди из нейросетей");
    const row = (await within(people).findByText("ChatGPT")).closest("tr") as HTMLElement;
    expect(within(row).getByText("22")).toBeTruthy();
  });

  it("нет прежнего периода: подписи про сравнение нет", async () => {
    setup("connected", withTraffic({ previous_period: null, total: { key: "ai", label: "Нейросети", visits: 5, leads: 0, previous: null }, systems: [] }));
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText("Переходов из нейросетей")).toBeTruthy();
    expect(within(people).queryByText(/^было /)).toBeNull();
  });

  it("ошибка запроса переходов: повтор загружает снова", async () => {
    let n = 0;
    setup("connected", (api) => ({ ...api, getTrafficAi: () => (++n === 1 ? Promise.reject(new Error("boom")) : api.getTrafficAi()) }));
    const people = await section("Люди из нейросетей");
    await userEvent.click(await within(people).findByRole("button", { name: "Повторить" }));
    expect(await within(people).findByText("Переходов из нейросетей")).toBeTruthy();
  });

  it("данные первого визита позже начала периода подписаны", async () => {
    setup("connected", withTraffic({ data_from: "2026-12-01", previous_period: null, total: { key: "ai", label: "Нейросети", visits: 5, leads: 0, previous: null } }));
    const people = await section("Люди из нейросетей");
    expect(await within(people).findByText(/Визиты в счетчике есть с 01\.12\.2026/)).toBeTruthy();
  });
});

describe("Нейросети: роботы на статьях", () => {
  const setup = (scenario?: string, wrap?: (api: Api) => Api) => open(scenario, wrap, true);

  it("клиенту блока нет, и журнал роботов не запрашивается", async () => {
    const getAiBots = vi.fn();
    open("connected", (api) => ({ ...api, getAiBots }));
    await screen.findByRole("heading", { name: "Люди из нейросетей" });
    expect(screen.queryByText("Роботы на ваших статьях")).toBeNull();
    expect(getAiBots).not.toHaveBeenCalled();
  });

  it("заходы по группам, поисковые отдельно, подделки не входят, подпись про цитирование", async () => {
    setup();
    const robots = await section("Роботы на ваших статьях");
    expect(await within(robots).findByText("Кто заходил")).toBeTruthy();
    expect(robots.querySelector('[data-role="robots-total"]')?.textContent).toBe("Роботы нейросетей: 62 захода, поисковые системы: 120 заходов. Числа показывают минимум. Визит робота не цитирование и не рекомендация.");
    await userEvent.click(within(robots).getByRole("button", { name: "Как считаем" }));
    expect(within(robots).getByRole("tooltip").textContent).toMatch(/только там/);
    const training = within(robots).getByText("Собирают тексты для обучения нейросетей").closest("tr") as HTMLElement;
    expect(within(training).getByText("41")).toBeTruthy();
    expect(within(training).getByText("30")).toBeTruthy();
    expect(within(robots).getByText("Поисковые системы")).toBeTruthy();
    expect(within(robots).getByText(/Еще 2 захода выдавали себя за робота/)).toBeTruthy();
    expect(within(robots).getByText(/Блог ventprom\.b\.echo-ai\.tech\. Период: 17\.11\.2026 - 16\.12\.2026/)).toBeTruthy();
    await userEvent.click(within(robots).getByText("Кто заходил и что читал"));
    expect(within(robots).getByText("GPTBot (OpenAI): 41 заход")).toBeTruthy();
    expect(within(robots).getByText("/montazh-ventilyacii-ofisa/: 14 заходов")).toBeTruthy();
  });

  it("блога на нашем поддомене нет: нет данных, а не ноль", async () => {
    setup("fresh");
    const robots = await section("Роботы на ваших статьях");
    expect(await within(robots).findByText(/Нет данных\. Заходы роботов мы считаем только у блога на нашем поддомене/)).toBeTruthy();
    expect(within(robots).queryByRole("table")).toBeNull();
    expect(within(robots).queryByText("0")).toBeNull();
  });

  it("блог не запущен и подсчет не запускался: отдельные тексты без чисел", async () => {
    setup("expired");
    expect(await within(await section("Роботы на ваших статьях")).findByText(/Блог на нашем поддомене еще не запущен/)).toBeTruthy();
  });

  it("подсчет не запускался", async () => {
    setup("failing");
    expect(await within(await section("Роботы на ваших статьях")).findByText(/Подсчет заходов еще не запускался/)).toBeTruthy();
  });

  it("заходов еще нет: одна фраза, без таблицы и нулей", async () => {
    setup("connected", withBots({ classes: [
      { class: "search", label: "Поисковые системы", hits: 0, confirmed: 0 },
      { class: "ai_training", label: "Собирают тексты для обучения нейросетей", hits: 0, confirmed: 0 },
    ], families: [], fake_hits: 0, top_paths: [] }));
    const robots = await section("Роботы на ваших статьях");
    expect(await within(robots).findByText("За период заходов роботов пока нет.")).toBeTruthy();
    expect(within(robots).queryByRole("table")).toBeNull();
    expect(within(robots).queryByText("0")).toBeNull();
  });

  it("были только поисковые роботы: про нейросети отдельная фраза", async () => {
    setup("connected", withBots({ classes: [
      { class: "search", label: "Поисковые системы", hits: 7, confirmed: 5 },
      { class: "ai_training", label: "Собирают тексты для обучения нейросетей", hits: 0, confirmed: 0 },
    ], families: [], fake_hits: 0, top_paths: [] }));
    const robots = await section("Роботы на ваших статьях");
    expect(await within(robots).findByText("За период заходов роботов нейросетей пока нет.")).toBeTruthy();
    expect(within(robots).getByText("Поисковые системы")).toBeTruthy();
    expect(robots.querySelector('[data-role="robots-total"]')?.textContent).toBe("Поисковые системы: 7 заходов. Числа показывают минимум. Визит робота не цитирование и не рекомендация.");
    expect(within(robots).queryByText("Собирают тексты для обучения нейросетей")).toBeNull();
  });

  it("робот только с подделками: строки «0 заходов» нет, подделки отдельной фразой", async () => {
    setup("connected", withBots({ classes: [
      { class: "search", label: "Поисковые системы", hits: 0, confirmed: 0 },
      { class: "ai_training", label: "Собирают тексты для обучения нейросетей", hits: 0, confirmed: 0 },
    ], families: [{ family: "GPTBot", publisher: "OpenAI", class: "ai_training", hits: 0 }], fake_hits: 4, top_paths: [] }));
    const robots = await section("Роботы на ваших статьях");
    expect(await within(robots).findByText("За период заходов роботов пока нет.")).toBeTruthy();
    expect(within(robots).getByText(/Еще 4 захода выдавали себя за робота/)).toBeTruthy();
    expect(within(robots).queryByText("По роботам")).toBeNull();
    expect(within(robots).queryByText(/GPTBot/)).toBeNull();
  });

  it("состояние службы не пришло (fresh неизвестно): предупреждения нет", async () => {
    setup("connected", withBots({ fresh: null }));
    const robots = await section("Роботы на ваших статьях");
    expect(await within(robots).findByText("Кто заходил")).toBeTruthy();
    expect(within(robots).queryByText(/Подсчет давно не обновлялся/)).toBeNull();
  });

  it("подпись «проверено» называет и список адресов, и запись DNS", async () => {
    setup();
    const robots = await section("Роботы на ваших статьях");
    expect(await within(robots).findByText(/по опубликованному им списку адресов или по записи DNS/)).toBeTruthy();
  });

  it("подсчет стоит дольше окна, заходов 0: не утверждать «заходов нет», дата последней записи", async () => {
    const zeros = [
      { class: "ai_training", label: "Собирают тексты для обучения нейросетей", hits: 0, confirmed: 0 },
      { class: "search", label: "Поисковые системы", hits: 0, confirmed: 0 },
    ];
    setup("connected", withBots({ fresh: false, flushed_at: "2026-11-06T10:00:00+00:00", classes: zeros, families: [], fake_hits: 0, top_paths: [] }));
    const robots = await section("Роботы на ваших статьях");
    await within(robots).findByText(/Подсчет давно не обновлялся \(последняя запись 06\.11\.2026\)/);
    expect(within(robots).getByText(/Нет данных: пока подсчет стоял, заходы не записывались/)).toBeTruthy();
    expect(within(robots).queryByText("За период заходов роботов пока нет.")).toBeNull();
    expect(within(robots).queryByText("За период заходов роботов нейросетей пока нет.")).toBeNull();
    expect(within(robots).queryByRole("table")).toBeNull();
  });

  it("подсчет стоит, но заходы были: числа с оговоркой и датой, без фразы «заходов нет»", async () => {
    setup("connected", withBots({ fresh: false, flushed_at: "2026-12-01T10:00:00+00:00" }));
    const robots = await section("Роботы на ваших статьях");
    await within(robots).findByText(/Подсчет давно не обновлялся/);
    expect(robots.textContent).toMatch(/01\.12\.2026/);
    expect(within(robots).getByText(/Заходы после последней записи не учтены/)).toBeTruthy();
    expect(within(robots).getByText("Собирают тексты для обучения нейросетей")).toBeTruthy();
  });

  it("подсчет стоит, даты последней записи нет: без даты, без «заходов нет»", async () => {
    setup("connected", withBots({ fresh: false, flushed_at: null, classes: [{ class: "ai_training", label: "Собирают тексты для обучения нейросетей", hits: 0, confirmed: 0 }], families: [], fake_hits: 0, top_paths: [] }));
    const robots = await section("Роботы на ваших статьях");
    expect(await within(robots).findByText(/Подсчет давно не обновлялся\.$/)).toBeTruthy();
    expect(within(robots).queryByText(/За период заходов/)).toBeNull();
  });

  it("подделок нет: фразы о подделках нет", async () => {
    setup("connected", withBots({ fake_hits: 0 }));
    const robots = await section("Роботы на ваших статьях");
    expect(await within(robots).findByText("Кто заходил")).toBeTruthy();
    expect(within(robots).queryByText(/выдавали себя за робота/)).toBeNull();
  });

  it("подсчет давно не обновлялся: предупреждение", async () => {
    setup("connected", withBots({ fresh: false }));
    expect(await within(await section("Роботы на ваших статьях")).findByText(/Подсчет давно не обновлялся/)).toBeTruthy();
  });

  it("ошибка запроса: свое сообщение, остальные блоки на месте", async () => {
    setup("connected", (api) => ({ ...api, getAiBots: () => Promise.reject(new Error("boom")) }));
    const robots = await section("Роботы на ваших статьях");
    expect(await within(robots).findByText("Не удалось загрузить")).toBeTruthy();
    expect(await within(await section("Люди из нейросетей")).findByText("Переходов из нейросетей")).toBeTruthy();
  });

  it("режим поддержки: ни роботы, ни переходы не запрашиваются (маршрутов нет в списке разрешенных)", async () => {
    const getAiBots = vi.fn();
    const getTrafficAi = vi.fn();
    setup("connected", (api) => asSupport({ ...api, getAiBots, getTrafficAi }));
    const robots = await section("Роботы на ваших статьях");
    expect(within(robots).getByText("В режиме поддержки не показываются.")).toBeTruthy();
    expect(within(await section("Люди из нейросетей")).getByText("В режиме поддержки не показываются.")).toBeTruthy();
    expect(getAiBots).not.toHaveBeenCalled();
    expect(getTrafficAi).not.toHaveBeenCalled();
  });
});

describe("Нейросети: разбор ответов роботов и переходов", () => {
  const okBots = {
    state: "ok",
    days: 30,
    since: "2026-11-17",
    until: "2026-12-16",
    host: "x.b.echo-ai.tech",
    collector: { flushed_at: "2026-12-16T20:00:00+00:00", fresh: true },
    classes: [{ class: "ai_training", label: "Собирают тексты для обучения нейросетей", hits: 4, confirmed: 9 }],
    families: [{ family: "GPTBot", publisher: "OpenAI", class: "ai_training", hits: 4 }, { family: "Bad", hits: "x" }, { family: "", hits: 1 }],
    fake_hits: 1,
    top_paths: [{ path: "/a/", hits: 2 }, { path: "/b/", hits: -1 }],
  };

  it("числа без выдумок: неверное число = нет данных, подтвержденных не больше заходов", () => {
    const b = normalizeAiBots(okBots);
    expect(b.state).toBe("ok");
    expect(b.classes[0]).toMatchObject({ hits: 4, confirmed: 4 });
    expect(b.families.map((f) => f.family)).toEqual(["GPTBot"]);
    expect(b.top_paths).toEqual([{ path: "/a/", hits: 2 }]);
    expect(normalizeAiBots({ ...okBots, classes: [{ class: "ai_training", hits: 1.5 }] }).state).toBe("unknown");
    expect(normalizeAiBots({ ...okBots, classes: [{ class: "ai_training", hits: -1 }] }).state).toBe("unknown");
    expect(normalizeAiBots({ ...okBots, classes: [] }).state).toBe("unknown");
    expect(normalizeAiBots({ ...okBots, state: "weird" }).state).toBe("unknown");
    expect(normalizeAiBots({ state: "no_blog", classes: [{ class: "x", hits: 5 }] })).toMatchObject({ state: "no_blog", classes: [], fake_hits: 0 });
    expect(() => normalizeAiBots(null)).toThrow();
  });

  const okTraffic = {
    status: "ok",
    reason: null,
    days: 28,
    period: { from: "2026-11-19", to: "2026-12-16" },
    previous_period: { from: "2026-10-22", to: "2026-11-18" },
    leads: "ok",
    rows: [{ key: "direct", label: "Прямые", visits: 99, leads: 1 }, { key: "ai", label: "Нейросети", visits: 6, leads: 2, previous: { visits: 3, leads: 0 } }],
    ai: [{ key: "chatgpt", label: "ChatGPT", visits: 6, leads: 2, previous: { visits: 3, leads: 0 } }, { key: "claude", label: "Claude", visits: 0, leads: 0, previous: { visits: 0, leads: 0 } }, { key: "grok", label: "Grok", visits: 1.5 }],
    notes: ["Заметка"],
  };

  it("берется группа нейросетей, системы без переходов и с неверным числом отброшены", () => {
    const t = normalizeTrafficAi(okTraffic);
    expect(t.total).toMatchObject({ key: "ai", visits: 6, leads: 2, previous: { visits: 3, leads: 0 } });
    expect(t.systems.map((r) => r.key)).toEqual(["chatgpt"]);
    expect(t.notes).toEqual(["Заметка"]);
  });

  it("нет строки нейросетей или неверное число: чисел нет, не ноль; неизвестный статус = нет данных", () => {
    expect(normalizeTrafficAi({ ...okTraffic, rows: [] }).total).toBeNull();
    expect(normalizeTrafficAi({ ...okTraffic, rows: [{ key: "ai", visits: "6" }] }).total).toBeNull();
    expect(normalizeTrafficAi({ ...okTraffic, rows: [{ key: "ai", visits: -2 }] }).total).toBeNull();
    const weird = normalizeTrafficAi({ ...okTraffic, status: "fancy" });
    expect(weird).toMatchObject({ status: "no_data", total: null, systems: [], period: null });
    const none = normalizeTrafficAi({ ...okTraffic, status: "no_data", reason: "no_visits_yet" });
    expect(none).toMatchObject({ total: null, systems: [], reason: "no_visits_yet" });
    expect(normalizeTrafficAi({ ...okTraffic, status: "not_connected" }).total).toBeNull();
    expect(() => normalizeTrafficAi("x")).toThrow();
  });

  it("прежнее окно только при числах прежнего периода", () => {
    const t = normalizeTrafficAi({ ...okTraffic, rows: [{ key: "ai", label: "Нейросети", visits: 6, leads: 2, previous: null }] });
    expect(t.total?.previous).toBeNull();
    expect(t.previous_period).toBeNull();
  });

  it("тексты: заходы склоняются, причины перехода простыми словами", () => {
    expect([1, 2, 5, 11, 21, 22].map(hitsText)).toEqual(["1 заход", "2 захода", "5 заходов", "11 заходов", "21 заход", "22 захода"]);
    expect(botsTotals({ classes: [{ class: "search", label: "", hits: 3, confirmed: 0 }, { class: "ai_user", label: "", hits: 2, confirmed: 0 }, { class: "ai_training", label: "", hits: 1, confirmed: 0 }] })).toEqual({ ai: 3, search: 3 });
    expect(trafficReasonText({ status: "no_data", reason: "no_visits_yet" })).toMatch(/Это не ноль/);
    expect(trafficReasonText({ status: "no_data", reason: "incomplete_window" })).toMatch(/неполная сумма/);
    expect(trafficReasonText({ status: "ok", reason: null })).toBeNull();
  });
  const serverLine = (key: string, label: string, v: number, l: number | null, pv: number | null, pl: number | null) => ({
    key, label, visits: v, leads: l, previous: pv === null ? null : { visits: pv, leads: pl }, change: null,
  });
  // форма ответа как traffic_sources.report: rows по группам, ai[] без префикса, total
  const serverTraffic = (status: string, reason: string | null, aiV: number, prevAi: number | null) => ({
    status, reason, days: 28, period: { from: "2026-11-19", to: "2026-12-16" },
    previous_period: prevAi === null ? null : { from: "2026-10-22", to: "2026-11-18" },
    previous_reason: prevAi === null ? "no_previous_window" : null, data_from: null, fetched_at: "2026-12-10T06:00:00+00:00",
    leads: "ok", leads_text: null,
    rows: [serverLine("search_yandex", "Поиск Яндекса", 100, 5, 90, 4), serverLine("ai", "Нейросети", aiV, 0, prevAi, 0)],
    ai: [serverLine("chatgpt", "ChatGPT", aiV, 0, prevAi, 0), serverLine("perplexity", "Perplexity", 0, 0, 0, 0)],
    total: serverLine("total", "Все источники", 100 + aiV, 5, 90, 4), notes: ["a"], domains_version: "x",
  });

  for (const st of ["stale", "error", "action_required"]) {
    it(`ответ сервера при статусе ${st}: числа сохраняются, экран показывает их с плашкой`, () => {
      const t = normalizeTrafficAi(serverTraffic(st, st === "action_required" ? "refresh_rejected" : null, 7, 3));
      expect(t.status).toBe(st);
      expect(t.total?.visits).toBe(7);
      expect(t.systems.map((s) => s.key)).toEqual(["chatgpt"]);
    });
  }

  it("ответ сервера при падении до нуля: прежний период сохранен", () => {
    const t = normalizeTrafficAi(serverTraffic("ok", null, 0, 22));
    expect(t.total).toMatchObject({ visits: 0, previous: { visits: 22 } });
    expect(t.previous_period).not.toBeNull();
  });

  it("заявки вне списка значений = неизвестно, а не ok", () => {
    expect(normalizeTrafficAi({ ...serverTraffic("ok", null, 7, 3), leads: "maybe" }).leads).toBeNull();
  });

  it("робот только с подделками: у семейства 0 заходов, подделки отдельным числом", () => {
    const b = normalizeAiBots({ ...okBots, classes: [{ class: "ai_training", label: "t", hits: 0, confirmed: 0 }], families: [{ family: "GPTBot", publisher: "OpenAI", class: "ai_training", hits: 0 }], fake_hits: 4, top_paths: [] });
    expect(b.families[0].hits).toBe(0);
    expect(b.fake_hits).toBe(4);
  });

  it("служба без поля fresh и без fake_hits: неизвестно и 0, не «устарело»", () => {
    const b = normalizeAiBots({ ...okBots, collector: {}, fake_hits: undefined });
    expect(b.fresh).toBeNull();
    expect(b.fake_hits).toBe(0);
  });

});
