import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { emitProjectChanged, emitProjectLost } from "../api/events";
import { activeProject, setActiveProject } from "../api/project";
import { ApiRequestError, type Api, type Me, type Project } from "../api/types";
import { RequireAuth, SessionProvider, useSession } from "../auth/session";
import { ProjectSwitcher } from "./ProjectSwitcher";

const own: Project = { id: "p1", name: "Echo AI", slug: "echo-ai", role: "owner", site_url: "https://echo-ai.tech", current: true };
const lida: Project = { id: "p2", name: "Лида", slug: "lida", role: "owner", site_url: "https://lida-ai.ru", current: false };
const shared: Project = { id: "p3", name: "Чужой проект", slug: "x", role: "member", site_url: null, current: false };

function meOf(current: Project, all: Project[], extra: Partial<Me> = {}): Me {
  return {
    user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
    client: { id: current.id, name: current.name, slug: current.slug },
    projects: all.map((p) => ({ ...p, current: p.id === current.id })),
    platform_role: "client",
    membership_role: current.role === "owner" ? "owner" : "member",
    admin_sections: [],
    connections: [],
    site: current.site_url ? { url: current.site_url, engine: "unknown", metrika_counter_id: null, webmaster_host_id: null } : null,
    ...extra,
  };
}

function CurrentPath() {
  const location = useLocation();
  return <span data-testid="path">{location.pathname}{location.search}</span>;
}

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <ProjectSwitcher /> : null;
}

async function show(api: Partial<Api>, at = "/") {
  render(
    <ApiProvider api={api as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[at]}>
          <CurrentPath />
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("button", { name: /Сменить сайт/ });
}

beforeEach(() => {
  setActiveProject(null);
});

describe("переключатель проектов", () => {
  it("сотруднику пустой проект виден, только пока он открыт (Issue #1206)", async () => {
    const empty: Project = { ...own, id: "p0", name: "Пустой", site_url: null };
    const site: Project = { ...own, id: "p1", site_url: "https://a.example" };
    for (const [current, count] of [[site, 1], [empty, 2]] as const) {
      await show({ me: vi.fn().mockResolvedValue(meOf(current, [empty, site], { platform_role: "admin" })) });
      await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
      expect(screen.getAllByRole("menuitemradio")).toHaveLength(count);
      cleanup();
    }
  });

  it("сотруднику архивный сайт виден, только пока он открыт (решение 1665)", async () => {
    const old: Project = { ...own, id: "p0", site_url: "https://old.example", archived: true };
    const site: Project = { ...own, id: "p1", site_url: "https://a.example" };
    for (const [current, count] of [[site, 1], [old, 2]] as const) {
      await show({ me: vi.fn().mockResolvedValue(meOf(current, [old, site], { platform_role: "admin" })) });
      await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
      expect(screen.getAllByRole("menuitemradio")).toHaveLength(count);
      cleanup();
    }
  });

  it("каждый сайт показывает свое состояние, участнику условия продвижения не видны", async () => {
    await show({ me: vi.fn().mockResolvedValue(meOf(own, [
      { ...own, promotion: "finishing" }, { ...lida, promotion: "setup" }, { ...shared, promotion: "awaiting_payment" },
    ])) });
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    expect(screen.getByRole("menuitemradio", { name: /echo-ai\.tech.*Завершаем оплаченные статьи/ })).toBeTruthy();
    expect(screen.getByRole("menuitemradio", { name: /lida-ai\.ru.*Продвижение не подключено/ })).toBeTruthy();
    expect(screen.queryByText("Ждем подтверждения оплаты")).toBeNull();
  });
  it("показывает текущий проект и запоминает его для вкладки", async () => {
    await show({ me: vi.fn().mockResolvedValue(meOf(own, [own, lida])) });
    // в карточке сам сайт, а не имя проекта
    expect(screen.getByText("echo-ai.tech")).toBeTruthy();
    expect(screen.queryByText("Echo AI")).toBeNull();
    expect(activeProject()).toBe("p1");
  });

  it("список проектов с ролями; выбор вызывает сервер, запоминает проект и перечитывает кабинет", async () => {
    let current = own;
    const all = [own, lida, shared];
    const api = {
      me: vi.fn().mockImplementation(async () => meOf(current, all)),
      selectProject: vi.fn().mockImplementation(async (id: string) => {
        current = all.find((p) => p.id === id) as Project;
        return current;
      }),
    };
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    expect(screen.getByRole("menuitemradio", { name: /echo-ai\.tech/ }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByText(/Чужой проект/)).toBeTruthy();
    expect(screen.getByText(/вы участник/)).toBeTruthy();
    await userEvent.click(screen.getByRole("menuitemradio", { name: /lida-ai\.ru/ }));
    await waitFor(() => expect(api.selectProject).toHaveBeenCalledWith("p2"));
    await waitFor(() => expect(screen.getByRole("button", { name: /Сайт: lida-ai\.ru/ })).toBeTruthy());
    expect(activeProject()).toBe("p2");
    expect(api.me).toHaveBeenCalledTimes(2);
  });

  it("переключение (A10-07, Issue #623): проект вкладки меняется только вместе с экраном, после ответа /api/me нового", async () => {
    let current = own;
    const all = [own, lida];
    let release: () => void = () => {};
    const api = {
      me: vi.fn().mockImplementation(async (project?: string) => {
        if (project === "p2") await new Promise<void>((r) => (release = r));
        return meOf(project ? (all.find((p) => p.id === project) as Project) : current, all);
      }),
      selectProject: vi.fn().mockImplementation(async (id: string) => {
        current = all.find((p) => p.id === id) as Project;
        return current;
      }),
    };
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    await userEvent.click(screen.getByRole("menuitemradio", { name: /lida-ai\.ru/ }));
    await waitFor(() => expect(api.me).toHaveBeenLastCalledWith("p2"));
    // ответ /api/me нового проекта еще не пришел: экран прежнего проекта пишет в прежний проект
    expect(activeProject()).toBe("p1");
    release();
    await waitFor(() => expect(screen.getByRole("button", { name: /Сайт: lida-ai\.ru/ })).toBeTruthy());
    expect(activeProject()).toBe("p2");
  });

  it("перечитывание, начатое до переключения, не возвращает прежний сайт (Issue #623)", async () => {
    const all = [own, lida];
    let slow: () => void = () => {};
    let calls = 0;
    const api = {
      me: vi.fn().mockImplementation(async (project?: string) => {
        if (project) return meOf(lida, all);
        calls += 1;
        if (calls === 2) await new Promise<void>((r) => (slow = r)); // тихое перечитывание застряло в сети
        return meOf(own, all);
      }),
      selectProject: vi.fn().mockResolvedValue(lida),
    };
    await show(api);
    act(() => emitProjectChanged());
    await waitFor(() => expect(calls).toBe(2));
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    await userEvent.click(screen.getByRole("menuitemradio", { name: /lida-ai\.ru/ }));
    await waitFor(() => expect(screen.getByRole("button", { name: /Сайт: lida-ai\.ru/ })).toBeTruthy());
    await act(async () => slow());
    expect(screen.getByRole("button", { name: /Сайт: lida-ai\.ru/ })).toBeTruthy();
    expect(activeProject()).toBe("p2");
  });

  it("поздний ответ обычного перечитывания и прежнего переключения не меняет открытый сайт (приемка PR 1261, Ж1)", async () => {
    const all = [own, lida, shared];
    const waiting: Record<string, () => void> = {};
    let session: ReturnType<typeof useSession> | null = null;
    function Probe() {
      session = useSession();
      return null;
    }
    let first = true;
    const api = {
      me: vi.fn().mockImplementation(async (project?: string) => {
        if (first) first = false;
        else if (project !== "p3") await new Promise<void>((r) => (waiting[project ?? "refresh"] = r));
        return meOf(project ? (all.find((p) => p.id === project) as Project) : own, all);
      }),
      selectProject: vi.fn().mockImplementation(async (id: string) => all.find((p) => p.id === id)),
    };
    render(
      <ApiProvider api={api as unknown as Api}>
        <SessionProvider>
          <MemoryRouter>
            <Probe />
            <Ready />
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    await screen.findByRole("button", { name: /Сайт: echo-ai\.tech/ });
    act(() => void session?.refresh());
    act(() => void session?.switchProject("p2"));
    await waitFor(() => expect(Object.keys(waiting)).toEqual(["refresh", "p2"]));
    await act(async () => session?.switchProject("p3"));
    expect(screen.getByRole("button", { name: /Сайт: Чужой проект/ })).toBeTruthy();
    await act(async () => waiting.p2());
    await act(async () => waiting.refresh());
    expect(screen.getByRole("button", { name: /Сайт: Чужой проект/ })).toBeTruthy();
    expect(activeProject()).toBe("p3");
  });

  it.each([
    ["сбой сети: повтор открывает выбранный сайт", new ApiRequestError("network", 0), "p2", /Сайт: lida-ai\.ru/],
    ["выбранный сайт недоступен: повтор открывает доступный", new ApiRequestError("project_not_found", 404), undefined, /Сайт: echo-ai\.tech/],
  ])("переключение не дочитало /api/me, %s (приемка PR 1261, Ж2)", async (_name, error, asked, site) => {
    const all = [own, lida];
    let fail = true;
    const api = {
      me: vi.fn().mockImplementation(async (project?: string) => {
        if (project && fail) {
          fail = false;
          throw error;
        }
        return meOf(project ? lida : own, all);
      }),
      selectProject: vi.fn().mockResolvedValue(lida),
    };
    render(
      <ApiProvider api={api as unknown as Api}>
        <SessionProvider>
          <MemoryRouter initialEntries={["/sites"]}>
            <Routes>
              <Route element={<RequireAuth />}>
                <Route path="*" element={<Ready />} />
              </Route>
            </Routes>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: /Сменить сайт/ }));
    await userEvent.click(screen.getByRole("menuitemradio", { name: /lida-ai\.ru/ }));
    await screen.findByText("Не удалось проверить вход");
    await userEvent.click(screen.getByRole("button", { name: /Повторить|Попробовать/ }));
    expect(await screen.findByRole("button", { name: site })).toBeTruthy();
    expect(api.me).toHaveBeenLastCalledWith(asked, true);
  });

  it("проект вкладки пропал во время перечитывания: кабинет перечитывается еще раз и открывает доступный (Issue #623)", async () => {
    let calls = 0;
    const api = {
      me: vi.fn().mockImplementation(async () => {
        calls += 1;
        if (calls === 1) return meOf(own, [own, lida]);
        if (calls === 2) {
          setActiveProject(null); // так клиент API отвечает на 404 project_not_found
          emitProjectLost();
          throw new ApiRequestError("project_not_found", 404);
        }
        return meOf(lida, [lida]);
      }),
    };
    await show(api);
    act(() => emitProjectChanged());
    await waitFor(() => expect(screen.getByRole("button", { name: /Сайт: lida-ai\.ru/ })).toBeTruthy());
    expect(calls).toBe(3);
    expect(activeProject()).toBe("p2");
  });

  it("при смене сайта остается в том же разделе", async () => {
    let current = own;
    const all = [own, lida];
    await show({
      me: vi.fn().mockImplementation(async () => meOf(current, all)),
      selectProject: vi.fn().mockImplementation(async (id: string) => (current = all.find((p) => p.id === id) as Project)),
    }, "/connect?step=metrika");
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    await userEvent.click(screen.getByRole("menuitemradio", { name: /lida-ai\.ru/ }));
    await waitFor(() => expect(activeProject()).toBe("p2"));
    await waitFor(() => expect(screen.getByTestId("path").textContent).toBe("/connect"));
  });

  it("поиск есть только у длинного списка; Enter открывает первый найденный сайт, а без запроса ничего", async () => {
    let current = own;
    const all = [own, lida, ...Array.from({ length: 4 }, (_, i): Project => ({ ...lida, id: `x${i}`, name: `Сайт ${i}`, site_url: `https://site${i}.ru` }))];
    const selectProject = vi.fn().mockImplementation(async (id: string) => (current = all.find((p) => p.id === id) as Project));
    await show({ me: vi.fn().mockImplementation(async () => meOf(current, all)), selectProject });
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    const search = screen.getByRole("searchbox", { name: "Найти сайт" });
    expect(document.activeElement).toBe(search);
    // клиенту отборы команды не нужны
    expect(screen.queryByRole("combobox")).toBeNull();
    await userEvent.type(search, "{Enter}");
    await userEvent.type(search, "нет такого{Enter}");
    expect(screen.getByRole("status").textContent).toBe("Таких сайтов нет.");
    expect(selectProject).not.toHaveBeenCalled();
    await userEvent.clear(search);
    await userEvent.type(search, "site");
    expect(screen.getAllByRole("menuitemradio")).toHaveLength(4);
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(selectProject).toHaveBeenCalledWith("x0"));
  });

  describe("список сотрудника (Issue #1671)", () => {
    const site = (id: string, name: string, over: Partial<Project> = {}): Project => ({ id, name, slug: id, role: "team_viewer", site_url: `https://${id}.example`, current: false, ...over });
    const all = [
      site("ours", "Echo AI", { team_shared: true }), site("mine", "Яхты", { role: "owner" }), site("bread", "Пекарня", { lead: "Дарина" }),
      site("flowers", "Сад", { lead: "Кирилл" }), site("flowers2", "Арка", { lead: "Дарина" }), site("self", "Без сотрудника"),
      site("probe", "Проба", { role: "owner", test: true }), site("secret", "Мой тест", { role: "owner", hidden: true }),
    ];
    const rows = () => screen.getAllByRole("menuitemradio").map((x) => x.querySelector("b")?.textContent);
    async function open() {
      const selectProject = vi.fn().mockImplementation(async (id: string) => all.find((p) => p.id === id));
      await show({ me: vi.fn().mockImplementation(async (id?: string) => meOf(all.find((p) => p.id === id) ?? all[1], all, { platform_role: "admin" })), selectProject });
      await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
      return selectProject;
    }

    it("группы: наш сайт, клиенты, тестовые; порядок по клиенту, сотруднику и домену", async () => {
      await open();
      const group = (name: string) => within(screen.getByRole("group", { name })).getAllByRole("menuitemradio").map((x) => x.querySelector("b")?.textContent);
      expect(group("Наш сайт")).toEqual(["ours.example"]);
      expect(group("Клиенты")).toEqual(["flowers2.example", "self.example", "bread.example", "flowers.example", "mine.example"]);
      expect(group("Тестовые сайты")).toEqual(["secret.example", "probe.example"]);
      const order = screen.getByRole("combobox", { name: "Порядок сайтов" });
      await userEvent.selectOptions(order, "По сотруднику");
      expect(group("Клиенты")).toEqual(["flowers2.example", "bread.example", "mine.example", "flowers.example", "self.example"]);
      await userEvent.selectOptions(order, "По домену");
      expect(group("Клиенты")).toEqual(["bread.example", "flowers.example", "flowers2.example", "mine.example", "self.example"]);
      expect(screen.getByRole("menuitemradio", { name: /bread\.example.*Пекарня.*Ведет\s*Дарина/ })).toBeTruthy();
    });

    it("поиск по имени того, кто ведет, и отбор по сотруднику", async () => {
      const selectProject = await open();
      const search = screen.getByRole("searchbox", { name: "Найти сайт" });
      await userEvent.type(search, "flowers");
      expect(rows()).toEqual(["flowers2.example", "flowers.example"]);
      await userEvent.type(search, " кирилл");
      expect(rows()).toEqual(["flowers.example"]);
      await userEvent.clear(search);
      const who = screen.getByRole("combobox", { name: "Кто ведет" });
      expect(within(who).getAllByRole("option").map((x) => x.textContent)).toEqual(["Все сотрудники", "Дарина", "Иван", "Кирилл"]);
      await userEvent.selectOptions(who, "Дарина");
      expect(rows()).toEqual(["flowers2.example", "bread.example"]);
      // закрыли и открыли: отбор сброшен, иначе сайты других сотрудников пропали бы без объяснения
      await userEvent.keyboard("{Escape}");
      await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
      expect(rows()).toHaveLength(all.length);
      await userEvent.selectOptions(screen.getByRole("combobox", { name: "Кто ведет" }), "Дарина");
      // Enter открывает верхний на экране, а не первый в ответе сервера
      await userEvent.type(screen.getByRole("searchbox", { name: "Найти сайт" }), "example{Enter}");
      await waitFor(() => expect(selectProject).toHaveBeenCalledWith("flowers2"));
    });

    it("стрелки ходят по списку и возвращают в поиск, в выпадающем списке не мешают", async () => {
      await open();
      const search = screen.getByRole("searchbox", { name: "Найти сайт" });
      await userEvent.keyboard("{ArrowDown}");
      expect(document.activeElement?.textContent).toContain("ours.example");
      await userEvent.keyboard("{ArrowDown}");
      expect(document.activeElement?.textContent).toContain("flowers2.example");
      await userEvent.keyboard("{ArrowUp}{ArrowUp}");
      expect(document.activeElement).toBe(search);
      await userEvent.keyboard("{ArrowUp}");
      expect(document.activeElement?.textContent).toBe("Добавить сайт");
      await userEvent.keyboard("{ArrowDown}");
      expect(document.activeElement).toBe(search);
      const order = screen.getByRole("combobox", { name: "Порядок сайтов" });
      act(() => order.focus());
      await userEvent.keyboard("{ArrowDown}");
      expect(document.activeElement).toBe(order);
    });
  });

  it("открывает форму добавления в списке сайтов", async () => {
    await show({ me: vi.fn().mockResolvedValue(meOf(own, [own])) });
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Добавить сайт" }));
    expect(screen.getByTestId("path").textContent).toBe("/sites?add=1");
  });

  it("Tab внутри списка его не закрывает, уход за пределы закрывает", async () => {
    await show({ me: vi.fn().mockResolvedValue(meOf(own, [own])) });
    const outside = document.body.appendChild(document.createElement("button"));
    try {
      await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
      for (let i = 0; i < 3; i++) {
        await userEvent.tab();
        expect(screen.getByRole("menu", { name: "Сайты" }).contains(document.activeElement)).toBe(true);
      }
      await userEvent.tab();
      expect(document.activeElement).toBe(outside);
      expect(screen.queryByRole("menu", { name: "Сайты" })).toBeNull();
    } finally {
      outside.remove();
    }
  });

  it("фокус, который забрал сам экран, список не закрывает", async () => {
    await show({ me: vi.fn().mockResolvedValue(meOf(own, [own])) });
    const outside = document.body.appendChild(document.createElement("button"));
    try {
      await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
      await userEvent.tab();
      act(() => outside.focus());
      expect(screen.getByRole("menu", { name: "Сайты" })).toBeTruthy();
    } finally {
      outside.remove();
    }
  });

  it("общий сайт команды открывается обычным переключением", async () => {
    const team: Project = { ...shared, role: "team_viewer", team_shared: true };
    const api = { me: vi.fn().mockResolvedValue(meOf(own, [own, team])), selectProject: vi.fn().mockResolvedValue(team) };
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    await userEvent.click(screen.getByRole("menuitemradio", { name: /наш сайт/ }));
    await waitFor(() => expect(api.selectProject).toHaveBeenCalledWith(team.id));
  });

  it("у сайтов видно, кто ведет и какой тестовый; тестовые внизу", async () => {
    const site = (id: string, over: Partial<Project> = {}): Project => ({ ...shared, id, name: id, role: "owner", site_url: `https://${id}.example`, ...over });
    const sites = [site("probe", { test: true, hidden: true }), own, site("led", { role: "team_viewer", lead: "Дарина" })];
    await show({ me: vi.fn().mockResolvedValue({ ...meOf(own, sites), platform_role: "admin" }) });
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    const rows = screen.getAllByRole("menuitemradio").map((x) => x.textContent);
    expect(rows).toHaveLength(3);
    expect(rows[1]).toBe("led.exampleledВедет Дарина");
    expect(rows[2]).toBe("probe.exampleprobeТестСкрытВедет Иван");
  });

  it("режим поддержки: проекты админа не показываются и не переключаются, проект вкладки не запоминается", async () => {
    setActiveProject("p-own");
    const support = meOf(lida, [], { support: { expires_at: "2026-12-15T12:00:00Z" } });
    render(
      <ApiProvider api={{ me: vi.fn().mockResolvedValue(support) } as unknown as Api}>
        <SessionProvider>
          <MemoryRouter>
            <CurrentPath />
          <Ready />
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    expect(await screen.findByText("lida-ai.ru")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Сменить сайт/ })).toBeNull();
    expect(activeProject()).toBeNull();
  });

  it("старый ответ без списка проектов: один проект, переключатель все равно работает как карточка", async () => {
    const old = meOf(own, [], { projects: undefined });
    await show({ me: vi.fn().mockResolvedValue(old) });
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    expect(screen.getAllByRole("menuitemradio")).toHaveLength(1);
  });

  it("два сайта с одним адресом различаются по имени проекта", async () => {
    const twin: Project = { ...own, id: "p9", name: "Копия", current: false };
    await show({ me: vi.fn().mockResolvedValue(meOf(own, [own, twin])) });
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    expect(screen.getByRole("menuitemradio", { name: /echo-ai\.tech.*Копия/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Сайт: echo-ai\.tech \(Echo AI\)/ })).toBeTruthy();
  });

  it("кириллический домен показывается буквами", async () => {
    const rf: Project = { ...own, site_url: "https://xn--80atjc.xn--p1ai/" };
    await show({ me: vi.fn().mockResolvedValue(meOf(rf, [rf])) });
    expect(screen.getByRole("button", { name: /Сайт: окна\.рф\./ })).toBeTruthy();
  });
});
