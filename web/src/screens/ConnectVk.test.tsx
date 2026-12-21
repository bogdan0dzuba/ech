import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { vkAuthorizeUrl } from "../api/client";
import { ApiRequestError, type Api, type Me, type VkAccess as Access } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { setActiveProject } from "../api/project";
import { VkAccess } from "./ConnectVk";

const me: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: null, email: null, yandex_linked: false },
  client: { id: "a", name: "Проект", slug: "a" }, platform_role: "client", membership_role: "owner",
  admin_sections: [], connections: [], site: null,
};
const access: Access = { available: true, status: "choose_group", group_id: null, can_publish: false };
function Ready({ changed }: { changed?: () => void }) { return useSession().state.status === "ready" ? <VkAccess onConnectionChanged={changed} /> : null; }
async function show(user = me, state = access, changed?: () => void) {
  const api = {
    me: vi.fn().mockResolvedValue(user), getVkAccess: vi.fn().mockResolvedValue(state),
    getVkGroups: vi.fn().mockResolvedValue({ groups: [{ id: 10, name: "Группа" }] }),
    selectVkGroup: vi.fn().mockResolvedValue({ ...access, status: "connected", group_id: 10 }),
    disconnectVk: vi.fn().mockResolvedValue(undefined), startVkAccess: vi.fn(),
  };
  render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Ready changed={changed} /></MemoryRouter></SessionProvider></ApiProvider>);
  await waitFor(() => expect(Boolean(screen.queryByText("Сообщество ВКонтакте")) || user.membership_role !== "owner" || Boolean(user.support)).toBeTruthy());
  return api;
}
describe("Подключение ВКонтакте", () => {
  it("выбирает проверенную группу и отключает с подтверждением", async () => {
    const changed = vi.fn();
    const api = await show(me, access, changed);
    fireEvent.click(await screen.findByRole("button", { name: /Проверить права/ }));
    const select = await screen.findByLabelText("Сообщество");
    fireEvent.change(select, { target: { value: "10" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить сообщество" }));
    await screen.findByText("Сообщество выбрано.");
    expect(api.selectVkGroup).toHaveBeenCalledWith(10);
    expect(changed).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Отключить" }));
    expect(api.disconnectVk).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    await waitFor(() => expect(api.disconnectVk).toHaveBeenCalledOnce());
    await waitFor(() => expect(changed).toHaveBeenCalledTimes(2));
  });
  it("скрывает управление без доступа и у участника", async () => {
    const view = await show(me, { ...access, available: false, status: "disconnected" });
    await screen.findByText(/сейчас не настроено/);
    expect(screen.queryByRole("button", { name: "Подключить ВКонтакте" })).toBeNull();
    void view;
  });
  it("не запрашивает доступ у участника и в режиме поддержки", async () => {
    for (const user of [{ ...me, membership_role: "member" as const }, { ...me, support: { expires_at: "2030-01-01" } }]) {
      const api = await show(user);
      expect(screen.queryByRole("heading", { name: "Сообщество ВКонтакте" })).toBeNull();
      expect(api.getVkAccess).not.toHaveBeenCalled();
    }
  });
  it("не меняет группу при смене проекта", async () => {
    const api = await show();
    fireEvent.click(await screen.findByRole("button", { name: /Проверить права/ }));
    fireEvent.change(await screen.findByLabelText("Сообщество"), { target: { value: "10" } });
    setActiveProject("b");
    try {
      fireEvent.click(screen.getByRole("button", { name: "Сохранить сообщество" }));
      expect(api.selectVkGroup).not.toHaveBeenCalled();
    } finally { setActiveProject(null); }
  });
  it("показывает отказ в правах", async () => {
    const api = await show();
    api.getVkGroups.mockRejectedValue(new ApiRequestError("forbidden", 403));
    fireEvent.click(await screen.findByRole("button", { name: /Проверить права/ }));
    await screen.findByText(/Нет разрешения/);
  });
  it("разрешает только адрес авторизации VK", () => {
    expect(vkAuthorizeUrl("https://id.vk.com/authorize?client_id=1")).toContain("https://id.vk.com/authorize?");
    for (const url of ["http://id.vk.com/authorize", "https://id.vk.com.evil/authorize", "https://id.vk.com/other", "https://x@id.vk.com/authorize"]) {
      expect(() => vkAuthorizeUrl(url)).toThrow();
    }
  });
});
