import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { activeProject, setActiveProject } from "../api/project";
import { ApiRequestError, type Api, type Me, type Project } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { existingSite, MySites, siteHost } from "./MySites";

vi.mock("./TeamOverview", () => ({
  TeamOverview: ({ projectId }: { projectId: string }) => <div>Обзор {projectId}</div>,
  TeamSettings: () => <div>Настройка общего сайта</div>,
}));

const own: Project = { id: "p1", name: "Первый", slug: "first", role: "owner", site_url: "https://example.ru", current: true, promotion: "enabled" };
const shared: Project = { id: "p2", name: "Общий", slug: "shared", role: "member", site_url: "https://shared.ru", current: false, promotion: "paused" };
const next: Project = { id: "p3", name: "Новый", slug: "new", role: "owner", site_url: "https://new.ru", current: false, promotion: "setup" };

function meOf(p: Project, support = false): Me {
  return {
    user: { id: "u", display_name: "Иван", yandex_login: null, email: null, yandex_linked: false },
    client: { id: p.id, name: p.name, slug: p.slug }, platform_role: "client", membership_role: p.role === "owner" ? "owner" : "member",
    admin_sections: [], connections: [], site: null, ...(support ? { support: { expires_at: "2026-12-20T12:00:00Z" } } : {}),
  };
}

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <MySites /> : null;
}

function CurrentPath() {
  return <span data-testid="path">{useLocation().pathname}</span>;
}

function mount(api: Partial<Api>, path = "/settings") {
  render(<ApiProvider api={api as Api}><SessionProvider><MemoryRouter initialEntries={[path]}><CurrentPath /><Ready /></MemoryRouter></SessionProvider></ApiProvider>);
}

function fixture(limit = 10, role: Me["platform_role"] = "client") {
  let current = own;
  let projects = [own, shared];
  return {
    me: vi.fn(async () => ({ ...meOf(current), platform_role: role, admin_sections: role === "admin" ? ["leads"] : [] })),
    listProjects: vi.fn(async () => ({ projects, current: current.id, limit })),
    selectProject: vi.fn(async (id: string) => { current = projects.find((p) => p.id === id)!; return current; }),
    createProject: vi.fn(async () => { projects = [...projects, next]; current = next; return next; }),
  };
}

beforeEach(() => setActiveProject(null));

describe("Мои сайты", () => {
  describe.each([
    ["client", "/"], ["admin", "/overview"], ["super_admin", "/overview"],
  ] as const)("переход из настроек для %s", (role, path) => {
    it("открывает обзор созданного сайта", async () => {
      const user = userEvent.setup();
      mount(fixture(10, role));
      await user.click(await screen.findByRole("button", { name: "Добавить сайт" }));
      await user.type(screen.getByLabelText("Название сайта или компании"), "Новый");
      await user.type(screen.getByLabelText("Адрес сайта"), "new.ru");
      await user.click(screen.getByRole("button", { name: "Создать сайт" }));
      await waitFor(() => expect(screen.getByTestId("path").textContent).toBe(path));
      expect(activeProject()).toBe("p3");
    });

    it("открывает обзор выбранного сайта", async () => {
      mount(fixture(10, role));
      const card = await screen.findByRole("article", { name: "Сайт shared.ru" });
      await userEvent.click(within(card).getByRole("button", { name: "Открыть обзор" }));
      await waitFor(() => expect(screen.getByTestId("path").textContent).toBe(path));
      expect(activeProject()).toBe("p2");
    });
  });

  it("показывает общий сайт первым и открывает его без смены проекта", async () => {
    const api = fixture();
    const team: Project = { ...next, role: "team_viewer", team_shared: true };
    api.listProjects.mockResolvedValueOnce({ projects: [own, shared, team], current: own.id, limit: 10 });
    mount(api, "/sites");
    const card = await screen.findByRole("article", { name: "Сайт new.ru" });
    expect(screen.getAllByRole("article")[0]).toBe(card);
    await userEvent.click(within(card).getByRole("button", { name: "Открыть обзор" }));
    expect(await screen.findByText("Обзор p3")).toBeTruthy();
    expect(api.selectProject).not.toHaveBeenCalled();
    expect(activeProject()).toBe("p1");
  });

  it("для первого адреса из списка открывает подключение без создания еще одного проекта", async () => {
    const api = fixture();
    api.listProjects.mockResolvedValueOnce({ projects: [{ ...own, site_url: null }], current: own.id, limit: 10 });
    mount(api, "/sites?add=1");
    const link = await screen.findByRole("link", { name: "Подключить сайт" });
    expect(link.getAttribute("href")).toBe("/connect?step=site&guided=1");
    expect(screen.queryByRole("button", { name: "Создать сайт" })).toBeNull();
    expect(api.createProject).not.toHaveBeenCalled();
  });

  it("открывает форму добавления по прямой ссылке", async () => {
    mount(fixture(), "/sites?add=1");
    expect(await screen.findByLabelText("Адрес сайта")).toBeTruthy();
  });

  it("сверяет домены без протокола, www и пути", () => {
    expect(siteHost("https://www.EXAMPLE.ru/path?q=1")).toBe("example.ru");
    expect(existingSite([own, shared], "www.shared.ru/other")).toBe(shared);
    expect(siteHost("ftp://example.ru")).toBeNull();
  });

  it("разделяет владельцев и участников и показывает предел сервера", async () => {
    mount(fixture(1));
    expect(await screen.findByText(/Своих сайтов: 1 из 1/)).toBeTruthy();
    expect(within(screen.getByRole("article", { name: "Сайт example.ru" })).getByText(/Продвижение подключено/)).toBeTruthy();
    const card = screen.getByRole("article", { name: "Сайт shared.ru" });
    expect(screen.getByRole("heading", { name: "Вы участник" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Вы владелец" })).toBeTruthy();
    expect(within(card).queryByText("Выбран")).toBeNull();
    expect(within(screen.getByRole("article", { name: "Сайт example.ru" })).getByText("Выбран")).toBeTruthy();
    expect(within(card).queryByText(/Работы приостановлены/)).toBeNull();
    expect((screen.getByRole("button", { name: "Добавить сайт" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("крупно адрес сайта; имя проекта только у двойников и там, где адреса нет", async () => {
    const api = fixture();
    const twins = [own, { ...next, site_url: "https://www.example.ru/blog" }, shared, { ...shared, id: "p4", name: "Без адреса", site_url: null }];
    api.listProjects.mockResolvedValueOnce({ projects: twins, current: own.id, limit: 10 });
    mount(api);
    const [first, second] = await screen.findAllByRole("article", { name: "Сайт example.ru" });
    expect(within(first).getByText(/Первый/)).toBeTruthy();
    expect(within(second).getByText(/Новый/)).toBeTruthy();
    expect(within(screen.getByRole("article", { name: "Сайт shared.ru" })).queryByText(/Общий/)).toBeNull();
    expect(within(screen.getByRole("article", { name: "Сайт Без адреса" })).getByText("Адрес не указан")).toBeTruthy();
  });

  it("кириллический адрес показан буквами, предел назван словами", async () => {
    const api = fixture();
    api.listProjects.mockResolvedValueOnce({ projects: [{ ...own, site_url: "https://xn--80atjc.xn--p1ai" }], current: own.id, limit: 1 });
    mount(api);
    expect(await screen.findByRole("article", { name: "Сайт окна.рф" })).toBeTruthy();
    expect(screen.getByText("Своих сайтов: 1 из 1. Больше добавить нельзя.")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Вы владелец" })).toBeNull();
  });

  it("создает сайт существующим методом и выбирает новую вкладку", async () => {
    const api = fixture();
    mount(api);
    await userEvent.click(await screen.findByRole("button", { name: "Добавить сайт" }));
    await userEvent.type(screen.getByLabelText("Название сайта или компании"), "Новый");
    await userEvent.type(screen.getByLabelText("Адрес сайта"), "new.ru");
    await userEvent.click(screen.getByRole("button", { name: "Создать сайт" }));
    await waitFor(() => expect(api.createProject).toHaveBeenCalledWith({ name: "Новый", site_url: "new.ru" }));
    await waitFor(() => expect(api.me).toHaveBeenCalledTimes(2));
    expect(api.selectProject).not.toHaveBeenCalled();
  });

  it("открывает карточку существующего сайта без создания дубля", async () => {
    const api = fixture();
    mount(api);
    await userEvent.click(await screen.findByRole("button", { name: "Добавить сайт" }));
    await userEvent.type(screen.getByLabelText("Название сайта или компании"), "Дубль");
    await userEvent.type(screen.getByLabelText("Адрес сайта"), "https://www.shared.ru/path");
    await userEvent.click(screen.getByRole("button", { name: "Создать сайт" }));
    await userEvent.click(screen.getByRole("button", { name: "Открыть карточку сайта" }));
    await waitFor(() => expect(api.selectProject).toHaveBeenCalledWith("p2"));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("article", { name: "Сайт shared.ru" })));
    expect(api.createProject).not.toHaveBeenCalled();
  });

  it("обрабатывает конфликт сервера и повторно получает список", async () => {
    const api = fixture();
    api.createProject.mockRejectedValueOnce(new ApiRequestError("project_exists", 409));
    mount(api);
    await userEvent.click(await screen.findByRole("button", { name: "Добавить сайт" }));
    await userEvent.type(screen.getByLabelText("Название сайта или компании"), "Новый");
    await userEvent.type(screen.getByLabelText("Адрес сайта"), "new.ru");
    await userEvent.click(screen.getByRole("button", { name: "Создать сайт" }));
    expect((await screen.findByRole("alert")).textContent).toContain("зарезервирован для перехода");
    expect(api.listProjects).toHaveBeenCalledTimes(2);
  });

  it("переключает выбранный сайт через сессию и сохраняет выбор вкладки", async () => {
    const api = fixture();
    mount(api);
    const card = await screen.findByRole("article", { name: "Сайт shared.ru" });
    await userEvent.click(within(card).getByRole("button", { name: "Открыть обзор" }));
    await waitFor(() => expect(api.selectProject).toHaveBeenCalledWith("p2"));
    await waitFor(() => expect(activeProject()).toBe("p2"));
    expect(api.createProject).not.toHaveBeenCalled();
  });

  it("показывает отсутствие данных о продвижении без предположений", async () => {
    const api = fixture();
    api.listProjects.mockResolvedValueOnce({ projects: [{ ...own, promotion: undefined }, shared], current: own.id, limit: 10 });
    mount(api);
    expect(await screen.findByText(/Нет данных о продвижении/)).toBeTruthy();
  });

  it("скрывает список и не запрашивает проекты в режиме поддержки", async () => {
    const api = { me: vi.fn(async () => meOf(own, true)), listProjects: vi.fn() };
    mount(api);
    await waitFor(() => expect(api.me).toHaveBeenCalled());
    expect(screen.queryByRole("heading", { name: "Мои сайты" })).toBeNull();
    expect(api.listProjects).not.toHaveBeenCalled();
  });
});

