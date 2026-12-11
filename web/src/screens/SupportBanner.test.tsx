import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Layout from "./Layout";

const base: Me = {
  user: { id: "u", display_name: "Админ", yandex_login: "adm", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "admin",
  membership_role: "member",
  admin_sections: ["clients"],
  connections: [],
  site: null,
};

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <Layout /> : null;
}

function show(me: Me, endSupport = vi.fn().mockResolvedValue(undefined)) {
  render(
    <ApiProvider api={{ me: vi.fn().mockResolvedValue(me), endSupport } as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return endSupport;
}

describe("Баннер режима поддержки", () => {
  it("в режиме поддержки показан клиент, срок и выход", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    const end = show({ ...base, support: { expires_at: new Date(Date.now() + 20 * 60000).toISOString() } });
    expect(await screen.findByText(/режим поддержки: только просмотр/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Выйти из режима" }));
    await waitFor(() => expect(end).toHaveBeenCalled());
    await waitFor(() => expect(assign).toHaveBeenCalledWith("/admin/clients"));
    vi.unstubAllGlobals();
  });

  it("без режима поддержки баннера нет", async () => {
    show(base);
    await screen.findAllByText("ВентПром");
    expect(screen.queryByText(/режим поддержки/)).toBeNull();
  });
});
