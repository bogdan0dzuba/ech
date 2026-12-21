// Вкладка кабинета и режим «поддержка» (A10-01, A10-07, Issue #623). Сервер заглушен по правилам настоящего
// (app/echo_api/api_routes.py, current): при действующей поддержке заголовок другого проекта дает 409 project_mismatch,
// /api/me отвечает кабинетом поддержки; изменяющий запрос админа без проекта вкладки дает 400 project_required;
// каждый ответ кабинета называет клиента (X-Echo-Client) и признак поддержки (X-Echo-Support).
// Сторону сервера проверяет app/tests/test_support_tab_project.py.
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";
import { createHttpApi } from "../api/client";
import { ApiProvider } from "../api/context";
import { activeProject, setActiveProject, setTabView } from "../api/project";
import Brief from "../screens/Brief";
import { BriefPart } from "../screens/BriefPart";
import Layout from "../screens/Layout";
import { ToastHost } from "../ui/kit";
import { RequireAuth, SessionProvider } from "./session";

const P1 = "11111111-1111-1111-1111-111111111111";
const X = "99999999-9999-9999-9999-999999999999";

function server() {
  const s = {
    support: false,
    of: X, // клиент поддержки
    supportMs: 30 * 60000,
    briefs: { [P1]: { company: "Свой бриф Echo AI" }, [X]: { company: "ООО Клиент Икс", services: "Окна и двери" } } as Record<string, Record<string, string>>,
    puts: [] as { project: string | null; into: string }[],
    calls: [] as { method: string; path: string; project: string | null }[],
  };
  const json = (body: unknown, status: number, client: string | null) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json", ...(client ? { "X-Echo-Client": client, "X-Echo-Support": s.support ? "1" : "0" } : {}) },
    });
  const me = (id: string) => ({
    user: { id: "u1", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
    client: { id, name: id === P1 ? "Echo AI (свой проект)" : "Клиент Икс", slug: id === P1 ? "echo-ai" : "klient-x" },
    projects: s.support ? [] : [{ id: P1, name: "Echo AI (свой проект)", slug: "echo-ai", role: "owner", site_url: null, current: true }],
    platform_role: "super_admin",
    admin_sections: [],
    admin_mfa: "off",
    membership_role: s.support ? "member" : "owner",
    support: s.support ? { expires_at: new Date(Date.now() + s.supportMs).toISOString() } : null,
    connections: [],
    google_available: false,
    google_offered: [],
    google_capabilities: {},
    site: null,
  });
  const fetchFn = (async (url: string, init?: RequestInit) => {
    const path = new URL(url).pathname;
    const method = init?.method ?? "GET";
    const header = (init?.headers as Record<string, string> | undefined)?.["X-Echo-Project"] ?? null;
    s.calls.push({ method, path, project: header });
    if (s.support) {
      if (header && header !== s.of && path !== "/api/me") return json({ error: "project_mismatch" }, 409, s.of);
      if (method !== "GET") return json({ error: "support_read_only" }, 403, s.of);
    } else if (method !== "GET" && !header) {
      return json({ error: "project_required" }, 400, null);
    }
    const client = s.support ? s.of : (header ?? P1);
    if (path === "/api/me") return json(me(client), 200, client);
    if (path === "/api/brief" && method === "GET") return json({ data: s.briefs[client], updated_at: "2026-12-16T09:00:00+00:00" }, 200, client);
    if (path === "/api/brief" && method === "PUT") {
      const data = (JSON.parse(String(init?.body)) as { data: Record<string, string> }).data;
      s.briefs[client] = { ...s.briefs[client], ...data };
      s.puts.push({ project: header, into: client });
      return json({ data: s.briefs[client], updated_at: "2026-12-16T10:00:00+00:00" }, 200, client);
    }
    return json({ error: "not_found" }, 404, client);
  }) as unknown as typeof fetch;
  return { s, fetchFn };
}

function show(fetchFn: typeof fetch, at = "/start") {
  const api = createHttpApi("http://api.test", fetchFn);
  render(
    <ApiProvider api={api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[at]}>
          <Routes>
            <Route element={<RequireAuth />}>
              <Route element={<Layout />}>
                <Route path="start" element={<p>начало</p>} />
                <Route path="brief" element={<Brief />} />
                <Route path="part" element={<BriefPart section="contact" />} />
                <Route path="settings" element={<Brief />} />
              </Route>
            </Route>
          </Routes>
          <ToastHost />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}

const companyField = () => screen.findByLabelText(/Чем занимается компания/) as Promise<HTMLTextAreaElement>;

beforeEach(() => {
  setActiveProject(null);
  setTabView(null);
  sessionStorage.clear();
});

describe("вкладка и режим поддержки (A10-01, Issue #623)", () => {
  it("поддержка началась в другой вкладке: бриф клиента не показывается под своим проектом, вкладка перечитывает кабинет", async () => {
    const { s, fetchFn } = server();
    show(fetchFn, "/brief");
    expect((await companyField()).value).toBe("Свой бриф Echo AI");
    expect(activeProject()).toBe(P1);
    // все загрузки экрана завершены (карточка облачного брифа в заглушке отвечает 404): иначе ее поздний ответ сам
    // переключил бы вкладку раньше нажатия «Сохранить», и тест зависел бы от скорости машины
    await screen.findByText("Не удалось загрузить текст для ИИ-автора");

    // в другой вкладке админ вошел в режим поддержки клиента X; эта вкладка что-то перечитывает
    s.support = true;
    await userEvent.type(await companyField(), " и правка");
    await userEvent.click(screen.getAllByRole("button", { name: "Сохранить раздел" })[0]);
    // ответ 409 project_mismatch ведет к перечитыванию /api/me: вкладка показывает кабинет X с плашкой поддержки
    expect(await screen.findByText(/режим поддержки: только просмотр/)).toBeTruthy();
    expect(screen.getAllByText(/Клиент Икс/).length).toBeGreaterThan(0);
    // экраны смонтированы заново: бриф X только для просмотра, кнопки сохранения нет, в X ничего не записано
    const field = await companyField();
    await waitFor(() => expect(field.value).toBe("ООО Клиент Икс"));
    expect(field.readOnly).toBe(true);
    expect(screen.queryByRole("button", { name: "Сохранить раздел" })).toBeNull();
    expect(s.puts).toEqual([]);
    expect(s.briefs[P1].company).toBe("Свой бриф Echo AI");
    expect(activeProject()).toBeNull(); // в режиме поддержки проекта вкладки нет
  });

  it("поддержку завершили в другой вкладке: ответ по другому клиенту отбрасывается, вкладка перечитывает /api/me", async () => {
    const { s, fetchFn } = server();
    s.support = true;
    show(fetchFn, "/start");
    await screen.findByText(/режим поддержки: только просмотр/);
    s.support = false; // выход из режима в другой вкладке: cookie поддержки больше нет
    await userEvent.click(screen.getAllByRole("link", { name: "Настройки" })[0]);
    // бриф без заголовка проекта сервер отдал по своему проекту админа (X-Echo-Client = P1, поддержки нет): экран под
    // плашкой поддержки его не показывает, вкладка перечитывает /api/me и возвращается в свой проект
    await waitFor(() => expect(screen.queryByText(/режим поддержки: только просмотр/)).toBeNull());
    const field = await companyField();
    await waitFor(() => expect(field.value).toBe("Свой бриф Echo AI"));
    expect(field.readOnly).toBe(false);
    const order = s.calls.map((c) => `${c.path}:${c.project ?? "-"}`);
    const first = order.indexOf("/api/brief:-");
    expect(first).toBeGreaterThan(0);
    expect(order.slice(first + 1)).toContain("/api/me:-"); // после ответа по другому клиенту перечитан /api/me
    expect(order.slice(first + 1)).toContain(`/api/brief:${P1}`); // экран своего проекта читает уже с проектом вкладки
  });

  it("конец поддержки по сроку: вкладка сама уходит из кабинета клиента, запись не уходит в свой проект", async () => {
    const { s, fetchFn } = server();
    s.support = true;
    s.supportMs = 200;
    show(fetchFn, "/brief");
    expect((await companyField()).value).toBe("ООО Клиент Икс");
    expect(await screen.findByText(/режим поддержки: только просмотр/)).toBeTruthy();
    // срок вышел: таймер вкладки перечитывает /api/me, вкладка возвращается в свой проект
    s.support = false;
    await waitFor(() => expect(screen.queryByText(/режим поддержки: только просмотр/)).toBeNull(), { timeout: 4000 });
    const field = await companyField();
    await waitFor(() => expect(field.value).toBe("Свой бриф Echo AI"));
    expect(field.readOnly).toBe(false);
    expect(activeProject()).toBe(P1);
    expect(s.briefs[P1].company).toBe("Свой бриф Echo AI");
  });

  it("разделы анкеты на других экранах (каналы, контакт) в поддержке тоже только для чтения", async () => {
    const { s, fetchFn } = server();
    s.support = true;
    show(fetchFn, "/part");
    expect(await screen.findByText(/режим поддержки: только просмотр/)).toBeTruthy();
    const phone = (await screen.findByLabelText(/Телефон/)) as HTMLInputElement;
    expect(phone.readOnly).toBe(true);
    expect(screen.queryByRole("button", { name: "Сохранить раздел" })).toBeNull();
  });

  it("поддержка своего же проекта: клиент тот же, экран монтируется заново, несохраненный ввод не остается под плашкой", async () => {
    const { s, fetchFn } = server();
    show(fetchFn, "/brief");
    await screen.findByText("Не удалось загрузить текст для ИИ-автора");
    s.support = true;
    s.of = P1;
    await userEvent.type(await companyField(), " и правка");
    await userEvent.click(screen.getAllByRole("button", { name: "Сохранить раздел" })[0]);
    expect(await screen.findByText(/режим поддержки: только просмотр/)).toBeTruthy();
    await waitFor(async () => expect((await companyField()).value).toBe("Свой бриф Echo AI"));
    expect((await companyField()).readOnly).toBe(true);
    expect(s.puts).toEqual([]);
  });

  it("в режиме поддержки клиент API не отправляет изменяющих запросов кабинета", async () => {
    const { s, fetchFn } = server();
    s.support = true;
    show(fetchFn, "/start");
    await screen.findByText(/режим поддержки: только просмотр/);
    const api = createHttpApi("http://api.test", fetchFn);
    await expect(api.saveBrief({ company: "x" })).rejects.toMatchObject({ code: "support_read_only", status: 403 });
    expect(s.calls.filter((c) => c.method !== "GET")).toEqual([]);
  });
});
