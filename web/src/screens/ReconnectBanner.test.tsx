import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Connection, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { reconnectNotice } from "../setup";
import { ReconnectBanner } from "./Layout";

const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};
const withYa = (c: Partial<Connection>, role: Me["membership_role"] = "owner"): Me => ({
  ...base,
  membership_role: role,
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null, ...c }],
});
const assign = vi.fn();

/** Как в кабинете: плашка рисуется только после загрузки сессии. */
function Ready() {
  const { state } = useSession();
  if (state.status !== "ready") return null;
  return (
    <>
      <ReconnectBanner />
      <span>экран</span>
    </>
  );
}

async function show(me: Me) {
  const api = { me: vi.fn().mockResolvedValue(me), startConnect: () => Promise.resolve("https://oauth.yandex.ru/authorize?c=1") } as unknown as Api;
  render(
    <ApiProvider api={api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByText("экран");
}

describe("плашка «Подключить заново» (Issue #111)", () => {
  beforeEach(() => {
    assign.mockReset();
    Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
  });

  it("нет плашки, пока подключение работает, не подключено или отозвано самим клиентом", () => {
    expect(reconnectNotice(withYa({ status: "connected" }))).toBeNull();
    expect(reconnectNotice(withYa({ status: "revoked" }))).toBeNull();
    expect(reconnectNotice(base)).toBeNull();
  });

  it("причина от сервера объясняется простыми словами", () => {
    expect(reconnectNotice(withYa({ status: "action_required", reason: "refresh_rejected" }))?.text).toContain("отозвали");
    expect(reconnectNotice(withYa({ status: "action_required", reason: "scopes_missing" }))?.text).toContain("не все права");
    expect(reconnectNotice(withYa({ status: "action_required" }))?.text).toContain("Подключите заново");
  });

  it("участник видит, что подключает владелец, и кнопки не получает", () => {
    const n = reconnectNotice(withYa({ status: "action_required", reason: "api_rejected" }, "member"));
    expect(n?.canReconnect).toBe(false);
    expect(n?.text).toContain("владелец");
  });

  it("владелец нажимает кнопку и уходит в Яндекс", async () => {
    await show(withYa({ status: "action_required", reason: "refresh_rejected" }));
    await userEvent.click(screen.getByRole("button", { name: "Подключить заново" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://oauth.yandex.ru/authorize?c=1"));
  });

  it("при работающем подключении на экране плашки нет", async () => {
    await show(withYa({ status: "connected" }));
    expect(screen.queryByRole("button", { name: "Подключить заново" })).toBeNull();
  });
});
