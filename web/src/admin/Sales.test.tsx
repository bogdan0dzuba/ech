import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "../api/types";
import type { ActiveSales } from "./salesTypes";
import { saveBlob } from "./ledgerModel";
import { button, changed, detail, event, field, index, lead, leadAt, names, open, openCard, page, type } from "./salesFixtures";
import { contactKind, dayText, eventText, filterQuery, hasTalks } from "./salesModel";

vi.mock("./ledgerModel", () => ({ saveBlob: vi.fn() }));

afterEach(() => {
  sessionStorage.clear();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("«Продажи»: список и доска", () => {
  it("пока раздел выключен на сервере, открыт прежний список", async () => {
    open({
      getSales: vi.fn().mockResolvedValue({ enabled: false }), listAuditLeads: vi.fn().mockResolvedValue(page([lead("a")])),
      getAuditConsent: vi.fn().mockReturnValue(new Promise(() => {})),
    });
    expect(await screen.findByRole("heading", { level: 1, name: "Заявки аудита" })).toBeTruthy();
    expect(screen.queryByText("Добавить заявку")).toBeNull();
  });

  it("в строке видно срок с шагом, последнюю заметку, ответственного и итог; контакт закрыт до нажатия", async () => {
    const reveal = vi.fn().mockResolvedValue({ id: "a", kind: "phone", value: "+79990000000" });
    open({
      revealAuditLead: reveal,
      getSales: vi.fn().mockResolvedValue(index([lead("a"), lead("b", { status: "done" }), lead("c", { status: "new" })], {
        summaries: { a: event({ next_on: "2026-12-11", step: "Уточнить сроки", owner_id: "second" }), b: event({ result: "declined", reason: "budget" }) },
        notes: { a: { count: 2, last: "Сайт на Tilda" } },
      })),
    });
    const [a, b, c] = await screen.findAllByRole("listitem");
    expect(within(a).getByText("Вчера").className).toBe("lead-late");
    expect(a.textContent).toContain("Уточнить сроки");
    expect(a.textContent).toContain("Сайт на TildaЗаметки · 2");
    expect(within(a).getByText("Кирилл")).toBeTruthy();
    expect(within(b).getByText("Отказ").className.trim()).toBe("badge  plain"); // серым, без цвета состояния
    expect(within(c).queryByText("Добавить заметку")).toBeNull(); // до «Взять в работу» сервер заметку не примет
    expect(within(c).getByText("Без ответственного")).toBeTruthy();
    expect(reveal).not.toHaveBeenCalled();
    fireEvent.click(within(a).getByText("Показать контакт"));
    expect((await screen.findByTestId("contact-value")).textContent).toBe("+79990000000");
    expect(reveal).toHaveBeenCalledWith("a", leadAt);
    fireEvent.click(button("Доска"));
    expect(screen.queryByTestId("contact-value")).toBeNull();
  });

  it("почта заявки: видно, ушел ли отчет и можно ли слать предложения; адрес открывается вместе с контактом", async () => {
    const mail = { masked: "iv***@pochta.example", report: "sent", news: "waiting" } as const;
    const reveal = vi.fn().mockResolvedValue({ id: "a", kind: "phone", value: "+79990000000", email: "ivan@pochta.example" });
    open({ getSales: vi.fn().mockResolvedValue(index([lead("a", { mail }), lead("b", { mail: { ...mail, masked: null, news: "on" } }), lead("c")])), revealAuditLead: reveal });
    const [a, b] = await screen.findAllByTestId("lead-mail");
    expect(a.textContent).toBe("Почта · iv***@pochta.example · отчет отправлен · согласие не подтверждено, предложения не слать");
    expect(b.textContent).toContain("не расшифровалась · отчет отправлен · предложения слать можно");
    expect(screen.getAllByTestId("lead-mail")).toHaveLength(2);
    fireEvent.click(screen.getAllByText("Показать контакт")[0]);
    await screen.findByText("ivan@pochta.example");
    fireEvent.click(screen.getByText("Скрыть"));
    expect(screen.queryByText("ivan@pochta.example")).toBeNull();
  });

  it("ушли с вкладки браузера: открытый контакт закрыт, поздний ответ его не вернет", async () => {
    let finish!: (v: { id: string; kind: string; value: string }) => void;
    const reveal = vi.fn().mockResolvedValueOnce({ id: "a", kind: "phone", value: "+79990000000" })
      .mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    open({ getSales: vi.fn().mockResolvedValue(index([lead("a")])), revealAuditLead: reveal });
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    fireEvent.click(await screen.findByText("Показать контакт"));
    await screen.findByTestId("contact-value");
    fireEvent(document, new Event("visibilitychange"));
    expect(screen.queryByTestId("contact-value")).toBeNull();
    fireEvent.click(screen.getByText("Показать контакт"));
    fireEvent(document, new Event("visibilitychange"));
    await act(async () => finish({ id: "a", kind: "phone", value: "+79990000000" }));
    expect(screen.queryByTestId("contact-value")).toBeNull();
    expect(hidden).toHaveBeenCalled();
  });

  it("поиск и отбор уходят на сервер, «Мои» своим идентификатором; на доске отбора по этапу нет", async () => {
    const getSales = vi.fn().mockResolvedValue(index([lead("a")]));
    open({ getSales });
    await screen.findByText("a.example");
    expect(getSales).toHaveBeenLastCalledWith({ q: "", before: undefined });
    fireEvent.change(field("Отбор заявок"), { target: { value: "owner:me" } });
    await waitFor(() => expect(getSales).toHaveBeenLastCalledWith({ owner: "me", q: "", before: undefined }));
    fireEvent.change(field("Отбор заявок"), { target: { value: "status:done" } });
    await waitFor(() => expect(getSales).toHaveBeenLastCalledWith({ status: "done", q: "", before: undefined }));
    fireEvent.click(button("Доска"));
    await waitFor(() => expect(getSales).toHaveBeenLastCalledWith({ q: "", before: undefined }));
    expect(within(field("Отбор заявок")).queryByText("Обработанные")).toBeNull();
    getSales.mockResolvedValue(index([]));
    type("Поиск заявок", " tilda ");
    await waitFor(() => expect(getSales).toHaveBeenLastCalledWith({ q: "tilda", before: undefined }));
    expect(await screen.findByText(/Ничего не найдено/)).toBeTruthy();
    fireEvent.click(button("Сбросить отбор"));
    await waitFor(() => expect(getSales).toHaveBeenLastCalledWith({ q: "", before: undefined }));
    expect(field("Поиск заявок").value).toBe("");
  });

  it("ранний ответ прежнего отбора не затирает нового", async () => {
    let slow!: (v: ActiveSales) => void;
    const getSales = vi.fn().mockResolvedValueOnce(index([lead("a")]))
      .mockReturnValueOnce(new Promise((resolve) => { slow = resolve; })).mockResolvedValue(index([lead("fresh")]));
    open({ getSales });
    await screen.findByText("a.example");
    fireEvent.change(field("Отбор заявок"), { target: { value: "kind:phone" } });
    fireEvent.change(field("Отбор заявок"), { target: { value: "kind:telegram" } });
    await screen.findByText("fresh.example");
    await act(async () => slow(index([lead("old")])));
    expect(screen.queryByText("old.example")).toBeNull();
  });

  it("«Показать более старые» дополняет список вместе с заметками; другой вошедший закрывает все", async () => {
    const getSales = vi.fn()
      .mockResolvedValueOnce(index([lead("a")], { page: page([lead("a")], { next_before: "cur" }), notes: { a: { count: 1, last: "Первая" } } }))
      .mockResolvedValueOnce(index([lead("b")], { page: page([lead("b")], { next_before: "cur2" }), notes: { b: { count: 1, last: "Вторая" } } }))
      .mockResolvedValueOnce(index([lead("c")], { me: "second" }));
    open({ getSales });
    fireEvent.click(await screen.findByText("Показать более старые"));
    await screen.findByText("Вторая");
    expect(screen.getByText("Первая")).toBeTruthy();
    expect(getSales).toHaveBeenLastCalledWith({ q: "", before: "cur" });
    fireEvent.click(screen.getByText("Показать более старые"));
    await screen.findByText("Не удалось загрузить заявки");
    expect(screen.queryByText("a.example")).toBeNull();
    expect(screen.queryByText("c.example")).toBeNull();
  });

  it("«Взять в работу» из списка: этап меняется после ответа сервера, отзыв права закрывает экран", async () => {
    const set = vi.fn().mockResolvedValueOnce(lead("a")).mockRejectedValueOnce(changed("section_closed", 403));
    const getSales = vi.fn().mockResolvedValueOnce(index([lead("a", { status: "new" }), lead("b", { status: "new" })]))
      .mockResolvedValue(index([lead("a"), lead("b", { status: "new" })]));
    open({ getSales, setAuditLeadStatus: set });
    fireEvent.click((await screen.findAllByText("Взять в работу"))[0]);
    await screen.findByText(/a\.example: в работе у вас/);
    expect(set).toHaveBeenCalledWith("a", "in_work", leadAt);
    await waitFor(() => expect(getSales).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByText("Взять в работу"));
    expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
    expect(screen.queryByText("a.example")).toBeNull();
  });

  it("на доске перенос в «Обработанные» открывает карточку на результате, а не закрывает заявку молча", async () => {
    const set = vi.fn().mockResolvedValue(lead("old", { status: "done" }));
    const old = lead("old", { contact_kind: "telegram" }); // прежняя форма: переговоров нет, закрываем сразу
    open({ getSales: vi.fn().mockResolvedValue(index([old, lead("a")])), getSale: vi.fn().mockResolvedValue(detail()), setAuditLeadStatus: set });
    await screen.findByText("a.example");
    fireEvent.click(button("Доска"));
    const done = screen.getByRole("region", { name: "Обработанные" });
    const original = Object.getOwnPropertyDescriptor(document, "elementFromPoint");
    const drag = (site: string) => {
      const grip = within(screen.getByRole("article", { name: site })).getByTitle("Перетащить в следующую колонку");
      Object.defineProperty(grip, "setPointerCapture", { configurable: true, value: vi.fn() });
      Object.defineProperty(document, "elementFromPoint", { configurable: true, value: () => done });
      const pointer = { pointerId: 7, isPrimary: true, button: 0 };
      fireEvent.pointerDown(grip, pointer);
      fireEvent.pointerUp(grip, pointer);
    };
    try {
      drag("old.example");
      await waitFor(() => expect(set.mock.calls).toEqual([["old", "done", leadAt]]));
      await waitFor(() => expect(button("Результат").disabled).toBe(false));
      drag("a.example");
      await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText("Результат общения")));
      expect(set).toHaveBeenCalledTimes(1);
    } finally {
      if (original) Object.defineProperty(document, "elementFromPoint", original);
      else Reflect.deleteProperty(document, "elementFromPoint");
    }
  });

  it("воронка с сайта: числа и сайты без контакта; пустая говорит об этом", async () => {
    const site = { days: 28, runs: 14, checked: 9, shown: 8, leads: 3, without: [
      { domain: "tihij.ru", at: "2026-12-12T09:00:00+03:00", shown: true, page: "Продвижение B2B" }, { domain: "zakryt.ru", at: "2026-12-11T09:00:00+03:00", shown: false }] };
    open({ getSales: vi.fn().mockResolvedValue(index([lead("a")], { site })) });
    const box = (await screen.findByText(/Диагностика на сайте/)).closest("section")!;
    expect([...box.querySelectorAll("dt, dd")].map((e) => e.textContent)).toEqual(
      ["Запустили проверку", "14", "Проверили сайтов", "9", "Увидели отчет", "8", "Оставили контакт", "3"]);
    expect([...box.querySelectorAll("li")].map((e) => e.textContent)).toEqual(["tihij.ruСегодня · Продвижение B2B", "zakryt.ruВчера, отчета не увидели"]);
  });
  it("пробная заявка помечена в списке и в карточке, страница названа словами", async () => {
    await openCard({}, lead("a", { test: true, page: "Продвижение B2B" }));
    expect(screen.getByText("Тест")).toBeTruthy();
    expect(screen.getByText(/в воронку не входит/i)).toBeTruthy();
    expect(screen.getByText(/С сайта .* · Продвижение B2B/)).toBeTruthy();
  });
  it("в списке у пробной заявки «Тест», у обычной нет", async () => {
    open({ getSales: vi.fn().mockResolvedValue(index([lead("a", { test: true, page: "SEO под ключ" }), lead("b")])) });
    const rows = within(await screen.findByRole("list", { name: "Заявки" })).getAllByRole("listitem");
    expect(rows.map((row) => [!!within(row).queryByText("Тест"), !!within(row).queryByText("SEO под ключ")])).toEqual([[true, true], [false, false]]);
  });
  it("с сайта никто не проверял: вместо нулей слова", async () => {
    open({ getSales: vi.fn().mockResolvedValue(index([], { site: { days: 28, runs: 0, checked: 0, shown: 0, leads: 0, without: [] } })) });
    expect(await screen.findByText("Сайты пока не проверяли.")).toBeTruthy();
    expect(screen.queryByText("Увидели отчет")).toBeNull();
  });
  it("истекшую заявку не взять и контакт не показать", async () => {
    open({ getSales: vi.fn().mockResolvedValue(index([lead("a", { status: "new", expires_at: "2000-01-01T00:00:00Z" })])) });
    expect(await screen.findByText("Срок хранения вышел")).toBeTruthy();
    expect(screen.queryByText("Взять в работу")).toBeNull();
    expect(screen.queryByText("Показать контакт")).toBeNull();
  });
});

describe("«Продажи»: карточка заявки", () => {
  it("открывается по адресу, «Назад» браузера возвращает к той же строке; без записи список не перечитывается", async () => {
    const { router, getSales } = await openCard({});
    expect(router.state.location.search).toBe("?lead=a");
    expect(document.activeElement?.textContent).toBe("a.example");
    await act(async () => { await router.navigate(-1); });
    expect(document.activeElement).toBe(button("a.example"));
    expect(getSales).toHaveBeenCalledTimes(1);
  });

  it("перезагрузка с открытой карточкой ее возвращает, чужой номер в адресе открывает список", async () => {
    open({ getSales: vi.fn().mockResolvedValue(index([lead("a")])), getSale: vi.fn().mockResolvedValue(detail()) }, "/admin/leads?lead=a");
    expect(await screen.findByRole("heading", { level: 1, name: "a.example" })).toBeTruthy();
  });
  it("чужой номер в адресе открывает список", async () => {
    const router = open({ getSales: vi.fn().mockResolvedValue(index([lead("a")])) }, "/admin/leads?lead=zzz");
    await screen.findByText("a.example");
    await waitFor(() => expect(router.state.location.search).toBe(""));
  });

  it("срок, шаг и ответственный сохраняются вместе; карточка остается открытой, список обновится при выходе", async () => {
    const recordSale = vi.fn().mockResolvedValue(detail({ events: [event({ revision: "13", next_on: "2026-12-15", step: "Позвонить", owner_id: "second" })] }));
    const { getSales } = await openCard({ recordSale });
    await screen.findByText("Что дальше");
    expect(button("Сохранить").disabled).toBe(true); // менять нечего
    type("Когда связаться", "2026-12-15");
    type("Следующий шаг", "  Позвонить ");
    type("Ответственный", "second");
    fireEvent.click(button("Сохранить"));
    await waitFor(() => expect(recordSale.mock.calls).toEqual([["a", {
      kind: "plan", expected_lead_at: leadAt, revision: "12", owner_id: "second", next_on: "2026-12-15", step: "Позвонить",
    }]]));
    await screen.findByText(/Ответственный: Кирилл · Связаться 15\.12\.2026 · Позвонить/);
    expect(button("Сохранить").disabled).toBe(true);
    expect(getSales).toHaveBeenCalledTimes(1);
    fireEvent.click(button("← Все заявки"));
    await waitFor(() => expect(getSales).toHaveBeenCalledTimes(2));
  });

  it("меняют только результат: записанные срок и шаг уходят на сервер прежними, а не пустыми", async () => {
    const recordSale = vi.fn().mockResolvedValue(detail());
    await openCard({ recordSale, getSale: vi.fn().mockResolvedValue(detail({ events: [event({ next_on: "2026-12-20", step: "Уточнить", owner_id: null })] })) });
    await screen.findByText("Что дальше");
    expect((screen.getByLabelText("Ответственный") as HTMLSelectElement).selectedOptions[0].textContent).toBe("Без ответственного");
    type("Результат общения", "interested");
    fireEvent.click(button("Сохранить"));
    await waitFor(() => expect(recordSale).toHaveBeenCalledWith("a", {
      kind: "contact", expected_lead_at: leadAt, revision: "12", owner_id: "me", next_on: "2026-12-20", step: "Уточнить", result: "interested", reason: null,
    }));
  });

  it("звонок требует даты, отказ требует причину и снимает срок и шаг", async () => {
    const recordSale = vi.fn().mockResolvedValue(detail({ status: "done", events: [event({ revision: "13", kind: "contact", result: "declined", reason: "budget" })] }));
    await openCard({ recordSale, getSale: vi.fn().mockResolvedValue(detail({ events: [event({ step: "Уточнить" })] })) });
    await screen.findByText("Что дальше");
    type("Результат общения", "callback");
    expect(field("Когда связаться").required).toBe(true);
    expect(button("Отметить обработанной").disabled).toBe(true);
    fireEvent.click(button("Сохранить"));
    type("Результат общения", "declined");
    expect(screen.queryByLabelText("Следующий шаг")).toBeNull();
    fireEvent.click(button("Записать отказ"));
    expect(recordSale).not.toHaveBeenCalled(); // поля обязательны
    type("Причина отказа", "budget");
    fireEvent.click(button("Записать отказ"));
    await waitFor(() => expect(recordSale.mock.calls).toEqual([["a", {
      kind: "contact", expected_lead_at: leadAt, revision: "12", owner_id: "me", next_on: null, step: null, result: "declined", reason: "budget",
    }]]));
    expect(await screen.findByText("Вернуть в работу")).toBeTruthy();
    expect(screen.queryByText("Что дальше")).toBeNull();
  });

  it("«Отметить обработанной» сначала записывает выбранный результат; если запись не прошла, заявку не закрывает", async () => {
    const recordSale = vi.fn().mockRejectedValueOnce(changed("bad_next_date", 422)).mockResolvedValue(detail({ events: [event({ revision: "13", kind: "contact", result: "report_sent" })] }));
    const set = vi.fn().mockResolvedValue(lead("a", { status: "done" }));
    await openCard({ recordSale, setAuditLeadStatus: set });
    await screen.findByText("Что дальше");
    type("Результат общения", "report_sent");
    fireEvent.click(button("Отметить обработанной"));
    await screen.findByText(/Дата: от сегодняшнего дня/);
    expect(set).not.toHaveBeenCalled();
    expect(field("Результат общения").value).toBe("report_sent");
    fireEvent.click(button("Отметить обработанной"));
    await waitFor(() => expect(set.mock.calls).toEqual([["a", "done", leadAt]]));
    expect(recordSale).toHaveBeenLastCalledWith("a", expect.objectContaining({ kind: "contact", result: "report_sent" }));
  });

  it("переговоры изменил коллега: берем свежее, набранное остается, повтор уходит с новой версией", async () => {
    const getSale = vi.fn().mockResolvedValueOnce(detail()).mockResolvedValue(detail({ events: [event({ revision: "99", owner_id: "second" })] }));
    const recordSale = vi.fn().mockRejectedValueOnce(changed("stale_sale")).mockResolvedValue(detail());
    await openCard({ getSale, recordSale });
    await screen.findByText("Что дальше");
    type("Следующий шаг", "Мой текст");
    type("Новая заметка", "Моя заметка");
    fireEvent.click(button("Сохранить"));
    await screen.findByText(/только что изменил другой сотрудник/);
    await waitFor(() => expect(field("Ответственный").value).toBe("second"));
    expect(field("Следующий шаг").value).toBe("Мой текст");
    expect(field("Новая заметка").value).toBe("Моя заметка");
    expect(recordSale).toHaveBeenCalledTimes(1);
    fireEvent.click(button("Сохранить"));
    await waitFor(() => expect(recordSale).toHaveBeenLastCalledWith("a", expect.objectContaining({ revision: "99", owner_id: "second", step: "Мой текст" })));
  });

  it.each([["lead_changed", 409], ["not_found", 404]] as const)("заявка уже не та (%s): карточка закрыта, действие не повторяется", async (code, status) => {
    const getSales = vi.fn().mockResolvedValueOnce(index([lead("a")])).mockResolvedValue(index([lead("fresh")]));
    const recordSale = vi.fn().mockRejectedValue(changed(code, status));
    const reveal = vi.fn().mockResolvedValue({ id: "a", kind: "phone", value: "+79990000000" });
    const { router } = await openCard({ getSales, recordSale, revealAuditLead: reveal });
    fireEvent.click(screen.getByText("Показать контакт"));
    await screen.findByTestId("contact-value");
    await screen.findByText("Что дальше");
    type("Следующий шаг", "Текст");
    fireEvent.click(button("Сохранить"));
    await screen.findByText("fresh.example");
    expect(screen.getByText(/Действие отменено/)).toBeTruthy();
    expect(screen.queryByTestId("contact-value")).toBeNull();
    expect(recordSale).toHaveBeenCalledTimes(1);
    expect(router.state.location.search).toBe("");
  });

  it("новое обращение с тем же номером: чужую историю не показываем", async () => {
    await openCard({ getSale: vi.fn().mockResolvedValue(detail({ lead_at: "2026-12-11T00:00:00Z", notes: [] })) });
    await screen.findByText(/Действие отменено/);
    expect(screen.queryByText("Заметки и история")).toBeNull();
  });

  it("отзыв права посреди работы закрывает карточку и контакт без вопроса о тексте", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    await openCard({ saveSaleNote: vi.fn().mockRejectedValue(changed("section_closed", 403)) });
    await screen.findByText("Что дальше");
    type("Новая заметка", "Текст");
    fireEvent.click(button("Добавить заметку"));
    expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
    expect(screen.queryByText("a.example")).toBeNull();
    expect(confirm).not.toHaveBeenCalled();
  });

  it("несохраненный текст: кнопка, «Назад» браузера и закрытие вкладки спрашивают; отказ оставляет текст", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const { router } = await openCard({});
    await screen.findByText("Что дальше");
    expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
    type("Новая заметка", "Важное");
    expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(false);
    fireEvent.click(button("← Все заявки"));
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
    await act(async () => { await router.navigate("/admin/leads"); });
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(2));
    expect(field("Новая заметка").value).toBe("Важное");
    expect(router.state.location.search).toBe("?lead=a");
    confirm.mockReturnValue(true);
    fireEvent.click(button("← Все заявки"));
    expect(await screen.findByText("Продажи")).toBeTruthy();
    expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
  });

  it("черновик предложения защищен при выходе и при закрытии предложения", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    await openCard({
      listAuditProposals: vi.fn().mockResolvedValue({
        enabled: true, lead_at: leadAt, items: [], source: { site: "a.example", checked_at: null, page_sample: null, limits: [], findings: [] },
      }),
    });
    fireEvent.click(button("Коммерческое предложение"));
    fireEvent.change(await screen.findByLabelText("Главный вывод"), { target: { value: "Рабочий текст" } });
    fireEvent.click(button("← Все заявки"));
    fireEvent.click(button("Коммерческое предложение"));
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(2));
    expect(field("Главный вывод").value).toBe("Рабочий текст");
  });

  it("заметки: добавить, изменить и удалить свою; у чужой только «Копировать»; сбой не стирает текст", async () => {
    const mine = { id: "n1", author_id: "me", at: "2026-12-11T10:00:00Z", edited_at: null, text: "Моя заметка", mine: true };
    const other = { id: "n2", author_id: "second", at: "2026-12-11T09:00:00Z", edited_at: null, text: "Чужая заметка", mine: false };
    const save = vi.fn().mockRejectedValueOnce(changed("network", 0)).mockResolvedValue(detail({ notes: [mine, other] }));
    await openCard({ saveSaleNote: save, getSale: vi.fn().mockResolvedValue(detail({ notes: [other] })) });
    await screen.findByText("Чужая заметка");
    expect(screen.queryByText("Изменить")).toBeNull();
    type("Новая заметка", " Моя заметка ");
    fireEvent.click(button("Добавить заметку"));
    await screen.findByText(/Нет связи с сервером/);
    expect(field("Новая заметка").value).toBe(" Моя заметка ");
    fireEvent.click(button("Добавить заметку"));
    fireEvent.click(await screen.findByText("Изменить"));
    expect(field("Новая заметка").value).toBe("");
    expect(save).toHaveBeenLastCalledWith("a", leadAt, "Моя заметка", undefined);
    const edit = screen.getByLabelText("Текст заметки");
    fireEvent.change(edit, { target: { value: "Исправлено" } });
    fireEvent.click(within(edit.closest("form") as HTMLElement).getByText("Сохранить"));
    await waitFor(() => expect(save).toHaveBeenLastCalledWith("a", leadAt, "Исправлено", "n1"));
    fireEvent.click(await screen.findByText("Удалить"));
    expect(save).toHaveBeenCalledTimes(3);
    fireEvent.click(screen.getByText("Да, удалить"));
    await waitFor(() => expect(save).toHaveBeenLastCalledWith("a", leadAt, null, "n1"));
  });

  it("новую заявку берут в работу из карточки, потом открываются шаг и заметки", async () => {
    const getSale = vi.fn().mockResolvedValue(detail());
    const set = vi.fn().mockResolvedValue(lead("a"));
    await openCard({ getSale, setAuditLeadStatus: set }, lead("a", { status: "new" }));
    expect(getSale).not.toHaveBeenCalled();
    expect(screen.queryByText("Полный отчет")).toBeNull();
    fireEvent.click(button("Взять в работу"));
    expect(await screen.findByText("Что дальше")).toBeTruthy();
    expect(set).toHaveBeenCalledWith("a", "in_work", leadAt);
    expect(getSale).toHaveBeenCalledTimes(1);
  });

  it("«Вернуть в работу» снова открывает форму", async () => {
    const recordSale = vi.fn().mockResolvedValue(detail({ events: [event({ revision: "13", kind: "start" }), event()] }));
    await openCard({ recordSale, getSale: vi.fn().mockResolvedValue(detail({ status: "done" })) }, lead("a", { status: "done" }));
    fireEvent.click(await screen.findByText("Вернуть в работу"));
    expect(await screen.findByText("Что дальше")).toBeTruthy();
    expect(recordSale).toHaveBeenCalledWith("a", { kind: "reopen", expected_lead_at: leadAt, revision: "12" });
  });

  it("один полный отчет: скачивание файла, статус и контакт не трогает", async () => {
    const pdf = new Blob(["%PDF"], { type: "application/pdf" });
    const getPdf = vi.fn().mockResolvedValue(pdf);
    await openCard({ getAuditLeadPdf: getPdf });
    fireEvent.click(button("Полный отчет"));
    await waitFor(() => expect(saveBlob).toHaveBeenCalledWith(pdf, "echo-ai-audit-a.example.pdf"));
    expect(getPdf.mock.calls).toEqual([["a", leadAt]]);
  });

  it("сайт не открылся: внесенную вручную проверяют еще раз и ждут отчет, у заявки с сайта повтора нет", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const manual = lead("a", { consent_version: "manual", contact_kind: "telegram", site_status: "unavailable", can_recheck: true });
    const getSales = vi.fn().mockResolvedValue(index([manual]));
    const recheck = vi.fn().mockResolvedValue({ ...manual, report_status: "queued", site_status: null, can_recheck: false });
    await openCard({ getSales, recheckLead: recheck }, manual);
    expect(screen.getByText("Сайт не открылся, отчета нет.")).toBeTruthy();
    fireEvent.click(button("Проверить еще раз"));
    await screen.findByText(/Проверяем сайт/);
    await screen.findByText("Что дальше");
    type("Следующий шаг", "Черновик");
    getSales.mockResolvedValue(index([{ ...manual, site_status: "ok", can_recheck: false }]));
    await act(async () => { await vi.advanceTimersByTimeAsync(5100); });
    expect(await screen.findByText("Полный отчет")).toBeTruthy();
    expect(getSales).toHaveBeenLastCalledWith({ q: "a.example" });
    expect(field("Следующий шаг").value).toBe("Черновик");
  });
  it("страницы сайта в отчет не вошли: отчет отдаем, повтор предлагаем", async () => {
    await openCard({}, lead("a", { consent_version: "manual", can_recheck: true }));
    expect(screen.getByText("Полный отчет")).toBeTruthy();
    expect(screen.getByText(/В отчет не вошли страницы сайта\. Новая проверка заменит/)).toBeTruthy();
    expect(screen.getByText("Проверить еще раз")).toBeTruthy();
  });
  it("у заявки с сайта без отчета повтора нет", async () => {
    await openCard({}, lead("a", { report_status: "failed" }));
    expect(screen.getByText(/Проверка сайта не прошла/)).toBeTruthy();
    expect(screen.queryByText("Проверить еще раз")).toBeNull();
  });

  it("заявка с Telegram по прежней форме: контакт, этап и удаление, без запроса переговоров", async () => {
    const getSale = vi.fn();
    const set = vi.fn().mockResolvedValue(lead("a", { contact_kind: "telegram", status: "done" }));
    await openCard({ getSale, setAuditLeadStatus: set }, lead("a", { contact_kind: "telegram" }));
    expect(screen.getByText(/по прежней форме/)).toBeTruthy();
    fireEvent.click(button("Отметить обработанной"));
    await waitFor(() => expect(set).toHaveBeenCalledWith("a", "done", leadAt));
    expect(getSale).not.toHaveBeenCalled();
    expect(screen.queryByText("Полный отчет")).toBeNull();
  });

  it("заявку с Telegram по новому согласию ведут как телефонную", async () => {
    await openCard({ getSale: vi.fn().mockResolvedValue(detail()) }, lead("a", { contact_kind: "telegram", consent_version: "2026-12-28" }));
    expect(await screen.findByText("Полный отчет")).toBeTruthy();
    expect(screen.queryByText(/по прежней форме/)).toBeNull();
  });

  it("контакт в карточке: Telegram открывается ссылкой, телефон звонком", async () => {
    await openCard({ revealAuditLead: vi.fn().mockResolvedValue({ id: "a", kind: "telegram", value: "@demo_name" }) },
      lead("a", { contact_kind: "telegram", consent_version: "manual" }));
    fireEvent.click(screen.getByText("Показать контакт"));
    expect((await screen.findByRole("link", { name: "Написать в Telegram" })).getAttribute("href")).toBe("https://t.me/demo_name");
    fireEvent.click(screen.getByText("Скрыть"));
    expect(screen.queryByTestId("contact-value")).toBeNull();
  });

  it("связь с клиентом только по выбору сотрудника, даже при том же сайте; снимается отдельно", async () => {
    const linked = detail({ can_link: true, project_id: "p1", projects: [], events: [event({ revision: "13", kind: "link" })] });
    const recordSale = vi.fn().mockResolvedValue(linked);
    await openCard({ recordSale, getSale: vi.fn().mockResolvedValue(detail({ can_link: true, projects: [{ id: "p1", domain: "a.example" }] })) });
    await screen.findByText("Клиент");
    expect(screen.getByRole("link", { name: "Добавить нового" }).getAttribute("href")).toMatch(/^\/admin\/clients\?add=1&sale=[^&]+$/); // только номер заявки, без сайта и контакта
    expect(button("Связать").disabled).toBe(true);
    type("Клиент из списка", "p1");
    fireEvent.click(button("Связать"));
    expect((await screen.findByRole("link", { name: "Открыть карточку клиента" })).getAttribute("href")).toBe("/admin/clients/p1");
    expect(recordSale).toHaveBeenCalledWith("a", { kind: "link", project_id: "p1", expected_lead_at: leadAt, revision: "12" });
    fireEvent.click(button("Убрать связь"));
    await waitFor(() => expect(recordSale).toHaveBeenLastCalledWith("a", { kind: "unlink", expected_lead_at: leadAt, revision: "13" }));
  });

  it("удаление просит подтверждение и возвращает к списку", async () => {
    const erase = vi.fn().mockResolvedValue({ erased: 1, unreadable: 0, incomplete: false, working_days: 0, overdue: false });
    const getSales = vi.fn().mockResolvedValueOnce(index([lead("a")])).mockResolvedValue(index([]));
    await openCard({ getSales, eraseAuditLead: erase });
    fireEvent.click(button("Удалить заявку"));
    expect(erase).not.toHaveBeenCalled();
    fireEvent.click(button("Да, удалить"));
    expect(await screen.findByText("Заявка a.example удалена.")).toBeTruthy();
    expect(erase).toHaveBeenCalledWith("a", { reason: "revocation" }, leadAt);
    expect(await screen.findByText(/Заявок пока нет/)).toBeTruthy();
  });
});

describe("«Продажи»: заявка вручную и настройки", () => {
  const fill = (contact: string) => {
    fireEvent.click(button("Добавить заявку"));
    type("Сайт", " a.example ");
    type("Телефон или @имя в Telegram", contact);
    type("Откуда пришла", "referral");
  };
  it("без отметки «обратился сам» не отправляется; после ответа открывается карточка", async () => {
    const added = lead("n", { consent_version: "manual", report_status: "queued", site_status: null });
    const addLead = vi.fn().mockResolvedValue(added);
    const getSales = vi.fn().mockResolvedValue(index([lead("b")]));
    open({ getSales, addLead, getSale: vi.fn().mockResolvedValue(detail()) });
    await screen.findByText("b.example");
    fill("@demo_name");
    const send = within(screen.getByRole("region", { name: "Новая заявка" })).getByRole("button", { name: "Добавить заявку" });
    fireEvent.click(send);
    expect(addLead).not.toHaveBeenCalled();
    fireEvent.click(screen.getByLabelText("Человек обратился сам и ждет ответа"));
    fireEvent.click(send);
    expect(await screen.findByRole("heading", { level: 1, name: "n.example" })).toBeTruthy();
    expect(addLead.mock.calls).toEqual([[{ site: "a.example", contact_kind: "telegram", contact: "@demo_name", source: "referral", asked: true }]]);
    fireEvent.click(button("← Все заявки"));
    await waitFor(() => expect(getSales).toHaveBeenCalledTimes(2));
  });

  it("«В заявки» из аудита: форма открыта с сайтом, адрес чистый, без набранного текста уход не спрашивает", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const router = open({ getSales: vi.fn().mockResolvedValue(index([lead("b")])) }, "/admin/leads?add=shop.example");
    await waitFor(() => expect(field("Сайт").value).toBe("shop.example"));
    expect(router.state.location.search).toBe("");
    expect(router.state.historyAction).toBe("REPLACE"); // «Назад» форму снова не открывает
    type("Телефон или @имя в Telegram", "@demo_name");
    fireEvent.click(screen.getByText("Меню: клиенты"));
    expect(confirm).toHaveBeenCalledTimes(1);
    type("Телефон или @имя в Telegram", "");
    fireEvent.click(screen.getByText("Меню: клиенты"));
    expect(await screen.findByText("Другой экран")).toBeTruthy();
    expect(confirm).toHaveBeenCalledTimes(1);
  });

  it("такая заявка уже есть: форма цела, «Найти» ищет ее по сайту", async () => {
    const getSales = vi.fn().mockResolvedValue(index([lead("b")]));
    open({ getSales, addLead: vi.fn().mockRejectedValue(changed("lead_exists")) });
    await screen.findByText("b.example");
    fill("+7 999 000-00-00");
    fireEvent.click(screen.getByLabelText("Человек обратился сам и ждет ответа"));
    fireEvent.click(within(screen.getByRole("region", { name: "Новая заявка" })).getByRole("button", { name: "Добавить заявку" }));
    fireEvent.click(await screen.findByRole("button", { name: "Найти" }));
    await waitFor(() => expect(getSales).toHaveBeenLastCalledWith({ q: "a.example", before: undefined }));
    expect(field("Поиск заявок").value).toBe("a.example");
  });

  it("настройки: отзыв согласия и сбор контактов, после удаления список перечитывается", async () => {
    const getSales = vi.fn().mockResolvedValue(index([lead("a")]));
    const byContact = vi.fn().mockResolvedValue({ erased: 1, unreadable: 0, incomplete: false, working_days: 0, overdue: false });
    open({
      getSales, eraseAuditLeadsByContact: byContact, getAuditConsent: vi.fn().mockResolvedValue({
        enabled: false, version: null, source: "none", key_ready: true, retention_days: 365, retention_last_run: null, retention_fresh: true, env_ignored: false,
        checklist: [], counts: { new: 0, in_work: 0, done: 0, total: 0 }, fresh_until: null, can_edit: false,
      }),
    });
    fireEvent.click(await screen.findByText("Настройки и отзыв согласия"));
    expect(await screen.findByText("Сбор контактов")).toBeTruthy();
    fireEvent.click(screen.getByText("Отзыв согласия"));
    type("Контакт", "@demo");
    fireEvent.click(button("Найти и удалить"));
    fireEvent.click(button("Да, удалить"));
    await screen.findByText(/Удалено заявок: 1/);
    await waitFor(() => expect(getSales).toHaveBeenCalledTimes(2));
    fireEvent.click(button("← Все заявки"));
    expect(await screen.findByText("a.example")).toBeTruthy();
  });
});

describe("«Продажи»: отписка по письму человека", () => {
  it("отписывает почту, говорит итог словами, отказ оставляет введенное", async () => {
    const stop = vi.fn().mockRejectedValueOnce(new ApiRequestError("bad_contact", 422))
      .mockResolvedValueOnce({ stopped: 2, unreadable: 0 }).mockRejectedValueOnce(new ApiRequestError("internal", 500))
      .mockResolvedValueOnce({ stopped: 0, unreadable: 1 });
    open({
      getSales: vi.fn().mockResolvedValue(index([lead("a")])), stopAuditLeadMail: stop,
      getAuditConsent: vi.fn().mockRejectedValue(new ApiRequestError("internal", 500)),
    });
    fireEvent.click(await screen.findByText("Настройки и отзыв согласия"));
    fireEvent.click(screen.getByText("Отписка от писем"));
    type("Почта человека", " a@b ");
    fireEvent.click(button("Отписать"));
    expect(await screen.findByText(/нужен адрес вида/)).toBeTruthy();
    expect((screen.getByLabelText("Почта человека") as HTMLInputElement).value).toBe(" a@b ");
    type("Почта человека", "ivan@example.ru");
    fireEvent.click(button("Отписать"));
    expect(await screen.findByText(/на ivan@example.ru больше не придут. Заявки остались/)).toBeTruthy();
    expect(stop).toHaveBeenLastCalledWith("ivan@example.ru");
    type("Почта человека", "other@example.ru");
    fireEvent.click(button("Отписать"));
    await waitFor(() => expect(stop).toHaveBeenCalledTimes(3));
    await waitFor(() => expect((button("Отписать") as HTMLButtonElement).disabled).toBe(false));
    expect(screen.queryByText(/больше не придут/)).toBeNull(); // прежнее «Готово» рядом с отказом не остается
    fireEvent.click(button("Отписать"));
    expect(await screen.findByText(/other@example.ru не нашли, выключать нечего.*Не удалось проверить заявок: 1/)).toBeTruthy();
  });
});

describe("«Продажи»: правила и тексты", () => {
  it("вид контакта, день словами, отбор и доступность переговоров", () => {
    expect([contactKind("+7 (999) 000-00-00"), contactKind("@demo"), contactKind("t.me/demo"), contactKind("demo_1")]).toEqual(["phone", "telegram", "telegram", "telegram"]);
    expect(["2026-12-31", "2027-01-01", "2027-01-02", "2027-01-05"].map((day) => dayText(day, "2027-01-01"))).toEqual(["Вчера", "Сегодня", "Завтра", "05.01.2027"]);
    expect([filterQuery("", "me"), filterQuery("owner:me", "u1"), filterQuery("owner:me", null), filterQuery("due:now", "u1")]).toEqual([{}, { owner: "u1" }, {}, { due: "now" }]);
    expect(hasTalks(lead("a", { status: "new" }))).toBe(false);
    expect(hasTalks(lead("a", { contact_kind: "telegram" }))).toBe(false);
    expect(hasTalks(lead("a", { contact_kind: "telegram", consent_version: "manual" }))).toBe(true);
    expect(hasTalks(lead("a", { expires_at: "2000-01-01T00:00:00Z" }))).toBe(false);
  });
  it("история: первое взятие, возврат, ручная заявка, снятый план", () => {
    const who = { me: "me", names };
    const list = [event({ kind: "plan" }), event({ kind: "start" }), event({ kind: "finish" }), event({ kind: "contact", result: "declined", reason: "timing" }), event({ kind: "start", source: "call" })];
    expect(list.map((_, at) => eventText(list, at, who))).toEqual([
      "Срок и следующий шаг сняты", "Возвращена в работу", "Отмечена обработанной", "Отказ · Не подходит срок", "Заявка внесена вручную · Позвонил",
    ]);
    expect(eventText([event({ kind: "start" })], 0, who)).toBe("Взята в работу");
    expect(eventText([event({ owner_id: "gone" })], 0, who)).toBe("Ответственный: Сотрудник");
  });
});
