// Потеря входа: ошибка входа не пропадает (Issue #573), истекший сеанс не теряет молча место и сообщает о себе (Issue #575).
// Экран входа настоящий (Login), маршруты как в App.tsx.
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { emitProjectChanged, emitUnauthorized } from "../api/events";
import { activeProject } from "../api/project";
import { ApiRequestError, type Api, type Me, type Project } from "../api/types";
import Login from "../screens/Login";
import { clearReturn, rememberReturn } from "./returnTo";
import { loadSectionDraft, saveSectionDraft } from "../briefDrafts";
import { RequireAuth, SessionProvider, useSession } from "./session";

const me: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};

let step: (by: number) => void;
function Where() {
  const l = useLocation();
  step = useNavigate();
  return <output aria-label="адрес">{l.pathname + l.search}</output>;
}
function Home() {
  const { logout } = useSession();
  return <button onClick={() => void logout().catch(() => {})}>выйти</button>;
}

function setup(path: string | string[], api: Partial<Api>) {
  const full = { authMethods: vi.fn().mockResolvedValue({ yandex: true, email: false }), ...api };
  render(
    <ApiProvider api={full as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path].flat()}>
          <Where />
          <Routes>
            <Route path="/login" element={<Login />} />
            <Route element={<RequireAuth />}>
              <Route index element={<Home />} />
              <Route path="admin/:section/*" element={<p>управление</p>} />
              <Route path="sites" element={<p>список сайтов</p>} />
              <Route path="overview" element={<p>сайт</p>} />
              <Route path="brief" element={<p>анкета</p>} />
              <Route path="connect" element={<p>мастер</p>} />
              <Route path="articles/:id" element={<p>статья</p>} />
              <Route path="analytics/weeks/:week" element={<p>неделя</p>} />
              <Route path="admin/team" element={<p>команда</p>} />
            </Route>
          </Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}
const where = () => screen.getByLabelText("адрес").textContent;

beforeEach(() => {
  sessionStorage.clear();
  clearReturn();
});

describe("ошибка входа после Яндекса не теряется (#573)", () => {
  it.each([
    ["denied", /Вы не дали доступ в Яндексе/],
    ["signup_closed", /Для этого Яндекс ID вход не открыт\. Если вам прислали приглашение, войдите по той почте/],
    ["disabled", /аккаунт отключен/],
    ["oauth_failed", /Вход через Яндекс сейчас не сработал/],
  ])("сервер вернул на «/?auth_error=%s»: на экране входа видна причина", async (code, text) => {
    setup(`/?auth_error=${code}`, { me: vi.fn().mockResolvedValue(null) });
    expect(await screen.findByText(text)).toBeTruthy();
    expect(where()).toBe(`/login?auth_error=${code}`);
  });

  it("«Добавить аккаунт» новым человеком без отметки об оферте: прежний сеанс жив, причина видна на экране входа", async () => {
    setup("/?auth_error=offer_required", { me: vi.fn().mockResolvedValue(me) });
    expect(await screen.findByText(/Вы входите впервые/)).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Добавить аккаунт" })).toBeTruthy();
    expect(where()).toBe("/login?add=1&auth_error=offer_required");
  });

  it("незнакомый код показывается как есть, лишние параметры и длинное значение не переносятся", async () => {
    setup(`/?auth_error=${"x".repeat(200)}&redirect=https://evil.example&utm=1`, { me: vi.fn().mockResolvedValue(null) });
    await screen.findByText(/Не удалось войти \(код: x+\)/);
    expect(where()).toBe(`/login?auth_error=${"x".repeat(64)}`);
  });

  it("без ошибки вход открывается без строки запроса и без плашки", async () => {
    setup("/", { me: vi.fn().mockResolvedValue(null) });
    await screen.findByRole("heading", { name: "Вход в кабинет" });
    expect(where()).toBe("/login");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/Сеанс закончился/)).toBeNull();
  });
});

describe("истекший сеанс (#575)", () => {
  it("401 посреди работы: экран входа говорит «Сеанс закончился», после входа возврат на тот же экран", async () => {
    let logged = true;
    const meFn = vi.fn().mockImplementation(async () => (logged ? me : null));
    setup("/brief", { me: meFn });
    await screen.findByText("анкета");
    logged = false;
    emitUnauthorized();
    expect(await screen.findByText(/Сеанс закончился. Войдите снова/)).toBeTruthy();
    expect(screen.getByText(/не успели сохранить, не сохранилось/)).toBeTruthy();
    expect(where()).toBe("/login");
    expect(JSON.parse(sessionStorage.getItem("echo.returnTo") ?? "{}").path).toBe("/brief");
  });

  it.each([["c", "/connect?step=metrika&guided=1"], ["other", "/connect"]])("сеанс истек на шаге мастера, вошли в проект %s: адрес %s (№1206)", async (id, want) => {
    let answer: Me | null = me;
    const api = { me: vi.fn().mockImplementation(async () => answer) };
    setup("/connect?step=metrika&guided=1", api);
    await screen.findByText("мастер");
    answer = null;
    emitUnauthorized();
    await screen.findByText(/Сеанс закончился. Войдите снова/);
    document.body.innerHTML = "";
    answer = { ...me, client: { ...me.client!, id } };
    setup("/", api);
    await screen.findByText("мастер");
    expect(where()).toBe(want);
  });

  it("страницу мастера перезагрузили с истекшим сеансом: проект вкладки помним, в другом проекте шаг не открываем (№1206)", async () => {
    sessionStorage.setItem("echo_project", "c");
    setup("/connect?step=metrika&guided=1", { me: vi.fn().mockResolvedValue(null) });
    await screen.findByRole("heading", { name: "Вход в кабинет" });
    expect(JSON.parse(sessionStorage.getItem("echo.returnTo") ?? "{}")).toMatchObject({ step: "metrika", guided: true, project: "c" });
  });

  it("после повторного входа на «/» открывается экран, где был человек, один раз", async () => {
    sessionStorage.setItem("echo.returnTo", JSON.stringify({ path: "/articles/7", at: Date.now(), drafts: {} }));
    setup("/", { me: vi.fn().mockResolvedValue(me) });
    expect(await screen.findByText("статья")).toBeTruthy();
    expect(sessionStorage.getItem("echo.returnTo")).toBeNull();
  });

  it("страница открыта без входа: после входа человек попадает на нее, а не на «Обзор»", async () => {
    setup("/articles/7", { me: vi.fn().mockResolvedValue(null) });
    await screen.findByRole("heading", { name: "Вход в кабинет" });
    expect(JSON.parse(sessionStorage.getItem("echo.returnTo") ?? "{}").path).toBe("/articles/7");
    expect(screen.queryByText(/Сеанс закончился/)).toBeNull(); // пришел без входа: не «закончился»
  });

  it("ссылка на неделю из сообщения без входа: после входа та же неделя того же сайта (#2245)", async () => {
    const link = "/analytics/weeks/2026-12-21?project=other";
    setup(link, { me: vi.fn().mockResolvedValue(null) });
    await screen.findByRole("heading", { name: "Вход в кабинет" });
    document.body.innerHTML = "";
    setup("/", { me: vi.fn().mockResolvedValue(me) }); // вошли, в кабинете выбран сайт «c»
    await screen.findByText("неделя");
    expect(where()).toBe(link);
  });

  it("свой выход ничего не запоминает и не пишет «Сеанс закончился»", async () => {
    setup("/", { me: vi.fn().mockResolvedValue(me), logout: vi.fn().mockResolvedValue(undefined) });
    await userEvent.click(await screen.findByText("выйти"));
    await screen.findByRole("heading", { name: "Вход в кабинет" });
    expect(screen.queryByText(/Сеанс закончился/)).toBeNull();
    expect(sessionStorage.getItem("echo.returnTo")).toBeNull();
  });

  it("выход с внутренней страницы не возвращает на нее при следующем входе", async () => {
    // выход с «/brief»: страница меняется на вход, запись возврата не появляется
    function Out() {
      const { logout } = useSession();
      return <button onClick={() => void logout().catch(() => {})}>выйти отсюда</button>;
    }
    render(
      <ApiProvider api={{ me: vi.fn().mockResolvedValue(me), logout: vi.fn().mockResolvedValue(undefined), authMethods: vi.fn().mockResolvedValue({ yandex: true, email: false }) } as unknown as Api}>
        <SessionProvider>
          <MemoryRouter initialEntries={["/brief"]}>
            <Routes>
              <Route path="/login" element={<Login />} />
              <Route element={<RequireAuth />}>
                <Route path="admin/:section/*" element={<p>управление</p>} />
              <Route path="overview" element={<p>сайт</p>} />
              <Route path="brief" element={<Out />} />
              </Route>
            </Routes>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    await userEvent.click(await screen.findByText("выйти отсюда"));
    await screen.findByRole("heading", { name: "Вход в кабинет" });
    await waitFor(() => expect(sessionStorage.getItem("echo.returnTo")).toBeNull());
  });

  it("экран входа и «/» не запоминаются как место возврата", async () => {
    setup("/", { me: vi.fn().mockResolvedValue(null) });
    await screen.findByRole("heading", { name: "Вход в кабинет" });
    expect(sessionStorage.getItem("echo.returnTo")).toBeNull();
  });
});

describe("истекший сеанс и несохраненные правки анкеты (#694)", () => {
  it("правки анкеты есть: экран входа говорит, что они вернутся; после входа тем же человеком правки на месте", async () => {
    let logged = true;
    const meFn = vi.fn().mockImplementation(async () => (logged ? me : null));
    setup("/brief", { me: meFn });
    await screen.findByText("анкета");
    saveSectionDraft("u|c", "rules", { tone: { base: "", value: "Спокойно" } });
    logged = false;
    emitUnauthorized();
    expect(await screen.findByText(/Несохраненные правки анкеты остались в этой вкладке/)).toBeTruthy();
    expect(screen.queryByText(/не успели сохранить, не сохранилось/)).toBeNull();
    expect(loadSectionDraft("u|c", "rules")?.tone.value).toBe("Спокойно");
  });

  it("в той же вкладке вошел другой человек: правки прежнего стерты", async () => {
    saveSectionDraft("u-old|c", "rules", { tone: { base: "", value: "чужое" } });
    saveSectionDraft("u|c", "rules", { tone: { base: "", value: "свое" } });
    setup("/brief", { me: vi.fn().mockResolvedValue(me) });
    await screen.findByText("анкета");
    expect(loadSectionDraft("u-old|c", "rules")).toBeNull();
    expect(loadSectionDraft("u|c", "rules")?.tone.value).toBe("свое");
  });

  it("свой выход стирает правки анкеты", async () => {
    saveSectionDraft("u|c", "rules", { tone: { base: "", value: "свое" } });
    setup("/", { me: vi.fn().mockResolvedValue(me), logout: vi.fn().mockResolvedValue(undefined) });
    await userEvent.click(await screen.findByText("выйти"));
    await screen.findByRole("heading", { name: "Вход в кабинет" });
    expect(loadSectionDraft("u|c", "rules")).toBeNull();
  });
});

describe("Начальная страница кабинета", () => {
  const owner: Me = { ...me, platform_role: "super_admin" };
  const sites = (...roles: Project["role"][]) => roles.map((role, i): Project => ({ id: `p${i}`, name: "Сайт", slug: `s${i}`, role, site_url: null, current: i === 0 }));
  it.each([
    [owner, "/admin/clients"],
    [{ ...me, platform_role: "admin", admin_sections: ["clients"] }, "/admin/clients"],
    [{ ...me, platform_role: "admin", admin_sections: ["leads"] }, "/admin/leads"],
    [{ ...me, platform_role: "admin", admin_sections: ["clients"], projects: sites("owner", "member", "team_viewer") }, "/admin/clients"],
    [{ ...me, platform_role: "admin", admin_sections: ["clients"], projects: sites("owner", "owner") }, "/admin/clients"],
    [{ ...me, platform_role: "admin", admin_sections: ["finance"], projects: sites("owner", "owner") }, "/sites"],
    [{ ...me, platform_role: "admin", admin_sections: [], projects: sites("owner", "owner") }, "/sites"],
    [{ ...me, platform_role: "admin", projects: sites("owner", "owner"), support: { expires_at: "2030-01-01" } }, "/"],
    [{ ...owner, projects: sites("owner", "owner") }, "/admin/clients"],
    [{ ...me, platform_role: "admin", admin_sections: ["finance"] }, "/admin/finance/view"],
    [{ ...me, platform_role: "admin", admin_sections: ["team"] }, "/"],
    // страницы дальше шестой только на выбор: сами при входе не открываются
    [{ ...me, platform_role: "admin", admin_sections: ["ai_keys", "audit"] }, "/"],
    [{ ...owner, support: { expires_at: "2030-01-01" } }, "/"],
    [me, "/"],
  ] as const)("выбирает маршрут по разрешенным разделам %#", async (user, home) => {
    setup("/", { me: vi.fn().mockResolvedValue(user) });
    await screen.findByText(home === "/" ? "выйти" : home === "/sites" ? "список сайтов" : "управление");
    expect(where()).toBe(home);
  });

  describe("выбранная стартовая страница (Issue #1671)", () => {
    const ours: Project = { id: "ours", name: "Echo AI", slug: "e", role: "team_viewer", team_shared: true, site_url: "https://echo-ai.tech", current: false };
    const boss: Me = { ...owner, projects: [...sites("owner"), ours] };

    it.each([
      [{ ...boss, start_page: "log" }, "/admin/audit"],
      [{ ...boss, start_page: "tests" }, "/admin/clients?tab=tests"],
      // раздел закрыли, ключ незнаком или сайта больше нет: по открытым разделам
      [{ ...me, platform_role: "admin", admin_sections: ["leads"], start_page: "clients" }, "/admin/leads"],
      [{ ...me, platform_role: "admin", admin_sections: ["clients"], start_page: "tests" }, "/admin/clients"],
      [{ ...boss, start_page: "что-то" }, "/admin/clients"],
      [{ ...owner, start_page: "site" }, "/admin/clients"],
      [{ ...owner, projects: [{ ...ours, archived: true }], start_page: "site" }, "/admin/clients"],
      [{ ...owner, projects: [{ ...ours, test: true }], start_page: "site" }, "/admin/clients"],
      [{ ...owner, projects: [{ ...ours, site_url: null }], start_page: "site" }, "/admin/clients"],
      [{ ...me, start_page: "clients" }, "/"],
    ] as const)("открывается, пока доступна %#", async (user, home) => {
      setup("/", { me: vi.fn().mockResolvedValue(user) });
      await waitFor(() => expect(where()).toBe(home));
      await screen.findByText(home === "/" ? "выйти" : "управление");
    });

    it("обзор нашего сайта: кабинет сначала переключается на него", async () => {
      const api = {
        me: vi.fn().mockImplementation(async (project?: string) => ({ ...boss, start_page: "site", client: { ...me.client, id: project ?? "c" } })),
        selectProject: vi.fn().mockResolvedValue(ours),
      };
      setup("/", api);
      expect(await screen.findByText("сайт")).toBeTruthy();
      expect(where()).toBe("/overview");
      expect(api.selectProject.mock.calls).toEqual([["ours"]]);
      expect(api.me).toHaveBeenLastCalledWith("ours");
    });

    it("сайт не открылся: страница по правам", async () => {
      setup("/", { me: vi.fn().mockResolvedValue({ ...boss, start_page: "site" }), selectProject: vi.fn().mockRejectedValue(new ApiRequestError("project_not_found", 404)) });
      expect(await screen.findByText("управление")).toBeTruthy();
      expect(where()).toBe("/admin/clients");
    });

    it("сайт не отвечает: через 15 секунд страница по правам, поздний ответ с нее не уводит", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        let answer: () => void = () => {};
        const selectProject = vi.fn().mockImplementation(() => new Promise((r) => (answer = () => r(ours))));
        setup("/", { me: vi.fn().mockImplementation(async (project?: string) => ({ ...boss, start_page: "site", client: { ...me.client, id: project ?? "c" } })), selectProject });
        await waitFor(() => expect(selectProject).toHaveBeenCalled());
        await act(async () => vi.advanceTimersByTime(14_000));
        expect(where()).toBe("/");
        await act(async () => vi.advanceTimersByTime(1_500));
        expect(where()).toBe("/admin/clients");
        await act(async () => answer());
        expect(where()).toBe("/admin/clients");
      } finally {
        vi.useRealTimers();
      }
    });

    // selectProject: молчит выбор сайта; me: выбор прошел, молчит чтение кабинета
    it.each(["selectProject", "me"] as const)("поздний ответ %s сайт уже не переключает, сервер возвращен к показанному", async (silent) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        let answer: () => void = () => {};
        const later = <T,>(value: T) => new Promise<T>((r) => (answer = () => r(value)));
        const meFor = (project?: string) => ({ ...boss, start_page: "site", client: { ...me.client, id: project ?? "c" } });
        const api = {
          me: vi.fn().mockImplementation((project?: string) => (silent === "me" && project === "ours" ? later(meFor(project)) : Promise.resolve(meFor(project)))),
          selectProject: vi.fn().mockImplementation((id: string) => (silent === "selectProject" && id === "ours" ? later(ours) : Promise.resolve(ours))),
        };
        setup("/", api);
        await waitFor(() => expect(api[silent]).toHaveBeenCalledWith("ours"));
        await act(async () => vi.advanceTimersByTime(15_500));
        expect(where()).toBe("/admin/clients");
        await act(async () => answer());
        await waitFor(() => expect(api.selectProject.mock.calls).toEqual([["ours"], ["c"]]));
        expect(activeProject()).toBe("c");
        expect(where()).toBe("/admin/clients");
      } finally {
        vi.useRealTimers();
      }
    });

    it.each([true, false])("«Назад» и «Вперед», пока сайт открывается: прежнее ожидание не уводит и сайт не переключает (первый ответ пришел: %s)", async (early) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        const answers: (() => void)[] = [];
        const selectProject = vi.fn().mockImplementation((id: string) => (id === "ours" ? new Promise((r) => answers.push(() => r(ours))) : Promise.resolve(ours)));
        setup(["/admin/team", "/"], { me: vi.fn().mockImplementation(async (project?: string) => ({ ...boss, start_page: "site", client: { ...me.client, id: project ?? "c" } })), selectProject });
        await waitFor(() => expect(answers).toHaveLength(1));
        await act(async () => vi.advanceTimersByTime(5_000));
        act(() => step(-1));
        expect(where()).toBe("/admin/team");
        if (early) {
          await act(async () => answers[0]());
          await waitFor(() => expect(selectProject).toHaveBeenLastCalledWith("c"));
          expect(activeProject()).toBe("c");
        }
        act(() => step(1));
        await waitFor(() => expect(answers).toHaveLength(2));
        await act(async () => vi.advanceTimersByTime(11_000)); // предел первого ожидания прошел, второго еще нет
        expect(where()).toBe("/");
        await act(async () => answers[1]());
        await waitFor(() => expect(where()).toBe("/overview"));
        expect(activeProject()).toBe("ours");
      } finally {
        vi.useRealTimers();
      }
    });

    it("потеря входа на «Моих сайтах» возвращает туда же, а не на выбранную страницу", async () => {
      rememberReturn("/sites");
      setup("/", { me: vi.fn().mockResolvedValue({ ...me, platform_role: "admin", admin_sections: ["leads"], projects: sites("owner", "owner"), start_page: "leads" }) });
      expect(await screen.findByText("список сайтов")).toBeTruthy();
    });

    it("сервер ждет код: список сайтов еще пуст, выбор остается до ввода кода", async () => {
      let code = false;
      const api = {
        me: vi.fn().mockImplementation(async (project?: string) => code ? { ...boss, start_page: "site", admin_mfa: "ok", client: { ...me.client, id: project ?? "c" } }
          : { ...boss, start_page: "site", admin_mfa: "verify", projects: [] }),
        selectProject: vi.fn().mockResolvedValue(ours),
      };
      setup("/", api);
      await screen.findByText("выйти");
      expect(where()).toBe("/");
      code = true;
      act(() => emitProjectChanged());
      expect(await screen.findByText("сайт")).toBeTruthy();
      expect(api.selectProject).toHaveBeenCalledWith("ours");
    });

    it("страница, с которой человек ушел, важнее выбранной", async () => {
      sessionStorage.setItem("echo.returnTo", JSON.stringify({ path: "/articles/7", at: Date.now(), drafts: {} }));
      const selectProject = vi.fn();
      setup("/", { me: vi.fn().mockResolvedValue({ ...boss, start_page: "site" }), selectProject });
      expect(await screen.findByText("статья")).toBeTruthy();
      expect(selectProject).not.toHaveBeenCalled();
    });
  });

  it.each(["?connected=github&choose=1", "?connect_error=denied&provider=google"])("возврат с подключения %s попадает на сайт", async (query) => {
    setup("/" + query, { me: vi.fn().mockResolvedValue(owner) });
    await waitFor(() => expect(where()).toBe("/overview" + query));
  });

  it.each(["/admin/team", "/overview"])("сохраненный адрес %s важнее начального экрана", async (path) => {
    rememberReturn(path);
    setup("/", { me: vi.fn().mockResolvedValue(owner) });
    await waitFor(() => expect(where()).toBe(path));
  });
});
