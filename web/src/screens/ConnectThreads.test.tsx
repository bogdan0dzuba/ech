import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { setActiveProject } from "../api/project";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me, type ThreadsConnection } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { ThreadsAccess } from "./ConnectThreads";

const disconnected: ThreadsConnection = { available: true, connected: false, status: "disconnected", username: null };
const connected: ThreadsConnection = { available: true, connected: true, status: "connected", username: "ventprom" };
const me = (role: "owner" | "member"): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: null, email: "i@example.ru", yandex_linked: false },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client", membership_role: role, admin_sections: [], connections: [], site: null,
});
function Location() {
  const location = useLocation();
  return <span data-testid="location">{location.pathname}{location.search}</span>;
}
function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <ThreadsAccess /> : null;
}
function show(role: "owner" | "member", api: Partial<Api>, path = "/settings") {
  render(<ApiProvider api={{ me: vi.fn().mockResolvedValue(me(role)), ...api } as unknown as Api}>
    <SessionProvider><MemoryRouter initialEntries={[path]}><Ready /><Location /></MemoryRouter></SessionProvider>
  </ApiProvider>);
}

describe("подключение Threads", () => {
  it("не запрашивает доступ для участника", async () => {
    const getThreadsConnection = vi.fn();
    show("member", { getThreadsConnection });
    await waitFor(() => expect(getThreadsConnection).not.toHaveBeenCalled());
    expect(screen.queryByText("Threads")).toBeNull();
  });

  it("объясняет недоступность и не предлагает подключение", async () => {
    show("owner", { getThreadsConnection: vi.fn().mockResolvedValue({ ...disconnected, available: false }) });
    expect(await screen.findByText(/сейчас недоступно/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Подключить Threads" })).toBeNull();
  });

  it("показывает ошибку 503 при начале подключения", async () => {
    const startThreadsConnect = vi.fn().mockRejectedValue(new ApiRequestError("not_configured", 503));
    show("owner", { getThreadsConnection: vi.fn().mockResolvedValue(disconnected), startThreadsConnect });
    await userEvent.click(await screen.findByRole("button", { name: "Подключить Threads" }));
    expect(startThreadsConnect).toHaveBeenCalledOnce();
    expect(await screen.findByText(/сейчас недоступно/)).toBeTruthy();
  });

  it("отключает после подтверждения и перечитывает состояние", async () => {
    const getThreadsConnection = vi.fn().mockResolvedValueOnce(connected).mockResolvedValueOnce(disconnected);
    const disconnectThreads = vi.fn().mockResolvedValue(undefined);
    show("owner", { getThreadsConnection, disconnectThreads });
    expect(await screen.findByText(/ventprom/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Отключить Threads" }));
    expect(disconnectThreads).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    expect(await screen.findByText("Не подключен")).toBeTruthy();
    expect(disconnectThreads).toHaveBeenCalledOnce();
  });

  it("обрабатывает возврат и сохраняет остальные параметры", async () => {
    sessionStorage.setItem("echo.threads.return.v1", JSON.stringify({ project: "c", at: Date.now() }));
    show("owner", { getThreadsConnection: vi.fn().mockResolvedValue(connected) }, "/settings?threads=connected&other=1");
    expect(await screen.findByText(/Threads подключен. Проверьте/)).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/settings?other=1"));
  });

  it("не сообщает об успехе по одному параметру адреса", async () => {
    show("owner", { getThreadsConnection: vi.fn().mockResolvedValue(connected) }, "/settings?threads=connected");
    expect(await screen.findByText(/ventprom/)).toBeTruthy();
    expect(screen.queryByText(/Threads подключен. Проверьте/)).toBeNull();
  });

  it("не сообщает об успехе при неподтвержденном состоянии или другом проекте", async () => {
    sessionStorage.setItem("echo.threads.return.v1", JSON.stringify({ project: "other", at: Date.now() }));
    show("owner", { getThreadsConnection: vi.fn().mockResolvedValue(disconnected) }, "/settings?threads=connected");
    expect(await screen.findByText("Не подключен")).toBeTruthy();
    expect(screen.queryByText(/Threads подключен. Проверьте/)).toBeNull();
  });

  it("скрывает старый ответ после смены проекта", async () => {
    let resolve!: (value: ThreadsConnection) => void;
    const pending = new Promise<ThreadsConnection>((done) => { resolve = done; });
    show("owner", { getThreadsConnection: vi.fn().mockReturnValue(pending) });
    await screen.findByText("Загружаем…");
    act(() => setActiveProject("other"));
    await act(async () => { resolve(connected); await pending; });
    expect(screen.queryByText(/ventprom/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Отключить Threads" })).toBeNull();
  });

  it("не перенаправляет и не отключает после смены проекта", async () => {
    let resolve!: (value: string) => void;
    const pending = new Promise<string>((done) => { resolve = done; });
    const disconnectThreads = vi.fn();
    show("owner", { getThreadsConnection: vi.fn().mockResolvedValue(disconnected), startThreadsConnect: vi.fn().mockReturnValue(pending), disconnectThreads });
    await userEvent.click(await screen.findByRole("button", { name: "Подключить Threads" }));
    act(() => setActiveProject("other"));
    await act(async () => { resolve("https://threads.com/oauth/authorize"); await pending; });
    expect(screen.queryByRole("button", { name: "Подключить Threads" })).toBeNull();
    expect(disconnectThreads).not.toHaveBeenCalled();
  });

  it("не отключает после смены проекта при открытом подтверждении", async () => {
    const disconnectThreads = vi.fn();
    show("owner", { getThreadsConnection: vi.fn().mockResolvedValue(connected), disconnectThreads });
    await userEvent.click(await screen.findByRole("button", { name: "Отключить Threads" }));
    act(() => setActiveProject("other"));
    expect(screen.queryByRole("button", { name: "Да, отключить" })).toBeNull();
    expect(disconnectThreads).not.toHaveBeenCalled();
  });

  it("не подтверждает подключение, если сервер его не подтвердил", async () => {
    sessionStorage.setItem("echo.threads.return.v1", JSON.stringify({ project: "c", at: Date.now() }));
    show("owner", { getThreadsConnection: vi.fn().mockResolvedValue(disconnected) }, "/settings?threads=connected");
    expect(await screen.findByText(/Подключение Threads не подтверждено/)).toBeTruthy();
    expect(screen.queryByText(/Threads подключен. Проверьте/)).toBeNull();
  });

  it("не перечитывает состояние после отключения в другом проекте", async () => {
    let resolve!: () => void;
    const pending = new Promise<void>((done) => { resolve = done; });
    const getThreadsConnection = vi.fn().mockResolvedValue(connected);
    show("owner", { getThreadsConnection, disconnectThreads: vi.fn().mockReturnValue(pending) });
    await userEvent.click(await screen.findByRole("button", { name: "Отключить Threads" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    act(() => setActiveProject("other"));
    await act(async () => { resolve(); await pending; });
    expect(getThreadsConnection).toHaveBeenCalledOnce();
    expect(screen.queryByText(/Доступ к Threads отключен/)).toBeNull();
  });

  it("повторяет загрузку после отказа", async () => {
    const getThreadsConnection = vi.fn().mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValueOnce(disconnected);
    show("owner", { getThreadsConnection });
    await userEvent.click(await screen.findByRole("button", { name: "Повторить загрузку" }));
    expect(await screen.findByRole("button", { name: "Подключить Threads" })).toBeTruthy();
    expect(getThreadsConnection).toHaveBeenCalledTimes(2);
  });

  it("позволяет удалить устаревший доступ при недоступной интеграции", async () => {
    const stale: ThreadsConnection = { available: false, connected: false, status: "needs_action", username: null };
    const getThreadsConnection = vi.fn().mockResolvedValueOnce(stale).mockResolvedValueOnce({ ...disconnected, available: false });
    const disconnectThreads = vi.fn().mockResolvedValue(undefined);
    show("owner", { getThreadsConnection, disconnectThreads });
    await userEvent.click(await screen.findByRole("button", { name: "Отключить Threads" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    expect(await screen.findByText("Не подключен")).toBeTruthy();
    expect(disconnectThreads).toHaveBeenCalledOnce();
    expect(screen.queryByRole("button", { name: "Отключить Threads" })).toBeNull();
  });

  it("игнорирует отказ загрузки после смены проекта", async () => {
    let reject!: (reason: unknown) => void;
    const pending = new Promise<ThreadsConnection>((_, fail) => { reject = fail; });
    show("owner", { getThreadsConnection: vi.fn().mockReturnValue(pending) });
    await screen.findByText("Загружаем…");
    act(() => setActiveProject("other"));
    await act(async () => { reject(new Error("network")); await pending.catch(() => {}); });
    expect(screen.queryByRole("button", { name: "Повторить загрузку" })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("показывает ошибку возврата", async () => {
    show("owner", { getThreadsConnection: vi.fn().mockResolvedValue(disconnected) }, "/settings?threads=error");
    expect(await screen.findByText(/Не удалось подключить Threads/)).toBeTruthy();
  });
});
