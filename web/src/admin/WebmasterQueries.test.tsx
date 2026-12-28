import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { normalizeAdminWebmasterQueries } from "../api/client";
import { ApiProvider } from "../api/context";
import type { Api } from "../api/types";
import WebmasterQueries from "./WebmasterQueries";

function show(raw: unknown) {
  const api = { getClientWebmasterQueries: vi.fn().mockResolvedValue(normalizeAdminWebmasterQueries(raw)) };
  render(
    <ApiProvider api={api as unknown as Api}>
      <WebmasterQueries clientId="c1" />
    </ApiProvider>,
  );
  return api;
}

describe("Запросы Яндекса на экране «Набор тем» (Issue #679)", () => {
  it("нет данных пишется словами с причиной, а не нулем", async () => {
    show({ status: "no_data", reason: "disabled", reason_text: "сбор запросов Яндекса выключен (ECHO_WM_QUERIES)", rows: [] });
    expect(await screen.findByText(/Нет данных: сбор запросов Яндекса выключен/)).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("строки по показам; клики и позиция без числа это «нет данных»", async () => {
    const api = show({
      status: "ok", period_from: "2026-11-16", period_to: "2026-12-13", fetched_at: "2026-12-16T05:00:00Z", total: 3000,
      rows: [{ query: "ремонт котла", shows: 120, clicks: null, position: null }, { query: "плохая", shows: "12" }],
    });
    expect(api.getClientWebmasterQueries).toHaveBeenCalledWith("c1");
    expect(await screen.findByText("ремонт котла")).toBeTruthy();
    expect(screen.getAllByText("нет данных").length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText("плохая")).toBeNull(); // строка без числа показов отбрасывается
    expect(screen.getByText(/Всего запросов у Яндекса: 3000/)).toBeTruthy();
  });

  it.each([
    [undefined, "Автору тем пока ничего не подготовлено."],
    [{ count: "3", at: "2026-12-29T05:00:00Z" }, "Автору тем пока ничего не подготовлено."],
    [{ count: 7, at: "2026-12-29T05:00:00Z", masked: true }, "Подготовлено автору тем общих фраз: 7,"],
    [{ count: 40, at: "2026-12-29T05:00:00Z", masked: false }, "Подготовлено автору тем запросов: 40,"],
    [{ count: 0, at: "2026-12-29T05:00:00Z", masked: true }, "Автору тем сейчас ничего не передается"],
  ])("сколько фраз ушло автору тем: %j", async (sent, text) => {
    show({ status: "ok", rows: [{ query: "ремонт котла", shows: 120 }], sent });
    expect((await screen.findByTestId("webmaster-sent")).textContent).toContain(text);
  });

  it("показывает первые 50, остальные по кнопке", async () => {
    const rows = Array.from({ length: 60 }, (_, i) => ({ query: `запрос ${i}`, shows: 100 - i, clicks: 0, position: 2 }));
    show({ status: "ok", rows });
    expect(await screen.findByText("запрос 49")).toBeTruthy();
    expect(screen.queryByText("запрос 50")).toBeNull();
    fireEvent.click(screen.getByText("Показать все (60)"));
    expect(screen.getByText("запрос 59")).toBeTruthy();
  });

  it("кандидаты тем: полоса словами, клики без числа это «нет данных», строка без позиции не рисуется", async () => {
    show({
      status: "ok",
      rows: [{ query: "ремонт котла", shows: 120, clicks: 3, position: 5 }],
      candidates: {
        status: "ok", min_shows: 20, max_words: 3,
        bands: [{ band: "top3", from: 4, to: 6, text: "рядом с первой тройкой" }, { band: "page1", from: 11, to: 20, text: "рядом с первой страницей" }],
        items: [
          { query: "ремонт котла", band: "top3", shows: 120, clicks: null, queries: 3, position: 5.1 },
          { query: "без позиции", band: "page1", shows: 50, clicks: 1, queries: 1 },
        ],
      },
    });
    const block = await screen.findByTestId("webmaster-candidates");
    expect(block.textContent).toContain("рядом с первой тройкой");
    expect(block.textContent).toContain("и еще 2 похожих");
    expect(block.textContent).toContain("нет данных");
    expect(block.textContent).not.toContain("без позиции");
    expect(block.textContent).toContain("по сайтам клиентов не добавляйте кандидата в набор тем");
  });

  it("нет свежего снимка: причина словами, а не пустая таблица", async () => {
    show({ status: "ok", rows: [], candidates: { status: "no_data", reason: "stale", reason_text: "снимок запросов старше 7 дней: сбор, похоже, остановлен", items: [] } });
    const block = await screen.findByTestId("webmaster-candidates");
    expect(block.textContent).toContain("Нет данных: снимок запросов старше 7 дней");
    expect(block.querySelector("table")).toBeNull();
  });

  it("данные есть, подходящих нет: так и написано, с условиями отбора", async () => {
    show({ status: "ok", rows: [], candidates: { status: "ok", min_shows: 20, max_words: 3, bands: [{ band: "top3", from: 4, to: 6, text: "x" }, { band: "page1", from: 11, to: 20, text: "y" }], items: [] } });
    const block = await screen.findByTestId("webmaster-candidates");
    expect(block.textContent).toContain("Подходящих запросов нет");
    expect(block.textContent).toContain("4-6 или 11-20");
  });

  it("старый ответ сервера без кандидатов не ломает экран", async () => {
    show({ status: "ok", rows: [] });
    expect((await screen.findByTestId("webmaster-candidates")).textContent).toContain("Нет данных");
  });
});
