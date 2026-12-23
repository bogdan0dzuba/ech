// Потеря входа: ошибка входа не пропадает (Issue #573), истекший сеанс не теряет молча место и сообщает о себе (Issue #575).
// Экран входа настоящий (Login), маршруты как в App.tsx.
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { emitUnauthorized } from "../api/events";
import type { Api, Me, Project } from "../api/types";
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

function Where() {
  const l = useLocation();
  return <output aria-label="адрес">{l.pathname + l.search}</output>;
}
function Home() {
  const { logout } = useSession();
  return <button onClick={() => void logout().catch(() => {})}>выйти</button>;
}

function setup(path: string, api: Partial<Api>) {
  const full = { authMethods: vi.fn().mockResolvedValue({ yandex: true, email: false }), ...api };
  render(
    <ApiProvider api={full as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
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
    ["signup_closed", /Регистрация сейчас закрыта/],
    ["disabled", /аккаунт отключен/],
    ["oauth_failed", /Вход через Яндекс сейчас не сработал/],
  ])("сервер вернул на «/?auth_error=%s»: на экране входа видна причина", async (code, text) => {
    setup(`/?auth_error=${code}`, { me: vi.fn().mockResolvedValue(null) });
    expect(await screen.findByText(text)).toBeTruthy();
    expect(where()).toBe(`/login?auth_error=${code}`);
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
    [{ ...me, platform_role: "admin", admin_sections: ["finance"] }, "/admin/finance/business"],
    [{ ...me, platform_role: "admin", admin_sections: ["team"] }, "/"],
    [{ ...owner, support: { expires_at: "2030-01-01" } }, "/"],
    [me, "/"],
  ] as const)("выбирает маршрут по разрешенным разделам %#", async (user, home) => {
    setup("/", { me: vi.fn().mockResolvedValue(user) });
    await screen.findByText(home === "/" ? "выйти" : home === "/sites" ? "список сайтов" : "управление");
    expect(where()).toBe(home);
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
