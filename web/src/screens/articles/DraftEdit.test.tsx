import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { createMockApi } from "../../api/mock";
import { ApiRequestError, type Announcement, type Api, type PostDraft } from "../../api/types";
import { SessionProvider, useSession } from "../../auth/session";
import ArticleView from "../ArticleView";
import { DRAFT_ERROR, DRAFT_FAILED } from "./DraftEdit";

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

function setup(first: Announcement, next: Announcement | Error = first, query = "mock=connected") {
  const base = createMockApi(memoryStorage(), `?${query}&mock_login=1`);
  let shown = first;
  const getArticle = vi.fn(async (id: string) => ({ ...(await base.getArticle(id)), announcements: [shown] }));
  const change = async (id: string) => {
    if (next instanceof Error) throw next;
    shown = next;
    return getArticle(id);
  };
  const calls = { rewriteDraft: vi.fn(change), setDraftVersion: vi.fn(change), approveDraft: vi.fn(change) };
  const api: Api = { ...base, getArticle, ...calls };
  render(<ApiProvider api={api}><SessionProvider><Ready><MemoryRouter initialEntries={["/articles/a1"]}><Routes><Route path="/articles/:id" element={<ArticleView />} /></Routes></MemoryRouter></Ready></SessionProvider></ApiProvider>);
  return calls;
}
const block = async (tab: RegExp = /^(Telegram|ВКонтакте)/) => {
  await userEvent.click(await screen.findByRole("tab", { name: tab }));
  return screen.findByRole("region", { name: /^Пост: / });
};
const field = (b: HTMLElement) => within(b).getByLabelText("Что изменить в тексте") as HTMLTextAreaElement;
const button = (b: HTMLElement, name: string) => within(b).getByRole("button", { name }) as HTMLButtonElement;

describe("переделка черновика поста клиентом", () => {
  it("просьба уходит, новый текст виден и ждет «Утвердить»", async () => {
    const calls = setup(post({}), post({ sha: "s2", edited: true, left: 29, versions: two }, { body: "Новый текст." }));
    const b = await block();
    expect(b.textContent).toContain("пост выйдет сам");
    expect(button(b, "Переделать текст").disabled).toBe(true);
    await userEvent.type(field(b), " Короче ");
    await userEvent.click(button(b, "Переделать текст"));
    expect(calls.rewriteDraft).toHaveBeenCalledWith("a1", "tg", "Короче");
    await within(b).findByText(/Без «Утвердить» он не выйдет/);
    expect(b.textContent).toContain("Новый текст.");
    expect(b.textContent).toContain("Версия 2 из 2");
    expect(b.textContent).toContain("Просьба: «Короче»");
    expect(b.textContent).toContain("Осталось просьб в этом месяце: 29");
    expect(field(b).value).toBe("");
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
    await userEvent.click(button(b, "Переделать текст"));
    await screen.findByText(DRAFT_ERROR.rewrite_ad);
    expect(field(b).value).toBe("Добавь скидку");
    expect(button(b, "Переделать текст").disabled).toBe(false);
  });

  it("незнакомый сбой не показывает код", async () => {
    setup(post({}), new ApiRequestError("rewrite_something", 502));
    const b = await block();
    await userEvent.type(field(b), "Короче");
    await userEvent.click(button(b, "Переделать текст"));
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
    expect(within(b).queryByLabelText("Что изменить в тексте")).toBeNull();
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
    expect(within(c).queryByLabelText("Что изменить в тексте")).toBeNull();
    expect(c.textContent).toContain("Ждет «Утвердить»");
  });
});
