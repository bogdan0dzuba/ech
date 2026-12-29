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
/** Окно «Картинка публикации»: стиль, сюжет, сохранить. */
const write = async (el: HTMLElement, style: string, scene = "") => {
  await userEvent.click(within(el).getByRole("button", { name: /промпт/ }));
  const box = await screen.findByRole("dialog", { name: "Картинка публикации" });
  await userEvent.clear(within(box).getByLabelText("Стиль и композиция"));
  await userEvent.type(within(box).getByLabelText("Стиль и композиция"), style);
  if (scene) await userEvent.type(within(box).getByLabelText("Сюжет только для этой публикации"), scene);
  return box;
};
const saveIt = async (box: HTMLElement) => {
  await userEvent.click(within(box).getByRole("button", { name: "Сохранить промпт" }));
  await vi.waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
};
const draw = async (el: HTMLElement, text: string) => {
  await saveIt(await write(el, text));
  await userEvent.click(await within(el).findByRole("button", { name: /^Нарисовать/ }));
};
const pick = (box: HTMLElement) => within(box).getByLabelText<HTMLSelectElement>("Шаблон промпта");
const value = (box: HTMLElement, label: string) => within(box).getByLabelText<HTMLTextAreaElement>(label).value;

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

  it("сохранение промпта не рисует и согласие не трогает, весь промпт виден заранее", async () => {
    const drawPicture = vi.fn();
    setup({ wrap: () => ({ drawPicture }) });
    const el = await block();
    expect(within(el).getByText(/не задан/)).toBeTruthy();
    expect(within(el).queryByRole("button", { name: /^Нарисовать/ })).toBeNull();
    const box = await write(el, "Плоская иллюстрация", "Склад в Туле");
    const all = within(box).getByRole("group", { name: "Итоговый промпт" });
    expect(all.textContent).toMatch(/Плоская иллюстрация\nСклад в Туле/);
    expect(all.textContent).toContain("без букв, цифр, логотипов");
    await saveIt(box);
    expect(await within(el).findByText(/сохранен для этой публикации/)).toBeTruthy();
    expect(within(el).getByText(/Плоская иллюстрация\s+Склад в Туле/)).toBeTruthy();
    expect(drawPicture).not.toHaveBeenCalled();
    expect(screen.queryByText(/Этот пост меняли/)).toBeNull();
    expect(within(el).getByText(/Осталось просьб в этом месяце: 30/)).toBeTruthy();
  });

  it("стиль площадки: новый стиль сам попадает в библиотеку, у сайта он свой, сохраненный промпт от шаблона не зависит", async () => {
    setup();
    const el = await block();
    let box = await write(el, "Акварель");
    await userEvent.selectOptions(pick(box), "Фотография (готовый)");
    expect(value(box, "Название шаблона")).toBe("Фотография");
    expect(value(box, "Стиль и композиция")).toMatch(/Естественный свет/);
    await userEvent.click(within(box).getByLabelText("По умолчанию для этой площадки"));
    await saveIt(box);
    await userEvent.click(within(el).getByRole("button", { name: "Изменить промпт картинки" }));
    box = await screen.findByRole("dialog");
    expect(pick(box).selectedOptions[0].textContent).toBe("Фотография (для площадки)");
    expect(within(box).getByLabelText<HTMLInputElement>("По умолчанию для этой площадки").checked).toBe(true);
    await userEvent.type(within(box).getByLabelText("Стиль и композиция"), " Утро.");
    expect(within(box).getByText(/Стиль изменен только здесь/)).toBeTruthy();
    // шаблон удалили: стиль публикации остается
    await userEvent.click(within(box).getByRole("button", { name: "Удалить" }));
    await vi.waitFor(() => expect(within(box).queryByRole("button", { name: "Удалить" })).toBeNull());
    expect(value(box, "Стиль и композиция")).toMatch(/Утро\.$/);
    await userEvent.click(within(box).getByRole("button", { name: "Отмена" }));
    expect(within(el).getByText(/сохранен для этой публикации/)).toBeTruthy();
    await userEvent.click(screen.getByRole("tab", { name: /Сайт/ }));
    expect(within(await block()).getByText(/не задан/)).toBeTruthy();
  });

  it("публикация без своего промпта рисуется стилем площадки", async () => {
    setup({ wrap: (api) => ({ getArticle: async (id) => with_(await api.getArticle(id), { default: "t1" }) }) });
    const el = await block();
    expect(within(el).getByText(/стиль площадки «Светлый фон, один предмет»/)).toBeTruthy();
    expect(within(el).getByRole("button", { name: "Нарисовать" })).toBeTruthy();
  });

  it("новый шаблон просит название, чужое имя не затирает", async () => {
    setup();
    const box = await write(await block(), "Светлый фон, без людей");
    await userEvent.click(within(box).getByRole("button", { name: "+ Создать" }));
    expect(value(box, "Стиль и композиция")).toBe("");
    await userEvent.type(within(box).getByLabelText("Стиль и композиция"), "Чертеж");
    await userEvent.click(within(box).getByRole("button", { name: "Сохранить шаблон" }));
    expect(within(box).getByRole("alert").textContent).toContain("Назовите шаблон");
    await userEvent.type(within(box).getByLabelText("Название шаблона"), "Светлый  фон, один предмет");
    await userEvent.click(within(box).getByRole("button", { name: "Сохранить шаблон" }));
    expect(within(box).getByRole("alert").textContent).toContain("уже есть");
    await userEvent.clear(within(box).getByLabelText("Название шаблона"));
    await userEvent.type(within(box).getByLabelText("Название шаблона"), "Синий чертеж");
    await userEvent.click(within(box).getByRole("button", { name: "Сохранить шаблон" }));
    await vi.waitFor(() => expect(pick(box).selectedOptions[0].textContent).toBe("Синий чертеж"));
    expect(value(box, "Стиль и композиция")).toBe("Чертеж");
  });

  it("начатый шаблон не пропадает, пока смотрят готовый", async () => {
    setup();
    const box = await write(await block(), "Светлый фон");
    await userEvent.click(within(box).getByRole("button", { name: "+ Создать" }));
    await userEvent.type(within(box).getByLabelText("Название шаблона"), "Синий чертеж");
    await userEvent.type(within(box).getByLabelText("Стиль и композиция"), "Чертеж");
    await userEvent.selectOptions(pick(box), "ready-photo");
    await userEvent.click(within(box).getByRole("button", { name: "+ Создать" }));
    expect(value(box, "Название шаблона")).toBe("Синий чертеж");
    expect(value(box, "Стиль и композиция")).toBe("Чертеж");
    await userEvent.click(within(box).getByRole("button", { name: "Сохранить шаблон" }));
    await vi.waitFor(() => expect(pick(box).selectedOptions[0].textContent).toBe("Синий чертеж"));
    await userEvent.click(within(box).getByRole("button", { name: "+ Создать" }));
    expect(value(box, "Стиль и композиция")).toBe("");
  });

  it("начатый шаблон цел, когда из него сохранили готовый стиль под своим именем", async () => {
    setup();
    const box = await write(await block(), "Светлый фон");
    await userEvent.click(within(box).getByRole("button", { name: "+ Создать" }));
    await userEvent.type(within(box).getByLabelText("Название шаблона"), "Черновой");
    await userEvent.type(within(box).getByLabelText("Стиль и композиция"), "Чертеж");
    await userEvent.selectOptions(pick(box), "ready-photo");
    await userEvent.click(within(box).getByRole("button", { name: "Сохранить шаблон" }));
    await vi.waitFor(() => expect(pick(box).selectedOptions[0].textContent).toBe("Фотография"));
    await userEvent.click(within(box).getByRole("button", { name: "+ Создать" }));
    expect(value(box, "Название шаблона")).toBe("Черновой");
    expect(value(box, "Стиль и композиция")).toBe("Чертеж");
  });

  it("отказ сервера виден в окне, текст остается", async () => {
    setup();
    const box = await write(await block(), "Чертеж", "https://kuhni.ru");
    await userEvent.click(within(box).getByRole("button", { name: "Сохранить промпт" }));
    expect((await within(box).findByRole("alert")).textContent).toContain("одной ссылки мало");
    expect(value(box, "Сюжет только для этой публикации")).toBe("https://kuhni.ru");
  });

  it("шаблон удалили в другом окне: его можно назвать и сохранить заново", async () => {
    let api!: Api;
    setup({ wrap: (x) => ((api = x), {}) });
    const el = await block();
    await userEvent.click(within(el).getByRole("button", { name: /промпт/ }));
    const box = await screen.findByRole("dialog");
    await userEvent.click(within(box).getByLabelText("По умолчанию для этой площадки"));
    await api.deletePictureTemplate("a1", "t1");
    await userEvent.click(within(box).getByRole("button", { name: "Сохранить промпт" }));
    expect((await within(box).findByRole("alert")).textContent).toContain("удалили в другом окне");
    await userEvent.type(await within(box).findByLabelText("Название шаблона"), "Снова");
    await saveIt(box);
    expect(await within(el).findByText(/сохранен для этой публикации/)).toBeTruthy();
  });

  it("стиль площадки удалили в другом окне, галочка осталась: новый шаблон ее получает", async () => {
    let api!: Api;
    setup({ wrap: (x) => {
      api = x;
      const ready = x.savePicturePrompt("a1", "tg", { style: "Один предмет крупно на светлом фоне, без людей", scene: "", template: "t1", default: true });
      return { getArticle: async (id) => { await ready; return x.getArticle(id); } };
    } });
    await userEvent.click(within(await block()).getByRole("button", { name: /промпт/ }));
    const box = await screen.findByRole("dialog");
    await api.deletePictureTemplate("a1", "t1");
    expect(within(box).getByLabelText<HTMLInputElement>("По умолчанию для этой площадки").checked).toBe(true);
    await userEvent.type(within(box).getByLabelText("Стиль и композиция"), " и тень");
    await userEvent.click(within(box).getByRole("button", { name: "Сохранить шаблон" }));
    await vi.waitFor(() => expect(pick(box).value).toMatch(/^t1-/));
    await saveIt(box);
    const a = await api.getArticle("a1");
    expect(a.announcements!.find((x) => x.channel === "tg")!.picture!.default).toBe(a.picture_templates![0].id);
  });

  it("галочку не трогали: стиль площадки не меняется", async () => {
    const savePicturePrompt = vi.fn().mockRejectedValue(new ApiRequestError("not_decidable", 409));
    setup({ wrap: () => ({ savePicturePrompt }) });
    const box = await write(await block(), "Стиль", "Сюжет");
    await userEvent.click(within(box).getByRole("button", { name: "Сохранить промпт" }));
    expect(savePicturePrompt).toHaveBeenCalledWith("a1", "tg", { style: "Стиль", scene: "Сюжет", template: "t1", default: null });
  });

  it("прежний сервер промптов не знает: рисовать не предлагаем, обложка видна", async () => {
    setup({ wrap: (api) => ({ getArticle: async (id) => with_(await api.getArticle(id), { prompt: undefined }) }) });
    const el = await block();
    expect(await within(el).findByAltText(/Обложка со словами/)).toBeTruthy();
    expect(within(el).queryByRole("button", { name: /промпт/ })).toBeNull();
  });

  it("отказ объясняет словами, промпт на месте", async () => {
    setup({ wrap: () => ({ drawPicture: vi.fn().mockRejectedValue(new ApiRequestError("picture_failed", 409)) }) });
    const el = await block();
    await draw(el, "Склад");
    expect((await within(el).findByRole("alert")).textContent).toContain(PICTURE_ERROR.picture_failed);
    expect(within(el).getByText("Склад")).toBeTruthy();
  });

  it("рисование выключено: обложка видна, промпта нет", async () => {
    setup({ wrap: (api) => ({ getArticle: async (id) => with_(await api.getArticle(id), { can_draw: false }) }) });
    const el = await block();
    expect(await within(el).findByAltText(/Обложка со словами/)).toBeTruthy();
    expect(within(el).queryByRole("button", { name: /промпт/ })).toBeNull();
  });

  it("просьбы кончились или картинку уже рисуют: лишнего запроса нет", async () => {
    setup({ wrap: (api) => ({ getArticle: async (id) => with_(await api.getArticle(id), { left: 0 }) }) });
    expect(within(await block()).getByText(/Просьбы на этот месяц закончились/)).toBeTruthy();
  });

  it("у ВКонтакте своей картинки нет, и об этом сказано", async () => {
    setup({ channel: "vk" });
    const panel = await screen.findByRole("tabpanel");
    expect(within(panel).getByText("Картинку сеть возьмет со страницы статьи. Поменять ее можно там, где текст для сайта.")).toBeTruthy();
    expect(within(panel).queryByRole("button", { name: /промпт картинки/i })).toBeNull();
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
