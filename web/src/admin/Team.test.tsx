import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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

/** all: раскрыто все, что спрятано за кнопками, как если бы человек нажал каждую. */
async function show(api: Api, { all = true, path = "/" } = {}) {
  render(
    <ApiProvider api={api}>
      <MemoryRouter initialEntries={[path]}>
        <Team />
      </MemoryRouter>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Команда" });
  await waitFor(() => expect(screen.queryByRole("status", { name: /Загружаем/ })).toBeNull());
  if (all) for (const b of screen.queryAllByRole("button", { name: /^(Права: |Еще: |＋ Добавить|Настроить)/ })) if (b.getAttribute("aria-expanded") === "false") fireEvent.click(b);
}
const save = (login: string) => userEvent.click(screen.getByRole("button", { name: `Сохранить права: ${login}` }));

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
    const list = within(screen.getByRole("list", { name: "Сотрудники" }));
    const items = list.getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(within(items[0]).getByText("ivan.petrov")).toBeTruthy();
    expect(within(items[0]).getByText("Суперадмин")).toBeTruthy();
    expect(within(items[0]).getByText("это вы")).toBeTruthy();
    expect(within(items[1]).getByText("Только клиенты", { selector: "span" })).toBeTruthy();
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
    expect(within(screen.getByRole("list", { name: "Сотрудники" })).getByText("existing.user")).toBeTruthy();
    // форма убрана, у нового человека сразу открыты права, клавиатура на них
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "Права: existing.user" })));
    expect(screen.queryByLabelText("Логин Яндекса или e-mail")).toBeNull();
    expect(screen.getByRole("group", { name: "Доступы: existing.user" })).toBeTruthy();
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
    const list = within(await screen.findByRole("list", { name: "Приглашения админов" }));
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
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Приглашения админов" })).toBeNull());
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

  const box = (login: string, name: string) => bar(login).getByRole("checkbox", { name }) as HTMLInputElement;
  const money = (login: string) => bar(login).getByRole("combobox", { name: "Финансы компании" }) as HTMLSelectElement;
  const level = (login: string) => bar(login).getByRole("combobox", { name: "Уровень прав" }) as HTMLSelectElement;

  it("разделы каталога галочками, деньги списком; «Команды» и разделов без экрана нет", async () => {
    await show(makeApi());
    expect(bar("anna.sidorova").getAllByRole("checkbox")).toHaveLength(3);
    expect(box("anna.sidorova", "Клиенты").checked).toBe(true);
    expect(box("anna.sidorova", "Ключи ИИ").checked).toBe(false);
    expect(bar("anna.sidorova").queryByRole("checkbox", { name: /Команда|Статьи/ })).toBeNull();
    expect([...money("anna.sidorova").options].map((o) => o.text)).toEqual(["Нет доступа", "ДДС и финансы"]);
    expect(money("anna.sidorova").value).toBe("");
    expect(bar("anna.sidorova").getByText("Только просмотр и проверка")).toBeTruthy();
    expect(bar("maksim.kuznetsov").getAllByRole("checkbox").every((c) => !(c as HTMLInputElement).checked)).toBe(true);
  });

  it("у суперадмина «Все разделы», ни «Прав», ни «Еще»", async () => {
    await show(makeApi());
    const first = within(within(screen.getByRole("list", { name: "Сотрудники" })).getAllByRole("listitem")[0]);
    expect(first.getByText("Все разделы")).toBeTruthy();
    expect(first.queryByRole("button")).toBeNull();
  });

  it("набор уходит по кнопке один раз, в порядке каталога, с прежним невидимым разделом; окно закрыто, строка обновлена", async () => {
    const api = makeApi();
    api.setAdminSections.mockResolvedValue({ ...anna, sections: ["clients", "articles", "ai_keys", "finance"] });
    await show(api);
    const button = screen.getByRole("button", { name: "Сохранить права: anna.sidorova" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true); // нечего сохранять
    await userEvent.selectOptions(money("anna.sidorova"), "ДДС и финансы");
    await userEvent.click(box("anna.sidorova", "Ключи ИИ"));
    expect(api.setAdminSections).not.toHaveBeenCalled();
    await userEvent.click(button);
    expect(api.setAdminSections).toHaveBeenCalledTimes(1);
    expect(api.setAdminSections).toHaveBeenCalledWith("u2", ["clients", "articles", "ai_keys", "finance"]);
    await waitFor(() => expect(screen.queryByRole("group", { name: "Доступы: anna.sidorova" })).toBeNull());
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Права: anna.sidorova" }));
    expect(screen.getByText("Открыто: Клиенты, Ключи ИИ, ДДС и финансы")).toBeTruthy();
    expect(box("maksim.kuznetsov", "Ключи ИИ").checked).toBe(false);
  });

  it("снятая галочка уходит набором без раздела, «Отмена» ничего не сохраняет", async () => {
    const api = makeApi();
    api.setAdminSections.mockResolvedValue({ ...anna, sections: ["articles"] });
    await show(api);
    await userEvent.click(box("anna.sidorova", "Клиенты"));
    await userEvent.click(screen.getByRole("button", { name: "Закрыть права: anna.sidorova" }));
    expect(api.setAdminSections).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Права: anna.sidorova" }));
    expect(box("anna.sidorova", "Клиенты").checked).toBe(true);
    await userEvent.click(box("anna.sidorova", "Клиенты"));
    await save("anna.sidorova");
    expect(api.setAdminSections).toHaveBeenCalledWith("u2", ["articles"]);
  });

  const full: AdminSection[] = [...catalog.slice(0, 4), ...["tariffs", "finance", "finance_view", "receipts", "audit", "leads"].map((key) => ({ key, label: `Раздел ${key}`, hint: `Пояснение ${key}`, default_for_admin: false, grantable: true })), catalog[5]];
  const team = (sections: string[]) => makeApi({ listAdmins: vi.fn().mockResolvedValue({ items: [boss, { ...anna, sections }], invites: [], catalog: full, fresh_until: FUTURE() }), setAdminSections: vi.fn(async (_id: string, next: string[]) => ({ ...anna, sections: next })) });

  it.each([
    ["Менеджер", ["clients", "articles", "service_packages", "tariffs", "receipts", "leads"], ""],
    ["Совладелец", ["clients", "articles", "finance_view", "leads"], "finance_view"],
    ["Технический специалист", ["clients", "articles", "ai_keys", "audit"], ""],
  ])("уровень «%s» отмечает свой набор, после сохранения назван в строке", async (name, sections, cash) => {
    const api = team(["clients", "articles"]);
    await show(api);
    expect(level("anna.sidorova").selectedOptions[0].text).toBe("Только клиенты");
    await userEvent.selectOptions(level("anna.sidorova"), name);
    expect(money("anna.sidorova").value).toBe(cash);
    await save("anna.sidorova");
    expect(api.setAdminSections).toHaveBeenCalledWith("u2", sections);
    const row = within(within(screen.getByRole("list", { name: "Сотрудники" })).getAllByRole("listitem")[1]);
    expect(await row.findByText((_, el) => el?.textContent === `${name} · anna.sidorova` && el.children.length === 2)).toBeTruthy();
  });

  it("набор не из готовых назван «Свои права»; деньги: просмотр и весь раздел не вместе, пояснение у выбранного", async () => {
    const api = team(["clients", "finance_view"]);
    await show(api);
    expect(level("anna.sidorova").selectedOptions[0].text).toBe("Свои права");
    expect(bar("anna.sidorova").getByText("Пояснение finance_view")).toBeTruthy();
    await userEvent.selectOptions(money("anna.sidorova"), "Раздел finance");
    await save("anna.sidorova");
    expect(api.setAdminSections).toHaveBeenCalledWith("u2", ["clients", "finance"]);
  });

  it("открыты и просмотр, и весь раздел: показан весь; в строке то, что ответил сервер", async () => {
    const api = team(["clients", "finance", "finance_view"]);
    api.setAdminSections.mockResolvedValue({ ...anna, sections: ["clients"] });
    await show(api);
    expect(money("anna.sidorova").value).toBe("finance");
    await userEvent.selectOptions(money("anna.sidorova"), "Нет доступа");
    await userEvent.click(box("anna.sidorova", "Раздел audit"));
    await save("anna.sidorova");
    expect(api.setAdminSections).toHaveBeenCalledWith("u2", ["clients", "audit"]);
    expect(await screen.findByText("Открыто: Клиенты")).toBeTruthy();
  });

  it("уровня, который сервер не умеет выдать, в списке нет", async () => {
    await show(makeApi());
    expect([...level("anna.sidorova").options].map((o) => o.text)).toEqual(["Только клиенты"]);
  });

  it("тарифы без «Клиентов»: предупреждение у галочки, у остальных его нет", async () => {
    await show(makeApi({ listAdmins: vi.fn().mockResolvedValue({ items: [boss, { ...anna, sections: ["service_packages"] }, maksim], invites: [], catalog, fresh_until: FUTURE() }) }));
    expect(bar("anna.sidorova").getByText("Откройте и «Клиенты»: без них назначить тариф негде.")).toBeTruthy();
    expect(screen.getAllByText(/без них назначить тариф негде/)).toHaveLength(1);
    await userEvent.click(box("anna.sidorova", "Клиенты"));
    expect(screen.queryByText(/без них назначить тариф негде/)).toBeNull();
  });

  it("права изменили в другой вкладке: нетронутое обновилось, начатое не сохранить и не вернуть снятое", async () => {
    const list = (sections: string[]) => ({ items: [boss, { ...anna, sections }], invites: [invite, { ...invite, id: "i2", login: "petr" }], catalog, fresh_until: FUTURE() });
    const api = makeApi({
      listAdmins: vi.fn().mockResolvedValueOnce(list(["clients", "ai_keys"])).mockResolvedValueOnce(list(["clients"])).mockResolvedValue(list([])),
      cancelAdminInvite: vi.fn().mockRejectedValue(new ApiRequestError("not_found", 404)),
    });
    await show(api);
    const button = () => screen.getByRole("button", { name: "Сохранить права: anna.sidorova" }) as HTMLButtonElement;
    const reread = () => userEvent.click(screen.getByRole("button", { name: "Отменить приглашение «petr»" }));
    await reread();
    await waitFor(() => expect(box("anna.sidorova", "Ключи ИИ").checked).toBe(false));
    expect(button().disabled).toBe(true);
    await userEvent.selectOptions(money("anna.sidorova"), "ДДС и финансы");
    expect(button().disabled).toBe(false);
    await reread();
    expect(await bar("anna.sidorova").findByText(/уже изменили/)).toBeTruthy();
    await userEvent.click(box("anna.sidorova", "Клиенты")); // еще одна отметка не делает старый набор свежим
    expect(button().disabled).toBe(true);
    expect(api.setAdminSections).not.toHaveBeenCalled();
  });

  it("раздел без экрана виден, пока выдан; «Отмена» убирает прежнюю ошибку", async () => {
    const extra: AdminSection = { key: "api", label: "API и интеграции", hint: "Подключения", default_for_admin: false, grantable: true };
    const api = makeApi({ listAdmins: vi.fn().mockResolvedValue({ items: [boss, { ...anna, sections: ["clients", "api"] }, maksim], invites: [], catalog: [...catalog, extra], fresh_until: FUTURE() }) });
    api.setAdminSections.mockRejectedValue(new ApiRequestError("unknown_section", 400));
    await show(api);
    expect(screen.getByText("Открыто: Клиенты, API и интеграции")).toBeTruthy();
    expect(bar("maksim.kuznetsov").queryByRole("checkbox", { name: "API и интеграции" })).toBeNull();
    expect(level("anna.sidorova").selectedOptions[0].text).toBe("Свои права");
    await userEvent.selectOptions(level("anna.sidorova"), "Только клиенты");
    await save("anna.sidorova");
    expect(api.setAdminSections).toHaveBeenCalledWith("u2", ["clients"]);
    await bar("anna.sidorova").findByText("Такого раздела нет. Обновите страницу.");
    await userEvent.click(screen.getByRole("button", { name: "Закрыть права: anna.sidorova" }));
    await userEvent.click(screen.getByRole("button", { name: "Права: anna.sidorova" }));
    expect(bar("anna.sidorova").queryByRole("alert")).toBeNull();
  });

  it("на время запроса права всех заблокированы", async () => {
    const api = makeApi();
    let done: (u: AdminUser) => void = () => {};
    api.setAdminSections.mockReturnValue(new Promise<AdminUser>((r) => (done = r)));
    await show(api);
    await userEvent.click(box("anna.sidorova", "Ключи ИИ"));
    await save("anna.sidorova");
    expect(box("maksim.kuznetsov", "Клиенты").matches(":disabled")).toBe(true);
    expect((screen.getByRole("button", { name: "Права: anna.sidorova" }) as HTMLButtonElement).disabled).toBe(true);
    done({ ...anna, sections: ["clients", "articles", "ai_keys"] });
    await waitFor(() => expect(box("maksim.kuznetsov", "Клиенты").matches(":disabled")).toBe(false));
  });

  it("ошибка: текст по-русски без кода, отмеченное осталось и строка прежняя", async () => {
    const api = makeApi();
    api.setAdminSections.mockRejectedValue(new ApiRequestError("unknown_section", 400));
    await show(api);
    await userEvent.click(box("anna.sidorova", "Ключи ИИ"));
    await save("anna.sidorova");
    await screen.findByText("Такого раздела нет. Обновите страницу.");
    expect(box("anna.sidorova", "Ключи ИИ").checked).toBe(true);
    expect(screen.getByText("Открыто: Клиенты")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/unknown_section/);
    expect((screen.getByRole("button", { name: "Сохранить права: anna.sidorova" }) as HTMLButtonElement).matches(":disabled")).toBe(false);
  });

  it("устаревший админ (not_admin): текст и повторная загрузка списка", async () => {
    const api = makeApi();
    api.setAdminSections.mockRejectedValue(new ApiRequestError("not_admin", 409));
    await show(api);
    await userEvent.click(box("anna.sidorova", "Клиенты"));
    await save("anna.sidorova");
    await screen.findByText("Этот пользователь не админ. Обновите страницу.");
    await waitFor(() => expect(api.listAdmins).toHaveBeenCalledTimes(2));
  });

  it("reauth_required: плашка с полем кода, отмеченное не потеряно, кода ошибки на экране нет", async () => {
    const api = makeApi();
    api.setAdminSections.mockRejectedValue(new ApiRequestError("reauth_required", 403));
    await show(api);
    await userEvent.click(box("anna.sidorova", "Ключи ИИ"));
    await save("anna.sidorova");
    await screen.findByText("Подтвердите вход кодом из приложения.");
    expect(box("anna.sidorova", "Ключи ИИ").checked).toBe(true);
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

describe("свернутый экран", () => {
  it("формы и настройки спрятаны за кнопками, в строках видно, кто и что открыто", async () => {
    await show(makeApi(), { all: false });
    expect(screen.queryByLabelText(/Логин Яндекса/)).toBeNull();
    expect(screen.queryByRole("group", { name: /Доступы/ })).toBeNull();
    expect(screen.queryByRole("radio")).toBeNull();
    expect(screen.getByText("По списку. Разрешенных логинов: 2")).toBeTruthy();
    expect(screen.getByText("Открыто: Клиенты")).toBeTruthy();
    expect(screen.getAllByText("Вход открыт")).toHaveLength(3);
  });

  it("ссылка «Регистрация» из «Настроек» открывает блок сразу", async () => {
    await show(makeApi(), { all: false, path: "/admin/team#registration" });
    expect(screen.getByRole("radio", { name: "По списку" })).toBeTruthy();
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
    await save("anna.sidorova");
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
    await userEvent.selectOptions(row.getByRole("combobox", { name: "Финансы компании" }), "ДДС и финансы");
    await save("anna.sidorova");
    await waitFor(() => expect(row.getByRole("alert").textContent).toMatch(/не старше 10 минут/));
    await userEvent.selectOptions(row.getByRole("combobox", { name: "Финансы компании" }), "Нет доступа");
    await userEvent.click(row.getByRole("checkbox", { name: "Клиенты" }));
    await save("anna.sidorova");
    await waitFor(() => expect(row.getByRole("alert").textContent).toMatch(/сервер просит подтвердить вход/));
  });

  it("деньги уже открыты, меняют другое: про 10 минут не пугаем", async () => {
    const api = makeApi({ listAdmins: vi.fn().mockResolvedValue({ items: [boss, { ...anna, sections: ["finance"] }], invites: [], catalog, fresh_until: FUTURE() }) });
    api.setAdminSections.mockRejectedValue(new ApiRequestError("reauth_required", 403));
    await show(api);
    const row = within(screen.getByRole("group", { name: "Доступы: anna.sidorova" }));
    await userEvent.click(row.getByRole("checkbox", { name: "Клиенты" }));
    await save("anna.sidorova");
    expect((await row.findByRole("alert")).textContent).toMatch(/сервер просит подтвердить вход/);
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
    await userEvent.click(await screen.findByRole("button", { name: "＋ Добавить администратора" }));
    await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail"), "new.person@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Настроить регистрацию" }));
    await userEvent.type(screen.getByLabelText("Логин Яндекса или e-mail для списка"), "client.login");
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
    expect((screen.getByLabelText("Логин Яндекса или e-mail для списка") as HTMLInputElement).value).toBe("client.login");
    unmount();
    render(
      <ApiProvider api={makeApi()}>
        <MemoryRouter>
          <Team />
        </MemoryRouter>
      </ApiProvider>,
    );
    const add = await screen.findByRole("button", { name: "＋ Добавить администратора" });
    expect(screen.queryByLabelText("Логин Яндекса или e-mail")).toBeNull();
    await userEvent.click(add);
    expect((screen.getByLabelText("Логин Яндекса или e-mail") as HTMLInputElement).value).toBe(""); // второй раз не подставляется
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
