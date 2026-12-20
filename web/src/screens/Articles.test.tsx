import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, ArticleSummary } from "../api/types";
import { card } from "./articles/cardFixture";
import Articles from "./Articles";

vi.mock("./BlogConnect", () => ({ BlogStatusLine: () => null }));

const a = (id: string, status: ArticleSummary["status"], title: string): ArticleSummary => ({ id, slug: id, title, status, publish_at: "2026-11-20T09:00:00Z", updated_at: "2026-11-20T09:00:00Z" });

function show(items: ArticleSummary[]) {
  const getArticleCard = vi.fn().mockResolvedValue(card());
  render(
    <ApiProvider api={{ listArticles: vi.fn().mockResolvedValue(items), getArticleCard } as unknown as Api}>
      <MemoryRouter><Articles /></MemoryRouter>
    </ApiProvider>,
  );
  return getArticleCard;
}

describe("список статей", () => {
  it("кнопка «Результаты» только у вышедшей статьи, карточка грузится после нажатия", async () => {
    const get = show([a("a1", "published", "Вышла"), a("a2", "in_review", "Ждет решения статья")]);
    await userEvent.selectOptions(await screen.findByLabelText("Статус статьи"), "all");
    expect(screen.getAllByRole("button", { name: /Результаты статьи/ })).toHaveLength(1);
    expect(get).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: /Результаты статьи «Вышла»/ }));
    expect(await screen.findByRole("region", { name: "В поиске: показы и переходы" })).toBeTruthy();
    expect(get).toHaveBeenCalledWith("a1");
    await userEvent.click(screen.getByRole("button", { name: /Свернуть результаты/ }));
    expect(screen.queryByRole("region", { name: "В поиске: показы и переходы" })).toBeNull();
  });

  it("ровно две вкладки, фильтр статусов со счетчиками", async () => {
    show([a("a2", "in_review", "Ждет решения статья")]);
    expect(await screen.findByRole("option", { name: "Ждут решения (1)" })).toBeTruthy();
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["В работе", "Опубликованы"]);
    await userEvent.selectOptions(screen.getByLabelText("Статус статьи"), "published");
    expect(screen.getByText("В этом разделе пусто")).toBeTruthy();
  });

  it("вкладка публикаций открывает список, возвращение сохраняет согласование", async () => {
    render(<ApiProvider api={{ listArticles: vi.fn().mockResolvedValue([a("a2", "in_review", "Ждет решения статья")]), listPublished: vi.fn().mockResolvedValue({ site_host: null, items: [] }), listPublishedResults: vi.fn().mockResolvedValue({ google: "ok", min_age_days: 14, items: [] }) } as unknown as Api}><MemoryRouter><Articles /></MemoryRouter></ApiProvider>);
    await userEvent.click(await screen.findByRole("tab", { name: "Опубликованы" }));
    expect(await screen.findByText("Пока ничего не вышло")).toBeTruthy();
    await userEvent.click(screen.getByRole("tab", { name: "В работе" }));
    expect(screen.getByText("Ждет решения статья")).toBeTruthy();
  });

  it("прямая ссылка открывает вкладку опубликованных материалов", async () => {
    render(<ApiProvider api={{ listArticles: vi.fn().mockResolvedValue([]), listPublished: vi.fn().mockResolvedValue({ site_host: null, items: [] }), listPublishedResults: vi.fn().mockResolvedValue({ google: "ok", min_age_days: 14, items: [] }) } as unknown as Api}><MemoryRouter initialEntries={["/articles?section=published"]}><Articles /></MemoryRouter></ApiProvider>);
    expect((await screen.findByRole("tab", { name: "Опубликованы" })).getAttribute("aria-selected")).toBe("true");
    expect(await screen.findByText("Пока ничего не вышло")).toBeTruthy();
  });
});
