import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { createMockApi } from "../../api/mock";
import { ApiRequestError, type Announcement, type Api, type PostDraft } from "../../api/types";
import { SessionProvider, useSession } from "../../auth/session";
import ArticleView, { ArticleCard } from "../ArticleView";
import { adError, DRAFT_ERROR, DRAFT_FAILED, DraftEdit } from "./DraftEdit";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}
function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}

const none: PostDraft = { sha: "s1", edited: false, approved: false, can_rewrite: true, left: 30, busy: false, versions: [] };
const two = [{ id: "v1", ask: "", current: false, note: null }, { id: "v2", ask: "Короче", current: true, note: null }];
const post = (draft: Partial<PostDraft> | null, extra: Partial<Announcement> = {}): Announcement =>
  ({ channel: "tg", state: "planned", body: "Текст.\n\n[Читать статью]({{article_url}})", url: null, waits_channel: false, call: null, draft: draft && { ...none, ...draft }, ...extra });

function setup(first: Announcement, next: Announcement | Error = first, query = "mock=connected", check: { words: string[]; refused: boolean } = { words: [], refused: false }) {
  const base = createMockApi(memoryStorage(), `?${query}&mock_login=1`);
  let shown = first;
  const getArticle = vi.fn(async (id: string) => ({ ...(await base.getArticle(id)), announcements: [shown] }));
  const change = async (id: string) => {
    if (next instanceof Error) throw next;
    shown = next;
    return getArticle(id);
  };
  const calls = { rewriteDraft: vi.fn(change), setDraftVersion: vi.fn(change), approveDraft: vi.fn(change), keepDraft: vi.fn(change), checkAsk: vi.fn(async () => check) };
  const api: Api = { ...base, getArticle, ...calls };
  render(<ApiProvider api={api}><SessionProvider><Ready><MemoryRouter initialEntries={["/articles/a1"]}><Routes><Route path="/articles/:id" element={<ArticleView />} /></Routes></MemoryRouter></Ready></SessionProvider></ApiProvider>);
  return calls;
}
const block = async (tab: RegExp = /^(Telegram|ВКонтакте)/) => {
  await userEvent.click(await screen.findByRole("tab", { name: tab }));
  return screen.findByRole("region", { name: /^Пост: / });
};
const field = (b: HTMLElement) => within(b).getByLabelText("Что изменить?") as HTMLTextAreaElement;
const button = (b: HTMLElement, name: string) => within(b).getByRole("button", { name }) as HTMLButtonElement;

describe("переделка черновика поста клиентом", () => {
  const offered = (extra: Partial<Announcement> = {}) => post({ sha: "s2", edited: true, left: 29, versions: two, offer: { before: "Прежний текст." } }, { body: "Новый текст.", ...extra });

  it("просьба уходит, новый вариант рядом с прежним ждет решения", async () => {
    const calls = setup(post({}), offered());
    const b = await block();
    expect(b.textContent).toContain("пост выйдет сам");
    expect(button(b, "Перегенерировать пост").disabled).toBe(true);
    await userEvent.type(field(b), " Короче ");
    await userEvent.click(button(b, "Перегенерировать пост"));
    expect(calls.rewriteDraft).toHaveBeenCalledWith("a1", "tg", "Короче");
    await within(b).findByRole("heading", { name: "Заменить пост?" });
    expect(b.textContent).toContain("Пока вы не решили, пост не выйдет.");
    expect(b.textContent).toContain("«Применить вариант» сразу утверждает пост: второго подтверждения не будет.");
    expect(b.textContent).toContain("Новый текст.");
    expect(within(b).getByText("Сравнить с текущим текстом").closest("details")?.textContent).toContain("Прежний текст.");
    expect(within(b).queryByText(/^Версия/)).toBeNull();
    expect(within(b).queryByRole("button", { name: "Не публиковать анонс" })).toBeNull();
    expect(b.textContent).toContain("Просьба: «Короче»");
    expect(b.textContent).toContain("Осталось просьб в этом месяце: 29");
    expect(field(b).value).toBe("");
  });

  it("«Применить вариант» утверждает версию с экрана", async () => {
    const calls = setup(offered(), post({ sha: "s2", edited: true, approved: true, versions: two }, { body: "Новый текст." }));
    const b = await block();
    await userEvent.click(button(b, "Применить вариант"));
    expect(calls.approveDraft).toHaveBeenCalledWith("a1", "tg", { sha: "s2", on: true });
    await within(b).findByText(/Текст утвержден, пост выйдет сам/);
    expect(within(b).queryByRole("heading", { name: "Заменить пост?" })).toBeNull();
    expect(calls.keepDraft).not.toHaveBeenCalled();
  });

  it("«Оставить текущий» отклоняет версию с экрана", async () => {
    const calls = setup(offered(), post({ versions: two.map((v) => ({ ...v, current: !v.current })) }));
    const b = await block();
    await userEvent.click(button(b, "Оставить текущий"));
    expect(calls.keepDraft).toHaveBeenCalledWith("a1", "tg", "s2");
    await within(b).findByText(/ничего делать не нужно: пост выйдет сам/);
    expect(calls.approveDraft).not.toHaveBeenCalled();
  });

  it("вариант сменился в другом окне: сказано словами, вариант не применен", async () => {
    setup(offered(), new ApiRequestError("stale_version", 409));
    const b = await block();
    await userEvent.click(button(b, "Применить вариант"));
    await within(b).findByText(DRAFT_ERROR.stale_version);
    expect(button(b, "Оставить текущий").disabled).toBe(false);
  });

  it("реклама в Telegram: слова названы, отправить нельзя, пока не убраны", async () => {
    const calls = setup(post({}), undefined, undefined, { words: ["продающий", "скидка"], refused: true });
    const b = await block();
    await userEvent.type(field(b), "Сделай продающий текст, скидка");
    const alert = await within(b).findByRole("alert");
    expect(alert.textContent).toContain("В Telegram так написать нельзя");
    expect(alert.textContent).toContain("«продающий», «скидка»");
    expect(button(b, "Перегенерировать пост").disabled).toBe(true);
    calls.checkAsk.mockResolvedValue({ words: [], refused: false });
    await userEvent.clear(field(b));
    await userEvent.type(field(b), "Добавь пример");
    expect(button(b, "Перегенерировать пост").disabled).toBe(false);
    await waitFor(() => expect(calls.checkAsk).toHaveBeenLastCalledWith("a1", "tg", "Добавь пример"));
    expect(within(b).queryByRole("alert")).toBeNull();
    expect(calls.rewriteDraft).not.toHaveBeenCalled();
  });

  it("дописали к запрещенной просьбе: пока новый текст проверяют, отправить нельзя", async () => {
    const calls = setup(post({}), undefined, undefined, { words: ["продающий"], refused: true });
    const b = await block();
    await userEvent.type(field(b), "Сделай продающий текст");
    await within(b).findByRole("alert");
    calls.checkAsk.mockReturnValue(new Promise(() => {}));
    await userEvent.type(field(b), " и купите");
    expect(button(b, "Перегенерировать пост").disabled).toBe(true);
    expect(b.textContent).toContain("Проверяем просьбу…");
    await userEvent.click(button(b, "Перегенерировать пост"));
    expect(calls.rewriteDraft).not.toHaveBeenCalled();
  });

  it("во ВКонтакте о рекламе предупреждаем, просьбу берем", async () => {
    const calls = setup(post({}, { channel: "vk" }), undefined, undefined, { words: ["скидка"], refused: false });
    const b = await block();
    await userEvent.type(field(b), "Расскажи об услуге, скидка");
    await within(b).findByText(/В пост не попадет: «скидка»/);
    await userEvent.click(button(b, "Перегенерировать пост"));
    expect(calls.rewriteDraft).toHaveBeenCalledWith("a1", "vk", "Расскажи об услуге, скидка");
  });

  it("проверка просьбы не ответила: отправить можно, сервер посмотрит сам", async () => {
    const calls = setup(post({}));
    calls.checkAsk.mockRejectedValue(new ApiRequestError("network", 0));
    const b = await block();
    await userEvent.type(field(b), "Короче");
    await waitFor(() => expect(calls.checkAsk).toHaveBeenCalled());
    expect(button(b, "Перегенерировать пост").disabled).toBe(false);
  });

  it("утверждает ровно ту версию, что на экране, и может отменить", async () => {
    const calls = setup(post({ sha: "s2", edited: true, versions: two }), post({ sha: "s2", edited: true, approved: true, versions: two }));
    const b = await block();
    await userEvent.click(button(b, "Утвердить"));
    expect(calls.approveDraft).toHaveBeenCalledWith("a1", "tg", { sha: "s2", on: true });
    await userEvent.click(await within(b).findByRole("button", { name: "Отменить" }));
    expect(calls.approveDraft).toHaveBeenLastCalledWith("a1", "tg", { sha: "s2", on: false });
    expect(within(b).queryByRole("button", { name: "Утвердить" })).toBeNull();
  });

  it("стрелки листают версии и не выходят за край", async () => {
    const calls = setup(post({ edited: true, versions: two }));
    const b = await block();
    expect(button(b, "Следующая версия").disabled).toBe(true);
    await userEvent.click(button(b, "Прежняя версия"));
    expect(calls.setDraftVersion).toHaveBeenCalledWith("a1", "tg", "v1");
  });

  it("отказ объясняет словами и оставляет просьбу в поле", async () => {
    setup(post({}), new ApiRequestError("rewrite_ad", 422));
    const b = await block();
    await userEvent.type(field(b), "Добавь скидку");
    await userEvent.click(button(b, "Перегенерировать пост"));
    await screen.findByText(adError("tg").rewrite_ad); // в Telegram говорим о законе, а не о маркировке
    expect(field(b).value).toBe("Добавь скидку");
    expect(button(b, "Перегенерировать пост").disabled).toBe(false);
  });

  it("пока шла просьба, карточку перечитали с отметкой «выполняется»: после отказа поле снова доступно", async () => {
    const reread = vi.fn(), act = vi.fn(async () => false);
    const api = { rewriteDraft: vi.fn(), checkAsk: async () => ({ words: [], refused: false }) } as unknown as Api;
    render(<ApiProvider api={api}><DraftEdit articleId="a1" channel="site" d={none} busy={false} act={act} reread={reread} /></ApiProvider>);
    await userEvent.type(screen.getByLabelText("Что изменить?"), "Короче");
    expect(reread).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Перегенерировать статью" }));
    await waitFor(() => expect(reread).toHaveBeenCalledTimes(1));
    expect((screen.getByLabelText("Что изменить?") as HTMLTextAreaElement).value).toBe("Короче");
  });

  it.each([["пост", { draft: { ...none, busy: true } }], ["картинка", { draft: none, picture: { can_draw: true, left: 3, busy: true, current: null, original: null, prompt: null, versions: [] } }]])(
    "просьба начата до перезагрузки (%s): карточка перечитывает себя сама, пока сервер работает", async (_, busy) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const hidden = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
      try {
        const base = createMockApi(memoryStorage(), "?mock=connected&mock_login=1");
        let shown = post({}, busy as Partial<Announcement>);
        const getArticle = vi.fn(async (id: string) => ({ ...(await base.getArticle(id)), announcements: [shown] }));
        const onChange = vi.fn();
        render(<ApiProvider api={{ ...base, getArticle }}><SessionProvider><Ready><MemoryRouter><ArticleCard id="a1" embedded channel="tg" onChange={onChange} /></MemoryRouter></Ready></SessionProvider></ApiProvider>);
        await screen.findByText(/Карточка обновится сама/);
        const read = () => getArticle.mock.calls.length;
        let was = read();
        await vi.advanceTimersByTimeAsync(11_000);
        expect(read() - was).toBe(2);
        expect(onChange).not.toHaveBeenCalled(); // список не перечитываем, пока ничего не готово
        hidden.mockReturnValue("hidden");
        await vi.advanceTimersByTimeAsync(10_000);
        expect(read() - was).toBe(2);
        hidden.mockReturnValue("visible");
        shown = post({});
        await vi.advanceTimersByTimeAsync(5_000);
        await waitFor(() => expect(screen.queryByText(/Карточка обновится сама/)).toBeNull());
        expect(onChange).toHaveBeenCalledTimes(1);
        was = read();
        await vi.advanceTimersByTimeAsync(20_000);
        expect(read()).toBe(was);
      } finally {
        cleanup();
        hidden.mockRestore();
        vi.useRealTimers();
      }
    });

  it("незнакомый сбой не показывает код", async () => {
    setup(post({}), new ApiRequestError("rewrite_something", 502));
    const b = await block();
    await userEvent.type(field(b), "Короче");
    await userEvent.click(button(b, "Перегенерировать пост"));
    await screen.findByText(DRAFT_FAILED);
  });

  it("быстрая кнопка подставляет просьбу и ничего не отправляет", async () => {
    const calls = setup(post({}));
    const b = await block();
    await userEvent.click(button(b, "Проще"));
    expect(field(b).value).toContain("проще");
    expect(calls.rewriteDraft).not.toHaveBeenCalled();
  });

  it("просьбы кончились или переделка выключена: поля нет, утвердить можно", async () => {
    setup(post({ left: 0, edited: true, versions: two }));
    const b = await block();
    expect(within(b).queryByLabelText("Что изменить?")).toBeNull();
    expect(b.textContent).toContain(DRAFT_ERROR.rewrite_limit);
    expect(button(b, "Утвердить").disabled).toBe(false);
  });

  it("пост ушел или черновика нет: блока нет", async () => {
    setup(post(null));
    await waitFor(async () => expect((await block()).querySelector("[data-draft]")).toBeNull());
  });

  it("клиент в кабинете сотрудника меняет и утверждает, сторонний участник только читает", async () => {
    setup(post({ edited: true, versions: two }), undefined, "mock=member&mock_seat=1");
    const b = await block();
    expect(button(b, "Утвердить").disabled).toBe(false);
    expect(within(b).getByRole("button", { name: "Не публиковать анонс" })).toBeTruthy();
    cleanup();
    setup(post({ edited: true, versions: two }), undefined, "mock=member");
    const c = await block();
    expect(within(c).queryByRole("button", { name: "Утвердить" })).toBeNull();
    expect(within(c).queryByLabelText("Что изменить?")).toBeNull();
    expect(c.textContent).toContain("Ждет «Утвердить»");
  });
});
