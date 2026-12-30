import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type AuditLead, type AuditProposal } from "../api/types";
import Proposal from "./Proposal";

const lead: AuditLead = {
  id: "lead-1",
  domain: "example.net",
  lead_at: "2026-12-10T09:20:00Z",
  expires_at: "2027-12-10T09:20:00Z",
  status: "in_work",
  contact_kind: "phone",
  contact_masked: "+7*******01",
  contact_readable: true,
  consent_version: "2026-12-10",
  report_status: "done", site_status: "ok", can_recheck: false,
  checked_at: "2026-12-10T09:15:00Z",
  claimed: false, mail: null,
  page: null,
  test: false,
};

const draft: AuditProposal = {
  id: "proposal-1",
  version: 1,
  status: "draft",
  created_at: "2026-12-10T09:30:00Z",
  author: "Тестовый менеджер",
  approved_at: null,
  approved_by: null,
  content: {
    package: "Сопровождение сайта", prerequisites: "Согласовать темы.", validity: "14 дней после утверждения",
    conclusion: "Сначала проверим правила индексирования.",
    terms: "Утверждение изменений до публикации.",
    duration: "30 дней",
    scope: "Три рекомендации.",
    price: "25 000 рублей",
    first_month_plan: "Проверка, согласование, контрольный замер.",
  },
  source: {
    site: lead.domain,
    checked_at: lead.checked_at,
    page_sample: 2,
    findings: [{ area: "search", title: "Правила для роботов", status: "problem", summary: "Файл robots.txt" }],
    limits: ["Сохраненная техническая проверка."],
  },
};

const approved: AuditProposal = {
  ...draft, status: "approved", approved_at: "2026-12-10T09:45:00Z", approved_by: "Тестовый менеджер",
};

function open(api: Partial<Api>, item = lead, onRejected?: (error: unknown) => void) {
  return render(<ApiProvider api={api as Api}><Proposal lead={item} onRejected={onRejected} /></ApiProvider>);
}

function mockPrintWindow() {
  const child = {
    document: document.implementation.createHTMLDocument("Окно печати"),
    print: vi.fn(),
    close: vi.fn(),
    opener: window,
    closed: false,
  };
  vi.spyOn(window, "open").mockReturnValue(child as unknown as Window);
  return child;
}

afterEach(() => vi.restoreAllMocks());

describe("Коммерческое предложение", () => {
  it("выключенная функция скрывает форму коммерческого предложения", async () => {
    const listAuditProposals = vi.fn().mockResolvedValue({ lead_at: lead.lead_at, enabled: false, items: [], source: draft.source });
    open({ listAuditProposals });
    expect(await screen.findByText("Сохранение коммерческих предложений выключено.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Сохранить черновик" })).toBeNull();
    expect(listAuditProposals).toHaveBeenCalledWith(lead.id);
  });

  it("показывается для телефонной и внесенной вручную заявки, по прежней форме с Telegram нет", async () => {
    const listAuditProposals = vi.fn().mockResolvedValue({ lead_at: lead.lead_at, enabled: false, items: [], source: draft.source });
    open({ listAuditProposals }, { ...lead, contact_kind: "telegram", consent_version: "manual" }).unmount();
    expect(listAuditProposals).toHaveBeenCalledTimes(1);
    listAuditProposals.mockClear();
    open({ listAuditProposals }, { ...lead, contact_kind: "telegram" });
    expect(listAuditProposals).not.toHaveBeenCalled();
    expect(screen.queryByRole("region", { name: "Коммерческое предложение" })).toBeNull();
  });

  it("обозначает скрытую версию без ее содержимого", async () => {
    const listAuditProposals = vi.fn().mockResolvedValue({
      lead_at: lead.lead_at, enabled: true, items: [draft], hidden_versions: [2], source: draft.source,
    });
    open({ listAuditProposals });
    expect(await screen.findByText(/Скрытые версии открыть нельзя. Составьте предложение заново без контактов/)).toBeTruthy();
    const versions = screen.getByLabelText("Сохраненная версия") as HTMLSelectElement;
    expect(within(versions).getByRole("option", { name: "Версия 2 · скрыта" })).toHaveProperty("disabled", true);
    expect(versions.options).toHaveLength(2);
  });

  it("когда скрыты все версии, оставляет их номера и открывает пустую форму без действий с прежним текстом", async () => {
    const listAuditProposals = vi.fn().mockResolvedValue({
      lead_at: lead.lead_at, enabled: true, items: [], hidden_versions: [2, 1], source: draft.source,
    });
    open({ listAuditProposals });
    const versions = await screen.findByLabelText("Сохраненная версия") as HTMLSelectElement;
    expect(Array.from(versions.options, (item) => [item.text, item.disabled])).toEqual([
      ["Редактируемое предложение", false],
      ["Версия 2 · скрыта", true],
      ["Версия 1 · скрыта", true],
    ]);
    expect((screen.getByLabelText("Главный вывод") as HTMLTextAreaElement).value).toBe("");
    expect(screen.queryByRole("article")).toBeNull();
    expect(screen.queryByText("Печать или сохранение в PDF")).toBeNull();
    expect(screen.queryByText("Утвердить версию")).toBeNull();
  });

  it("после подтверждения входа заново сверяет версию и требует явного утверждения", async () => {
    const current = { lead_at: lead.lead_at, enabled: true, items: [draft], source: draft.source };
    const newer = { ...draft, id: "proposal-2", version: 2 };
    const listAuditProposals = vi.fn().mockResolvedValueOnce(current).mockResolvedValue({ ...current, items: [newer, draft] });
    const approveAuditProposal = vi.fn().mockRejectedValueOnce(new ApiRequestError("reauth_required", 403))
      .mockResolvedValueOnce(approved);
    const totpVerify = vi.fn().mockResolvedValue(undefined);
    const onRejected = vi.fn();
    open({ listAuditProposals, approveAuditProposal, totpVerify }, lead, onRejected);
    fireEvent.click(await screen.findByLabelText("Проверил текст и условия этой версии"));
    fireEvent.click(screen.getByText("Утвердить версию"));
    const code = await screen.findByLabelText("Код из приложения");
    expect(onRejected).not.toHaveBeenCalled();
    expect(screen.queryByText("Утвердить версию")).toBeNull();
    fireEvent.change(code, { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
    const checkbox = await screen.findByLabelText("Проверил текст и условия этой версии") as HTMLInputElement;
    expect(totpVerify).toHaveBeenCalledWith("123456");
    expect(listAuditProposals).toHaveBeenCalledTimes(2);
    expect((screen.getByLabelText("Сохраненная версия") as HTMLSelectElement).value).toBe(draft.id);
    expect(checkbox.checked).toBe(false);
    expect((screen.getByText("Утвердить версию") as HTMLButtonElement).disabled).toBe(true);
    expect(approveAuditProposal).toHaveBeenCalledTimes(1);
    fireEvent.click(checkbox);
    fireEvent.click(screen.getByText("Утвердить версию"));
    await screen.findByText("Печать или сохранение в PDF");
    expect(approveAuditProposal.mock.calls).toEqual([[lead.id, draft.id], [lead.id, draft.id]]);
  });

  it.each(["заявка", "версия"])("если за время входа изменилась %s, прежнее предложение недоступно", async (changed) => {
    const current = { lead_at: lead.lead_at, enabled: true, items: [draft], source: draft.source };
    const replaced = changed === "заявка" ? { ...current, lead_at: "2026-12-11T09:20:00Z" }
      : { ...current, items: [{ ...draft, id: "proposal-2", version: 2 }] };
    const listAuditProposals = vi.fn().mockResolvedValueOnce(current).mockResolvedValueOnce(replaced);
    const approveAuditProposal = vi.fn().mockRejectedValueOnce(new ApiRequestError("reauth_required", 403));
    const onRejected = vi.fn();
    open({ listAuditProposals, approveAuditProposal, totpVerify: vi.fn().mockResolvedValue(undefined) }, lead, onRejected);
    fireEvent.click(await screen.findByLabelText("Проверил текст и условия этой версии"));
    fireEvent.click(screen.getByText("Утвердить версию"));
    fireEvent.change(await screen.findByLabelText("Код из приложения"), { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
    await screen.findByText(/Заявка изменилась или больше недоступна/);
    expect(onRejected).toHaveBeenCalledWith(expect.objectContaining({ code: "lead_changed" }));
    expect(approveAuditProposal).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("Утвердить версию")).toBeNull();
    expect(screen.queryByRole("article", { name: "Документ для клиента" })).toBeNull();
  });

  it("при снятии прав на утверждение закрывает версию без запроса кода", async () => {
    const listAuditProposals = vi.fn().mockResolvedValue({ lead_at: lead.lead_at, enabled: true, items: [draft], source: draft.source });
    const closed = new ApiRequestError("section_closed", 403);
    const approveAuditProposal = vi.fn().mockRejectedValueOnce(closed);
    const onRejected = vi.fn();
    open({ listAuditProposals, approveAuditProposal }, lead, onRejected);
    fireEvent.click(await screen.findByLabelText("Проверил текст и условия этой версии"));
    fireEvent.click(screen.getByText("Утвердить версию"));
    await screen.findByText(/Заявка изменилась или больше недоступна/);
    expect(onRejected).toHaveBeenCalledWith(closed);
    expect(screen.queryByLabelText("Код из приложения")).toBeNull();
    expect(screen.queryByRole("article", { name: "Документ для клиента" })).toBeNull();
  });

  it("сохраняет введенные условия, утверждает по явному действию и печатает семь разделов без карточки заявки", async () => {
    const child = mockPrintWindow();
    const listAuditProposals = vi.fn()
      .mockResolvedValueOnce({ lead_at: lead.lead_at, enabled: true, items: [], source: draft.source })
      .mockResolvedValue({ lead_at: lead.lead_at, enabled: true, items: [approved], source: draft.source });
    const createAuditProposal = vi.fn().mockResolvedValue(draft);
    const approveAuditProposal = vi.fn().mockResolvedValue(approved);
    open({ listAuditProposals, createAuditProposal, approveAuditProposal });
    fireEvent.change(await screen.findByLabelText("Главный вывод"), { target: { value: draft.content.conclusion } });
    for (const [label, value] of [
      ["Название услуги или пакета", draft.content.package], ["Что потребуется от клиента", draft.content.prerequisites],
      ["Срок действия предложения", draft.content.validity],
      ["Условия работы", draft.content.terms], ["Срок работ", draft.content.duration], ["Объем работ", draft.content.scope],
      ["Стоимость и валюта", draft.content.price], ["План первого месяца", draft.content.first_month_plan],
    ]) {
      fireEvent.change(screen.getByLabelText(label), { target: { value } });
    }
    fireEvent.click(screen.getByRole("button", { name: "Сохранить черновик" }));
    await waitFor(() => expect(createAuditProposal).toHaveBeenCalledWith(lead.id, draft.content, lead.lead_at));
    const approveButton = await screen.findByRole("button", { name: "Утвердить версию" }) as HTMLButtonElement;
    expect(approveButton.disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "Печать или сохранение в PDF" })).toBeNull();
    fireEvent.click(screen.getByLabelText("Проверил текст и условия этой версии"));
    fireEvent.click(approveButton);
    await waitFor(() => expect(approveAuditProposal).toHaveBeenCalledWith(lead.id, draft.id));

    fireEvent.click(await screen.findByRole("button", { name: "Печать или сохранение в PDF" }));
    await waitFor(() => expect(child.print).toHaveBeenCalledOnce());
    const headings = Array.from(child.document.body.querySelectorAll("h3"));
    expect(headings.map((item) => item.textContent)).toEqual([
      "Главный вывод", "Поисковая видимость", "Нейросети", "Конкуренты", "Темы", "Кейсы и площадки", "Первый месяц",
    ]);
    expect(child.opener).toBeNull();
    for (const value of [draft.content.package, draft.content.prerequisites, draft.content.validity, "Оценка специалиста"])
      expect(child.document.body.textContent).toContain(value);
    expect(child.document.body.textContent).toContain("25 000 рублей");
    expect(child.document.body.textContent).not.toContain(lead.contact_masked);
    expect(child.document.body.querySelector("button, form, input, select")).toBeNull();
    expect(listAuditProposals).toHaveBeenCalledTimes(2);
  });

  it("печатает снимок выбранной версии только после повторной проверки", async () => {
    const child = mockPrintWindow();
    const stored: AuditProposal = {
      ...approved,
      source: {
        ...approved.source,
        page_sample: 17,
        findings: [
          { area: "search", title: "Карта сайта", status: "problem", summary: "Файл sitemap.xml" },
          { area: "ai", title: "Доступность текста", status: "ok", summary: "Исходный код главной страницы" },
        ],
      },
      content: { ...approved.content, terms: "Строка 1\nСтрока 2 <b>текст</b>" },
    };
    const currentSource = {
      ...approved.source,
      page_sample: 23,
      findings: [{ area: "search" as const, title: "Более новая диагностика", status: "ok", summary: "Главная" }],
    };
    const page = { lead_at: lead.lead_at, enabled: true, items: [stored], source: currentSource };
    let confirmPrint = () => {};
    const deferred = new Promise<typeof page>((resolve) => { confirmPrint = () => resolve(page); });
    const listAuditProposals = vi.fn().mockResolvedValueOnce(page).mockReturnValueOnce(deferred);
    render(
      <ApiProvider api={{ listAuditProposals } as unknown as Api}>
        <nav>Меню кабинета</nav>
        <aside>Скрытая заметка менеджера: внутренний номер +79990000001</aside>
        <style>{".internal-print { color: red }"}</style>
        <Proposal lead={lead} />
      </ApiProvider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Печать или сохранение в PDF" }));
    expect(window.open).toHaveBeenCalledWith("about:blank", "_blank");
    expect(listAuditProposals).toHaveBeenLastCalledWith(lead.id);
    expect(child.document.body.childElementCount).toBe(0);
    expect(child.print).not.toHaveBeenCalled();

    confirmPrint();
    await waitFor(() => expect(child.print).toHaveBeenCalledOnce());
    const article = child.document.body.firstElementChild;
    expect(article?.tagName).toBe("ARTICLE");
    expect(child.document.body.childElementCount).toBe(1);
    expect(article?.querySelector("nav, aside, script, a, button, form, input, select, b")).toBeNull();
    const sample = within(child.document.body).getByText("Проверено страниц");
    expect(sample.nextElementSibling?.textContent).toBe("17");
    expect(article?.textContent).toContain("Источник — Файл sitemap.xml.");
    expect(article?.textContent).toContain("Исходный код главной страницы.");
    expect(article?.textContent).toContain("Строка 1\nСтрока 2 <b>текст</b>");
    expect(article?.textContent).not.toMatch(/Более новая диагностика|Меню кабинета|Скрытая заметка|79990000001/);
    expect(child.document.documentElement.lang).toBe("ru");
    const styles = child.document.head.querySelectorAll("style");
    expect(styles).toHaveLength(1);
    expect(styles[0].textContent).toMatch(/@page\s*\{[^}]*margin:\s*18mm/);
    expect(styles[0].textContent).toMatch(/@media print\s*\{\s*body\s*\{[^}]*margin:\s*0/);
    expect(styles[0].textContent).toMatch(/h1, h2, h3\s*\{[^}]*break-after:\s*avoid/);
    expect(styles[0].textContent).toContain("white-space: pre-wrap");
    expect(styles[0].textContent).not.toContain("internal-print");
  });

  it.each([
    ["отзыва согласия или истечения срока", "not_found", 404, "Заявка или версия больше недоступна."],
    ["снятия права на заявки", "section_closed", 403, "Доступно сотрудникам с правом работы с заявками."],
    ["входа в режим поддержки", "support_mode", 403, "Доступно сотрудникам с правом работы с заявками."],
    ["смены обращения", "version_conflict", 409, "Заявка изменилась."],
    ["удаления обращения", "gone", 410, "Заявка изменилась."],
  ] as const)("перепроверяет доступ к печати после %s", async (_reason, code, status, _message) => {
    const child = mockPrintWindow();
    const listAuditProposals = vi.fn()
      .mockResolvedValueOnce({ lead_at: lead.lead_at, enabled: true, items: [approved], source: draft.source })
      .mockRejectedValueOnce(new ApiRequestError(code, status));
    open({ listAuditProposals });
    fireEvent.click(await screen.findByRole("button", { name: "Печать или сохранение в PDF" }));
    expect(await screen.findByText(/Заявка изменилась или больше недоступна/)).toBeTruthy();
    expect(screen.queryByRole("article", { name: "Документ для клиента" })).toBeNull();
    expect(child.close).toHaveBeenCalledOnce();
    expect(child.print).not.toHaveBeenCalled();
    expect(child.document.body.childElementCount).toBe(0);
  });

  it.each([401, 403, 404, 409, 410])("при ошибке %s сохранения очищает черновик и прежнюю версию", async (status) => {
    const listAuditProposals = vi.fn().mockResolvedValue({ lead_at: lead.lead_at, enabled: true, items: [draft], source: draft.source });
    const createAuditProposal = vi.fn().mockRejectedValue(new ApiRequestError("unavailable", status));
    const onRejected = vi.fn();
    open({ listAuditProposals, createAuditProposal }, lead, onRejected);
    fireEvent.click(await screen.findByRole("button", { name: "Подготовить новую версию" }));
    fireEvent.change(screen.getByLabelText("Главный вывод"), { target: { value: "Несохраненный текст" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить черновик" }));
    expect(await screen.findByText(/Заявка изменилась или больше недоступна/)).toBeTruthy();
    expect(onRejected).toHaveBeenCalledOnce();
    expect(createAuditProposal).toHaveBeenCalledWith(lead.id, expect.objectContaining({ conclusion: "Несохраненный текст" }), lead.lead_at);
    expect(screen.queryByLabelText("Главный вывод")).toBeNull();
    expect(screen.queryByText("Несохраненный текст")).toBeNull();
    expect(screen.queryByRole("article", { name: "Документ для клиента" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Сохранить черновик" })).toBeNull();
  });

  it("сравнивает версии и печатает только утвержденную, сохраняя введенный текст в открытой форме", async () => {
    const child = mockPrintWindow();
    const newer = { ...draft, id: "proposal-2", version: 2 };
    const listAuditProposals = vi.fn().mockResolvedValue({
      lead_at: lead.lead_at, enabled: true, items: [newer, approved], source: draft.source,
    });
    const createAuditProposal = vi.fn().mockResolvedValue({ ...draft, id: "proposal-3", version: 3 });
    open({ listAuditProposals, createAuditProposal });
    fireEvent.click(await screen.findByText("Подготовить новую версию"));
    fireEvent.change(screen.getByLabelText("Главный вывод"), { target: { value: "Рабочий текст" } });
    fireEvent.change(screen.getByRole("combobox"), { target: { value: approved.id } });
    expect(screen.queryByText("Подготовить новую версию")).toBeNull();
    fireEvent.click(screen.getByText("Печать или сохранение в PDF"));
    await waitFor(() => expect(child.print).toHaveBeenCalledOnce());
    expect(child.document.body.textContent).not.toContain("Рабочий текст");
    fireEvent.change(screen.getByRole("combobox"), { target: { value: newer.id } });
    expect(screen.queryByText("Утвердить версию")).toBeNull();
    fireEvent.click(screen.getByText("Вернуться к редактированию"));
    expect((screen.getByLabelText("Главный вывод") as HTMLTextAreaElement).value).toBe("Рабочий текст");
    expect(createAuditProposal).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Сохранить черновик"));
    await screen.findByText("Подготовить новую версию");
    expect(createAuditProposal).toHaveBeenCalledWith(lead.id, { ...draft.content, conclusion: "Рабочий текст" }, lead.lead_at);
    expect(screen.queryByText(/Изменения не сохранены/)).toBeNull();
  });

  it("предупреждает об отмене и закрытии страницы только при измененном тексте", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const listAuditProposals = vi.fn().mockResolvedValue({ lead_at: lead.lead_at, enabled: true, items: [draft], source: draft.source });
    open({ listAuditProposals });
    const leaving = () => window.dispatchEvent(new Event("beforeunload", { cancelable: true }));
    fireEvent.click(await screen.findByText("Подготовить новую версию"));
    expect(leaving()).toBe(true);
    fireEvent.click(screen.getByText("Отмена"));
    expect(confirm).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Подготовить новую версию"));
    fireEvent.change(screen.getByLabelText("Главный вывод"), { target: { value: "Новый вывод" } });
    expect(leaving()).toBe(false);
    fireEvent.click(screen.getByText("Отмена"));
    expect(confirm).toHaveBeenCalledOnce();
    expect((screen.getByLabelText("Главный вывод") as HTMLTextAreaElement).value).toBe("Новый вывод");
    confirm.mockReturnValueOnce(true);
    fireEvent.click(screen.getByText("Отмена"));
    expect(screen.queryByText("Новый вывод")).toBeNull();
    expect(leaving()).toBe(true);
  });

  it("при закрытии заявки отменяет ожидающую проверку печати и не печатает по позднему ответу", async () => {
    const child = mockPrintWindow();
    const page = { lead_at: lead.lead_at, enabled: true, items: [approved], source: draft.source };
    let finish!: (value: typeof page) => void;
    const pending = new Promise<typeof page>((resolve) => { finish = resolve; });
    const listAuditProposals = vi.fn().mockResolvedValueOnce(page).mockReturnValueOnce(pending);
    const view = open({ listAuditProposals });
    fireEvent.click(await screen.findByText("Печать или сохранение в PDF"));
    view.unmount();
    expect(child.close).toHaveBeenCalledOnce();
    await act(async () => { finish(page); await pending; });
    expect(child.print).not.toHaveBeenCalled();
    expect(child.document.body.childElementCount).toBe(0);
  });

  it("показывает фактическую дату и ноль страниц отдельно от пропусков в данных новой проверки", async () => {
    const source = { ...draft.source, checked_at: null, page_sample: null, findings: [] };
    const saved = { ...draft, source: { ...draft.source, page_sample: 0,
      findings: [{ area: "search", status: "problem", title: "Карта сайта", summary: "" }] } };
    const listAuditProposals = vi.fn().mockResolvedValue({ lead_at: lead.lead_at, enabled: true, items: [saved], source });
    open({ listAuditProposals });
    const article = await screen.findByRole("article");
    expect(article.querySelector("time")?.getAttribute("datetime")).toBe(draft.source.checked_at);
    expect(within(article).getByText("Проверено страниц").nextElementSibling?.textContent).toBe("0");
    expect(article.textContent).toContain("Требует внимания. Источник не указан.");
    expect(article.textContent).not.toContain("В порядке");
    fireEvent.click(screen.getByText("Подготовить новую версию"));
    fireEvent.click(screen.getByText(/Данные проверки для предложения/));
    expect(screen.getByText("Дата не сохранена")).toBeTruthy();
    expect(screen.getByText("Размер выборки неизвестен")).toBeTruthy();
    expect(screen.getAllByText("Нет данных технических проверок по этому разделу.")).toHaveLength(2);
    expect(screen.getByText(draft.source.limits[0])).toBeTruthy();
  });

  it("не объявляет отсутствие измерений результатом проверки в документе и при печати", async () => {
    const child = mockPrintWindow();
    const source = {
      ...approved.source, checked_at: null, page_sample: null, findings: [
        { area: "search", title: "Карта сайта", status: "no_data", summary: "Файл sitemap.xml" },
        { area: "search", title: "Главная", status: "unknown", summary: "Ответ сервера" },
        { area: "ai", title: "Правила для роботов", status: "no_data", summary: "Файл robots.txt" },
      ],
    };
    const listAuditProposals = vi.fn().mockResolvedValue({
      enabled: true, lead_at: lead.lead_at, items: [{ ...approved, source }], source,
    });
    open({ listAuditProposals });
    const article = await screen.findByRole("article");
    expect(within(article).getAllByText("Нет данных технических проверок по этому разделу.")).toHaveLength(2);
    fireEvent.click(screen.getByText("Печать или сохранение в PDF"));
    await waitFor(() => expect(child.print).toHaveBeenCalledOnce());
    const printed = child.document.body;
    expect(printed.textContent).toEqual(article.textContent);
    expect(printed.querySelectorAll("h3")).toHaveLength(7);
    expect(printed.textContent).not.toMatch(/доступны технические наблюдения|В порядке|Требует внимания|Источник — Файл/);
    expect(printed.textContent).toContain("регион и список поисковых запросов");
  });

  it.each(["новая версия", "без изменений", "смена заявки"])(
    "после потери ответа проверяет список без повторной записи и потери ввода, результат — %s", async (result) => {
      const current = { lead_at: lead.lead_at, enabled: true, items: [draft], source: draft.source };
      const next = { ...draft, id: "proposal-2", version: 2 };
      const received = result === "смена заявки" ? { ...current, lead_at: "2026-12-11T09:20:00Z" }
        : result === "новая версия" ? { ...current, items: [next, draft] } : current;
      const listAuditProposals = vi.fn().mockResolvedValueOnce(current).mockResolvedValueOnce(received);
      const createAuditProposal = vi.fn().mockRejectedValue(new ApiRequestError("network", 0));
      open({ listAuditProposals, createAuditProposal });
      fireEvent.click(await screen.findByText("Подготовить новую версию"));
      fireEvent.change(screen.getByLabelText("Главный вывод"), { target: { value: "Рабочий текст" } });
      fireEvent.click(screen.getByText("Сохранить черновик"));
      const check = await screen.findByText("Проверить версии");
      expect((screen.getByText("Сохранить черновик") as HTMLButtonElement).disabled).toBe(true);
      fireEvent.click(check);
      if (result === "смена заявки") {
        await screen.findByText(/Заявка изменилась или больше недоступна/);
        expect(screen.queryByLabelText("Главный вывод")).toBeNull();
      } else {
        if (result === "новая версия") {
          fireEvent.click(await screen.findByText("Вернуться к редактированию"));
        } else {
          await screen.findByText(/Новых версий нет/);
        }
        expect((screen.getByLabelText("Главный вывод") as HTMLTextAreaElement).value).toBe("Рабочий текст");
        expect((screen.getByText("Сохранить черновик") as HTMLButtonElement).disabled).toBe(false);
      }
      expect(listAuditProposals).toHaveBeenCalledTimes(2);
      expect(createAuditProposal).toHaveBeenCalledTimes(1);
    },
  );

  it("ошибка заполнения сохраняет текст для исправления", async () => {
    const listAuditProposals = vi.fn().mockResolvedValue({ lead_at: lead.lead_at, enabled: true, items: [draft], source: draft.source });
    const createAuditProposal = vi.fn().mockRejectedValue(new ApiRequestError("bad_proposal", 400));
    open({ listAuditProposals, createAuditProposal });
    fireEvent.click(await screen.findByRole("button", { name: "Подготовить новую версию" }));
    fireEvent.click(screen.getByRole("button", { name: "Сохранить черновик" }));
    expect(await screen.findByText(/Заполните все поля/)).toBeTruthy();
    expect((screen.getByLabelText("Главный вывод") as HTMLTextAreaElement).value).toBe(draft.content.conclusion);
  });

  it("не советует менять расписание при отказе без времени в тексте", async () => {
    const listAuditProposals = vi.fn().mockResolvedValue({ lead_at: lead.lead_at, enabled: true, items: [draft], source: draft.source });
    const createAuditProposal = vi.fn().mockRejectedValue(new ApiRequestError("invalid_request", 422));
    open({ listAuditProposals, createAuditProposal });
    fireEvent.click(await screen.findByRole("button", { name: "Подготовить новую версию" }));
    fireEvent.change(screen.getByLabelText("Условия работы"), { target: { value: "Пишите на info@example.org" } });
    fireEvent.click(screen.getByText("Сохранить черновик"));
    const hint = await screen.findByText(/уберите контактные данные/);
    expect(hint.textContent).not.toContain("расписание");
  });

  it.each(["19.12 10.30 11.45", "29.12 10.30‑11.45"])("при отказе для %s подсказывает формат и дает сохранить исправление", async (schedule) => {
    const listAuditProposals = vi.fn().mockResolvedValue({ lead_at: lead.lead_at, enabled: true, items: [draft], source: draft.source });
    const terms = "19 декабря с 10:30 до 11:45";
    const content = { ...draft.content, terms };
    const createAuditProposal = vi.fn().mockRejectedValueOnce(new ApiRequestError("invalid_request", 422))
      .mockResolvedValueOnce({ ...draft, id: "proposal-2", version: 2, content });
    open({ listAuditProposals, createAuditProposal });
    fireEvent.click(await screen.findByRole("button", { name: "Подготовить новую версию" }));
    const field = screen.getByLabelText("Условия работы") as HTMLTextAreaElement;
    fireEvent.change(field, { target: { value: schedule } });
    fireEvent.click(screen.getByText("Сохранить черновик"));
    const hint = await screen.findByText(/Проверка может принять расписание за телефон/);
    expect(hint.textContent).toContain(terms);
    expect(field.value).toBe(schedule);
    fireEvent.change(field, { target: { value: terms } });
    fireEvent.click(screen.getByText("Сохранить черновик"));
    expect(await screen.findByText("Версия 2 · Черновик")).toBeTruthy();
    expect(createAuditProposal).toHaveBeenLastCalledWith(lead.id, content, lead.lead_at);
  });

  it("новая заявка с прежним идентификатором закрывает снимок и отменяет печать", async () => {
    const child = mockPrintWindow();
    const listAuditProposals = vi.fn()
      .mockResolvedValueOnce({ lead_at: lead.lead_at, enabled: true, items: [approved], source: draft.source })
      .mockResolvedValueOnce({ lead_at: "2026-12-11T09:20:00Z", enabled: true, items: [approved], source: draft.source });
    open({ listAuditProposals });
    fireEvent.click(await screen.findByRole("button", { name: "Печать или сохранение в PDF" }));
    expect(await screen.findByText(/Заявка изменилась или больше недоступна/)).toBeTruthy();
    expect(child.close).toHaveBeenCalledOnce();
    expect(child.print).not.toHaveBeenCalled();
    expect(screen.queryByRole("article", { name: "Документ для клиента" })).toBeNull();
  });

  it("ответ новой заявки не открывается в старой вкладке", async () => {
    const listAuditProposals = vi.fn().mockResolvedValue({ lead_at: "2026-12-11T09:20:00Z", enabled: true, items: [], source: draft.source });
    open({ listAuditProposals });
    expect(await screen.findByText(/Заявка изменилась или больше недоступна/)).toBeTruthy();
    expect(screen.queryByLabelText("Главный вывод")).toBeNull();
  });

  it("не смешивает заявки, различающиеся долями секунды", async () => {
    const old = { ...lead, lead_at: "2026-12-10T09:20:00.123400+00:00" };
    const listAuditProposals = vi.fn().mockResolvedValue({ lead_at: "2026-12-10T09:20:00.123900+00:00", enabled: true, items: [], source: draft.source });
    open({ listAuditProposals }, old);
    expect(await screen.findByText(/Заявка изменилась или больше недоступна/)).toBeTruthy();
    expect(screen.queryByLabelText("Главный вывод")).toBeNull();
  });

  it("при замене заявки с тем же идентификатором сбрасывает несохраненную форму", async () => {
    const newLead = { ...lead, lead_at: "2026-12-11T09:20:00Z" };
    const listAuditProposals = vi.fn()
      .mockResolvedValueOnce({ lead_at: lead.lead_at, enabled: true, items: [], source: draft.source })
      .mockResolvedValueOnce({ lead_at: newLead.lead_at, enabled: true, items: [], source: draft.source });
    const api = { listAuditProposals } as unknown as Api;
    const view = render(<ApiProvider api={api}><Proposal lead={lead} /></ApiProvider>);
    fireEvent.change(await screen.findByLabelText("Главный вывод"), { target: { value: "Старый черновик" } });
    view.rerender(<ApiProvider api={api}><Proposal lead={newLead} /></ApiProvider>);
    await waitFor(() => expect(listAuditProposals).toHaveBeenCalledTimes(2));
    await waitFor(() => expect((screen.getByLabelText("Главный вывод") as HTMLTextAreaElement).value).toBe(""));
  });

  it.each([
    { lead_at: lead.lead_at, enabled: false, items: [approved] },
    { lead_at: lead.lead_at, enabled: true, items: [{ ...approved, id: "proposal-2" }] },
    { lead_at: lead.lead_at, enabled: true, items: [draft] },
    { lead_at: lead.lead_at, enabled: true, items: [], hidden_versions: [approved.version] },
  ])("закрывает окно, если повторная проверка не подтвердила выбранную версию", async (snapshot) => {
    const child = mockPrintWindow();
    const listAuditProposals = vi.fn()
      .mockResolvedValueOnce({ lead_at: lead.lead_at, enabled: true, items: [approved], source: draft.source })
      .mockResolvedValueOnce({ ...snapshot, source: draft.source });
    open({ listAuditProposals });
    fireEvent.click(await screen.findByRole("button", { name: "Печать или сохранение в PDF" }));
    expect(await screen.findByText(/Заявка изменилась или больше недоступна/)).toBeTruthy();
    expect(screen.queryByRole("article", { name: "Документ для клиента" })).toBeNull();
    expect(child.close).toHaveBeenCalledOnce();
    expect(child.print).not.toHaveBeenCalled();
    expect(child.document.body.childElementCount).toBe(0);
  });
});
