import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { normalizeAdminStrategyTopics } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type AdminStrategyTopics, type Api } from "../api/types";
import StrategyTopicsPanel, { strategyTopicsErrorText } from "./StrategyTopics";

const view = (over: Partial<AdminStrategyTopics> = {}): AdminStrategyTopics => ({
  site: "https://shop.ru",
  topic_set: null,
  month_articles: null,
  brief_sha: "a".repeat(64),
  ...over,
});

function open(over: Record<string, unknown> = {}) {
  const api = {
    getClientStrategyTopics: vi.fn().mockResolvedValue(view()),
    importClientStrategyTopics: vi.fn().mockResolvedValue(view({ topic_set: { source: "manual", generator: null, count: 2, imported_at: "2026-12-15T10:00:00Z", brief_sha: "a".repeat(64) } })),
    setClientStrategyMonth: vi.fn().mockResolvedValue(view({ month_articles: 4 })),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <StrategyTopicsPanel clientId="c1" name="Магазин" onClose={() => {}} />
    </ApiProvider>,
  );
  return api;
}

describe("Набор тем стратегии (админка)", () => {
  it("показывает текущий brief_sha и что набора нет", async () => {
    open();
    expect((await screen.findByTestId("brief-sha")).textContent).toBe("a".repeat(64));
    expect(screen.getByText("Набора нет")).toBeTruthy();
  });

  it("загрузка: JSON уходит как есть, неверный JSON не отправляется", async () => {
    const api = open();
    const area = await screen.findByLabelText(/Набор тем в JSON/);
    fireEvent.change(area, { target: { value: "{не json" } });
    fireEvent.click(screen.getByRole("button", { name: "Загрузить набор" }));
    expect(await screen.findByText("Текст не разбирается как JSON.")).toBeTruthy();
    expect(api.importClientStrategyTopics).not.toHaveBeenCalled();
    fireEvent.change(area, { target: { value: '{"source":"manual","topics":[]}' } });
    fireEvent.click(screen.getByRole("button", { name: "Загрузить набор" }));
    expect(await screen.findByText(/Клиент увидит темы после пересборки/)).toBeTruthy();
    expect(api.importClientStrategyTopics).toHaveBeenCalledWith("c1", { source: "manual", topics: [] });
  });

  it("отказ сервера называет тему и поле", async () => {
    open({ importClientStrategyTopics: vi.fn().mockRejectedValue(new ApiRequestError("demand_from_model", 422, { index: 0, field: "demand" })) });
    fireEvent.change(await screen.findByLabelText(/Набор тем в JSON/), { target: { value: "{}" } });
    fireEvent.click(screen.getByRole("button", { name: "Загрузить набор" }));
    expect(await screen.findByText(/спрос не принимается.*тема 1, поле demand/)).toBeTruthy();
  });

  it("потолок: целое 1-60 или пусто", async () => {
    const api = open();
    const input = await screen.findByLabelText(/Потолок статей в месяц/);
    fireEvent.change(input, { target: { value: "99" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить потолок" }));
    expect(await screen.findByText(/от 1 до 60/)).toBeTruthy();
    expect(api.setClientStrategyMonth).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "4" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить потолок" }));
    expect(await screen.findByText("Потолок сохранен.")).toBeTruthy();
    expect(api.setClientStrategyMonth).toHaveBeenCalledWith("c1", 4);
  });

  it("нормализация: потолок вне 1-60 = не задан", () => {
    expect(normalizeAdminStrategyTopics({ month_articles: 0, brief_sha: "x" }).month_articles).toBeNull();
    expect(normalizeAdminStrategyTopics({ month_articles: 5 }).month_articles).toBe(5);
    expect(strategyTopicsErrorText(new ApiRequestError("brief_mismatch", 409))).toContain("brief_sha не совпал");
  });
});
