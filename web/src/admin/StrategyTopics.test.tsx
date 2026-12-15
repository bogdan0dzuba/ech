import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { normalizeAdminStrategyTopics, normalizeGenerationInput } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type AdminStrategyTopics, type Api, type GenerationInputPreview } from "../api/types";
import * as ledger from "./ledger";
import StrategyTopicsPanel, { generationErrorText, strategyTopicsErrorText } from "./StrategyTopics";

const preview = (over: Partial<GenerationInputPreview> = {}): GenerationInputPreview => ({
  slug: "shop-ru",
  blocked: null,
  topics: [
    { key: "k1", slug: "kuhonnyy-ugolok", primary_query: "кухонный уголок", decision: "новая", closest: "нет", demand: "нет данных" },
    { key: "k2", slug: "ugolok", primary_query: "уголок для кухни", decision: "обновление ugolok", closest: "ugolok", demand: "нет данных" },
  ],
  skipped: [{ key: "k3", query: "диваны", reason: "обновление страницы сайта: правка страницы клиента" }],
  plan_sha: "f".repeat(64),
  ymyl_values: ["нет", "медицина", "право", "финансы", "безопасность"],
  brief: { ready: true, approved: true },
  pages: 3,
  ...over,
});

const view = (over: Partial<AdminStrategyTopics> = {}): AdminStrategyTopics => ({
  site: "https://shop.ru",
  topic_set: null,
  month_articles: null,
  brief_sha: "a".repeat(64),
  ...over,
});

function open(over: Record<string, unknown> = {}) {
  const api: Record<string, ReturnType<typeof vi.fn>> = {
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

  describe("Выгрузить для генерации (Issue #514)", () => {
    beforeEach(() => vi.restoreAllMocks());

    it("кнопка открывает список тем, скачать можно после ymyl у каждой темы, архив уходит с ymyl по ключам", async () => {
      const save = vi.spyOn(ledger, "saveBlob").mockImplementation(() => {});
      const blob = new Blob(["zip"]);
      const api = open({ getClientGenerationInput: vi.fn().mockResolvedValue(preview()), exportClientGenerationInput: vi.fn().mockResolvedValue(blob) });
      fireEvent.click(await screen.findByRole("button", { name: "Выгрузить для генерации" }));
      expect(await screen.findByText("kuhonnyy-ugolok")).toBeTruthy();
      expect(screen.getByText(/Не выгружается: «диваны»/)).toBeTruthy();
      const download = screen.getByRole("button", { name: "Скачать архив" }) as HTMLButtonElement;
      expect(download.disabled).toBe(true); // ymyl не выбран: сервер его не угадывает
      fireEvent.change(screen.getByLabelText("ymyl: кухонный уголок"), { target: { value: "нет" } });
      expect(download.disabled).toBe(true);
      fireEvent.change(screen.getByLabelText("ymyl: уголок для кухни"), { target: { value: "финансы" } });
      expect(download.disabled).toBe(false);
      fireEvent.click(download);
      await waitFor(() => expect(save).toHaveBeenCalledWith(blob, "content-shop-ru.zip"));
      expect(api.exportClientGenerationInput).toHaveBeenCalledWith("c1", { k1: "нет", k2: "финансы" }, "f".repeat(64));
      expect(screen.getByText(/Архив скачан/)).toBeTruthy();
    });

    it("отказ выгрузки показан текстом сервера, скачивание закрыто", async () => {
      open({ getClientGenerationInput: vi.fn().mockResolvedValue(preview({ topics: [], blocked: { code: "not_approved", message: "Нет согласованного плана: клиент еще не согласовал план месяца в кабинете." } })) });
      fireEvent.click(await screen.findByRole("button", { name: "Выгрузить для генерации" }));
      expect(await screen.findByText(/Нет согласованного плана/)).toBeTruthy();
      expect((screen.getByRole("button", { name: "Скачать архив" }) as HTMLButtonElement).disabled).toBe(true);
    });

    it("ошибка сервера при выгрузке называет причину и номер темы", async () => {
      vi.spyOn(ledger, "saveBlob").mockImplementation(() => {});
      open({ getClientGenerationInput: vi.fn().mockResolvedValue(preview()), exportClientGenerationInput: vi.fn().mockRejectedValue(new ApiRequestError("brief_changed", 409)) });
      fireEvent.click(await screen.findByRole("button", { name: "Выгрузить для генерации" }));
      await screen.findByText("ugolok", { selector: "code" });
      fireEvent.change(screen.getByLabelText("ymyl: кухонный уголок"), { target: { value: "нет" } });
      fireEvent.change(screen.getByLabelText("ymyl: уголок для кухни"), { target: { value: "нет" } });
      fireEvent.click(screen.getByRole("button", { name: "Скачать архив" }));
      expect(await screen.findByText(/изменился облачный бриф/)).toBeTruthy();
    });

    it("план сменился между просмотром и выгрузкой: понятный текст", () => {
      expect(generationErrorText(new ApiRequestError("stale", 409))).toContain("План изменился");
      expect(generationErrorText(new ApiRequestError("brief_stale", 409))).toContain("Облачный бриф изменился");
    });

    it("тексты отказов и нормализация ответа", () => {
      expect(generationErrorText(new ApiRequestError("slug_random", 409))).toContain("переименуйте");
      expect(generationErrorText(new ApiRequestError("ymyl_missing", 422, { index: 1, field: "ymyl" }))).toContain("(тема 2)");
      expect(generationErrorText(new ApiRequestError("not_approved_brief", 409))).toContain("одобренного облачного брифа");
      expect(generationErrorText(new ApiRequestError("not_approved", 409))).toContain("согласованного плана");
      const n = normalizeGenerationInput({ slug: "a", blocked: { code: "x", message: "m" }, topics: [{ key: "k", slug: "s", primary_query: "q", decision: "новая", closest: "нет", demand: "нет данных", extra: 1 }, 5], pages: -1 });
      expect(n.blocked).toEqual({ code: "x", message: "m" });
      expect(n.topics[0]).toEqual({ key: "k", slug: "s", primary_query: "q", decision: "новая", closest: "нет", demand: "нет данных" });
      expect(n.pages).toBe(0);
    });
  });
});
