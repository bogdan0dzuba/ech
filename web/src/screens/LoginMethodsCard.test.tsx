import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type LoginMethods, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { LoginMethodsCard } from "./LoginMethodsCard";
import { SessionsCard } from "./SessionsCard";

// Настройки: способы входа и сеансы (Issue #889).

const me: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: "ivan@example.ru", yandex_linked: true },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};
const soon = () => new Date(Date.now() + 5 * 60_000).toISOString();
const methods = (over: Partial<LoginMethods> = {}): LoginMethods => ({
  yandex: { linked: true, login: "ivan" },
  email: { address: "ivan@example.ru" },
  password: { set: false, set_at: null },
  available: { email: true, password: true },
  password_needs_totp: false,
  fresh_until: soon(),
  can_unlink: { yandex: true, email: true },
  ...over,
});

function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}

async function show(lm: LoginMethods, over: Record<string, unknown> = {}, card: "methods" | "sessions" = "methods") {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true, password: true }),
    loginMethods: vi.fn().mockResolvedValue(lm),
    setPassword: vi.fn().mockResolvedValue({ sessions_ended: 2 }),
    removePassword: vi.fn().mockResolvedValue({ sessions_ended: 0 }),
    unlinkYandex: vi.fn().mockResolvedValue({ sessions_ended: 1 }),
    unlinkEmail: vi.fn().mockResolvedValue({ sessions_ended: 0 }),
    listSessions: vi.fn().mockResolvedValue([
      { id: "s1", current: true, method: "password", device: "Chrome, Windows", created_at: "2026-12-18T09:00:00Z", last_seen_at: "2026-12-18T10:00:00Z" },
      { id: "s2", current: false, method: "email", device: "Safari, iPhone", created_at: "2026-12-17T09:00:00Z", last_seen_at: "2026-12-17T10:00:00Z" },
    ]),
    endSession: vi.fn().mockResolvedValue(undefined),
    logoutAll: vi.fn().mockResolvedValue(undefined),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready>{card === "methods" ? <LoginMethodsCard /> : <SessionsCard />}</Ready>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: card === "methods" ? "Способы входа" : "Сеансы" });
  return api;
}

describe("способы входа: почта", () => {
  const noEmail = (yandex_email: string | null) => ({ me: vi.fn().mockResolvedValue({ ...me, user: { ...me.user, email: null, yandex_email } }) });
  const lm = () => methods({ email: { address: null }, can_unlink: { yandex: false, email: false } });

  it("почты нет: адрес из Яндекс ID показан примером (решение 949)", async () => {
    await show(lm(), noEmail("ivan@yandex.example"));
    expect(await screen.findByText("Например, адрес из Яндекс ID: ivan@yandex.example")).toBeTruthy();
  });

  it("примера нет, если Яндекс адрес не отдал, почта уже есть или вход по почте выключен", async () => {
    await show(lm(), noEmail(null));
    await screen.findByRole("button", { name: "Привязать почту" });
    expect(screen.queryByText(/Например, адрес/)).toBeNull();
    cleanup();
    await show(methods(), { me: vi.fn().mockResolvedValue({ ...me, user: { ...me.user, yandex_email: "ivan@yandex.example" } }) });
    await screen.findByRole("button", { name: "Сменить почту" });
    expect(screen.queryByText(/Например, адрес/)).toBeNull();
    cleanup();
    const api = await show(lm(), { ...noEmail("ivan@yandex.example"), authMethods: vi.fn().mockResolvedValue({ yandex: true, email: false, password: false }) });
    await waitFor(() => expect(api.loginMethods).toHaveBeenCalled());
    expect(screen.queryByText(/Например, адрес/)).toBeNull();
  });
});

describe("способы входа: пароль", () => {
  it("свежий вход: пароль задается без текущего, другие сеансы закрыты", async () => {
    const api = await show(methods());
    await userEvent.click(await screen.findByRole("button", { name: "Задать пароль" }));
    expect(screen.queryByLabelText("Текущий пароль")).toBeNull();
    await userEvent.type(screen.getByLabelText("Новый пароль"), "пароль из слов 2026");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    await waitFor(() => expect(screen.getByText(/Пароль задан: теперь можно входить по почте и паролю. Другие сеансы закрыты: 2./)).toBeTruthy());
    expect(api.setPassword).toHaveBeenCalledWith("пароль из слов 2026", undefined);
    expect(api.loginMethods.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it("старый вход и пароль задан: нужен текущий пароль", async () => {
    const api = await show(methods({ fresh_until: null, password: { set: true, set_at: "2026-12-10T10:00:00Z" } }));
    expect(await screen.findByText(/Задан 10.12.2026/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Сменить пароль" }));
    await userEvent.type(screen.getByLabelText("Новый пароль"), "новый пароль 2027");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    expect(screen.getByRole("alert").textContent).toContain("Введите текущий пароль");
    expect(api.setPassword).not.toHaveBeenCalled();
    await userEvent.type(screen.getByLabelText("Текущий пароль"), "старый пароль 1");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    await waitFor(() => expect(api.setPassword).toHaveBeenCalledWith("новый пароль 2027", "старый пароль 1"));
  });

  it("ошибки сервера словами: слабый пароль, нужен новый вход", async () => {
    await show(methods(), { setPassword: vi.fn().mockRejectedValue(new ApiRequestError("password_weak", 422)) });
    await userEvent.click(await screen.findByRole("button", { name: "Задать пароль" }));
    await userEvent.type(screen.getByLabelText("Новый пароль"), "1234567890");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("легко угадать"));
  });

  it("админ без приложения для кодов: пароль не задается, объяснение", async () => {
    await show(methods({ password_needs_totp: true }));
    expect(await screen.findByText(/только вместе с приложением для кодов/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Задать пароль" })).toBeNull();
  });

  it("без почты: пароль не задается, объяснение", async () => {
    await show(methods({ email: { address: null }, can_unlink: { yandex: false, email: false } }));
    expect(await screen.findByText(/Сначала привяжите почту/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Задать пароль" })).toBeNull();
  });

  it("удалить пароль: подтверждение, затем запрос", async () => {
    const api = await show(methods({ password: { set: true, set_at: "2026-12-10T10:00:00Z" } }));
    await userEvent.click(await screen.findByRole("button", { name: "Удалить пароль" }));
    expect(api.removePassword).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Да, удалить" }));
    await waitFor(() => expect(screen.getByText("Пароль удален.")).toBeTruthy());
    expect(api.removePassword).toHaveBeenCalledWith(undefined);
  });

  it("пароль недоступен на сервере: строки пароля нет", async () => {
    await show(methods({ available: { email: true, password: false } }));
    await screen.findByText(/Привязан: ivan/);
    expect(screen.queryByText("Пароль")).toBeNull();
  });
});

describe("способы входа: отвязка", () => {
  it("отвязать Яндекс ID: предупреждение с адресом почты, запрос, итог", async () => {
    const api = await show(methods());
    const ya = (await screen.findAllByRole("button", { name: "Отвязать" }))[0];
    await userEvent.click(ya);
    expect(screen.getByText(/Войти можно будет по почте ivan@example.ru/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Да, отвязать" }));
    await waitFor(() => expect(screen.getByText("Яндекс ID отвязан. Другие сеансы закрыты: 1.")).toBeTruthy());
    expect(api.unlinkYandex).toHaveBeenCalled();
  });

  it("последний способ: кнопки «Отвязать» нет", async () => {
    await show(methods({ yandex: { linked: false, login: null }, can_unlink: { yandex: false, email: false } }));
    await screen.findByRole("button", { name: "Привязать Яндекс ID" });
    expect(screen.queryByRole("button", { name: "Отвязать" })).toBeNull();
  });

  it("отвязка почты предупреждает, что удалится и пароль", async () => {
    await show(methods({ password: { set: true, set_at: null } }));
    const buttons = await screen.findAllByRole("button", { name: "Отвязать" });
    await userEvent.click(buttons[1]);
    expect(screen.getByText(/Пароль тоже удалится/)).toBeTruthy();
  });

  it("старый вход: подсказка про 10 минут", async () => {
    await show(methods({ fresh_until: null }));
    expect(await screen.findByText(/в первые 10 минут после входа/)).toBeTruthy();
  });
});

describe("сеансы", () => {
  it("список: текущий отмечен, чужой можно завершить", async () => {
    const api = await show(methods(), {}, "sessions");
    const items = await screen.findAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(within(items[0]).getByText("Этот сеанс")).toBeTruthy();
    expect(within(items[0]).queryByRole("button")).toBeNull();
    expect(within(items[1]).getByText(/по коду из письма/)).toBeTruthy();
    await userEvent.click(within(items[1]).getByRole("button", { name: "Завершить сеанс: Safari, iPhone" }));
    await waitFor(() => expect(api.endSession).toHaveBeenCalledWith("s2"));
    expect(api.listSessions.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it("список не загрузился: «Выйти на всех устройствах» работает", async () => {
    const api = await show(methods(), { listSessions: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) }, "sessions");
    expect(await screen.findByText(/Список сеансов сейчас не загрузился/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Выйти на всех устройствах" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, выйти везде" }));
    await waitFor(() => expect(api.logoutAll).toHaveBeenCalledOnce());
  });
});
