import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { normalizeVk } from "../api/client";
import { ApiProvider } from "../api/context";
import { setActiveProject } from "../api/project";
import { ApiRequestError, type Api, type Me, type VkAccess as Access } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { VK_CONSENT_TEXT, VK_CONSENT_VERSION, vkHidden, vkName } from "../vkChannel";
import { VkAccess } from "./VkAccess";

const me: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: null, email: null, yandex_linked: false },
  client: { id: "a", name: "Проект", slug: "a" }, platform_role: "client", membership_role: "owner",
  admin_sections: [], connections: [], site: null,
};
const KEY = "vk1.a." + "K".repeat(60);
const empty: Access = { status: "none", reason: null, group: null, group_url: null, checked_at: null, autopost: false, available: true, consent_version: VK_CONSENT_VERSION, problem: null };
const connected: Access = { ...empty, status: "active", group: "Кухни", group_url: "https://vk.com/club1", autopost: true };

function Ready() {
  return useSession().state.status === "ready" ? <VkAccess /> : null;
}
async function show(user: Me = me, overrides: Record<string, unknown> = {}) {
  const api = { me: vi.fn().mockResolvedValue(user), getVkAccess: vi.fn().mockResolvedValue(empty), ...overrides };
  const view = render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Ready /></MemoryRouter></SessionProvider></ApiProvider>);
  await screen.findByText(/^(Не подключено|Подключено|Нужно действие)$/);
  return view;
}
const button = (name: string) => screen.getByRole("button", { name });
const get = (value: Access) => ({ getVkAccess: vi.fn().mockResolvedValue(value) });
const field = () => screen.getByLabelText("Скопируйте ключ сюда") as HTMLInputElement;

afterEach(() => setActiveProject(null));

describe("Сообщество ВКонтакте", () => {
  it("участник и поддержка видят состояние без управления", async () => {
    for (const user of [{ ...me, membership_role: "member" as const }, { ...me, support: { expires_at: "2030-01-01" } }]) {
      const view = await show(user, get(connected));
      expect(screen.queryAllByRole("button")).toHaveLength(0);
      expect(screen.queryByRole("checkbox")).toBeNull();
      expect(screen.getByText("Анонсы новых статей публикуются автоматически.")).toBeTruthy();
      view.unmount();
    }
  });

  it("ключ подключает сообщество и пропадает с экрана", async () => {
    const user = userEvent.setup();
    const connectVk = vi.fn().mockResolvedValue(connected);
    await show(me, { connectVk });
    await user.click(button("Подключить ВКонтакте"));
    expect(field().type).toBe("password");
    expect(screen.getByText(VK_CONSENT_TEXT)).toBeTruthy();
    await user.click(button("Разрешить и подключить"));
    expect(connectVk).not.toHaveBeenCalled(); // пустое поле не отправляем
    await user.type(field(), ` ${KEY} `);
    await user.click(button("Разрешить и подключить"));
    await screen.findByText("Подключено");
    expect(connectVk).toHaveBeenCalledWith({ key: KEY, consent: true, consent_version: VK_CONSENT_VERSION });
    expect(screen.queryByLabelText("Скопируйте ключ сюда")).toBeNull();
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(true);
    await user.click(button("Заменить ключ"));
    expect(field().value).toBe("");
  });

  it("отказ объясняет, что исправить, и оставляет форму", async () => {
    const user = userEvent.setup();
    const connectVk = vi.fn().mockRejectedValueOnce(new ApiRequestError("no_wall_right", 422)).mockRejectedValue(new Error(KEY));
    await show(me, { connectVk });
    await user.click(button("Подключить ВКонтакте"));
    await user.type(field(), KEY);
    await user.click(button("Разрешить и подключить"));
    await screen.findByText(/нет доступа к стене/);
    expect(field().value).toBe(KEY);
    await user.click(button("Разрешить и подключить"));
    await screen.findByText("Не получилось. Повторите позже.");
    expect(document.body.textContent).not.toContain(KEY);
    await user.click(button("Отмена"));
    await user.click(button("Подключить ВКонтакте"));
    expect(field().value).toBe("");
  });

  it("пока подключение не открыто, карточки нет; подключенное сообщество видно", async () => {
    const getVkAccess = vi.fn().mockResolvedValue({ ...empty, available: false });
    const api = { me: vi.fn().mockResolvedValue(me), getVkAccess };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Ready /></MemoryRouter></SessionProvider></ApiProvider>);
    await waitFor(() => expect(getVkAccess).toHaveBeenCalled());
    await getVkAccess.mock.results[0].value;
    expect(screen.queryByText("Сообщество ВКонтакте")).toBeNull();
    expect(vkHidden(null)).toBe(false); // сбой ответа: карточка с «Повторить»
    await show(me, get({ ...connected, available: false }));
    expect(button("Отключить")).toBeTruthy();
    expect(normalizeVk({ status: "none" }).available).toBe(false);
  });

  it("другая версия текста согласия на сервере: подключить нельзя", async () => {
    await show(me, get({ ...empty, consent_version: "другая" }));
    await userEvent.click(button("Подключить ВКонтакте"));
    expect((button("Разрешить и подключить") as HTMLButtonElement).disabled).toBe(true);
  });

  it("проверка сразу после подключения не выглядит сбоем, другой отказ виден", async () => {
    const checkVkAccess = vi.fn().mockRejectedValueOnce({ code: "rate_limited" }).mockRejectedValue({ code: "network" });
    await show(me, { ...get(connected), checkVkAccess });
    await userEvent.click(button("Проверить"));
    await screen.findByText("Только что проверяли. Повторите через 10 секунд.");
    expect(document.querySelector(".banner.crit")).toBeNull();
    await userEvent.click(button("Проверить"));
    await screen.findByText(/ВКонтакте не отвечает/);
    expect(document.querySelector(".banner.crit")).toBeTruthy();
  });

  it("переключатель, проверка и отключение с подтверждением", async () => {
    const user = userEvent.setup();
    const disconnectVk = vi.fn().mockResolvedValue({ disconnected: true });
    const setVkAutopost = vi.fn().mockResolvedValue({ ...connected, autopost: false });
    const checkVkAccess = vi.fn().mockResolvedValue({ ...connected, status: "needs_action", reason: "key_invalid" });
    const getVkAccess = vi.fn().mockResolvedValueOnce(connected).mockResolvedValue({ ...empty, reason: "client" });
    await show(me, { getVkAccess, disconnectVk, setVkAutopost, checkVkAccess });
    await user.click(screen.getByRole("checkbox"));
    await screen.findByText(/Анонсы выключены/);
    expect(setVkAutopost).toHaveBeenCalledWith(false);
    await user.click(button("Проверить"));
    await screen.findByText(/Ключ не действует/);
    await user.click(button("Отключить"));
    expect(disconnectVk).not.toHaveBeenCalled();
    await user.click(button("Да, отключить"));
    await screen.findByText(/ключ у нас стерт/);
    expect(screen.getByText("Не подключено")).toBeTruthy();
  });

  it("смена проекта в другой вкладке останавливает действие", async () => {
    const setVkAutopost = vi.fn();
    await show(me, { ...get(connected), setVkAutopost });
    setActiveProject("b");
    await userEvent.click(screen.getByRole("checkbox"));
    expect(setVkAutopost).not.toHaveBeenCalled();
    expect(screen.getByText(/Проект изменился/)).toBeTruthy();
  });

  it("ответ сервера: чужой адрес и неизвестный статус не проходят", () => {
    expect(normalizeVk({ ...connected, group_url: "javascript:alert(1)", autopost: "да" })).toMatchObject({ group_url: null, autopost: false });
    expect(() => normalizeVk({ status: "странный" })).toThrow();
  });
});

it("из вставленного берется только имя сообщества, чужой адрес ссылкой не становится", () => {
  const ok: Record<string, string> = {
    "vk.com/kuhni": "kuhni", "https://vk.ru/kuhni_msk/?from=x": "kuhni_msk", "m.vk.com/public123": "club123",
    "club123": "club123", "123": "club123", "@kuhni": "kuhni", " https://www.vk.com/event77 ": "club77",
  };
  for (const [address, name] of Object.entries(ok)) expect(vkName(address)).toBe(name);
  for (const bad of ["", "vk.com", "https://vk.com/", "vk.com/id5", "vk.com/feed", "https://t.me/kanal", "site.ru",
    "vk.com/kuhni/wall", "javascript:alert(1)", "кухни", "vk.com.evil.ru/x"]) expect(vkName(bad)).toBeNull();
});

describe("ссылка на ключи сообщества", () => {
  const open = async (findVkPage: Api["findVkPage"]) => {
    await show(me, { findVkPage });
    await userEvent.click(button("Подключить ВКонтакте"));
    return screen.getByLabelText("Вставьте ссылку на свое сообщество ВКонтакте");
  };
  const link = () => screen.queryByRole("link", { name: "Открыть ключи ВКонтакте" });

  it("номер в адресе: ссылка сразу, сервер не спрашиваем, ее можно скопировать", async () => {
    const find = vi.fn();
    const address = await open(find);
    expect(link()).toBeNull();
    await userEvent.type(address, "https://vk.ru/club244657570{Enter}");
    expect(link()?.getAttribute("href")).toBe("https://vk.ru/club244657570?act=tokens");
    const copy = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
    await userEvent.click(button("Скопировать ссылку"));
    expect(copy).toHaveBeenCalledWith("https://vk.ru/club244657570?act=tokens");
    expect(find).not.toHaveBeenCalled();
  });

  it("короткое имя: номер узнает сервер", async () => {
    const find = vi.fn().mockResolvedValue({ url: "https://vk.ru/club5?act=tokens", problem: null });
    await userEvent.type(await open(find), "vk.com/kuhni");
    await waitFor(() => expect(link()?.getAttribute("href")).toBe("https://vk.ru/club5?act=tokens"), { timeout: 3000 });
    expect(find).toHaveBeenLastCalledWith("vk.com/kuhni");
  });

  it("такого сообщества нет: ссылки нет, есть объяснение", async () => {
    await userEvent.type(await open(vi.fn().mockResolvedValue({ url: null, problem: "not_group" })), "vk.com/ivan");
    await screen.findByText(/Не нашли такое сообщество/, undefined, { timeout: 3000 });
    expect(link()).toBeNull();
  });

  it("номер не узнали: угаданной ссылки нет, путь по меню открыт", async () => {
    await userEvent.type(await open(vi.fn().mockRejectedValue(new Error())), "vk.com/kuhni");
    await screen.findByText(/Не смогли узнать номер/, undefined, { timeout: 3000 });
    expect(link()).toBeNull();
    expect(screen.getByText("Ключи доступа").closest("details")?.open).toBe(true);
  });
});
