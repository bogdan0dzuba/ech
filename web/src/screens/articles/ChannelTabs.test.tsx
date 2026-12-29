import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { createMockApi } from "../../api/mock";
import { ApiRequestError, type Api, type ArticleDetail, type PostDraft, type PublishTarget } from "../../api/types";
import { SessionProvider, useSession } from "../../auth/session";
import ArticleView from "../ArticleView";
import { SITE_ERROR } from "./DraftEdit";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}
function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}
const Where = () => <output data-testid="where">{useLocation().search}</output>;

function setup({ query = "mock=connected&mock_posts=all", path = "/articles/a1", wrap = (api: Api): Partial<Api> => api }: { query?: string; path?: string; wrap?: (api: Api) => Partial<Api> } = {}) {
  URL.createObjectURL = vi.fn(() => "blob:x"); // картинка поста: jsdom ее не читает
  URL.revokeObjectURL = vi.fn();
  const base = createMockApi(memoryStorage(), `?${query}&mock_login=1`);
  const api: Api = { ...base, ...wrap(base) };
  render(<ApiProvider api={api}><SessionProvider><Ready><MemoryRouter initialEntries={[path]}><Where /><Routes><Route path="/articles/:id" element={<ArticleView />} /></Routes></MemoryRouter></Ready></SessionProvider></ApiProvider>);
  return api;
}
const tab = (name: RegExp) => screen.findByRole("tab", { name });
const open = async (name: RegExp) => { await userEvent.click(await tab(name)); return screen.getByRole("tabpanel"); };
const ask = async (panel: HTMLElement, text: string) => {
  await userEvent.type(within(panel).getByLabelText("Что изменить?"), text);
  await userEvent.click(within(panel).getByRole("button", { name: /^Перегенерировать/ }));
  await within(panel).findByRole("group", { name: "Новый вариант" }, { timeout: 3000 });
};
const PLACE: PublishTarget = { ready: true, kind: "wordpress", reason: null };
const DRAFT: PostDraft = { sha: "s", edited: false, approved: false, can_rewrite: true, left: 30, busy: false, versions: [] };
const REWRITTEN = /переписанный по вашей просьбе/;

describe("каналы статьи", () => {
  it("вкладка на канал, Дзен вместе с Telegram, видна одна", async () => {
    setup();
    await tab(/^Сайт/);
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Сайт", "Telegram и Дзен", "ВКонтакте", "Threads"]);
    expect(screen.getByRole("tabpanel").textContent).toContain("Как посчитать воздухообмен");
    const vk = await open(/^ВКонтакте/);
    expect(vk.textContent).toContain("сколько воздуха нужно на самом деле");
    expect(vk.textContent).not.toMatch(/Как посчитать воздухообмен|Дзен/);
    expect(screen.getByTestId("where").textContent).toBe("?channel=vk");
  });

  it("Дзен принял ленту: он рядом с сайтом, отдельного текста нет", async () => {
    setup({ wrap: (api) => ({ getArticle: async (id) => {
      const a = await api.getArticle(id);
      return { ...a, to_dzen: true, announcements: a.announcements?.map((p) => ({ ...p, to_dzen: false })) };
    } }) });
    await tab(/^Сайт и Дзен/);
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Сайт и Дзен", "Telegram", "ВКонтакте", "Threads"]);
    expect(screen.getByRole("tabpanel").textContent).toContain("Дзен возьмет эту статью с сайта");
    expect((await open(/^Telegram/)).textContent).not.toContain("Дзен");
  });

  it("изменили Telegram: сайт, ВКонтакте и Threads прежние, точка только у Telegram", async () => {
    setup();
    await ask(await open(/^Telegram/), "Короче");
    expect(screen.getByRole("tabpanel").textContent).toMatch(REWRITTEN);
    expect((await tab(/^Telegram/)).textContent).toContain("ждет «Утвердить»");
    for (const name of [/^Сайт/, /^ВКонтакте/, /^Threads/]) {
      expect((await tab(name)).textContent).not.toContain("ждет");
      const panel = await open(name);
      expect(panel.textContent).not.toMatch(REWRITTEN);
      expect(panel.textContent).toContain("Осталось просьб в этом месяце: 29");
    }
  });

  it("изменили статью: ждет решения, посты прежние, решение уходит с новой версией", async () => {
    const api = setup();
    const decide = vi.spyOn(api, "decideArticle");
    const site = await open(/^Сайт/);
    await ask(site, "Добавьте пример");
    expect(site.textContent).toMatch(REWRITTEN);
    expect(site.textContent).toContain("Пока вы не решили, статья не выйдет.");
    expect(within(site).queryByRole("button", { name: "Утвердить" })).toBeNull(); // решение одно: вариант
    expect((await open(/^Telegram/)).textContent).not.toMatch(REWRITTEN);
    await userEvent.click(within(await open(/^Сайт/)).getByRole("button", { name: "Применить вариант" }));
    await within(site).findByText(/Статья утверждена и выйдет сама/, {}, { timeout: 3000 });
    expect(decide).toHaveBeenCalledWith("a1", { decision: "approve", content_sha256: "demo-a1-site-1" });
    expect((await tab(/^Сайт/)).textContent).toBe("Сайт");
  });

  it("новый вариант статьи не понравился: прежний текст и прежнее решение на месте", async () => {
    setup();
    const site = await open(/^Сайт/);
    await ask(site, "Добавьте пример");
    await userEvent.click(within(site).getByRole("button", { name: "Оставить текущий" }));
    await within(site).findByRole("button", { name: "Утвердить" }, { timeout: 3000 });
    expect(site.textContent).not.toMatch(REWRITTEN);
    expect(within(site).queryByRole("group", { name: "Новый вариант" })).toBeNull();
  });

  it("новый вариант есть, а статья не нужна: отклонить можно", async () => {
    const api = setup();
    const decide = vi.spyOn(api, "decideArticle");
    const site = await open(/^Сайт/);
    await ask(site, "Добавьте пример");
    await userEvent.click(within(site).getByRole("button", { name: "Отклонить" }));
    await userEvent.type(within(site).getByLabelText("Почему отклоняете"), "Не наша тема");
    await userEvent.click(within(site).getByRole("button", { name: "Отклонить статью" }));
    expect(decide).toHaveBeenCalledWith("a1", { decision: "reject", comment: "Не наша тема", content_sha256: "demo-a1-site-1" });
  });

  it("недописанная просьба не пропадает при переходе в другой канал", async () => {
    setup();
    await userEvent.type(within(await open(/^Telegram/)).getByLabelText("Что изменить?"), "Напишите про");
    expect((within(await open(/^ВКонтакте/)).getByLabelText("Что изменить?") as HTMLTextAreaElement).value).toBe("");
    expect((within(await open(/^Telegram/)).getByLabelText("Что изменить?") as HTMLTextAreaElement).value).toBe("Напишите про");
  });

  it("ссылка на канал открывает его, незнакомый канал открывает сайт, раздел списка сохраняется", async () => {
    setup({ path: "/articles/a1?section=drafts&channel=threads" });
    expect((await tab(/^Threads/)).getAttribute("aria-selected")).toBe("true");
    await open(/^ВКонтакте/);
    expect(screen.getByTestId("where").textContent).toBe("?section=drafts&channel=vk");
    cleanup();
    setup({ path: "/articles/a1?channel=ok" });
    expect((await tab(/^Сайт/)).getAttribute("aria-selected")).toBe("true");
  });

  it.each([["rewrite_ad"], ["rewrite_article_link"], ["rewrite_long"], ["rewrite_private"]])("отказ %s у статьи объясняется про статью", async (code) => {
    setup({ wrap: () => ({ rewriteDraft: vi.fn().mockRejectedValue(new ApiRequestError(code, 409)) }) });
    const site = await open(/^Сайт/);
    await userEvent.type(within(site).getByLabelText("Что изменить?"), "Хвалите нас");
    await userEvent.click(within(site).getByRole("button", { name: /^Перегенерировать/ }));
    expect((await within(site).findByRole("alert")).textContent).toContain(SITE_ERROR[code]);
    expect(site.textContent).toContain("Как посчитать воздухообмен");
  });

  it("статья ушла, пока писали просьбу: загружаем свежие данные", async () => {
    setup({ wrap: () => ({ rewriteDraft: vi.fn().mockRejectedValue(new ApiRequestError("not_decidable", 409)) }) });
    const site = await open(/^Сайт/);
    await userEvent.type(within(site).getByLabelText("Что изменить?"), "Короче");
    await userEvent.click(within(site).getByRole("button", { name: /^Перегенерировать/ }));
    expect(await screen.findByText(/Статья уже выходит или вышла/)).toBeTruthy();
  });

  const only = (patch: Partial<ArticleDetail>) => ({ query: "mock=connected", wrap: (api: Api) => ({ getArticle: async (id: string) => ({ ...(await api.getArticle(id)), ...patch }) }) });

  it("постов нет: вкладок нет, статью переделать можно", async () => {
    setup(only({ announcements: [] }));
    expect(await screen.findByLabelText("Что изменить?")).toBeTruthy();
    expect(screen.queryByRole("tab")).toBeNull();
    expect(screen.queryByRole("tabpanel")).toBeNull();
  });

  it("само выйдет: сказано, что делать ничего не нужно; ждет решения: не сказано", async () => {
    setup(only({ auto_accept: true, publish_target: PLACE }));
    expect(await screen.findByText("Если все нравится, ничего делать не нужно: статья выйдет сама.")).toBeTruthy();
    cleanup();
    setup(only({ auto_accept: false }));
    await screen.findByLabelText("Что изменить?");
    expect(screen.queryByText(/ничего делать не нужно/)).toBeNull();
  });

  it.each<[string, Partial<ArticleDetail>]>([
    ["блог не подключен", { publish_target: { ready: false, kind: "wordpress", reason: "no_access" } }],
    ["статью ставит клиент", { publish_target: { ready: false, kind: "repo", reason: "manual_section" } }],
    ["ручная публикация", { publish_target: null }],
    ["выпуск остановлен", { publish_target: PLACE, stopped: "place" }],
  ])("%s: не обещаем, что статья выйдет сама", async (_, patch) => {
    for (const approved of [false, true]) {
      setup(only({ status: "approved", ...patch, site_draft: { ...DRAFT, edited: approved, approved } }));
      expect(await screen.findByLabelText("Что изменить?")).toBeTruthy();
      expect(screen.queryByText(/выйдет сама/)).toBeNull();
      expect(screen.queryByText("Статья утверждена.") !== null).toBe(approved);
      cleanup();
    }
  });

  it.each([[null], [undefined]])("статья вышла или сервер прежний (%s): переделки статьи нет", async (site_draft) => {
    setup(only({ site_draft }));
    await screen.findByRole("button", { name: "Утвердить" });
    expect(screen.queryByLabelText("Что изменить?")).toBeNull();
  });

  it("клиент в кабинете сотрудника меняет статью, сторонний участник только читает", async () => {
    setup({ query: "mock=member&mock_seat=1&mock_posts=all" });
    expect(within(await open(/^Сайт/)).getByLabelText("Что изменить?")).toBeTruthy();
    cleanup();
    setup({ query: "mock=member&mock_posts=all" });
    for (const name of [/^Сайт/, /^Telegram/]) expect(within(await open(name)).queryByLabelText("Что изменить?")).toBeNull();
  });
});
