import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { createMockApi } from "../../api/mock";
import { ApiRequestError, type Announcement, type AnnouncementCall, type Api } from "../../api/types";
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
const none: AnnouncementCall = { text: "", fits: true, common: "", last: "" };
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
  const api: Api = { ...base, getArticle, setAnnouncementCall };
  render(<ApiProvider api={api}><SessionProvider><Ready><MemoryRouter initialEntries={["/articles/a1"]}><Routes><Route path="/articles/:id" element={<ArticleView />} /></Routes></MemoryRouter></Ready></SessionProvider></ApiProvider>);
  return { setAnnouncementCall, getArticle };
}
const block = async (tab: RegExp = /^(Telegram|ВКонтакте)/) => {
  await userEvent.click(await screen.findByRole("tab", { name: tab }));
  return screen.findByRole("region", { name: /^Пост: / });
};
const button = (b: HTMLElement, name: string) => within(b).getByRole("button", { name });

describe("призыв в посте", () => {
  it("добавляется в один пост и виден в тексте", async () => {
    const { setAnnouncementCall } = setup(post({}), post({ text: TEXT, last: TEXT }, { body: `Текст.\n\n${TEXT}\n\n[Читать статью]({{article_url}})` }));
    const b = await block();
    await userEvent.click(button(b, "Добавить призыв"));
    expect((button(b, "Сохранить призыв") as HTMLButtonElement).disabled).toBe(true);
    await userEvent.type(within(b).getByLabelText("Призыв в конце поста"), TEXT);
    await userEvent.click(button(b, "Сохранить призыв"));
    expect(setAnnouncementCall).toHaveBeenCalledWith("a1", "tg", { text: TEXT, every: false });
    await within(b).findByRole("button", { name: "Изменить призыв" });
    expect(b.textContent).toContain(`Текст.\n\n${TEXT}\n\nЧитать статью`);
    expect(within(b).queryByLabelText("Призыв в конце поста")).toBeNull();
  });

  it("прошлый призыв подставлен, галочка ставит его во все посты", async () => {
    const { setAnnouncementCall } = setup(post({ last: TEXT }));
    const b = await block();
    await userEvent.click(button(b, "Добавить призыв"));
    expect((within(b).getByLabelText("Призыв в конце поста") as HTMLTextAreaElement).value).toBe(TEXT);
    await userEvent.click(within(b).getByRole("checkbox"));
    await userEvent.click(button(b, "Сохранить призыв"));
    expect(setAnnouncementCall).toHaveBeenCalledWith("a1", "tg", { text: TEXT, every: true });
  });

  it("общий призыв убирается из одного поста или отовсюду", async () => {
    const { setAnnouncementCall } = setup(post({ text: TEXT, common: TEXT }));
    const b = await block();
    await userEvent.click(button(b, "Изменить призыв"));
    expect((within(b).getByRole("checkbox") as HTMLInputElement).checked).toBe(true);
    await userEvent.click(button(b, "Отмена"));
    await userEvent.click(button(b, "Убрать из этого поста"));
    expect(setAnnouncementCall).toHaveBeenLastCalledWith("a1", "tg", { text: "", every: false });
    await waitFor(() => expect((button(b, "Не ставить во все посты") as HTMLButtonElement).disabled).toBe(false));
    await userEvent.click(button(b, "Не ставить во все посты"));
    expect(setAnnouncementCall).toHaveBeenLastCalledWith("a1", "tg", { text: "", every: true });
  });

  it("отказ объясняет, что исправить, и не теряет написанное", async () => {
    setup(post({}), new ApiRequestError("call_sale", 400));
    const b = await block();
    await userEvent.click(button(b, "Добавить призыв"));
    await userEvent.type(within(b).getByLabelText("Призыв в конце поста"), "Скидка в боте");
    await userEvent.click(button(b, "Сохранить призыв"));
    expect(await within(b).findByText(CALL_ERROR.call_sale!)).toBeTruthy();
    expect((within(b).getByLabelText("Призыв в конце поста") as HTMLTextAreaElement).value).toBe("Скидка в боте");
  });

  it("говорит, если призыв не поместился, и что Дзен повторяет Telegram", async () => {
    setup(post({ text: TEXT, fits: false }, { to_dzen: true }));
    const b = await block();
    expect(b.textContent).toMatch(/не поместился, пост выйдет без него/);
    expect(b.textContent).toMatch(/изменится и текст в Дзене/);
  });

  it("у вышедшего поста можно только перестать ставить общий", async () => {
    setup(post({ text: TEXT, common: TEXT }, { state: "published", url: "https://t.me/k/1" }));
    const b = await block();
    expect(within(b).queryByRole("button", { name: /Изменить призыв|Убрать из этого/ })).toBeNull();
    expect(button(b, "Не ставить во все посты")).toBeTruthy();
  });

  it("с прежним сервером кнопок нет", async () => {
    setup({ ...post(null), call: undefined });
    expect(within(await block()).queryByRole("button", { name: /призыв/i })).toBeNull();
  });
  it("участник без прав владельца кнопок не видит", async () => {
    setup(post({ text: TEXT, common: TEXT }), undefined, "member");
    expect(within(await block()).queryByRole("button", { name: /призыв|посты/i })).toBeNull();
  });
});
