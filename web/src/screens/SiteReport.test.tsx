import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { normalizeReportGroupLink, normalizeReportGroupState, normalizeSiteReport } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type SiteReport as Report, type SiteReportChat } from "../api/types";
import * as files from "../saveBlob";
import { SiteReport } from "./SiteReport";

const chat = (over: Partial<SiteReportChat> = {}): SiteReportChat => ({ id: "c1", type: "group", title: "Кухни", weekly: false, monthly: false, state: "active", sent: null, ...over });
const report = (over: Partial<Report> = {}): Report => ({
  week_start: "2026-12-14", week_end: "2026-12-20", waiting: null, bot: true,
  lines: ["Echo AI: отчет за неделю", "Сайт: example.ru", "Визиты без роботов (Метрика): 1 240, было 1 103, +12,4 %"], chats: [chat()], ...over,
});

function mount(api: Partial<Api>, owner = true) {
  const onSetup = vi.fn(), onClose = vi.fn();
  render(<ApiProvider api={api as Api}><SiteReport projectId="p2" host="example.ru" owner={owner} onSetup={onSetup} onClose={onClose} /></ApiProvider>);
  return { onSetup, onClose };
}

describe("отчет сайта в списке", () => {
  it("только группы: до отправки видны неделя и прежний адрес, числа по нажатию, новая неделя заменяет прежнюю", async () => {
    const old = report({ lines: ["Echo AI: отчет за неделю", "Сайт: staryi.ru", "Визиты: 5"], chats: [chat({ type: "supergroup" }), chat({ id: "c2", type: "private", title: null })] });
    const siteReport = vi.fn().mockResolvedValueOnce(old).mockResolvedValue({ ...old, week_start: "2026-12-21", week_end: "2026-12-27" });
    const sendSiteReport = vi.fn(async () => { throw new ApiRequestError("report_changed", 409); });
    render(<ApiProvider api={{ siteReport, sendSiteReport } as unknown as Api}><SiteReport projectId="p2" host="example.ru" owner groupsOnly /></ApiProvider>);
    const summary = await screen.findByText("Неделя 14.12.2026 - 20.12.2026");
    expect(screen.getByText("Числа прежнего адреса: staryi.ru")).toBeTruthy();
    expect(summary.closest("details")!.textContent).toContain("Визиты: 5");
    expect(screen.queryByText("Личный чат с ботом")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Отправить в Telegram" }));
    expect(await screen.findByText("Неделя 21.12.2026 - 27.12.2026")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: /^Отвязать/ }));
    expect(screen.getByText(/выключаются галочками выше/)).toBeTruthy();
  });

  it("только группы: без группы одна кнопка подключения, с группой другая, «Все уведомления» только когда чату нужна помощь", async () => {
    const show = (chats: SiteReportChat[]) => render(<ApiProvider api={{ siteReport: async () => report({ chats }) } as unknown as Api}><SiteReport projectId="p2" host="example.ru" owner groupsOnly onSetup={vi.fn()} /></ApiProvider>);
    const names = () => screen.queryAllByRole("button", { name: /группу|уведомления/ }).map((b) => b.textContent);
    show([]);
    expect(await screen.findByText(/нужна своя группа/)).toBeTruthy();
    expect(names()).toEqual(["Подключить группу"]);
    cleanup();
    show([chat({ weekly: true })]);
    await screen.findByText("Группа «Кухни»");
    expect(names()).toEqual(["Подключить другую группу"]);
    expect(screen.queryByText(/нужна своя группа/)).toBeNull();
    cleanup();
    show([chat({ weekly: true, state: "paused" })]);
    await screen.findByText("На паузе");
    expect(names()).toEqual(["Подключить другую группу", "Все уведомления"]);
    cleanup();
    show([chat({ weekly: true, state: "blocked" })]); // бота удалили: ту же группу подключают заново
    await screen.findByText("Бот не может писать");
    expect(names()).toEqual(["Подключить группу", "Все уведомления"]);
    cleanup();
    show([chat({ weekly: true, state: "stopped" })]); // в группе написали /stop: ее же подключают заново
    await screen.findByText("Бот не может писать");
    expect(names()).toEqual(["Подключить группу", "Все уведомления"]);
  });

  it("только группы: отказ «чатов уже 5» ведет в «Уведомления», где их отвязывают", async () => {
    const api = { siteReport: async () => report({ chats: [] }), connectReportGroup: async () => { throw new ApiRequestError("chat_limit", 409); } };
    render(<ApiProvider api={api as unknown as Api}><SiteReport projectId="p2" host="example.ru" owner groupsOnly onSetup={vi.fn()} /></ApiProvider>);
    await userEvent.click(await screen.findByRole("button", { name: "Подключить группу" }));
    expect((await screen.findByRole("alert")).textContent).toContain("5 чатов");
    expect(screen.getByRole("button", { name: "Все уведомления" })).toBeTruthy();
  });

  it("другую группу подключают, не снимая прежнюю, и экран говорит об этом до нажатия на ссылку", async () => {
    const connectReportGroup = vi.fn(async () => ({ id: "l1", link: "https://t.me/b?startgroup=c", expires_at: "2099-01-01T00:00:00Z" }));
    const cases: [Partial<SiteReportChat>, string, boolean][] = [
      [{ weekly: true }, "Подключить другую группу", true],
      [{ weekly: true, state: "paused" }, "Подключить другую группу", true], // снимут паузу, и отчеты пойдут снова
      [{ weekly: false }, "Подключить другую группу", false],
      [{ weekly: true, type: "private" }, "Подключить группу", false], // личный чат не группа
    ];
    for (const [over, label, warned] of cases) {
      mount({ siteReport: vi.fn(async () => report({ chats: [chat(over)] })), connectReportGroup, reportGroupState: vi.fn(async () => ({ state: "waiting" as const, chat: null })) });
      await userEvent.click(await screen.findByRole("button", { name: label }));
      await screen.findByRole("link", { name: "Добавить бота в группу" });
      expect(screen.queryByText(/Прежняя группа будет получать отчеты/) !== null).toBe(warned);
      cleanup();
    }
  });

  it("отчет не загрузился: можно повторить", async () => {
    mount({ siteReport: vi.fn().mockRejectedValueOnce(new Error("сбой")).mockResolvedValue(report()) });
    await userEvent.click(await screen.findByRole("button", { name: "Повторить" }));
    expect(await screen.findByText(/1 240/)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("показывает неделю, скачивает файл и отправляет в чат этого сайта", async () => {
    const save = vi.spyOn(files, "saveBlob").mockImplementation(() => {});
    const siteReport = vi.fn().mockResolvedValueOnce(report()).mockResolvedValue(report({ chats: [chat({ weekly: true, sent: "pending" })] }));
    const pdf = new Blob(["x"]);
    const api = { siteReport, siteReportPdf: vi.fn(async (_id: string, _week: string) => pdf), sendSiteReport: vi.fn(async () => ({ now: true })) };
    mount(api);
    const box = screen.getByRole("region", { name: "Отчет example.ru" });
    expect(await within(box).findByText(/1 240, было 1 103/)).toBeTruthy();
    expect(within(box).getByText("Неделя 14.12.2026 - 20.12.2026")).toBeTruthy();
    expect(within(box).queryByText(/прежнего адреса/)).toBeNull();
    expect(within(box).getByText(/«Отправить» включит и недельный/)).toBeTruthy();
    await userEvent.click(within(box).getByRole("button", { name: "Скачать PDF" }));
    await waitFor(() => expect(save).toHaveBeenCalledWith(pdf, "example.ru 2026-12-14.pdf"));
    await userEvent.click(within(box).getByRole("button", { name: "Отправить в Telegram" }));
    expect(api.sendSiteReport).toHaveBeenCalledWith("p2", "c1", "2026-12-14");
    expect(api.siteReportPdf).toHaveBeenCalledWith("p2", "2026-12-14");
    expect(await within(box).findByText(/поставлен в очередь/)).toBeTruthy();
    expect(await within(box).findByText("В очереди")).toBeTruthy();
    expect(within(box).queryByRole("button", { name: "Отправить в Telegram" })).toBeNull();
  });

  it("ночью честно говорит, что отчет придет утром", async () => {
    mount({ siteReport: vi.fn(async () => report()), sendSiteReport: vi.fn(async () => ({ now: false })) });
    await userEvent.click(await screen.findByRole("button", { name: "Отправить в Telegram" }));
    expect(await screen.findByText(/в ближайшие 10:00/)).toBeTruthy();
  });

  it("отказ сервера называет словами, отчет остается на экране", async () => {
    mount({ siteReport: vi.fn(async () => report()), sendSiteReport: vi.fn(async () => { throw new ApiRequestError("already_sent", 409); }) });
    await userEvent.click(await screen.findByRole("button", { name: "Отправить в Telegram" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Отчет за эту неделю в этот чат уже уходил.");
    expect(screen.getByText(/1 240/)).toBeTruthy();
  });

  it("собралась новая неделя: показывает ее и просит повторить, старую не отправляет", async () => {
    const siteReport = vi.fn().mockResolvedValueOnce(report()).mockResolvedValue(report({ week_start: "2026-12-21", week_end: "2026-12-27" }));
    mount({ siteReport, sendSiteReport: vi.fn(async () => { throw new ApiRequestError("report_changed", 409); }) });
    await userEvent.click(await screen.findByRole("button", { name: "Отправить в Telegram" }));
    expect(await screen.findByText("Неделя 21.12.2026 - 27.12.2026")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("Посмотрите его и повторите");
  });

  it("неудачную отправку называет и дает повторить, без бота объясняет неактивную кнопку", async () => {
    mount({ siteReport: vi.fn(async () => report({ bot: false, chats: [chat({ sent: "failed" })] })) });
    const button = await screen.findByRole<HTMLButtonElement>("button", { name: "Отправить в Telegram" });
    expect(button.disabled).toBe(true);
    expect(screen.getByText(/Прошлая отправка не удалась/)).toBeTruthy();
    expect(screen.getByText("Telegram-бот еще не подключен.")).toBeTruthy();
  });

  it("отмененную отправку сбоем не называет", async () => {
    mount({ siteReport: vi.fn(async () => report({ chats: [chat({ sent: "cancelled" })] })) });
    expect(await screen.findByText(/Прошлая отправка отменена/)).toBeTruthy();
    expect(screen.queryByText(/не удалась/)).toBeNull();
  });

  it("после смены адреса называет прежний и в тексте, и в имени файла", async () => {
    const save = vi.spyOn(files, "saveBlob").mockImplementation(() => {});
    const lines = ["Echo AI: отчет за неделю", "Сайт: www.old.example", "Визиты без роботов (Метрика): 5"];
    mount({ siteReport: vi.fn(async () => report({ lines })), siteReportPdf: vi.fn(async () => new Blob(["x"])) });
    expect(await screen.findByText("Числа прежнего адреса: old.example")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Скачать PDF" }));
    await waitFor(() => expect(save).toHaveBeenLastCalledWith(expect.anything(), "old.example 2026-12-14.pdf"));
  });

  it("остальные уведомления открываются в кабинете сайта", async () => {
    const { onSetup } = mount({ siteReport: vi.fn(async () => report({ chats: [] })) });
    await userEvent.click(await screen.findByRole("button", { name: "Все уведомления" }));
    expect(onSetup).toHaveBeenCalled();
  });

  describe("группа Telegram", () => {
    const link = () => ({ id: "l1", link: "https://t.me/echo_bot?startgroup=abc", expires_at: new Date(Date.now() + 1_800_000).toISOString() });
    beforeEach(() => { vi.useFakeTimers({ shouldAdvanceTime: true }); });
    afterEach(() => { vi.useRealTimers(); });
    const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

    const show = (api: Partial<Api>, onChats = vi.fn(), onInvite = vi.fn()) => {
      render(<ApiProvider api={api as Api}><SiteReport projectId="p2" host="example.ru" owner onSetup={vi.fn()} onClose={vi.fn()} onChats={onChats} onInvite={onInvite} /></ApiProvider>);
      return { onChats, onInvite };
    };

    it("ссылка открывает Telegram, экран сам узнает о подключении и перестает спрашивать", async () => {
      const siteReport = vi.fn().mockResolvedValueOnce(report({ week_start: null, lines: [], chats: [] })).mockResolvedValue(report({ chats: [chat({ title: "Клиент", weekly: true, state: "paused" })] }));
      const reportGroupState = vi.fn().mockResolvedValueOnce({ state: "waiting", chat: null }).mockRejectedValueOnce(new ApiRequestError("network", 0))
        .mockResolvedValue({ state: "connected", chat: { type: "group", title: "Клиент" } });
      const connectReportGroup = vi.fn(async () => link());
      const { onChats, onInvite } = show({ siteReport, connectReportGroup, reportGroupState });
      fireEvent.click(await screen.findByRole("button", { name: "Подключить группу" }));
      const open = await screen.findByRole("link", { name: "Добавить бота в группу" });
      expect(open.getAttribute("href")).toBe("https://t.me/echo_bot?startgroup=abc");
      expect(connectReportGroup).toHaveBeenCalledWith("p2");
      expect(onInvite).toHaveBeenCalledTimes(1);
      await wait(8100); // еще ждем, затем сбой одного чтения: ожидание не прервано
      expect(reportGroupState).toHaveBeenCalledWith("p2", "l1");
      expect(screen.queryByRole("link", { name: "Добавить бота в группу" })).toBeTruthy();
      expect(screen.queryByRole("alert")).toBeNull();
      expect(onChats).not.toHaveBeenCalled();
      await wait(4100);
      expect(screen.getByText("Подключено: Группа «Клиент».")).toBeTruthy();
      expect(await screen.findByText("На паузе")).toBeTruthy();
      expect(screen.queryByRole("link", { name: "Добавить бота в группу" })).toBeNull();
      expect(onChats).toHaveBeenCalledTimes(1);
      await wait(20_000);
      expect(reportGroupState).toHaveBeenCalledTimes(3);
    });

    it.each([["refused", "занята другим сайтом"], ["expired", "Ссылка устарела"]] as const)("ссылка больше не действует (%s): можно взять новую", async (state, text) => {
      const { onChats } = show({ siteReport: vi.fn(async () => report({ chats: [] })), connectReportGroup: vi.fn(async () => link()), reportGroupState: vi.fn(async () => ({ state, chat: null })) });
      fireEvent.click(await screen.findByRole("button", { name: "Подключить группу" }));
      await screen.findByRole("link", { name: "Добавить бота в группу" });
      await wait(4100);
      expect(screen.getByRole("alert").textContent).toContain(text);
      expect(screen.getByRole("button", { name: "Подключить группу" })).toBeTruthy();
      expect(onChats).not.toHaveBeenCalled();
    });

    it("отвязка спрашивает подтверждение и убирает только этот чат", async () => {
      const disconnectReportChat = vi.fn(async () => {});
      mount({ siteReport: vi.fn(async () => report({ chats: [chat({ weekly: true }), chat({ id: "c2", title: "Вторая", weekly: true })] })), disconnectReportChat });
      fireEvent.click(await screen.findByRole("button", { name: "Отвязать: Группа «Кухни»" }));
      expect(disconnectReportChat).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "Да, отвязать" }));
      await waitFor(() => expect(screen.queryByRole("button", { name: "Отвязать: Группа «Кухни»" })).toBeNull());
      expect(disconnectReportChat).toHaveBeenCalledWith("p2", "c1");
      expect(screen.getByRole("button", { name: "Отвязать: Группа «Вторая»" })).toBeTruthy();
    });

    it("участнику и без бота подключать нечем, отказ назван словами", async () => {
      mount({ siteReport: vi.fn(async () => report({ chats: [] })) }, false);
      await screen.findByRole("button", { name: "Скачать PDF" });
      expect(screen.queryByRole("button", { name: /Подключить|Отвязать/ })).toBeNull();
      cleanup();
      mount({ siteReport: vi.fn(async () => report({ chats: [], bot: false })) });
      expect((await screen.findByRole("button", { name: "Подключить группу" }) as HTMLButtonElement).disabled).toBe(true);
      cleanup();
      mount({ siteReport: vi.fn(async () => report({ chats: [chat()] })), sendSiteReport: vi.fn(async () => { throw new ApiRequestError("group_busy", 409); }) });
      fireEvent.click(await screen.findByRole("button", { name: "Отправить в Telegram" }));
      expect((await screen.findByRole("alert")).textContent).toContain("своя группа");
    });

    it("чужой адрес вместо Telegram не открываем", () => {
      const expires_at = link().expires_at;
      expect(normalizeReportGroupLink(link()).link).toContain("t.me");
      for (const bad of ["https://t.me.evil.example/x", "javascript:alert(1)", null]) expect(() => normalizeReportGroupLink({ id: "l1", link: bad, expires_at })).toThrow();
      expect(() => normalizeReportGroupLink({ id: "l1", link: "https://t.me/x", expires_at: "завтра" })).toThrow();
      expect(normalizeReportGroupState({ state: "connected", chat: { type: "group", title: "К" } })).toEqual({ state: "connected", chat: { type: "group", title: "К" } });
      expect(normalizeReportGroupState({ state: "новое" })).toEqual({ state: "waiting", chat: null });
    });
  });

  it("чат на паузе и заблокированный только названы", async () => {
    mount({ siteReport: vi.fn(async () => report({ chats: [chat({ state: "paused" }), chat({ id: "c2", type: "private", title: null, state: "blocked" })] })) }, false);
    expect(await screen.findByText("На паузе")).toBeTruthy();
    expect(screen.getByText("Бот не может писать")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Telegram|Чаты/ })).toBeNull();
  });

  it("нет собранной недели: причина вместо пустого отчета и файла", async () => {
    mount({ siteReport: vi.fn(async () => report({ week_start: null, week_end: null, lines: [], waiting: "waiting", chats: [chat()] })) });
    expect(await screen.findByText(/еще собирается/)).toBeTruthy();
    cleanup();
    const next = { week_start: "2026-12-21", week_end: "2026-12-27", ready_on: "2026-12-30", first: true };
    mount({ siteReport: vi.fn(async () => normalizeSiteReport({ waiting: "waiting", expected: next })) });
    expect(await screen.findByText("Первый отчет будет за неделю 21.12.2026 - 27.12.2026, ожидаем 30.12.2026.")).toBeTruthy();
    cleanup();
    mount({ siteReport: vi.fn(async () => normalizeSiteReport({ waiting: "waiting", expected: { ...next, first: false } })) });
    expect(await screen.findByText("Отчет за неделю 21.12.2026 - 27.12.2026, ожидаем 30.12.2026.")).toBeTruthy();
    expect(normalizeSiteReport({ waiting: "waiting", expected: { ...next, ready_on: null } }).expected).toBeNull();
    expect(screen.queryByRole("button", { name: /PDF|Отправить/ })).toBeNull();
  });

  it("отчеты включают галочками, выбор уходит целиком, при отказе остается прежний", async () => {
    let server = chat({ weekly: true, monthly: true });
    const chooseReports = vi.fn(async (_p: string, _c: string, choice: { weekly: boolean; monthly: boolean }) => { server = { ...server, ...choice }; });
    mount({ siteReport: vi.fn(async () => report({ chats: [server] })), chooseReports });
    const box = (name: string) => screen.getByRole<HTMLInputElement>("checkbox", { name });
    await waitFor(() => expect(box("Недельный").checked && box("Месячный").checked).toBe(true));
    await userEvent.click(box("Недельный"));
    expect(chooseReports).toHaveBeenLastCalledWith("p2", "c1", { weekly: false, monthly: true });
    await waitFor(() => expect([box("Недельный").checked, box("Месячный").checked, box("Месячный").disabled]).toEqual([false, true, false]));
    chooseReports.mockRejectedValueOnce(new ApiRequestError("group_busy", 409));
    await userEvent.click(box("Недельный"));
    expect((await screen.findByRole("alert")).textContent).toContain("уже подключен другой сайт");
    expect(box("Недельный").checked).toBe(false);
  });

  it("тему группы указывают ссылкой, при отказе она остается прежней, можно вернуть общий чат", async () => {
    const chooseReportTopic = vi.fn().mockRejectedValueOnce(new ApiRequestError("topic_other_group", 409))
      .mockResolvedValueOnce({ thread_id: 77 }).mockResolvedValueOnce({ thread_id: 77 }).mockResolvedValueOnce({ thread_id: null });
    mount({ siteReport: vi.fn(async () => report({ chats: [chat({ type: "supergroup" }), chat({ id: "c2", type: "private", title: null }), chat({ id: "c3", state: "blocked" })] })), chooseReportTopic });
    expect(await screen.findAllByText("Бот пишет в общий чат группы")).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Указать тему" }));
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Сохранить тему" }).disabled).toBe(true);
    await userEvent.type(screen.getByLabelText("Ссылка на тему"), " https://t.me/c/1/77 {Enter}");
    expect(chooseReportTopic).toHaveBeenLastCalledWith("p2", "c1", "https://t.me/c/1/77");
    expect((await screen.findByRole("alert")).textContent).toContain("в другую группу");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить тему" }));
    expect(await screen.findByText("Бот пишет в тему № 77")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Сменить тему" }));
    await userEvent.type(screen.getByLabelText("Ссылка на тему"), "https://t.me/c/1/77{Enter}");
    expect(await screen.findByText("Бот уже пишет в эту тему.")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Сменить тему" }));
    await userEvent.click(screen.getByRole("button", { name: "Писать в общий чат" }));
    expect(chooseReportTopic).toHaveBeenLastCalledWith("p2", "c1", "");
    expect(await screen.findByText("Бот пишет в общий чат группы")).toBeTruthy();
  });

  it("номер темы из ответа сервера не теряется", () => {
    const row = { id: "c1", type: "supergroup", state: "active" };
    expect(normalizeSiteReport({ chats: [{ ...row, thread_id: 77 }, row] }).chats.map((c) => c.thread_id)).toEqual([77, null]);
    const url = "https://t.me/c/1234567890/77";
    expect(normalizeSiteReport({ chats: [{ ...row, url }, { ...row, url: "javascript:alert(1)" }, row] }).chats.map((c) => c.url)).toEqual([url, null, null]);
  });

  it("пример отправляется без отчета с числами, в остановленный чат его не предлагаем", async () => {
    const sendReportSample = vi.fn().mockResolvedValueOnce({ now: true }).mockResolvedValueOnce({ now: false }).mockRejectedValueOnce(new ApiRequestError("already_queued", 409));
    mount({ siteReport: vi.fn(async () => report({ week_start: null, week_end: null, lines: [], waiting: "waiting", chats: [chat(), chat({ id: "c2", state: "blocked" })] })), sendReportSample });
    await screen.findAllByText("Группа «Кухни»");
    const [button, ...rest] = screen.getAllByRole("button", { name: "Прислать пример" });
    expect(rest).toEqual([]);
    await userEvent.click(button);
    expect(sendReportSample).toHaveBeenCalledWith("p2", "c1");
    expect((await screen.findByRole("status")).textContent).toContain("Пример с вымышленными числами");
    await userEvent.click(button);
    expect((await screen.findByRole("status")).textContent).toContain("ближайшие 10:00");
    await userEvent.click(button);
    expect((await screen.findByRole("alert")).textContent).toContain("уже в очереди");
  });

  it("незнакомое состояние чата не дает кнопки отправки", () => {
    const got = normalizeSiteReport({ week_start: "2026-12-14", week_end: "2026-12-20", lines: ["a", 5], chats: [{ id: "x", type: "robot", state: "new" }] });
    expect(got.chats[0]).toMatchObject({ type: "private", state: "blocked", weekly: false, sent: null });
    expect(got.lines).toEqual(["a"]);
    expect(normalizeSiteReport({ week_start: null, lines: ["a"] })).toMatchObject({ week_start: null, lines: [], chats: [] });
  });
});
