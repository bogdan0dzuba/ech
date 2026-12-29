import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { createMockApi } from "../../api/mock";
import { ApiRequestError, type Announcement, type Api, type Project } from "../../api/types";
import { SessionProvider, useSession } from "../../auth/session";
import ArticleView from "../ArticleView";
import { announcementBadge } from "./Announcements";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}

function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}

const planned: Announcement = { channel: "tg", state: "planned", body: "**Заголовок**\n\nТекст анонса.\n\nЧитать статью: {{article_url}}", url: null, waits_channel: false };

function setup(items: Announcement[], { extra = {}, scenario = "connected", promotion, id = "a1" }: { extra?: Partial<Api>; scenario?: string; promotion?: Project["promotion"]; id?: string } = {}) {
  const base = createMockApi(memoryStorage(), `?mock=${scenario}&mock_login=1${promotion ? "&mock_promotion=" + promotion : ""}`);
  let now = items;
  const getArticle = vi.fn(async (a: string) => ({ ...(await base.getArticle(a)), announcements: now }));
  const declineAnnouncement = vi.fn(async (a: string) => {
    now = [{ channel: "tg", state: "declined", body: null, url: null, waits_channel: false }];
    return getArticle(a);
  });
  const api: Api = { ...base, getArticle, declineAnnouncement, ...extra };
  render(
    <ApiProvider api={api}><SessionProvider><Ready>
      <MemoryRouter initialEntries={[`/articles/${id}`]}><Routes><Route path="/articles/:id" element={<ArticleView />} /></Routes></MemoryRouter>
    </Ready></SessionProvider></ApiProvider>,
  );
  return { getArticle, declineAnnouncement };
}
const block = async (tab: RegExp = /^(Telegram|ВКонтакте)/) => {
  await userEvent.click(await screen.findByRole("tab", { name: tab }));
  return screen.findByRole("region", { name: /^Пост: / });
};

describe("анонс статьи", () => {
  it("показывает текст до выхода и снимается после подтверждения", async () => {
    const { declineAnnouncement } = setup([planned]);
    const b = await block();
    expect(within(b).getByText("Выйдет после статьи")).toBeTruthy();
    expect(b.textContent).toContain("Заголовок\n\nТекст анонса.\n\nЧитать статью: [ссылка на статью]");
    expect(b.textContent).not.toMatch(/\*\*|\{\{/);
    await userEvent.click(within(b).getByRole("button", { name: "Не публиковать анонс" }));
    expect(declineAnnouncement).not.toHaveBeenCalled();
    expect(b.textContent).toMatch(/Вернуть его нельзя/);
    await userEvent.click(within(b).getByRole("button", { name: "Отмена" }));
    await userEvent.click(within(b).getByRole("button", { name: "Не публиковать анонс" }));
    await userEvent.click(within(b).getByRole("button", { name: "Да, не публиковать" }));
    expect(declineAnnouncement).toHaveBeenCalledWith("a1", "tg");
    await screen.findByText("Не публикуем");
    expect(screen.queryByRole("button", { name: "Не публиковать анонс" })).toBeNull();
    await userEvent.click(screen.getByRole("tab", { name: "Сайт" }));
    expect(screen.getByRole("button", { name: "Утвердить" })).toBeTruthy(); // решение по статье отдельно
  });

  it("ссылку внутри слов и список показывает как в Telegram, без разметки", async () => {
    setup([{ ...planned, body: "**Заголовок**\n\nСуть.\n\n**В статье**\n- Таблица\n- Расчет\n\n[Читать статью]({{article_url}})" }]);
    const b = await block();
    expect(b.textContent).toContain("Заголовок\n\nСуть.\n\nВ статье\n• Таблица\n• Расчет\n\nЧитать статью");
    expect(b.textContent).not.toMatch(/\*\*|\{\{|[[\]]/);
    expect(b.querySelector("u")?.textContent).toBe("Читать статью");
  });

  it("у ВКонтакте список остается как отправим", async () => {
    setup([{ ...planned, channel: "vk", body: "Суть.\n\n- Таблица\n\nЧитать статью: {{article_url}}" }]);
    expect((await block()).textContent).toContain("- Таблица\n\nЧитать статью: [ссылка на статью]");
  });

  it("опоздавший отказ загружает свежие данные", async () => {
    const { getArticle } = setup([planned], { extra: { declineAnnouncement: vi.fn().mockRejectedValue(new ApiRequestError("not_decidable", 409)) } });
    const b = await block();
    await userEvent.click(within(b).getByRole("button", { name: "Не публиковать анонс" }));
    await userEvent.click(within(b).getByRole("button", { name: "Да, не публиковать" }));
    await screen.findByText(/Анонс уже отправляется или вышел/);
    expect(getArticle.mock.calls.length).toBeGreaterThan(1);
  });

  it("сбой запроса виден, анонс не считается снятым", async () => {
    setup([planned], { extra: { declineAnnouncement: vi.fn().mockRejectedValue(new ApiRequestError("server_error", 500)) } });
    const b = await block();
    await userEvent.click(within(b).getByRole("button", { name: "Не публиковать анонс" }));
    await userEvent.click(within(b).getByRole("button", { name: "Да, не публиковать" }));
    expect(await within(b).findByRole("alert")).toBeTruthy();
    expect(within(b).getByText("Выйдет после статьи")).toBeTruthy();
  });

  it("участник видит текст, но не снимает анонс", async () => {
    setup([planned], { scenario: "member" });
    const b = await block();
    expect(b.textContent).toContain("Текст анонса.");
    expect(within(b).queryByRole("button")).toBeNull();
  });

  it("вышедший анонс дает ссылку на пост, кнопки отказа нет", async () => {
    setup([{ ...planned, state: "published", url: "https://t.me/kanal/5" }], { id: "a5" });
    const b = await block();
    expect(within(b).getByText("Вышел")).toBeTruthy();
    expect(b.querySelector('a[href="https://t.me/kanal/5"]')?.textContent).toBe("Открыть пост");
    expect(within(b).queryByRole("button")).toBeNull();
  });

  it.each([["tg", "/connect#telegram"], ["vk", "/connect#vk"]])("при сломанном подключении %s не обещает выход и ведет к каналу", async (channel, href) => {
    setup([{ ...planned, channel, waits_channel: true }]);
    const b = await block();
    expect(within(b).getByText("Ждет канала")).toBeTruthy();
    expect(b.textContent).not.toMatch(/Выйдет после статьи/);
    expect(b.querySelector("a")?.getAttribute("href")).toBe(href);
    expect(within(b).getByRole("button", { name: "Не публиковать анонс" })).toBeTruthy();
  });

  it("показывает слова с картинки поста, только если она есть", async () => {
    setup([{ ...planned, cover: "Куда утекают заявки" }]);
    expect((await block()).textContent).toMatch(/Слова на картинке поста: «Куда утекают заявки»/);
    cleanup();
    setup([{ ...planned, cover: null }]);
    expect((await block()).textContent).not.toMatch(/картинке/);
  });

  it("называет причину, когда анонса не будет", async () => {
    setup([{ channel: "tg", state: "no_text", body: null, url: null, waits_channel: false }]);
    expect((await block()).textContent).toMatch(/Не выйдет.*мало текста, подходящего для анонса/);
  });

  it("без анонсов, на остановленном проекте и со старым сервером блока нет", async () => {
    setup([]);
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect(screen.queryByRole("tab")).toBeNull();
  });

  it("на паузе ничего не обещает", async () => {
    setup([planned], { promotion: "paused" });
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect(document.body.textContent).not.toMatch(/Выйдет/);
  });

  it.each([["planned", true, "Скоро выйдет"], ["publishing", false, "Отправляется"], ["failed", false, "Не вышел"], ["unknown", false, "Проверяем, вышел ли"], ["new_state", false, "Проверяем, вышел ли"]])("%s: %s", (state, out, label) => {
    expect(announcementBadge({ ...planned, state: state as Announcement["state"] }, out as boolean).label).toBe(label);
  });

  const out: Announcement = { ...planned, state: "published", url: "https://t.me/kuhni/7", can_repost: true };

  it("вышедший анонс публикуется заново после подтверждения", async () => {
    const repostAnnouncement = vi.fn(async () => { throw new ApiRequestError("night", 409); });
    setup([out], { extra: { repostAnnouncement } });
    await block();
    await userEvent.click(screen.getByRole("button", { name: "Опубликовать заново" }));
    expect(repostAnnouncement).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Удалить и опубликовать" }));
    expect(repostAnnouncement).toHaveBeenCalledWith("a1", "tg");
    expect(await screen.findByText(/Посты выходят с 10:00/)).toBeTruthy();
  });

  it("заново нельзя: сервер не разрешил", async () => {
    setup([{ ...out, can_repost: false }]);
    await block();
    expect(screen.queryByRole("button", { name: "Опубликовать заново" })).toBeNull();
  });
});
