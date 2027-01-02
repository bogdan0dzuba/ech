import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { normalizePageLift } from "../../api/client";
import { ApiProvider } from "../../api/context";
import { createMockApi } from "../../api/mock";
import { demoPageLift } from "../../api/mockPageEdit";
import type { Api, LiftedPage, PageLift } from "../../api/types";
import { LiftedPages, liftText } from "./LiftedPages";

function show(data: PageLift | Error) {
  const api = { ...createMockApi(), getPageLift: vi.fn(async () => { if (data instanceof Error) throw data; return data; }) };
  render(<ApiProvider api={api as unknown as Api}><LiftedPages /></ApiProvider>);
}
const block = () => waitFor(() => { const el = document.querySelector('[data-role="lifted"]'); if (!el) throw new Error("нет"); return el; });
const [waiting, better] = demoPageLift().items;
const row = (over: Partial<LiftedPage>): LiftedPage => ({ ...better, ...over });

describe("Страницы, которые подняли в поиске (Issue #2054)", () => {
  it("говорит, сколько подняли, сколько ждет и что с каждой", async () => {
    show(demoPageLift());
    const text = (await block()).textContent;
    expect(text).toContain("Стали ближе к первой странице поиска: 1 страница.");
    expect(text).toContain("Поднимаем к первой странице поиска: 1 страница.");
    expect(text).toContain("Яндекс: вышла на первую страницу, среднее место было 17,8, стало 8,6.");
  });

  it("не выросли: так и сказано; ссылок не ставили: блока нет; сбой назван", async () => {
    show(demoPageLift({ raised: 0, waiting: 0, items: [row({ result: "same" })] }));
    expect((await block()).textContent).toContain("места заметно не выросли");
    document.body.innerHTML = "";
    show(demoPageLift({ raised: 0, waiting: 0, items: [row({ result: "same", reason: "with_others" })] }));
    expect((await block()).textContent).toContain("места изменились, но со ссылками мы это не связываем, причины ниже.");
    expect(document.body.textContent).not.toContain("не изменилось");
    expect(document.body.textContent).not.toContain("место стало ниже");
    document.body.innerHTML = "";
    show(demoPageLift({ raised: 0, waiting: 0, items: [row({ result: "same", reason: "with_others" }), row({ url: "https://a.ru/x/", result: "worse" })] }));
    expect((await block()).textContent).toContain("где-то место стало ниже, а где-то изменилось так, что со ссылками мы это не связываем. Подробности ниже.");
    document.body.innerHTML = "";
    show(demoPageLift({ raised: 0, waiting: 0, items: [row({ result: "unknown", reason: "no_numbers" })] }));
    expect((await block()).textContent).toMatch(/сравнить места не вышло, причины ниже\..*поиск не прислал чисел/);
    document.body.innerHTML = "";
    show(demoPageLift({ items: [] }));
    show(new Error("x"));
    await screen.findByText(/не загрузилось/);
    expect(document.querySelector('[data-role="lifted"]')).toBeNull();
  });

  it.each([
    [waiting, "Google: ссылка на сайте с 10.12.2026, место сравним после 17.01.2027"],
    [row({ after: { ...better.after!, position: 10.1 } }), "Яндекс: стала ближе к первой странице, среднее место было 17,8, стало 10,1"],
    [row({ reason: "no_control" }), "Яндекс: вышла на первую страницу, среднее место было 17,8, стало 8,6. Похожих страниц для сравнения не было, поэтому это наблюдение"],
    [row({ result: "worse", after: { ...better.after!, position: 25 } }), "Яндекс: опустилась, среднее место было 17,8, стало 25"],
    [row({ result: "same", reason: "with_others", before: { ...better.before!, position: 18 }, after: { ...better.after!, position: 9 } }), "Яндекс: стала выше, среднее место было 18, стало 9, но сдвинулись и похожие страницы без ссылок, поэтому со ссылкой это не связываем"],
    [row({ result: "same", reason: "clicks", before: { ...better.before!, position: 18 }, after: { ...better.after!, position: 9 } }), "Яндекс: стала выше, среднее место было 18, стало 9, но кликов стало меньше, поэтому со ссылкой это не связываем"],
    [row({ result: "same", reason: "clicks", before: { ...better.before!, position: 18 }, after: { ...better.after!, position: 24 } }), "Яндекс: стала ниже, среднее место было 18, стало 24, но кликов стало больше, поэтому со ссылкой это не связываем"],
    [row({ result: "same", after: null }), "Яндекс: место заметно не изменилось"],
    [row({ result: "unknown", reason: "changed_too" }), "Яндекс: за это время меняли и саму страницу, что помогло, не понять"],
    [row({ result: "unknown", reason: "x" }), "Яндекс: сравнить не вышло"],
  ])("итог словами %#", (page, text) => expect(liftText(page)).toBe(text));

  it("ответ сотруднику без чисел и чужой мусор читаются без падения", () => {
    expect(normalizePageLift({ total: 3, pages: [{ url: "https://a.ru/x/", title: null }, { url: "javascript:1" }] })).toEqual({ total: 3, raised: 0, waiting: 0, pages: [{ url: "https://a.ru/x/", title: null }], items: [] });
    expect(normalizePageLift({ pages: [], items: [{ url: "https://a.ru/", engine: "bing" }, { url: "https://a.ru/", engine: "google", result: "?" }] }).items).toMatchObject([{ engine: "google", result: null, before: null }]);
    expect(() => normalizePageLift({})).toThrow();
  });
});
