import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { normalizeAiAnswers, normalizeAiResults } from "../api/client";
import { ApiProvider } from "../api/context";
import { createMockApi } from "../api/mock";
import type { AiResults, Api } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import AiVisibility from "./AiVisibility";
import { flagText, modelText, noteText, otherQuestions, pct, regionText, safeHref, systemTitle } from "./aiVisibility";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}

function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}

function setup(scenario = "connected", wrap?: (api: Api) => Api) {
  const base = createMockApi(memoryStorage(), `?mock=${scenario}&mock_login=1`);
  const api = wrap ? wrap(base) : base;
  render(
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
  return api;
}

const withResults = (data: AiResults) => (api: Api): Api => ({ ...api, getAiResults: () => Promise.resolve(data) });

describe("Нейросети: экран", () => {
  it("замеры по системам: доля, ссылка, дата и модель; малая выборка без доли", async () => {
    setup();
    const alice = await screen.findByRole("article", { name: "Алиса AI" });
    expect(within(alice).getByText("43%")).toBeTruthy();
    expect(within(alice).getByText("14%")).toBeTruthy();
    expect(within(alice).getByText(/Замер 16\.12\.2026, модель demo-model, регион Москва/)).toBeTruthy();
    expect(within(alice).getByText("Прошлые замеры")).toBeTruthy();
    const pp = screen.getByRole("article", { name: "Perplexity" });
    expect(within(pp).getAllByText("вывода нет")).toHaveLength(2);
    expect(within(pp).getByText(/Ответов 9 из 15/)).toBeTruthy();
    expect(screen.getByText(/Следующий замер: около 01\.01\.2027/)).toBeTruthy();
  });

  it("вопрос раскрывается и показывает ответ целиком и источники ссылками", async () => {
    setup();
    const q = await screen.findByText(/Какие компании в Москве делают монтаж/);
    expect(within(q.closest("summary") as HTMLElement).getByText("Алиса AI: упоминает, ссылка на сайт")).toBeTruthy();
    await userEvent.click(q);
    const answer = await screen.findByText(/Демо-ответ системы alice/);
    expect(answer).toBeTruthy();
    const link = screen.getAllByRole("link", { name: "https://ventprom.example/uslugi" })[0];
    expect(link.getAttribute("rel")).toContain("noopener");
    expect(link.getAttribute("target")).toBe("_blank");
  });

  it("генеративный поиск Google своей карточкой, Алиса в поиске Яндекса: нет данных", async () => {
    setup();
    await screen.findByRole("heading", { name: "Ответы ИИ в поиске" });
    expect(await screen.findByRole("article", { name: "Показы и клики в генеративном поиске Google" })).toBeTruthy();
    expect(screen.getByText("Алиса AI в поиске Яндекса")).toBeTruthy();
  });

  it("вопросы не составлены: одна фраза, без нулей", async () => {
    setup("fresh");
    expect(await screen.findByText("Вопросы еще не составлены. Их готовит команда, от вас ничего не нужно.")).toBeTruthy();
    expect(screen.queryByText("0%")).toBeNull();
  });

  it("замеров еще не было: даты не обещаем, список вопросов без значков", async () => {
    setup("empty");
    expect(await screen.findByText("Замеров еще не было. Результаты появятся здесь после первого замера.")).toBeTruthy();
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
    const card = await screen.findByRole("article", { name: "neuro_x без поиска" });
    expect(within(card).getByText("(другие вопросы)")).toBeTruthy();
    expect(within(card).queryByText(/модель/)).toBeNull();
    expect(within(card).queryByText("Замер по прежнему списку вопросов.")).toBeNull();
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
    const card = await screen.findByRole("article", { name: "Алиса AI" });
    expect(within(card).getByText("Замер по прежнему списку вопросов.")).toBeTruthy();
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
    const card = await screen.findByRole("article", { name: "Алиса AI" });
    expect(within(card).getByText(/Замер 28\.12\.2026/)).toBeTruthy();
    expect(within(card).queryByText(/07\.12\.2026/)).toBeNull();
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
    expect(await screen.findByText("В режиме поддержки не показываются.")).toBeTruthy();
    expect(getAiResults).not.toHaveBeenCalled();
  });
});

describe("Нейросети: правила текста и разбора ответа", () => {
  it("доля null это «вывода нет», а не 0%", () => {
    expect(pct(null)).toBe("вывода нет");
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
