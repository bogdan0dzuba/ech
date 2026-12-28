import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me } from "../api/types";
import { SessionProvider } from "../auth/session";
import Login from "./Login";

// Вход по паролю, «Забыли пароль?» и шаг пароля после регистрации кодом (Issue #889).

const me: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: null, email: "ivan@example.ru", yandex_linked: false },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};
let api: Record<string, ReturnType<typeof vi.fn>>;

async function setup(over: Record<string, unknown> = {}, withPassword = true) {
  api = {
    me: vi.fn().mockResolvedValue(null),
    startLogin: vi.fn(),
    authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true, password: true }),
    startEmailLogin: vi.fn().mockResolvedValue({ resend_after: 60, expires_in: 900 }),
    verifyEmailLogin: vi.fn().mockResolvedValue({ created: false, password_offer: false }),
    loginPassword: vi.fn().mockResolvedValue(undefined),
    setPassword: vi.fn().mockResolvedValue({ sessions_ended: 0 }),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={["/login"]}>
          <Routes>
            <Route path="/login" element={<Login />} />
            <Route path="/" element={<span>главная</span>} />
          </Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Вход в кабинет" });
  if (withPassword) await screen.findByRole("group", { name: "Как войти по почте" });
  else await screen.findByRole("button", { name: "Получить код" });
}

async function toPassword() {
  await userEvent.click(screen.getByRole("button", { name: "Пароль" }));
  await userEvent.click(screen.getByRole("checkbox", { name: /Согласен/ }));
  await userEvent.type(screen.getByLabelText("Почта"), "ivan@example.ru");
}

async function codeStep(email = "new@example.ru") {
  await userEvent.type(screen.getByLabelText("Почта"), email);
  await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
  await userEvent.type(await screen.findByLabelText("Код из письма"), "123456");
  await userEvent.click(screen.getByRole("button", { name: "Войти" }));
}

describe("вход по паролю", () => {
  beforeEach(() => localStorage.clear());

  it("по умолчанию вход по коду, переключатель ведет к паролю и запоминается", async () => {
    await setup();
    expect(screen.getByRole("button", { name: "Получить код" })).toBeTruthy();
    expect(screen.queryByLabelText("Пароль")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Пароль" }));
    expect(screen.getByLabelText("Пароль")).toBeTruthy();
    expect(localStorage.getItem("echo.loginMode")).toBe("password");
  });

  it("верный пароль: вход и главная", async () => {
    await setup();
    await toPassword();
    await userEvent.type(screen.getByLabelText("Пароль"), "пароль из слов 2026");
    api.me.mockResolvedValue(me);
    await userEvent.click(screen.getByRole("button", { name: "Войти" }));
    expect(await screen.findByText("главная")).toBeTruthy();
    expect(api.loginPassword).toHaveBeenCalledWith("ivan@example.ru", "пароль из слов 2026");
  });

  it("неверный пароль: одна ошибка на почту и пароль, поле пароля очищено", async () => {
    await setup({ loginPassword: vi.fn().mockRejectedValue(new ApiRequestError("bad_credentials", 400)) });
    await toPassword();
    await userEvent.type(screen.getByLabelText("Пароль"), "неверный пароль");
    await userEvent.click(screen.getByRole("button", { name: "Войти" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Неверная почта или пароль"));
    expect((screen.getByLabelText("Пароль") as HTMLInputElement).value).toBe("");
  });

  it("админ без приложения для кодов: объяснение и вход по коду", async () => {
    await setup({ loginPassword: vi.fn().mockRejectedValue(new ApiRequestError("admin_needs_totp", 403)) });
    await toPassword();
    await userEvent.type(screen.getByLabelText("Пароль"), "пароль из слов 2026");
    await userEvent.click(screen.getByRole("button", { name: "Войти" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("только с приложением для кодов"));
  });

  it("предел попыток: время ожидания словами, кнопка выключена", async () => {
    await setup({ loginPassword: vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429, { retry_after: 600 })) });
    await toPassword();
    await userEvent.type(screen.getByLabelText("Пароль"), "неверный пароль");
    await userEvent.click(screen.getByRole("button", { name: "Войти" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Повторите через"));
    expect(screen.getByRole("button", { name: "Войти" }).hasAttribute("disabled")).toBe(true);
  });

  it("без согласия не отправляет", async () => {
    await setup();
    await userEvent.click(screen.getByRole("button", { name: "Пароль" }));
    await userEvent.type(screen.getByLabelText("Почта"), "ivan@example.ru");
    await userEvent.type(screen.getByLabelText("Пароль"), "пароль из слов 2026");
    await userEvent.click(screen.getByRole("button", { name: "Войти" }));
    expect(api.loginPassword).not.toHaveBeenCalled();
    expect(screen.getByText("Без согласия войти нельзя.")).toBeTruthy();
  });

  it("показать и скрыть пароль", async () => {
    await setup();
    await userEvent.click(screen.getByRole("button", { name: "Пароль" }));
    const input = screen.getByLabelText("Пароль") as HTMLInputElement;
    expect(input.type).toBe("password");
    await userEvent.click(screen.getByRole("button", { name: "Показать пароль" }));
    expect(input.type).toBe("text");
    expect(screen.getByRole("button", { name: "Скрыть пароль" }).getAttribute("aria-pressed")).toBe("true");
    await userEvent.click(screen.getByRole("button", { name: "Скрыть пароль" }));
    expect(input.type).toBe("password");
  });

  it("пароль выключен на сервере: переключателя нет, только код", async () => {
    await setup({ authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true, password: false }) }, false);
    expect(screen.queryByRole("group", { name: "Как войти по почте" })).toBeNull();
    expect(screen.getByRole("button", { name: "Получить код" })).toBeTruthy();
  });
});

describe("пароль после входа по коду", () => {
  beforeEach(() => localStorage.clear());

  it("новый аккаунт: предложение пароля, «Пропустить» ведет в кабинет без пароля", async () => {
    await setup({ verifyEmailLogin: vi.fn().mockResolvedValue({ created: true, password_offer: true }) });
    await userEvent.click(screen.getByRole("checkbox", { name: /Согласен/ }));
    await codeStep();
    expect(await screen.findByRole("heading", { name: "Почта подтверждена" })).toBeTruthy();
    api.me.mockResolvedValue(me);
    await userEvent.click(screen.getByRole("button", { name: "Пропустить" }));
    expect(await screen.findByText("главная")).toBeTruthy();
    expect(api.setPassword).not.toHaveBeenCalled();
  });

  it("новый аккаунт: пароль сохраняется и ведет в кабинет", async () => {
    await setup({ verifyEmailLogin: vi.fn().mockResolvedValue({ created: true, password_offer: true }) });
    await userEvent.click(screen.getByRole("checkbox", { name: /Согласен/ }));
    await codeStep();
    await userEvent.type(await screen.findByLabelText("Новый пароль"), "пароль из слов 2026");
    api.me.mockResolvedValue(me);
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    expect(await screen.findByText("главная")).toBeTruthy();
    expect(api.setPassword).toHaveBeenCalledWith("пароль из слов 2026");
  });

  it("слабый пароль: текст сервера, шаг остается", async () => {
    await setup({
      verifyEmailLogin: vi.fn().mockResolvedValue({ created: true, password_offer: true }),
      setPassword: vi.fn().mockRejectedValue(new ApiRequestError("password_weak", 422)),
    });
    await userEvent.click(screen.getByRole("checkbox", { name: /Согласен/ }));
    await codeStep();
    await userEvent.type(await screen.findByLabelText("Новый пароль"), "1234567890");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("легко угадать"));
    expect(screen.queryByText("главная")).toBeNull();
  });

  it("существующий аккаунт без пароля: сразу в кабинет, без предложения", async () => {
    await setup({ verifyEmailLogin: vi.fn().mockResolvedValue({ created: false, password_offer: true }) });
    await userEvent.click(screen.getByRole("checkbox", { name: /Согласен/ }));
    api.me.mockResolvedValue(me);
    await codeStep("ivan@example.ru");
    expect(await screen.findByText("главная")).toBeTruthy();
  });

  it("«Забыли пароль?»: код на тот же адрес, затем новый пароль", async () => {
    await setup();
    await toPassword();
    await userEvent.click(screen.getByRole("button", { name: /Забыли пароль/ }));
    expect((screen.getByLabelText("Почта") as HTMLInputElement).value).toBe("ivan@example.ru");
    expect(screen.getByText(/сразу зададите новый пароль/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    expect(api.startEmailLogin).toHaveBeenCalledWith("ivan@example.ru");
    await userEvent.type(await screen.findByLabelText("Код из письма"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Войти" }));
    expect(await screen.findByRole("heading", { name: "Новый пароль" })).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Новый пароль"), "новый пароль 2027");
    api.me.mockResolvedValue(me);
    await userEvent.click(screen.getByRole("button", { name: "Сохранить пароль" }));
    expect(await screen.findByText("главная")).toBeTruthy();
    expect(api.setPassword).toHaveBeenCalledWith("новый пароль 2027");
  });
});
