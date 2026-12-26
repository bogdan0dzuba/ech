import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { normalizeTeamAlertChat, normalizeTeamAlertCode } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type TeamAlertChat } from "../api/types";
import TeamAlert from "./TeamAlert";

const off: TeamAlertChat = { linked: false, chat_type: null, topic: null, linked_at: null, code_pending: false, code_expires_at: null, env_fallback: false };
const on: TeamAlertChat = { ...off, linked: true, chat_type: "private", linked_at: "2026-12-16T18:00:00Z" };
const CODE = {
  link: "https://t.me/echo_bot?start=team-AbCdEfGhIjKlMnOpQrStUv",
  group_link: "https://t.me/echo_bot?startgroup=team-AbCdEfGhIjKlMnOpQrStUv",
  expires_at: new Date(Date.now() + 30 * 60_000).toISOString(),
};

function makeApi(over: Record<string, unknown> = {}) {
  return {
    getTeamAlertChat: vi.fn().mockResolvedValue(off),
    issueTeamAlertCode: vi.fn().mockResolvedValue(CODE),
    testTeamAlertChat: vi.fn().mockResolvedValue({ sent: true, topic_lost: false }),
    unlinkTeamAlertChat: vi.fn().mockResolvedValue(undefined),
    ...over,
  } as unknown as Api & Record<string, ReturnType<typeof vi.fn>>;
}
async function show(api: Api, canEdit = true, onReauth = vi.fn()) {
  render(
    <ApiProvider api={api}>
      <MemoryRouter>
        <TeamAlert canEdit={canEdit} onReauth={onReauth} />
      </MemoryRouter>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Оповещения команды" });
  await waitFor(() => expect(screen.getByText(/Не подключены|Подключены/)).toBeTruthy());
  return onReauth;
}
beforeEach(() => vi.useRealTimers());
afterEach(() => vi.useRealTimers());

describe("админка: оповещения команды", () => {
  it("не подключены: простой текст и одна кнопка, id чата не просят", async () => {
    await show(makeApi());
    expect(screen.getByText(/попадают только в журнал сервера/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Подключить оповещения" })).toBeTruthy();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByText(/TELEGRAM_ALERT_CHAT_ID/)).toBeNull();
  });

  it("кнопка выдает ссылки Start и группы; код текстом не показывается", async () => {
    const api = makeApi();
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Подключить оповещения" }));
    const start = await screen.findByRole("link", { name: "В личные сообщения" });
    expect(start.getAttribute("href")).toBe(CODE.link);
    expect(screen.getByRole("link", { name: "В группу" }).getAttribute("href")).toBe(CODE.group_link);
    expect(document.body.textContent).not.toContain("AbCdEfGhIjKlMnOpQrStUv");
    expect(api.issueTeamAlertCode).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("button", { name: "Отмена" }));
    expect(screen.queryByRole("link", { name: "В группу" })).toBeNull();
    expect(screen.getByRole("button", { name: "Подключить оповещения" })).toBeTruthy();
  });

  it("после выдачи кода страница сама видит чат и убирает шаги", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const fresh = { ...on, linked_at: new Date().toISOString() };
    const api = makeApi({ getTeamAlertChat: vi.fn().mockResolvedValueOnce(off).mockResolvedValue(fresh) });
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Подключить оповещения" }));
    await screen.findByText(/Куда присылать/);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3100);
    });
    await waitFor(() => expect(screen.queryByText(/Куда присылать/)).toBeNull());
    expect(screen.getByText("Подключены")).toBeTruthy();
    expect(screen.getByText("личный чат")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Отправить проверку" })).toBeTruthy();
  });

  it("уже был привязан другой чат, код истек без Start: успехом это не считается", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const issue = vi.fn().mockResolvedValue({ ...CODE, expires_at: new Date(Date.now() + 5_000).toISOString() });
    await show(makeApi({ getTeamAlertChat: vi.fn().mockResolvedValue({ ...on, linked_at: "2020-01-01T00:00:00Z" }), issueTeamAlertCode: issue }));
    await userEvent.click(screen.getByRole("button", { name: "Подключить другой чат" }));
    await screen.findByText(/Куда присылать/);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(9_000);
    });
    // чат уже привязан: называем ту кнопку, которая на экране (Issue #1239)
    expect(await screen.findByText(/Время кода вышло. Нажмите «Подключить другой чат» еще раз/)).toBeTruthy();
    expect(screen.queryByText(/Куда присылать/)).toBeNull();
  });

  it("первое подключение, код истек: названа кнопка «Подключить оповещения»", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const issue = vi.fn().mockResolvedValue({ ...CODE, expires_at: new Date(Date.now() + 5_000).toISOString() });
    await show(makeApi({ issueTeamAlertCode: issue }));
    await userEvent.click(screen.getByRole("button", { name: "Подключить оповещения" }));
    await screen.findByText(/Куда присылать/);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(9_000);
    });
    expect(await screen.findByText(/Время кода вышло. Нажмите «Подключить оповещения» еще раз/)).toBeTruthy();
  });

  it("подключен: проверка и отключение с подтверждением", async () => {
    const api = makeApi({ getTeamAlertChat: vi.fn().mockResolvedValueOnce(on).mockResolvedValue(off) });
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Отправить проверку" }));
    await waitFor(() => expect(api.testTeamAlertChat).toHaveBeenCalledTimes(1));
    await userEvent.click(screen.getByRole("button", { name: "Отключить" }));
    expect(api.unlinkTeamAlertChat).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    await waitFor(() => expect(api.unlinkTeamAlertChat).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByText("Не подключены")).toBeTruthy());
  });

  it("отключение: текст зависит от запасного чата на сервере", async () => {
    await show(makeApi({ getTeamAlertChat: vi.fn().mockResolvedValue({ ...on, env_fallback: true }) }));
    await userEvent.click(screen.getByRole("button", { name: "Отключить" }));
    expect(screen.getByText(/пойдут в чат, который вручную задан на сервере/)).toBeTruthy();
  });

  it("отключение без запасного чата: только журнал", async () => {
    await show(makeApi({ getTeamAlertChat: vi.fn().mockResolvedValue(on) }));
    await userEvent.click(screen.getByRole("button", { name: "Отключить" }));
    expect(screen.getByText(/только в журнал сервера/)).toBeTruthy();
  });

  it("Telegram не принял проверку: говорит, что делать", async () => {
    await show(makeApi({ getTeamAlertChat: vi.fn().mockResolvedValue(on), testTeamAlertChat: vi.fn().mockResolvedValue({ sent: false, topic_lost: false }) }));
    await userEvent.click(screen.getByRole("button", { name: "Отправить проверку" }));
    expect(await screen.findByText(/Telegram не принял сообщение.*«Подключить другой чат» и Start/)).toBeTruthy();
  });

  it("нужен свежий вход: просит родителя показать плашку кода, не пишет ошибку", async () => {
    const onReauth = vi.fn();
    await show(makeApi({ issueTeamAlertCode: vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403)) }), true, onReauth);
    await userEvent.click(screen.getByRole("button", { name: "Подключить оповещения" }));
    await waitFor(() => expect(onReauth).toHaveBeenCalledTimes(1));
  });

  it("бот удален между экранами: ошибка по-русски", async () => {
    await show(makeApi({ issueTeamAlertCode: vi.fn().mockRejectedValue(new ApiRequestError("not_configured", 409)) }));
    await userEvent.click(screen.getByRole("button", { name: "Подключить оповещения" }));
    expect(await screen.findByText("Бот уже удален. Обновите страницу.")).toBeTruthy();
  });

  it("не суперадмин: кнопок нет, сказано кто может", async () => {
    await show(makeApi(), false);
    expect(screen.queryByRole("button", { name: "Подключить оповещения" })).toBeNull();
    expect(screen.getByText("Подключить чат может только суперадмин.")).toBeTruthy();
  });

  it("старый ручной чат на сервере: сказано, что новый его заменит", async () => {
    await show(makeApi({ getTeamAlertChat: vi.fn().mockResolvedValue({ ...off, env_fallback: true }) }));
    expect(screen.getByText(/вручную задан на сервере/)).toBeTruthy();
  });

  it("тема группы: указать, ошибиться, вернуть общий чат", async () => {
    const group = { ...on, chat_type: "supergroup" as const };
    const setTeamAlertTopic = vi.fn().mockRejectedValueOnce(new ApiRequestError("topic_closed", 409)).mockResolvedValueOnce({ ...group, topic: 77 }).mockResolvedValueOnce(group);
    await show(makeApi({ getTeamAlertChat: vi.fn().mockResolvedValue(group), setTeamAlertTopic }));
    expect(screen.getByText("общий чат группы")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Указать тему" }));
    await userEvent.type(screen.getByLabelText("Ссылка на тему"), " https://t.me/c/1234567890/77 ");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить тему" }));
    await screen.findByText(/Эта тема закрыта/);
    await userEvent.click(screen.getByRole("button", { name: "Сохранить тему" }));
    await screen.findByText("тему № 77 группы");
    expect(setTeamAlertTopic).toHaveBeenLastCalledWith("https://t.me/c/1234567890/77");
    await userEvent.click(screen.getByRole("button", { name: "Сменить тему" }));
    await userEvent.click(screen.getByRole("button", { name: "Писать в общий чат" }));
    await screen.findByText("общий чат группы");
    expect(setTeamAlertTopic).toHaveBeenLastCalledWith("");
  });

  it("проверка говорит, что темы больше нет", async () => {
    await show(makeApi({ getTeamAlertChat: vi.fn().mockResolvedValue({ ...on, chat_type: "supergroup", topic: 77 }), testTeamAlertChat: vi.fn().mockResolvedValue({ sent: true, topic_lost: true }) }));
    await userEvent.click(screen.getByRole("button", { name: "Отправить проверку" }));
    await screen.findByText(/ушло в общий чат группы/);
  });

  it("личному чату и не суперадмину тему не предлагаем", async () => {
    await show(makeApi({ getTeamAlertChat: vi.fn().mockResolvedValue(on) }));
    expect(screen.queryByRole("button", { name: "Указать тему" })).toBeNull();
    cleanup();
    await show(makeApi({ getTeamAlertChat: vi.fn().mockResolvedValue({ ...on, chat_type: "supergroup", topic: 77 }) }), false);
    await screen.findByText("тему № 77 группы");
    expect(screen.queryByRole("button", { name: /тему/ })).toBeNull();
  });

  it("ответы сервера: только известные поля, ссылки только на t.me", () => {
    expect(normalizeTeamAlertChat({ linked: true, chat_type: "group", linked_at: "x", tg_chat_id: 777, code_pending: false })).toEqual({
      linked: true,
      chat_type: "group",
      topic: null,
      linked_at: "x",
      code_pending: false,
      code_expires_at: null,
      env_fallback: false,
    });
    expect(normalizeTeamAlertChat({ linked: true, chat_type: "channel" }).linked).toBe(false);
    expect(normalizeTeamAlertCode({ ...CODE })).toEqual(CODE);
    expect(() => normalizeTeamAlertCode({ ...CODE, link: "https://evil.example/?start=team-x" })).toThrow();
    expect(() => normalizeTeamAlertCode({})).toThrow();
  });
});
