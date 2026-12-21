import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { setActiveProject } from "../api/project";
import type { Api, Me, SocialAutopost } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { ConnectSocialAutopost } from "./ConnectSocialAutopost";

const me: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: null, email: null, yandex_linked: false },
  client: { id: "a", name: "Проект", slug: "a" }, platform_role: "client", membership_role: "owner",
  admin_sections: [], connections: [], site: null,
};
const state: SocialAutopost = { available: true, enabled: false, target: "vk:123", consent_version: "v1" };
function Ready() {
  return useSession().state.status === "ready" ? <ConnectSocialAutopost platform="vk" /> : null;
}
async function show(user = me, access = state) {
  const api = { me: vi.fn().mockResolvedValue(user), getSocialAutopost: vi.fn().mockResolvedValue(access),
    setSocialAutopost: vi.fn().mockResolvedValue({ ...access, enabled: true }) };
  const view = render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter>
    <Ready />
  </MemoryRouter></SessionProvider></ApiProvider>);
  if (user.membership_role === "owner" && !user.support) await screen.findByText(/Автопубликация (выключена|включена)/);
  else await waitFor(() => expect(api.me).toHaveBeenCalled());
  return { api, ...view };
}

describe("Разрешение автопубликации", () => {
  it("требует отдельного подтверждения получателя", async () => {
    const { api } = await show();
    fireEvent.click(screen.getByRole("button", { name: "Включить автопубликацию" }));
    expect(api.setSocialAutopost).not.toHaveBeenCalled();
    expect(screen.getAllByText(/vk:123/).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Да, разрешить" }));
    await waitFor(() => expect(api.setSocialAutopost).toHaveBeenCalledWith("vk", { enabled: true, target: "vk:123", consent_version: "v1" }));
    await screen.findByRole("button", { name: "Выключить автопубликацию" });
  });
  it("не предлагает включение без допуска", async () => {
    await show(me, { ...state, available: false, target: null });
    expect(screen.queryByRole("button", { name: "Включить автопубликацию" })).toBeNull();
  });
  it("не читает доступ участника", async () => {
    const { api } = await show({ ...me, membership_role: "member" });
    expect(api.getSocialAutopost).not.toHaveBeenCalled();
  });
  it("не отправляет согласие при смене проекта", async () => {
    const { api } = await show();
    fireEvent.click(screen.getByRole("button", { name: "Включить автопубликацию" }));
    setActiveProject("b");
    try {
      fireEvent.click(screen.getByRole("button", { name: "Да, разрешить" }));
      expect(api.setSocialAutopost).not.toHaveBeenCalled();
    } finally { setActiveProject(null); }
  });
  it("позволяет выключить действующее разрешение", async () => {
    const { api } = await show(me, { ...state, enabled: true });
    fireEvent.click(screen.getByRole("button", { name: "Выключить автопубликацию" }));
    await waitFor(() => expect(api.setSocialAutopost).toHaveBeenCalledWith("vk", { enabled: false, target: "vk:123", consent_version: "v1" }));
  });
});
