import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { retryText, REASON_TEXT, stageLink, stageText } from "../analysis";
import { normalizeAnalysis } from "../api/client";
import { ApiProvider } from "../api/context";
import { ANALYSIS_KEYS, type AnalysisStage, type Api } from "../api/types";
import AnalysisSteps from "./AnalysisSteps";

const stage = (over: Partial<AnalysisStage>): AnalysisStage => ({ key: "site", state: "done", reason: null, at: null, detail: {}, ...over });

// причины из app/echo_api/client_analysis.py (REASONS): у каждой есть текст для клиента
const SERVER_REASONS = [
  "no_site", "service_held", "site_pending", "plan_queued", "plan_running", "plan_failed", "plan_interrupted", "crawl_partial", "index_reading", "index_none",
  "brief_empty", "brief_partial", "brief_review", "brief_pii", "deletion_pending", "company_draft_pending",
  "wm_queries_off", "wm_not_connected", "wm_waiting", "wm_empty", "wm_error", "wordstat_manual",
  "sources_none", "sources_partial", "sources_waiting", "competitors_none", "competitors_candidates", "ai_probe_off",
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
    expect(stageLink(stage({ key: "company", state: "action", reason: "brief_empty" }))?.to).toBe("/settings");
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
    expect(screen.getByText("Анкета").getAttribute("href")).toBe("/settings");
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
