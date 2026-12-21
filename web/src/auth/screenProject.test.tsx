// Экран делает несколько запросов подряд, а сайт вкладки за это время сменили (Issue #1269): следующий запрос прежнего
// экрана не уходит в новый сайт, а человек видит, что сохранение прервано. Проверяется на настоящих createHttpApi, SessionProvider, Layout и QuickSite.
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";
import { createHttpApi } from "../api/client";
import { ApiProvider, useApi } from "../api/context";
import { setActiveProject, setTabView } from "../api/project";
import type { Api } from "../api/types";
import Layout from "../screens/Layout";
import { QuickSite } from "../screens/QuickSite";
import { ToastHost } from "../ui/kit";
import { RequireAuth, SessionProvider, useSession } from "./session";

const A = "11111111-1111-1111-1111-111111111111";
const B = "22222222-2222-2222-2222-222222222222";
const X = "99999999-9999-9999-9999-999999999999";

function server() {
  let release: () => void = () => {};
  const slow = new Promise<void>((r) => (release = r));
  const s = { support: false, calls: [] as string[], total: 0, release: () => release() };
  const list = (current: string) =>
    [B, A].map((id) => ({ id, name: id === A ? "Альфа" : "Бета", slug: id === A ? "a" : "b", role: "owner", site_url: null, current: id === current }));
  const fetchFn = (async (url: string, init?: RequestInit) => {
    const path = new URL(url).pathname;
    const method = init?.method ?? "GET";
    const header = (init?.headers as Record<string, string>)["X-Echo-Project"] ?? null;
    const client = s.support ? X : (header ?? A);
    const support = s.support;
    s.total += 1;
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { "X-Echo-Client": client, "X-Echo-Support": support ? "1" : "0" } });
    if (path === "/api/me") {
      return json({
        user: { id: "u1", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
        client: { id: client, name: client === A ? "Альфа" : client === B ? "Бета" : "Клиент Икс", slug: "s" },
        projects: support ? [] : list(client),
        platform_role: "admin",
        admin_sections: [],
        admin_mfa: "off",
        membership_role: "owner",
        support: support ? { expires_at: new Date(Date.now() + 1e6).toISOString() } : null,
        connections: [],
        site: null,
      });
    }
    if (path === "/api/projects/current") return json(list(B)[0]);
    if (path === "/api/site/probe") {
      await slow;
      s.calls.push(`${method} ${path} ${client}`);
      return json({ engine: "wordpress" });
    }
    if (path === "/api/site" && method === "PUT") {
      s.calls.push(`${method} ${path} ${client} ${(JSON.parse(String(init?.body)) as { url: string }).url}`);
      return json({ url: "x" });
    }
    if (path === "/api/brief" && method === "PUT") {
      s.calls.push(`${method} ${path} ${client}`);
      return json({ data: {}, updated_at: null });
    }
    return json({ error: "not_found" }, 404);
  }) as unknown as typeof fetch;
  return { s, fetchFn };
}

let session: ReturnType<typeof useSession>;
/** API первого открытого экрана: его замыкания живут и после смены сайта. */
let firstScreen: Api | null;
let lastScreen: Api | null;
function Screen() {
  session = useSession();
  const api = useApi();
  firstScreen ??= api;
  lastScreen = api;
  return <QuickSite />;
}

function show(fetchFn: typeof fetch) {
  render(
    <ApiProvider api={createHttpApi("http://api.test", fetchFn)}>
      <SessionProvider>
        <MemoryRouter initialEntries={["/start"]}>
          <Routes>
            <Route element={<RequireAuth />}>
              <Route element={<Layout />}>
                <Route path="start" element={<Screen />} />
              </Route>
            </Route>
          </Routes>
          <ToastHost />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}
const at = () => (session.state.status === "ready" ? session.state.me.client.id : session.state.status);
const settle = () => act(async () => void (await new Promise((r) => setTimeout(r, 30))));

beforeEach(() => {
  sessionStorage.clear();
  setActiveProject(null);
  setTabView(null);
  firstScreen = null;
});

describe("код прежнего экрана после смены кабинета (Issue #1269)", () => {
  it("проба адреса на сайте A ответила после открытия сайта B: в B записи нет, человек предупрежден, B остается открытым", async () => {
    const { s, fetchFn } = server();
    show(fetchFn);
    await userEvent.type(await screen.findByLabelText("Адрес сайта"), "alfa.ru");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить сайт" }));
    await act(async () => session.switchProject(B));
    expect(at()).toBe(B);
    await act(async () => s.release());
    expect(await screen.findByText(/пока сохранялись изменения сайта «Альфа»/)).toBeTruthy();
    await settle();
    expect(s.calls).toEqual([`POST /api/site/probe ${A}`]);
    expect(at()).toBe(B);
    await userEvent.click(screen.getByRole("button", { name: "Понятно" }));
    expect(screen.queryByText(/пока сохранялись изменения/)).toBeNull();
    // новый экран пишет в свой сайт
    await userEvent.type(screen.getByLabelText("Адрес сайта"), "beta.ru");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить сайт" }));
    await waitFor(() => expect(s.calls).toHaveLength(3));
    expect(s.calls[2]).toMatch(new RegExp(`^PUT /api/site ${B} .*beta\\.ru`));
  });

  it("перечитывание /api/me того же кабинета клиент API экрана не меняет: экраны не перезапускают загрузку", async () => {
    const { fetchFn } = server();
    show(fetchFn);
    await waitFor(() => expect(at()).toBe(A));
    const before = lastScreen;
    await act(async () => session.refreshQuiet());
    await act(async () => session.refresh());
    expect(lastScreen).toBe(before);
    await act(async () => session.switchProject(B));
    expect(lastScreen).not.toBe(before);
  });

  it("экран клиента из поддержки после ее конца не читает и не пишет свой проект админа", async () => {
    const { s, fetchFn } = server();
    s.support = true;
    show(fetchFn);
    await waitFor(() => expect(at()).toBe(X));
    s.support = false;
    await act(async () => session.refreshQuiet());
    expect(at()).toBe(A);
    const total = s.total;
    await act(async () => {
      await expect(firstScreen!.saveBrief({} as never)).rejects.toMatchObject({ code: "project_changed" });
      await expect(firstScreen!.getBrief()).rejects.toMatchObject({ code: "project_changed" });
    });
    await settle();
    expect(s.total).toBe(total);
  });
});
