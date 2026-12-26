import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { setActiveProject } from "../api/project";
import { ApiRequestError, type Api, type Me, type Project } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { TeamSettings } from "./TeamSettings";

const own: Project = { id: "t1", name: "Рабочий", slug: "work", role: "owner", site_url: "https://work.example", current: true };

function mount(node: React.ReactNode, api: Partial<Api>, mfa: Me["admin_mfa"] = "ok") {
  const me: Me = {
    user: { id: "u", display_name: "Иван", yandex_login: null, email: null, yandex_linked: false },
    client: { id: "t1", name: "Рабочий", slug: "work" }, platform_role: "super_admin", membership_role: "owner",
    admin_sections: [], connections: [], site: null, admin_mfa: mfa,
  };
  function Ready() {
    return useSession().state.status === "ready" ? node : null;
  }
  render(<ApiProvider api={{ me: vi.fn(async () => me), ...api } as unknown as Api}><SessionProvider><MemoryRouter><Ready /></MemoryRouter></SessionProvider></ApiProvider>);
}

beforeEach(() => setActiveProject(null));

describe("настройка общего сайта", () => {
  async function save(api: Partial<Api>, mfa?: Me["admin_mfa"]) {
    mount(<TeamSettings projects={[own]} onChanged={vi.fn()} />, { teamSetting: vi.fn(async () => ({ project_id: null })), ...api }, mfa);
    await userEvent.click(await screen.findByText("Настроить общий сайт команды"));
    await userEvent.selectOptions(await screen.findByRole("combobox"), "t1");
    await userEvent.click(screen.getByRole("button", { name: "Открыть просмотр команде" }));
  }

  it("просит код на месте и сохраняет выбор для повтора", async () => {
    const setTeamProject = vi.fn(async () => ({ project_id: "t1" }));
    setTeamProject.mockRejectedValueOnce(new ApiRequestError("reauth_required", 403));
    const totpVerify = vi.fn(async () => undefined);
    await save({ setTeamProject, totpVerify } as unknown as Partial<Api>);
    await userEvent.type(await screen.findByLabelText("Код из приложения"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
    await waitFor(() => expect(totpVerify).toHaveBeenCalledWith("123456"));
    await waitFor(() => expect(screen.queryByLabelText("Код из приложения")).toBeNull());
    expect((screen.getByRole("combobox") as HTMLSelectElement).value).toBe("t1");
    await userEvent.click(screen.getByRole("button", { name: "Открыть просмотр команде" }));
    await waitFor(() => expect(setTeamProject).toHaveBeenCalledTimes(2));
    expect(setTeamProject).toHaveBeenLastCalledWith("t1");
  });

  it("скрытый от администраторов сайт общим не предлагает", async () => {
    mount(<TeamSettings projects={[own, { ...own, id: "t2", name: "Проба", hidden: true }]} onChanged={vi.fn()} />, { teamSetting: vi.fn(async () => ({ project_id: null })) });
    await userEvent.click(await screen.findByText("Настроить общий сайт команды"));
    expect([...(await screen.findByRole<HTMLSelectElement>("combobox")).options].map((o) => o.value)).toEqual(["", "t1"]);
  });

  it("без приложения ведет в «Защиту входа», а не на новый вход", async () => {
    await save({ setTeamProject: vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403)) }, "off");
    expect((await screen.findByRole("link", { name: "«Защита входа»" })).getAttribute("href")).toBe("/admin/security");
    expect(screen.queryByRole("button", { name: "Войти заново" })).toBeNull();
  });
});
