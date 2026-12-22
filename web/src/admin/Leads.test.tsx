import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { createHttpApi, normalizeAuditConsent, normalizeAuditLeadPage, normalizeLeadContact } from "../api/client";
import { ApiRequestError, type Api, type AuditConsent, type AuditLead, type AuditLeadPage } from "../api/types";
import Leads from "./Leads";
import { saveBlob } from "./ledgerModel";
import { daysLeft, leadErrorText, nextStatus, todayIso } from "./leadsModel";

vi.mock("./ledgerModel", () => ({ saveBlob: vi.fn() }));

const leadAt = "2026-12-10T12:20:00.123456+03:00";
const lead = (id: string, over: Partial<AuditLead> = {}): AuditLead => ({
  id,
  domain: `${id}.example`,
  lead_at: leadAt,
  expires_at: new Date(Date.now() + 86_400_000).toISOString(),
  status: "new",
  contact_kind: "telegram",
  contact_masked: "@iv***",
  contact_readable: true,
  consent_version: "2026-12-10",
  report_status: "done",
  checked_at: "2026-12-10T09:15:00Z",
  claimed: false,
  ...over,
});
const counts = { new: 1, in_work: 0, done: 0, total: 1 };
const page = (items: AuditLead[], over: Partial<AuditLeadPage> = {}): AuditLeadPage => ({ items, next_before: null, counts, retention_days: 365, revoke_working_days: 10, ...over });
const consent = (over: Partial<AuditConsent> = {}): AuditConsent => ({
  enabled: false,
  version: null,
  source: "none",
  key_ready: true,
  retention_days: 365,
  retention_last_run: "2026-12-11T01:20:00Z",
  retention_fresh: true,
  env_ignored: false,
  checklist: [
    { key: "a", text: "Первое условие" },
    { key: "b", text: "Второе условие" },
  ],
  counts,
  fresh_until: new Date(Date.now() + 5 * 60_000).toISOString(),
  can_edit: true,
  ...over,
});

afterEach(() => sessionStorage.removeItem("echo.admin.leads.view"));

function open(api: Partial<Api>) {
  return render(
    <ApiProvider api={api as Api}>
      <MemoryRouter>
        <Leads />
      </MemoryRouter>
    </ApiProvider>,
  );
}

describe("Заявки аудита", () => {
  it("список показывает замаскированный контакт и не показывает значение без нажатия", async () => {
    open({ listAuditLeads: vi.fn().mockResolvedValue(page([lead("a")])), getAuditConsent: vi.fn().mockResolvedValue(consent()) });
    expect(await screen.findByText("@iv***")).toBeTruthy();
    expect(screen.queryByTestId("contact-value")).toBeNull();
    expect(screen.getByText("Всего 1: новых 1, в работе 0, обработанных 0")).toBeTruthy();
  });

  it("«Показать контакт» запрашивает значение у сервера и скрывает его по кнопке", async () => {
    const reveal = vi.fn().mockResolvedValue({ id: "a", kind: "telegram", value: "@ivan_seo" });
    open({ listAuditLeads: vi.fn().mockResolvedValue(page([lead("a")])), getAuditConsent: vi.fn().mockResolvedValue(consent()), revealAuditLead: reveal });
    fireEvent.click(await screen.findByText("Показать контакт"));
    expect((await screen.findByTestId("contact-value")).textContent).toBe("@ivan_seo");
    expect(reveal).toHaveBeenCalledWith("a", leadAt);
    fireEvent.click(screen.getByText("Скрыть"));
    expect(screen.queryByTestId("contact-value")).toBeNull();
    expect(screen.getByText("@iv***")).toBeTruthy();
  });

  it("смена фильтра сбрасывает показанные контакты", async () => {
    const list = vi.fn().mockResolvedValue(page([lead("a")]));
    open({ listAuditLeads: list, getAuditConsent: vi.fn().mockResolvedValue(consent()), revealAuditLead: vi.fn().mockResolvedValue({ id: "a", kind: "telegram", value: "@ivan_seo" }) });
    fireEvent.click(await screen.findByText("Показать контакт"));
    await screen.findByTestId("contact-value");
    fireEvent.change(screen.getByLabelText("Показать"), { target: { value: "in_work" } });
    await waitFor(() => expect(list).toHaveBeenLastCalledWith({ status: "in_work", before: undefined }));
    await waitFor(() => expect(screen.queryByTestId("contact-value")).toBeNull());
  });

  it("запоминает только вид доски при повторном входе в раздел и запрашивает актуальные заявки", async () => {
    const list = vi.fn().mockResolvedValueOnce(page([lead("first")])).mockResolvedValueOnce(page([lead("second")]));
    const api = { listAuditLeads: list, getAuditConsent: vi.fn().mockResolvedValue(consent()) };
    const first = open(api);
    fireEvent.click(await screen.findByText("Доска"));
    expect(screen.getByRole("article", { name: "first.example" })).toBeTruthy();
    first.unmount();
    open(api);
    expect(await screen.findByRole("article", { name: "second.example" })).toBeTruthy();
    expect(screen.queryByText("first.example")).toBeNull();
    expect(sessionStorage.getItem("echo.admin.leads.view")).toBe("board");
  });

  it("восстанавливает фильтр списка при возврате с доски и не смешивает две выдачи", async () => {
    const list = vi.fn().mockImplementation(({ status }: { status?: AuditLead["status"] }) =>
      Promise.resolve(page([status ? lead("in-work", { status }) : lead("all")])));
    open({ listAuditLeads: list, getAuditConsent: vi.fn().mockResolvedValue(consent()) });
    fireEvent.change(await screen.findByLabelText("Показать"), { target: { value: "in_work" } });
    await screen.findByText("in-work.example");
    fireEvent.click(screen.getByText("Доска"));
    await screen.findByRole("article", { name: "all.example" });
    fireEvent.click(screen.getByText("Список"));
    await screen.findByText("in-work.example");
    expect((screen.getByLabelText("Показать") as HTMLSelectElement).value).toBe("in_work");
    expect(screen.queryByText("all.example")).toBeNull();
  });

  it("поздний ответ с контактом не раскрывает его после смены вкладки и возвращения", async () => {
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => { finish = resolve; });
    const reveal = vi.fn(async () => {
      await pending;
      return { id: "a", kind: "telegram", value: "@old_contact" };
    });
    open({ listAuditLeads: vi.fn().mockResolvedValue(page([lead("a")])), getAuditConsent: vi.fn().mockResolvedValue(consent()), revealAuditLead: reveal });
    fireEvent.click(await screen.findByText("Показать контакт"));
    fireEvent.click(screen.getByRole("tab", { name: "Настройки" }));
    expect(screen.getByText("Как поступает заявка")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Заявки" }));
    await act(async () => { finish(); await pending; });
    expect(screen.queryByTestId("contact-value")).toBeNull();
    expect(await screen.findByText("@iv***")).toBeTruthy();
    expect(reveal).toHaveBeenCalledTimes(1);
  });

  it("не возвращает старую страницу после смены сеанса", async () => {
    let finish!: (value: AuditLeadPage) => void;
    const pending = new Promise<AuditLeadPage>((resolve) => { finish = resolve; });
    const list = vi.fn().mockReturnValue(pending);
    const old = open({ listAuditLeads: list, getAuditConsent: vi.fn().mockResolvedValue(consent()) });
    await waitFor(() => expect(list).toHaveBeenCalled());
    const api: Partial<Api> = {
      listAuditLeads: vi.fn().mockResolvedValue(page([lead("current")])),
      getAuditConsent: vi.fn().mockResolvedValue(consent({ can_edit: false })),
    };
    old.rerender(<ApiProvider api={api as Api}><MemoryRouter><Leads /></MemoryRouter></ApiProvider>);
    await screen.findByText("current.example");
    await act(async () => { finish(page([lead("previous")])); await pending; });
    expect(screen.queryByText("previous.example")).toBeNull();
    expect(screen.getByText("current.example")).toBeTruthy();
  });

  it("не объединяет страницы доски разных сотрудников при смене сеанса", async () => {
    const index = { enabled: true, today: "2026-12-11", staff: ["first", "second"], summaries: {} };
    const getSales = vi.fn()
      .mockResolvedValueOnce({ ...index, me: "first", page: page([lead("first")], { next_before: "more" }) })
      .mockResolvedValueOnce({ ...index, me: "second", page: page([lead("second")]) });
    open({ getSales, getAuditConsent: vi.fn().mockResolvedValue(consent()) });
    fireEvent.click(await screen.findByText("Доска"));
    expect(screen.getByRole("article", { name: "first.example" })).toBeTruthy();
    fireEvent.click(screen.getByText("Показать более старые"));
    await screen.findByText("Не удалось загрузить заявки");
    expect(screen.queryByText("first.example")).toBeNull();
    expect(screen.queryByText("second.example")).toBeNull();
  });

  it.each(["more", "status"])("при отзыве права во время операции %s закрывает все заявки и контакт", async (action) => {
    const denied = new ApiRequestError("section_closed", 403);
    open({
      listAuditLeads: vi.fn().mockResolvedValueOnce(page([lead("a")], { next_before: "more" })).mockRejectedValue(denied),
      getAuditConsent: vi.fn().mockResolvedValue(consent()),
      revealAuditLead: vi.fn().mockResolvedValue({ id: "a", kind: "telegram", value: "@test" }),
      setAuditLeadStatus: vi.fn().mockRejectedValue(denied),
    });
    fireEvent.click(await screen.findByText("Показать контакт"));
    await screen.findByTestId("contact-value");
    fireEvent.click(screen.getByText(action === "more" ? "Показать более старые" : "Взять в работу"));
    expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
    expect(screen.queryByText("a.example")).toBeNull();
    expect(screen.queryByTestId("contact-value")).toBeNull();
  });

  it("менеджер берет телефонную заявку и скачивает отчет без автоматического показа телефона или смены статуса", async () => {
    const phone = lead("a", { contact_kind: "phone", contact_masked: "+7********00" });
    const set = vi.fn().mockResolvedValue({ ...phone, status: "in_work" });
    const pdf = new Blob(["%PDF"], { type: "application/pdf" });
    const getPdf = vi.fn().mockResolvedValue(pdf);
    const reveal = vi.fn();
    open({
      listAuditLeads: vi.fn().mockResolvedValue(page([phone])),
      getAuditConsent: vi.fn().mockResolvedValue(consent({ can_edit: false })),
      setAuditLeadStatus: set, getAuditLeadPdf: getPdf, revealAuditLead: reveal,
    });
    const take = await screen.findByText("Взять в работу");
    expect(screen.queryByText("Скачать полный PDF")).toBeNull();
    fireEvent.click(take);
    fireEvent.click(await screen.findByText("Скачать полный PDF"));
    expect(await screen.findByText(/Отправьте файл вручную/)).toBeTruthy();
    expect(getPdf).toHaveBeenCalledWith("a", leadAt);
    expect(saveBlob).toHaveBeenCalledWith(pdf, "echo-ai-audit-a.example.pdf");
    expect(reveal).not.toHaveBeenCalled();
    expect(set.mock.calls).toEqual([["a", "in_work", leadAt]]);
    expect(screen.getByText("Всего 1: новых 0, в работе 1, обработанных 0")).toBeTruthy();
  });

  it("не предлагает скачивание для старой заявки Telegram, истекшей заявки или незавершенной проверки", async () => {
    const items = [
      lead("a", { status: "in_work" }),
      lead("b", { status: "in_work", contact_kind: "phone", expires_at: "2000-01-01T00:00:00Z" }),
      lead("c", { status: "in_work", contact_kind: "phone", report_status: "running" }),
    ];
    open({ listAuditLeads: vi.fn().mockResolvedValue(page(items)), getAuditConsent: vi.fn().mockResolvedValue(consent()) });
    await screen.findByText(/срок вышел/);
    expect(screen.queryByText("Скачать полный PDF")).toBeNull();
  });

  it("запрашивает PDF по идентификатору заявки с правами текущего пользователя и обрабатывает отзыв", async () => {
    const f = vi.fn().mockResolvedValueOnce(new Response("%PDF", { headers: { "Content-Type": "application/pdf" } }))
      .mockResolvedValueOnce(new Response('{"error":"not_found"}', { status: 404 }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect((await api.getAuditLeadPdf("a/b", leadAt)).type).toBe("application/pdf");
    expect(f.mock.calls[0][0]).toBe("https://api.test/api/admin/audit-leads/a%2Fb/pdf");
    expect(f.mock.calls[0][1]).toMatchObject({ method: "POST", credentials: "include" });
    expect(f.mock.calls[0][1].headers).toMatchObject({ Accept: "application/pdf, application/json", "Content-Type": "application/json" });
    expect(JSON.parse(f.mock.calls[0][1].body)).toEqual({ expected_lead_at: leadAt });
    await expect(api.getAuditLeadPdf("a/b", leadAt)).rejects.toMatchObject({ code: "not_found", status: 404 });
  });

  it("сверяет время заявки в теле всех четырех запросов без округления и передает конфликт вызывающему коду", async () => {
    const f = vi.fn().mockImplementation(async () => new Response('{"error":"lead_changed"}', { status: 409 }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    const changed = { code: "lead_changed", status: 409 };
    await expect(api.revealAuditLead("a", leadAt)).rejects.toMatchObject(changed);
    await expect(api.getAuditLeadPdf("a", leadAt)).rejects.toMatchObject(changed);
    await expect(api.setAuditLeadStatus("a", "done", leadAt)).rejects.toMatchObject(changed);
    await expect(api.eraseAuditLead("a", { reason: "revocation" }, leadAt)).rejects.toMatchObject(changed);
    expect(f.mock.calls.map(([url, init]) => [url, JSON.parse(init.body)])).toEqual([
      ["https://api.test/api/admin/audit-leads/a/contact", { expected_lead_at: leadAt }],
      ["https://api.test/api/admin/audit-leads/a/pdf", { expected_lead_at: leadAt }],
      ["https://api.test/api/admin/audit-leads/a/status", { expected_lead_at: leadAt, status: "done" }],
      ["https://api.test/api/admin/audit-leads/a/erase", { expected_lead_at: leadAt, reason: "revocation" }],
    ]);
  });

  it.each(["Показать контакт", "Скачать полный PDF", "Отметить обработанной", "Удалить"])(
    "после конфликта «%s» скрывает контакт и обновляет список без повторного действия", async (action) => {
      const current = lead("a", { status: "in_work", contact_kind: "phone", contact_masked: "+7********00" });
      const replacement = { ...current, lead_at: "2026-12-10T12:20:00.123457+03:00", contact_masked: "+7********11" };
      const list = vi.fn().mockResolvedValueOnce(page([current])).mockResolvedValue(page([replacement]));
      const conflict = vi.fn().mockRejectedValue(new ApiRequestError("lead_changed", 409));
      const reveal = vi.fn().mockResolvedValue({ id: "a", kind: "phone", value: "+79990000000" });
      open({
        getAuditConsent: vi.fn().mockResolvedValue(consent()), listAuditLeads: list,
        revealAuditLead: action === "Показать контакт" ? conflict : reveal, getAuditLeadPdf: conflict,
        setAuditLeadStatus: conflict, eraseAuditLead: conflict,
      });
      if (action !== "Показать контакт") {
        fireEvent.click(await screen.findByText("Показать контакт"));
        await screen.findByTestId("contact-value");
      }
      fireEvent.click(await screen.findByText(action));
      if (action === "Удалить") fireEvent.click(screen.getByText("Да, удалить"));
      expect(await screen.findByText(/Заявка изменилась/)).toBeTruthy();
      expect(screen.getByText("+7********11")).toBeTruthy();
      expect(screen.queryByTestId("contact-value")).toBeNull();
      expect(screen.queryByText("Да, удалить")).toBeNull();
      expect(conflict).toHaveBeenCalledTimes(1);
      expect(list).toHaveBeenCalledTimes(2);
    },
  );

  it.each(["lead_changed", "stale_sale", "not_found"])(
    "после ошибки переговоров %s закрывает открытый телефон и убирает прежнюю карточку", async (code) => {
      const current = lead("a", { status: "in_work", contact_kind: "phone", contact_masked: "+7********00" });
      const index = { enabled: true, today: "2026-12-11", staff: ["me"], me: "me", summaries: {} };
      const getSales = vi.fn().mockResolvedValueOnce({ ...index, page: page([current]) })
        .mockResolvedValue({ ...index, page: page([lead("fresh")]) });
      let fail!: (e: ApiRequestError) => void;
      const pending = new Promise<never>((_, reject) => { fail = reject; });
      open({
        getSales, getAuditConsent: vi.fn().mockResolvedValue(consent()), getSale: vi.fn().mockReturnValue(pending),
        revealAuditLead: vi.fn().mockResolvedValue({ id: "a", kind: "phone", value: "+79990000000" }),
      });
      fireEvent.click(await screen.findByText("Переговоры"));
      fireEvent.click(screen.getByText("Показать контакт"));
      await screen.findByTestId("contact-value");
      await act(async () => { fail(new ApiRequestError(code, code === "not_found" ? 404 : 409)); });
      await screen.findByText("fresh.example");
      expect(screen.queryByTestId("contact-value")).toBeNull();
      expect(screen.queryByText("a.example")).toBeNull();
      expect(screen.queryByText("Закрыть переговоры")).toBeNull();
    },
  );

  it("черновик предложения защищен при ручных переходах, но сразу закрывается при потере доступа", async () => {
    const current = lead("a", { status: "in_work", contact_kind: "phone", contact_masked: "+7********00" });
    const getSales = vi.fn().mockResolvedValue({
      enabled: true, today: "2026-12-11", staff: ["me"], me: "me", summaries: {}, page: page([current], { next_before: "more" }),
    });
    const recordSale = vi.fn();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    try {
      open({
        getSales, getAuditConsent: vi.fn().mockResolvedValue(consent()), recordSale,
        getSale: vi.fn().mockResolvedValue({ lead_at: leadAt, status: "in_work", can_link: false, events: [] }),
        listAuditProposals: vi.fn().mockResolvedValue({
          enabled: true, lead_at: leadAt, items: [],
          source: { site: current.domain, checked_at: null, page_sample: null, limits: [], findings: [] },
        }),
        revealAuditLead: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)),
      });
      fireEvent.click(await screen.findByText("Переговоры"));
      await screen.findByLabelText("Главный вывод");
      fireEvent.click(screen.getByText("Закрыть переговоры"));
      expect(confirm).not.toHaveBeenCalled();
      fireEvent.click(screen.getByText("Переговоры"));
      fireEvent.change(await screen.findByLabelText("Главный вывод"), { target: { value: "Рабочий текст" } });
      for (const label of ["Переговоры", "Закрыть переговоры", "Сохранить переговоры", "Доска", "Настройки",
        "Показать более старые", "Отметить обработанной"]) {
        fireEvent.click(screen.getByText(label));
        expect((screen.getByLabelText("Главный вывод") as HTMLTextAreaElement).value).toBe("Рабочий текст");
      }
      fireEvent.change(screen.getByLabelText("Показать"), { target: { value: "new" } });
      fireEvent.change(screen.getByLabelText(/Следующий контакт/), { target: { value: "today" } });
      expect(confirm).toHaveBeenCalledTimes(9);
      expect(getSales).toHaveBeenCalledTimes(1);
      expect(recordSale).not.toHaveBeenCalled();
      fireEvent.click(screen.getByText("Показать контакт"));
      await screen.findByText("Раздел закрыт");
      expect(confirm).toHaveBeenCalledTimes(9);
      expect(screen.queryByLabelText("Главный вывод")).toBeNull();
      expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
    } finally {
      confirm.mockRestore();
    }
  });

  it("без времени заявки не запрашивает контакт", async () => {
    const reveal = vi.fn();
    const list = vi.fn().mockResolvedValueOnce(page([lead("a", { lead_at: null })])).mockResolvedValue(page([lead("a")]));
    open({ getAuditConsent: vi.fn().mockResolvedValue(consent()), listAuditLeads: list, revealAuditLead: reveal });
    fireEvent.click(await screen.findByText("Показать контакт"));
    expect(await screen.findByText(/Нет времени поступления заявки/)).toBeTruthy();
    expect(reveal).not.toHaveBeenCalled();
  });

  it("доска показывает загруженную часть, скрывает контакт при смене вида и сохраняет действия списка", async () => {
    const phone = lead("a", { contact_kind: "phone", contact_masked: "+7********00" });
    const set = vi.fn().mockResolvedValue({ ...phone, status: "in_work" });
    const pdf = vi.fn().mockResolvedValue(new Blob(["%PDF"], { type: "application/pdf" }));
    const reveal = vi.fn().mockResolvedValue({ id: "a", kind: "phone", value: "+79990000000" });
    open({
      listAuditLeads: vi.fn().mockResolvedValue(page([phone], { counts: { ...counts, new: 2, total: 2 }, next_before: "more" })),
      getAuditConsent: vi.fn().mockResolvedValue(consent()), setAuditLeadStatus: set, getAuditLeadPdf: pdf, revealAuditLead: reveal,
    });
    fireEvent.click(await screen.findByText("Показать контакт"));
    await screen.findByTestId("contact-value");
    fireEvent.click(screen.getByRole("button", { name: "Доска" }));
    const incoming = within(screen.getByRole("region", { name: "Новые" }));
    expect(incoming.getByText("1 из 2")).toBeTruthy();
    expect(incoming.getByText("+7********00")).toBeTruthy();
    expect(screen.queryByTestId("contact-value")).toBeNull();
    expect(screen.getByText("Показать более старые")).toBeTruthy();
    fireEvent.click(incoming.getByText("Взять в работу"));
    const work = within(screen.getByRole("region", { name: "В работе" }));
    fireEvent.click(await work.findByText("Скачать полный PDF"));
    await screen.findByText(/Отправьте файл вручную/);
    expect(pdf).toHaveBeenCalledWith("a", leadAt);
    expect(set.mock.calls).toEqual([["a", "in_work", leadAt]]);
    fireEvent.click(work.getByText("Показать контакт"));
    expect((await work.findByTestId("contact-value")).textContent).toBe("+79990000000");
    fireEvent.click(screen.getByRole("button", { name: "Список" }));
    expect(screen.queryByTestId("contact-value")).toBeNull();
    expect(screen.getByRole("table")).toBeTruthy();
  });

  it.each(["mouse", "touch"])("перенос указателем (%s) только на следующий этап и только после ответа сервера", async (pointerType) => {
    const set = vi.fn().mockRejectedValueOnce(new ApiRequestError("bad_transition", 409))
      .mockResolvedValueOnce(lead("a", { status: "in_work" }));
    open({ listAuditLeads: vi.fn().mockResolvedValue(page([lead("a")])), getAuditConsent: vi.fn().mockResolvedValue(consent()), setAuditLeadStatus: set });
    fireEvent.click(await screen.findByText("Доска"));
    const work = screen.getByRole("region", { name: "В работе" });
    const done = screen.getByRole("region", { name: "Обработанные" });
    const original = Object.getOwnPropertyDescriptor(document, "elementFromPoint");
    const drag = (target: HTMLElement, cancel = false) => {
      const grip = screen.getByTitle("Перетащить в следующую колонку");
      Object.defineProperty(grip, "setPointerCapture", { configurable: true, value: vi.fn() });
      Object.defineProperty(document, "elementFromPoint", { configurable: true, value: () => target });
      const pointer = { pointerType, pointerId: 7, isPrimary: true, button: 0 };
      fireEvent.pointerDown(grip, pointer);
      fireEvent.pointerMove(grip, { ...pointer, clientX: 270 });
      if (cancel) fireEvent.pointerCancel(grip, pointer);
      fireEvent.pointerUp(grip, { ...pointer, clientX: 270 });
    };
    try {
      drag(done);
      drag(work, true);
      expect(set).not.toHaveBeenCalled();
      drag(work);
      await screen.findByText(/Статус можно менять только вперед/);
      expect(within(work).queryByRole("article")).toBeNull();
      drag(work);
      expect(await within(work).findByRole("article", { name: "a.example" })).toBeTruthy();
      expect(set.mock.calls).toEqual([["a", "in_work", leadAt], ["a", "in_work", leadAt]]);
    } finally {
      if (original) Object.defineProperty(document, "elementFromPoint", original);
      else Reflect.deleteProperty(document, "elementFromPoint");
    }
  });

  it("статус двигается вперед: новая, в работе, обработана", async () => {
    const set = vi.fn().mockResolvedValueOnce(lead("a", { status: "in_work" })).mockResolvedValueOnce(lead("a", { status: "done" }));
    open({ listAuditLeads: vi.fn().mockResolvedValue(page([lead("a")])), getAuditConsent: vi.fn().mockResolvedValue(consent()), setAuditLeadStatus: set });
    fireEvent.click(await screen.findByText("Взять в работу"));
    fireEvent.click(await screen.findByText("Отметить обработанной"));
    await waitFor(() => expect(set).toHaveBeenCalledTimes(2));
    expect(set.mock.calls).toEqual([
      ["a", "in_work", leadAt],
      ["a", "done", leadAt],
    ]);
    await waitFor(() => expect(screen.queryByText("Отметить обработанной")).toBeNull());
  });

  it("удаление заявки просит подтверждение и сообщает срок обработки отзыва", async () => {
    const erase = vi.fn().mockResolvedValue({ erased: 1, unreadable: 0, incomplete: false, working_days: 2, overdue: false });
    const list = vi.fn().mockResolvedValue(page([lead("a")]));
    open({ listAuditLeads: list, getAuditConsent: vi.fn().mockResolvedValue(consent()), eraseAuditLead: erase });
    fireEvent.click(await screen.findByText("Удалить"));
    expect(erase).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Отмена"));
    fireEvent.click(screen.getByText("Удалить"));
    fireEvent.click(screen.getByText("Да, удалить"));
    await waitFor(() => expect(erase).toHaveBeenCalledWith("a", { reason: "revocation" }, leadAt));
    expect(await screen.findByText(/Заявка удалена\. Удалено заявок: 1\./)).toBeTruthy();
    await waitFor(() => expect(list.mock.calls.length).toBeGreaterThanOrEqual(2));
  });

  it("отзыв по контакту: подтверждение, итог и просрочка срока", async () => {
    const byContact = vi.fn().mockResolvedValue({ erased: 2, unreadable: 1, incomplete: true, working_days: 12, overdue: true });
    open({ listAuditLeads: vi.fn().mockResolvedValue(page([])), getAuditConsent: vi.fn().mockResolvedValue(consent()), eraseAuditLeadsByContact: byContact });
    fireEvent.change(await screen.findByLabelText("Контакт"), { target: { value: "@ivan_seo" } });
    fireEvent.click(screen.getByText("Найти и удалить"));
    expect(byContact).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Да, удалить"));
    await waitFor(() => expect(byContact).toHaveBeenCalledWith("telegram", "@ivan_seo", todayIso()));
    const text = (await screen.findByText(/Удалено заявок: 2\./)).textContent ?? "";
    expect(text).toContain("Не удалось проверить заявок: 1");
    expect(text).toContain("просмотрены не все заявки");
    expect(text).toContain("12 из 10: срок нарушен");
  });

  it("пустой список: «Нет данных», не ноль", async () => {
    open({ listAuditLeads: vi.fn().mockResolvedValue(page([], { counts: { new: 0, in_work: 0, done: 0, total: 0 } })), getAuditConsent: vi.fn().mockResolvedValue(consent()) });
    expect(await screen.findByText("Нет данных")).toBeTruthy();
  });

  it("закрытый раздел: уведомление, не ошибка загрузки", async () => {
    open({ listAuditLeads: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)), getAuditConsent: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) });
    expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
  });

  it("сбой: сообщение и повтор", async () => {
    open({ listAuditLeads: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)), getAuditConsent: vi.fn().mockResolvedValue(consent()) });
    expect(await screen.findByText("Не удалось загрузить заявки")).toBeTruthy();
  });
});

describe("Сбор контактов: включение", () => {
  const base = () => ({ listAuditLeads: vi.fn().mockResolvedValue(page([])) });

  async function openSettings(api: Partial<Api>) {
    open(api);
    fireEvent.click(await screen.findByRole("tab", { name: "Настройки" }));
  }

  it("рабочая доска не показывает настройки, при переходе скрывает контакт и возвращается к прежнему виду", async () => {
    const set = vi.fn();
    const off = vi.fn();
    open({
      getSales: vi.fn().mockResolvedValue({ enabled: false }),
      listAuditLeads: vi.fn().mockResolvedValue(page([lead("a")])),
      getAuditConsent: vi.fn().mockResolvedValue(consent()),
      revealAuditLead: vi.fn().mockResolvedValue({ id: "a", kind: "telegram", value: "@demo_contact" }),
      setAuditConsent: set, disableAuditConsent: off,
    });
    fireEvent.click(await screen.findByText("Доска"));
    expect(screen.queryByText("Сбор контактов")).toBeNull();
    expect(screen.queryByText("Как поступает заявка")).toBeNull();
    expect(screen.getByText("Отзыв согласия")).toBeTruthy();
    fireEvent.click(screen.getByText("Показать контакт"));
    await screen.findByTestId("contact-value");
    fireEvent.click(screen.getByRole("tab", { name: "Настройки" }));
    const settings = screen.getByRole("tabpanel", { name: "Настройки" });
    expect(within(settings).getByText("Как поступает заявка")).toBeTruthy();
    expect(within(settings).getByText(/Сбор выключен/)).toBeTruthy();
    expect(screen.queryByRole("article")).toBeNull();
    expect(screen.queryByTestId("contact-value")).toBeNull();
    fireEvent.keyDown(screen.getByRole("tab", { name: "Настройки" }), { key: "Home" });
    expect(screen.getByRole("tab", { name: "Заявки", selected: true })).toBeTruthy();
    expect(await screen.findByRole("article", { name: "a.example" })).toBeTruthy();
    expect(screen.queryByTestId("contact-value")).toBeNull();
    expect(set).not.toHaveBeenCalled();
    expect(off).not.toHaveBeenCalled();
  });

  it("переход к заявкам сбрасывает незавершенные подтверждения суперадмина", async () => {
    await openSettings({ ...base(), getAuditConsent: vi.fn().mockResolvedValue(consent()) });
    fireEvent.change(screen.getByLabelText(/Версия текста согласия/), { target: { value: "2026-12-10" } });
    fireEvent.click(screen.getByLabelText("Первое условие"));
    fireEvent.click(screen.getByRole("tab", { name: "Заявки" }));
    fireEvent.keyDown(screen.getByRole("tab", { name: "Заявки" }), { key: "ArrowRight" });
    expect((await screen.findByLabelText(/Версия текста согласия/) as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Первое условие") as HTMLInputElement).checked).toBe(false);
    expect((screen.getByText("Включить сбор контактов") as HTMLButtonElement).disabled).toBe(true);
  });

  it("при быстром возврате в настройки не показывает прежние права до ответа сервера", async () => {
    let finish!: (value: AuditConsent) => void;
    const pending = new Promise<AuditConsent>((resolve) => { finish = resolve; });
    const getAuditConsent = vi.fn().mockResolvedValueOnce(consent()).mockReturnValueOnce(pending);
    await openSettings({ ...base(), getAuditConsent });
    expect(screen.getByText("Включить сбор контактов")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Заявки" }));
    fireEvent.click(screen.getByRole("tab", { name: "Настройки" }));
    expect(screen.queryByText("Включить сбор контактов")).toBeNull();
    await act(async () => { finish(consent({ can_edit: false })); await pending; });
    expect(await screen.findByText(/может только суперадмин/)).toBeTruthy();
    expect(screen.queryByText("Включить сбор контактов")).toBeNull();
  });

  it("кнопка включения закрыта, пока нет версии, всех подтверждений, ключа и очистки", async () => {
    await openSettings({ ...base(), getAuditConsent: vi.fn().mockResolvedValue(consent({ retention_fresh: false })) });
    const button = (await screen.findByText("Включить сбор контактов")) as HTMLButtonElement;
    fireEvent.change(screen.getByLabelText(/Версия текста согласия/), { target: { value: "2026-12-10" } });
    fireEvent.click(screen.getByLabelText("Первое условие"));
    fireEvent.click(screen.getByLabelText("Второе условие"));
    expect(button.disabled).toBe(true); // очистка по сроку не отрабатывала
    expect(screen.getByText(/не отрабатывала последние 48 часов/)).toBeTruthy();
  });

  it("включает для введенной версии с подтвержденным списком и показывает новое состояние", async () => {
    const set = vi.fn().mockResolvedValue(consent({ enabled: true, version: "2026-12-10", source: "setting" }));
    await openSettings({ ...base(), getAuditConsent: vi.fn().mockResolvedValue(consent()), setAuditConsent: set });
    const button = (await screen.findByText("Включить сбор контактов")) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText(/Версия текста согласия/), { target: { value: "10.12.2026" } });
    fireEvent.click(screen.getByLabelText("Первое условие"));
    fireEvent.click(screen.getByLabelText("Второе условие"));
    expect(button.disabled).toBe(true); // версия не в формате ГГГГ-ММ-ДД
    fireEvent.change(screen.getByLabelText(/Версия текста согласия/), { target: { value: "2026-12-10" } });
    expect(button.disabled).toBe(false);
    fireEvent.click(button);
    await waitFor(() => expect(set).toHaveBeenCalledWith("2026-12-10", ["a", "b"]));
    expect(await screen.findByText("Включен, версия согласия 2026-12-10")).toBeTruthy();
    expect(screen.getByText("Выключить сбор")).toBeTruthy();
  });

  it("нужен свежий вход: плашка с полем кода из приложения", async () => {
    const set = vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403));
    await openSettings({ ...base(), getAuditConsent: vi.fn().mockResolvedValue(consent()), setAuditConsent: set });
    fireEvent.change(await screen.findByLabelText(/Версия текста согласия/), { target: { value: "2026-12-10" } });
    fireEvent.click(screen.getByLabelText("Первое условие"));
    fireEvent.click(screen.getByLabelText("Второе условие"));
    fireEvent.click(screen.getByText("Включить сбор контактов"));
    expect(await screen.findByLabelText("Код из приложения")).toBeTruthy();
    expect(screen.queryByText("Войти заново")).toBeNull();
  });

  it("переменная окружения задана: сообщаем, что она сбор не включает", async () => {
    await openSettings({ ...base(), getAuditConsent: vi.fn().mockResolvedValue(consent({ env_ignored: true })) });
    expect(await screen.findByText(/она сбор не включает/)).toBeTruthy();
    expect(screen.getByText("Выключен")).toBeTruthy();
  });

  it("выключение: вызывает сервер и показывает «Выключен»", async () => {
    const off = vi.fn().mockResolvedValue(consent());
    await openSettings({ ...base(), getAuditConsent: vi.fn().mockResolvedValue(consent({ enabled: true, version: "2026-12-10", source: "setting" })), disableAuditConsent: off });
    fireEvent.click(await screen.findByText("Выключить сбор"));
    await waitFor(() => expect(off).toHaveBeenCalled());
    expect(await screen.findByText("Выключен")).toBeTruthy();
  });

  it("админ без прав суперадмина видит состояние, но не форму включения", async () => {
    await openSettings({ ...base(), getAuditConsent: vi.fn().mockResolvedValue(consent({ can_edit: false })) });
    expect(await screen.findByText(/может только суперадмин/)).toBeTruthy();
    expect(screen.queryByText("Включить сбор контактов")).toBeNull();
  });

  it("серверная ошибка условия переведена по-русски", async () => {
    const set = vi.fn().mockRejectedValue(new ApiRequestError("retention_not_running", 409));
    await openSettings({ ...base(), getAuditConsent: vi.fn().mockResolvedValue(consent()), setAuditConsent: set });
    fireEvent.change(await screen.findByLabelText(/Версия текста согласия/), { target: { value: "2026-12-10" } });
    fireEvent.click(screen.getByLabelText("Первое условие"));
    fireEvent.click(screen.getByLabelText("Второе условие"));
    fireEvent.click(screen.getByText("Включить сбор контактов"));
    const banner = await screen.findByText(/Очистка заявок по сроку хранения не отрабатывала/);
    expect(within(banner.parentElement as HTMLElement).queryByText("Войти заново")).toBeNull();
  });
});

describe("разбор ответов и тексты", () => {
  it("normalizeAuditLeadPage не доверяет форме ответа", () => {
    const p = normalizeAuditLeadPage({ items: [{ id: "x", domain: "a.ru", status: "weird", contact_kind: "email", claimed: "yes", contact_masked: 5 }], counts: { new: -1, total: "3" } });
    expect(p.items[0]).toMatchObject({ id: "x", status: null, contact_kind: null, claimed: false, contact_masked: null });
    expect(p.counts).toEqual({ new: 0, in_work: 0, done: 0, total: 0 });
    expect(p.retention_days).toBe(365);
    expect(() => normalizeAuditLeadPage({})).toThrow();
    expect(() => normalizeLeadContact({ id: "x" })).toThrow();
  });
  it("normalizeAuditConsent: пустой ответ значит «выключено»", () => {
    const c = normalizeAuditConsent({});
    expect(c).toMatchObject({ enabled: false, version: null, source: "none", env_ignored: false, key_ready: false, retention_fresh: false, can_edit: false });
  });
  it("nextStatus, daysLeft, тексты ошибок", () => {
    expect(nextStatus("new")?.to).toBe("in_work");
    expect(nextStatus("in_work")?.to).toBe("done");
    expect(nextStatus("done")).toBeNull();
    expect(daysLeft(null)).toBeNull();
    expect(daysLeft("2026-12-20T00:00:00Z", new Date("2026-12-10T00:00:00Z"))).toBe(10);
    expect(daysLeft("2026-12-01T00:00:00Z", new Date("2026-12-10T00:00:00Z"))).toBeLessThan(0);
    expect(leadErrorText(new ApiRequestError("checklist_incomplete", 422))).toBe("Подтвердите все условия из списка.");
    expect(leadErrorText(new ApiRequestError("zzz", 400))).toContain("zzz");
  });
});
