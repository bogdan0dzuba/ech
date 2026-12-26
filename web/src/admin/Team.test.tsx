import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type AdminInvite, type AdminSection, type AdminUser, type Api, type Me, type SignupSettings } from "../api/types";
import { takeReturn, clearReturn } from "../auth/returnTo";
import { SessionProvider, useSession } from "../auth/session";
import AdminApp from "./AdminApp";
import Team from "./Team";
import { openedText, serverAllowlistText, teamErrorText } from "./teamModel";

const FUTURE = () => new Date(Date.now() + 10 * 60_000).toISOString();

const catalog: AdminSection[] = [
  { key: "clients", label: "Клиенты", hint: "Сопровождение клиентов", default_for_admin: true, grantable: true },
  { key: "articles", label: "Статьи", hint: "Очередь и проверка статей", default_for_admin: true, grantable: true },
  { key: "ai_keys", label: "Ключи ИИ", hint: "Только просмотр и проверка", default_for_admin: false, grantable: true },
  { key: "service_packages", label: "Тарифы и автопубликация", hint: "Назначить клиенту тариф, продлить, приостановить, снять", default_for_admin: false, grantable: true },
  { key: "finance", label: "ДДС и финансы", hint: "Остатки и выписки", default_for_admin: false, grantable: true },
  { key: "team", label: "Команда", hint: "Только суперадмин", default_for_admin: false, grantable: false },
];
const boss: AdminUser = { id: "u1", login: "ivan.petrov", display_name: "Иван Петров", platform_role: "super_admin", last_login_at: "2026-12-09T08:30:00Z", is_me: true, disabled: false, totp: true, sections: ["clients", "articles", "ai_keys", "finance", "team"], projects: [] };
const anna: AdminUser = { id: "u2", login: "anna.sidorova", display_name: "Анна Сидорова", platform_role: "admin", last_login_at: "2026-12-07T14:10:00Z", is_me: false, disabled: false, totp: true, sections: ["clients", "articles"], projects: [] };
const maksim: AdminUser = { id: "u3", login: "maksim.kuznetsov", display_name: "Максим Кузнецов", platform_role: "admin", last_login_at: null, is_me: false, disabled: false, totp: true, sections: [], projects: [] };
const invite: AdminInvite = { id: "i1", login: "olga.novikova", created_at: "2026-12-08T09:00:00Z", expires_at: "2026-12-15T09:00:00Z" };
const signup: SignupSettings = {
  mode: "allowlist",
  mode_source: "interface",
  server_allowlist_count: 0,
  allowlist: [
    { id: "s1", login: "vent.client", created_at: "2026-12-05T10:00:00Z", used_at: "2026-12-06T11:20:00Z" },
    { id: "s2", login: "stroy.partner", created_at: "2026-12-08T10:00:00Z", used_at: null },
  ],
  fresh_until: FUTURE(),
};

type Mocked = Record<"setAdminDisabled" | "listAdmins" | "setAdminSections" | "grantAdmin" | "revokeAdmin" | "cancelAdminInvite" | "getSignup" | "setSignupMode" | "addSignupLogin" | "removeSignupLogin" | "startLogin" | "me", Mock>;
function makeApi(over: Record<string, unknown> = {}, fresh: string | null = FUTURE(), sg: Partial<SignupSettings> = {}): Api & Mocked {
  return {
    listAdmins: vi.fn().mockResolvedValue({ items: [boss, anna, maksim], invites: [invite], catalog, fresh_until: fresh }),
    setAdminSections: vi.fn(),
    grantAdmin: vi.fn(),
    revokeAdmin: vi.fn().mockResolvedValue(undefined),
    setAdminDisabled: vi.fn(),
    cancelAdminInvite: vi.fn().mockResolvedValue(undefined),
    getSignup: vi.fn().mockResolvedValue({ ...signup, ...sg, fresh_until: fresh }),
    setSignupMode: vi.fn(),
    addSignupLogin: vi.fn(),
    removeSignupLogin: vi.fn().mockResolvedValue(undefined),
    startLogin: vi.fn().mockResolvedValue("https://oauth.yandex.ru/authorize?x=1"),
    ...over,
  } as unknown as Api & Mocked;
}

async function show(api: Api) {
  render(
    <ApiProvider api={api}>
      <MemoryRouter>
        <Team />
      </MemoryRouter>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Команда" });
  await waitFor(() => expect(screen.queryByRole("status", { name: /Загружаем/ })).toBeNull());
}

const assign = vi.fn();
beforeEach(() => {
  assign.mockReset();
  Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
});
afterEach(() => {
  vi.restoreAllMocks();
});

describe("экран «Команда»: админы", () => {
  it("список: логин, имя, роль, последний вход или «не входил», пометка «это вы»", async () => {
    await show(makeApi());
    const list = within(screen.getByRole("list", { name: "Админы" }));
    const items = list.getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(within(items[0]).getByText("ivan.petrov")).toBeTruthy();
    expect(within(items[0]).getByText("Суперадмин")).toBeTruthy();
    expect(within(items[0]).getByText("это вы")).toBeTruthy();
    expect(within(items[1]).getByText("Админ")).toBeTruthy();
    expect(within(items[1]).getByText(/Последний вход: 07\.12\.2026/)).toBeTruthy();
    expect(within(items[2]).getByText("Последний вход: не входил")).toBeTruthy();
    // «Снять права» только у обычных админов: не у суперадмина и не у себя
    expect(screen.queryByRole("button", { name: "Снять права у «ivan.petrov»" })).toBeNull();
    expect(screen.getByRole("button", { name: "Снять права у «anna.sidorova»" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Снять права у «maksim.kuznetsov»" })).toBeTruthy();
  });

  it("логин существующего пользователя: «Права выданы, действуют сразу», админ появляется в списке", async () => {
    const api = makeApi();
    const item: AdminUser = { id: "u9", login: "existing.user", display_name: "Существующий", platform_role: "admin", last_login_at: null, is_me: false, disabled: false, totp: false, sections: [], projects: [] };
    api.grantAdmin.mockResolvedValue({ result: "granted", item });
    await show(api);
    await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail"), "  Existing.User@yandex.ru  ");
    await userEvent.click(screen.getByRole("button", { name: "Добавить админа" }));
    // интерфейс только обрезает пробелы, остальное нормализует сервер
    await waitFor(() => expect(api.grantAdmin).toHaveBeenCalledWith("Existing.User@yandex.ru"));
    await screen.findByText("Права выданы, действуют сразу.");
    expect(within(screen.getByRole("list", { name: "Админы" })).getByText("existing.user")).toBeTruthy();
    expect((screen.getByLabelText("Логин Яндекса или e-mail") as HTMLInputElement).value).toBe("");
  });

  it("reauth_required при добавлении админа: рядом с полем есть текст, вверху плашка, письма и записи нет (Issue 469)", async () => {
    const api = makeApi();
    api.grantAdmin.mockRejectedValue(new ApiRequestError("reauth_required", 403));
    await show(api);
    await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail"), "new.person@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Добавить админа" }));
    await screen.findByText(/Ничего не изменено: сервер просит подтвердить вход/);
    expect(screen.getByLabelText("Код из приложения")).toBeTruthy();
    expect(screen.queryByLabelText(/Отменить приглашение «new.person@example.com»/)).toBeNull();
    expect(document.body.textContent).not.toMatch(/reauth_required/);
  });

  it("логина нет в системе: «Приглашение на 7 дней», приглашение появляется в списке", async () => {
    const api = makeApi();
    const inv: AdminInvite = { id: "i9", login: "new.person", created_at: "2026-12-09T10:00:00Z", expires_at: "2026-12-16T10:00:00Z" };
    api.grantAdmin.mockResolvedValue({ result: "invited", invite: inv });
    await show(api);
    await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail"), "new.person");
    await userEvent.click(screen.getByRole("button", { name: "Добавить админа" }));
    await screen.findByText(/Приглашение на 7 дней: права появятся при первом входе/);
    expect(within(screen.getByRole("list", { name: "Приглашения админов" })).getByText("new.person")).toBeTruthy();
  });

  for (const [status, message] of [
    ["accepted", "Письмо принято Яндекс Postbox; доставка в ящик не подтверждена."],
    ["unknown", "Не удалось подтвердить прием письма."],
    ["rejected", "Postbox отклонил письмо."],
    ["disabled", "Письмо не отправлено: отправка приглашений выключена или не заданы ключи почты."],
    ["rate_limited", "Письмо не отправлено: достигнут лимит отправки."],
    ["no_email", "Письмо не отправлено: указан только логин Яндекса."],
  ] as const) {
    it(`приглашение: статус письма ${status}, ручная передача адреса`, async () => {
      const api = makeApi();
      const inv: AdminInvite = { id: "i9", login: "new@example.test", created_at: "2026-12-09T10:00:00Z", expires_at: "2026-12-16T10:00:00Z", mail_status: status };
      api.grantAdmin.mockResolvedValue({ result: "invited", invite: inv });
      await show(api);
      await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail"), inv.login);
      await userEvent.click(screen.getByRole("button", { name: "Добавить админа" }));
      const list = within(screen.getByRole("list", { name: "Приглашения админов" }));
      await waitFor(() => expect(list.getByText(inv.login)).toBeTruthy());
      expect(list.getByText((v) => v.startsWith(message))).toBeTruthy();
      expect(screen.getByRole("link", { name: "https://app.echo-ai.tech/" }).getAttribute("href")).toBe("https://app.echo-ai.tech/");
      expect(list.queryByText(/^Отправлено /)).toBeNull();
    });
  }

  it("неизвестный результат добавления: перечитывает список, без повтора отправки", async () => {
    const api = makeApi();
    const inv: AdminInvite = { id: "i9", login: "new@example.test", created_at: "2026-12-09T10:00:00Z", expires_at: "2026-12-16T10:00:00Z", mail_status: "unknown" };
    api.listAdmins.mockResolvedValueOnce({ items: [boss], invites: [], catalog, fresh_until: FUTURE() })
      .mockResolvedValue({ items: [boss], invites: [inv], catalog, fresh_until: FUTURE() });
    api.grantAdmin.mockRejectedValue(new ApiRequestError("network", 0));
    await show(api);
    await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail"), inv.login);
    await userEvent.click(screen.getByRole("button", { name: "Добавить админа" }));
    await screen.findByText(/Не удалось подтвердить результат. Проверьте список/);
    const list = within(screen.getByRole("list", { name: "Приглашения админов" }));
    await waitFor(() => expect(list.getByText(inv.login)).toBeTruthy());
    expect(api.grantAdmin).toHaveBeenCalledTimes(1);
    expect(api.listAdmins).toHaveBeenCalledTimes(2);
  });

  it("пустой логин не уходит на сервер, ошибка сервера показана по-русски", async () => {
    const api = makeApi();
    api.grantAdmin.mockRejectedValue(new ApiRequestError("invalid_login", 400));
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Добавить админа" }));
    expect(api.grantAdmin).not.toHaveBeenCalled();
    expect(screen.getByText("Введите логин Яндекса или e-mail.")).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail"), "???");
    await userEvent.click(screen.getByRole("button", { name: "Добавить админа" }));
    await screen.findByText("Похоже, это не логин Яндекса и не e-mail.");
    expect(document.body.textContent).not.toMatch(/invalid_login/);
  });

  for (const [code, text] of [
    ["already_admin", "Этот пользователь уже админ."],
    ["already_invited", "Приглашение на этот логин уже есть."],
    ["user_disabled", "Учетная запись отключена."],
    ["cannot_change_super_admin", "Права суперадмина так не меняются."],
  ] as const) {
    it(`ошибка ${code} при выдаче прав`, async () => {
      const api = makeApi();
      api.grantAdmin.mockRejectedValue(new ApiRequestError(code, 409));
      await show(api);
      await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail"), "someone");
      await userEvent.click(screen.getByRole("button", { name: "Добавить админа" }));
      await screen.findByText(text);
    });
  }

  it("снятие прав просит подтверждение в интерфейсе, без window.confirm; «Не снимать» ничего не делает", async () => {
    const confirm = vi.spyOn(window, "confirm");
    const alert = vi.spyOn(window, "alert");
    const api = makeApi();
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Снять права у «anna.sidorova»" }));
    expect(api.revokeAdmin).not.toHaveBeenCalled();
    expect(screen.getByText(/Снять права админа у «anna.sidorova»\?/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Не снимать" }));
    expect(screen.queryByText(/Снять права админа у/)).toBeNull();
    expect(api.revokeAdmin).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Снять права у «anna.sidorova»" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, снять права" }));
    await waitFor(() => expect(api.revokeAdmin).toHaveBeenCalledWith("u2", []));
    await waitFor(() => expect(screen.queryByText("anna.sidorova")).toBeNull());
    expect(confirm).not.toHaveBeenCalled();
    expect(alert).not.toHaveBeenCalled();
  });

  it("за человеком сайты клиентов: названы до снятия, кнопка говорит, что они останутся ему", async () => {
    const api = makeApi({ listAdmins: vi.fn().mockResolvedValue({ items: [boss, { ...anna, projects: [{ id: "c/7", name: "Кухни", url: "https://kuhni.example" }, { id: "c8", name: "Окна", url: "" }] }], invites: [], catalog, fresh_until: FUTURE() }) });
    api.revokeAdmin.mockRejectedValueOnce(new ApiRequestError("has_projects", 409));
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Снять права у «anna.sidorova»" }));
    expect(screen.getByText(/останется их владельцем/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "https://kuhni.example" }).getAttribute("href")).toBe("/admin/clients/c%2F7");
    expect(screen.getByRole("link", { name: "Окна (адреса сайта нет)" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Да, снять права" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Снять права, сайты оставить ему" }));
    expect(api.revokeAdmin).toHaveBeenCalledWith("u2", ["c/7", "c8"]);
    // за это время за человеком появился еще сайт: сервер отказал, список перечитан
    await screen.findByText(/Список сайтов этого человека изменился/);
    expect(api.listAdmins).toHaveBeenCalledTimes(2);
  });

  it("снятие прав не удалось (cannot_change_self): текст ошибки, админ остается в списке", async () => {
    const api = makeApi();
    api.revokeAdmin.mockRejectedValue(new ApiRequestError("cannot_change_self", 409));
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Снять права у «anna.sidorova»" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, снять права" }));
    await screen.findByText("Свои права менять нельзя.");
    expect(screen.getByText("anna.sidorova")).toBeTruthy();
  });

  it("приглашения: список и «Отменить»", async () => {
    const api = makeApi();
    await show(api);
    const list = within(screen.getByRole("list", { name: "Приглашения админов" }));
    expect(list.getByText("olga.novikova")).toBeTruthy();
    expect(list.getByText(/действует до 15\.12\.2026/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Отменить приглашение «olga.novikova»" }));
    await waitFor(() => expect(api.cancelAdminInvite).toHaveBeenCalledWith("i1"));
    await screen.findByText("Приглашений нет.");
  });

  it("устаревшая запись (not_found): текст и повторная загрузка списков", async () => {
    const api = makeApi();
    api.cancelAdminInvite.mockRejectedValue(new ApiRequestError("not_found", 404));
    await show(api);
    expect(api.listAdmins).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("button", { name: "Отменить приглашение «olga.novikova»" }));
    await screen.findByText("Такой записи уже нет. Обновите страницу.");
    await waitFor(() => expect(api.listAdmins).toHaveBeenCalledTimes(2));
  });
});

describe("экран «Команда»: доступы", () => {
  const bar = (login: string) => within(screen.getByRole("group", { name: `Доступы: ${login}` }));

  it("у админа полоса «Доступы» со всеми разделами каталога, кроме «только суперадмин»; открытые отмечены", async () => {
    await show(makeApi());
    const b = bar("anna.sidorova");
    expect(b.getAllByRole("checkbox")).toHaveLength(5);
    expect((b.getByRole("checkbox", { name: "Клиенты" }) as HTMLInputElement).checked).toBe(true);
    expect((b.getByRole("checkbox", { name: "Статьи" }) as HTMLInputElement).checked).toBe(true);
    expect((b.getByRole("checkbox", { name: "Ключи ИИ" }) as HTMLInputElement).checked).toBe(false);
    expect((b.getByRole("checkbox", { name: "ДДС и финансы" }) as HTMLInputElement).checked).toBe(false);
    expect(b.queryByRole("checkbox", { name: "Команда" })).toBeNull();
    expect(b.getByText("Только просмотр и проверка")).toBeTruthy();
    // у админа без разделов все выключено
    expect(within(screen.getByRole("group", { name: "Доступы: maksim.kuznetsov" })).getAllByRole("checkbox").every((c) => !(c as HTMLInputElement).checked)).toBe(true);
  });

  it("у суперадмина вместо полосы подпись «Все разделы», переключателей нет", async () => {
    await show(makeApi());
    const items = within(screen.getByRole("list", { name: "Админы" })).getAllByRole("listitem");
    expect(within(items[0]).getByText("Все разделы")).toBeTruthy();
    expect(within(items[0]).queryByRole("checkbox")).toBeNull();
  });

  it("«Команда» не переключатель, а пометка в легенде под списком", async () => {
    await show(makeApi());
    expect(screen.getByText("Только у суперадмина, не выдается: «Команда».")).toBeTruthy();
    expect(screen.queryByRole("checkbox", { name: "Команда" })).toBeNull();
  });

  it("выдает пакеты услуги без доступа к финансам", async () => {
    const api = makeApi();
    api.setAdminSections.mockResolvedValue({ ...anna, sections: ["clients", "articles", "service_packages"] });
    await show(api);
    await userEvent.click(bar("anna.sidorova").getByRole("checkbox", { name: "Тарифы и автопубликация" }));
    await waitFor(() => expect(api.setAdminSections).toHaveBeenCalledWith("u2", ["clients", "articles", "service_packages"]));
    expect(bar("anna.sidorova").queryByText(/без них назначить тариф негде/)).toBeNull();
  });

  it("тарифы без «Клиентов»: предупреждение у галочки, у остальных его нет", async () => {
    await show(makeApi({ listAdmins: vi.fn().mockResolvedValue({ items: [boss, { ...anna, sections: ["service_packages"] }, maksim], invites: [], catalog, fresh_until: FUTURE() }) }));
    expect(bar("anna.sidorova").getByText("Откройте и «Клиенты»: без них назначить тариф негде.")).toBeTruthy();
    expect(screen.getAllByText(/без них назначить тариф негде/)).toHaveLength(1);
  });

  it("включение раздела отправляет весь набор в порядке каталога и показывает ответ сервера", async () => {
    const api = makeApi();
    api.setAdminSections.mockResolvedValue({ ...anna, sections: ["clients", "articles", "finance"] });
    await show(api);
    await userEvent.click(bar("anna.sidorova").getByRole("checkbox", { name: "ДДС и финансы" }));
    await waitFor(() => expect(api.setAdminSections).toHaveBeenCalledWith("u2", ["clients", "articles", "finance"]));
    await waitFor(() => expect((bar("anna.sidorova").getByRole("checkbox", { name: "ДДС и финансы" }) as HTMLInputElement).checked).toBe(true));
    // у другого админа ничего не изменилось
    expect((within(screen.getByRole("group", { name: "Доступы: maksim.kuznetsov" })).getByRole("checkbox", { name: "ДДС и финансы" }) as HTMLInputElement).checked).toBe(false);
  });

  it("выключение раздела отправляет набор без него", async () => {
    const api = makeApi();
    api.setAdminSections.mockResolvedValue({ ...anna, sections: ["articles"] });
    await show(api);
    await userEvent.click(bar("anna.sidorova").getByRole("checkbox", { name: "Клиенты" }));
    await waitFor(() => expect(api.setAdminSections).toHaveBeenCalledWith("u2", ["articles"]));
    await waitFor(() => expect((bar("anna.sidorova").getByRole("checkbox", { name: "Клиенты" }) as HTMLInputElement).checked).toBe(false));
  });

  it("на время запроса полоса заблокирована", async () => {
    const api = makeApi();
    let done: (u: AdminUser) => void = () => {};
    api.setAdminSections.mockReturnValue(new Promise<AdminUser>((r) => (done = r)));
    await show(api);
    await userEvent.click(bar("anna.sidorova").getByRole("checkbox", { name: "Ключи ИИ" }));
    await waitFor(() => expect(bar("anna.sidorova").getByRole("checkbox", { name: "Статьи" }).matches(":disabled")).toBe(true));
    done({ ...anna, sections: ["clients", "articles", "ai_keys"] });
    await waitFor(() => expect(bar("anna.sidorova").getByRole("checkbox", { name: "Статьи" }).matches(":disabled")).toBe(false));
    expect((bar("anna.sidorova").getByRole("checkbox", { name: "Ключи ИИ" }) as HTMLInputElement).checked).toBe(true);
  });

  it("ошибка: набор остается прежним, текст ошибки по-русски без кода", async () => {
    const api = makeApi();
    api.setAdminSections.mockRejectedValue(new ApiRequestError("unknown_section", 400));
    await show(api);
    await userEvent.click(bar("anna.sidorova").getByRole("checkbox", { name: "ДДС и финансы" }));
    await screen.findByText("Такого раздела нет. Обновите страницу.");
    expect((bar("anna.sidorova").getByRole("checkbox", { name: "ДДС и финансы" }) as HTMLInputElement).checked).toBe(false);
    expect((bar("anna.sidorova").getByRole("checkbox", { name: "Клиенты" }) as HTMLInputElement).checked).toBe(true);
    expect(document.body.textContent).not.toMatch(/unknown_section/);
    // после ошибки полоса снова доступна
    expect(bar("anna.sidorova").getByRole("checkbox", { name: "Клиенты" }).matches(":disabled")).toBe(false);
  });

  it("устаревший админ (not_admin): текст и повторная загрузка списка", async () => {
    const api = makeApi();
    api.setAdminSections.mockRejectedValue(new ApiRequestError("not_admin", 409));
    await show(api);
    await userEvent.click(bar("anna.sidorova").getByRole("checkbox", { name: "Клиенты" }));
    await screen.findByText("Этот пользователь не админ. Обновите страницу.");
    await waitFor(() => expect(api.listAdmins).toHaveBeenCalledTimes(2));
  });

  it("reauth_required: плашка с полем кода, набор прежний, кода ошибки на экране нет", async () => {
    const api = makeApi();
    api.setAdminSections.mockRejectedValue(new ApiRequestError("reauth_required", 403));
    await show(api);
    expect(screen.queryByLabelText("Код из приложения")).toBeNull();
    await userEvent.click(bar("anna.sidorova").getByRole("checkbox", { name: "Ключи ИИ" }));
    await screen.findByText("Подтвердите вход кодом из приложения.");
    expect(screen.getByLabelText("Код из приложения")).toBeTruthy();
    expect((bar("anna.sidorova").getByRole("checkbox", { name: "Ключи ИИ" }) as HTMLInputElement).checked).toBe(false);
    expect(document.body.textContent).not.toMatch(/reauth_required/);
  });

  it("каталог пуст: полос нет, список админов работает", async () => {
    await show(makeApi({ listAdmins: vi.fn().mockResolvedValue({ items: [boss, anna], invites: [], catalog: [], fresh_until: FUTURE() }) }));
    expect(screen.queryByRole("group", { name: /Доступы/ })).toBeNull();
    expect(screen.getByText("anna.sidorova")).toBeTruthy();
  });

  it("section_closed в тексте ошибки команды", () => {
    expect(teamErrorText(new ApiRequestError("section_closed", 403))).toBe("Суперадмин не открыл вам этот раздел.");
  });
});

describe("экран «Команда»: регистрация", () => {
  it("три режима, текущий отмечен; без пометок про сервер", async () => {
    await show(makeApi());
    expect((screen.getByRole("radio", { name: "По списку" }) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByRole("radio", { name: "Закрыта" }) as HTMLInputElement).checked).toBe(false);
    expect((screen.getByRole("radio", { name: "Открыта всем" }) as HTMLInputElement).checked).toBe(false);
    expect(screen.queryByText(/задан на сервере/)).toBeNull();
    expect(screen.queryByText(/настройках сервера/)).toBeNull();
    // предупреждение у «Открыта всем» видно всегда
    expect(screen.getByText(/Открывайте, когда готовы тексты согласия и оферты/)).toBeTruthy();
  });

  it("выбор режима отправляет его и показывает ответ сервера", async () => {
    const api = makeApi();
    api.setSignupMode.mockResolvedValue({ ...signup, mode: "closed" });
    await show(api);
    await userEvent.click(screen.getByRole("radio", { name: "Закрыта" }));
    await waitFor(() => expect(api.setSignupMode).toHaveBeenCalledWith("closed"));
    await waitFor(() => expect((screen.getByRole("radio", { name: "Закрыта" }) as HTMLInputElement).checked).toBe(true));
  });

  it("режим задан на сервере: подпись и число логинов из настроек сервера", async () => {
    await show(makeApi({}, FUTURE(), { mode_source: "server", server_allowlist_count: 3 }));
    expect(screen.getByText("Сейчас режим задан на сервере, выбор здесь его заменит.")).toBeTruthy();
    expect(screen.getByText("Еще 3 логина разрешены в настройках сервера.")).toBeTruthy();
  });

  it("логины из настроек сервера не упоминаются, когда режим не «по списку»", async () => {
    await show(makeApi({}, FUTURE(), { mode: "closed", mode_source: "server", server_allowlist_count: 3 }));
    expect(screen.queryByText(/настройках сервера/)).toBeNull();
  });

  it("список разрешенных логинов: «зарегистрировался» только у использованных", async () => {
    await show(makeApi());
    const items = within(screen.getByRole("list", { name: "Разрешенные логины" })).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(within(items[0]).getByText("зарегистрировался")).toBeTruthy();
    expect(within(items[1]).queryByText("зарегистрировался")).toBeNull();
  });

  it("добавление и удаление логина", async () => {
    const api = makeApi();
    api.addSignupLogin.mockResolvedValue({ id: "s9", login: "new.client", created_at: "2026-12-09T10:00:00Z", used_at: null });
    await show(api);
    await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail для списка"), " new.client ");
    await userEvent.click(screen.getByRole("button", { name: "Добавить в список" }));
    await waitFor(() => expect(api.addSignupLogin).toHaveBeenCalledWith("new.client"));
    const list = within(screen.getByRole("list", { name: "Разрешенные логины" }));
    await list.findByText("new.client");
    await userEvent.click(screen.getByRole("button", { name: "Удалить «stroy.partner» из списка" }));
    await waitFor(() => expect(api.removeSignupLogin).toHaveBeenCalledWith("s2"));
    await waitFor(() => expect(screen.queryByText("stroy.partner")).toBeNull());
  });

  it("already_listed показан по-русски", async () => {
    const api = makeApi();
    api.addSignupLogin.mockRejectedValue(new ApiRequestError("already_listed", 409));
    await show(api);
    await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail для списка"), "vent.client");
    await userEvent.click(screen.getByRole("button", { name: "Добавить в список" }));
    await screen.findByText("Логин уже в списке.");
  });

  it("invalid_mode и conflict: понятные тексты", async () => {
    const api = makeApi();
    api.setSignupMode.mockRejectedValue(new ApiRequestError("conflict", 409));
    await show(api);
    await userEvent.click(screen.getByRole("radio", { name: "Открыта всем" }));
    await screen.findByText("Кто-то изменил данные одновременно, обновите.");
    expect(teamErrorText(new ApiRequestError("invalid_mode", 400))).toBe("Такого режима регистрации нет.");
  });
});

describe("приложение для кодов (Issue #64)", () => {
  it("сброс приложения админа: кнопка только у админа с приложением, после сброса отметка «не подключено»", async () => {
    const resetAdminTotp = vi.fn().mockResolvedValue({ ...anna, totp: false });
    const items = [boss, anna, { ...maksim, totp: false }];
    await show(makeApi({ resetAdminTotp, listAdmins: vi.fn().mockResolvedValue({ items, invites: [], catalog, fresh_until: FUTURE() }) }));
    expect(screen.queryByRole("button", { name: "Сбросить приложение для кодов у «ivan.petrov»" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Сбросить приложение для кодов у «maksim.kuznetsov»" })).toBeNull();
    expect(screen.getAllByText("Приложение для кодов не подключено")).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Сбросить приложение для кодов у «anna.sidorova»" }));
    expect(resetAdminTotp).not.toHaveBeenCalled();  // сначала подтверждение: админ выйдет везде
    await userEvent.click(screen.getByRole("button", { name: "Да, сбросить" }));
    await waitFor(() => expect(resetAdminTotp).toHaveBeenCalledWith("u2"));
    await waitFor(() => expect(screen.getAllByText("Приложение для кодов не подключено")).toHaveLength(2));
  });
});

describe("свежий вход", () => {
  it("fresh_until пуст: плашка с полем кода, код снимает плашку без нового входа", async () => {
    const totpVerify = vi.fn().mockResolvedValue({ method: "totp", fresh_until: FUTURE(), recovery_left: 10 });
    await show(makeApi({ totpVerify }, null));
    expect(screen.getByText("Подтвердите вход кодом из приложения.")).toBeTruthy();
    expect(screen.getByText(/требуют входа или кода не старше 10 минут/)).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Код из приложения"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
    await waitFor(() => expect(screen.queryByText("Подтвердите вход кодом из приложения.")).toBeNull());
    expect(assign).not.toHaveBeenCalled();
  });

  it("свежий вход есть: плашки нет", async () => {
    await show(makeApi());
    expect(screen.queryByLabelText("Код из приложения")).toBeNull();
  });

  it("reauth_required на действии показывает плашку, а не код", async () => {
    const api = makeApi();
    api.setSignupMode.mockRejectedValue(new ApiRequestError("reauth_required", 403));
    await show(api);
    expect(screen.queryByLabelText("Код из приложения")).toBeNull();
    await userEvent.click(screen.getByRole("radio", { name: "Закрыта" }));
    await screen.findByText("Подтвердите вход кодом из приложения.");
    expect(screen.getByLabelText("Код из приложения")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/reauth_required/);
  });
});

describe("403 и сбои загрузки", () => {
  it("super_admin_only от сервера: «Раздел только для суперадмина»", async () => {
    const api = makeApi({ listAdmins: vi.fn().mockRejectedValue(new ApiRequestError("super_admin_only", 403)) });
    render(
      <ApiProvider api={api}>
        <MemoryRouter><Team /></MemoryRouter>
      </ApiProvider>,
    );
    await screen.findByText("Раздел только для суперадмина");
  });

  it("сбой сети: ошибка с кнопкой «Повторить»", async () => {
    const api = makeApi({ listAdmins: vi.fn().mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue({ items: [boss], invites: [], catalog: [], fresh_until: FUTURE() }) });
    render(
      <ApiProvider api={api}>
        <MemoryRouter><Team /></MemoryRouter>
      </ApiProvider>,
    );
    await screen.findByText("Не удалось загрузить раздел");
    await userEvent.click(screen.getByRole("button", { name: "Повторить" }));
    await screen.findByText("ivan.petrov");
  });
});

describe("тексты", () => {
  it("число логинов сервера склоняется", () => {
    expect(serverAllowlistText(0)).toBeNull();
    expect(serverAllowlistText(1)).toBe("Еще 1 логин разрешен в настройках сервера.");
    expect(serverAllowlistText(2)).toBe("Еще 2 логина разрешены в настройках сервера.");
    expect(serverAllowlistText(5)).toBe("Еще 5 логинов разрешены в настройках сервера.");
    expect(serverAllowlistText(11)).toBe("Еще 11 логинов разрешены в настройках сервера.");
    expect(serverAllowlistText(21)).toBe("Еще 21 логин разрешен в настройках сервера.");
  });

  it("коды ошибок: ни один не показывается голым", () => {
    const codes = ["invalid_login", "already_admin", "already_invited", "already_listed", "user_disabled", "cannot_change_self", "cannot_change_super_admin", "ambiguous_login", "not_admin", "super_admin_only", "reauth_required", "not_found", "invalid_mode", "conflict", "network", "section_closed", "unknown_section"];
    for (const c of codes) expect(teamErrorText(new ApiRequestError(c, 400))).not.toContain(c);
    expect(teamErrorText(new ApiRequestError("strange", 418))).toBe("Не получилось (код: strange).");
    expect(teamErrorText(new Error("x"))).toBe("Не получилось. Повторите чуть позже.");
    expect(teamErrorText(new ApiRequestError("http_500", 500))).toMatch(/Сервер не смог/);
  });
});

describe("маршрут /admin/team", () => {
  const me = (role: Me["platform_role"]): Me => ({
    user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
    client: { id: "c", name: "К", slug: "k" },
    platform_role: role,
    membership_role: "owner",
    admin_sections: role === "super_admin" ? ["finance", "team"] : [],
    connections: [],
    site: null,
  });
  function Gate() {
    const { state } = useSession();
    return state.status === "ready" ? <AdminApp /> : null;
  }
  async function route(role: Me["platform_role"]) {
    const api = makeApi({ me: vi.fn().mockResolvedValue(me(role)) });
    render(
      <ApiProvider api={api}>
        <SessionProvider>
          <MemoryRouter initialEntries={["/team"]}>
            <Gate />
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    return api;
  }
  for (const [role, text] of [["admin", "Раздел только для суперадмина"]] as const) {
    it(`${role} получает «${text}» и список не грузится`, async () => {
      const api = await route(role);
      await screen.findByText(text);
      expect(api.listAdmins).not.toHaveBeenCalled();
      expect(api.getSignup).not.toHaveBeenCalled();
    });
  }
  it("суперадмин видит экран", async () => {
    const api = await route("super_admin");
    await screen.findByText("anna.sidorova");
    expect(api.listAdmins).toHaveBeenCalled();
  });
});


describe("отключение входа админа", () => {
  it("отключает и включает вход, метка видна, сервер получает нужное значение", async () => {
    const api = makeApi();
    api.setAdminDisabled.mockResolvedValueOnce({ ...anna, disabled: true }).mockResolvedValueOnce({ ...anna, disabled: false });
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Отключить вход у «anna.sidorova»" }));
    expect(api.setAdminDisabled).toHaveBeenLastCalledWith("u2", true);
    expect(await screen.findByText("Вход отключен")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Включить вход у «anna.sidorova»" }));
    expect(api.setAdminDisabled).toHaveBeenLastCalledWith("u2", false);
    await waitFor(() => expect(screen.queryByText("Вход отключен")).toBeNull());
  });

  it("у себя и у суперадмина кнопки нет", async () => {
    await show(makeApi());
    expect(screen.queryByRole("button", { name: /вход у «ivan.petrov»/ })).toBeNull();
  });
});


// Приемка PR 482 и решение 112: строгие действия 10 минут, текст у кнопки слышит программа чтения,
// к плашке прокручивает на каждый отказ, повторный вход возвращает на страницу с введенным логином.
describe("отказ по повторному входу (решение 112)", () => {
  const scroll = vi.fn();
  beforeEach(() => {
    scroll.mockReset();
    Element.prototype.scrollIntoView = scroll;
    clearReturn();
    sessionStorage.clear();
  });

  it("плашка стоит с загрузки (fresh_until пуст): отказ все равно прокручивает к плашке", async () => {
    const api = makeApi({}, null);
    api.grantAdmin.mockRejectedValue(new ApiRequestError("reauth_required", 403));
    await show(api);
    expect(scroll).not.toHaveBeenCalled(); // сама загрузка страницы не прокручивает
    await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail"), "new.person@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Добавить админа" }));
    await screen.findByText(/Ничего не изменено/);
    expect(scroll).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("button", { name: "Добавить админа" }));
    await waitFor(() => expect(scroll).toHaveBeenCalledTimes(2)); // и на каждый следующий отказ
  });

  it("текст у кнопок «Добавить админа», «Добавить в список» и у доступов объявляется программой чтения", async () => {
    const api = makeApi();
    const denied = new ApiRequestError("reauth_required", 403);
    api.grantAdmin.mockRejectedValue(denied);
    api.addSignupLogin.mockRejectedValue(denied);
    api.setAdminSections.mockRejectedValue(denied);
    await show(api);
    await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail"), "a@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Добавить админа" }));
    const field = screen.getByLabelText("Логин Яндекса или e-mail");
    const alert1 = await screen.findByRole("alert");
    expect(alert1.textContent).toMatch(/Ничего не изменено/);
    expect(field.getAttribute("aria-describedby")).toContain(alert1.id);
    await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail для списка"), "b@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Добавить в список" }));
    await waitFor(() => expect(api.addSignupLogin).toHaveBeenCalled());
    // сообщение одно: прежнее у «Добавить админа» снято
    await waitFor(() => expect(screen.getAllByRole("alert").filter((e) => /Ничего не изменено/.test(e.textContent ?? ""))).toHaveLength(1));
    const row = within(screen.getByRole("group", { name: "Доступы: anna.sidorova" }));
    await userEvent.click(row.getByRole("checkbox", { name: "Клиенты" }));
    await waitFor(() => expect(api.setAdminSections).toHaveBeenCalled());
    await waitFor(() => expect(row.getByRole("alert").textContent).toMatch(/Ничего не изменено/));
  });

  it("опасное действие: текст про 10 минут, обычное: просьба подтвердить вход", async () => {
    const api = makeApi();
    const denied = new ApiRequestError("reauth_required", 403);
    api.setSignupMode.mockRejectedValue(denied);
    api.setAdminSections.mockRejectedValue(denied);
    await show(api);
    await userEvent.click(screen.getByRole("radio", { name: "Открыта всем" }));
    await screen.findByText(/для этого действия вход или ввод кода должен быть не старше 10 минут/);
    await userEvent.click(screen.getByRole("radio", { name: "Закрыта" }));
    await screen.findByText(/сервер просит подтвердить вход/);
    const row = within(screen.getByRole("group", { name: "Доступы: anna.sidorova" }));
    await userEvent.click(row.getByRole("checkbox", { name: "ДДС и финансы" }));
    await waitFor(() => expect(row.getByRole("alert").textContent).toMatch(/не старше 10 минут/));
    await userEvent.click(row.getByRole("checkbox", { name: "Статьи" }));
    await waitFor(() => expect(row.getByRole("alert").textContent).toMatch(/сервер просит подтвердить вход/));
  });

  it("сброс приложения админа при отказе: текст про 10 минут", async () => {
    const api = makeApi({ resetAdminTotp: vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403)) });
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Сбросить приложение для кодов у «anna.sidorova»" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, сбросить" }));
    await screen.findByText(/для этого действия вход или ввод кода должен быть не старше 10 минут/);
  });

  it("админ без приложения: «Войти заново» запоминает страницу и введенный логин, после входа возврат", async () => {
    const me = { platform_role: "super_admin", admin_mfa: "off", client: { id: "c1" } };
    const api = makeApi({ me: vi.fn().mockResolvedValue(me) }, null);
    window.history.pushState({}, "", "/admin/team");
    Object.defineProperty(window, "location", { value: { ...window.location, assign, pathname: "/admin/team" }, writable: true });
    render(
      <ApiProvider api={api}>
        <SessionProvider>
          <MemoryRouter>
            <Team />
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    await screen.findByRole("heading", { name: "Команда" });
    await userEvent.type(await screen.findByLabelText("Логин Яндекса или e-mail"), "new.person@example.com");
    expect((await screen.findByText(/вы вернетесь на эту страницу/)).textContent).toMatch(/не старше 10 минут/);
    await userEvent.click(screen.getByRole("button", { name: "Войти заново" }));
    await waitFor(() => expect(assign).toHaveBeenCalled());
    expect(takeReturn()).toBe("/admin/team");
    cleanup(); // прежняя страница закрыта (браузер ушел на вход)
    // после возврата поле открывается с тем, что было введено, один раз
    const { unmount } = render(
      <ApiProvider api={makeApi()}>
        <MemoryRouter>
          <Team />
        </MemoryRouter>
      </ApiProvider>,
    );
    await waitFor(() => expect((screen.getByLabelText("Логин Яндекса или e-mail") as HTMLInputElement).value).toBe("new.person@example.com"));
    unmount();
    render(
      <ApiProvider api={makeApi()}>
        <MemoryRouter>
          <Team />
        </MemoryRouter>
      </ApiProvider>,
    );
    expect((await screen.findByLabelText("Логин Яндекса или e-mail") as HTMLInputElement).value).toBe(""); // второй раз не подставляется
  });

  it("включить вход админу с разделом сверх умолчаний: текст про 10 минут; без таких разделов просьба подтвердить вход", async () => {
    const denied = new ApiRequestError("reauth_required", 403);
    const off1 = { ...anna, disabled: true, sections: ["clients", "finance"] };
    const off2 = { ...maksim, disabled: true, sections: ["clients"] };
    const api = makeApi({ setAdminDisabled: vi.fn().mockRejectedValue(denied), listAdmins: vi.fn().mockResolvedValue({ items: [boss, off1, off2], invites: [], catalog, fresh_until: FUTURE() }) });
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: /Включить вход.*anna.sidorova/ }));
    await screen.findByText(/для этого действия вход или ввод кода должен быть не старше 10 минут/);
    await userEvent.click(screen.getByRole("button", { name: /Включить вход.*maksim.kuznetsov/ }));
    await screen.findByText(/сервер просит подтвердить вход/);
  });
});


it("обязательная оплата исключает самостоятельную регистрацию даже со старой настройкой open", async () => {
  await show(makeApi({}, FUTURE(), { paid_only: true, mode: "open" }));
  expect(screen.queryByRole("radio", { name: "Открыта всем" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Добавить в список" })).toBeNull();
  expect(screen.getByRole("radio", { name: "Только суперадмин" })).toBeTruthy();
});

it("доступы видны в свернутой строке: закрытое не названо открытым", () => {
  const all = [{ key: "clients", label: "Клиенты" }, { key: "finance", label: "ДДС и финансы" }];
  expect(openedText(all, [])).toBe("Разделы не открыты");
  expect(openedText(all, ["finance"])).toBe("Открыто: ДДС и финансы");
  expect(openedText(all, ["clients", "finance"])).toBe("Открыты все разделы, которые можно выдать");
});
