import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { createMockApi } from "../../api/mock";
import { ApiRequestError, type Api, type ArticleDetail, type PostPictures } from "../../api/types";
import { SessionProvider, useSession } from "../../auth/session";
import ArticleView from "../ArticleView";
import { PICTURE_ERROR } from "./PostPicture";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}
function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}
const with_ = (a: ArticleDetail, over: Partial<PostPictures>): ArticleDetail => ({ ...a, announcements: a.announcements?.map((p) => (p.picture ? { ...p, picture: { ...p.picture, ...over } } : p)) });

function setup({ channel = "tg", query = "mock=connected&mock_posts=all", wrap = () => ({}) }: { channel?: string; query?: string; wrap?: (api: Api) => Partial<Api> } = {}) {
  URL.createObjectURL = vi.fn(() => "blob:x");
  URL.revokeObjectURL = vi.fn();
  const base = createMockApi(memoryStorage(), `?${query}&mock_login=1`);
  const api: Api = { ...base, ...wrap(base) };
  render(<ApiProvider api={api}><SessionProvider><Ready><MemoryRouter initialEntries={[`/articles/a1?channel=${channel}`]}><Routes><Route path="/articles/:id" element={<ArticleView />} /></Routes></MemoryRouter></Ready></SessionProvider></ApiProvider>);
}
const block = () => screen.findByRole("region", { name: "Картинка" });
const draw = async (el: HTMLElement, text: string) => {
  await userEvent.type(within(el).getByLabelText("Что нарисовать"), text);
  await userEvent.click(within(el).getByRole("button", { name: /^Нарисовать/ }));
};

describe("картинка поста по описанию", () => {
  it("видна прежняя обложка, новая ставится, ждет «Утвердить», прежнюю можно вернуть", async () => {
    setup();
    const el = await block();
    expect(await within(el).findByAltText("Обложка со словами: Расчет воздухообмена")).toBeTruthy();
    expect(screen.queryByText(/Слова на картинке поста/)).toBeNull();
    expect(screen.queryByText(/Этот пост меняли/)).toBeNull();
    await draw(el, "Вентилятор на складе");
    expect(await within(el).findByText("Картинка 2 из 2", {}, { timeout: 3000 })).toBeTruthy();
    expect(await within(el).findByAltText("Картинка по описанию: Вентилятор на складе")).toBeTruthy();
    expect(screen.getByText(/Этот пост меняли/)).toBeTruthy();
    expect(within(el).getByText(/Осталось просьб в этом месяце: 29/)).toBeTruthy();
    await userEvent.click(within(el).getByRole("button", { name: "Прежняя картинка" }));
    expect(await within(el).findByText("Картинка 1 из 2")).toBeTruthy();
    expect(await within(el).findByAltText("Обложка со словами: Расчет воздухообмена")).toBeTruthy();
  });

  it("шаблон подставляется, сохраняется под своим именем и удаляется", async () => {
    setup();
    const el = await block();
    await userEvent.click(within(el).getByRole("button", { name: "Светлый фон, один предмет" }));
    const field = within(el).getByLabelText<HTMLTextAreaElement>("Что нарисовать");
    expect(field.value).toBe("Один предмет крупно на светлом фоне, без людей");
    await userEvent.type(field, ", синий");
    await userEvent.click(within(el).getByRole("button", { name: "Сохранить описание как шаблон" }));
    await userEvent.type(within(el).getByLabelText("Название шаблона"), "Синий");
    await userEvent.click(within(el).getByRole("button", { name: "Сохранить" }));
    expect(await within(el).findByRole("button", { name: "Синий" })).toBeTruthy();
    expect(screen.queryByText(/Этот пост меняли/)).toBeNull(); // шаблон пост не меняет
    await userEvent.clear(field);
    await userEvent.click(within(el).getByRole("button", { name: "Синий" }));
    expect(field.value).toMatch(/, синий$/);
    await userEvent.click(within(el).getByRole("button", { name: "Удалить шаблон «Синий»" }));
    await vi.waitFor(() => expect(within(el).queryByRole("button", { name: "Синий" })).toBeNull());
  });

  it("отказ объясняет словами, описание остается в поле", async () => {
    setup({ wrap: () => ({ drawPicture: vi.fn().mockRejectedValue(new ApiRequestError("picture_failed", 409)) }) });
    const el = await block();
    await draw(el, "Склад");
    expect((await within(el).findByRole("alert")).textContent).toContain(PICTURE_ERROR.picture_failed);
    expect(within(el).getByLabelText<HTMLTextAreaElement>("Что нарисовать").value).toBe("Склад");
  });

  it("рисование выключено: обложка видна, поля нет", async () => {
    setup({ wrap: (api) => ({ getArticle: async (id) => with_(await api.getArticle(id), { can_draw: false }) }) });
    const el = await block();
    expect(await within(el).findByAltText(/Обложка со словами/)).toBeTruthy();
    expect(within(el).queryByLabelText("Что нарисовать")).toBeNull();
  });

  it("просьбы кончились или картинку уже рисуют: лишнего запроса нет", async () => {
    setup({ wrap: (api) => ({ getArticle: async (id) => with_(await api.getArticle(id), { left: 0 }) }) });
    expect(within(await block()).getByText(/Просьбы на этот месяц закончились/)).toBeTruthy();
  });

  it("у ВКонтакте своей картинки нет, и об этом сказано", async () => {
    setup({ channel: "vk" });
    const panel = await screen.findByRole("tabpanel");
    expect(within(panel).getByText("Картинку сеть возьмет со страницы статьи. Поменять ее можно там, где текст для сайта.")).toBeTruthy();
    expect(within(panel).queryByLabelText("Что нарисовать")).toBeNull();
  });

  it("картинка статьи: ставится во вкладке «Сайт», статья ждет «Утвердить», пост Telegram прежний", async () => {
    setup({ channel: "site" });
    const el = await block();
    expect(within(el).getByText(/обычно показывают ее в карточке ссылки/)).toBeTruthy();
    await draw(el, "Чертеж склада");
    expect(await within(el).findByAltText("Картинка по описанию: Чертеж склада", {}, { timeout: 3000 })).toBeTruthy();
    expect(screen.getByText(/Статью меняли. Без «Утвердить» она не выйдет/)).toBeTruthy();
    expect(screen.getByRole("tab", { name: /Сайт/ }).textContent).toContain("ждет «Утвердить»");
    expect(screen.getByRole("tab", { name: /Telegram/ }).textContent).not.toContain("ждет");
    expect(screen.queryByText(/^Обложка записи/)).toBeNull();
  });

  it("площадка картинок не принимает: блока нет, соседним сетям «Сайт» не советуем", async () => {
    const off = (a: ArticleDetail): ArticleDetail => ({ ...a, site_picture: a.site_picture && { ...a.site_picture, can_draw: false } });
    setup({ channel: "site", wrap: (api) => ({ getArticle: async (id) => off(await api.getArticle(id)) }) });
    await screen.findByRole("tab", { name: /Сайт/ });
    expect(screen.queryByRole("region", { name: "Картинка" })).toBeNull();
    await userEvent.click(screen.getByRole("tab", { name: "ВКонтакте" }));
    expect(within(screen.getByRole("tabpanel")).getByText("Картинку сеть возьмет со страницы статьи.")).toBeTruthy();
  });
});
