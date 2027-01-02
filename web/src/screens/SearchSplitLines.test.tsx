import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { normalizeSearchSplit } from "../api/client";
import { ApiProvider } from "../api/context";
import type { Api, SearchSplitPart } from "../api/types";
import { SearchSplitLines, SearchSplitNow } from "./SearchSplitLines";
import { GROWTH_NOTE, splitText } from "./searchSplitModel";

const part = (over: Partial<SearchSplitPart> = {}): SearchSplitPart => ({
  status: "ok", reason: null, period: { from: "2027-01-04", to: "2027-01-31" }, brand_clicks: 12, other_clicks: 40, total_clicks: 60, brand_growth_only: false, partial: false, ...over,
});
const row = (key: string) => document.querySelector(`[data-split="${key}"]`)?.textContent ?? null;
afterEach(cleanup);

describe("Искали услугу или вашу компанию", () => {
  it("числа по группам и переходы, о которых система промолчала", () => {
    expect(splitText("yandex", part())).toBe("по запросам об услугах 40 переходов, по названию компании 12. Еще 8 переходов: Яндекс не показал, по каким запросам.");
    expect(splitText("google", part({ total_clicks: 52 }))).toBe("по запросам об услугах 40 переходов, по названию компании 12.");
    expect(splitText("google", part({ total_clicks: null, brand_clicks: 0, other_clicks: 1 }))).toBe("по запросам об услугах 1 переход, по названию компании ни одного.");
  });

  it("чего не знаем, то не ноль", () => {
    const one = splitText("google", part({ brand_clicks: null }));
    expect(one).toBe("по запросам об услугах 40 переходов, по названию компании числа нет.");
    expect(splitText("google", part({ brand_clicks: null, other_clicks: null }))).toBe("данных пока нет.");
    for (const reason of ["few_data", "no_name", "no_title", "empty", "что-то новое", null]) {
      expect(splitText("google", part({ status: "no_data", reason, brand_clicks: null, other_clicks: null }))).not.toMatch(/\d/);
    }
  });

  it("часть месяца названа частью", () => {
    expect(splitText("yandex", part({ total_clicks: null, partial: true }))).toBe("по запросам об услугах 40 переходов, по названию компании 12. Это часть месяца: за остальные дни Яндекс запросов не прислал.");
    expect(normalizeSearchSplit({ yandex: { status: "ok", partial: true } }).yandex?.partial).toBe(true);
  });

  it("Яндекс и Google отдельно, рост по названию компании назван, даты общие", () => {
    render(<SearchSplitLines split={{ yandex: part({ brand_growth_only: true }), google: part({ status: "no_data", reason: "few_data" }) }} />);
    expect(row("yandex")).toContain(GROWTH_NOTE);
    expect(row("google")).toContain("Google не делит запросы этого сайта");
    expect(document.querySelector(".an-foot")?.textContent).toBe("04.01.2027 - 31.01.2027");
  });

  it("окна разошлись: у каждой строки свои даты", () => {
    render(<SearchSplitLines split={{ yandex: part(), google: part({ period: { from: "2027-01-02", to: "2027-01-29" } }) }} />);
    expect(document.querySelector(".an-foot")).toBeNull();
    expect(row("google")).toContain("02.01.2027 - 29.01.2027");
  });

  it("нечего показать или не загрузилось: блока нет; выбранная система одна", async () => {
    const show = (getSearchSplit: () => Promise<unknown>, system: "all" | "google" = "all") =>
      render(<ApiProvider api={{ getSearchSplit } as unknown as Api}><SearchSplitNow system={system} /></ApiProvider>);
    const failed = vi.fn(() => Promise.reject(new Error("сбой")));
    show(failed);
    await waitFor(() => expect(failed).toHaveBeenCalled());
    expect(document.body.textContent).toBe("");
    cleanup();
    show(async () => ({ yandex: part(), google: part() }), "google");
    await screen.findByRole("region", { name: "Искали услугу или вашу компанию" });
    expect(row("google")).toBeTruthy();
    expect(row("yandex")).toBeNull();
    cleanup();
    show(async () => ({ yandex: part(), google: null }), "google");
    await Promise.resolve();
    expect(document.querySelector("[data-split]")).toBeNull();
  });

  it("незнакомый ответ сервера: пусто, а не ошибка", () => {
    expect(normalizeSearchSplit(null)).toEqual({ yandex: null, google: null });
    expect(normalizeSearchSplit({ yandex: { status: "странно" }, google: { status: "ok", brand_clicks: "7", other_clicks: 3 } })).toEqual({
      yandex: null, google: { status: "ok", reason: null, period: null, brand_clicks: null, other_clicks: 3, total_clicks: null, brand_growth_only: false, partial: false },
    });
  });
});
