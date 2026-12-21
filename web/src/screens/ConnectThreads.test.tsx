import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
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
    show("owner", { getThreadsConnection: vi.fn().mockResolvedValue(connected) }, "/settings?threads=connected&other=1");
    expect(await screen.findByText(/Threads подключен. Проверьте/)).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/settings?other=1"));
  });

  it("показывает ошибку возврата", async () => {
    show("owner", { getThreadsConnection: vi.fn().mockResolvedValue(disconnected) }, "/settings?threads=error");
    expect(await screen.findByText(/Не удалось подключить Threads/)).toBeTruthy();
  });
});
