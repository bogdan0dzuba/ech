import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me } from "../api/types";
import { SessionProvider } from "../auth/session";
import Login from "./Login";
import { CONTACT_URL } from "../config";

const emailMe: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: null, email: "ivan@example.ru", yandex_linked: false },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};
const assign = vi.fn();
let api: Record<string, ReturnType<typeof vi.fn>>;

function makeApi(over: Record<string, unknown> = {}) {
  return {
    me: vi.fn().mockResolvedValue(null),
    startLogin: vi.fn().mockResolvedValue("https://oauth.yandex.ru/authorize?x=1"),
    authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true }),
    startEmailLogin: vi.fn().mockResolvedValue({ resend_after: 60, expires_in: 900 }),
    verifyEmailLogin: vi.fn().mockResolvedValue({ created: false, password_offer: false }),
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
  await user.click(screen.getByRole("checkbox", { name: /Согласен/ }));
  await user.type(screen.getByLabelText("Почта"), "ivan@example.ru");
  await user.click(screen.getByRole("button", { name: "Получить код" }));
  await screen.findByLabelText("Код из письма");
}

describe("экран входа", () => {
  beforeEach(() => {
    assign.mockReset();
    Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
  });

  // Решение 1331: после верного кода или пароля форма без слов похожа на отказ, хотя вход уже выполнен.
  const answers = () => {
    const wait: { ok: (m: Me | null) => void; no: (e: unknown) => void }[] = [];
    const me = vi.fn().mockResolvedValueOnce(null).mockImplementation(() => new Promise<Me | null>((ok, no) => wait.push({ ok, no })));
    return { me, wait };
  };
  const slowCheck = async (user: ReturnType<typeof userEvent.setup>, wait: ReturnType<typeof answers>["wait"]) => {
    expect(await screen.findByText("Проверяем вход…")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Вход в кабинет" })).toBeNull();
    await act(async () => wait[0].no(new ApiRequestError("timeout", 0)));
    expect(screen.getByRole("alert").textContent).toContain("Не удалось проверить вход");
    expect(screen.queryByRole("heading", { name: "Вход в кабинет" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Повторить" }));
    expect(screen.getByText("Проверяем вход…")).toBeTruthy();
    await act(async () => wait[1].ok(emailMe));
    expect(await screen.findByText("главная")).toBeTruthy();
    expect(api.verifyEmailLogin).toHaveBeenCalledTimes(1);
  };

  it("вошли, а кабинета нет: после «Выйти» нет ложной плашки про cookie (Issue #1778)", async () => {
    const me = vi.fn().mockResolvedValueOnce(null).mockRejectedValue(new ApiRequestError("no_client", 403));
    const logout = vi.fn().mockResolvedValue(undefined);
    await setup("/login", { me, logout, browserAccounts: vi.fn().mockResolvedValue([]) });
    const user = userEvent.setup();
    await toCodeStep(user);
    await user.type(screen.getByLabelText("Код из письма"), "123456");
    await user.click(screen.getByRole("button", { name: "Войти" }));
    await user.click(await screen.findByRole("button", { name: "Выйти" }));
    expect(await screen.findByRole("heading", { name: "Вход в кабинет" })).toBeTruthy();
    expect(screen.queryByText(/браузер его не сохранил/)).toBeNull();
  });

  it("код принят, /api/me молчит: видно проверку входа, затем сбой с «Повторить», а не пустая форма", async () => {
    const { me, wait } = answers();
    await setup("/login", { me });
    const user = userEvent.setup();
    await toCodeStep(user);
    await user.type(screen.getByLabelText("Код из письма"), "123456");
    await user.click(screen.getByRole("button", { name: "Войти" }));
    await slowCheck(user, wait);
  });

  it("новый клиент без отметки об оферте: код остается, после отметки вход идет", async () => {
    const verifyEmailLogin = vi.fn().mockRejectedValueOnce(new ApiRequestError("offer_required", 400)).mockResolvedValue({ created: false, password_offer: false });
    await setup("/login", { verifyEmailLogin });
    const user = userEvent.setup();
    await toCodeStep(user);
    const offer = screen.getByRole("checkbox", { name: /принимаю условия оферты/ });
    expect(screen.getByRole("link", { name: "оферты" }).getAttribute("href")).toBe("https://echo-ai.tech/oferta/");
    await user.type(screen.getByLabelText("Код из письма"), "123456");
    await user.click(screen.getByRole("button", { name: "Войти" }));
    expect(await screen.findByText(/Вы входите впервые/)).toBeTruthy();
    expect(offer.getAttribute("aria-invalid")).toBe("true");
    expect((screen.getByLabelText("Код из письма") as HTMLInputElement).value).toBe("123456");
    await user.click(offer);
    expect(offer.getAttribute("aria-invalid")).toBe("false");
    await user.click(screen.getByRole("button", { name: "Войти" }));
    expect(verifyEmailLogin.mock.calls).toEqual([["123456", false], ["123456", true]]);
  });

  it("возврат с Яндекса без отметки: сказано, что делать, отметка уходит при новом входе", async () => {
    await setup("/login?auth_error=offer_required");
    expect(screen.getByText(/Вы входите впервые/)).toBeTruthy();
    const user = userEvent.setup();
    await user.click(screen.getByRole("checkbox", { name: /Согласен/ }));
    await user.click(screen.getByRole("checkbox", { name: /принимаю условия оферты/ }));
    await user.click(screen.getByRole("button", { name: /Войти через Яндекс ID/ }));
    expect(api.startLogin).toHaveBeenCalledWith(true);
  });

  it("то же после шага «Задать пароль» нового аккаунта", async () => {
    const { me, wait } = answers();
    await setup("/login", { me, verifyEmailLogin: vi.fn().mockResolvedValue({ created: true, password_offer: true }) });
    const user = userEvent.setup();
    await toCodeStep(user);
    await user.type(screen.getByLabelText("Код из письма"), "123456");
    await user.click(screen.getByRole("button", { name: "Войти" }));
    await user.click(await screen.findByRole("button", { name: /Пропустить|Не сейчас|Позже/ }));
    await slowCheck(user, wait);
  });

  it("код принят, а браузер вход не сохранил: форма объясняет это", async () => {
    await setup("/login", {});
    const user = userEvent.setup();
    await toCodeStep(user);
    expect(screen.queryByText(/браузер его не сохранил/)).toBeNull();
    await user.type(screen.getByLabelText("Код из письма"), "123456");
    await user.click(screen.getByRole("button", { name: "Войти" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Разрешите cookie");
  });

  it("первая проверка упала, входа еще не было: форма на месте", async () => {
    await setup("/login", { me: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    expect(screen.queryByText("Не удалось проверить вход")).toBeNull();
  });

  it("сплит: слева блок бренда с одной фразой без списка, справа форма", async () => {
    await setup();
    const brand = within(screen.getByRole("region", { name: /О кабинете/ }));
    expect(brand.getByText("Кабинет вашего сайта: статьи, бриф и подключения в одном месте")).toBeTruthy();
    expect(brand.queryAllByRole("listitem")).toEqual([]);
    // кнопка Яндекс ID с красным кружком «Я», кружок скрыт от чтения с экрана
    const ya = screen.getByRole("button", { name: "Войти через Яндекс ID" });
    expect(ya.querySelector(".ya")?.getAttribute("aria-hidden")).toBe("true");
  });

  it("без согласия на вход не переходит и говорит почему", async () => {
    await setup();
    await userEvent.click(screen.getByRole("button", { name: "Войти через Яндекс ID" }));
    expect(assign).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toContain("согласия");
  });

  it("с согласием просит адрес у сервера и переходит в Яндекс", async () => {
    await setup();
    await userEvent.click(screen.getByRole("checkbox", { name: /Согласен/ }));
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
    await setup("/login", { authMethods: vi.fn().mockResolvedValue({ yandex: true, email: false }) });
    await waitFor(() => expect(api.authMethods).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Получить код" })).toBeNull();
    expect(screen.queryByText("или по почте")).toBeNull();
    expect(screen.getByRole("button", { name: "Войти через Яндекс ID" })).toBeTruthy();
    expect(screen.getByText(/Через Яндекс мы просим логин, имя и доступ/).textContent).not.toContain("По почте");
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
    expect(screen.getByText("Входите тем же способом, что и в первый раз: иначе получится второй аккаунт.")).toBeTruthy();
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
    await userEvent.click(screen.getByRole("checkbox", { name: /Согласен/ }));
    await userEvent.type(screen.getByLabelText("Почта"), "не-почта");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    expect(api.startEmailLogin).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toContain("адрес почты");
  });

  it("шаги: адрес, потом код; «Изменить почту» возвращает к адресу, отсчет блокирует повтор", async () => {
    await setup();
    expect(screen.queryByText(/проверьте папку «Спам»/)).toBeNull();
    await toCodeStep();
    // письмо уходит не на любой адрес (закрытая регистрация), поэтому не «отправили», а «если можно войти»
    expect(screen.getByRole("status").textContent).toMatch(/^Если по адресу ivan@example\.ru можно войти, код придет/);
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
    // Issue 891: причина, по которой письма может не быть, и куда идти; ответ для всех адресов один и тот же
    const hint = screen.getByText(/проверьте папку «Спам»/);
    expect(hint.textContent).toContain("Если вход по этому адресу не открыт, письмо не придет");
    expect(hint.textContent).toContain("Раньше входили через Яндекс ID: войдите им");
    expect((screen.getByRole("link", { name: "напишите нам" }) as HTMLAnchorElement).href).toBe(CONTACT_URL);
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
      // кнопка снова выключается после ответа сервера (асинхронно): ждем, а не проверяем сразу (тест падал в CI через раз)
      await waitFor(() => expect((screen.getByRole("button", { name: /Отправить код еще раз/ }) as HTMLButtonElement).disabled).toBe(true));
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
    await userEvent.click(screen.getByRole("checkbox", { name: /Согласен/ }));
    await userEvent.type(screen.getByLabelText("Почта"), "ivan@example.ru");
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("через 45 секунд"));
    expect(screen.queryByLabelText("Код из письма")).toBeNull();
  });

  it.each([
    ["signup_closed", 403, "Адрес верный: напишите нам, приглашение могло истечь"],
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
    expect(api.verifyEmailLogin).toHaveBeenCalledWith("123456", false);
    expect(api.me.mock.calls.length).toBeGreaterThanOrEqual(2);
  });
});
