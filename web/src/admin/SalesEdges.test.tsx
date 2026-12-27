// «Продажи» на краях: коллега успел раньше, право отозвали, связь оборвалась, ушли с набранным текстом.
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiRequestError, type Api, type AuditLead } from "../api/types";
import { button, changed, detail, event, field, index, lead, leadAt, open, openCard, page, type } from "./salesFixtures";
import { siteName } from "./salesModel";
import type { ActiveSales, SaleDetail } from "./salesTypes";

const deferred = <T,>() => {
  let ok!: (value: T) => void, no!: (e: unknown) => void;
  const promise = new Promise<T>((a, b) => { ok = a; no = b; });
  return { promise, ok, no };
};
const mine = { id: "n1", author_id: "me", at: "2026-12-11T10:00:00Z", edited_at: null, text: "Моя", mine: true };
const queued = lead("a", { report_status: "queued", consent_version: "manual" });
const contact = vi.fn().mockResolvedValue({ id: "a", kind: "phone", value: "+79990000000" });
const proposals = vi.fn().mockResolvedValue({
  enabled: true, lead_at: leadAt, items: [], source: { site: "a.example", checked_at: null, page_sample: null, limits: [], findings: [] },
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  contact.mockResolvedValue({ id: "a", kind: "phone", value: "+79990000000" });
});

describe("«Продажи»: этап изменил коллега", () => {
  it("в списке «в работе», на деле обработана: форма закрыта, можно вернуть в работу, список перечитан", async () => {
    const { getSales } = await openCard({ getSale: vi.fn().mockResolvedValue(detail({ status: "done" })) });
    expect(await screen.findByText("Вернуть в работу")).toBeTruthy();
    expect(screen.queryByText("Что дальше")).toBeNull();
    fireEvent.click(button("← Все заявки"));
    await waitFor(() => expect(getSales).toHaveBeenCalledTimes(2));
  });
  it("в списке «обработана», на деле в работе: открыта форма", async () => {
    await openCard({}, lead("a", { status: "done" }));
    expect(await screen.findByText("Что дальше")).toBeTruthy();
  });
  it("новую заявку уже взял коллега: карточка показывает работу, а не прежнюю кнопку", async () => {
    await openCard({ setAuditLeadStatus: vi.fn().mockRejectedValue(changed("bad_transition")) }, lead("a", { status: "new" }));
    fireEvent.click(button("Взять в работу"));
    expect(await screen.findByText("Что дальше")).toBeTruthy();
    expect(screen.getByText(/Этап заявки уже изменил другой сотрудник/)).toBeTruthy();
    expect(screen.queryByText("Взять в работу")).toBeNull();
  });
  it("то же у заявки, которую сервер не ведет, и в строке списка: список перечитан", async () => {
    const old = lead("a", { status: "new", contact_kind: "telegram" });
    const set = vi.fn().mockRejectedValue(changed("bad_transition"));
    const { getSales } = await openCard({ setAuditLeadStatus: set, getSale: vi.fn().mockRejectedValue(changed("not_found", 404)) }, old);
    fireEvent.click(button("Взять в работу"));
    await screen.findByText(/список обновлен/);
    expect(getSales).toHaveBeenCalledTimes(2);
    fireEvent.click(await screen.findByText("Взять в работу"));
    await screen.findByText(/a\.example: Этап заявки уже изменил/);
    expect(getSales).toHaveBeenCalledTimes(3);
  });
});

describe("«Продажи»: закрыть заявку", () => {
  it("без результата закрыть нельзя; прежнего результата достаточно, набранный шаг записывается", async () => {
    await openCard({});
    await screen.findByText("Что дальше");
    expect(button("Отметить обработанной").disabled).toBe(true);
    expect(screen.getByText(/выберите результат общения/)).toBeTruthy();
  });
  it("прежний результат есть: несохраненный шаг уходит вместе с закрытием, прошедший срок не мешает", async () => {
    const recordSale = vi.fn().mockResolvedValue(detail());
    const set = vi.fn().mockResolvedValue(lead("a", { status: "done" }));
    await openCard({ recordSale, setAuditLeadStatus: set, getSale: vi.fn().mockResolvedValue(detail({ events: [event({ result: "interested", next_on: "2026-12-11" })] })) });
    await screen.findByText("Что дальше");
    type("Следующий шаг", "Важный текст");
    fireEvent.click(button("Отметить обработанной"));
    await waitFor(() => expect(set).toHaveBeenCalledTimes(1));
    expect(recordSale.mock.calls).toEqual([["a", { kind: "plan", expected_lead_at: leadAt, revision: "12", owner_id: "me", next_on: null, step: "Важный текст" }]]);
  });
  it("отказ стирает и записанный раньше срок с шагом", async () => {
    const recordSale = vi.fn().mockResolvedValue(detail({ status: "done" }));
    await openCard({ recordSale, getSale: vi.fn().mockResolvedValue(detail({ events: [event({ next_on: "2026-12-20", step: "Позвонить" })] })) });
    await screen.findByText("Что дальше");
    type("Результат общения", "declined");
    type("Причина отказа", "budget");
    fireEvent.click(button("Записать отказ"));
    await waitFor(() => expect(recordSale).toHaveBeenCalledWith("a", expect.objectContaining({ next_on: null, step: null, reason: "budget" })));
  });
  it("просит перезвонить: прошедшая дата не подменяется молча", async () => {
    const recordSale = vi.fn().mockRejectedValue(changed("bad_next_date", 422));
    const set = vi.fn();
    await openCard({ recordSale, setAuditLeadStatus: set, getSale: vi.fn().mockResolvedValue(detail({ events: [event({ next_on: "2026-12-11" })] })) });
    await screen.findByText("Что дальше");
    type("Результат общения", "callback");
    fireEvent.click(button("Отметить обработанной"));
    await screen.findByText(/Дата: от сегодняшнего дня/);
    expect(recordSale.mock.calls[0][1].next_on).toBe("2026-12-11");
    expect(set).not.toHaveBeenCalled();
  });
  it("ушли из карточки, пока она закрывалась: другая заявка не меняется", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const record = deferred<SaleDetail>();
    const getSale = vi.fn().mockResolvedValue(detail());
    const set = vi.fn().mockResolvedValue(lead("a", { status: "done" }));
    await openCard({ getSale, setAuditLeadStatus: set, recordSale: vi.fn().mockReturnValue(record.promise),
      getSales: vi.fn().mockResolvedValue(index([lead("a"), lead("b", { status: "new" })])) });
    await screen.findByText("Что дальше");
    type("Результат общения", "interested");
    fireEvent.click(button("Отметить обработанной"));
    fireEvent.click(button("← Все заявки"));
    fireEvent.click(await screen.findByRole("button", { name: "b.example" }));
    await screen.findByRole("heading", { level: 1, name: "b.example" });
    await act(async () => record.ok(detail()));
    await waitFor(() => expect(set).toHaveBeenCalledTimes(1));
    expect(getSale).not.toHaveBeenCalledWith("b");
    expect(screen.getByText("Взять в работу")).toBeTruthy();
  });
});

describe("«Продажи»: набранный текст", () => {
  it("переход через меню спрашивает; без текста уходит сразу", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const { router } = await openCard({});
    await screen.findByText("Что дальше");
    type("Новая заметка", "Важное");
    fireEvent.click(screen.getByText("Меню: клиенты"));
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(field("Новая заметка").value).toBe("Важное");
    type("Новая заметка", "");
    fireEvent.click(screen.getByText("Меню: клиенты"));
    await screen.findByText("Другой экран");
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(router.state.location.pathname).toBe("/admin/clients");
  });
  it("звонок, Telegram и новая вкладка текст не теряют и не спрашивают", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    await openCard({ revealAuditLead: contact });
    await screen.findByText("Что дальше");
    type("Новая заметка", "Важное");
    fireEvent.click(screen.getByText("Показать контакт"));
    fireEvent.click(await screen.findByText("Позвонить"));
    const blank = document.body.appendChild(Object.assign(document.createElement("a"), { href: "/help", target: "_blank" }));
    fireEvent.click(blank);
    blank.remove();
    fireEvent.click(screen.getByText("Меню: клиенты"), { ctrlKey: true });
    expect(confirm).not.toHaveBeenCalled();
  });
  it("чтение, начатое до записи, свежую историю не затирает", async () => {
    const late = deferred<SaleDetail>();
    const getSale = vi.fn().mockResolvedValueOnce(detail()).mockReturnValueOnce(late.promise);
    const saveSaleNote = vi.fn().mockRejectedValueOnce(changed("bad_note", 422)).mockResolvedValue(detail({ notes: [mine] }));
    await openCard({ getSale, saveSaleNote });
    await screen.findByText("Что дальше");
    type("Новая заметка", "Моя");
    fireEvent.click(button("Добавить заметку"));
    await waitFor(() => expect(getSale).toHaveBeenCalledTimes(2));
    fireEvent.click(button("Добавить заметку"));
    await screen.findByText("Моя", { selector: ".sale-note" });
    await act(async () => late.ok(detail()));
    expect(screen.getByText("Моя", { selector: ".sale-note" })).toBeTruthy();
  });
  it("правка заметки тоже защищена; заметку удалили в другой вкладке: текст переходит в новую, остальные не заперты", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const other = { ...mine, id: "n2", text: "Вторая" };
    await openCard({
      getSale: vi.fn().mockResolvedValueOnce(detail({ notes: [mine, other] })).mockResolvedValue(detail({ notes: [other] })),
      saveSaleNote: vi.fn().mockRejectedValue(changed("note_not_found", 404)),
    });
    fireEvent.click((await screen.findAllByText("Изменить"))[0]);
    type("Текст заметки", "Правка");
    fireEvent.click(button("← Все заявки"));
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
    fireEvent.click(within(field("Текст заметки").closest("form") as HTMLElement).getByText("Сохранить"));
    await waitFor(() => expect(field("Новая заметка").value).toBe("Правка"));
    expect(screen.getByText("Этой заметки уже нет.")).toBeTruthy();
    expect((screen.getByText("Изменить") as HTMLButtonElement).disabled).toBe(false);
  });
  it("«Проверить еще раз» при открытом черновике предложения спрашивает", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(false);
    const recheckLead = vi.fn();
    await openCard({ recheckLead, listAuditProposals: proposals }, lead("a", { consent_version: "manual", can_recheck: true }));
    fireEvent.click(button("Коммерческое предложение"));
    await screen.findByLabelText("Главный вывод");
    type("Главный вывод", "Рабочий текст");
    fireEvent.click(button("Проверить еще раз"));
    expect(recheckLead).not.toHaveBeenCalled();
    expect(field("Главный вывод").value).toBe("Рабочий текст");
  });
  it("форма новой заявки переживает открытие другой заявки, а уход через меню спрашивает", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    open({ getSales: vi.fn().mockResolvedValue(index([lead("a")])), getSale: vi.fn().mockResolvedValue(detail()) });
    await screen.findByText("a.example");
    fireEvent.click(button("Добавить заявку"));
    type("Сайт", "new.ru");
    fireEvent.click(button("a.example"));
    await screen.findByText("Что дальше");
    fireEvent.click(button("← Все заявки"));
    await waitFor(() => expect(field("Сайт").value).toBe("new.ru"));
    expect(confirm).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Меню: клиенты"));
    expect(confirm).toHaveBeenCalledTimes(1);
    fireEvent.click(button("Отмена"));
    fireEvent.click(button("Добавить заявку"));
    expect(field("Сайт").value).toBe("");
  });
  it("отказ по строке списка не закрывает другую открытую заявку", async () => {
    const taken = deferred<AuditLead>();
    open({ getSales: vi.fn().mockResolvedValue(index([lead("a", { status: "new" }), lead("b")])), getSale: vi.fn().mockResolvedValue(detail()),
      setAuditLeadStatus: vi.fn().mockReturnValue(taken.promise) });
    fireEvent.click(await screen.findByText("Взять в работу"));
    fireEvent.click(button("b.example"));
    await screen.findByText("Что дальше");
    type("Новая заметка", "Важное");
    await act(async () => taken.no(changed("lead_changed")));
    expect(field("Новая заметка").value).toBe("Важное");
  });
});

describe("«Продажи»: право отозвали или нет связи", () => {
  it("отзыв права во время ожидания отчета закрывает карточку и контакт", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSales = vi.fn().mockResolvedValueOnce(index([queued])).mockRejectedValue(changed("section_closed", 403));
    await openCard({ getSales, revealAuditLead: contact }, queued);
    fireEvent.click(screen.getByText("Показать контакт"));
    await screen.findByTestId("contact-value");
    await act(async () => { await vi.advanceTimersByTimeAsync(5100); });
    expect(screen.queryByTestId("contact-value")).toBeNull();
    expect(screen.queryByText("a.example")).toBeNull();
  });
  it("забрали только «Клиентов»: связать нельзя, заявка и заметка на месте; забрали и заявки: все закрыто", async () => {
    const getSale = vi.fn().mockResolvedValueOnce(detail({ can_link: true, projects: [{ id: "p1", domain: "x.example" }] }))
      .mockResolvedValueOnce(detail({ can_link: true, projects: [{ id: "p1", domain: "x.example" }] })).mockRejectedValue(changed("section_closed", 403));
    await openCard({ getSale, recordSale: vi.fn().mockRejectedValue(changed("section_closed", 403)) });
    await screen.findByText("Клиент");
    type("Новая заметка", "Важное");
    type("Клиент из списка", "p1");
    fireEvent.click(button("Связать"));
    await waitFor(() => expect(getSale).toHaveBeenCalledTimes(2));
    expect(field("Новая заметка").value).toBe("Важное");
    fireEvent.click(button("Связать"));
    await waitFor(() => expect(screen.queryByLabelText("Новая заметка")).toBeNull());
  });
  it("чужую заметку сервер менять не дал: это не отзыв права, карточка открыта", async () => {
    await openCard({ getSale: vi.fn().mockResolvedValue(detail({ notes: [mine] })), saveSaleNote: vi.fn().mockRejectedValue(changed("not_your_note", 403)) });
    fireEvent.click(await screen.findByText("Удалить"));
    fireEvent.click(screen.getByText("Да, удалить"));
    expect(await screen.findByText("Чужую заметку изменить нельзя.")).toBeTruthy();
    expect(screen.getByText("Моя", { selector: ".sale-note" })).toBeTruthy();
  });
  it("связь оборвалась при записи заметки: история перечитана, видно, что она уже записана", async () => {
    const getSale = vi.fn().mockResolvedValueOnce(detail()).mockResolvedValue(detail({ notes: [mine] }));
    await openCard({ getSale, saveSaleNote: vi.fn().mockRejectedValue(changed("network", 0)) });
    await screen.findByText("Что дальше");
    type("Новая заметка", "Моя");
    fireEvent.click(button("Добавить заметку"));
    expect(await screen.findByText("Моя", { selector: ".sale-note" })).toBeTruthy();
  });
  it("проверка так и не закончилась: через 15 минут спрашиваем только по кнопке", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { getSales } = await openCard({}, queued);
    await act(async () => { await vi.advanceTimersByTimeAsync(900_000); });
    expect(screen.getByText("Проверка идет дольше обычного.")).toBeTruthy();
    const asked = getSales.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(getSales).toHaveBeenCalledTimes(asked);
    getSales.mockResolvedValue(index([{ ...queued, report_status: "done", lead_at: "2026-12-11T00:00:00Z" }]));
    fireEvent.click(button("Обновить"));
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(screen.queryByText("Полный отчет")).toBeNull(); // другое обращение с тем же номером
    getSales.mockResolvedValue(index([{ ...queued, report_status: "done" }]));
    fireEvent.click(button("Обновить"));
    expect(await screen.findByText("Полный отчет")).toBeTruthy();
  });
  it("проверку начал коллега: карточка ждет отчет", async () => {
    await openCard({ recheckLead: vi.fn().mockRejectedValue(changed("check_running")) }, lead("a", { consent_version: "manual", can_recheck: true, report_status: "failed" }));
    fireEvent.click(button("Проверить еще раз"));
    expect(await screen.findByText(/Проверяем сайт/)).toBeTruthy();
  });
});

describe("«Продажи»: список на краях", () => {
  it("отбор по сотруднику, который ушел: после отказа отбор можно сменить", async () => {
    const getSales = vi.fn().mockImplementation((q) => (q.owner ? Promise.reject(changed("bad_owner", 422)) : Promise.resolve(index([lead("a")]))));
    open({ getSales });
    await screen.findByText("a.example");
    type("Отбор заявок", "owner:second");
    await screen.findByText("Не удалось загрузить заявки");
    type("Отбор заявок", "");
    expect(await screen.findByText("a.example")).toBeTruthy();
  });
  it("«Найти» ищет по имени сайта, а не по адресу с метками", () => {
    expect(siteName(` https://www.company.ru/landing?utm_source=${"x".repeat(200)}`)).toBe("company.ru");
    expect(siteName("company.ru?utm=1")).toBe("company.ru");
  });
  it("после действия на второй странице список не схлопывается", async () => {
    const getSales = vi.fn().mockImplementation((q) => Promise.resolve(q.before
      ? index([lead("z", { status: "new" })]) : index([lead("a")], { page: page([lead("a")], { next_before: "cur" }) })));
    open({ getSales, setAuditLeadStatus: vi.fn().mockResolvedValue(lead("z")) });
    fireEvent.click(await screen.findByText("Показать более старые"));
    await screen.findByText("z.example");
    fireEvent.click(screen.getByText("Взять в работу"));
    await screen.findByText(/в работе у вас/);
    await waitFor(() => expect(getSales).toHaveBeenCalledTimes(4));
    expect(screen.getByText("z.example")).toBeTruthy();
    expect(screen.getByText("a.example")).toBeTruthy();
    expect(screen.queryByText("Показать более старые")).toBeNull();
  });
  it("пока перечитывали вторую страницу, вошел другой человек: чужие строки не смешиваем", async () => {
    let me = "me";
    const getSales = vi.fn().mockImplementation((q) => Promise.resolve(q.before
      ? index([lead("z", { status: "new" })], { me }) : index([lead("a")], { page: page([lead("a")], { next_before: "cur" }) })));
    open({ getSales, setAuditLeadStatus: vi.fn().mockImplementation(async () => { me = "second"; return lead("z"); }) });
    fireEvent.click(await screen.findByText("Показать более старые"));
    await screen.findByText("z.example");
    fireEvent.click(screen.getByText("Взять в работу"));
    await screen.findByText("Не удалось загрузить заявки");
    expect(screen.queryByText("a.example")).toBeNull();
  });
  it("заявки из адреса нет среди последних: об этом сказано; сбой загрузки адрес не теряет", async () => {
    const getSales = vi.fn().mockRejectedValueOnce(changed("network", 0)).mockResolvedValue(index([lead("a")]));
    const router = open({ getSales, getSale: vi.fn().mockResolvedValue(detail()) }, "/admin/leads?lead=a");
    fireEvent.click(await screen.findByRole("button", { name: /Повторить|снова/ }));
    await screen.findByRole("heading", { level: 1, name: "a.example" });
    await act(async () => { await router.navigate("/admin/leads?lead=old"); });
    expect(await screen.findByText(/нет среди последних/)).toBeTruthy();
  });
  it("подтвердили вход в настройках: форма кода убрана", async () => {
    const consent = {
      enabled: false, version: null, source: "none", key_ready: true, retention_days: 365, retention_last_run: null, retention_fresh: true,
      env_ignored: false, checklist: [{ key: "k", text: "Пункт" }], counts: { new: 0, in_work: 0, done: 0, total: 0 }, fresh_until: null, can_edit: true,
    };
    const getAuditConsent = vi.fn().mockResolvedValue({ ...consent, fresh_until: new Date(Date.now() + 600_000).toISOString() });
    open({
      getSales: vi.fn().mockResolvedValue(index([lead("a")])), getAuditConsent,
      setAuditConsent: vi.fn().mockRejectedValue(changed("reauth_required", 403)), totpVerify: vi.fn().mockResolvedValue({}),
    } as Partial<Api>);
    fireEvent.click(await screen.findByText("Настройки и отзыв согласия"));
    await screen.findByText("Сбор контактов");
    type("Версия текста согласия (дата, как на сайте)", "2026-12-10");
    fireEvent.click(screen.getByLabelText("Пункт"));
    fireEvent.click(button("Включить сбор контактов"));
    const code = await screen.findByLabelText("Код из приложения");
    fireEvent.change(code, { target: { value: "123456" } });
    fireEvent.submit(code.closest("form") as HTMLFormElement);
    await waitFor(() => expect(screen.queryByLabelText("Код из приложения")).toBeNull());
    expect(getAuditConsent).toHaveBeenCalledTimes(2);
  });
});

describe("«Продажи»: сбой и поздний ответ не стирают набранное", () => {
  const net = () => new ApiRequestError("network", 0);
  it("список не загрузился при отборе: форма новой заявки цела", async () => {
    const getSales = vi.fn().mockResolvedValueOnce(index([lead("a")])).mockRejectedValueOnce(net()).mockResolvedValue(index([lead("a")]));
    open({ getSales });
    fireEvent.click(await screen.findByRole("button", { name: "Добавить заявку" }));
    type("Сайт", "shop.example");
    fireEvent.change(field("Отбор заявок"), { target: { value: "status:new" } });
    await screen.findByText("Не удалось загрузить заявки");
    expect(screen.queryByRole("button", { name: "a.example" })).toBeNull();
    fireEvent.click(button("Повторить"));
    await screen.findByRole("button", { name: "a.example" });
    expect(field("Сайт").value).toBe("shop.example");
  });
  it("поиск сорвался при открытой карточке: текст цел; отозвали право: карточки нет", async () => {
    const list = deferred<ActiveSales>();
    const getSales = vi.fn().mockResolvedValueOnce(index([lead("a")])).mockReturnValueOnce(list.promise);
    open({ getSales, getSale: vi.fn().mockResolvedValue(detail()), saveSaleNote: vi.fn().mockRejectedValue(new ApiRequestError("forbidden", 403)) });
    const row = await screen.findByRole("button", { name: "a.example" });
    type("Поиск заявок", "a.ex");
    fireEvent.click(row); // поиск уйдет уже при открытой карточке
    await screen.findByText("Что дальше");
    type("Новая заметка", "Важное");
    await waitFor(() => expect(getSales).toHaveBeenCalledTimes(2));
    await act(async () => list.no(net()));
    expect(field("Новая заметка").value).toBe("Важное");
    fireEvent.click(button("Добавить заметку"));
    await waitFor(() => expect(screen.queryByText("Что дальше")).toBeNull());
    expect(screen.queryByRole("heading", { level: 1, name: "a.example" })).toBeNull();
  });
  it("коллега закрыл заявку, пока набирали шаг: экран это говорит, уход спрашивает, «Вернуть в работу» возвращает текст", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const done = detail({ status: "done", events: [event({ revision: "13", kind: "finish" }), event()] });
    const recordSale = vi.fn().mockRejectedValueOnce(changed("stale_sale")).mockResolvedValue(detail());
    await openCard({ getSale: vi.fn().mockResolvedValueOnce(detail()).mockResolvedValue(done), recordSale });
    await screen.findByText("Что дальше");
    type("Следующий шаг", "Важный текст");
    fireEvent.click(button("Сохранить"));
    await screen.findByText(/Набранное в «Что дальше» не записано/);
    fireEvent.click(button("← Все заявки"));
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
    fireEvent.click(button("Вернуть в работу"));
    await waitFor(() => expect(field("Следующий шаг").value).toBe("Важный текст"));
    expect(screen.queryByText(/Набранное в «Что дальше» не записано/)).toBeNull();
  });
  it.each([["прошла", null], ["сорвалась", net()]])("сменили отбор, пока брали в работу, запись %s: список перечитан", async (_, fail) => {
    const taken = deferred<AuditLead>();
    const item = lead("a", { status: "new" });
    const getSales = vi.fn().mockResolvedValue(index([item]));
    open({ getSales, setAuditLeadStatus: vi.fn().mockReturnValue(taken.promise) });
    fireEvent.click(await screen.findByText("Взять в работу"));
    fireEvent.change(field("Отбор заявок"), { target: { value: "kind:phone" } });
    await waitFor(() => expect(getSales).toHaveBeenCalledTimes(2));
    if (!fail) getSales.mockResolvedValue(index([lead("a")]));
    await act(async () => { if (fail) taken.no(fail); else taken.ok(lead("a")); });
    await waitFor(() => expect(getSales).toHaveBeenCalledTimes(3));
    expect(getSales.mock.lastCall?.[0]).toMatchObject({ kind: "phone" });
    if (fail) await screen.findByText(/^a\.example: /);
    else await waitFor(() => expect(screen.queryByText("Взять в работу")).toBeNull());
  });
  it.each([["прошла", null], ["сорвалась", net()]])("ушли из карточки, пока запись идет, запись %s: список перечитан", async (_, fail) => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const record = deferred<SaleDetail>();
    const { getSales } = await openCard({ recordSale: vi.fn().mockReturnValue(record.promise) });
    await screen.findByText("Что дальше");
    type("Следующий шаг", "x");
    fireEvent.click(button("Сохранить"));
    fireEvent.click(button("← Все заявки"));
    await screen.findByRole("button", { name: "a.example" });
    const before = getSales.mock.calls.length;
    await act(async () => { if (fail) record.no(fail); else record.ok(detail()); });
    await waitFor(() => expect(getSales).toHaveBeenCalledTimes(before + 1));
    expect(!!screen.queryByText(/^a\.example: /)).toBe(!!fail);
  });
  it("поздний отказ в доступе убирает все; ответ после ухода из раздела ничего не запрашивает", async () => {
    const first = deferred<AuditLead>(), second = deferred<AuditLead>();
    const getSales = vi.fn().mockResolvedValue(index([lead("a", { status: "new" })]));
    const set = vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    open({ getSales, setAuditLeadStatus: set });
    fireEvent.click(await screen.findByText("Взять в работу"));
    fireEvent.change(field("Отбор заявок"), { target: { value: "kind:phone" } });
    await waitFor(() => expect(getSales).toHaveBeenCalledTimes(2));
    await act(async () => first.no(new ApiRequestError("forbidden", 403)));
    expect(screen.queryByText("a.example")).toBeNull();
    fireEvent.click(button("Повторить"));
    fireEvent.click(await screen.findByText("Взять в работу"));
    fireEvent.click(screen.getByText("Меню: клиенты"));
    await screen.findByText("Другой экран");
    const calls = getSales.mock.calls.length;
    await act(async () => second.ok(lead("a")));
    expect(getSales).toHaveBeenCalledTimes(calls);
  });
  it("открыта другая карточка: поздний ответ по прежней перечитывает список только после возврата", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const record = deferred<SaleDetail>();
    const { getSales } = await openCard({ recordSale: vi.fn().mockReturnValue(record.promise), getSales: vi.fn().mockResolvedValue(index([lead("a"), lead("b")])) });
    await screen.findByText("Что дальше");
    type("Следующий шаг", "x");
    fireEvent.click(button("Сохранить"));
    fireEvent.click(button("← Все заявки"));
    fireEvent.click(await screen.findByRole("button", { name: "b.example" }));
    await screen.findByRole("heading", { level: 1, name: "b.example" });
    const calls = getSales.mock.calls.length;
    await act(async () => record.ok(detail()));
    expect(getSales).toHaveBeenCalledTimes(calls);
    fireEvent.click(button("← Все заявки"));
    await waitFor(() => expect(getSales).toHaveBeenCalledTimes(calls + 1));
  });
  it("сменили отбор, поздний ответ на запись опередил список, чтение сорвалось: есть «Повторить»", async () => {
    const taken = deferred<AuditLead>();
    const getSales = vi.fn().mockResolvedValueOnce(index([lead("a", { status: "new" })])).mockReturnValueOnce(new Promise(() => {})).mockRejectedValue(net());
    open({ getSales, setAuditLeadStatus: vi.fn().mockReturnValue(taken.promise) });
    fireEvent.click(await screen.findByText("Взять в работу"));
    fireEvent.change(field("Отбор заявок"), { target: { value: "kind:phone" } });
    await waitFor(() => expect(getSales).toHaveBeenCalledTimes(2));
    await act(async () => taken.ok(lead("a")));
    expect(await screen.findByRole("button", { name: "Повторить" })).toBeTruthy();
  });
  it("связь записывали и ушли, раздел «Клиенты» забрали: заявки остаются, неудача названа", async () => {
    const record = deferred<SaleDetail>();
    await openCard({ getSale: vi.fn().mockResolvedValue(detail({ can_link: true, projects: [{ id: "p", domain: "p.example" }] })), recordSale: vi.fn().mockReturnValue(record.promise) });
    fireEvent.change(await screen.findByLabelText("Клиент из списка"), { target: { value: "p" } });
    fireEvent.click(button("Связать"));
    fireEvent.click(button("← Все заявки"));
    await screen.findByRole("button", { name: "a.example" });
    await act(async () => record.no(changed("section_closed", 403)));
    await screen.findByText(/^a\.example: /);
    expect(screen.getByRole("button", { name: "a.example" })).toBeTruthy();
  });
  it("новая заявка: закрытие вкладки спрашивает, а пока идет запись, поля закрыты", async () => {
    const added = deferred<AuditLead>();
    open({ getSales: vi.fn().mockResolvedValue(index([lead("b")])), addLead: vi.fn().mockReturnValue(added.promise) });
    fireEvent.click(await screen.findByRole("button", { name: "Добавить заявку" }));
    const closing = () => { const e = new Event("beforeunload", { cancelable: true }); window.dispatchEvent(e); return e.defaultPrevented; };
    expect(closing()).toBe(false);
    type("Сайт", "shop.example");
    expect(closing()).toBe(true);
    type("Телефон или @имя в Telegram", "+7 999 000-00-00");
    type("Откуда пришла", "referral");
    fireEvent.click(field("Человек обратился сам и ждет ответа"));
    fireEvent.click(within(screen.getByRole("region", { name: "Новая заявка" })).getByRole("button", { name: "Добавить заявку" }));
    for (const name of ["Сайт", "Телефон или @имя в Telegram", "Откуда пришла", "Человек обратился сам и ждет ответа"]) expect(field(name).disabled).toBe(true);
    await act(async () => added.no(net()));
    expect(field("Телефон или @имя в Telegram").disabled).toBe(false);
    expect(field("Телефон или @имя в Telegram").value).toBe("+7 999 000-00-00");
  });
  it("ушли с вкладки, пока контакт открывался: кнопка снова работает", async () => {
    open({ getSales: vi.fn().mockResolvedValue(index([lead("a")])), revealAuditLead: vi.fn().mockReturnValue(new Promise(() => {})) });
    fireEvent.click(await screen.findByRole("button", { name: "Показать контакт" }));
    expect(button("Показать контакт").disabled).toBe(true);
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    act(() => { document.dispatchEvent(new Event("visibilitychange")); });
    hidden.mockRestore();
    expect(button("Показать контакт").disabled).toBe(false);
  });
});
