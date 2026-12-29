import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { createMockApi } from "../api/mock";
import type { Api } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Articles from "./Articles";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}
function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}
function show(query = "mock=connected&mock_posts=all", over: Partial<Api> = {}) {
  URL.createObjectURL = vi.fn(() => "blob:x");
  URL.revokeObjectURL = vi.fn();
  const base = createMockApi(memoryStorage(), `?${query}&mock_login=1`);
  const api: Api = { ...base, listArticles: vi.fn(base.listArticles), ...over };
  render(<ApiProvider api={api}><SessionProvider><Ready><MemoryRouter initialEntries={["/articles"]}><Routes><Route path="/articles" element={<Articles />} /></Routes></MemoryRouter></Ready></SessionProvider></ApiProvider>);
  return api;
}
const ONE = /Расчет воздухообмена/, TWO = /Как выбрать приточную/;
const places = (title: RegExp) => screen.findByRole("group", { name: title });
const row = async (title: RegExp) => (await places(title)).closest("li")!;
/** Открытый пост: тексты других площадок рядом, но скрыты, чтобы недописанная просьба не пропала. */
const post = async (title: RegExp, channel: string) => { const li = await row(title), at = `[data-announcement=${channel}]`; await waitFor(() => expect(li.querySelector(at)).not.toBeNull()); return within(li.querySelector<HTMLElement>(at)!); };
const press = async (title: RegExp, name: RegExp) => userEvent.click(within(await places(title)).getByRole("button", { name }));

describe("тексты площадок в списке", () => {
  it("каждая площадка открывает свой текст в один клик, на экране один", async () => {
    show();
    expect(within(await places(ONE)).getAllByRole("button").map((b) => b.textContent)).toEqual(["Сайт", "Telegram и Дзен", "ВКонтакте", "Threads"]);
    const li = await row(ONE);
    for (const [name, text] of [[/^Telegram/, /Что подготовить до расчета/], [/^ВКонтакте/, /сколько воздуха нужно/], [/^Threads/, /На складе душно/], [/^Сайт/, /Как посчитать воздухообмен/]] as const) {
      await press(ONE, name);
      await waitFor(() => expect(li.textContent).toMatch(text));
      expect(within(li).getAllByRole("button", { expanded: true }).map((b) => b.textContent)).toHaveLength(1);
      expect(within(li).queryAllByRole("tab")).toHaveLength(0); // площадки уже выбраны кнопками
    }
    await press(ONE, /^Сайт/);
    expect(li.textContent).not.toMatch(/Как посчитать воздухообмен/);
  });

  it("поиск и порядок остаются, открыта только одна статья", async () => {
    show();
    await places(ONE);
    await userEvent.selectOptions(screen.getByLabelText("Порядок"), "title");
    await userEvent.type(screen.getByLabelText("Найти статью по названию"), "воздухообм");
    await press(ONE, /^Telegram/);
    await waitFor(async () => expect((await row(ONE)).textContent).toMatch(/Что подготовить до расчета/));
    expect((screen.getByLabelText("Найти статью по названию") as HTMLInputElement).value).toBe("воздухообм");
    expect((screen.getByLabelText("Порядок") as HTMLSelectElement).value).toBe("title");
    await userEvent.clear(screen.getByLabelText("Найти статью по названию"));
    await press(TWO, /^ВКонтакте/);
    expect(document.querySelectorAll(".arow-open")).toHaveLength(1);
    expect((await row(ONE)).querySelector(".arow-open")).toBeNull();
  });

  it("после перегенерации метка в списке меняется сама, статья остается открытой, порядок прежний", async () => {
    const api = show();
    await press(ONE, /^Telegram/);
    const before = [...document.querySelectorAll(".arow-title")].map((e) => e.textContent);
    const li = await row(ONE);
    const tg = await post(ONE, "tg");
    await userEvent.type(tg.getByLabelText("Что изменить?"), "Короче");
    await userEvent.click(tg.getByRole("button", { name: "Перегенерировать пост" }));
    await within(li).findByRole("button", { name: "Применить вариант" }, { timeout: 3000 });
    await waitFor(async () => expect(within(await places(ONE)).getByRole("button", { name: /^Telegram/ }).textContent).toContain("ждет вас"), { timeout: 3000 });
    expect(within(await places(ONE)).getByRole("button", { name: /^ВКонтакте/ }).textContent).not.toContain("ждет");
    await userEvent.click(within(li).getByRole("button", { name: "Оставить текущий" }));
    await waitFor(async () => expect(within(await places(ONE)).getByRole("button", { name: /^Telegram/ }).textContent).not.toContain("ждет"), { timeout: 3000 });
    expect([...document.querySelectorAll(".arow-title")].map((e) => e.textContent)).toEqual(before);
    expect(li.querySelector(".arow-open")).not.toBeNull();
    expect(api.listArticles).toHaveBeenCalledTimes(3);
  });

  it("подпись из общего окна сразу видна в открытом посте", async () => {
    show();
    await press(ONE, /^Telegram/);
    const li = await row(ONE);
    (await post(ONE, "tg")).getByText(/Подписи нет/);
    await userEvent.click(screen.getByRole("button", { name: "Подписи и призывы" }));
    await userEvent.selectOptions(await screen.findByLabelText("Площадка"), "tg");
    await userEvent.type(await screen.findByLabelText("Название"), "Бот");
    await userEvent.type(screen.getByLabelText("Текст подписи"), "Вопросы можно задать в боте @kuhni_bot");
    await userEvent.selectOptions(screen.getByLabelText("Добавлять автоматически"), "1");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    const tg = await post(ONE, "tg");
    await tg.findByText(/Ставится в каждый пост/, {}, { timeout: 3000 });
    expect(li.querySelector("[data-announcement=tg] .post-text")?.textContent).toContain("@kuhni_bot");
    expect(li.querySelector("[data-announcement=vk] .post-text")?.textContent).not.toContain("@kuhni_bot"); // правило одной сети
  });

  it("участник без прав читает тексты и ничего не меняет", async () => {
    show("mock=member&mock_posts=all");
    await press(ONE, /^Telegram/);
    const li = await row(ONE);
    await waitFor(() => expect(li.textContent).toMatch(/Что подготовить до расчета/));
    expect(within(li).queryByLabelText("Что изменить?")).toBeNull();
    expect(screen.queryByRole("button", { name: "Подписи и призывы" })).toBeNull();
  });

  it("прежний сервер площадок не прислал: список работает без кнопок", async () => {
    const base = createMockApi(memoryStorage(), "?mock=connected&mock_login=1");
    show(undefined, { listArticles: async () => (await base.listArticles()).map(({ channels: _c, ...a }) => a) });
    expect(await screen.findByText(ONE)).toBeTruthy();
    expect(screen.queryByRole("group", { name: /^Площадки/ })).toBeNull();
    cleanup();
  });
});
