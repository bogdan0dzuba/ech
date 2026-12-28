import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { normalizeClientInvite, normalizeClientInviteList } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type ClientInvite, type Me } from "../api/types";
import { SessionProvider } from "../auth/session";
import ClientInvites from "./ClientInvites";
import { cabinetLoginUrl, inviteCopyText, inviteErrorText, mailText, resendWait, SIGNUP_CLOSED_NOTE, splitInvites } from "./clientInvitesModel";

const base = {
  id: "i1", email: "shop@mail.ru", company: "ООО Ромашка", site_url: "https://romashka.ru", plan_title: null, status: "invited",
  created_at: "2026-12-18T10:00:00Z", created_by: "Иван", expires_at: "2027-01-01T10:00:00Z", registered_at: null, client_id: null,
  client_name: null, mail_status: "accepted", mail_sent_at: "2026-12-18T10:00:00Z", mail_count: 1, can_resend: true, resend_after: null,
};
const inv = (over: Record<string, unknown> = {}): ClientInvite => normalizeClientInvite({ ...base, ...over });
const list = (items: ClientInvite[], over: Record<string, unknown> = {}) =>
  normalizeClientInviteList({ items, can_set_plan: true, plans: [{ id: "p1", title: "Старт", articles_per_month: 4, term_months: 5 }], ttl_days: 14, ...over });

const seen = { articles_per_month: 4, term_months: 5, price_minor: null };

function mount(over: Record<string, unknown> = {}) {
  const api = {
    prepareClient: vi.fn().mockResolvedValue({ id: "c1", name: "Компания", slug: "c-test" }),
    listClientInvites: vi.fn().mockResolvedValue(list([inv()])),
    createClientInvite: vi.fn().mockResolvedValue(inv({ id: "i2", email: "new@mail.ru" })),
    resendClientInvite: vi.fn().mockResolvedValue(inv({ mail_count: 2 })),
    cancelClientInvite: vi.fn().mockResolvedValue(undefined),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <ClientInvites />
    </ApiProvider>,
  );
  return api;
}

const manager: Me = {
  user: { id: "u", display_name: "Менеджер", yandex_login: "m", email: null, yandex_linked: true }, client: { id: "c", name: "К", slug: "k" },
  platform_role: "admin", membership_role: "owner", admin_sections: ["clients", "service_packages", "tariffs"], connections: [], site: null,
};

describe("Пригласить клиента (админка)", () => {
  it("менеджеру без «Финансов» после подготовки карточки не дает кнопку в закрытый раздел", async () => {
    const api = {
      me: vi.fn().mockResolvedValue(manager),
      listClientInvites: vi.fn().mockResolvedValue(list([], { paid_only: true, prepared: [] })),
      prepareClient: vi.fn().mockResolvedValue({ id: "c1", name: "Компания", slug: "c-test" }),
    };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><ClientInvites /></SessionProvider></ApiProvider>);
    await userEvent.click(await screen.findByText("Создать карточку для оплаты"));
    await userEvent.type(screen.getByLabelText("Почта нового клиента"), "new@mail.ru");
    await userEvent.type(screen.getByLabelText("Компания"), "Компания");
    await userEvent.selectOptions(screen.getByLabelText("Платный тариф"), "p1");
    await userEvent.type(screen.getByLabelText("Дата начала тарифа"), "2026-12-20");
    await userEvent.click(screen.getByRole("button", { name: "Создать карточку без доступа" }));
    expect(await screen.findByText(/Оплату отметит сотрудник с доступом к финансам/)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Внести оплату" })).toBeNull();
  });

  it("подготовка карточки не отправляет письмо, приглашение связано с карточкой", async () => {
    const card = { id: "c1", name: "Компания", slug: "c-test" };
    const api = mount({ listClientInvites: vi.fn().mockResolvedValue(list([], { paid_only: true, prepared: [card] })) });
    await userEvent.click(await screen.findByText("Создать карточку для оплаты"));
    expect(screen.getByText(/Только для нового клиента/)).toBeTruthy();
    expect(screen.getByText(/Дата начала тарифа — первый оплаченный день/)).toBeTruthy();
    const hint = screen.getByText(/В карточке он не сохранится/);
    expect(screen.getByLabelText("Почта нового клиента").getAttribute("aria-describedby")).toBe(hint.id);
    expect(screen.getByRole("heading", { name: "Подготовлено, клиент еще не вошел" })).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Почта нового клиента"), "new@mail.ru");
    await userEvent.type(screen.getByLabelText("Компания"), "Компания");
    await userEvent.selectOptions(screen.getByLabelText("Платный тариф"), "p1");
    await userEvent.type(screen.getByLabelText("Дата начала тарифа"), "2026-12-20");
    await userEvent.click(screen.getByRole("button", { name: "Создать карточку без доступа" }));
    expect(api.prepareClient).toHaveBeenCalledWith(expect.objectContaining({ email: "new@mail.ru", company: "Компания", plan_id: "p1", seen, start_on: "2026-12-20" }));
    expect((await screen.findByRole("link", { name: "Внести оплату" })).getAttribute("href")).toBe("/admin/finance/payments/c1?from=invite");
    expect(api.createClientInvite).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Пригласить без сайта" }));
    expect(screen.getByText(/Если первый день тарифа уже оплачен, пригласить клиента можно до старта работ/)).toBeTruthy();
    expect(screen.queryByLabelText("Вид")).toBeNull();
    expect((screen.getByLabelText("Электронная почта клиента") as HTMLInputElement).value).toBe("");
    await userEvent.type(screen.getByLabelText("Электронная почта клиента"), "recipient@mail.ru");
    await userEvent.click(screen.getByRole("button", { name: "Отправить приглашение" }));
    expect(api.createClientInvite).not.toHaveBeenCalled();
    await userEvent.selectOptions(screen.getByLabelText("Карточка клиента"), "c1");
    await userEvent.click(screen.getByRole("button", { name: "Отправить приглашение" }));
    expect(api.createClientInvite).toHaveBeenCalledWith({ email: "recipient@mail.ru", prepared_client_id: "c1" });
  });

  it("не показывает статус подготовки без подтвержденных карточек", async () => {
    mount({ listClientInvites: vi.fn().mockResolvedValue(list([], { paid_only: true, prepared: [] })) });
    await screen.findByText("Создать карточку для оплаты");
    expect(screen.queryByRole("heading", { name: "Подготовлено, клиент еще не вошел" })).toBeNull();
  });

  it("старое приглашение без оплаты не предлагает отправку", async () => {
    mount({ listClientInvites: vi.fn().mockResolvedValue(list([inv({ needs_payment_link: true })], { paid_only: true })) });
    await screen.findByText("Нет связи с оплатой");
    expect(screen.queryByRole("button", { name: "Отправить заново" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Скопировать текст" })).toBeNull();
  });

  it("отправляет только заполненные поля и пишет, что стало с письмом", async () => {
    const api = mount();
    await userEvent.click(await screen.findByRole("button", { name: "Пригласить без сайта" }));
    await userEvent.type(screen.getByLabelText("Электронная почта клиента"), " new@mail.ru ");
    await userEvent.selectOptions(screen.getByLabelText("Тариф (необязательно)"), "p1");
    await userEvent.click(screen.getByRole("button", { name: "Отправить приглашение" }));
    expect(api.createClientInvite).toHaveBeenCalledWith({ email: "new@mail.ru", plan_id: "p1", seen, kind: "paid", start_mode: "signup" });
    expect(await screen.findByText(/Приглашение для new@mail.ru создано\. Письмо принято/)).toBeTruthy();
  });

  it.each(["приглашение", "карточка для оплаты"])("%s: тариф поправили, пока форма открыта, список перечитан и повтор уходит с новыми условиями", async (which) => {
    const paid_only = which !== "приглашение", old = { id: "p1", title: "Старт", articles_per_month: 4, term_months: 5, price_minor: 100_000 };
    const listClientInvites = vi.fn().mockResolvedValueOnce(list([], { paid_only, plans: [old] })).mockResolvedValue(list([], { paid_only, plans: [{ ...old, price_minor: 200_000 }] }));
    const refuse = () => vi.fn().mockRejectedValue(new ApiRequestError("plan_changed", 409));
    const api = mount({ listClientInvites, createClientInvite: refuse(), prepareClient: refuse() });
    if (paid_only) {
      await userEvent.click(await screen.findByText("Создать карточку для оплаты"));
      await userEvent.type(screen.getByLabelText("Почта нового клиента"), "new@mail.ru");
      await userEvent.type(screen.getByLabelText("Компания"), "Компания");
      await userEvent.selectOptions(screen.getByLabelText("Платный тариф"), "p1");
      await userEvent.type(screen.getByLabelText("Дата начала тарифа"), "2026-12-20");
    } else {
      await userEvent.click(await screen.findByRole("button", { name: "Пригласить без сайта" }));
      await userEvent.type(screen.getByLabelText("Электронная почта клиента"), "new@mail.ru");
      await userEvent.selectOptions(screen.getByLabelText("Тариф (необязательно)"), "p1");
    }
    const send = () => userEvent.click(screen.getByRole("button", { name: paid_only ? "Создать карточку без доступа" : "Отправить приглашение" }));
    await send();
    expect(await screen.findByText(/тариф поменяли\. Ничего не сохранено/)).toBeTruthy();
    await vi.waitFor(() => expect((screen.getByLabelText("Цена в месяц, ₽") as HTMLInputElement).placeholder).toMatch(/2.?000/));
    await send();
    const calls = (paid_only ? api.prepareClient : api.createClientInvite).mock.calls;
    expect(calls.map((c: { seen: object }[]) => c[0].seen)).toEqual([100_000, 200_000].map((price_minor) => ({ ...seen, price_minor })));
  });

  it("тариф ушел в архив, пока форма открыта: он назван в поле и не отправляется, пока не выберут заново", async () => {
    const listClientInvites = vi.fn().mockResolvedValueOnce(list([])).mockResolvedValue(list([], { plans: [] }));
    const createClientInvite = vi.fn().mockRejectedValueOnce(new ApiRequestError("plan_changed", 409)).mockResolvedValue(inv());
    const api = mount({ listClientInvites, createClientInvite });
    await userEvent.click(await screen.findByRole("button", { name: "Пригласить без сайта" }));
    await userEvent.type(screen.getByLabelText("Электронная почта клиента"), "new@mail.ru");
    await userEvent.selectOptions(screen.getByLabelText("Тариф (необязательно)"), "p1");
    const send = () => userEvent.click(screen.getByRole("button", { name: "Отправить приглашение" }));
    await send();
    expect(await screen.findByRole("option", { name: "Тариф убрали, выберите другой", selected: true })).toBeTruthy();
    await send();
    expect(screen.getByRole("alert").textContent).toMatch(/больше нет в списке/);
    expect(api.createClientInvite).toHaveBeenCalledTimes(1);
    await userEvent.selectOptions(screen.getByLabelText("Тариф (необязательно)"), "");
    await send();
    expect(api.createClientInvite).toHaveBeenLastCalledWith({ email: "new@mail.ru" });
  });

  it.each(["plan_inactive", "plan_not_found", "mode_changed"])("%s при открытой форме: список перечитан, введенное осталось", async (code) => {
    const api = mount({ createClientInvite: vi.fn().mockRejectedValue(new ApiRequestError(code, 409)) });
    await userEvent.click(await screen.findByRole("button", { name: "Пригласить без сайта" }));
    await userEvent.type(screen.getByLabelText("Электронная почта клиента"), "new@mail.ru");
    await userEvent.click(screen.getByRole("button", { name: "Отправить приглашение" }));
    await vi.waitFor(() => expect(api.listClientInvites).toHaveBeenCalledTimes(2));
    expect((screen.getByLabelText("Электронная почта клиента") as HTMLInputElement).value).toBe("new@mail.ru");
    expect(screen.getByRole("alert").textContent).not.toBe("");
  });

  it("карточка для оплаты: тариф ушел в архив, поле говорит об этом, кнопка выключена", async () => {
    const listClientInvites = vi.fn().mockResolvedValueOnce(list([], { paid_only: true })).mockResolvedValue(list([], { paid_only: true, plans: [] }));
    mount({ listClientInvites, prepareClient: vi.fn().mockRejectedValue(new ApiRequestError("plan_changed", 409)) });
    await userEvent.click(await screen.findByText("Создать карточку для оплаты"));
    await userEvent.type(screen.getByLabelText("Почта нового клиента"), "new@mail.ru");
    await userEvent.type(screen.getByLabelText("Компания"), "Компания");
    await userEvent.selectOptions(screen.getByLabelText("Платный тариф"), "p1");
    await userEvent.type(screen.getByLabelText("Дата начала тарифа"), "2026-12-20");
    const button = screen.getByRole("button", { name: "Создать карточку без доступа" }) as HTMLButtonElement;
    await userEvent.click(button);
    expect(await screen.findByRole("option", { name: "Тариф убрали, выберите другой", selected: true })).toBeTruthy();
    expect(button.disabled).toBe(true);
  });

  it("режим оплаты включили при открытой форме: скрытые компания и тариф не уходят; карточки нет в списке, ее просят выбрать", async () => {
    const prepared = [{ id: "c1", name: "Одна", slug: "one" }], paid = (cards: typeof prepared) => list([], { paid_only: true, prepared: cards } as never);
    const listClientInvites = vi.fn().mockResolvedValueOnce(list([])).mockResolvedValueOnce(paid(prepared)).mockResolvedValue(paid([]));
    const createClientInvite = vi.fn().mockRejectedValue(new ApiRequestError("prepared_client_required", 409));
    const api = mount({ listClientInvites, createClientInvite });
    await userEvent.click(await screen.findByRole("button", { name: "Пригласить без сайта" }));
    await userEvent.type(screen.getByLabelText("Электронная почта клиента"), "new@mail.ru");
    await userEvent.type(screen.getByLabelText("Компания (необязательно)"), "Ромашка");
    await userEvent.selectOptions(screen.getByLabelText("Тариф (необязательно)"), "p1");
    const send = () => userEvent.click(screen.getByRole("button", { name: "Отправить приглашение" }));
    await send();
    await userEvent.selectOptions(await screen.findByLabelText("Карточка клиента"), "c1");
    await send();
    expect(api.createClientInvite).toHaveBeenLastCalledWith({ email: "new@mail.ru", prepared_client_id: "c1" });
    expect(await screen.findByText(/Нет свободных карточек/)).toBeTruthy();
    await send();
    expect(screen.getByRole("alert").textContent).toBe("Выберите карточку клиента.");
    expect(api.createClientInvite).toHaveBeenCalledTimes(2);
  });

  it("контакт, комментарий, пробный период и начало после активации (решение 945, п. 7)", async () => {
    const api = mount();
    await userEvent.click(await screen.findByRole("button", { name: "Пригласить без сайта" }));
    await userEvent.type(screen.getByLabelText("Электронная почта клиента"), "new@mail.ru");
    await userEvent.type(screen.getByLabelText("Контактное лицо (необязательно)"), "Анна");
    await userEvent.type(screen.getByLabelText("Телефон (необязательно)"), "+7 999 123-45-67");
    await userEvent.type(screen.getByLabelText("Внутренний комментарий (необязательно)"), "с вебинара");
    await userEvent.selectOptions(screen.getByLabelText("Тариф (необязательно)"), "p1");
    await userEvent.selectOptions(screen.getByLabelText("Вид"), "trial");
    await userEvent.clear(screen.getByLabelText("Дней пробного периода"));
    await userEvent.type(screen.getByLabelText("Дней пробного периода"), "10");
    await userEvent.selectOptions(screen.getByLabelText("Начало обслуживания"), "admin");
    expect(screen.getByText(/В карточке клиента появится «Тариф ждет активации»/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Отправить приглашение" }));
    expect(api.createClientInvite).toHaveBeenCalledWith({
      email: "new@mail.ru", contact_name: "Анна", contact_phone: "+7 999 123-45-67", note: "с вебинара", plan_id: "p1", seen, kind: "trial",
      trial_days: 10, start_mode: "admin",
    });
  });

  it("платный с ценой, сроком и датой; без даты форма не отправляет", async () => {
    const api = mount();
    await userEvent.click(await screen.findByRole("button", { name: "Пригласить без сайта" }));
    await userEvent.type(screen.getByLabelText("Электронная почта клиента"), "new@mail.ru");
    await userEvent.selectOptions(screen.getByLabelText("Тариф (необязательно)"), "p1");
    await userEvent.type(screen.getByLabelText("Цена в месяц, ₽"), "12 300");
    await userEvent.type(screen.getByLabelText("Срок, месяцев"), "6");
    await userEvent.selectOptions(screen.getByLabelText("Начало обслуживания"), "date");
    await userEvent.click(screen.getByRole("button", { name: "Отправить приглашение" }));
    expect(api.createClientInvite).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toBe("Укажите дату начала обслуживания.");
    await userEvent.type(screen.getByLabelText("Дата начала"), "2027-01-10");
    await userEvent.click(screen.getByRole("button", { name: "Отправить приглашение" }));
    expect(api.createClientInvite).toHaveBeenCalledWith({
      email: "new@mail.ru", plan_id: "p1", seen, kind: "paid", price_minor: 1_230_000, months: 6, start_mode: "date", start_on: "2027-01-10",
    });
  });

  it("строка показывает контакт, комментарий и условия; цену только при поле price_minor", async () => {
    const withTerms = { plan_title: "Старт", kind: "paid", term_months: 6, start_mode: "date", start_on: "2027-01-10", contact_name: "Анна", note: "с вебинара" };
    mount({ listClientInvites: vi.fn().mockResolvedValue(list([inv({ ...withTerms, price_minor: 1_230_000 }), inv({ ...withTerms, id: "i3", email: "b@mail.ru" })])) });
    await userEvent.click(await screen.findByRole("button", { name: "Приглашения без регистрации: 2" }));
    expect(await screen.findByText(/Тариф: Старт, платный, 12\s300 ₽ в месяц, 6 мес\., с 10\.01\.2027/)).toBeTruthy();
    expect(screen.getByText("Тариф: Старт, платный, 6 мес., с 10.01.2027")).toBeTruthy();
    expect(screen.getAllByText("Комментарий: с вебинара")).toHaveLength(2);
  });

  it("пустая почта не уходит на сервер; ошибка сервера показана словами", async () => {
    const api = mount({ createClientInvite: vi.fn().mockRejectedValue(new ApiRequestError("already_registered", 409)) });
    await userEvent.click(await screen.findByRole("button", { name: "Пригласить без сайта" }));
    await userEvent.click(screen.getByRole("button", { name: "Отправить приглашение" }));
    expect(api.createClientInvite).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toBe("Введите адрес электронной почты клиента.");
    await userEvent.type(screen.getByLabelText("Электронная почта клиента"), "a@b.ru");
    await userEvent.click(screen.getByRole("button", { name: "Отправить приглашение" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/уже есть аккаунт/);
  });

  it("регистрация закрыта для приглашений этого админа: форма предупреждает", async () => {
    mount({ listClientInvites: vi.fn().mockResolvedValue(list([], { signup_closed: true })) });
    await userEvent.click(await screen.findByRole("button", { name: "Пригласить без сайта" }));
    expect(screen.getByText(SIGNUP_CLOSED_NOTE)).toBeTruthy();
  });

  it("без права на тарифы поля тарифа нет", async () => {
    mount({ listClientInvites: vi.fn().mockResolvedValue(list([], { can_set_plan: false, plans: [] })) });
    await userEvent.click(await screen.findByRole("button", { name: "Пригласить без сайта" }));
    expect(screen.queryByLabelText("Тариф (необязательно)")).toBeNull();
  });

  it("письмо не ушло: предлагает скопировать текст приглашения", async () => {
    mount({ createClientInvite: vi.fn().mockResolvedValue(inv({ id: "i3", mail_status: "disabled" })) });
    await userEvent.click(await screen.findByRole("button", { name: "Пригласить без сайта" }));
    await userEvent.type(screen.getByLabelText("Электронная почта клиента"), "shop@mail.ru");
    await userEvent.click(screen.getByRole("button", { name: "Отправить приглашение" }));
    expect(await screen.findByText(/отправка писем выключена/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Скопировать текст приглашения" })).toBeTruthy();
  });

  it("повторная отправка и отмена с подтверждением", async () => {
    const api = mount();
    await userEvent.click(await screen.findByRole("button", { name: "Приглашения без регистрации: 1" }));
    const row = screen.getByText("shop@mail.ru").closest("tr")!;
    await userEvent.click(within(row).getByRole("button", { name: "Отправить заново" }));
    expect(api.resendClientInvite).toHaveBeenCalledWith("i1");
    await userEvent.click(within(row).getByRole("button", { name: "Отменить" }));
    expect(api.cancelClientInvite).not.toHaveBeenCalled(); // сначала спрашивает
    await userEvent.click(within(row).getByRole("button", { name: "Да, отменить" }));
    expect(api.cancelClientInvite).toHaveBeenCalledWith("i1");
  });

  it("нужен свежий вход: плашка и текст у действия", async () => {
    mount({ createClientInvite: vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403)), totpVerify: vi.fn() });
    await userEvent.click(await screen.findByRole("button", { name: "Пригласить без сайта" }));
    await userEvent.type(screen.getByLabelText("Электронная почта клиента"), "a@b.ru");
    await userEvent.click(screen.getByRole("button", { name: "Отправить приглашение" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/сервер просит подтвердить вход/);
    expect(screen.getByText("Чтобы приглашать клиентов, подтвердите вход.")).toBeTruthy();
  });

  it.each([["письмо не ушло", { mail_status: "failed" }], ["срок истек", { status: "expired" }]] as const)("приглашение видно сразу: %s", async (_why, over) => {
    mount({ listClientInvites: vi.fn().mockResolvedValue(list([inv(over as never)])) });
    expect(await screen.findByText("shop@mail.ru")).toBeTruthy();
  });

  it("у вошедшего клиента виден этап подключения, незнакомый этап не ломает строку", async () => {
    const came = (id: string, stage: unknown) => inv({ id, email: `${id}@mail.ru`, status: "registered", registered_at: "2026-12-18T11:00:00Z", client_id: id, client_name: id, stage });
    mount({ listClientInvites: vi.fn().mockResolvedValue(list([came("site", "site_added"), came("full", "ready"), came("new", "future")])) });
    await userEvent.click(await screen.findByRole("button", { name: "Зарегистрированы по приглашению: 3" }));
    const status = (mail: string) => screen.getByText(mail).closest("tr")!.querySelector('[data-label="Статус"] .badge')!.textContent;
    expect([status("site@mail.ru"), status("full@mail.ru"), status("new@mail.ru")]).toEqual(["Добавил сайт", "Подключения готовы", "Зарегистрирован"]);
  });

  it("приглашение истекло: текст не копируем, без писем просим пригласить заново", async () => {
    const old = { status: "expired", expires_at: "2026-12-20T10:00:00Z" };
    const resendClientInvite = vi.fn().mockResolvedValue(inv({ ...old, mail_status: "disabled" }));
    mount({ listClientInvites: vi.fn().mockResolvedValue(list([inv(old), inv({ ...old, id: "i9", email: "spent@mail.ru", can_resend: false }), inv({ id: "i8", email: "live@mail.ru", can_resend: false })])), resendClientInvite });
    const row = async (mail: string) => within((await screen.findByText(mail)).closest("tr")!);
    expect((await row("shop@mail.ru")).queryByRole("button", { name: "Скопировать текст" })).toBeNull();
    expect((await row("spent@mail.ru")).getByText("Срок приглашения истек. Отмените его и пригласите клиента заново.")).toBeTruthy();
    expect((await row("live@mail.ru")).getByText("Писем больше не отправляем: передайте текст сами")).toBeTruthy();
    expect((await row("live@mail.ru")).getByRole("button", { name: "Скопировать текст" })).toBeTruthy();
    await userEvent.click((await row("shop@mail.ru")).getByRole("button", { name: "Отправить заново" }));
    expect(await screen.findByText(/отправка писем выключена\. Срок приглашения истек\. Отмените/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Скопировать текст приглашения" })).toBeNull();
  });

  it("предел писем в час: истекшее приглашение отправляют позже, действующее текстом", () => {
    expect(mailText("rate_limited", true)).toMatch(/клиент по нему не войдет\. Отправьте позже/);
    expect(mailText("rate_limited")).not.toMatch(/истек/);
    expect(mailText("disabled")).toMatch(/отправка писем выключена/);
    expect(mailText("accepted", true)).toBe(mailText("accepted"));
  });

  it("зарегистрированные отдельно и свернуты", async () => {
    mount({ listClientInvites: vi.fn().mockResolvedValue(list([inv(), inv({ id: "r1", email: "done@mail.ru", status: "registered", registered_at: "2026-12-18T11:00:00Z", client_id: "c1", client_name: "Готово" })])) });
    await screen.findByRole("button", { name: "Приглашения без регистрации: 1" });
    expect(screen.queryByText("shop@mail.ru")).toBeNull();
    expect(screen.queryByText("done@mail.ru")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Зарегистрированы по приглашению: 1" }));
    expect(screen.getByText("done@mail.ru")).toBeTruthy();
    expect(screen.getByText(/клиент «Готово»/)).toBeTruthy();
  });
});

describe("тексты приглашения", () => {
  it("копия для клиента без ссылок, кроме адреса кабинета", () => {
    const text = inviteCopyText(inv(), "https://app.echo-ai.tech/login");
    expect(text).toContain("сайт компании «ООО Ромашка»");
    expect(text).toContain("https://app.echo-ai.tech/login");
    expect(text).toContain("shop@mail.ru");
    expect(text).toMatch(/до 01\.01\.2027/);
  });

  it("адрес входа в копии берется из того же кабинета, где открыта админка", () => {
    expect(cabinetLoginUrl()).toBe(`${window.location.origin}/login`);
    expect(inviteCopyText(inv())).toContain(`${window.location.origin}/login`);
  });

  it("пауза повторной отправки и разделение списка", () => {
    const at = Date.parse("2026-12-18T10:00:00Z");
    expect(resendWait(inv({ resend_after: "2026-12-18T10:09:30Z" }), at)).toBe("Повторно через 10 мин.");
    expect(resendWait(inv({ resend_after: "2026-12-18T09:00:00Z" }), at)).toBeNull();
    const parts = splitInvites([inv(), inv({ id: "x", status: "expired" }), inv({ id: "y", status: "registered" })]);
    expect([parts.open.length, parts.registered.length]).toEqual([2, 1]);
  });

  it("каждый код ошибки и статус письма называет действие", () => {
    for (const code of ["invalid_email", "already_invited", "resend_too_soon", "resend_limit", "plan_inactive"]) {
      expect(inviteErrorText(new ApiRequestError(code, 409))).not.toMatch(/^Ошибка|undefined/);
    }
    for (const s of ["accepted", "unknown", "rejected", "disabled", "rate_limited", "inactive", null] as const) {
      expect(mailText(s).length).toBeGreaterThan(10);
    }
  });

  it("неизвестный статус приглашения от сервера: ошибка ответа, а не выдуманный статус", () => {
    expect(() => normalizeClientInvite({ ...base, status: "weird" })).toThrow();
    expect(normalizeClientInvite({ ...base, mail_status: "weird" }).mail_status).toBeNull();
  });
});
