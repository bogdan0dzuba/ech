import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type ThreadsAppState } from "../api/types";
import ThreadsApp from "./ThreadsApp";

const BACK = "https://api.echo-ai.tech/auth/threads/callback";
const OFF: ThreadsAppState = { configured: false, app_id: null, updated_at: null, redirect_uri: BACK };
const ON: ThreadsAppState = { ...OFF, configured: true, app_id: "12345678", updated_at: "2026-12-28T12:00:00Z" };

function open(over: Partial<Api>, canEdit = true) {
  const api = { getThreadsApp: vi.fn().mockResolvedValue(OFF), ...over } as unknown as Api;
  render(<ApiProvider api={api}><ThreadsApp canEdit={canEdit} /></ApiProvider>);
}
const type = async (label: string, value: string) => fireEvent.change(await screen.findByLabelText(label), { target: { value } });

describe("приложение Threads", () => {
  it("показывает адрес возврата, сохраняет и не оставляет секрет на экране", async () => {
    const setThreadsApp = vi.fn().mockResolvedValue(ON);
    open({ setThreadsApp });
    expect(await screen.findByText(BACK)).toBeTruthy();
    await type("Threads App ID", " 12345678 ");
    fireEvent.click(screen.getByText("Сохранить"));
    expect(setThreadsApp).not.toHaveBeenCalled();
    await type("Threads App Secret", " secret ");
    expect((screen.getByLabelText("Threads App Secret") as HTMLInputElement).type).toBe("password");
    fireEvent.click(screen.getByText("Сохранить"));
    expect(await screen.findByText("Подключено")).toBeTruthy();
    expect(setThreadsApp).toHaveBeenCalledWith("12345678", "secret");
    fireEvent.click(screen.getByText("Заменить"));
    expect((screen.getByLabelText("Threads App Secret") as HTMLInputElement).value).toBe("");
  });

  it("отказ оставляет ввод, админ без прав видит только состояние", async () => {
    open({ setThreadsApp: vi.fn().mockRejectedValue(new ApiRequestError("app_format", 400)) });
    await type("Threads App ID", "1");
    await type("Threads App Secret", "2");
    fireEvent.click(screen.getByText("Сохранить"));
    expect(await screen.findByText(/Скопируйте оба целиком/)).toBeTruthy();
    expect((screen.getByLabelText("Threads App ID") as HTMLInputElement).value).toBe("1");
    open({ getThreadsApp: vi.fn().mockResolvedValue(ON) }, false);
    expect(await screen.findByText(/только суперадмин/)).toBeTruthy();
    expect(screen.queryByText("Удалить")).toBeNull();
  });
});
