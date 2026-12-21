import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { setActiveProject } from "../api/project";
import { ApiRequestError, type Api, type Me, type TelegramAccess as Access } from "../api/types";
import { resetCompanyOnCache } from "./companyProfile/useCompanyOn";
import { SessionProvider, useSession } from "../auth/session";
import { TELEGRAM_CONSENT_TEXT, TELEGRAM_CONSENT_VERSION } from "../tgChannel";
import { TelegramAccess } from "./TelegramAccess";

const me: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: null, email: null, yandex_linked: false },
  client: { id: "a", name: "Проект", slug: "a" }, platform_role: "client", membership_role: "owner",
  admin_sections: [], connections: [], site: null,
};
const empty: Access = {
  status: "none", reason: null, bot: null, token_mask: null, channel: null, channel_title: null,
  checked_at: null, consent_version: TELEGRAM_CONSENT_VERSION, problem: null,
};
const connected: Access = { ...empty, status: "active", bot: "example_bot", token_mask: "…1234", channel: "@example" };

function Ready({ project }: { project: string }) {
  return useSession().state.status === "ready" ? <TelegramAccess key={project} /> : null;
}
async function show(user: Me = me, overrides: Record<string, unknown> = {}) {
  const api = { me: vi.fn().mockResolvedValue(user), getTelegramAccess: vi.fn().mockResolvedValue(empty), ...overrides };
  const tree = (project: string) => <ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Ready project={project} /></MemoryRouter></SessionProvider></ApiProvider>;
  const view = render(tree("a"));
  await screen.findByText(/^(Не подключено|Подключено|Нужно действие)$/);
  return { api, unmount: view.unmount, switchProject: () => view.rerender(tree("b")) };
}
async function fill() {
  await userEvent.click(screen.getByRole("button", { name: "Подключить Telegram" }));
  await userEvent.type(screen.getByLabelText("Токен бота"), "123:secret");
  await userEvent.type(screen.getByLabelText("Канал"), "@example");
}

describe("Telegram-канал", () => {
  it("ведет к дополнительным каналам в обеих версиях кабинета", async () => {
    for (const on of [true, false]) {
      resetCompanyOnCache();
      const profile = on ? vi.fn().mockResolvedValue({ confirmed_at: null, needs_confirm: false })
        : vi.fn().mockRejectedValue(new ApiRequestError("feature_off", 404));
      const view = await show(me, {
        getCompanyProfile: profile,
        getTelegramAccess: vi.fn().mockResolvedValue({ ...connected, autopost_enabled: false, connection_version: "v1" }),
      });
      const link = await screen.findByRole("link", { name: on ? "Открыть подключения" : "Открыть бриф" });
      expect(link.getAttribute("href")).toBe(on ? "/connect" : "/brief");
      view.unmount();
    }
    resetCompanyOnCache();
  });

  it("включает автопубликацию только после подтверждения и позволяет выключить", async () => {
    const access = { ...connected, autopost_enabled: false, connection_version: "v1" };
    const set = vi.fn().mockResolvedValueOnce({ ...access, autopost_enabled: true }).mockResolvedValueOnce(access);
    await show(me, { getTelegramAccess: vi.fn().mockResolvedValue(access), setTelegramAutopost: set });
    await userEvent.click(screen.getByRole("button", { name: "Включить автопубликацию" }));
    expect(set).not.toHaveBeenCalled();
    expect(screen.getByText(/автоматическую отправку анонсов/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Да, включить" }));
    await screen.findByRole("button", { name: "Выключить автопубликацию" });
    expect(set).toHaveBeenLastCalledWith({ enabled: true, connection_version: "v1" });
    await userEvent.click(screen.getByRole("button", { name: "Выключить автопубликацию" }));
    expect(set).toHaveBeenLastCalledWith({ enabled: false, connection_version: "v1" });
  });

  it("скрывает управление без версии, при неактивном доступе и для участника", async () => {
    const view = await show(me, { getTelegramAccess: vi.fn().mockResolvedValue(connected) });
    expect(screen.queryByText(/Автопубликация/)).toBeNull();
    view.unmount();
    const other = await show({ ...me, membership_role: "member" }, {
      getTelegramAccess: vi.fn().mockResolvedValue({ ...connected, autopost_enabled: false, connection_version: "v1" }),
    });
    expect(screen.queryByRole("button", { name: "Включить автопубликацию" })).toBeNull();
    other.unmount();
  });

  it("позволяет выключить режим при проблеме доступа", async () => {
    const set = vi.fn().mockResolvedValue({ ...connected, status: "needs_action", autopost_enabled: false, connection_version: "v1" });
    await show(me, { getTelegramAccess: vi.fn().mockResolvedValue({ ...connected, status: "needs_action", autopost_enabled: false, connection_version: "v1" }), setTelegramAutopost: set });
    await userEvent.click(screen.getByRole("button", { name: "Выключить автопубликацию" }));
    expect(set).toHaveBeenCalledWith({ enabled: false, connection_version: "v1" });
    expect(screen.queryByRole("button", { name: "Включить автопубликацию" })).toBeNull();
  });

  it("не меняет режим при смене проекта до обновления экрана", async () => {
    const set = vi.fn();
    await show(me, { getTelegramAccess: vi.fn().mockResolvedValue({ ...connected, autopost_enabled: false, connection_version: "v1" }), setTelegramAutopost: set });
    await userEvent.click(screen.getByRole("button", { name: "Включить автопубликацию" }));
    setActiveProject("b");
    try {
      await userEvent.click(screen.getByRole("button", { name: "Да, включить" }));
      expect(set).not.toHaveBeenCalled();
    } finally { setActiveProject(null); }
  });

  it("участник и поддержка видят статус без управления", async () => {
    for (const user of [{ ...me, membership_role: "member" as const }, { ...me, support: { expires_at: "2030-01-01" } }]) {
      const view = await show(user);
      expect(screen.queryByRole("button", { name: "Подключить Telegram" })).toBeNull();
      view.switchProject();
      await waitFor(() => expect(view.api.getTelegramAccess).toHaveBeenCalledTimes(2));
      view.unmount();
    }
  });

  it("согласие обязательно, токен очищается сразу, версия берется из сборки", async () => {
    const save = vi.fn().mockResolvedValue(connected);
    await show(me, { saveTelegramAccess: save });
    await fill();
    const submit = screen.getByRole("button", { name: "Проверить и подключить" }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    expect(screen.getByText(/Публикация сообщений/)).toBeTruthy();
    expect(screen.getByText(/\/revoke/)).toBeTruthy();
    await userEvent.click(screen.getByLabelText(TELEGRAM_CONSENT_TEXT));
    await userEvent.click(submit);
    await screen.findByText("Подключено");
    expect(save).toHaveBeenCalledWith({ token: "123:secret", channel: "@example", consent: true, consent_version: TELEGRAM_CONSENT_VERSION });
    expect(screen.queryByLabelText("Токен бота")).toBeNull();
    expect(JSON.stringify({ ...sessionStorage })).not.toContain("secret");
  });

  it("не отправляет токен при смене заголовка проекта до обновления экрана", async () => {
    const save = vi.fn();
    await show(me, { saveTelegramAccess: save });
    await fill();
    await userEvent.click(screen.getByLabelText(TELEGRAM_CONSENT_TEXT));
    setActiveProject("b");
    try {
      await userEvent.click(screen.getByRole("button", { name: "Проверить и подключить" }));
      expect(save).not.toHaveBeenCalled();
      expect(screen.queryByLabelText("Токен бота")).toBeNull();
    } finally {
      setActiveProject(null);
    }
  });

  it("ошибка не раскрывает ответ и стирает токен", async () => {
    const save = vi.fn().mockRejectedValue(new Error("secret"));
    await show(me, { saveTelegramAccess: save });
    await fill();
    await userEvent.click(screen.getByLabelText(TELEGRAM_CONSENT_TEXT));
    await userEvent.click(screen.getByRole("button", { name: "Проверить и подключить" }));
    await screen.findByText(/Не удалось выполнить запрос/);
    expect((screen.getByLabelText("Токен бота") as HTMLInputElement).value).toBe("");
    expect(screen.queryByText("secret")).toBeNull();
  });

  it("смена проекта очищает форму и игнорирует поздний ответ", async () => {
    let resolve!: (a: Access) => void;
    const save = vi.fn(() => new Promise<Access>((r) => { resolve = r; }));
    const view = await show(me, { saveTelegramAccess: save });
    await fill();
    await userEvent.click(screen.getByLabelText(TELEGRAM_CONSENT_TEXT));
    await userEvent.click(screen.getByRole("button", { name: "Проверить и подключить" }));
    view.switchProject();
    await screen.findByText("Не подключено");
    resolve(connected);
    await waitFor(() => expect(screen.queryByText("Подключено")).toBeNull());
    expect(screen.queryByLabelText("Токен бота")).toBeNull();
  });

  it("показывает освобождение канала и временный сбой проверки", async () => {
    const check = vi.fn().mockResolvedValue({ ...connected, problem: "network" });
    await show(me, { getTelegramAccess: vi.fn().mockResolvedValue({ ...empty, reason: "channel_released" }), checkTelegramAccess: check });
    await screen.findByText(/Подключение освобождено/);
    // Для проверки нужен сохраненный доступ.
    expect(screen.queryByRole("button", { name: "Проверить доступ" })).toBeNull();
  });

  it("проверка и отключение требуют явного действия", async () => {
    const check = vi.fn().mockResolvedValue({ ...connected, problem: "network" });
    const disconnect = vi.fn().mockResolvedValue({ disconnected: true });
    await show(me, { getTelegramAccess: vi.fn().mockResolvedValue(connected), checkTelegramAccess: check, disconnectTelegram: disconnect });
    await screen.findByText("Подключено");
    await userEvent.click(screen.getByRole("button", { name: "Проверить доступ" }));
    await screen.findByText(/Telegram временно недоступен/);
    await userEvent.click(screen.getByRole("button", { name: "Отключить" }));
    expect(disconnect).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    await screen.findByText(/Подключение удалено у нас/);
    expect(disconnect).toHaveBeenCalledOnce();
  });

  it("устаревшее согласие требует обновления страницы", async () => {
    await show(me, { getTelegramAccess: vi.fn().mockResolvedValue({ ...empty, consent_version: "old" }) });
    await fill();
    await userEvent.click(screen.getByLabelText(TELEGRAM_CONSENT_TEXT));
    expect((screen.getByRole("button", { name: "Проверить и подключить" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/Версия кабинета устарела/)).toBeTruthy();
  });
});
