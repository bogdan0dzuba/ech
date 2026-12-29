import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { createMockApi } from "../../api/mock";
import { ApiRequestError, type Announcement, type AnnouncementCall, type Api, type ArticleDetail, type ChannelSignatures, type PageCallInfo } from "../../api/types";
import { SessionProvider, useSession } from "../../auth/session";
import ArticleView from "../ArticleView";
import { CALL_ERROR } from "./PostCall";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}
function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}

const TEXT = "Вопросы можно задать в боте @kuhni_bot";
const none: AnnouncementCall = { text: "", fits: true, common: "", last: "", every: 0, own: false, number: 3 };
const post = (call: Partial<AnnouncementCall> | null, extra: Partial<Announcement> = {}): Announcement =>
  ({ channel: "tg", state: "planned", body: "Текст.\n\n[Читать статью]({{article_url}})", url: null, waits_channel: false, call: call && { ...none, ...call }, ...extra });

function setup(first: Announcement, next: Announcement | Error = first, scenario = "connected") {
  const base = createMockApi(memoryStorage(), `?mock=${scenario}&mock_login=1`);
  let now = first;
  const getArticle = vi.fn(async (id: string) => ({ ...(await base.getArticle(id)), announcements: [now] }));
  const setAnnouncementCall = vi.fn(async (id: string) => {
    if (next instanceof Error) throw next;
    now = next;
    return getArticle(id);
  });
  const nets: ChannelSignatures[] = [{ channel: "tg", on: true, to_dzen: !!first.to_dzen, templates: [{ id: "s1", name: "Вопросы в бот", text: TEXT }], rule: null }];
  const saveSignature = vi.fn(async () => nets);
  const api: Api = { ...base, getArticle, setAnnouncementCall, saveSignature, getSignatures: async () => nets };
  render(<ApiProvider api={api}><SessionProvider><Ready><MemoryRouter initialEntries={["/articles/a1"]}><Routes><Route path="/articles/:id" element={<ArticleView />} /></Routes></MemoryRouter></Ready></SessionProvider></ApiProvider>);
  return { setAnnouncementCall, saveSignature, getArticle };
}
const block = async (tab: RegExp = /^(Telegram|ВКонтакте)/) => {
  await userEvent.click(await screen.findByRole("tab", { name: tab }));
  return screen.findByRole("region", { name: /^Пост: / });
};
const button = (b: HTMLElement, name: string) => within(b).getByRole("button", { name });

const dialog = async (b: HTMLElement) => {
  await userEvent.click(button(b, "Настроить подпись"));
  const d = await screen.findByRole("dialog", { name: "Подписи и призывы" });
  await within(d).findByLabelText("Текст подписи");
  return d;
};

describe("подпись в посте", () => {
  it("ставится только в этот пост и видна в тексте", async () => {
    const { setAnnouncementCall, saveSignature } = setup(post({}), post({ text: TEXT, own: true }, { body: `Текст.\n\n${TEXT}\n\n[Читать статью]({{article_url}})` }));
    const b = await block();
    expect(b.textContent).toContain("пост №3 · Подписи нет");
    const d = await dialog(b);
    await userEvent.click(within(d).getByRole("button", { name: "Только здесь" }));
    expect(setAnnouncementCall).toHaveBeenCalledWith("a1", "tg", { text: TEXT, every: false });
    expect(saveSignature).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(b.textContent).toContain(`Текст.\n\n${TEXT}\n\nЧитать статью`));
    expect(b.textContent).toContain("Только для этого поста");
  });

  it("подпись по правилу: сказано, как часто, пропускается в одном посте", async () => {
    const { setAnnouncementCall } = setup(post({ text: TEXT, common: TEXT, every: 3 }), post({ text: "", common: TEXT, every: 3, own: true }));
    const b = await block();
    expect(b.textContent).toContain("Ставится в каждый третий пост");
    await userEvent.click(button(b, "Пропустить здесь"));
    expect(setAnnouncementCall).toHaveBeenCalledWith("a1", "tg", { text: "", every: false });
    await userEvent.click(await within(b).findByRole("button", { name: "Вернуть правило" }));
    expect(setAnnouncementCall).toHaveBeenLastCalledWith("a1", "tg", { text: "", every: false, by_rule: true });
  });

  it("очередь правила не дошла: сказано, почему подписи нет", async () => {
    setup(post({ common: TEXT, every: 5 }));
    const b = await block();
    expect(b.textContent).toContain("Здесь подписи нет: правило ставит ее в каждый пятый пост");
    expect(within(b).queryByRole("button", { name: /Пропустить|Вернуть|Убрать/ })).toBeNull();
  });

  it("свою подпись без правила можно убрать, окно открывается с ней", async () => {
    const { setAnnouncementCall } = setup(post({ text: "Ждем в группе", own: true }));
    const b = await block();
    expect(within(b).queryByRole("button", { name: "Пропустить здесь" })).toBeNull();
    const d = await dialog(b);
    expect((within(d).getByLabelText("Текст подписи") as HTMLTextAreaElement).value).toBe("Ждем в группе");
    await userEvent.click(within(d).getByRole("button", { name: "Закрыть" }));
    await userEvent.click(button(b, "Убрать подпись"));
    expect(setAnnouncementCall).toHaveBeenCalledWith("a1", "tg", { text: "", every: false, by_rule: true });
  });

  it("отказ объясняет, что исправить, и не теряет написанное", async () => {
    setup(post({}), new ApiRequestError("call_sale", 400));
    const d = await dialog(await block());
    await userEvent.clear(within(d).getByLabelText("Текст подписи"));
    await userEvent.type(within(d).getByLabelText("Текст подписи"), "Скидка в боте");
    await userEvent.click(within(d).getByRole("button", { name: "Только здесь" }));
    expect(await within(d).findByText(CALL_ERROR.call_sale!)).toBeTruthy();
    expect((within(d).getByLabelText("Текст подписи") as HTMLTextAreaElement).value).toBe("Скидка в боте");
  });

  it("говорит, если подпись не поместилась, и что Дзен повторяет Telegram", async () => {
    setup(post({ text: TEXT, fits: false }, { to_dzen: true }));
    const b = await block();
    expect(b.textContent).toMatch(/не поместилась, пост выйдет без нее/);
    expect(b.textContent).toMatch(/изменится и текст в Дзене/);
  });

  it("у вышедшего поста подпись не меняют", async () => {
    setup(post({ text: TEXT, common: TEXT, every: 1 }, { state: "published", url: "https://t.me/k/1" }));
    expect(within(await block()).queryByRole("button", { name: /подпись|Пропустить/i })).toBeNull();
  });

  it.each([["нет подписи", { ...post(null), call: undefined }], ["нет правил", post({ every: undefined })]])("с прежним сервером кнопок нет: %s", async (_, p) => {
    setup(p);
    expect(within(await block()).queryByRole("button", { name: /подпись/i })).toBeNull();
  });

  it("участник без прав владельца кнопок не видит", async () => {
    setup(post({ text: TEXT, common: TEXT, every: 1 }), undefined, "member");
    expect(within(await block()).queryByRole("button", { name: /подпись|Пропустить/i })).toBeNull();
  });
});

describe("подписи сайта и Дзена", () => {
  const page = (channel: string, call: Partial<PageCallInfo> = {}): PageCallInfo => ({ ...none, channel, open: true, ...call });
  function card(calls: PageCallInfo[] | undefined, over: Partial<ArticleDetail> = {}, scenario = "connected") {
    const base = createMockApi(memoryStorage(), `?mock=${scenario}&mock_login=1`);
    const setAnnouncementCall = vi.fn(async (id: string) => base.getArticle(id));
    const api: Api = { ...base, setAnnouncementCall, sitePluginUrl: () => "/plugin.zip", getArticle: async (id) => ({ ...(await base.getArticle(id)), announcements: [], site_calls: calls, ...over }) };
    render(<ApiProvider api={api}><SessionProvider><Ready><MemoryRouter initialEntries={["/articles/a1"]}><Routes><Route path="/articles/:id" element={<ArticleView />} /></Routes></MemoryRouter></Ready></SessionProvider></ApiProvider>);
    return { setAnnouncementCall };
  }

  it("два предпросмотра: текст один, подпись у каждой площадки своя", async () => {
    card([page("site", { text: "Закажите расчет", own: true }), page("dzen", { text: "Больше советов", common: "Больше советов", every: 1 })]);
    const pick = await screen.findByRole("group", { name: "Предпросмотр" });
    expect(document.querySelector("[data-sign]")?.textContent).toBe("Закажите расчет");
    expect(screen.getByRole("group", { name: "Подпись: Сайт" }).textContent).toContain("Только для этой статьи");
    await userEvent.click(within(pick).getByRole("button", { name: "Дзен" }));
    expect(document.querySelector("[data-sign]")?.textContent).toBe("Больше советов");
    expect(screen.getByRole("group", { name: "Подпись: Дзен" }).textContent).toContain("Ставится в каждую статью");
    expect(document.querySelectorAll(".article")).toHaveLength(1);
  });

  it("пропускает подпись только на выбранной площадке", async () => {
    const { setAnnouncementCall } = card([page("site", { text: "А", common: "А", every: 3 }), page("dzen", { text: "Б", common: "Б", every: 1 })]);
    await userEvent.click(await screen.findByRole("button", { name: "Дзен" }));
    await userEvent.click(screen.getByRole("button", { name: "Пропустить здесь" }));
    expect(setAnnouncementCall).toHaveBeenCalledWith("a1", "dzen", { text: "", every: false });
  });

  it("Дзен ленту не берет: предпросмотр один, подпись сайта на месте", async () => {
    card([page("site", { text: "Закажите расчет", own: true })]);
    await screen.findByRole("group", { name: "Подпись: Сайт" });
    expect(screen.queryByRole("group", { name: "Предпросмотр" })).toBeNull();
  });

  it("на WordPress говорит, какой нужен плагин", async () => {
    card([page("site", { text: "А", plugin: true }), page("dzen", { plugin: true })]);
    expect((await screen.findByRole("link", { name: "Скачать плагин" })).getAttribute("href")).toBe("/plugin.zip");
    expect(screen.getByText(/Со старым статья выйдет без подписи/)).toBeTruthy();
  });

  it("статья вышла: подпись видна, менять нельзя", async () => {
    card([page("site", { text: "Закажите расчет", open: false })]);
    await waitFor(() => expect(document.querySelector("[data-sign]")?.textContent).toBe("Закажите расчет"));
    expect(screen.queryByRole("button", { name: "Настроить подпись" })).toBeNull();
  });

  it("прежний сервер подписей не присылает: статья видна как раньше", async () => {
    card(undefined);
    await screen.findByText(/Как посчитать воздухообмен/);
    expect(document.querySelector("[data-sign]")).toBeNull();
  });

  it("ленту собирает сайт клиента: подпись попадет и в Дзен", async () => {
    card([page("site", { text: "А", to_dzen: true })]);
    expect(await screen.findByText(/эта подпись попадет и в Дзен/)).toBeTruthy();
  });

  it("участник без прав подпись видит, но не меняет", async () => {
    card([page("site", { text: "Закажите расчет" })], {}, "member");
    await waitFor(() => expect(document.querySelector("[data-sign]")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Настроить подпись" })).toBeNull();
  });
});
