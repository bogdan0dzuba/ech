import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { normalizePackageView } from "../api/client";
import { ApiProvider } from "../api/context";
import { activeProject, setActiveProject } from "../api/project";
import { ApiRequestError, type Api, type Me, type Project, type SiteConnection, type SiteSummary } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { existingSite } from "./AddSite";
import { MySites, SitesScreen } from "./MySites";
import { siteStep } from "./siteNext";
import { siteHost } from "./siteSearch";

vi.mock("./TeamSettings", () => ({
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
  const { pathname, hash } = useLocation();
  return <span data-testid="path">{pathname + hash}</span>;
}

function mount(api: Partial<Api>, path = "/settings") {
  render(<ApiProvider api={api as Api}><SessionProvider><MemoryRouter initialEntries={[path]}><CurrentPath /><Ready /></MemoryRouter></SessionProvider></ApiProvider>);
}

const summaryOf = (p: Project): SiteSummary => ({
  id: p.id, group: "run", next: { code: "ok" }, services: { site: "on", yandex: "on", google: "off", telegram: "off", vk: "off" },
  package: null, visits: null, report: null,
} as unknown as SiteSummary);
const p2sum = summaryOf(shared);
const p3sum = summaryOf(next);

function fixture(limit = 10, role: Me["platform_role"] = "client") {
  let current = own;
  let projects = [own, shared];
  return {
    me: vi.fn(async () => ({ ...meOf(current), platform_role: role, admin_sections: role === "admin" ? ["leads"] : [] })),
    listProjects: vi.fn(async () => ({ projects, current: current.id, limit })),
    selectProject: vi.fn(async (id: string) => { current = projects.find((p) => p.id === id)!; return current; }),
    sitesOverview: vi.fn(async (): Promise<SiteSummary[]> => []),
    createProject: vi.fn(async () => { projects = [...projects, next]; current = next; return next; }),
  };
}

beforeEach(() => setActiveProject(null));

describe("Мои сайты", () => {
  it.each(["admin", "super_admin"] as const)("%s: пустой проект, созданный при входе, не показан и не посчитан (Issue #1206)", async (role) => {
    const empty: Project = { ...own, id: "p0", name: "Пустой", site_url: null, promotion: "setup", current: true };
    const api = fixture(3, role);
    api.listProjects.mockResolvedValue({ projects: [empty, { ...own, current: false }, { ...own, id: "p5", name: "Второй", site_url: "https://second.example", current: false }], current: "p0", limit: 3 });
    mount(api);
    expect(await screen.findByText(/Своих сайтов: 2 из 2\. Больше добавить нельзя/)).toBeTruthy();
    expect(screen.queryByText("Пустой")).toBeNull();
    expect(await screen.findByText("Все 2")).toBeTruthy();
  });

  it("сотруднику виден проект без адреса, если в нем есть тариф или он общий", async () => {
    const api = fixture(10, "admin");
    api.listProjects.mockResolvedValue({ projects: [{ ...own, name: "С тарифом", site_url: null, promotion: "enabled" }, { ...own, id: "p7", name: "Без строгого режима", site_url: null, promotion: undefined, has_package: true }, { ...own, id: "p8", name: "Бесплатный тариф", site_url: null, promotion: "setup", has_package: true }, { ...own, id: "p9", name: "Лишний", site_url: null, promotion: undefined }, { ...own, id: "p6", name: "Общий", site_url: null, promotion: "setup", team_shared: true }], current: own.id, limit: 10 });
    mount(api);
    expect(await screen.findByText("С тарифом")).toBeTruthy();
    expect(screen.getByText("Без строгого режима")).toBeTruthy();
    expect(screen.getByText("Бесплатный тариф")).toBeTruthy();
    expect(screen.queryByText("Лишний")).toBeNull();
    expect(screen.getByText("Общий")).toBeTruthy();
  });

  it("клиенту его проект без адреса виден: это его будущий сайт", async () => {
    const api = fixture();
    api.listProjects.mockResolvedValue({ projects: [{ ...own, name: "Пустой", site_url: null, promotion: "setup" }, { ...shared, site_url: "https://b.example" }], current: own.id, limit: 10 });
    mount(api);
    expect(await screen.findByText("Пустой")).toBeTruthy();
    expect(screen.getByText(/Своих сайтов: 1 из 10/)).toBeTruthy();
  });

  it("пока сайт создается, человек открыл другой экран: поздний ответ его не уводит (№1206)", async () => {
    let open!: () => void;
    const slow = new Promise<void>((r) => (open = r));
    const api = fixture();
    const create = api.createProject.getMockImplementation()!;
    api.createProject.mockImplementation(async () => { await slow; return create(); });
    function Away() {
      const go = useNavigate();
      return <button onClick={() => go("/help")}>уйти</button>;
    }
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter initialEntries={["/sites"]}><CurrentPath /><Away /><Ready /></MemoryRouter></SessionProvider></ApiProvider>);
    await userEvent.click(await screen.findByRole("button", { name: "Добавить сайт" }));
    await userEvent.type(screen.getByLabelText("Адрес сайта"), "new.ru");
    await userEvent.click(screen.getByRole("button", { name: "Создать сайт" }));
    await userEvent.click(screen.getByRole("button", { name: "уйти" }));
    open();
    await waitFor(() => expect(activeProject()).toBe("p3"));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getByTestId("path").textContent).toBe("/help");
  });

  describe.each([
    ["client", "/", "/"], ["admin", "/overview", "/connect#access-invite"], ["super_admin", "/overview", "/connect#access-invite"],
  ] as const)("переход из настроек для %s", (role, path, created) => {
    it("после добавления: клиент на обзоре, сотрудник сразу просит доступы", async () => {
      const user = userEvent.setup();
      mount(fixture(10, role));
      await user.click(await screen.findByRole("button", { name: "Добавить сайт" }));
      await user.type(screen.getByLabelText("Адрес сайта"), "new.ru");
      await user.click(screen.getByRole("button", { name: "Создать сайт" }));
      await waitFor(() => expect(screen.getByTestId("path").textContent).toBe(created));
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

  it("общий сайт стоит среди «Наших» и открывает обычный кабинет", async () => {
    const api = fixture(10, "admin");
    const team: Project = { ...next, role: "team_viewer", team_shared: true };
    api.selectProject.mockResolvedValue(team);
    api.me.mockImplementation(async () => ({ ...meOf(api.selectProject.mock.calls.length ? team : own), platform_role: "admin", admin_sections: ["leads"] }));
    api.listProjects.mockResolvedValue({ projects: [own, shared, team], current: own.id, limit: 10 });
    mount(api, "/sites");
    const card = await screen.findByRole("article", { name: "Сайт new.ru" });
    expect(card.closest(".stack")!.contains(screen.getByRole("heading", { name: "Наши сайты" }))).toBe(true);
    await userEvent.click(within(card).getByRole("button", { name: "Открыть обзор" }));
    await waitFor(() => expect(screen.getByTestId("path").textContent).toBe("/overview"));
    expect(api.selectProject).toHaveBeenCalledWith("p3");
    expect(activeProject()).toBe("p3");
  });

  it("сайт другого администратора: видно состояние и кто ведет, кабинет открывается обычный", async () => {
    const api = fixture(10, "admin");
    const led: Project = { ...next, role: "team_viewer", lead: "Анна" };
    api.selectProject.mockResolvedValue(led);
    api.me.mockImplementation(async () => ({ ...meOf(api.selectProject.mock.calls.length ? led : own), platform_role: "admin", admin_sections: ["leads"] }));
    api.listProjects.mockResolvedValue({ projects: [own, led], current: own.id, limit: 10 });
    api.sitesOverview.mockResolvedValue([{ ...p3sum, group: "act", next: { code: "ask_access", who: "me", reason: null, count: null, date: null }, services: { ...p3sum.services, yandex: "act" } }]);
    mount(api, "/sites");
    expect(await screen.findByRole("heading", { name: "Сайты клиентов" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Наши сайты" })).toBeNull();
    const card = screen.getByRole("article", { name: "Сайт new.ru" });
    expect(await within(card).findByText("Нет доступа к Яндексу")).toBeTruthy();
    expect(within(card).getByText("Ведет Анна")).toBeTruthy();
    expect(within(card).getAllByRole("button").map((b) => b.textContent)).toEqual(["new.ru", "Открыть обзор"]);
    expect(screen.queryByRole("radio", { name: /Нужно действие/ }) ?? screen.queryByRole("button", { name: /Нужно действие/ })).toBeNull(); // чужое дело не в счет
    await userEvent.click(within(card).getByRole("button", { name: "Открыть обзор" }));
    await waitFor(() => expect(screen.getByTestId("path").textContent).toBe("/overview"));
    expect(api.selectProject).toHaveBeenCalledWith("p3");
    expect(activeProject()).toBe("p3");
  });

  it("команде клиенты, наши и тестовые сайты стоят отдельно; тестовые свернуты, в дела не идут, поиск их находит", async () => {
    const api = fixture(10, "admin");
    const site = (id: string, over: Partial<Project> = {}): Project => ({ ...own, id, name: id, site_url: `https://${id}.example`, current: false, ...over });
    const all = [site("team", { role: "team_viewer", team_shared: true }), site("mine", { current: true }), site("inner", { internal: true }), site("probe", { test: true, internal: true, hidden: true }),
      site("led", { role: "team_viewer", lead: "Анна" }), site("guest", { role: "member" }), site("more")];
    api.listProjects.mockResolvedValue({ projects: all, current: "mine", limit: 10 });
    api.sitesOverview.mockResolvedValue(all.map((p) => ({ ...summaryOf(p), group: p.id === "probe" ? "act" : "run" }) as SiteSummary));
    mount(api, "/sites");
    const names = (heading: string) => within(screen.getByRole("heading", { name: heading }).closest(".stack, details") as HTMLElement).getAllByRole("article", { hidden: true }).map((x) => x.getAttribute("aria-label"));
    await screen.findByRole("heading", { name: "Сайты клиентов" });
    expect(names("Сайты клиентов")).toEqual(["Сайт mine.example", "Сайт led.example", "Сайт guest.example", "Сайт more.example"]);
    expect(names("Наши сайты")).toEqual(["Сайт team.example", "Сайт inner.example"]);
    expect(names("Тестовые")).toEqual(["Сайт probe.example"]);
    const tests = screen.getByRole("heading", { name: "Тестовые" }).closest("details")!;
    expect(tests.open).toBe(false);
    expect(within(tests).getByText("Тест")).toBeTruthy();
    expect(screen.getAllByText("Скрыт").map((x) => tests.contains(x))).toEqual([true]);
    expect(screen.queryByRole("button", { name: /Нужно действие/ })).toBeNull();
    await userEvent.type(screen.getByRole("searchbox", { name: "Найти сайт" }), "probe");
    expect(tests.open).toBe(true);
  });

  it("внутренний сайт компании не попадает в «Нужно действие» у того, кто его не ведет", async () => {
    const api = fixture(10, "admin");
    const inner: Project = { ...next, role: "team_viewer", team_shared: true };
    api.listProjects.mockResolvedValue({ projects: [inner, own], current: own.id, limit: 10 });
    api.sitesOverview.mockResolvedValue([{ ...p3sum, group: "act", next: { code: "ask_access", who: "me", reason: null, count: null, date: null }, services: { ...p3sum.services, yandex: "act" } }]);
    mount(api, "/sites");
    const card = await screen.findByRole("article", { name: "Сайт new.ru" });
    expect(await within(card).findByText("Нет доступа к Яндексу")).toBeTruthy();
    expect(screen.queryByRole("radio", { name: /Нужно действие/ }) ?? screen.queryByRole("button", { name: /Нужно действие/ })).toBeNull();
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
    await userEvent.type(screen.getByLabelText("Адрес сайта"), "new.ru");
    await userEvent.click(screen.getByRole("button", { name: "Создать сайт" }));
    await waitFor(() => expect(api.createProject).toHaveBeenCalledWith({ name: "new.ru", site_url: "new.ru" }));
    await waitFor(() => expect(api.me).toHaveBeenCalledTimes(2));
    expect(api.selectProject).not.toHaveBeenCalled();
  });

  it.each(["client", "admin"] as const)("открывает карточку существующего сайта без создания дубля: роль %s", async (role) => {
    const api = fixture(10, role);
    api.sitesOverview.mockImplementation(() => new Promise((r) => setTimeout(() => r([]), 30))); // сводка медленнее списка
    mount(api);
    await userEvent.click(await screen.findByRole("button", { name: "Добавить сайт" }));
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
    await userEvent.type(screen.getByLabelText("Адрес сайта"), "new.ru");
    await userEvent.click(screen.getByRole("button", { name: "Создать сайт" }));
    expect((await screen.findByRole("alert")).textContent).toContain("зарезервирован для перехода");
    expect(api.listProjects).toHaveBeenCalledTimes(2);
  });

  it("адрес сайта коллеги: решает сервер, чужую карточку не предлагаем (Issue #1316)", async () => {
    const api = fixture(10, "admin");
    const led: Project = { ...next, role: "team_viewer", lead: "Анна" };
    api.listProjects.mockResolvedValue({ projects: [own, led], current: own.id, limit: 10 });
    api.createProject.mockRejectedValueOnce(new ApiRequestError("project_exists", 409));
    mount(api);
    await userEvent.click(await screen.findByRole("button", { name: "Добавить сайт" }));
    await userEvent.type(screen.getByLabelText("Адрес сайта"), "new.ru");
    await userEvent.click(screen.getByRole("button", { name: "Создать сайт" }));
    expect((await screen.findByRole("alert")).textContent).toContain("зарезервирован для перехода");
    expect(api.createProject).toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Открыть карточку сайта" })).toBeNull();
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

  const site = (id: string, group: SiteSummary["group"], code: string, more: Partial<SiteSummary["next"]> = {}): SiteSummary => ({
    id, group, next: { code, who: "me", reason: null, count: null, date: null, ...more }, package: null, visits: null, report: null,
    services: { yandex: "act", google: "off", site: "on", telegram: "off", vk: "off", threads: "off" },
    articles: { published: 0, in_review: 0 },
  });

  it("показывает, что мешает сайту, и ведет одной кнопкой в нужное место этого сайта", async () => {
    const api = fixture(10, "admin");
    const mine: Project = { ...shared, role: "owner" };
    api.listProjects.mockResolvedValueOnce({ projects: [own, mine], current: own.id, limit: 10 });
    api.sitesOverview.mockResolvedValueOnce([site("p1", "run", "ok"), site("p2", "act", "pick_counter")]);
    mount(api, "/sites");
    const card = await screen.findByRole("article", { name: "Сайт shared.ru" });
    expect(await within(card).findByText("Не выбран счетчик Метрики")).toBeTruthy();
    expect(within(card).queryByText("Работы приостановлены")).toBeNull();
    await userEvent.click(within(card).getByRole("button", { name: "Выбрать счетчик" }));
    await waitFor(() => expect(screen.getByTestId("path").textContent).toBe("/connect"));
    expect(activeProject()).toBe("p2");
  });

  it.each(["admin", "client"] as const)("строки не меняются местами под рукой: роль %s", async (role) => {
    const api = fixture(10, role);
    api.listProjects.mockResolvedValue({ projects: [own, { ...shared, role: "owner" }], current: own.id, limit: 10 });
    let answer!: (rows: SiteSummary[]) => void;
    api.sitesOverview.mockReturnValueOnce(new Promise<SiteSummary[]>((r) => { answer = r; }));
    mount(api, "/sites");
    await screen.findByText(/Своих сайтов/);
    const names = () => screen.queryAllByRole("article").map((x) => x.getAttribute("aria-label"));
    const before = names();
    // сотруднику порядок задает сводка, поэтому до нее строк нет; у клиента порядок прежний и строки видны сразу
    expect(before.length).toBe(role === "admin" ? 0 : 2);
    expect(screen.queryByText("Проверяем, где нужно действие…") !== null).toBe(role === "admin");
    answer([site("p1", "run", "ok"), site("p2", "act", "pick_counter")]);
    await screen.findByText("Не выбран счетчик Метрики");
    expect(names()).toEqual(role === "admin" ? [...names()].sort((a) => (a === "Сайт shared.ru" ? -1 : 1)) : before);
    expect(names().length).toBe(2);
    expect(screen.queryByText("Проверяем, где нужно действие…")).toBeNull();
  });

  it("состояние сервиса это кнопка к его подключению на этом сайте", async () => {
    const api = fixture(10, "admin");
    api.listProjects.mockResolvedValueOnce({ projects: [own, { ...shared, role: "owner" }], current: own.id, limit: 10 });
    api.sitesOverview.mockResolvedValueOnce([site("p2", "run", "ok")]);
    mount(api, "/sites");
    const card = await screen.findByRole("article", { name: "Сайт shared.ru" });
    await userEvent.click(await within(card).findByRole("button", { name: "Яндекс: нужно действие" }));
    await waitFor(() => expect(screen.getByTestId("path").textContent).toBe("/connect"));
    expect(activeProject()).toBe("p2");
  });

  it("по нажатию видно, что именно подключено, вкладка на сайт не переключается", async () => {
    const api = fixture(10, "admin");
    api.listProjects.mockResolvedValueOnce({ projects: [own, { ...shared, role: "owner" }], current: own.id, limit: 10 });
    const base = site("p2", "run", "ok");
    api.sitesOverview.mockResolvedValueOnce([{ ...base, services: { ...base.services, google: "act" } }]);
    const link = (key: SiteConnection["key"], state: SiteConnection["state"], more: Partial<SiteConnection> = {}): SiteConnection => ({ key, state, name: null, kind: null, checked_at: null, checked: null, note: null, optional: false, url: null, autopost: null, ...more });
    const siteConnections = vi.fn().mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue([
      link("metrika", "on", { name: "10000001", checked: "data", checked_at: "2026-12-21T09:00:00Z" }),
      link("webmaster", "on", { name: "xn--80atjc.xn--p1ai", note: "stale", checked: "data", checked_at: "2026-12-01T09:00:00Z" }), link("gsc", "on", { name: "shared.ru" }), link("ga4", "off", { optional: true }), link("site", "on", { kind: "wordpress", url: "https://shared.ru/blog/" }), link("telegram", "off"), link("vk", "off"), link("notify", "off", { optional: true }),
    ]);
    mount({ ...api, siteConnections } as typeof api, "/sites");
    const card = await screen.findByRole("article", { name: "Сайт shared.ru" });
    const open = await within(card).findByRole("button", { name: "Подключения shared.ru: Работает 1 из 5, не подключено: Telegram, ВКонтакте" });
    await userEvent.click(open);
    expect(await within(card).findByRole("alert")).toBeTruthy();
    await userEvent.click(open);
    await userEvent.click(open);
    const list = await within(card).findByRole("region", { name: "Подключения shared.ru" });
    await within(list).findByText(/^счетчик 10000001/);
    expect(within(list).getAllByRole("listitem").map((x) => x.textContent)).toEqual([
      "✓Яндекс Метрикасчетчик 10000001, данные получены 21.12.2026ПодключеноОткрыть", "✓Яндекс Вебмастерокна.рф, данные не обновлялись с 01.12.2026ПодключеноОткрыть",
      "✓Google Search Consoleshared.ruПодключеноОткрыть", "Google Analytics 4необязательноНе подключеноПодключить",
      "✓Публикация статейshared.ru/blog, WordPressПодключеноОткрыть", "Telegram-каналНе подключеноПодключить", "Сообщество ВКонтактеНе подключеноПодключить", "Уведомления в TelegramнеобязательноНе подключеноПодключить",
    ]);
    expect(within(list).getByRole("link", { name: "Публикация статей: shared.ru/blog, в новой вкладке" }).getAttribute("href")).toBe("https://shared.ru/blog/");
    expect(siteConnections).toHaveBeenLastCalledWith("p2");
    expect(activeProject()).not.toBe("p2");
    await userEvent.click(within(list).getByRole("button", { name: "Подключить: Telegram-канал" }));
    await waitFor(() => expect(screen.getByTestId("path").textContent).toBe("/connect#telegram"));
    expect(activeProject()).toBe("p2");
  });

  it("участнику список показан без кнопок действия", async () => {
    const api = fixture();
    api.listProjects.mockResolvedValueOnce({ projects: [own, shared], current: own.id, limit: 10 });
    api.sitesOverview.mockResolvedValueOnce([site("p2", "run", "ok")]);
    const siteConnections = vi.fn().mockResolvedValue([{ key: "telegram", state: "off", name: null, kind: null, checked_at: null, checked: null, note: null, optional: false }]);
    mount({ ...api, siteConnections } as typeof api, "/sites");
    const card = await screen.findByRole("article", { name: "Сайт shared.ru" });
    await userEvent.click(await within(card).findByRole("button", { name: /^Подключения shared\.ru/ }));
    expect(await within(card).findByText("Telegram-канал")).toBeTruthy();
    expect(within(card).queryByRole("button", { name: /^Подключить/ })).toBeNull();
  });

  it.each([
    [{ auto: true, sent_at: "2026-12-21T07:00:00Z", problem: null }, "бот отправил 21.12.2026"],
    [{ auto: false, sent_at: "2026-12-14T07:00:00Z", problem: null }, "бот отправил 14.12.2026, сам не приходит"],
    [{ auto: true, sent_at: null, problem: null }, "бот еще не отправлял"],
    [{ auto: true, sent_at: "2026-12-14T07:00:00Z", problem: "failed" }, "бот отправил 14.12.2026, последняя отправка не прошла"],
    [{ auto: false, sent_at: null, problem: "unknown" }, "отправка не подтверждена, проверьте чат, сам не приходит"],
  ] as const)("последний отчет бота: %o", async (report, text) => {
    const api = fixture(10, "admin");
    api.sitesOverview.mockResolvedValueOnce([{ ...site("p1", "run", "ok"), report }]);
    mount(api, "/sites");
    expect(await within(await screen.findByRole("article", { name: "Сайт example.ru" })).findByText(text)).toBeTruthy();
  });

  it("группу для отчета подключают из строки: у своего сайта без отчета, сводка после этого перечитывается", async () => {
    const api = fixture(10, "admin");
    api.listProjects.mockResolvedValue({ projects: [own, { ...shared, role: "member" }], current: own.id, limit: 10 });
    const off = { auto: false, sent_at: null, problem: null };
    api.sitesOverview.mockResolvedValueOnce([{ ...site("p1", "run", "ok"), report: off }, { ...site("p2", "run", "ok"), report: off }])
      .mockResolvedValue([{ ...site("p1", "run", "ok"), report: { ...off, auto: true } }, { ...site("p2", "run", "ok"), report: off }]);
    const chats = [{ id: "c1", type: "group" as const, title: "Клиент", weekly: true, state: "active" as const, sent: null }];
    const siteReport = vi.fn(async () => ({ week_start: null, week_end: null, lines: [], waiting: "waiting", bot: true, chats }));
    Object.assign(api, { siteReport, disconnectReportChat: vi.fn(async () => {}) });
    mount(api, "/sites");
    const card = await screen.findByRole("article", { name: "Сайт example.ru" });
    expect(within(screen.getByRole("article", { name: "Сайт shared.ru" })).queryByRole("button", { name: /Подключить группу/ })).toBeNull();
    await userEvent.click(within(card).getByRole("button", { name: "Подключить группу Telegram для отчета example.ru" }));
    await userEvent.click(await within(card).findByRole("button", { name: "Отвязать: Группа «Клиент»" }));
    await userEvent.click(within(card).getByRole("button", { name: "Да, отвязать" }));
    expect(await within(card).findByText("бот еще не отправлял")).toBeTruthy();
    expect(siteReport).toHaveBeenCalledWith("p1");
  });

  it("отчет закрыли, бота добавили позже: возврат в окно перечитывает сводку, без выданной ссылки нет", async () => {
    const api = fixture(10, "admin");
    const off = { auto: false, sent_at: null, problem: null };
    api.sitesOverview.mockResolvedValueOnce([{ ...site("p1", "run", "ok"), report: off }]).mockResolvedValue([{ ...site("p1", "run", "ok"), report: { ...off, auto: true } }]);
    Object.assign(api, {
      siteReport: vi.fn(async () => ({ week_start: null, week_end: null, lines: [], waiting: "waiting", bot: true, chats: [] })),
      connectReportGroup: vi.fn(async () => ({ id: "l1", link: "https://t.me/b?startgroup=c", expires_at: "2099-01-01T00:00:00Z" })),
    });
    mount(api, "/sites");
    const card = await screen.findByRole("article", { name: "Сайт example.ru" });
    const offer = await within(card).findByRole("button", { name: /Подключить группу Telegram/ });
    window.dispatchEvent(new Event("focus"));
    expect(api.sitesOverview).toHaveBeenCalledTimes(1);
    await userEvent.click(offer);
    await userEvent.click(await within(card).findByRole("button", { name: "Подключить группу" }));
    await within(card).findByRole("link", { name: "Добавить бота в группу" });
    await userEvent.click(within(card).getByRole("button", { name: "Закрыть" }));
    window.dispatchEvent(new Event("focus"));
    expect(await within(card).findByText("бот еще не отправлял")).toBeTruthy();
  });

  it("клиенту в его списке вместо кнопки прежнее пояснение", async () => {
    const api = fixture();
    api.sitesOverview.mockResolvedValueOnce([{ ...site("p1", "run", "ok"), report: { auto: false, sent_at: null, problem: null } }]);
    mount(api, "/sites");
    expect(await screen.findByText("автоотчет не включен")).toBeTruthy();
  });

  it("показывает тариф, визиты и собирает работающее в одну строку", async () => {
    const api = fixture(10, "admin");
    const base = site("p2", "act", "renew_package");
    api.listProjects.mockResolvedValueOnce({ projects: [own, { ...shared, role: "owner" }], current: own.id, limit: 10 });
    api.sitesOverview.mockResolvedValueOnce([site("p1", "run", "ok"), {
      ...base, services: { yandex: "on", google: "act", site: "on", telegram: "off", vk: "off", threads: "off" },
      package: { title: "Старт", kind: "paid", started_on: "2026-10-01", ends_on: "2026-12-27", days_left: 6, renew: true },
      visits: { week_start: "2026-12-14", count: 312, before: 300, pct: 4 },
    }]);
    mount(api, "/sites");
    const card = await screen.findByRole("article", { name: "Сайт shared.ru" });
    await within(card).findByText(/^Тариф скоро закончится/);
    expect(card.textContent).toContain("Старт до 27.12.2026, осталось 6 дн.");
    expect(card.textContent).toContain("Визиты за неделю, без роботов: 312 +4%");
    expect(within(card).getByText("Работает 2 из 5, не подключено: Telegram, ВКонтакте")).toBeTruthy();
    expect(within(card).queryByRole("button", { name: /Яндекс/ })).toBeNull();
    expect(within(card).getByRole("button", { name: "Google: нужно действие" })).toBeTruthy();
    const empty = screen.getByRole("article", { name: "Сайт example.ru" });
    expect(empty.textContent).toContain("Тариф: не назначен");
    expect(empty.textContent).toContain("Визиты за неделю, без роботов: нет данных");
    await userEvent.click(within(card).getByRole("button", { name: "shared.ru" }));
    await waitFor(() => expect(activeProject()).toBe("p2"));
  });

  it("тариф назначают под строкой: виден сразу, строка не уходит из-под руки до закрытия окна", async () => {
    const api = fixture(10, "admin");
    api.me = vi.fn(async () => ({ ...meOf(own), platform_role: "admin" as const, admin_sections: ["clients", "finance"] }));
    api.listProjects.mockResolvedValue({ projects: [own, { ...shared, role: "owner" }], current: own.id, limit: 10 });
    const before = [site("p1", "run", "ok"), site("p2", "act", "no_package")];
    const pack = { title: "Старт", kind: "paid" as const, started_on: "2026-12-25", ends_on: "2027-03-24", days_left: 90, renew: false };
    api.sitesOverview.mockResolvedValueOnce(before).mockResolvedValue([before[0], { ...site("p2", "run", "ok"), package: pack }]);
    const plans = [{ id: "s", title: "Старт", articles_per_month: 10, term_months: 3, price_minor: null, active: true }];
    const none = normalizePackageView({ plans });
    const assignClientPackage = vi.fn().mockResolvedValue(normalizePackageView({ plans, ends_on: pack.ends_on, package: { id: "k", title: "Старт", articles_per_month: 10, term_months: 3, started_on: pack.started_on, opening_balance: 0, closed: false, closed_reason: null, plan_id: "s" } }));
    const pay = { getReceipts: vi.fn().mockRejectedValue(new ApiRequestError("account_not_chosen", 409)), getPaymentClient: vi.fn().mockRejectedValue(new ApiRequestError("not_found", 404)) };
    mount({ ...api, ...pay, getClientPackage: vi.fn().mockResolvedValue(none), assignClientPackage } as unknown as Partial<Api>, "/admin/clients");
    const names = () => screen.getAllByRole("article").map((a) => a.getAttribute("aria-label"));
    const row = await screen.findByRole("article", { name: "Сайт shared.ru" });
    // оба места строки открывают одно окно, а не уводят в карточку
    await userEvent.click(await within(row).findByRole("button", { name: "Назначить" }));
    expect(screen.getByTestId("path").textContent).toBe("/admin/clients");
    expect(within(row).getByRole("button", { name: "Тариф shared.ru: не назначен" }).getAttribute("aria-expanded")).toBe("true");
    await userEvent.click(within(await within(row).findByRole("region", { name: "Тариф: shared.ru" })).getByRole("button", { name: "Назначить" }));
    expect(assignClientPackage).toHaveBeenCalledWith("p2", expect.objectContaining({ plan_id: "s" }));
    expect(await within(row).findByRole("button", { name: "Тариф shared.ru: Старт, до 24.03.2027" })).toBeTruthy();
    expect(within(row).queryByText("Тариф не назначен")).toBeNull();
    expect(screen.getByTestId("path").textContent).toBe("/admin/clients"); // со списка не увели
    expect(names()[0]).toBe("Сайт shared.ru");
    await userEvent.click(within(row).getByRole("button", { name: "Закрыть" }));
    await waitFor(() => expect(names()[0]).toBe("Сайт example.ru")); // теперь порядок по новой сводке
  });

  it("окно тарифа закрыли до ответа сервера: строка все равно обновляется", async () => {
    const api = fixture(10, "admin");
    api.me = vi.fn(async () => ({ ...meOf(own), platform_role: "admin" as const, admin_sections: ["clients", "finance"] }));
    api.listProjects.mockResolvedValue({ projects: [own, { ...shared, role: "owner" }], current: own.id, limit: 10 });
    const plans = [{ id: "s", title: "Старт", articles_per_month: 10, term_months: 3, price_minor: null, active: true }];
    const none = normalizePackageView({ plans });
    let answer: (v: unknown) => void = () => {};
    const assignClientPackage = vi.fn(() => new Promise((r) => { answer = r; }));
    api.sitesOverview.mockResolvedValue([site("p1", "run", "ok"), site("p2", "act", "no_package")]);
    mount({ ...api, getClientPackage: vi.fn().mockResolvedValue(none), assignClientPackage } as unknown as Partial<Api>, "/admin/clients");
    const row = await screen.findByRole("article", { name: "Сайт shared.ru" });
    await userEvent.click(await within(row).findByRole("button", { name: "Тариф shared.ru: не назначен" }));
    const box = within(await within(row).findByRole("region", { name: "Тариф: shared.ru" }));
    await userEvent.click(box.getByRole("button", { name: "Назначить" }));
    await waitFor(() => expect(assignClientPackage).toHaveBeenCalled());
    await userEvent.click(box.getByRole("button", { name: "Закрыть" }));
    api.sitesOverview.mockResolvedValue([site("p1", "run", "ok"), { ...site("p2", "run", "ok"), package: { title: "Старт", kind: "paid" as const, started_on: "2026-12-25", ends_on: "2027-03-24", days_left: 90, renew: false } }]);
    answer(none);
    expect(await within(row).findByRole("button", { name: "Тариф shared.ru: Старт, до 24.03.2027" })).toBeTruthy();
    expect(within(row).queryByRole("button", { name: "Назначить" })).toBeNull();
    expect(screen.getAllByRole("article")[0].getAttribute("aria-label")).toBe("Сайт example.ru"); // и порядок строк уже новый
  });

  it("раздел «ДДС и финансы» без раздела «Клиенты»: кнопки тарифа в строке нет", async () => {
    const api = fixture(10, "admin");
    api.me = vi.fn(async () => ({ ...meOf(own), platform_role: "admin" as const, admin_sections: ["finance"] }));
    api.sitesOverview.mockResolvedValue([site("p1", "run", "ok")]);
    mount(api, "/sites");
    const row = await screen.findByRole("article", { name: "Сайт example.ru" });
    await waitFor(() => expect(row.textContent).toContain("Тариф: не назначен"));
    expect(within(row).queryByRole("button", { name: /Тариф/ })).toBeNull();
  });

  it("без раздела «ДДС и финансы» тариф ведет в карточку клиента, назначить его нельзя", async () => {
    const api = fixture(10, "admin");
    api.me = vi.fn(async () => ({ ...meOf(own), platform_role: "admin" as const, admin_sections: ["clients"] }));
    api.sitesOverview.mockResolvedValue([site("p1", "run", "ok")]);
    mount(api, "/admin/clients");
    const row = await screen.findByRole("article", { name: "Сайт example.ru" });
    expect((await within(row).findByRole("link", { name: "не назначен" })).getAttribute("href")).toBe("/admin/clients/p1");
    expect(within(row).queryByRole("button", { name: /Тариф/ })).toBeNull();
  });

  it("тариф назначает и сотрудник без «ДДС и финансы»: окно под строкой, про оплату сказано честно", async () => {
    const api = fixture(10, "admin");
    api.me = vi.fn(async () => ({ ...meOf(own), platform_role: "admin" as const, admin_sections: ["clients", "service_packages"] }));
    api.sitesOverview.mockResolvedValue([site("p1", "run", "ok")]);
    Object.assign(api, { getClientPackage: vi.fn().mockResolvedValue(normalizePackageView({ plans: [{ id: "t1", title: "Старт", articles_per_month: 10, term_months: 3, price_minor: 1_230_000, active: true }] })) });
    mount(api, "/admin/clients");
    const row = await screen.findByRole("article", { name: "Сайт example.ru" });
    await userEvent.click(await within(row).findByRole("button", { name: /Тариф example.ru/ }));
    expect((await within(row).findByText(/Клиент цену не видит/)).textContent).toContain("Оплату отметит сотрудник с доступом к финансам");
    expect(within(row).queryByRole("link", { name: "Список тарифов и цены" })).toBeNull();
  });

  it("участнику не выдает скрытый тариф за отсутствующий", async () => {
    for (const [code, text] of [["no_access", "Тариф: нет данных"], ["no_package", "Тариф: не назначен"]] as const) {
      const api = fixture();
      api.listProjects.mockResolvedValueOnce({ projects: [own, shared], current: own.id, limit: 10 });
      api.sitesOverview.mockResolvedValueOnce([site("p1", "run", "ok"), site("p2", "run", code)]);
      mount(api, "/sites");
      const card = await screen.findByRole("article", { name: "Сайт shared.ru" });
      await waitFor(() => expect(card.textContent).toContain(text));
      expect(screen.getByRole("article", { name: "Сайт example.ru" }).textContent).toContain("Тариф: не назначен");
      cleanup();
    }
  });

  it("клиенту предлагает подключить ВКонтакте", async () => {
    const api = fixture();
    api.sitesOverview.mockResolvedValueOnce([site("p1", "run", "ok")]);
    mount(api, "/sites");
    const card = await screen.findByRole("article", { name: "Сайт example.ru" });
    expect(await within(card).findByRole("button", { name: "Подключения example.ru: Работает 1 из 4 сервисов" })).toBeTruthy();
  });

  it("владельцу без доступа к Яндексу рядом два пути: свой аккаунт и ссылка тому, у кого он есть", async () => {
    for (const [name, to] of [["Подключить свой", "/connect"], ["Ссылка владельцу", "/connect#access-invite"]] as const) {
      const api = fixture();
      api.sitesOverview.mockResolvedValueOnce([site("p1", "act", "ask_access")]);
      mount(api, "/sites");
      const card = await screen.findByRole("article", { name: "Сайт example.ru" });
      await userEvent.click(await within(card).findByRole("button", { name }));
      await waitFor(() => expect(screen.getByTestId("path").textContent).toBe(to));
      cleanup();
    }
  });

  it("отбирает сайты по состоянию и находит по адресу буквами", async () => {
    const api = fixture(10, "admin");
    const many = Array.from({ length: 6 }, (_, i): Project => ({ ...own, id: `p${i + 1}`, name: `Проект ${i + 1}`, site_url: `https://site${i + 1}.ru` }));
    many[5].site_url = "https://xn--80atjc.xn--p1ai";
    api.listProjects.mockResolvedValueOnce({ projects: many, current: "p1", limit: 10 });
    api.sitesOverview.mockResolvedValueOnce(many.map((p, i) => site(p.id, i < 2 ? "act" : "run", i < 2 ? "ask_access" : "ok")));
    mount(api, "/sites");
    await userEvent.click(await screen.findByRole("button", { name: "Нужно действие 2" }));
    expect(screen.getAllByRole("article").map((a) => a.getAttribute("aria-label"))).toEqual(["Сайт site1.ru", "Сайт site2.ru"]);
    expect(screen.queryByRole("button", { name: /Ждем клиента/ })).toBeNull();
    await userEvent.type(screen.getByRole("searchbox", { name: "Найти сайт" }), "ОКНА");
    expect(screen.queryAllByRole("article")).toHaveLength(0);
    expect(screen.getByText("Таких сайтов нет.")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Все 6" }));
    expect(screen.getAllByRole("article").map((a) => a.getAttribute("aria-label"))).toEqual(["Сайт окна.рф"]);
  });

  it("отбор не прячет сайты, когда сводка перестала отвечать", async () => {
    const api = fixture();
    api.sitesOverview.mockResolvedValueOnce([site("p1", "act", "ask_access"), site("p2", "run", "ok")]).mockRejectedValueOnce(new Error("нет связи"));
    api.createProject.mockRejectedValueOnce(new ApiRequestError("project_limit", 409));
    mount(api, "/sites?add=1");
    await userEvent.click(await screen.findByRole("button", { name: "Нужно действие 1" }));
    expect(screen.getAllByRole("article")).toHaveLength(1);
    await userEvent.type(screen.getByLabelText("Адрес сайта"), "new.ru");
    await userEvent.click(screen.getByRole("button", { name: "Создать сайт" }));
    expect(await screen.findByText(/Не удалось узнать состояние сайтов/)).toBeTruthy();
    expect(screen.getAllByRole("article")).toHaveLength(2);
  });

  it.each(["client", "admin"] as const)("сбой сводки оставляет список рабочим и называет отсутствие данных: роль %s", async (role) => {
    const api = fixture(10, role);
    api.sitesOverview.mockRejectedValueOnce(new Error("нет связи"));
    mount(api, "/sites");
    expect(await screen.findByText(/Не удалось узнать состояние сайтов/)).toBeTruthy();
    const card = screen.getByRole("article", { name: "Сайт shared.ru" });
    expect(within(card).getByRole("link", { name: "Подключения" })).toBeTruthy();
    expect(within(card).queryByRole("list")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(api.sitesOverview).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByText(/Не удалось узнать состояние сайтов/)).toBeNull());
  });

  it("скрывает список и не запрашивает проекты в режиме поддержки", async () => {
    const api = { me: vi.fn(async () => meOf(own, true)), listProjects: vi.fn(), sitesOverview: vi.fn() };
    mount(api);
    await waitFor(() => expect(api.me).toHaveBeenCalled());
    expect(screen.queryByRole("heading", { name: "Мои сайты" })).toBeNull();
    expect(api.listProjects).not.toHaveBeenCalled();
    expect(api.sitesOverview).not.toHaveBeenCalled();
  });

  /** Ответ на PUT /api/projects/current держим, пока тест не отпустит: сервер применяет выбор в порядке отпускания. */
  function slowSelect() {
    const api = fixture();
    const apply = api.selectProject.getMockImplementation()!;
    const held: (() => Promise<void>)[] = [];
    api.listProjects.mockResolvedValue({ projects: [own, shared, next], current: "p1", limit: 10 });
    let server = "p1";
    api.me.mockImplementation(async (id?: string) => meOf([own, shared, next].find((p) => p.id === (id ?? server))!));
    api.selectProject.mockImplementation((id: string) => new Promise((done) => {
      held.push(async () => { server = id; done(await apply("p1")); });
    }));
    return { api, held, server: () => server };
  }
  const openSite = async (name: string) =>
    userEvent.click(within(await screen.findByRole("article", { name: `Сайт ${name}` })).getByRole("button", { name: "Открыть обзор" }));

  it("два выбора подряд, первый ответ пришел последним: остается второй, и на сервере тоже (№1206)", async () => {
    const { api, held, server } = slowSelect();
    function Pick() {
      const { switchProject } = useSession();
      return <><button onClick={() => void switchProject("p3")}>третий</button><button onClick={() => void switchProject("p2")}>второй</button></>;
    }
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Pick /><Ready /></MemoryRouter></SessionProvider></ApiProvider>);
    await screen.findByRole("button", { name: "Добавить сайт" });
    await userEvent.click(screen.getByRole("button", { name: "третий" }));
    await userEvent.click(screen.getByRole("button", { name: "второй" }));
    await held[1]();
    await waitFor(() => expect(activeProject()).toBe("p2"));
    await held[0]();
    // запоздавший первый выбор перебит повтором последнего
    await waitFor(() => expect(held).toHaveLength(3));
    await held[2]();
    await new Promise((r) => setTimeout(r, 20));
    expect(activeProject()).toBe("p2");
    expect(server()).toBe("p2");
    expect(api.selectProject.mock.calls.map((c) => c[0])).toEqual(["p3", "p2", "p2"]);
  });

  it("последний выбор не удался: и экран, и сервер остаются на показанном сайте (№1206)", async () => {
    const { api, held, server } = slowSelect();
    const hold = api.selectProject.getMockImplementation()!;
    api.selectProject.mockImplementation((id: string) => (id === "p2" ? Promise.reject(new Error("нет связи")) : hold(id)));
    let failed = false;
    function Pick() {
      const { switchProject } = useSession();
      return <><button onClick={() => void switchProject("p3")}>третий</button><button onClick={() => void switchProject("p2").catch(() => { failed = true; })}>второй</button></>;
    }
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Pick /><Ready /></MemoryRouter></SessionProvider></ApiProvider>);
    await screen.findByRole("button", { name: "Добавить сайт" });
    await userEvent.click(screen.getByRole("button", { name: "третий" }));
    await userEvent.click(screen.getByRole("button", { name: "второй" }));
    await waitFor(() => expect(held).toHaveLength(2));
    await held[1](); // возврат к показанному
    await held[0](); // запоздавший первый выбор
    await waitFor(() => expect(held).toHaveLength(3));
    await held[2]();
    await waitFor(() => expect(failed).toBe(true));
    expect(activeProject()).toBe("p1");
    expect(server()).toBe("p1");
  });

  it.each(["Отчет new.ru", "Подключения new.ru"])("пока переключаемся, раскрыли «%s»: переход отменен (№1206)", async (name) => {
    const { api, held, server } = slowSelect();
    api.sitesOverview.mockResolvedValue([p2sum, p3sum]);
    Object.assign(api, { siteReport: vi.fn(() => new Promise(() => {})), siteConnections: vi.fn(() => new Promise(() => {})) });
    mount(api, "/sites");
    await openSite("shared.ru");
    const card = await screen.findByRole("article", { name: "Сайт new.ru" });
    const button = within(card).getByRole("button", { name: new RegExp(`^${name}`) });
    await userEvent.click(button);
    await held[0]();
    // первый дошел до сервера последним перед отменой: кабинет повторяет отмену
    await waitFor(() => expect(held).toHaveLength(3));
    await held[1]();
    await held[2]();
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getByTestId("path").textContent).toBe("/sites");
    expect(activeProject()).toBe("p1");
    expect(server()).toBe("p1");
    expect(button.getAttribute("aria-expanded")).toBe("true");
  });
});

describe("адрес /sites (Issue #1206)", () => {
  function Screen() {
    return useSession().state.status === "ready" ? <SitesScreen /> : null;
  }
  const open = async (path: string, role: Me["platform_role"], sections: string[], support = false) => {
    const api = fixture(10, role);
    api.me.mockResolvedValue({ ...meOf(own, support), platform_role: role, admin_sections: sections });
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter initialEntries={[path]}><CurrentPath /><Screen /></MemoryRouter></SessionProvider></ApiProvider>);
    await waitFor(() => expect(api.me).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 20));
    return screen.getByTestId("path").textContent;
  };

  it.each([
    ["admin", ["clients"], false, "/admin/clients"], ["super_admin", [], false, "/admin/clients"],
    ["admin", ["leads"], false, "/sites"], ["client", ["clients"], false, "/sites"], ["admin", ["clients"], true, "/sites"],
  ] as const)("%s %j, поддержка %s: %s", async (role, sections, support, path) => {
    expect(await open("/sites", role, [...sections], support)).toBe(path);
  });

  it("старая ссылка на просмотр сайта коллеги ведет в «Клиенты»", async () => {
    expect(await open("/sites?team=p9", "admin", ["clients"])).toBe("/admin/clients");
  });

  it("заявка на удаление и публикация ведут прямо к своему разделу", () => {
    const me: Me = { ...meOf(own), platform_role: "super_admin" };
    const to = (code: string) => siteStep({ ...summaryOf(own), next: { code } } as SiteSummary, own, me).action?.to;
    expect(["deletion_request", "deletion_overdue", "publish_problem"].map(to)).toEqual(["/admin/clients#deletion", "/admin/clients#deletion", "/admin/clients#decisions"]);
  });
});

describe("«Мои сайты» приглашенного клиента (Issue #2011)", () => {
  const seatMe = (): Me => ({ ...meOf(shared), decides: true });
  const api = () => ({ ...fixture(), me: vi.fn(async () => seatMe()), listProjects: vi.fn(async () => ({ projects: [{ ...shared, current: true }], current: shared.id, limit: 10 })) });

  it("только свой сайт: без пустой группы, счетчика и «Добавить сайт», даже по адресу ?add=1", async () => {
    mount(api(), "/sites?add=1");
    expect(await screen.findByText("shared.ru")).toBeTruthy();
    expect(screen.queryByText(/Вы владелец|Вы участник|Своих сайтов|Сайтов нет/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Добавить сайт" })).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
  });
  it("клиент со своим проектом, приглашенный еще в один, заводить сайты может", async () => {
    const two = { ...api(), listProjects: vi.fn(async () => ({ projects: [own, { ...shared, current: true }], current: shared.id, limit: 10 })) };
    mount(two);
    expect(await screen.findByText(/Своих сайтов: 1 из 10/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Добавить сайт" })).toBeTruthy();
  });
});
