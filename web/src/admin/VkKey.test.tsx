import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type VkKeyState } from "../api/types";
import VkKey from "./VkKey";

const OFF: VkKeyState = { configured: false, key_hint: "", updated_at: null };
const ON: VkKeyState = { configured: true, key_hint: "…tail", updated_at: "2026-12-25T12:00:00Z" };

function open(over: Partial<Api>, canEdit = true) {
  const api = { getVkKey: vi.fn().mockResolvedValue(OFF), ...over } as unknown as Api;
  render(<ApiProvider api={api}><VkKey canEdit={canEdit} /></ApiProvider>);
  return api;
}

describe("ключ ВКонтакте", () => {
  it("сохраняет ключ и не оставляет его на экране", async () => {
    const setVkKey = vi.fn().mockResolvedValue(ON);
    open({ setVkKey });
    fireEvent.change(await screen.findByLabelText("Сервисный ключ доступа"), { target: { value: " secret " } });
    fireEvent.click(screen.getByText("Проверить и сохранить"));
    expect(await screen.findByText("Подключен")).toBeTruthy();
    expect(setVkKey).toHaveBeenCalledWith("secret");
    expect(screen.queryByLabelText("Сервисный ключ доступа")).toBeNull();
    fireEvent.click(screen.getByText("Заменить ключ"));
    expect((screen.getByLabelText("Сервисный ключ доступа") as HTMLInputElement).value).toBe("");
  });

  it("говорит, что нужен ключ другого вида, и оставляет ввод", async () => {
    open({ setVkKey: vi.fn().mockRejectedValue(new ApiRequestError("not_service_key", 400)) });
    fireEvent.change(await screen.findByLabelText("Сервисный ключ доступа"), { target: { value: "community" } });
    fireEvent.click(screen.getByText("Проверить и сохранить"));
    expect(await screen.findByText(/Нужен сервисный ключ приложения/)).toBeTruthy();
    expect((screen.getByLabelText("Сервисный ключ доступа") as HTMLInputElement).value).toBe("community");
  });

  it("пустое поле на сервер не уходит", async () => {
    const setVkKey = vi.fn();
    open({ setVkKey });
    fireEvent.click(await screen.findByText("Проверить и сохранить"));
    expect(screen.getByText("Вставьте ключ.")).toBeTruthy();
    expect(setVkKey).not.toHaveBeenCalled();
  });

  it("админ видит состояние, но не поле и не удаление", async () => {
    open({ getVkKey: vi.fn().mockResolvedValue(ON) }, false);
    await waitFor(() => expect(screen.getByText(/только суперадмин/)).toBeTruthy());
    expect(screen.queryByText("Заменить ключ")).toBeNull();
    expect(screen.queryByText("Удалить")).toBeNull();
  });
});
