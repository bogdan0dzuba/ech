import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me } from "../api/types";
import { SessionProvider } from "../auth/session";
import Login from "./Login";

const emailMe: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: null, email: "ivan@example.ru", yandex_linked: false, has_password: false },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  connections: [],
  site: null,
};
const assign = vi.fn();
let api: Record<string, ReturnType<typeof vi.fn>>;

function makeApi(over: Record<string, unknown> = {}) {
  return {
    me: vi.fn().mockResolvedValue(null),
    startLogin: vi.fn().mockResolvedValue("https://oauth.yandex.ru/authorize?x=1"),
    authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true, password: false }),
    startEmailLogin: vi.fn().mockResolvedValue({ resend_after: 60, expires_in: 900 }),
    verifyEmailLogin: vi.fn().mockResolvedValue({ password_set: false }),
    passwordLogin: vi.fn().mockResolvedValue(undefined),
    ...over,
  };
}

async function setup(path = "/login", over: Record<string, unknown> = {}) {
  api = makeApi(over);
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path="/login" element={<Login />} />
            <Route path="/" element={<span>главная</span>} />
          </Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Вход в кабинет" });
}

async function toCodeStep(user: ReturnType<typeof userEvent.setup> = userEvent.setup()) {
  await screen.findByRole("button", { name: "Получить код" });
  await user.click(screen.getByRole("checkbox"));
  await user.type(screen.getByLabelText("Почта"), "ivan@example.ru");
  await user.click(screen.getByRole("button", { name: "Получить код" }));
  await screen.findByLabelText("Код из письма");
}

describe("экран входа", () => {
  beforeEach(() => {
    assign.mockReset();
    Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
  });

  it("без согласия на вход не переходит и говорит почему", async () => {
    await setup();
    await userEvent.click(screen.getByRole("button", { name: "Войти через Яндекс ID" }));
    expect(assign).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toContain("согласия");
  });

  it("с согласием просит адрес у сервера и переходит в Яндекс", async () => {
    await setup();
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.click(screen.getByRole("button", { name: "Войти через Яндекс ID" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://oauth.yandex.ru/authorize?x=1"));
  });

  it("показывает понятную ошибку по коду от сервера и не выдумывает ссылку на оферту", async () => {
    await setup("/login?auth_error=denied");
    expect(screen.getByRole("alert").textContent).toContain("не дали доступ");
    expect(screen.queryByText("оферту")).toBeNull();
  });

  it("незнакомый код показывается как есть", async () => {
    await setup("/login?auth_error=weird_code");
    expect(screen.getByRole("alert").textContent).toContain("weird_code");
  });

  it("email=false: формы почты нет, остается только Яндекс", async () => {
    await setup("/login", { authMethods: vi.fn().mockResolvedValue({ yandex: true, email: false, password: false }) });
    await waitFor(() => expect(api.authMethods).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Получить код" })).toBeNull();
    expect(screen.queryByText("или по почте")).toBeNull();
    expect(screen.getByRole("button", { name: "Войти через Яндекс ID" })).toBeTruthy();
    expect(screen.getByText(/Через Яндекс мы просим логин, имя и права/).textContent).not.toContain("По почте");
  });

  it("ошибка сети при запросе способов: только Яндекс", async () => {
    await setup("/login", { authMethods: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    await waitFor(() => expect(api.authMethods).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Получить код" })).toBeNull();
    expect(screen.getByRole("button", { name: "Войти через Яндекс ID" })).toBeTruthy();
  });

  it("почта включена: видны оба способа, пояснения и точная фраза про данные", async () => {
    await setup();
    await screen.findByRole("button", { name: "Получить код" });
    expect(screen.getByText("или по почте")).toBeTruthy();
    expect(screen.getByText(/Метрику и Вебмастер подключают через Яндекс ID/)).toBeTruthy();
    expect(screen.getByText(/Уже регистрировались\? Входите тем же способом/)).toBeTruthy();
    expect(screen.getByText(/По почте просим только адрес/)).toBeTruthy();
    expect(document.body.textContent).not.toContain("Почту и телефон не запрашиваем");
    expect(document.body.textContent).not.toMatch(/[ёЁ]/);
  });

  it("получить код без согласия нельзя: запрос не уходит", async () => {
    await setup();
    await screen.findByRole("button", { name: "Получить код" });
    await userEvent.type(screen.getByLabelText("Почта"), "ivan@example.ru");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    expect(api.startEmailLogin).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toContain("согласия");
  });

  it("плохой адрес отсекается до запроса", async () => {
    await setup();
    await screen.findByRole("button", { name: "Получить код" });
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.type(screen.getByLabelText("Почта"), "не-почта");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    expect(api.startEmailLogin).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toContain("адрес почты");
  });

  it("шаги: адрес, потом код; «Изменить почту» возвращает к адресу, отсчет блокирует повтор", async () => {
    await setup();
    await toCodeStep();
    expect(api.startEmailLogin).toHaveBeenCalledWith("ivan@example.ru");
    const code = screen.getByLabelText("Код из письма") as HTMLInputElement;
    expect(code.getAttribute("inputmode")).toBe("numeric");
    expect(code.getAttribute("autocomplete")).toBe("one-time-code");
    await userEvent.type(code, "12a34b5678");
    expect(code.value).toBe("123456");
    const again = screen.getByRole("button", { name: /Отправить код еще раз/ }) as HTMLButtonElement;
    expect(again.disabled).toBe(true);
    expect(again.textContent).toContain("60 с");
    expect(screen.getByText(/проверьте папку «Спам»/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Изменить почту" }));
    expect((screen.getByLabelText("Почта") as HTMLInputElement).value).toBe("ivan@example.ru");
    expect(screen.queryByLabelText("Код из письма")).toBeNull();
  });

  it("обратный отсчет доходит до нуля и открывает повторную отправку", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      await setup();
      await toCodeStep(user);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(61_000);
      });
      const again = screen.getByRole("button", { name: "Отправить код еще раз" }) as HTMLButtonElement;
      expect(again.disabled).toBe(false);
      await user.click(again);
      expect(api.startEmailLogin).toHaveBeenCalledTimes(2);
      expect((screen.getByRole("button", { name: /Отправить код еще раз/ }) as HTMLButtonElement).disabled).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it("bad_code: показывает, сколько попыток осталось, и очищает поле", async () => {
    await setup("/login", { verifyEmailLogin: vi.fn().mockRejectedValue(new ApiRequestError("bad_code", 400, { attempts_left: 2 })) });
    await toCodeStep();
    await userEvent.type(screen.getByLabelText("Код из письма"), "111111");
    await userEvent.click(screen.getByRole("button", { name: "Войти" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Осталось 2 попытки"));
    expect((screen.getByLabelText("Код из письма") as HTMLInputElement).value).toBe("");
  });

  it("code_expired: предлагает запросить новый код", async () => {
    await setup("/login", { verifyEmailLogin: vi.fn().mockRejectedValue(new ApiRequestError("code_expired", 400)) });
    await toCodeStep();
    await userEvent.type(screen.getByLabelText("Код из письма"), "111111");
    await userEvent.click(screen.getByRole("button", { name: "Войти" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Запросите новый код"));
  });

  it("rate_limited при запросе кода: текст с временем и отсчетом", async () => {
    await setup("/login", { startEmailLogin: vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429, { retry_after: 45 })) });
    await screen.findByRole("button", { name: "Получить код" });
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.type(screen.getByLabelText("Почта"), "ivan@example.ru");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("через 45 секунд"));
    expect(screen.queryByLabelText("Код из письма")).toBeNull();
  });

  it.each([
    ["signup_closed", 403, "Регистрация сейчас закрыта"],
    ["disabled", 403, "аккаунт отключен"],
    ["email_login_disabled", 404, "Вход по почте сейчас выключен"],
  ])("ошибка проверки кода %s понятным текстом", async (c, status, text) => {
    await setup("/login", { verifyEmailLogin: vi.fn().mockRejectedValue(new ApiRequestError(c, status)) });
    await toCodeStep();
    await userEvent.type(screen.getByLabelText("Код из письма"), "111111");
    await userEvent.click(screen.getByRole("button", { name: "Войти" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain(text));
  });

  it("верный код: перечитывает сессию и уходит на главную", async () => {
    await setup();
    api.me.mockResolvedValue(emailMe);
    await toCodeStep();
    await userEvent.type(screen.getByLabelText("Код из письма"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Войти" }));
    expect(await screen.findByText("главная")).toBeTruthy();
    expect(api.verifyEmailLogin).toHaveBeenCalledWith("123456");
    expect(api.me.mock.calls.length).toBeGreaterThanOrEqual(2);
  });
});

describe("экран входа: пароль рядом с кодом", () => {
  const fresh = () => ({ authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true, password: true }) });
  beforeEach(() => {
    assign.mockReset();
    Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
  });

  async function openPassword(over: Record<string, unknown> = {}) {
    await setup("/login", { ...fresh(), ...over });
    await screen.findByRole("tab", { name: "Пароль" });
  }
  async function fillLogin(email = "ivan@example.ru", pw = "long-password", consent = true) {
    const user = userEvent.setup();
    if (consent) await user.click(screen.getByRole("checkbox"));
    await user.type(screen.getByLabelText("Почта"), email);
    await user.type(screen.getByLabelText("Пароль"), pw);
    await user.click(screen.getByRole("button", { name: "Войти" }));
  }

  it("password=true: по умолчанию вкладка «Пароль», рядом «Код из письма» и «Регистрация», ссылки и нет буквы «ё»", async () => {
    await openPassword();
    expect(screen.getByRole("tab", { name: "Пароль" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.getByRole("tab", { name: "Код из письма" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Регистрация" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Забыли пароль?" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Войти по коду из письма" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Зарегистрироваться" })).toBeTruthy();
    const pw = screen.getByLabelText("Пароль") as HTMLInputElement;
    expect(pw.type).toBe("password");
    expect(pw.getAttribute("autocomplete")).toBe("current-password");
    expect((screen.getByLabelText("Почта") as HTMLInputElement).getAttribute("autocomplete")).toBe("email");
    expect(screen.queryByLabelText("Код из письма")).toBeNull();
    expect(screen.getByRole("button", { name: "Войти через Яндекс ID" })).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/[ёЁ]/);
  });

  it("password=false или нет поля: вкладок нет, остается код как раньше", async () => {
    await setup("/login", { authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true }) });
    await screen.findByRole("button", { name: "Получить код" });
    expect(screen.queryByRole("tab")).toBeNull();
    expect(screen.queryByLabelText("Пароль")).toBeNull();
  });

  it("password=true при email=false: формы нет", async () => {
    await setup("/login", { authMethods: vi.fn().mockResolvedValue({ yandex: true, email: false, password: true }) });
    await waitFor(() => expect(api.authMethods).toHaveBeenCalled());
    expect(screen.queryByRole("tab")).toBeNull();
  });

  it("кнопка показать пароль переключает тип поля", async () => {
    await openPassword();
    await userEvent.type(screen.getByLabelText("Пароль"), "secret-pass");
    await userEvent.click(screen.getByRole("button", { name: "Показать пароль" }));
    expect((screen.getByLabelText("Пароль") as HTMLInputElement).type).toBe("text");
    await userEvent.click(screen.getByRole("button", { name: "Скрыть пароль" }));
    expect((screen.getByLabelText("Пароль") as HTMLInputElement).type).toBe("password");
  });

  it("вход по паролю без согласия не уходит на сервер", async () => {
    await openPassword();
    await fillLogin("ivan@example.ru", "long-password", false);
    expect(api.passwordLogin).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toContain("согласия");
  });

  it("верная пара: запрос с почтой и паролем, сессия перечитана, переход на главную", async () => {
    await openPassword();
    api.me.mockResolvedValue(emailMe);
    await fillLogin();
    expect(await screen.findByText("главная")).toBeTruthy();
    expect(api.passwordLogin).toHaveBeenCalledWith("ivan@example.ru", "long-password");
    expect(api.me.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it("bad_credentials: точный текст и поле пароля очищено", async () => {
    await openPassword({ passwordLogin: vi.fn().mockRejectedValue(new ApiRequestError("bad_credentials", 401)) });
    await fillLogin();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Неверная почта или пароль. Если пароль не задавали, войдите по коду из письма."));
    expect((screen.getByLabelText("Пароль") as HTMLInputElement).value).toBe("");
  });

  it.each([
    ["disabled", 403, "аккаунт отключен"],
    ["email_login_disabled", 404, "Вход по почте сейчас выключен"],
    ["consent_required", 400, "Нужно согласие"],
  ])("ошибка входа по паролю %s понятным текстом", async (c, status, text) => {
    await openPassword({ passwordLogin: vi.fn().mockRejectedValue(new ApiRequestError(c, status)) });
    await fillLogin();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain(text));
  });

  it("rate_limited при входе по паролю: время из retry_after", async () => {
    await openPassword({ passwordLogin: vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429, { retry_after: 45 })) });
    await fillLogin();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("через 45 секунд"));
  });

  it("пустой пароль и плохая почта отсекаются до запроса", async () => {
    await openPassword();
    const user = userEvent.setup();
    await user.click(screen.getByRole("checkbox"));
    await user.type(screen.getByLabelText("Почта"), "не-почта");
    await user.click(screen.getByRole("button", { name: "Войти" }));
    expect(screen.getByRole("alert").textContent).toContain("адрес почты");
    await user.clear(screen.getByLabelText("Почта"));
    await user.type(screen.getByLabelText("Почта"), "ivan@example.ru");
    await user.click(screen.getByRole("button", { name: "Войти" }));
    expect(screen.getByRole("alert").textContent).toContain("Введите пароль");
    expect(api.passwordLogin).not.toHaveBeenCalled();
  });

  it("вкладка «Код из письма» работает как раньше и согласие общее", async () => {
    await openPassword();
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.click(screen.getByRole("tab", { name: "Код из письма" }));
    await userEvent.type(screen.getByLabelText("Почта"), "ivan@example.ru");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await screen.findByLabelText("Код из письма");
    expect(api.startEmailLogin).toHaveBeenCalledWith("ivan@example.ru");
    expect(screen.queryByLabelText("Пароль")).toBeNull();
    await userEvent.type(screen.getByLabelText("Код из письма"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Войти" }));
    await waitFor(() => expect(api.verifyEmailLogin).toHaveBeenCalledWith("123456"));
  });

  it("ссылка «Войти по коду из письма» переключает на код", async () => {
    await openPassword();
    await userEvent.click(screen.getByRole("button", { name: "Войти по коду из письма" }));
    expect(screen.getByRole("button", { name: "Получить код" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Код из письма" }).getAttribute("aria-selected")).toBe("true");
  });

  it("регистрация: почта и новый пароль, подсказка, код, вход; пароль уходит вместе с адресом", async () => {
    await openPassword();
    api.me.mockResolvedValue(emailMe);
    const user = userEvent.setup();
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("tab", { name: "Регистрация" }));
    const pw = screen.getByLabelText("Пароль") as HTMLInputElement;
    expect(pw.getAttribute("autocomplete")).toBe("new-password");
    expect(screen.getByText("От 8 символов")).toBeTruthy();
    expect(screen.getByText(/Пароль сохранится после ввода кода из письма/)).toBeTruthy();
    await user.type(screen.getByLabelText("Почта"), "ivan@example.ru");
    await user.type(pw, "long-password");
    await user.click(screen.getByRole("button", { name: "Получить код" }));
    await screen.findByLabelText("Код из письма");
    expect(api.startEmailLogin).toHaveBeenCalledWith("ivan@example.ru", "long-password");
    await user.type(screen.getByLabelText("Код из письма"), "123456");
    await user.click(screen.getByRole("button", { name: "Создать аккаунт и войти" }));
    expect(await screen.findByText("главная")).toBeTruthy();
  });

  it("регистрация: короткий пароль отсекается до запроса, пароль как адрес тоже", async () => {
    await openPassword();
    const user = userEvent.setup();
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("tab", { name: "Регистрация" }));
    await user.type(screen.getByLabelText("Почта"), "ivan@example.ru");
    await user.type(screen.getByLabelText("Пароль"), "short");
    await user.click(screen.getByRole("button", { name: "Получить код" }));
    expect(screen.getByRole("alert").textContent).toContain("от 8 до 128");
    await user.clear(screen.getByLabelText("Пароль"));
    await user.type(screen.getByLabelText("Пароль"), "ivan@example.ru");
    await user.click(screen.getByRole("button", { name: "Получить код" }));
    expect(screen.getByRole("alert").textContent).toContain("от 8 до 128");
    expect(api.startEmailLogin).not.toHaveBeenCalled();
  });

  it("weak_password от сервера: понятный текст, шага с кодом нет", async () => {
    await openPassword({ startEmailLogin: vi.fn().mockRejectedValue(new ApiRequestError("weak_password", 422)) });
    const user = userEvent.setup();
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("tab", { name: "Регистрация" }));
    await user.type(screen.getByLabelText("Почта"), "ivan@example.ru");
    await user.type(screen.getByLabelText("Пароль"), "12345678");
    await user.click(screen.getByRole("button", { name: "Получить код" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Пароль не подходит"));
    expect(screen.queryByLabelText("Код из письма")).toBeNull();
  });

  it("забыли пароль: новый пароль, пояснение, код, вход; назад ко входу", async () => {
    await openPassword();
    api.me.mockResolvedValue(emailMe);
    const user = userEvent.setup();
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Забыли пароль?" }));
    expect(screen.getByText("Восстановление пароля")).toBeTruthy();
    expect(screen.getByText(/Пароль сменится после ввода кода из письма/)).toBeTruthy();
    expect(screen.queryByRole("tab")).toBeNull();
    await user.type(screen.getByLabelText("Почта"), "ivan@example.ru");
    await user.type(screen.getByLabelText("Новый пароль"), "new-long-password");
    await user.click(screen.getByRole("button", { name: "Получить код" }));
    await screen.findByLabelText("Код из письма");
    expect(api.startEmailLogin).toHaveBeenCalledWith("ivan@example.ru", "new-long-password");
    await user.type(screen.getByLabelText("Код из письма"), "123456");
    await user.click(screen.getByRole("button", { name: "Сменить пароль и войти" }));
    expect(await screen.findByText("главная")).toBeTruthy();
  });

  it("«Назад ко входу» возвращает к форме пароля", async () => {
    await openPassword();
    await userEvent.click(screen.getByRole("button", { name: "Забыли пароль?" }));
    await userEvent.click(screen.getByRole("button", { name: "Назад ко входу" }));
    expect(screen.getByRole("tab", { name: "Пароль" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.getByLabelText("Пароль")).toBeTruthy();
  });

  it("при смене режима пароль не остается в соседней форме", async () => {
    await openPassword();
    await userEvent.type(screen.getByLabelText("Пароль"), "long-password");
    await userEvent.click(screen.getByRole("tab", { name: "Регистрация" }));
    expect((screen.getByLabelText("Пароль") as HTMLInputElement).value).toBe("");
  });
});
