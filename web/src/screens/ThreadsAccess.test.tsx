import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { normalizeThreads } from "../api/client";
import { ApiProvider } from "../api/context";
import { setActiveProject } from "../api/project";
import { ApiRequestError, type Api, type Me, type ThreadsAccess as Access } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { THREADS_CONSENT_TEXT, THREADS_CONSENT_VERSION } from "../threadsChannel";
import type { ChannelState } from "./channelState";
import { ThreadsAccess } from "./ThreadsAccess";

const me: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: null, email: null, yandex_linked: false },
  client: { id: "a", name: "Проект", slug: "a" }, platform_role: "client", membership_role: "owner",
  admin_sections: [], connections: [], site: null,
};
const empty: Access = { status: "none", reason: null, profile: null, profile_url: null, checked_at: null, autopost: false, available: true, ready: true, consent_version: THREADS_CONSENT_VERSION, problem: null };
const connected: Access = { ...empty, version: "v1", status: "active", profile: "echo.ai", profile_url: "https://www.threads.com/@echo.ai", autopost: true };

let row: ChannelState | null = null;
let at = "";
function Ready() {
  const loc = useLocation();
  at = loc.pathname + loc.search + loc.hash;
  return useSession().state.status === "ready" ? <ThreadsAccess onState={(s) => { row = s; }} /> : null;
}
async function show(over: Record<string, unknown> = {}, path = "/connect", user: Me = me) {
  row = null;
  const api = { me: vi.fn().mockResolvedValue(user), getThreadsAccess: vi.fn().mockResolvedValue(empty), ...over };
  const view = render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter initialEntries={[path]}><Ready /></MemoryRouter></SessionProvider></ApiProvider>);
  await waitFor(() => expect(row && row.status !== "loading").toBe(true));
  return view;
}
const get = (value: Access) => ({ getThreadsAccess: vi.fn().mockResolvedValue(value) });
const button = (name: string) => screen.getByRole("button", { name });

afterEach(() => { setActiveProject(null); vi.unstubAllGlobals(); });

describe("Профиль Threads", () => {
  it("кнопка ведет на вход в Threads, согласие видно до нее", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    const startThreads = vi.fn().mockResolvedValue({ url: "https://threads.com/oauth/authorize?x=1" });
    await show({ startThreads });
    expect(screen.getByText(THREADS_CONSENT_TEXT)).toBeTruthy();
    await userEvent.click(button("Разрешить и подключить"));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://threads.com/oauth/authorize?x=1"));
    expect(startThreads).toHaveBeenCalledWith(THREADS_CONSENT_VERSION);
  });

  it("закрыт или не настроен: строки нет, а подключенный профиль виден и отключается", async () => {
    for (const over of [{ available: false }, { ready: false }]) {
      const view = await show(get({ ...empty, ...over }));
      expect(row?.hidden).toBe(true);
      expect(screen.queryByText("Профиль Threads")).toBeNull();
      view.unmount();
    }
    const own = await show(get({ ...connected, status: "needs_action", reason: "token_invalid" }));
    expect(button("Подключить заново")).toBeTruthy(); // есть кнопка, помощь не зовем
    expect(screen.queryByText("напишите нам")).toBeNull();
    own.unmount();
    await show(get({ ...connected, status: "needs_action", reason: "token_invalid", ready: false }));
    expect(row).toMatchObject({ hidden: false, status: "needs_action", name: "@echo.ai", alert: true });
    // кнопки нет, поэтому сказано, к кому идти
    expect(screen.getByText(/доступ: его отозвали или он истек/)).toBeTruthy();
    expect(screen.getByText("напишите нам")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Подключить заново" })).toBeNull();
    expect(button("Отключить")).toBeTruthy();
  });

  it("возврат из Threads: итог по ответу сервера, адрес очищается", async () => {
    const ok = await show(get(connected), "/connect?threads=ok#threads");
    await screen.findByText("Профиль подключен, посты о новых статьях включены.");
    expect(at).toBe("/connect#threads");
    ok.unmount();
    const fake = await show({}, "/connect?threads=ok#threads");
    expect(screen.queryByText(/Профиль подключен,/)).toBeNull();
    fake.unmount();
    const denied = await show({}, "/connect?threads=denied&step=x#threads");
    expect(screen.getByText("Вы не дали разрешение в Threads. Профиль не подключен.")).toBeTruthy();
    expect(at).toBe("/connect?step=x#threads");
    denied.unmount();
    await show(get({ ...empty, ready: false }), "/connect?threads=%3Cb%3E");
    expect(screen.getByText("Не получилось. Повторите позже.")).toBeTruthy();
    expect(row?.hidden).toBe(false);
  });

  it("выключатель, проверка и отключение", async () => {
    const user = userEvent.setup();
    const setThreadsAutopost = vi.fn().mockResolvedValue({ ...connected, autopost: false });
    const checkThreadsAccess = vi.fn().mockResolvedValueOnce({ ...connected, problem: "network" }).mockRejectedValueOnce(new ApiRequestError("rate_limited", 429)).mockResolvedValue(connected);
    const disconnectThreads = vi.fn().mockResolvedValue({ disconnected: true });
    const getThreadsAccess = vi.fn().mockResolvedValueOnce(connected).mockResolvedValue(empty);
    await show({ getThreadsAccess, setThreadsAutopost, checkThreadsAccess, disconnectThreads });
    await user.click(screen.getByRole("checkbox"));
    await screen.findByText(/Посты выключены/);
    expect(row?.muted).toBe(true);
    await user.click(button("Проверить"));
    await screen.findByText("Threads не отвечает. Повторите позже.");
    await user.click(button("Проверить"));
    await screen.findByText(/Только что проверяли/);
    await user.click(button("Проверить"));
    await screen.findByText("Все в порядке.");
    await user.click(button("Отключить"));
    expect(disconnectThreads).not.toHaveBeenCalled();
    await user.click(button("Да, отключить"));
    await screen.findByText(/Профиль отключен, доступ у нас стерт/);
    expect(disconnectThreads).toHaveBeenCalledWith("v1");
  });

  it("участник видит состояние без управления, старая сборка подключить не дает", async () => {
    const view = await show(get(connected), "/connect", { ...me, membership_role: "member" });
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(row?.pause).toBeUndefined();
    view.unmount();
    await show(get({ ...empty, consent_version: "новее" }));
    expect((button("Разрешить и подключить") as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("Кабинет обновился. Перезагрузите страницу.")).toBeTruthy();
  });

  it("чужой адрес и неизвестное состояние не принимаются", () => {
    expect(normalizeThreads({ ...connected, profile_url: "javascript:alert(1)" }).profile_url).toBeNull();
    expect(normalizeThreads(connected)).toEqual(connected);
    expect(() => normalizeThreads({ status: "odd" })).toThrow();
  });
});
