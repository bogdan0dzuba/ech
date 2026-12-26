import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeNotifyBot } from "../api/client";
import { ApiRequestError, type Api, type NotifyBot as Bot } from "../api/types";
import NotifyBot from "./NotifyBot";
import { botLink, botState, notifyBotErrorText, validateToken } from "./notifyBotModel";

const TOKEN = "123456789:AAH-secretSECRETsecretSECRETsecret_12";
const FUTURE = () => new Date(Date.now() + 10 * 60_000).toISOString();
const ready: Bot = {
  configured: true,
  bot: "@echo_ai_notify_bot",
  key_hint: "…et_12",
  status: "ok",
  check_error: null,
  updated_at: "2026-12-09T12:00:00Z",
  webhook: { state: "ok", url_ours: true, pending_update_count: 0, last_error_at: null, last_error_message: null },
};
const none: Bot = { configured: false, bot: null, key_hint: "", status: "unchecked", check_error: null, updated_at: null, webhook: null };

function makeApi(bot: Bot = ready, over: Record<string, unknown> = {}, fresh: string | null = FUTURE()) {
  return {
    getNotifyBot: vi.fn().mockResolvedValue(bot),
    setNotifyBotToken: vi.fn().mockResolvedValue(ready),
    removeNotifyBot: vi.fn().mockResolvedValue(undefined),
    getBankIncome: vi.fn().mockResolvedValue({ configured: false, key_hint: "", linked: false, code_pending: false, show_payer: false, started: false, error: null, ok_at: null, accounts: [] }),
    getTeamAlertChat: vi.fn().mockResolvedValue({ linked: false, chat_type: null, topic: null, linked_at: null, code_pending: false, code_expires_at: null, env_fallback: false }),
    listAiKeys: vi.fn().mockResolvedValue({ items: [], fresh_until: fresh }),
    startLogin: vi.fn().mockResolvedValue("https://oauth.yandex.ru/authorize?x=1"),
    ...over,
  } as unknown as Api & Record<string, ReturnType<typeof vi.fn>>;
}
async function show(api: Api, canEdit = true) {
  render(
    <ApiProvider api={api}>
      <MemoryRouter>
        <NotifyBot canEdit={canEdit} />
      </MemoryRouter>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Telegram-бот" });
  await waitFor(() => expect(screen.queryByRole("status", { name: "Загружаем бота" })).toBeNull());
}
const assign = vi.fn();
beforeEach(() => {
  assign.mockReset();
  Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
});
afterEach(() => {
  vi.restoreAllMocks();
  sessionStorage.clear();
});

describe("админка: «Telegram-бот»", () => {
  it("бот настроен: имя, маска, webhook; токена на экране нет", async () => {
    await show(makeApi());
    const card = within(screen.getByRole("article"));
    expect(card.getByText("Бот работает")).toBeTruthy();
    expect(card.getByRole("link", { name: "@echo_ai_notify_bot" }).getAttribute("href")).toBe("https://t.me/echo_ai_notify_bot");
    expect(card.getByText("…et_12")).toBeTruthy();
    expect(card.getByText("подключен")).toBeTruthy();
    expect(document.body.textContent).not.toContain("secretSECRET");
  });

  it("не настроен: форма сразу, поле токена закрыто от менеджеров паролей", async () => {
    await show(makeApi(none));
    expect(screen.getAllByText("Бот не настроен").length).toBeGreaterThan(0);
    const input = screen.getByLabelText("Токен бота") as HTMLInputElement;
    expect(input.type).toBe("password");
    expect(input.getAttribute("autocomplete")).toBe("new-password");
  });

  it("плохой формат токена не уходит на сервер", async () => {
    const api = makeApi(none);
    await show(api);
    await userEvent.type(screen.getByLabelText("Токен бота"), "not-a-token");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    expect(screen.getByText(/не похож на токен BotFather/)).toBeTruthy();
    expect(api.setNotifyBotToken).not.toHaveBeenCalled();
  });

  it("сохранение: токен уходит один раз, поле пустеет, на экране имя и маска", async () => {
    const api = makeApi(none);
    await show(api);
    await userEvent.type(screen.getByLabelText("Токен бота"), `  ${TOKEN} `);
    await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(api.setNotifyBotToken).toHaveBeenCalledWith(TOKEN));
    await screen.findByText("Бот работает");
    expect(screen.queryByLabelText("Токен бота")).toBeNull(); // форма закрыта, значение из состояния убрано
    expect(document.body.textContent).not.toContain("secretSECRET");
    expect(sessionStorage.length + localStorage.length).toBe(0);
  });

  it("замена токена: предупреждение про другого бота, отмена закрывает форму", async () => {
    await show(makeApi());
    await userEvent.click(screen.getByRole("button", { name: "Заменить токен" }));
    expect(screen.getByText(/Токен другого бота сломает все привязки/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Отмена" }));
    expect(screen.queryByLabelText("Токен бота")).toBeNull();
  });

  it("окно входа истекло: плашка с полем кода, код снимает плашку", async () => {
    const totpVerify = vi.fn().mockResolvedValue({ method: "totp", fresh_until: null, recovery_left: 10 });
    const api = makeApi(ready, { totpVerify }, null);
    await show(api);
    expect(screen.getByText("Для изменения токена подтвердите вход кодом из приложения.")).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Код из приложения"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
    await waitFor(() => expect(totpVerify).toHaveBeenCalledWith("123456"));
    await waitFor(() => expect(screen.queryByText("Для изменения токена подтвердите вход кодом из приложения.")).toBeNull());
  });

  it("сервер просит повторный вход при сохранении: плашка, а не сырой код", async () => {
    const api = makeApi(none, { setNotifyBotToken: vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403)) });
    await show(api);
    await userEvent.type(screen.getByLabelText("Токен бота"), TOKEN);
    await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await screen.findByLabelText("Код из приложения");
    expect(document.body.textContent).not.toContain("reauth_required");
    // причина еще и под кнопкой «Сохранить»
    expect(screen.getAllByText(/Для изменения токена подтвердите вход кодом из приложения/).length).toBeGreaterThan(1);
  });

  it("Telegram не принял токен: понятный текст без самого токена", async () => {
    const api = makeApi(none, { setNotifyBotToken: vi.fn().mockRejectedValue(new ApiRequestError("token_rejected", 400)) });
    await show(api);
    await userEvent.type(screen.getByLabelText("Токен бота"), TOKEN);
    await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await screen.findByText(/Telegram не принял этот токен/);
    expect(document.body.textContent).not.toContain("secretSECRET");
  });

  it("webhook чужой или не подключен: тревожный значок и подсказка", async () => {
    await show(makeApi({ ...ready, webhook: { ...ready.webhook!, url_ours: false } }));
    expect(screen.getAllByText("Webhook чужой").length).toBeGreaterThan(0);
  });

  it("«Проверить» перечитывает состояние", async () => {
    const api = makeApi();
    await show(api);
    (api.getNotifyBot as unknown as ReturnType<typeof vi.fn>).mockResolvedValue({ ...ready, webhook: { ...ready.webhook!, pending_update_count: 3 } });
    await userEvent.click(screen.getByRole("button", { name: "Проверить" }));
    await waitFor(() => expect(within(screen.getByRole("article")).getByText("3")).toBeTruthy());
    expect(api.getNotifyBot).toHaveBeenCalledTimes(2);
  });

  it("удаление бота: подтверждение, потом DELETE", async () => {
    const api = makeApi();
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Удалить бота" }));
    expect(api.removeNotifyBot).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Да, удалить" }));
    await waitFor(() => expect(api.removeNotifyBot).toHaveBeenCalled());
    await screen.findByText("Не настроен");
  });

  it("админ без права менять: видит состояние и «Проверить», кнопок изменения нет, свежесть входа не запрашивается", async () => {
    const api = makeApi();
    await show(api, false);
    expect(screen.getByText(/Менять токен бота может только суперадмин/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Проверить" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Заменить токен" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Удалить бота" })).toBeNull();
    expect(api.listAiKeys).not.toHaveBeenCalled();
  });

  it("раздел закрыт: так и сказано", async () => {
    const api = makeApi(ready, { getNotifyBot: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) });
    render(
      <ApiProvider api={api}>
        <MemoryRouter>
          <NotifyBot />
        </MemoryRouter>
      </ApiProvider>,
    );
    await screen.findByText("Раздел закрыт");
  });
});

describe("notifyBotModel.ts", () => {
  it("validateToken", () => {
    expect(validateToken("")).toMatch(/Вставьте/);
    expect(validateToken("abc")).toMatch(/не похож/);
    expect(validateToken(TOKEN)).toBeNull();
  });
  it("botState: нет данных от Telegram = «неизвестно», а не «работает»", () => {
    expect(botState({ ...ready, webhook: null }).label).toBe("Состояние неизвестно");
    expect(botState({ ...ready, webhook: { ...ready.webhook!, state: "unavailable" } }).label).toBe("Состояние неизвестно");
    expect(botState({ ...ready, status: "failed" }).label).toBe("Webhook не подключен");
    expect(botState({ ...ready, webhook: { ...ready.webhook!, last_error_at: "2026-12-09T10:00:00Z", last_error_message: "x" } }).label).toBe("Работает с ошибками");
    expect(botState(none).label).toBe("Не настроен");
  });
  it("botLink принимает только имя бота", () => {
    expect(botLink("@echo_ai_notify_bot")).toBe("https://t.me/echo_ai_notify_bot");
    expect(botLink("@x/../evil")).toBeNull();
    expect(botLink(null)).toBeNull();
  });
  it("ошибки без токена и сырого кода", () => {
    expect(notifyBotErrorText(new ApiRequestError("super_admin_only", 403))).toMatch(/суперадмин/);
    expect(notifyBotErrorText(new ApiRequestError("whatever", 500))).toMatch(/Сервер не смог/);
  });
  it("normalizeNotifyBot отбрасывает лишние поля: токен до экрана не дойдет", () => {
    const b = normalizeNotifyBot({ ...ready, token: TOKEN, key_enc: "xx", webhook: { ...ready.webhook, secret: TOKEN } });
    expect(JSON.stringify(b)).not.toContain("secretSECRET");
    expect(b.bot).toBe("@echo_ai_notify_bot");
    expect(normalizeNotifyBot({ configured: false, token: TOKEN }).configured).toBe(false);
    expect(normalizeNotifyBot({ configured: true, bot: "@b_bot", webhook: { state: "weird" } }).webhook?.state).toBe("unavailable");
  });
});
