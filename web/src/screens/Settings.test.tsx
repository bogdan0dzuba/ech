import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Settings from "./Settings";

const emailUser: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: null, email: "ivan@example.ru", yandex_linked: false, has_password: false },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  connections: [],
  site: null,
};
const yandexUser: Me = { ...emailUser, user: { ...emailUser.user, yandex_login: "ivan", email: null, yandex_linked: true, has_password: false } };
const assign = vi.fn();

function Ready() {
  const { state } = useSession();
  const loc = useLocation();
  if (state.status !== "ready") return null;
  return (
    <>
      <span data-testid="search">{loc.search}</span>
      <Settings />
    </>
  );
}

async function show(me: Me, path = "/settings", over: Record<string, unknown> = {}) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true, password: false }),
    linkYandex: vi.fn().mockResolvedValue("https://oauth.yandex.ru/authorize?link=1"),
    startAccountEmail: vi.fn().mockResolvedValue({ resend_after: 60, expires_in: 900 }),
    verifyAccountEmail: vi.fn().mockResolvedValue({ merged: false }),
    setPassword: vi.fn().mockResolvedValue(undefined),
    logout: vi.fn().mockResolvedValue(undefined),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Способы входа" });
  return api;
}

describe("настройки: способы входа", () => {
  beforeEach(() => {
    assign.mockReset();
    Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
  });

  it("почтовый пользователь: Яндекс не привязан, почта показана, логина нет", async () => {
    await show(emailUser);
    expect(screen.getByText("не привязан")).toBeTruthy();
    expect(screen.getAllByText(/ivan@example\.ru/).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Привязать Яндекс ID" })).toBeTruthy();
    expect((await screen.findByRole("button", { name: "Сменить почту" }))).toBeTruthy();
    expect(screen.getByText(/войдите в Яндекс ID на следующем шаге/)).toBeTruthy();
  });

  it("привязка Яндекс ID: просит адрес у сервера и переходит по нему", async () => {
    const api = await show(emailUser);
    await userEvent.click(screen.getByRole("button", { name: "Привязать Яндекс ID" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://oauth.yandex.ru/authorize?link=1"));
    expect(api.linkYandex).toHaveBeenCalled();
  });

  it("already_linked от сервера показывается понятным текстом, перехода нет", async () => {
    await show(emailUser, "/settings", { linkYandex: vi.fn().mockRejectedValue(new ApiRequestError("already_linked", 409)) });
    await userEvent.click(screen.getByRole("button", { name: "Привязать Яндекс ID" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("уже привязан"));
    expect(assign).not.toHaveBeenCalled();
  });

  it("Яндекс-пользователь: кнопки привязки Яндекса нет, почту можно привязать", async () => {
    await show(yandexUser);
    expect(screen.queryByRole("button", { name: "Привязать Яндекс ID" })).toBeNull();
    expect((await screen.findByRole("button", { name: "Привязать почту" }))).toBeTruthy();
    expect(screen.queryByText(/войдите в Яндекс ID на следующем шаге/)).toBeNull();
  });

  it("вход по почте выключен на сервере: кнопки привязки почты нет", async () => {
    const api = await show(yandexUser, "/settings", { authMethods: vi.fn().mockResolvedValue({ yandex: true, email: false, password: false }) });
    await waitFor(() => expect(api.authMethods).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Привязать почту" })).toBeNull();
  });

  it("возврат ?linked=yandex&merged=1: говорит про объединение и убирает параметры", async () => {
    await show(emailUser, "/settings?linked=yandex&merged=1");
    await waitFor(() => expect(screen.getByText(/мы объединили их/)).toBeTruthy());
    await waitFor(() => expect(screen.getByTestId("search").textContent).toBe(""));
  });

  it("возврат ?linked=yandex: баннер, параметр убран из адреса, сессия перечитана", async () => {
    const api = await show(emailUser, "/settings?linked=yandex");
    await waitFor(() => expect(screen.getByText(/Яндекс ID привязан к аккаунту/)).toBeTruthy());
    await waitFor(() => expect(screen.getByTestId("search").textContent).toBe(""));
    expect(api.me.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it.each([
    ["denied", "не дали доступ"],
    ["already_linked", "уже привязан"],
    ["merge_needs_support", "объединим вручную"],
    ["session_expired", "Время привязки вышло"],
    ["oauth_failed", "не получилось"],
    ["weird", "weird"],
  ])("возврат ?link_error=%s: баннер с текстом, параметр убран", async (code, text) => {
    await show(emailUser, `/settings?link_error=${code}`);
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain(text));
    await waitFor(() => expect(screen.getByTestId("search").textContent).toBe(""));
  });

  it("привязка почты: адрес, код, готово и сессия перечитана", async () => {
    const api = await show(yandexUser);
    await userEvent.click((await screen.findByRole("button", { name: "Привязать почту" })));
    await userEvent.type(screen.getByLabelText("Почта"), "new@example.ru");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await userEvent.type(await screen.findByLabelText("Код из письма"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить почту" }));
    await waitFor(() => expect(screen.getByText("Почта привязана.")).toBeTruthy());
    expect(api.startAccountEmail).toHaveBeenCalledWith("new@example.ru");
    expect(api.verifyAccountEmail).toHaveBeenCalledWith("123456");
    expect(api.me.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it("merged=true: говорит про объединение", async () => {
    await show(yandexUser, "/settings", { verifyAccountEmail: vi.fn().mockResolvedValue({ merged: true }) });
    await userEvent.click((await screen.findByRole("button", { name: "Привязать почту" })));
    await userEvent.type(screen.getByLabelText("Почта"), "merge@example.ru");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await userEvent.type(await screen.findByLabelText("Код из письма"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить почту" }));
    await waitFor(() => expect(screen.getByText(/мы объединили их/)).toBeTruthy());
  });

  it("merge_needs_support: просит написать в поддержку", async () => {
    await show(yandexUser, "/settings", { verifyAccountEmail: vi.fn().mockRejectedValue(new ApiRequestError("merge_needs_support", 409)) });
    await userEvent.click((await screen.findByRole("button", { name: "Привязать почту" })));
    await userEvent.type(screen.getByLabelText("Почта"), "taken@example.ru");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await userEvent.type(await screen.findByLabelText("Код из письма"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить почту" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("объединим вручную"));
  });

  it("same_email при запросе кода: понятный текст", async () => {
    await show(emailUser, "/settings", { startAccountEmail: vi.fn().mockRejectedValue(new ApiRequestError("same_email", 409)) });
    await userEvent.click((await screen.findByRole("button", { name: "Сменить почту" })));
    await userEvent.type(screen.getByLabelText("Почта"), "ivan@example.ru");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("уже привязана"));
  });
});

describe("настройки: пароль", () => {
  const withPw: Me = { ...emailUser, user: { ...emailUser.user, has_password: true } };
  const on = () => ({ authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true, password: true }) });

  beforeEach(() => {
    assign.mockReset();
    Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
  });

  it("password=false или нет поля: строки «Пароль» нет", async () => {
    const api = await show(emailUser);
    await waitFor(() => expect(api.authMethods).toHaveBeenCalled());
    expect(screen.queryByText("Не задан")).toBeNull();
    expect(screen.queryByRole("button", { name: "Задать пароль" })).toBeNull();
    const api2 = await show(emailUser, "/settings", { authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true }) });
    await waitFor(() => expect(api2.authMethods).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Задать пароль" })).toBeNull();
  });

  it("пароля нет: «Не задан», задать без текущего пароля, баннер и перечитывание сессии", async () => {
    const api = await show(emailUser, "/settings", on());
    expect(await screen.findByText("Не задан")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Задать пароль" }));
    expect(screen.queryByLabelText("Текущий пароль")).toBeNull();
    const field = screen.getByLabelText("Новый пароль") as HTMLInputElement;
    expect(field.getAttribute("autocomplete")).toBe("new-password");
    expect(screen.getByText("От 8 символов")).toBeTruthy();
    await userEvent.type(field, "long-password");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    await waitFor(() => expect(screen.getByText("Пароль сохранен, другие устройства вышли из кабинета.")).toBeTruthy());
    expect(api.setPassword).toHaveBeenCalledWith("long-password", undefined);
    expect(api.me.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByLabelText("Новый пароль")).toBeNull();
  });

  it("пароль есть: «Задан», смена требует текущий пароль и отправляет оба", async () => {
    const api = await show(withPw, "/settings", on());
    expect(await screen.findByText("Задан")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Сменить пароль" }));
    expect((screen.getByLabelText("Текущий пароль") as HTMLInputElement).getAttribute("autocomplete")).toBe("current-password");
    await userEvent.type(screen.getByLabelText("Новый пароль"), "another-password");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    expect(screen.getByRole("alert").textContent).toContain("текущий пароль");
    await userEvent.type(screen.getByLabelText("Текущий пароль"), "old-password");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    await waitFor(() => expect(api.setPassword).toHaveBeenCalledWith("another-password", "old-password"));
    await waitFor(() => expect(screen.getByText(/Пароль сохранен/)).toBeTruthy());
  });

  it("bad_current_password: текст ошибки, форма остается, текущий пароль очищен", async () => {
    await show(withPw, "/settings", { ...on(), setPassword: vi.fn().mockRejectedValue(new ApiRequestError("bad_current_password", 400)) });
    await userEvent.click(await screen.findByRole("button", { name: "Сменить пароль" }));
    await userEvent.type(screen.getByLabelText("Текущий пароль"), "wrong-password");
    await userEvent.type(screen.getByLabelText("Новый пароль"), "another-password");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Текущий пароль неверный"));
    expect((screen.getByLabelText("Текущий пароль") as HTMLInputElement).value).toBe("");
    expect(screen.queryByText(/Пароль сохранен/)).toBeNull();
  });

  it("короткий пароль отсекается до запроса, weak_password от сервера показывается текстом", async () => {
    const api = await show(emailUser, "/settings", { ...on(), setPassword: vi.fn().mockRejectedValue(new ApiRequestError("weak_password", 422)) });
    await userEvent.click(await screen.findByRole("button", { name: "Задать пароль" }));
    await userEvent.type(screen.getByLabelText("Новый пароль"), "short");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    expect(screen.getByRole("alert").textContent).toContain("от 8 до 128");
    expect(api.setPassword).not.toHaveBeenCalled();
    await userEvent.clear(screen.getByLabelText("Новый пароль"));
    await userEvent.type(screen.getByLabelText("Новый пароль"), "12345678");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    await waitFor(() => expect(api.setPassword).toHaveBeenCalled());
    expect(screen.getByRole("alert").textContent).toContain("Пароль не подходит");
  });

  it("reauth_required: текст про 10 минут и кнопка «Выйти и войти заново» закрывает сеанс", async () => {
    const api = await show(emailUser, "/settings", { ...on(), setPassword: vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403)) });
    await userEvent.click(await screen.findByRole("button", { name: "Задать пароль" }));
    await userEvent.type(screen.getByLabelText("Новый пароль"), "long-password");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Войдите заново и задайте пароль в течение 10 минут."));
    await userEvent.click(screen.getByRole("button", { name: "Выйти и войти заново" }));
    await waitFor(() => expect(api.logout).toHaveBeenCalled());
  });

  it("email_required от сервера: просит привязать почту", async () => {
    await show(emailUser, "/settings", { ...on(), setPassword: vi.fn().mockRejectedValue(new ApiRequestError("email_required", 409)) });
    await userEvent.click(await screen.findByRole("button", { name: "Задать пароль" }));
    await userEvent.type(screen.getByLabelText("Новый пароль"), "long-password");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Сначала привяжите почту"));
  });

  it("нет почты: «Сначала привяжите почту» и кнопки пароля нет", async () => {
    await show(yandexUser, "/settings", on());
    await waitFor(() => expect(screen.getByText("Сначала привяжите почту")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Задать пароль" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Сменить пароль" })).toBeNull();
  });

  it("отмена закрывает форму без запроса; нет буквы «ё»", async () => {
    const api = await show(emailUser, "/settings", on());
    await userEvent.click(await screen.findByRole("button", { name: "Задать пароль" }));
    await userEvent.click(screen.getByRole("button", { name: "Отмена" }));
    expect(screen.queryByLabelText("Новый пароль")).toBeNull();
    expect(api.setPassword).not.toHaveBeenCalled();
    expect(document.body.textContent).not.toMatch(/[ёЁ]/);
  });
});
