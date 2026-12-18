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

  it("показывает первые 50, остальные по кнопке", async () => {
    const rows = Array.from({ length: 60 }, (_, i) => ({ query: `запрос ${i}`, shows: 100 - i, clicks: 0, position: 2 }));
    show({ status: "ok", rows });
    expect(await screen.findByText("запрос 49")).toBeTruthy();
    expect(screen.queryByText("запрос 50")).toBeNull();
    fireEvent.click(screen.getByText("Показать все (60)"));
    expect(screen.getByText("запрос 59")).toBeTruthy();
  });
});
