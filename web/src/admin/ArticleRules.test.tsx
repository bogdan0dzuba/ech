import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
  DEMO_ARTICLE_EXAMPLES,
  normalizeArticleCard,
  normalizeArticleOpportunityExamples,
} from "../api/articleOpportunities";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api } from "../api/types";
import ArticleRules from "./ArticleRules";

function show(over: Partial<Api> = {}) {
  const api = {
    getArticleOpportunityExamples: vi
      .fn()
      .mockResolvedValue(DEMO_ARTICLE_EXAMPLES),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <ArticleRules />
    </ApiProvider>,
  );
  return api;
}

describe("экран «Улучшение статей»", () => {
  it("показывает, что числа вымышленные, правку, другое объяснение и числа по отдельности", async () => {
    show();
    expect(
      await screen.findByText(/Примеры на вымышленных числах/),
    ).toBeTruthy();
    expect(
      screen.getByText("Доля кликов упала при той же позиции (Яндекс)"),
    ).toBeTruthy();
    expect(screen.getByText("Одна правка")).toBeTruthy();
    expect(screen.getByText(/Уточнить заголовок/)).toBeTruthy();
    expect(screen.getByText(/Мог измениться состав запросов/)).toBeTruthy();
    expect(screen.getByText(/разрыв в кликах 70/)).toBeTruthy();
    // нет данных не ноль: у целей без сбора пишется «нет данных»
    expect(screen.getAllByText(/Входы из поиска: нет данных/).length).toBe(2);
    expect(
      screen.getAllByText(/не равны принятым заявкам/).length,
    ).toBeGreaterThan(0);
  });

  it("быстрый ответ оставлен как есть, доли чтения от просмотров и среди долиставших отдельно", async () => {
    show();
    expect(await screen.findByText("Оставить как есть")).toBeTruthy();
    expect(
      screen.getByText(/8% от всех просмотров, 33,3% среди долиставших/),
    ).toBeTruthy();
  });

  it("ошибка загрузки: сообщение и повтор", async () => {
    show({
      getArticleOpportunityExamples: vi
        .fn()
        .mockRejectedValue(new ApiRequestError("section_closed", 403)),
    });
    expect(
      await screen.findByText("Не удалось загрузить примеры"),
    ).toBeTruthy();
    expect(screen.getByRole("button")).toBeTruthy();
  });
});

describe("разбор ответа примеров", () => {
  it("неизвестный статус это сбой ответа, а пропущенные числа остаются null", () => {
    expect(() => normalizeArticleCard({ status: "rewrite" })).toThrow();
    const card = normalizeArticleCard({
      status: "no_data",
      signals: { search: [], goals: {}, reading: { state: "x" } },
    });
    expect(card.signals?.reading.state).toBe("no_data");
    expect(card.signals?.goals.goal_visits).toBeNull();
    expect(() => normalizeArticleOpportunityExamples({})).toThrow();
    const ok = normalizeArticleOpportunityExamples({
      synthetic: true,
      rules_version: 1,
      thresholds: { A: 1, B: "x" },
      examples: [],
    });
    expect(ok.thresholds).toEqual({ A: 1 });
    // показы и клики без числа остаются «нет данных», а не нулем
    const side = normalizeArticleCard({
      status: "no_data",
      signals: {
        search: [
          {
            system: "yandex",
            state: "error",
            after: { from: "a", to: "b", impressions: null, clicks: null },
          },
        ],
        goals: { state: "error" },
        reading: {},
      },
    }).signals;
    expect(side?.search[0].after?.impressions).toBeNull();
    expect(side?.search[0].state).toBe("error");
    expect(side?.goals.state).toBe("error");
  });
});
