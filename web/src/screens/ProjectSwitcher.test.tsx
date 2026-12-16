import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { activeProject, setActiveProject } from "../api/project";
import { ApiRequestError, type Api, type Me, type Project } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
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
    membership_role: current.role,
    admin_sections: [],
    connections: [],
    site: current.site_url ? { url: current.site_url, engine: "unknown", metrika_counter_id: null, webmaster_host_id: null } : null,
    ...extra,
  };
}

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <ProjectSwitcher /> : null;
}

async function show(api: Partial<Api>) {
  render(
    <ApiProvider api={api as Api}>
      <SessionProvider>
        <MemoryRouter>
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
  it("показывает текущий проект и запоминает его для вкладки", async () => {
    await show({ me: vi.fn().mockResolvedValue(meOf(own, [own, lida])) });
    expect(screen.getByText("Echo AI")).toBeTruthy();
    expect(screen.getByText("echo-ai.tech")).toBeTruthy();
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
    expect(screen.getByRole("menuitemradio", { name: /Echo AI/ }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByText(/Чужой проект/)).toBeTruthy();
    expect(screen.getByText(/вы участник/)).toBeTruthy();
    await userEvent.click(screen.getByRole("menuitemradio", { name: /Лида/ }));
    await waitFor(() => expect(api.selectProject).toHaveBeenCalledWith("p2"));
    await waitFor(() => expect(screen.getByRole("button", { name: /Сайт: Лида/ })).toBeTruthy());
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
    await userEvent.click(screen.getByRole("menuitemradio", { name: /Лида/ }));
    await waitFor(() => expect(api.me).toHaveBeenLastCalledWith("p2"));
    // ответ /api/me нового проекта еще не пришел: экран прежнего проекта пишет в прежний проект
    expect(activeProject()).toBe("p1");
    release();
    await waitFor(() => expect(screen.getByRole("button", { name: /Сайт: Лида/ })).toBeTruthy());
    expect(activeProject()).toBe("p2");
  });

  it("новый проект: название и сайт уходят на сервер, проект выбирается", async () => {
    let current = own;
    const created: Project = { ...lida, current: true };
    const api = {
      me: vi.fn().mockImplementation(async () => meOf(current, current === own ? [own] : [own, created])),
      createProject: vi.fn().mockImplementation(async () => {
        current = created;
        return created;
      }),
    };
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Добавить сайт" }));
    await userEvent.type(screen.getByLabelText("Название сайта или компании"), "  Лида ");
    await userEvent.type(screen.getByLabelText(/Адрес сайта/), "lida-ai.ru");
    await userEvent.click(screen.getByRole("button", { name: "Создать" }));
    await waitFor(() => expect(api.createProject).toHaveBeenCalledWith({ name: "Лида", site_url: "lida-ai.ru" }));
    await waitFor(() => expect(screen.getByRole("button", { name: /Сайт: Лида/ })).toBeTruthy());
    expect(activeProject()).toBe("p2");
  });

  it("ошибки сервера читаются по-русски, форма остается", async () => {
    const api = {
      me: vi.fn().mockResolvedValue(meOf(own, [own])),
      createProject: vi.fn().mockRejectedValue(new ApiRequestError("project_limit", 409)),
    };
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Добавить сайт" }));
    await userEvent.type(screen.getByLabelText("Название сайта или компании"), "Еще один");
    await userEvent.click(screen.getByRole("button", { name: "Создать" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Достигнут предел сайтов");
    expect((screen.getByLabelText("Название сайта или компании") as HTMLInputElement).value).toBe("Еще один");
    expect(activeProject()).toBe("p1");
  });

  it("пустое название не отправляется", async () => {
    await show({ me: vi.fn().mockResolvedValue(meOf(own, [own])) });
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Добавить сайт" }));
    expect((screen.getByRole("button", { name: "Создать" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("режим поддержки: проекты админа не показываются и не переключаются, проект вкладки не запоминается", async () => {
    setActiveProject("p-own");
    const support = meOf(lida, [], { support: { expires_at: "2026-12-15T12:00:00Z" } });
    render(
      <ApiProvider api={{ me: vi.fn().mockResolvedValue(support) } as unknown as Api}>
        <SessionProvider>
          <MemoryRouter>
            <Ready />
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    expect(await screen.findByText("Лида")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Сменить сайт/ })).toBeNull();
    expect(activeProject()).toBeNull();
  });

  it("старый ответ без списка проектов: один проект, переключатель все равно работает как карточка", async () => {
    const old = meOf(own, [], { projects: undefined });
    await show({ me: vi.fn().mockResolvedValue(old) });
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    expect(screen.getAllByRole("menuitemradio")).toHaveLength(1);
  });
});
