import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { setActiveProject } from "../api/project";
import { ApiRequestError, type Api, type Me, type Project, type TeamSite } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { TeamOverview, TeamSettings } from "./TeamOverview";

const site: TeamSite = {
  id: "t1", name: "Рабочий", site_url: "https://work.example", published_articles: 1,
  articles: [
    { id: "a1", title: "Вышедшая", status: "published", publish_at: "2026-12-01T10:00:00Z" },
    { id: "a2", title: "Снятая", status: "withdrawn", publish_at: null },
    { id: "a3", title: "На согласовании", status: "in_review", publish_at: null },
  ],
  metrics: { visits_28d: null, visits_trend: [] },
};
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
const returnToTab = () => act(async () => { document.dispatchEvent(new Event("visibilitychange")); });

beforeEach(() => setActiveProject(null));

describe("общий сайт команды", () => {
  it("снятая статья не входит ни в черновики, ни в вышедшие", async () => {
    mount(<TeamOverview projectId="t1" />, { teamOverview: vi.fn(async () => site) });
    expect((await screen.findByText("Черновики")).closest(".kpi")?.textContent).toContain("1");
    expect(screen.getByText("Снята с выпуска")).toBeTruthy();
  });

  it("возврат на вкладку проверяет доступ и сохраняет открытую статью, отзыв ее скрывает", async () => {
    const teamOverview = vi.fn(async () => site);
    mount(<TeamOverview projectId="t1" />, { teamOverview, teamArticle: vi.fn(async () => ({ ...site.articles[0], text: "Текст статьи" })) });
    await userEvent.click(await screen.findByRole("button", { name: /Вышедшая/ }));
    await screen.findByText("Текст статьи");
    await returnToTab();
    await waitFor(() => expect(teamOverview).toHaveBeenCalledTimes(2));
    expect(screen.getByText("Текст статьи")).toBeTruthy();
    teamOverview.mockRejectedValueOnce(new ApiRequestError("project_not_found", 404));
    await returnToTab();
    expect((await screen.findByRole("alert")).textContent).toBe("Общий сайт недоступен.");
    expect(screen.queryByText("Текст статьи")).toBeNull();
  });

  it("сбой связи отличается от отказа: есть повтор, после него открыта та же статья", async () => {
    const teamOverview = vi.fn(async () => site);
    mount(<TeamOverview projectId="t1" />, { teamOverview, teamArticle: vi.fn(async () => ({ ...site.articles[0], text: "Текст статьи" })) });
    await userEvent.click(await screen.findByRole("button", { name: /Вышедшая/ }));
    await screen.findByText("Текст статьи");
    teamOverview.mockRejectedValueOnce(new Error("network"));
    await returnToTab();
    await screen.findByText("Не удалось загрузить общий сайт");
    expect(screen.queryByText("Текст статьи")).toBeNull();
    expect(screen.queryByText("Общий сайт недоступен.")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Повторить" }));
    expect(await screen.findByText("Текст статьи")).toBeTruthy();
  });
});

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

  it("без приложения ведет в «Защиту входа», а не на новый вход", async () => {
    await save({ setTeamProject: vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403)) }, "off");
    expect((await screen.findByRole("link", { name: "«Защита входа»" })).getAttribute("href")).toBe("/admin/security");
    expect(screen.queryByRole("button", { name: "Войти заново" })).toBeNull();
  });
});
