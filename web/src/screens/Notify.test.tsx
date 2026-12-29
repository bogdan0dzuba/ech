import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeMailNotify, normalizeNotifyChat, normalizeNotifyCode, normalizeNotifyOverview } from "../api/client";
import { ApiRequestError, type Api, type Me, type NotifyChat, type NotifyOverview } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Notify from "./Notify";
import { chatState, leftText } from "./notifyModel";

const owner: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};
/** Строка экрана по названию: раскрыта ли она. */
const row = (title: string) => screen.getByText((t, el) => el?.className === "set-name" && t.includes(title)).closest("details") as HTMLDetailsElement;
const chat = (over: Partial<NotifyChat> = {}): NotifyChat => ({
  id: "n1",
  chat_type: "supergroup",
  title: "Команда сайта",
  status: "active",
  status_reason: null,
  needs_relink: false,
  frequency: "daily1",
  kinds: ["published"],
  consent_at: "2026-12-09T09:00:00Z",
  paused: false,
  linked_at: "2026-12-09T09:00:00Z",
  last_sent_at: null,
  ...over,
});
const overview = (chats: NotifyChat[] = [chat()], over: Partial<NotifyOverview> = {}): NotifyOverview => ({
  configured: true,
  bot: "@echo_ai_notify_bot",
  frequencies: ["daily1", "daily2", "daily3", "weekly"],
  kinds: [
    { kind: "published", available: true },
    { kind: "awaiting", available: true },
    { kind: "connections", available: true },
    { kind: "weekly_report", available: true },
    { kind: "positions", available: false },
  ],
  max_chats: 5,
  chats,
  ...over,
});

function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}
async function show(over: Record<string, unknown> = {}, me: Me = owner, data: NotifyOverview = overview()) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    notifyOverview: vi.fn().mockResolvedValue(data),
    getMailNotify: vi.fn().mockResolvedValue({ available: false, address: null, on: false }),
    setMailNotify: vi.fn(),
    notifyNewCode: vi.fn(),
    notifyPatchChat: vi.fn(),
    notifyUnlinkChat: vi.fn().mockResolvedValue(undefined),
    ...over,
  } as unknown as Api & Record<string, ReturnType<typeof vi.fn>>;
  render(
    <ApiProvider api={api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready>
            <Notify />
          </Ready>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Уведомления" });
  return api;
}
afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("экран «Уведомления»", () => {
  it("чат показан с частотой и видами; «Сохранить» недоступно, пока выбор не менялся", async () => {
    await show();
    const a = within(await screen.findByRole("article", { name: /Команда сайта/ }));
    expect(screen.getByText("Работает")).toBeTruthy();
    expect(row("Команда сайта").open).toBe(false); // работает: строка свернута
    expect((a.getByLabelText("Раз в день, в 10:00") as HTMLInputElement).checked).toBe(true);
    expect((a.getByLabelText(/Опубликованные статьи/) as HTMLInputElement).checked).toBe(true);
    expect(a.queryByLabelText(/Позиции в поиске/)).toBeNull(); // такой сводки еще нет: не показываем
    expect((a.getByRole("button", { name: "Сохранить" }) as HTMLButtonElement).disabled).toBe(true);
    expect(a.getByText("еще не было")).toBeTruthy();
  });

  it("сохранение шлет только выбранное и обновляет карточку", async () => {
    const patch = vi.fn().mockResolvedValue(chat({ frequency: "weekly", kinds: ["published", "awaiting"] }));
    const api = await show({ notifyPatchChat: patch });
    const a = within(await screen.findByRole("article", { name: /Команда сайта/ }));
    await userEvent.click(a.getByLabelText("Раз в неделю, в понедельник в 10:00"));
    await userEvent.click(a.getByLabelText(/Статьи на согласовании и план/));
    await userEvent.click(a.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(api.notifyPatchChat).toHaveBeenCalledWith("n1", { frequency: "weekly", kinds: ["published", "awaiting"] }));
    await waitFor(() => expect((a.getByRole("button", { name: "Сохранить" }) as HTMLButtonElement).disabled).toBe(true));
  });

  it("новый чат без согласия: ничего не отмечено заранее, кнопка про разрешение, пауза скрыта", async () => {
    const patch = vi.fn().mockResolvedValue(chat({ kinds: ["connections"], consent_at: "2026-12-09T10:00:00Z" }));
    await show({ notifyPatchChat: patch }, owner, overview([chat({ kinds: [], consent_at: null })]));
    const a = within(await screen.findByRole("article", { name: /Команда сайта/ }));
    expect(screen.getByText("Ждет вашего выбора")).toBeTruthy();
    expect(row("Команда сайта").open).toBe(true); // нужно действие: раскрыта сразу
    for (const cb of a.getAllByRole("checkbox")) expect((cb as HTMLInputElement).checked).toBe(false);
    expect(a.queryByRole("button", { name: "Пауза" })).toBeNull();
    expect(a.getByText(/Сохранив выбор, вы разрешаете/)).toBeTruthy();
    expect((a.getByRole("button", { name: "Сохранить и разрешить" }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(a.getByLabelText(/Подключения, которым нужно действие/));
    await userEvent.click(a.getByRole("button", { name: "Сохранить и разрешить" }));
    await waitFor(() => expect(patch).toHaveBeenCalledWith("n1", { kinds: ["connections"] }));
  });

  it("недельный отчет выключен по умолчанию, предупреждает про числа сайта и сохраняется отдельной галочкой", async () => {
    const patch = vi.fn().mockResolvedValue(chat({ kinds: ["published", "weekly_report"] }));
    await show({ notifyPatchChat: patch });
    const a = within(await screen.findByRole("article", { name: /Команда сайта/ }));
    const box = a.getByLabelText(/Недельный отчет по сайту/) as HTMLInputElement;
    expect(box.checked).toBe(false);
    expect(a.getByText(/Показы и клики Яндекса, визиты, заявки, вышедшие статьи\. Числа видят все участники чата/)).toBeTruthy();
    expect(a.getByText(/Сводки увидят все участники чата/)).toBeTruthy();
    await userEvent.click(box);
    await userEvent.click(a.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(patch).toHaveBeenCalledWith("n1", { kinds: ["published", "weekly_report"] }));
  });

  it("согласие называет все, что уходит в чат, в том числе числа недельного отчета", async () => {
    await show({}, owner, overview([chat({ consent_at: null, kinds: [] })]));
    const text = (await screen.findByText(/вы разрешаете Echo AI присылать/)).textContent!;
    for (const part of ["названия и адреса статей", "статусы", "показы, клики, визиты и заявки", "Разовую просьбу", "все участники чата", "/stop"]) expect(text).toContain(part);
  });

  it.each([
    ["нет согласия", { consent_at: null }],
    ["ничего не выбрано", { kinds: [] }],
  ])("%s: строка чата раскрыта сразу", async (_, over) => {
    await show({}, owner, overview([chat(over)]));
    await screen.findByRole("article", { name: /Команда сайта/ });
    expect(row("Команда сайта").open).toBe(true);
  });

  it("выбранная ранее сводка видна, даже если ее больше нельзя выбрать; потерянный чат не занимает место", async () => {
    await show({}, owner, overview([chat({ kinds: ["positions"] }), chat({ id: "n2", title: "Второй", status: "blocked", needs_relink: true })]));
    const a = within(await screen.findByRole("article", { name: /Команда сайта/ }));
    expect((a.getByLabelText(/Позиции в поиске/) as HTMLInputElement).checked).toBe(true);
    expect(row("Добавить чат").querySelector(".set-value")!.textContent).toBe("1 из 5");
  });

  it("пауза и «Включить снова»", async () => {
    const patch = vi.fn().mockResolvedValueOnce(chat({ paused: true })).mockResolvedValueOnce(chat());
    await show({ notifyPatchChat: patch });
    const a = within(await screen.findByRole("article", { name: /Команда сайта/ }));
    await userEvent.click(a.getByRole("button", { name: "Пауза" }));
    await screen.findByText("На паузе");
    expect(patch).toHaveBeenLastCalledWith("n1", { paused: true });
    await userEvent.click(a.getByRole("button", { name: "Включить снова" }));
    await screen.findByText("Работает");
    expect(patch).toHaveBeenLastCalledWith("n1", { paused: false });
  });

  it("отвязка: сначала подтверждение, потом чат исчезает", async () => {
    const api = await show();
    const a = within(await screen.findByRole("article", { name: /Команда сайта/ }));
    await userEvent.click(a.getByRole("button", { name: "Отвязать" }));
    expect(api.notifyUnlinkChat).not.toHaveBeenCalled();
    await userEvent.click(a.getByRole("button", { name: "Да, отвязать" }));
    await waitFor(() => expect(api.notifyUnlinkChat).toHaveBeenCalledWith("n1"));
    await waitFor(() => expect(screen.queryByRole("article")).toBeNull());
    expect(row("Подключить Telegram").open).toBe(true);
  });

  it("бот заблокирован: понятная причина и «Привязать заново», настроек нет", async () => {
    await show({}, owner, overview([chat({ status: "blocked", needs_relink: true })]));
    const a = within(await screen.findByRole("article", { name: /Команда сайта/ }));
    expect(screen.getByText("Бот не может писать")).toBeTruthy();
    expect(row("Команда сайта").open).toBe(true);
    expect(a.getByRole("button", { name: "Привязать заново" })).toBeTruthy();
    expect(a.queryByRole("checkbox")).toBeNull();
    expect(a.queryByRole("button", { name: "Сохранить" })).toBeNull();
    expect(row("Добавить чат").open).toBe(false);
    await userEvent.click(a.getByRole("button", { name: "Привязать заново" }));
    expect(row("Добавить чат").open).toBe(true);
    expect((screen.getByLabelText("Группа") as HTMLInputElement).checked).toBe(true);
    row("Добавить чат").open = false; // свернул и нажал еще раз
    await userEvent.click(a.getByRole("button", { name: "Привязать заново" }));
    await waitFor(() => expect(row("Добавить чат").open).toBe(true));
  });

  it("код привязки: личный чат дает ссылку t.me, группа не получает код в тексте", async () => {
    const issue = vi.fn().mockResolvedValue({
      code: "ABCDEFGHIJKLMNOPQRSTUV",
      link: "https://t.me/echo_ai_notify_bot?start=ABCDEFGHIJKLMNOPQRSTUV",
      purpose: "private",
      expires_at: new Date(Date.now() + 30 * 60_000).toISOString(),
      instruction: "Откройте ссылку в Telegram и нажмите «Start».",
    });
    await show({ notifyNewCode: issue }, owner, overview([]));
    expect(await screen.findByText("Подключить Telegram")).toBeTruthy();
    expect(row("Подключить Telegram").open).toBe(true);
    expect((screen.getByRole("button", { name: "Получить код" }) as HTMLButtonElement).disabled).toBe(true); // сначала выбрать, куда
    await userEvent.click(screen.getByLabelText(/Личный чат/));
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    const open = await screen.findByRole("link", { name: "Открыть в Telegram" });
    expect(open.getAttribute("href")).toBe("https://t.me/echo_ai_notify_bot?start=ABCDEFGHIJKLMNOPQRSTUV");
    expect(open.getAttribute("rel")).toContain("noopener");
    expect(issue).toHaveBeenCalledWith("private");
    expect(screen.getByText(/Код действует еще 29:5\d|Код действует еще 30:00/)).toBeTruthy();
    expect(screen.queryByTestId("notify-code")).toBeNull(); // у личного чата код только внутри ссылки
  });

  it("канал: код показан текстом «/start код» для публикации, ссылки нет", async () => {
    const issue = vi.fn().mockResolvedValue({
      code: "CHANNELCODE0123456789",
      link: null,
      purpose: "channel",
      expires_at: new Date(Date.now() + 30 * 60_000).toISOString(),
      instruction: "Сначала добавьте бота администратором канала.",
    });
    await show({ notifyNewCode: issue }, owner, overview([]));
    await userEvent.click(await screen.findByLabelText(/Канал/));
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    expect((await screen.findByTestId("notify-code")).textContent).toBe("/start CHANNELCODE0123456789");
    expect(screen.queryByRole("link", { name: "Открыть в Telegram" })).toBeNull();
  });

  it("привязка видна сама: пока код действует, список обновляется и код убирается", async () => {
    const issue = vi.fn().mockResolvedValue({
      code: "ABCDEFGHIJKLMNOPQRSTUV",
      link: "https://t.me/echo_ai_notify_bot?start=ABCDEFGHIJKLMNOPQRSTUV",
      purpose: "private",
      expires_at: new Date(Date.now() + 30 * 60_000).toISOString(),
      instruction: "Откройте ссылку.",
    });
    const list = vi.fn().mockResolvedValueOnce(overview([])).mockResolvedValueOnce(overview([])).mockResolvedValue(overview([chat({ id: "n2", chat_type: "private", title: null, kinds: [], consent_at: null })]));
    await show({ notifyNewCode: issue, notifyOverview: list }, owner, overview([]));
    await screen.findByText("Подключить Telegram");
    await userEvent.click(screen.getByLabelText(/Личный чат/));
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await screen.findByRole("link", { name: "Открыть в Telegram" });
    await screen.findByRole("article", { name: "Личный чат с ботом" }, { timeout: 9000 });
    expect(screen.queryByRole("link", { name: "Открыть в Telegram" })).toBeNull();
  }, 15000);

  it("не показывает поздно полученный код после смены получателя", async () => {
    let finish!: (value: unknown) => void;
    const issue = vi.fn().mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    await show({ notifyNewCode: issue }, owner, overview([]));
    await userEvent.click(await screen.findByLabelText(/Личный чат/));
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await waitFor(() => expect(issue).toHaveBeenCalledWith("private"));
    await userEvent.click(screen.getByLabelText(/Канал/));
    await act(async () => finish({ purpose: "private", code: "OLD", link: "https://t.me/example_bot?start=OLD",
      expires_at: new Date(Date.now() + 30000).toISOString() }));
    expect(screen.queryByRole("link", { name: "Открыть в Telegram" })).toBeNull();
    expect((screen.getByRole("button", { name: "Получить код" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("переживает сбой опроса и появление другой группы, а при потере доступа убирает код", async () => {
    const list = vi.fn().mockResolvedValueOnce(overview([])).mockResolvedValueOnce(overview([]))
      .mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValueOnce(overview([chat()]))
      .mockRejectedValueOnce(new ApiRequestError("owner_only", 403));
    const issue = vi.fn().mockResolvedValue({ purpose: "private", code: "ONCE", link: "https://t.me/example_bot?start=ONCE",
      expires_at: new Date(Date.now() + 300000).toISOString(), instruction: "Нажмите Start" });
    await show({ notifyOverview: list, notifyNewCode: issue }, owner, overview([]));
    await userEvent.click(await screen.findByLabelText(/Личный чат/));
    const button = screen.getByRole("button", { name: "Получить код" });
    vi.useFakeTimers();
    await act(async () => button.click());
    const poll = () => act(async () => { await vi.advanceTimersByTimeAsync(4000); });
    await poll();
    expect(screen.getByText(/Не удалось проверить привязку/)).toBeTruthy();
    await poll();
    expect(screen.queryByText(/Не удалось проверить привязку/)).toBeNull();
    expect(screen.getByRole("link", { name: "Открыть в Telegram" })).toBeTruthy();
    await poll();
    expect(screen.queryByRole("link", { name: "Открыть в Telegram" })).toBeNull();
    expect(screen.queryByRole("article")).toBeNull();
    expect(issue).toHaveBeenCalledTimes(1);
  });

  it("лимит кодов: понятный текст, а не код ошибки", async () => {
    const issue = vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429));
    await show({ notifyNewCode: issue }, owner, overview([]));
    await userEvent.click(await screen.findByLabelText(/Группа/));
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await screen.findByText(/не больше 10 в час/);
    expect(document.body.textContent).not.toContain("rate_limited");
  });

  it("бот не подключен: привязывать нечего, форм нет", async () => {
    await show({}, owner, overview([], { configured: false, bot: null }));
    await screen.findByText(/Telegram-бот сейчас не подключен/);
    expect(screen.queryByRole("button", { name: "Получить код" })).toBeNull();
  });

  it("бот удален, чаты остались: чаты видны и отвязываются, нового кода и «Привязать заново» нет", async () => {
    await show({}, owner, overview([chat({ status: "blocked", needs_relink: true })], { configured: false, bot: null }));
    await screen.findByText(/новый чат привязать нельзя/);
    const a = within(await screen.findByRole("article", { name: /Команда сайта/ }));
    expect(a.getByRole("button", { name: "Отвязать" })).toBeTruthy();
    expect(a.queryByRole("button", { name: "Привязать заново" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Получить код" })).toBeNull();
  });

  it("пока код действует, отвязка другого чата его не гасит", async () => {
    const issue = vi.fn().mockResolvedValue({
      code: "ABCDEFGHIJKLMNOPQRSTUV",
      link: "https://t.me/echo_ai_notify_bot?start=ABCDEFGHIJKLMNOPQRSTUV",
      purpose: "private",
      expires_at: new Date(Date.now() + 30 * 60_000).toISOString(),
      instruction: "Откройте ссылку.",
    });
    // при выдаче кода чат был, на опросе его уже нет (отвязали), нового чата нет
    const list = vi.fn().mockResolvedValueOnce(overview()).mockResolvedValueOnce(overview()).mockResolvedValue(overview([]));
    await show({ notifyNewCode: issue, notifyOverview: list });
    await screen.findByRole("article", { name: /Команда сайта/ });
    await userEvent.click(screen.getByLabelText(/Личный чат/));
    await userEvent.click(screen.getByRole("button", { name: "Получить код" }));
    await screen.findByRole("link", { name: "Открыть в Telegram" });
    await new Promise((r) => setTimeout(r, 4600)); // один опрос списка
    expect(list.mock.calls.length).toBeGreaterThanOrEqual(3);
    expect(screen.getByRole("link", { name: "Открыть в Telegram" })).toBeTruthy();
    expect(screen.queryByText(/Новый чат в списке/)).toBeNull();
  }, 15000);

  it("не владелец: запросов нет, понятное объяснение", async () => {
    const api = await show({}, { ...owner, membership_role: "member" });
    await screen.findByText("Настраивает владелец");
    expect(api.notifyOverview).not.toHaveBeenCalled();
  });

  it("клиент, чей сайт ведет сотрудник: только письма, о чатах не спрашиваем", async () => {
    const api = await show({ getMailNotify: vi.fn().mockResolvedValue({ available: true, address: "a@example.ru", on: true, reports: true, reports_on: true }) }, { ...owner, membership_role: "member", decides: true });
    expect(await screen.findByLabelText("Присылать на a@example.ru, когда нужно ваше действие")).toBeTruthy();
    expect(screen.queryByText(/подключение перестало работать|Настраивает владелец|Сводки в Telegram/)).toBeNull();
    expect(api.notifyOverview).not.toHaveBeenCalled();
  });

  it("сбой загрузки: «Повторить»", async () => {
    const list = vi.fn().mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue(overview());
    await show({ notifyOverview: list });
    await screen.findByText("Не удалось загрузить уведомления");
    await userEvent.click(screen.getByRole("button", { name: "Повторить" }));
    await screen.findByRole("article", { name: /Команда сайта/ });
  });
});

describe("notifyModel.ts и разбор ответов", () => {
  it("chatState: недоставляемое главнее настроек", () => {
    expect(chatState(chat({ status: "blocked" })).label).toBe("Бот не может писать");
    expect(chatState(chat({ status: "stopped" })).label).toBe("Остановлен в Telegram");
    expect(chatState(chat({ paused: true })).label).toBe("На паузе");
    expect(chatState(chat({ kinds: [] })).label).toBe("Ждет вашего выбора");
    expect(chatState(chat({ consent_at: null })).label).toBe("Ждет вашего выбора");
    expect(chatState(chat()).label).toBe("Работает");
  });
  it("leftText", () => {
    const t = Date.parse("2026-12-09T10:30:00Z");
    expect(leftText("2026-12-09T11:00:00Z", t)).toBe("30:00");
    expect(leftText("2026-12-09T11:00:00Z", t + 31 * 60_000)).toBe("0:00");
  });
  it("код: ссылка только на t.me, пустой код отвергается", () => {
    expect(normalizeNotifyCode({ code: "x", link: "https://evil.example/?start=x", purpose: "private", expires_at: "", instruction: "" }).link).toBeNull();
    expect(normalizeNotifyCode({ code: "x", link: "https://t.me/b?start=x", purpose: "group" }).link).toBe("https://t.me/b?start=x");
    expect(() => normalizeNotifyCode({ code: "", link: null })).toThrow();
  });
  it("чат и обзор: незнакомые значения не ломают экран", () => {
    const c = normalizeNotifyChat({ id: "a", chat_type: "weird", status: "weird", frequency: "weird", kinds: ["published", "xx"], linked_at: "2026-12-09T09:00:00Z" });
    expect(c.chat_type).toBe("private");
    expect(c.status).toBe("blocked"); // незнакомое состояние: не обещаем, что работает
    expect(c.needs_relink).toBe(true);
    expect(c.kinds).toEqual(["published"]);
    expect(normalizeNotifyOverview({ configured: true, bot: "@b_bot", chats: [{ id: 1 }], kinds: [{ kind: "positions", available: false }, { kind: "zz" }] }).kinds).toEqual([{ kind: "positions", available: false }]);
  });
});

describe("письма на почту (Issue #626)", () => {
  it("владелец включает письма на свою почту", async () => {
    const set = vi.fn().mockResolvedValue({ available: true, address: "a@example.ru", on: true });
    await show({ getMailNotify: vi.fn().mockResolvedValue({ available: true, address: "a@example.ru", on: false }), setMailNotify: set });
    const box = await screen.findByRole("checkbox", { name: /a@example\.ru/ });
    expect((box as HTMLInputElement).checked).toBe(false);
    await userEvent.click(box);
    expect(set).toHaveBeenCalledWith({ on: true });
    await waitFor(() => expect((box as HTMLInputElement).checked).toBe(true));
  });

  it("отправки на сервере нет, а письма включены: отметку видно, чтобы отключить", async () => {
    await show({ getMailNotify: vi.fn().mockResolvedValue({ available: false, address: "a@example.ru", on: true }) });
    expect(((await screen.findByRole("checkbox", { name: /a@example\.ru/ })) as HTMLInputElement).checked).toBe(true);
  });

  it("без почты входа предлагает привязать ее", async () => {
    await show({ getMailNotify: vi.fn().mockResolvedValue({ available: true, address: null, on: false }) });
    const link = await screen.findByRole("link", { name: "привяжите почту" });
    expect(link.getAttribute("href")).toBe("/settings#login-methods");
  });

  it("ошибка сохранения видна, отметка не меняется", async () => {
    await show({ getMailNotify: vi.fn().mockResolvedValue({ available: true, address: "a@example.ru", on: false }), setMailNotify: vi.fn().mockRejectedValue(new Error("x")) });
    const box = await screen.findByRole("checkbox", { name: /a@example\.ru/ });
    await userEvent.click(box);
    expect((await screen.findByRole("alert")).textContent).toContain("Не сохранилось");
    expect((box as HTMLInputElement).checked).toBe(false);
  });

  it("письма об отчете: своя отметка, отметка о действии ее не ставит (Issue #1461)", async () => {
    const now = { available: true, address: "a@example.ru", on: true, reports: true, reports_on: false };
    const set = vi.fn().mockResolvedValue({ ...now, reports_on: true });
    await show({ getMailNotify: vi.fn().mockResolvedValue(now), setMailNotify: set });
    const box = (await screen.findByRole("checkbox", { name: /a@example\.ru, когда готов отчет/ })) as HTMLInputElement;
    expect(box.checked).toBe(false);
    expect((screen.getByRole("checkbox", { name: /нужно ваше действие/ }) as HTMLInputElement).checked).toBe(true);
    await userEvent.click(box);
    expect(set).toHaveBeenCalledWith({ reports_on: true });
    await waitFor(() => expect(box.checked).toBe(true));
  });

  it("сервер отчетов не шлет: их отметки нет, но поставленную можно снять", async () => {
    await show({ getMailNotify: vi.fn().mockResolvedValue({ available: true, address: "a@example.ru", on: true, reports: false, reports_on: false }) });
    await screen.findByRole("checkbox", { name: /нужно ваше действие/ });
    expect(screen.queryByRole("checkbox", { name: /готов отчет/ })).toBeNull();
    cleanup();
    await show({ getMailNotify: vi.fn().mockResolvedValue({ available: false, address: "a@example.ru", on: false, reports: false, reports_on: true }) });
    expect(((await screen.findByRole("checkbox", { name: /готов отчет/ })) as HTMLInputElement).checked).toBe(true);
    screen.getByText(/Сейчас такие письма не отправляются/);
  });

  it("ответ сервера о согласии на отчеты не теряется при разборе", () => {
    expect(normalizeMailNotify({ on: false, reports: true, reports_on: true })).toMatchObject({ on: false, reports: true, reports_on: true });
    expect(normalizeMailNotify({ on: true }).reports_on).toBe(false);
  });

  it("отправка писем не настроена: блока нет", async () => {
    await show();
    expect(screen.queryByText("Письма на почту")).toBeNull();
  });
});
