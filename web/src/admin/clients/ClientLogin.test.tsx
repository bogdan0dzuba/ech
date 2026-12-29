import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { normalizeClientInvite, normalizeClientLogin } from "../../api/client";
import { ApiProvider } from "../../api/context";
import { ApiRequestError, type Api, type ClientLogin as Login } from "../../api/types";
import ClientLogin, { loginCopyText } from "./ClientLogin";

const none: Login = { status: "none", can_invite: true };
const invited: Extract<Login, { status: "invited" | "expired" }> = { status: "invited", invite_id: "g1", login: "shop@mail.ru", expires_at: "2027-01-09T10:00:00Z", mail_status: "accepted", can_resend: true, resend_after: null };
const joined: Login = { status: "joined", user_id: "u7", login: "shop@mail.ru", disabled: false, last_activity_at: null };

function show(first: Login, over: Record<string, unknown> = {}, contact?: string) {
  const api = {
    openClientLogin: vi.fn().mockResolvedValue(invited), closeClientLogin: vi.fn().mockResolvedValue(none),
    resendClientInvite: vi.fn().mockResolvedValue(normalizeClientInvite({ id: "g1", email: "shop@mail.ru", status: "invited", expires_at: "2027-01-20T10:00:00Z", mail_status: "accepted", can_resend: false, resend_after: null })),
    cancelClientInvite: vi.fn().mockResolvedValue(undefined), changed: vi.fn(), ...over,
  };
  const card = (mail?: string) => <ApiProvider api={api as unknown as Api}><ClientLogin id="c1" site="shop.ru" first={first} contact={mail} onChanged={api.changed} /></ApiProvider>;
  const { rerender } = render(card(contact));
  return { ...api, newContact: (mail: string) => rerender(card(mail)) };
}
const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;
const invite = async (email: string) => { await userEvent.type(screen.getByLabelText("Почта клиента"), email); await userEvent.click(button("Пригласить в кабинет")); };

describe("Вход клиента в карточке (Issue #1671)", () => {
  it("приглашает по почте и показывает, что письмо ушло и кто пока согласует", async () => {
    const api = show(none);
    expect(button("Пригласить в кабинет").disabled).toBe(true);
    await invite(" shop@mail.ru ");
    expect(api.openClientLogin).toHaveBeenCalledWith("c1", "shop@mail.ru");
    expect(await screen.findByText("shop@mail.ru")).toBeTruthy();
    expect(screen.getByText(/приглашение до 09\.01\.2027/)).toBeTruthy();
    expect(screen.getByText(/Пока клиент не вошел, статьи согласует сотрудник/)).toBeTruthy();
    expect(screen.queryByLabelText("Почта клиента")).toBeNull();
  });

  it("контактная почта из карточки подставлена, набирать второй раз не нужно; сама не отправляется", async () => {
    const api = show(none, {}, "shop@mail.ru");
    expect((screen.getByLabelText("Почта клиента") as HTMLInputElement).value).toBe("shop@mail.ru");
    expect(api.openClientLogin).not.toHaveBeenCalled();
    await userEvent.click(button("Пригласить в кабинет"));
    expect(api.openClientLogin).toHaveBeenCalledWith("c1", "shop@mail.ru");
  });

  it("контакт исправили: приглашение идет на новый адрес; набранный руками адрес не затирается", async () => {
    const api = show(none, {}, "oshibka@mail.ru");
    api.newContact("verno@mail.ru");
    expect((screen.getByLabelText("Почта клиента") as HTMLInputElement).value).toBe("verno@mail.ru");
    await userEvent.clear(screen.getByLabelText("Почта клиента"));
    await userEvent.type(screen.getByLabelText("Почта клиента"), "svoy@mail.ru");
    api.newContact("drugoy@mail.ru");
    await userEvent.click(button("Пригласить в кабинет"));
    expect(api.openClientLogin).toHaveBeenCalledWith("c1", "svoy@mail.ru");
  });

  it("аккаунт с этим адресом уже есть: кабинет открыт сразу, без письма", async () => {
    const api = show(none, { openClientLogin: vi.fn().mockResolvedValue(joined) });
    await invite("shop@mail.ru");
    expect(await screen.findByText("Доступ открыт")).toBeTruthy();
    expect(screen.getByText("еще не заходил")).toBeTruthy();
    expect(api.changed).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["staff_account", /адрес сотрудника Echo AI/], ["invited_elsewhere", /уже приглашен в другой проект/], ["account_disabled", /отключен/],
    ["client_owns", /сам владеет/], ["already_joined", /уже вошел.*письмо не отправлено/], ["project_unavailable", /пригласить нельзя/],
  ])("отказ %s назван, введенный адрес остается", async (code, said) => {
    show(none, { openClientLogin: vi.fn().mockRejectedValue(new ApiRequestError(code, 409)) });
    await invite("shop@mail.ru");
    expect((await screen.findByRole("alert")).textContent).toMatch(said);
    expect((screen.getByLabelText("Почта клиента") as HTMLInputElement).value).toBe("shop@mail.ru");
  });

  it("старая вкладка: место ждет другого, письмо не ушло; карточку можно перечитать", async () => {
    const api = show(none, { openClientLogin: vi.fn().mockRejectedValueOnce(new ApiRequestError("seat_invited", 409)).mockRejectedValue(new ApiRequestError("staff_account", 409)) });
    await invite("other@mail.ru");
    const said = (await screen.findByRole("alert")).textContent;
    expect(said).toMatch(/уже приглашен другой адрес.*письмо не отправлено/);
    expect(said).not.toMatch(/Этому адресу/);
    expect(api.changed).not.toHaveBeenCalled();
    await userEvent.click(button("Обновить карточку"));
    expect(api.changed).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("alert")).toBeNull(); // то приглашение могли уже отменить: карточка прежняя, а отказ нет
    await userEvent.click(button("Пригласить в кабинет")); // обычный отказ: обновлять нечего
    expect(await screen.findByText(/адрес сотрудника/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Обновить карточку" })).toBeNull();
  });

  it("регистрация закрыта: сказано до ввода почты, готовому аккаунту вход открыть можно", async () => {
    const api = show({ ...none, signup_closed: true }, { openClientLogin: vi.fn().mockResolvedValue(joined) });
    expect(screen.getByText(/новый адрес пригласит только суперадмин/)).toBeTruthy();
    await invite("shop@mail.ru");
    expect(api.openClientLogin).toHaveBeenCalled();
    expect(await screen.findByText("Доступ открыт")).toBeTruthy();
  });

  it("отказ по уже открытому приглашению: пригласить другого не предлагаем, карточка не названа устаревшей", async () => {
    show(invited, { resendClientInvite: vi.fn().mockRejectedValue(new ApiRequestError("already_joined", 409)) });
    await userEvent.click(button("Отправить заново"));
    expect((await screen.findByRole("alert")).textContent).not.toMatch(/приглашение не создано/);
    expect(screen.queryByRole("button", { name: "Обновить карточку" })).toBeNull();
  });

  it("регистрация открыта: о закрытой в ожидании ни слова", () => {
    show(invited);
    expect(screen.queryByText(/Регистрация закрыта/)).toBeNull();
    show({ ...invited, resend_after: new Date(Date.now() + 5 * 60_000).toISOString() });
    expect(screen.getByText(/Повторно через/)).toBeTruthy();
  });

  it("регистрацию закрыли после приглашения: письмо не повторить, отменить можно", () => {
    show({ ...invited, signup_closed: true });
    expect(button("Отправить заново").disabled).toBe(true);
    expect(screen.getByText(/по этому приглашению клиент пока не войдет/)).toBeTruthy();
    cleanup();
    show({ ...invited, signup_closed: true, resend_after: new Date(Date.now() + 5 * 60_000).toISOString() });
    expect(screen.queryByText(/Повторно через/)).toBeNull(); // ждать нечего: письмо не уйдет и потом
    expect(button("Отменить приглашение").disabled).toBe(false);
  });

  it("повторное письмо и отмена идут по номеру приглашения", async () => {
    const api = show(invited);
    await userEvent.click(button("Отправить заново"));
    expect(api.resendClientInvite).toHaveBeenCalledWith("g1");
    expect(await screen.findByText(/приглашение до 20\.01\.2027/)).toBeTruthy();
    expect(button("Отправить заново").disabled).toBe(true); // письма кончились
    expect(screen.getByText(/передайте текст сами/)).toBeTruthy();
    await userEvent.click(button("Отменить приглашение"));
    expect(api.cancelClientInvite).toHaveBeenCalledWith("g1");
    expect(await screen.findByLabelText("Почта клиента")).toBeTruthy();
  });

  it("рано повторять письмо: кнопка ждет; истекшее приглашение не копируют", () => {
    show({ ...invited, status: "expired", resend_after: new Date(Date.now() + 5 * 60_000).toISOString() });
    expect(button("Отправить заново").disabled).toBe(true);
    expect(screen.getByText(/приглашение истекло/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Скопировать текст" })).toBeNull();
  });

  it.each([["disabled", false], ["rejected", false], ["unknown", true], ["accepted", false]] as const)("истекло, письмо %s: текст передать не советуем, совет один раз", (mail_status, can_resend) => {
    show({ ...invited, status: "expired", mail_status, can_resend });
    expect(screen.getAllByText(/Отмените его и пригласите клиента заново/)).toHaveLength(1);
    expect(document.body.textContent).not.toMatch(/передайте|скопируйте/i);
  });

  it("текст для клиента называет сайт, адрес и срок", () => {
    const text = loginCopyText("shop.ru", invited, "https://app.example/login");
    for (const part of ["shop.ru", "https://app.example/login", "shop@mail.ru", "09.01.2027"]) expect(text).toContain(part);
  });

  it("закрыть вход: после вопроса и именно тому, кого видит сотрудник; сбой не меняет экран", async () => {
    const api = show(joined, { closeClientLogin: vi.fn().mockRejectedValueOnce(new ApiRequestError("not_found", 404)).mockResolvedValue(none) });
    await userEvent.click(button("Закрыть вход"));
    expect(api.closeClientLogin).not.toHaveBeenCalled();
    expect(screen.getByText(/Разрешения менять сайт, которые дал клиент, перестанут действовать/)).toBeTruthy();
    await userEvent.click(button("Нет"));
    await userEvent.click(button("Закрыть вход"));
    await userEvent.click(button("Да, закрыть вход"));
    expect(api.closeClientLogin).toHaveBeenCalledWith("c1", "u7");
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText("Доступ открыт")).toBeTruthy();
    expect(api.changed).not.toHaveBeenCalled();
    await userEvent.click(button("Да, закрыть вход"));
    expect(await screen.findByLabelText("Почта клиента")).toBeTruthy();
    expect(api.changed).toHaveBeenCalledTimes(1); // кого ждет сайт, решает карточка: ее перечитывают
  });

  it("отключенный аккаунт: согласует снова сотрудник; пригласить нельзя: форма не показана", () => {
    show({ ...joined, disabled: true } as Login);
    expect(screen.getByText("Аккаунт отключен")).toBeTruthy();
    expect(screen.getByText(/статьи согласует сотрудник/)).toBeTruthy();
    show({ status: "none", can_invite: false });
    expect(screen.queryByLabelText("Почта клиента")).toBeNull();
  });

  it("клиент сам владелец: блока нет", () => {
    show({ status: "own" });
    expect(document.querySelector("[data-login]")).toBeNull();
  });
});

describe("ответ сервера о входе клиента", () => {
  it("незнакомое и неполное это «нет данных», а не «пригласить»", () => {
    for (const raw of [undefined, null, "own", [], {}, { status: "new" }, { status: "joined" }, { status: "invited" }]) expect(normalizeClientLogin(raw)).toBeNull();
    expect(normalizeClientLogin({ status: "none" })).toEqual({ status: "none", can_invite: false, signup_closed: false });
    expect(normalizeClientLogin({ ...invited, mail_status: "odd" })).toEqual({ ...invited, mail_status: null, signup_closed: false });
    expect(normalizeClientLogin({ ...none, signup_closed: true })).toEqual({ ...none, signup_closed: true });
    expect(normalizeClientLogin({ ...invited, signup_closed: true })).toEqual({ ...invited, signup_closed: true });
    expect(normalizeClientLogin(joined)).toEqual(joined);
  });
});
