import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { retryText, REASON_TEXT, stageLink, stageView, stageText } from "../analysis";
import { normalizeAnalysis } from "../api/client";
import { ApiProvider } from "../api/context";
import { ANALYSIS_KEYS, type AnalysisStage, type Api, type Me, type Site, type SiteSetup } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import AnalysisSteps from "./AnalysisSteps";

const stage = (over: Partial<AnalysisStage>): AnalysisStage => ({ key: "site", state: "done", reason: null, at: null, detail: {}, ...over });

// причины из app/echo_api/client_analysis.py (REASONS): у каждой есть текст для клиента
const SERVER_REASONS = [
  "no_site", "service_held", "site_pending", "plan_queued", "plan_running", "plan_failed", "plan_interrupted", "crawl_partial", "index_reading", "index_none",
  "brief_empty", "brief_partial", "brief_review", "brief_pii", "deletion_pending", "company_draft_pending",
  "company_draft_ready", "company_draft_gaps", "company_draft_unread",
  "wm_queries_off", "wm_not_connected", "wm_waiting", "wm_empty", "wm_error", "wm_not_loaded", "wm_not_indexed", "wordstat_manual",
  "sources_none", "sources_partial", "sources_no_numbers", "sources_waiting", "competitors_none", "competitors_candidates", "ai_probe_off",
  "topic_set_missing", "strategy_not_built", "strategy_stale",
];

describe("тексты этапов анализа", () => {
  it("у каждой причины сервера есть текст, кроме служебной wordstat_manual", () => {
    expect(SERVER_REASONS.filter((r) => r !== "wordstat_manual" && !REASON_TEXT[r])).toEqual([]);
  });

  it("готовый этап коротко, остальное причиной, незнакомый код общими словами", () => {
    expect(stageText(stage({ key: "pages", detail: { pages: 24 } }))).toBe("Нашли страниц: 24.");
    expect(stageText(stage({ key: "tech", detail: { items: 0 } }))).toBe("Замечаний не найдено.");
    expect(stageText(stage({ key: "demand", state: "off", reason: "wm_queries_off" }))).toBe(REASON_TEXT.wm_queries_off);
    expect(stageText(stage({ state: "failed", reason: "plan_failed", detail: { text: "сайт не отвечает" } }))).toBe("Сайт проверить не удалось: сайт не отвечает");
    expect(stageText(stage({ state: "waiting", reason: "new_code" }))).toBe("Подробности уточнит команда Echo AI.");
  });

  it("неудачная проверка сайта говорит, когда сервер повторит ее сам", () => {
    const now = Date.parse("2026-12-24T09:00:00Z");
    expect(retryText("2026-12-24T12:05:00Z", now)).toBe("Повторим проверку сами 24.12 в 15:05 МСК.");
    expect(retryText("2026-12-24T08:59:00Z", now)).toBe("Повторим проверку сами в ближайшие минуты.");
    for (const none of [null, undefined, "", "не дата", 5]) expect(retryText(none, now)).toBeNull();
    const failed = (text: string) => stageText(stage({ state: "failed", reason: "plan_failed", detail: { text, retry_at: "2020-01-01T00:00:00Z" } }));
    expect(failed("Сайт не ответил вовремя")).toBe("Сайт проверить не удалось: Сайт не ответил вовремя. Повторим проверку сами в ближайшие минуты.");
    expect(failed("Сайт недоступен.")).toContain("недоступен. Повторим");
  });

  it("ссылка только у шага клиента", () => {
    expect(stageLink(stage({ state: "action", reason: "no_site" }))?.to).toBe("/connect?step=site");
    expect(stageLink(stage({ key: "company", state: "action", reason: "brief_empty" }))?.to).toBe("/brief");
    for (const reason of ["company_draft_ready", "company_draft_gaps"]) {
      expect(stageLink(stage({ key: "company", state: "action", reason }))).toEqual({ to: "/brief", label: "Проверить" });
    }
    expect(stageLink(stage({ key: "company", state: "action", reason: "company_draft_unread" }))?.to).toBe("/brief");
    expect(stageLink(stage({ key: "directions", state: "action", reason: "strategy_not_built" }))?.to).toBe("/strategy");
    expect(stageLink(stage({ key: "directions", state: "waiting", reason: "topic_set_missing" }))).toBeNull();
  });
});

describe("normalizeAnalysis", () => {
  it("порядок ключей, незнакомое отбрасывается, незнакомое состояние не становится «готово»", () => {
    const n = normalizeAnalysis({
      stages: [
        { key: "tech", state: "done", reason: null, at: null, detail: { items: 2 } },
        { key: "site", state: "magic", reason: "x" },
        { key: "zzz", state: "done" },
        { key: "site", state: "done" },
      ],
      candidates: [{ host: "a.ru", answers: 2 }, { host: "" }, "x"],
    });
    expect(n.stages.map((s) => [s.key, s.state])).toEqual([["site", "failed"], ["tech", "done"]]);
    expect(n.candidates).toEqual([{ host: "a.ru", answers: 2 }]);
    expect(() => normalizeAnalysis(null)).toThrow();  // испорченный ответ: ошибка, а не пустой «готовый» список
  });
});

describe("блок «Что Echo AI уже изучил»", () => {
  it("показывает все этапы с состоянием и кандидатов как непроверенных", async () => {
    const api: Partial<Api> = {
      getAnalysis: async () => ({
        stages: ANALYSIS_KEYS.map((key) =>
          key === "company" ? stage({ key, state: "action", reason: "brief_empty" }) : stage({ key, state: "waiting", reason: "site_pending" }),
        ),
        candidates: [{ host: "rival.ru", answers: 3 }],
      }),
    };
    render(
      <ApiProvider api={api as Api}>
        <MemoryRouter>
          <AnalysisSteps />
        </MemoryRouter>
      </ApiProvider>,
    );
    await waitFor(() => expect(screen.getByText("Информация о компании.")).toBeTruthy());
    expect(document.querySelectorAll("[data-stage]").length).toBe(ANALYSIS_KEYS.length);
    expect(screen.getByText("Анкета").getAttribute("href")).toBe("/brief");
    expect(screen.getByText(/rival\.ru/).textContent).toContain("не проверенные конкуренты");
  });

  it("сбой загрузки: нет данных, а не пустой список", async () => {
    const api: Partial<Api> = { getAnalysis: async () => Promise.reject(new Error("x")) };
    render(
      <ApiProvider api={api as Api}>
        <MemoryRouter>
          <AnalysisSteps />
        </MemoryRouter>
      </ApiProvider>,
    );
    await waitFor(() => expect(screen.getByText(/Нет данных: не удалось загрузить ход анализа/)).toBeTruthy());
  });
});

describe("этапы во время «Настройки сайта» (№1206, замечание 40)", () => {
  const URL = "https://example.ru";
  const meOf = (site: Partial<Site>): Me => ({
    user: { id: "u", display_name: "Д", yandex_login: "d", email: null, yandex_linked: true }, client: { id: "c", name: "К", slug: "k" },
    platform_role: "admin", membership_role: "owner", admin_sections: ["clients"],
    connections: [{ provider: "yandex", status: "connected", scopes: ["metrika:read", "metrika:write", "webmaster:verify"], delegated: true }],
    site: { url: URL, engine: "other", metrika_counter_id: null, webmaster_host_id: null, ...site },
  }) as unknown as Me;
  const setupOf = (needs: string[] = [], over: Partial<SiteSetup> = {}) => ({
    site: URL, host: "example.ru", status: "active", busy: false, held: false, yandex: true, channel: null,
    consent: { at: null, version: "1", actions: ["counter_create", "webmaster_add"], source: "owner" }, offer: { version: "1", actions: [] },
    steps: { counter: false, webmaster: false, code: false, data: false }, needs: needs.map((code) => ({ code, reason: null, counters: [], url: null, connected: false, link: true })),
    values: {}, checked_at: null, next_at: null, deadline_at: null, journal: [], ...over,
  }) as unknown as SiteSetup;
  const waitsCode: Partial<Site> = { metrika_counter_id: "11", webmaster_host_id: "https:example.ru:443", webmaster_rights: "needs_confirm" };
  const demand = stage({ key: "demand", state: "action", reason: "wm_not_connected" });
  const sources = (reason: string, metrika: string, state: AnalysisStage["state"] = "action") => stage({ key: "sources", state, reason, detail: { metrika, webmaster: "problem" } });

  function show(me: Me, setup: Promise<SiteSetup | null>, stages: AnalysisStage[]) {
    const api = { me: vi.fn().mockResolvedValue(me), getSiteSetup: vi.fn(() => setup), getAnalysis: vi.fn().mockResolvedValue({ stages, candidates: [] }) };
    const Ready = () => (useSession().state.status === "ready" ? <AnalysisSteps /> : null);
    render(<MemoryRouter><ApiProvider api={api as unknown as Api}><SessionProvider><Ready /></SessionProvider></ApiProvider></MemoryRouter>);
    return api;
  }
  const row = (key: string) => document.querySelector(`[data-stage="${key}"]`);
  const href = (key: string) => row(key)?.querySelector("a")?.getAttribute("href") ?? null;

  it("Метрика подключена, Вебмастер ждет код: обе строки говорят шаг настройки, «подключите» нет", async () => {
    show(meOf(waitsCode), Promise.resolve(setupOf(["install_code"])), [demand, sources("sources_partial", "no_visits", "partial")]);
    await waitFor(() => expect(row("demand")?.textContent).toContain("Ждем код на сайте."));
    expect(row("demand")?.textContent).toContain("Нужно ваше действие");
    expect(row("sources")?.textContent).toContain("Ждем код на сайте.");
    expect(row("sources")?.textContent).toContain("Частично");
    expect([href("demand"), href("sources")]).toEqual(["/connect#site-setup", "/connect#site-setup"]);
    expect(document.body.textContent).not.toMatch(/Подключите|можно добавить/);
  });

  it("счетчик и сайт заводит настройка: строки ждут, а не просят действия", async () => {
    show(meOf({}), Promise.resolve(setupOf()), [demand, sources("sources_none", "todo")]);
    await waitFor(() => expect(row("sources")?.textContent).toContain("Счетчик найдем или создадим сами."));
    expect(row("demand")?.textContent).toContain("Сайт добавим в Вебмастер сами.");
    for (const key of ["demand", "sources"]) expect([row(key)?.getAttribute("data-state"), row(key)?.textContent?.includes("Нужно ваше действие")]).toEqual(["waiting", false]);
    cleanup();
    show(meOf({}), Promise.resolve(setupOf()), [sources("sources_partial", "todo", "partial")]);
    await waitFor(() => expect(row("sources")?.textContent).toContain("Счетчик найдем или создадим сами."));
    expect(row("sources")?.getAttribute("data-state")).toBe("partial"); // Google подключен: «Частично» остается
  });

  it("Google не предлагается и не подключен: этап называет только Яндекс (#783)", async () => {
    for (const [google_available, title] of [[false, "Данные Яндекса."], [true, "Данные Яндекса и Google."]] as const) {
      show({ ...meOf({}), google_available } as Me, Promise.resolve(setupOf()), [sources("sources_none", "todo")]);
      await waitFor(() => expect(row("sources")?.textContent).toContain(title));
      cleanup();
    }
  });

  it("счетчик выбирает человек: строка источников прежняя, шаг Вебмастера ее не заслоняет", async () => {
    show(meOf({}), Promise.resolve(setupOf(["choose_counter"])), [demand, sources("sources_none", "todo")]);
    await waitFor(() => expect(row("demand")?.textContent).toContain("Сайт добавим в Вебмастер сами."));
    expect(row("sources")?.textContent).toContain(REASON_TEXT.sources_none);
    expect([row("sources")?.getAttribute("data-state"), href("sources")]).toEqual(["action", "/connect"]);
  });

  it("подключены оба, чисел не хватает: пока настройка подтверждает Вебмастер, говорим ее шаг, иначе свои слова", async () => {
    show(meOf(waitsCode), Promise.resolve(setupOf(["install_code"])), [sources("sources_no_numbers", "ok", "partial")]);
    await waitFor(() => expect(row("sources")?.textContent).toContain("Ждем код на сайте."));
    cleanup();
    show(meOf(waitsCode), Promise.resolve(null), [sources("sources_no_numbers", "ok", "partial")]);
    await waitFor(() => expect(row("sources")?.textContent).toContain(REASON_TEXT.sources_no_numbers));
  });

  it("доступ к Метрике потерян: шаг Вебмастера его не заслоняет, действие остается", async () => {
    for (const lost of ["problem", "reauth"]) {
      show(meOf(waitsCode), Promise.resolve(setupOf(["counter_no_access"])), [demand, sources("sources_none", lost)]);
      await waitFor(() => expect(row("demand")?.textContent).toContain("осталось подтвердить"));
      expect(row("sources")?.textContent).toContain(REASON_TEXT.sources_none);
      expect([row("sources")?.getAttribute("data-state"), href("sources")]).toEqual(["action", "/connect"]);
      cleanup();
    }
  });

  it("счетчик ведем мы, а Вебмастеру нужен человек: строка источников говорит шаг человека", async () => {
    show(meOf({}), Promise.resolve(setupOf(["grant_webmaster"])), [demand, sources("sources_none", "todo")]);
    await waitFor(() => expect(href("demand")).toBe("/connect#site-setup"));
    const said = (key: string) => row(key)?.querySelector("p")?.textContent?.split(". ").slice(1).join(". ");
    expect(row("sources")?.getAttribute("data-state")).toBe("action");
    expect(said("sources")).toBe(said("demand"));
    expect(said("sources")).not.toContain("Счетчик найдем");
  });

  it("ход настройки читается: «подключите» не мелькает; источники ждут первых данных: говорим шаг Вебмастера", async () => {
    show(meOf(waitsCode), new Promise(() => {}), [demand]);
    await waitFor(() => expect(row("demand")?.textContent).toContain("Проверяем ход настройки сайта."));
    expect(row("demand")?.getAttribute("data-state")).toBe("waiting");
    cleanup();
    show(meOf(waitsCode), Promise.resolve(setupOf(["install_code"])), [sources("sources_waiting", "waiting", "queued")]);
    await waitFor(() => expect(row("sources")?.textContent).toContain("Ждем код на сайте."));
    expect(row("sources")?.getAttribute("data-state")).toBe("queued");
  });

  it("настройки нет или Вебмастер подтвержден: прежние слова; другие причины настройку не читают", async () => {
    show(meOf(waitsCode), Promise.resolve(null), [demand]);
    await waitFor(() => expect(row("demand")?.textContent).toContain(REASON_TEXT.wm_not_connected));
    expect([row("demand")?.getAttribute("data-state"), href("demand")]).toEqual(["action", "/connect"]);
    cleanup();
    show(meOf({ ...waitsCode, webmaster_rights: "ok" } as Partial<Site>), Promise.resolve(setupOf()), [sources("sources_partial", "ok", "partial")]);
    await waitFor(() => expect(row("sources")?.textContent).toContain(REASON_TEXT.sources_partial));
    cleanup();
    const api = show(meOf({}), Promise.resolve(setupOf()), [stage({ key: "company", state: "action", reason: "brief_empty" })]);
    await waitFor(() => expect(href("company")).toBe("/brief"));
    expect(api.getSiteSetup).not.toHaveBeenCalled();
  });
});

describe("stageView: кто может нажать кнопку (Issue #2009, #2010)", () => {
  const owner = { seat: false, owner: true, team: false };
  const seat = { seat: true, owner: false, team: false };
  const built = (auto: boolean, state: "action" | "partial" = "action", reason = "strategy_not_built") => stage({ key: "directions", state, reason, detail: { topics: 3, auto } });

  it("владелец при автосогласовании не получает просьбу: соберем сами", () => {
    const v = stageView(built(true), owner);
    expect([v.state, v.badge.label, v.link]).toEqual(["waiting", "Ждет", false]);
    expect(v.note).toMatch(/соберем сами/);
    expect(stageView(built(true, "partial", "strategy_stale"), owner).note).toMatch(/обновим ее сами/);
  });
  it("кто кнопку видит, тому прежние слова и ссылка: владелец без автосогласования и сотрудник-владелец", () => {
    for (const who of [owner, { ...owner, team: true }]) {
      const v = stageView(built(who.team), who);
      expect([v.state, v.badge.label, v.note, v.link]).toEqual(["action", "Нужно ваше действие", null, true]);
    }
  });
  it("участник без кнопки: соберем сами", () => {
    expect(stageView(built(false), { seat: false, owner: false, team: false }).state).toBe("waiting");
  });
  it("приглашенному клиенту ни одного «Нужно ваше действие» и ни одной ссылки на чужой шаг", () => {
    for (const [key, reason] of [["site", "no_site"], ["demand", "wm_not_connected"], ["sources", "sources_none"], ["directions", "strategy_not_built"]] as const) {
      const v = stageView(stage({ key, state: "action", reason, detail: { auto: false } }), seat);
      expect([v.state, v.link], reason).toEqual(["waiting", false]);
      expect(v.note, reason).toMatch(/менеджер Echo AI/);
    }
    expect(stageView(stage({ state: "failed", reason: "plan_failed" }), seat).state).toBe("waiting");
    expect(stageView(stage({ state: "partial", reason: "sources_partial" }), seat).note).toMatch(/менеджер Echo AI/);
    expect(stageView(stage({ state: "done", reason: null }), seat).note).toBeNull();
  });
  it("сведения о компании приглашенный клиент может дополнить: по желанию и со ссылкой", () => {
    for (const [key, reason] of [["company", "brief_empty"], ["company", "company_draft_ready"], ["competitors", "competitors_none"]] as const) {
      const v = stageView(stage({ key, state: "action", reason }), seat);
      expect([v.state, v.badge.label, v.note, v.link], reason).toEqual(["action", "По желанию", null, true]);
    }
  });
  it("без автосогласования не обещаем собрать или обновить стратегию самим", () => {
    const member = { seat: false, owner: false, team: false };
    expect(stageView(built(false), member).note).toBe("Стратегию соберет владелец проекта.");
    expect(stageView(built(false, "partial", "strategy_stale"), member).note).toBe("Стратегию обновит владелец проекта.");
    expect(stageView(built(false, "partial", "strategy_stale"), seat).note).toMatch(/менеджер Echo AI/);
    expect(stageView(built(true, "partial", "strategy_stale"), seat).note).toMatch(/обновим ее сами/);
  });
  it("конкуренты по желанию, а не действие", () => {
    for (const reason of ["competitors_none", "ai_probe_off"]) {
      const v = stageView(stage({ key: "competitors", state: "action", reason }), owner);
      expect([v.badge.label, v.link]).toEqual(["По желанию", true]);
    }
  });
});
