import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { setActiveProject } from "../api/project";
import { ApiRequestError, type Api, type Me, type TelegramAccess as Access } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { TELEGRAM_CONSENT_TEXT, TELEGRAM_CONSENT_VERSION } from "../tgChannel";
import { POLL_MS, TelegramAccess } from "./TelegramAccess";

const me: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: null, email: null, yandex_linked: false },
  client: { id: "a", name: "Проект", slug: "a" }, platform_role: "client", membership_role: "owner",
  admin_sections: [], connections: [], site: null,
};
const CODE = "kanal-AbCdEfGhIjKlMnOpQrStUv";
const empty: Access = {
  status: "none", reason: null, bot: "echo_ai_bot", add_url: "https://t.me/echo_ai_bot?startchannel&admin=post_messages",
  channel: null, channel_title: null, checked_at: null, pending: null, autopost: false, autopost_version: null, site: null, consent_version: TELEGRAM_CONSENT_VERSION, problem: null,
};
const connected: Access = { ...empty, status: "active", channel: "example", channel_title: "Кухни", autopost: true, autopost_version: "v1", site: "https://www.kuhni.example" };
const waiting: Access = { ...empty, pending: { state: "waiting", expires_at: "2030-01-01T00:00:00Z" } };
const found: Access = { ...empty, pending: { state: "found", expires_at: "2030-01-01T00:00:00Z", found_at: "2026-12-21T10:00:00+00:00", channel: "example", channel_title: "Кухни", site: "https://new.example/" } };

function Ready({ project }: { project: string }) {
  return useSession().state.status === "ready" ? <TelegramAccess key={project} /> : null;
}
async function show(user: Me = me, overrides: Record<string, unknown> = {}) {
  const api = { me: vi.fn().mockResolvedValue(user), getTelegramAccess: vi.fn().mockResolvedValue(empty), ...overrides };
  const tree = (project: string) => <ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Ready project={project} /></MemoryRouter></SessionProvider></ApiProvider>;
  const view = render(tree("a"));
  await screen.findByText(/^(Не подключен|Подключен|Нужно действие)$/);
  return { api, unmount: view.unmount, switchProject: () => view.rerender(tree("b")) };
}
const button = (name: string) => screen.getByRole("button", { name });
const get = (value: Access) => ({ getTelegramAccess: vi.fn().mockResolvedValue(value) });

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
  setActiveProject(null);
});

describe("Telegram-канал", () => {
  it("согласие называет сайт из ответа сервера: окно могло помнить прежний", async () => {
    const site = { url: "https://old.example", engine: "tilda", metrika_counter_id: null, webmaster_host_id: null } as Me["site"];
    await show({ ...me, site }, get(found));
    expect((await screen.findByText(/Анонсы будут о статьях сайта/)).textContent).toContain("new.example");
    expect(document.body.textContent).not.toContain("old.example");
  });

  it("ссылка из «Настроек»: карточка остается в виду, пока страница дорастает, и не мешает листать самому", async () => {
    let grow = () => {};
    const disconnect = vi.fn();
    vi.stubGlobal("ResizeObserver", class {
      constructor(cb: () => void) { grow = cb; }
      observe() {}
      disconnect = disconnect;
    });
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    const api = { me: vi.fn().mockResolvedValue(me), getTelegramAccess: vi.fn().mockResolvedValue(empty) };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter initialEntries={["/connect#telegram"]}><Ready project="a" /></MemoryRouter></SessionProvider></ApiProvider>);
    await waitFor(() => expect(scroll).toHaveBeenCalled());
    const before = scroll.mock.calls.length;
    grow(); // карточка выше дочитала свои данные и сдвинула эту
    expect(scroll.mock.calls.length).toBe(before + 1);
    window.dispatchEvent(new Event("wheel"));
    expect(disconnect).toHaveBeenCalled();
  });

  it("участник и поддержка видят состояние без управления и без чужого кода", async () => {
    for (const user of [{ ...me, membership_role: "member" as const }, { ...me, support: { expires_at: "2030-01-01" } }]) {
      for (const state of [waiting, found, connected]) {
        const view = await show(user, get(state));
        expect(screen.queryAllByRole("button")).toHaveLength(0);
        expect(screen.getByText("Каналом управляет владелец проекта.")).toBeTruthy();
        view.unmount();
      }
    }
  });

  it("путь клиента: код, ожидание поста, подтверждение найденного канала", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const confirmTelegram = vi.fn().mockResolvedValue(connected);
    const getTelegramAccess = vi.fn().mockResolvedValueOnce(empty).mockResolvedValueOnce(waiting).mockResolvedValue(found);
    await show(me, { getTelegramAccess, confirmTelegram, issueTelegramCode: vi.fn().mockResolvedValue({ ...waiting, code: CODE }) });
    await user.click(button("Подключить Telegram"));
    expect(await screen.findByText(CODE)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Добавить в Telegram" }).getAttribute("href")).toBe(empty.add_url);
    expect(screen.queryByText(/токен/i)).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS + 50); });
    expect(screen.getByText(CODE)).toBeTruthy(); // поста еще нет: код на месте
    expect(screen.getByText(/Подписчики увидят этот одноразовый код/)).toBeTruthy();
    expect(screen.getByText("удалите пост").closest(".banner")?.textContent).toMatch(/подтвердите найденный канал.*«Канал подключен».*удалите пост/);
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS + 50); });
    expect(screen.getByText("Кухни (@example)")).toBeTruthy();
    expect(screen.queryByText(CODE)).toBeNull();
    expect(screen.getByText(TELEGRAM_CONSENT_TEXT)).toBeTruthy();
    expect(confirmTelegram).not.toHaveBeenCalled(); // найденный канал сам не подключается
    const polls = getTelegramAccess.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS * 3); });
    expect(getTelegramAccess).toHaveBeenCalledTimes(polls); // нашли: опрос закончен
    await user.click(button("Да, разрешить и подключить"));
    await screen.findByText("Подключен");
    expect(screen.getByText("Пост с кодом можно удалить.").closest(".banner")?.textContent).toMatch(/Нажимать «Проверить» не нужно/);
    expect(confirmTelegram).toHaveBeenCalledWith({ found_at: "2026-12-21T10:00:00+00:00", consent: true, consent_version: TELEGRAM_CONSENT_VERSION });
    expect(JSON.stringify({ ...sessionStorage, ...localStorage })).not.toContain(CODE);
  });

  it("сбой опроса не пугает, истекший код останавливает ожидание", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getTelegramAccess = vi.fn().mockResolvedValueOnce(waiting).mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue(empty);
    await show(me, { getTelegramAccess });
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS + 50); });
    expect(screen.getByText(/Ждем код из канала/)).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS + 50); });
    expect(screen.getByText("Код устарел или уже использован. Получите новый.")).toBeTruthy();
    expect(button("Подключить Telegram")).toBeTruthy();
  });

  it("канал подключили в другой вкладке: ошибки о коде нет", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getTelegramAccess = vi.fn().mockResolvedValueOnce(waiting).mockResolvedValue({ ...connected, checked_at: "2026-12-21T10:01:00Z" });
    await show(me, { getTelegramAccess });
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS + 50); });
    expect(screen.getByText("Подключен")).toBeTruthy();
    expect(screen.queryByText(/Код устарел/)).toBeNull();
  });

  it("отмена и уход со страницы прекращают опрос", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const view = await show(me, get(waiting));
    await user.click(button("Отмена"));
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS * 2); });
    expect(view.api.getTelegramAccess).toHaveBeenCalledTimes(1);
    view.unmount();
    const second = await show(me, get(waiting));
    second.unmount();
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS * 2); });
    expect(second.api.getTelegramAccess).toHaveBeenCalledTimes(1);
  });

  it("после перезагрузки код не показать, можно взять новый", async () => {
    await show(me, { ...get(waiting), issueTelegramCode: vi.fn().mockResolvedValue({ ...waiting, code: CODE }) });
    expect(screen.queryByText(/kanal-/)).toBeNull();
    await userEvent.click(button("Показать новый код"));
    expect(await screen.findByText(CODE)).toBeTruthy();
  });

  it("не тот канал: новый код вместо подтверждения", async () => {
    const confirmTelegram = vi.fn();
    await show(me, { ...get(found), confirmTelegram, issueTelegramCode: vi.fn().mockResolvedValue({ ...waiting, code: CODE }) });
    await userEvent.click(button("Нет, другой канал"));
    expect(await screen.findByText(CODE)).toBeTruthy();
    expect(confirmTelegram).not.toHaveBeenCalled();
  });

  it("нет прав у бота: причина словами, найденный канал остается", async () => {
    const confirmTelegram = vi.fn().mockRejectedValue(new ApiRequestError("no_post_right", 422));
    await show(me, { ...get(found), confirmTelegram });
    await userEvent.click(button("Да, разрешить и подключить"));
    expect(await screen.findByText("Дайте боту право «Публикация сообщений».")).toBeTruthy();
    expect(button("Да, разрешить и подключить")).toBeTruthy();
  });

  it("проект сменили в другом месте: ничего не отправляем", async () => {
    const issueTelegramCode = vi.fn();
    await show(me, { issueTelegramCode });
    setActiveProject("b");
    await userEvent.click(button("Подключить Telegram"));
    expect(issueTelegramCode).not.toHaveBeenCalled();
    expect(screen.getByText(/Проект изменился/)).toBeTruthy();
  });

  it("смена проекта сбрасывает код и поздний ответ", async () => {
    let resolve!: (a: unknown) => void;
    const view = await show(me, { issueTelegramCode: vi.fn(() => new Promise((r) => { resolve = r; })) });
    await userEvent.click(button("Подключить Telegram"));
    view.switchProject();
    await screen.findByText("Не подключен");
    await act(async () => { resolve({ ...waiting, code: CODE }); });
    expect(screen.queryByText(CODE)).toBeNull();
  });

  it("бот не настроен: подключение не предлагаем", async () => {
    await show(me, get({ ...empty, bot: null, add_url: null }));
    expect(screen.queryByRole("button", { name: "Подключить Telegram" })).toBeNull();
    expect(screen.getByText(/Подключение пока недоступно/)).toBeTruthy();
  });

  it("бота убрали: только подключить заново, право забрали: можно проверить", async () => {
    const view = await show(me, get({ ...connected, status: "needs_action", reason: "bot_removed" }));
    expect(screen.getByText("Бота убрали из канала.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Проверить" })).toBeNull();
    expect(button("Подключить заново")).toBeTruthy();
    view.unmount();
    await show(me, { ...get({ ...connected, status: "needs_action", reason: "no_post_right" }), checkTelegramAccess: vi.fn().mockResolvedValue(connected) });
    await userEvent.click(button("Проверить"));
    expect(await screen.findByText("Все в порядке.")).toBeTruthy();
  });

  it("временный сбой проверки не меняет состояние", async () => {
    await show(me, { ...get(connected), checkTelegramAccess: vi.fn().mockResolvedValue({ ...connected, problem: "network" }) });
    await userEvent.click(button("Проверить"));
    expect(await screen.findByText("Telegram не отвечает. Повторите позже.")).toBeTruthy();
    expect(screen.getByText("Подключен")).toBeTruthy();
  });

  it("автоматические анонсы выключаются и включаются одним нажатием", async () => {
    const setTelegramAutopost = vi.fn().mockImplementation(async (autopost: boolean) => ({ ...connected, autopost, autopost_version: "v2" }));
    await show(me, { ...get(connected), setTelegramAutopost });
    const box = () => screen.getByRole<HTMLInputElement>("checkbox", { name: "Публиковать анонсы новых статей сайта www.kuhni.example автоматически" });
    expect(box().checked).toBe(true);
    await userEvent.click(box());
    expect(await screen.findByText(/Анонсы выключены/)).toBeTruthy();
    expect(box().checked).toBe(false);
    await userEvent.click(box());
    expect(await screen.findByText(/Анонсы включены/)).toBeTruthy();
    expect(setTelegramAutopost.mock.calls).toEqual([[false, "v1"], [true, "v2"]]); // серверу возвращается то, что было на экране
  });

  it("сайт или канал сменили в другом окне: анонсы не включены, на экране нынешние данные", async () => {
    const off = { ...connected, autopost: false };
    const now = { ...off, channel: "drugoi", channel_title: "Другой", site: "https://novyi.example", autopost_version: "v9" };
    const setTelegramAutopost = vi.fn().mockRejectedValueOnce(new ApiRequestError("autopost_changed", 409)).mockResolvedValue({ ...now, autopost: true });
    await show(me, { getTelegramAccess: vi.fn().mockResolvedValueOnce(off).mockResolvedValue(now), setTelegramAutopost });
    await userEvent.click(screen.getByRole("checkbox"));
    expect(await screen.findByText(/изменились\. Проверьте и нажмите еще раз/)).toBeTruthy();
    const box = screen.getByRole<HTMLInputElement>("checkbox", { name: /сайта novyi\.example/ });
    expect(box.checked).toBe(false);
    expect(screen.getByText("Другой (@drugoi)")).toBeTruthy();
    await userEvent.click(box);
    expect(await screen.findByText(/Анонсы включены/)).toBeTruthy();
    expect(setTelegramAutopost).toHaveBeenLastCalledWith(true, "v9");
  });

  it("сбой переключателя: состояние прежнее, причина словами", async () => {
    await show(me, { ...get(connected), setTelegramAutopost: vi.fn().mockRejectedValue(new ApiRequestError("service_hold", 409)) });
    await userEvent.click(screen.getByRole("checkbox"));
    expect(await screen.findByText(/Проект остановлен/)).toBeTruthy();
    expect(screen.getByRole<HTMLInputElement>("checkbox").checked).toBe(true);
  });

  it("участник видит, включены ли анонсы, но не переключает", async () => {
    const member = { ...me, membership_role: "member" as const };
    const view = await show(member, get(connected));
    expect(screen.getByText("Анонсы новых статей публикуются автоматически.")).toBeTruthy();
    expect(screen.queryByRole("checkbox")).toBeNull();
    view.unmount();
    await show(member, get({ ...connected, autopost: false }));
    expect(screen.getByText("Автоматические анонсы выключены.")).toBeTruthy();
  });

  it("отключение требует подтверждения", async () => {
    const disconnectTelegram = vi.fn().mockResolvedValue({ disconnected: true });
    const getTelegramAccess = vi.fn().mockResolvedValueOnce(connected).mockResolvedValue({ ...empty, reason: "client" });
    await show(me, { getTelegramAccess, disconnectTelegram });
    await userEvent.click(button("Отключить"));
    expect(disconnectTelegram).not.toHaveBeenCalled();
    await userEvent.click(button("Да, отключить"));
    expect(await screen.findByText(/Канал отключен\. Уберите бота/)).toBeTruthy();
    expect(screen.getByText("Не подключен")).toBeTruthy();
  });

  it("чужая ошибка сервера на экран не попадает, сбой загрузки можно повторить", async () => {
    const getTelegramAccess = vi.fn().mockRejectedValueOnce(new Error("secret")).mockResolvedValue(connected);
    const api = { me: vi.fn().mockResolvedValue(me), getTelegramAccess };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Ready project="a" /></MemoryRouter></SessionProvider></ApiProvider>);
    await screen.findByText("Не получилось. Повторите позже.");
    expect(screen.queryByText(/secret/)).toBeNull();
    await userEvent.click(button("Повторить"));
    await waitFor(() => expect(screen.getByText("Подключен")).toBeTruthy());
  });

  it("старая вкладка: согласие с прежним текстом не отправляем", async () => {
    await show(me, get({ ...found, consent_version: "old" }));
    expect((button("Да, разрешить и подключить") as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("Кабинет обновился. Перезагрузите страницу.")).toBeTruthy();
  });
});
