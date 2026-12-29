import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { createHttpApi, normalizeManualMarks } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type ManualMark } from "../api/types";
import ManualMarksPanel from "./ManualMarks";

const mark: ManualMark = { id: "p1", title: "Как выбрать кухню", channel: "site", url: "https://kuhni.example/a/", published_at: "2026-12-10T09:00:00+00:00" };

function show(marks: ManualMark[], undo = vi.fn(async () => ({ status: "pending", sent_channels: [] as ManualMark["channel"][] }))) {
  const listManualMarks = vi.fn(async () => marks);
  render(<MemoryRouter><ApiProvider api={{ listManualMarks, undoManualMark: undo } as unknown as Api}><ManualMarksPanel clientId="c1" /></ApiProvider></MemoryRouter>);
  return { undo, listManualMarks };
}
const open = async () => fireEvent.click(await screen.findByRole("button", { name: "Отменить отметку" }));
const confirm = () => screen.getByRole("button", { name: "Подтвердить отмену" }) as HTMLButtonElement;

describe("Отметки «вышло» вручную", () => {
  it("без причины отменить нельзя, с причиной отметка уходит из списка", async () => {
    const { undo, listManualMarks } = show([mark], vi.fn(async () => ({ status: "pending", sent_channels: ["tg" as const] })));
    await open();
    expect(listManualMarks).toHaveBeenCalledWith("c1");
    expect(confirm().disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Почему отменяем"), { target: { value: "  не та статья " } });
    fireEvent.click(confirm());
    await waitFor(() => expect(undo).toHaveBeenCalledWith("c1", "p1", "не та статья"));
    expect((await screen.findByText(/снова ждет ручной публикации/)).textContent).toContain("Telegram");
    expect(screen.queryByRole("button", { name: "Отменить отметку" })).toBeNull();
  });

  it("отметка из «Ждет решения» возвращается туда же", async () => {
    show([mark], vi.fn(async () => ({ status: "unknown", sent_channels: [] })));
    await open();
    fireEvent.change(screen.getByLabelText("Почему отменяем"), { target: { value: "не та статья" } });
    fireEvent.click(confirm());
    expect((await screen.findByRole("status")).textContent).toBe("Отметка отменена: «Как выбрать кухню» снова в «Ждет решения».");
  });

  it("отказ сервера виден, введенная причина не теряется", async () => {
    show([mark], vi.fn(async () => { throw new ApiRequestError("not_marked", 409); }));
    await open();
    fireEvent.change(screen.getByLabelText("Почему отменяем"), { target: { value: "ошибка" } });
    fireEvent.click(confirm());
    expect(await screen.findByText("Эту отметку уже отменили.")).toBeTruthy();
    expect((screen.getByLabelText("Почему отменяем") as HTMLInputElement).value).toBe("ошибка");
  });

  it("отметок нет: раздела нет", async () => {
    const { listManualMarks } = show([]);
    await waitFor(() => expect(listManualMarks).toHaveBeenCalled());
    expect(screen.queryByText("Отметки «вышло» вручную")).toBeNull();
  });

  it("ответ сервера разбирается, запрос уходит на маршрут клиента", async () => {
    expect(normalizeManualMarks({ items: [mark, { id: "x", channel: "другой" }, null] })).toEqual([mark]);
    const fake = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify({ status: "pending", sent_channels: ["tg", "?"] }), { status: 200, headers: { "Content-Type": "application/json" } }));
    const api = createHttpApi("https://api.example", fake as unknown as typeof fetch);
    expect(await api.undoManualMark("c1", "p1", "ошибка")).toEqual({ status: "pending", sent_channels: ["tg"] });
    expect(fake.mock.calls[0][0]).toBe("https://api.example/api/admin/publications/c1/p1/undo-published");
    expect(JSON.parse(String(fake.mock.calls[0][1]?.body))).toEqual({ reason: "ошибка" });
  });
});
