import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { ApiRequestError, type Api, type ArticleReading } from "../../api/types";
import ReaderBehavior from "./ReaderBehavior";
import { reading, sharesOf, week } from "./readingFixture";

function show(r: ArticleReading | Error) {
  const getArticleReading = r instanceof Error ? vi.fn().mockRejectedValue(r) : vi.fn().mockResolvedValue(r);
  render(
    <ApiProvider api={{ getArticleReading } as unknown as Api}>
      <ReaderBehavior articleId="a1" />
    </ApiProvider>,
  );
  return getArticleReading;
}
const tile = (metric: string) => document.querySelector(`[data-metric="${metric}"]`)!.textContent!;

describe("как читают статью", () => {
  it("итоги: просмотры, доли с основанием, активность; недели по таблице", async () => {
    const get = show(reading());
    await screen.findByRole("table", { name: "Чтение статьи по неделям" });
    expect(get).toHaveBeenCalledWith("a1");
    expect(tile("reading-views")).toMatch(/Просмотры.*300/);
    expect(tile("reading-scroll")).toMatch(/43,3%.*от всех просмотров/);
    expect(tile("reading-read")).toMatch(/23,3%.*от всех просмотров.*53,8%.*из долиставших до конца/);
    expect(tile("reading-seconds")).toMatch(/51,7 с/);
    const rows = screen.getAllByRole("row");
    expect(rows[1].textContent).toMatch(/14\.12\.2026.*20\.12\.2026.*200.*45%.*25%.*55 с.*20%/);
    expect(rows[2].textContent).toContain("неделя выхода");
  });

  it("ограничения названы: границы текста не подтверждены, другая серия не складывается, недели без строки не входят в итог", async () => {
    show(reading({ window: { ...reading().window, other_series: [{ markup: "echo_v1", tz: "Europe/Moscow", weeks: 2 }], weeks_without_rows: 1 } }));
    await screen.findByRole("table", { name: "Чтение статьи по неделям" });
    expect(document.querySelector('[data-note="boundary"]')).toBeTruthy();
    expect(document.querySelector('[data-note="other-series"]')!.textContent).toMatch(/Еще 2 недели.*не складываем/);
    expect(document.body.textContent).toMatch(/За 1 неделю Метрика не показала статью.*в итог они не входят/);
  });

  it("подтвержденная граница: пометки нет", async () => {
    show(reading({ boundary_confirmed: true }));
    await screen.findByRole("table", { name: "Чтение статьи по неделям" });
    expect(document.querySelector('[data-note="boundary"]')).toBeNull();
  });

  it("мало просмотров: долю не показывают и не пишут нулем", async () => {
    const w = week("2026-12-14", { views: 10, full_scroll: 4, full_read: 2, seconds: 300, shares: sharesOf(10, 4, 2, 300) });
    show(reading({ weeks: [w], window: { ...reading().window, views: 10, full_scroll: 4, full_read: 2, seconds: 300, shares: sharesOf(10, 4, 2, 300) } }));
    await screen.findByRole("table", { name: "Чтение статьи по неделям" });
    expect(tile("reading-scroll")).toMatch(/мало данных \(меньше 30\)/);
    expect(tile("reading-scroll")).toContain("мало просмотров: долю не показываем");
    expect(document.body.textContent).not.toMatch(/\b0%/);
  });

  it("неделя без строки, пустая, ошибочная и несогласованная: словами, не нулем", async () => {
    show(reading({ weeks: [
      week("2026-12-07", { state: "not_in_report", views: null, shares: null, recirculation: null }),
      week("2026-12-14", { state: "inconsistent", shares: null, recirculation: null }),
      week("2026-12-21", { state: "error", views: null, shares: null, recirculation: null }),
    ] }));
    const t = await screen.findByRole("table", { name: "Чтение статьи по неделям" });
    const text = t.textContent!;
    expect(text).toContain("Метрика не показала статью за эту неделю: данных нет, это не ноль");
    expect(text).toContain("Числа недели не сходятся между собой, долей нет");
    expect(text).toContain("Сбор недели не удался");
  });

  it("группа показателей с отказом: время и переходы «нет данных», просмотры остаются", async () => {
    show(reading({ weeks: [week("2026-12-14", { time_state: "bad_response", recirc_state: "http_bad_request", seconds: null, users: null, recirculated: null })] }));
    const t = await screen.findByRole("table", { name: "Чтение статьи по неделям" });
    const cells = within(t).getAllByRole("row")[1].querySelectorAll("td");
    expect(cells[0].textContent).toBe("100");
    expect(cells[3].textContent).toBe("нет данных");
    expect(cells[4].textContent).toBe("нет данных");
  });

  it("цели отдельно и честно: это не чтение и не заявки", async () => {
    const g = { status: "ok" as const, reason: null, from: "2026-11-20", to: "2026-12-17", fetched_at: "2026-12-18T06:00:00Z", visits: 22, leads: null, leads_reason: "not_chosen" as const };
    show(reading({ goals: { source: "Яндекс Метрика", kind: "search_visits_entering_article", definition: "Визиты людей из поиска, начавшиеся на странице этой статьи", periods: { "28": g, "90": { ...g, status: "no_data", visits: null } } } }));
    const b = await screen.findByRole("region", { name: "Входы из поиска и цели" });
    expect(b.textContent).toMatch(/28 дней.*22.*цели не выбраны/);
    expect(b.textContent).toMatch(/90 дней.*нет данных/);
    expect(b.textContent).toContain("Они не равны чтению и принятым заявкам");
  });

  it.each([
    ["not_published", "Статья еще не вышла"],
    ["content_wait", "Числа появятся, когда Метрика насчитает первые просмотры"],
    ["content_off", "выключен их учет или выбрана не та разметка"],
    ["not_connected", "Яндекс не подключен"],
    ["no_counter", "не выбран счетчик"],
    ["too_early", "первая неделя еще не закончилась"],
    ["markup_changed", "меняли разметку"],
    ["weird_code", "Данных нет, это не ноль"],
  ])("нет данных, причина %s словами", async (reason, text) => {
    show(reading({ status: "no_data", reason, weeks: [] }));
    const el = await vi.waitFor(() => {
      const found = document.querySelector('[data-state="no-data"]');
      if (!found) throw new Error("ждем блок");
      return found;
    });
    expect(el.textContent).toContain(text);
    expect(el.textContent).not.toMatch(/\b0\b/);
  });

  it("ошибка загрузки: сообщение и повтор, карточка не падает", async () => {
    show(new Error("boom"));
    expect(await screen.findByText("Не удалось загрузить чтение статьи")).toBeTruthy();
  });

  it("ноль просмотров, вся серия без строк и неполная серия называются словами", async () => {
    const zero = week("2026-12-14", { views: 0, full_scroll: 0, full_read: 0, seconds: 0, shares: sharesOf(0, 0, 0, 0) });
    zero.shares!.scrolled_of_views.reason = "zero";
    zero.shares!.seconds_per_view.reason = "zero";
    show(reading({ weeks: [zero] }));
    const t = await screen.findByRole("table", { name: "Чтение статьи по неделям" });
    const cells = within(t).getAllByRole("row")[1].querySelectorAll("td");
    expect(cells[3].textContent).toBe("просмотров не было");
  });

  it("серия без данных: Метрика не показала статью; неполная серия оговорена", async () => {
    const empty = { ...reading().window, series: null, weeks_with_data: 0, views: null, full_scroll: null, full_read: null, seconds: null, shares: null };
    const { unmount } = render(
      <ApiProvider api={{ getArticleReading: vi.fn().mockResolvedValue(reading({ weeks: [week("2026-12-14", { state: "not_in_report", views: null, shares: null, recirculation: null })], window: empty })) } as unknown as Api}>
        <ReaderBehavior articleId="a1" />
      </ApiProvider>,
    );
    await vi.waitFor(() => {
      if (!document.querySelector('[data-note="not-in-report"]')) throw new Error("ждем");
    });
    unmount();
    show(reading({ weeks: [...reading().weeks, week("2026-12-21", { state: "error", views: null, shares: null, recirculation: null })], window: { ...reading().window, complete: false } }));
    await vi.waitFor(() => {
      if (!document.querySelector('[data-note="incomplete"]')) throw new Error("ждем");
    });
    expect(document.querySelector('[data-note="incomplete"]')!.textContent).not.toContain("разметк");
  });

  it("другая серия без сбоев: про нее одна строка, про недели без чисел не пишем", async () => {
    show(reading({ window: { ...reading().window, complete: false, other_series: [{ markup: "echo_v1", tz: "Europe/Moscow", weeks: 1 }] } }));
    await screen.findByRole("table", { name: "Чтение статьи по неделям" });
    expect(document.querySelector('[data-note="other-series"]')).toBeTruthy();
    expect(document.querySelector('[data-note="incomplete"]')).toBeNull();
  });

  it("адрес занят другой статьей: причина словами, а не ноль и не «Метрика не показала»", async () => {
    const shared = week("2026-12-21", { state: "shared_address", views: null, shares: null, recirculation: null });
    show(reading({ weeks: [...reading().weeks, shared], goals: { source: "Яндекс Метрика", kind: "search_visits_entering_article", definition: "Визиты людей из поиска", periods: { "28": { status: "no_data", reason: "shared_address", from: "2026-12-01", to: "2026-12-28", fetched_at: null, visits: null, leads: null, leads_reason: null } } } }));
    const t = await screen.findByRole("table", { name: "Чтение статьи по неделям" });
    expect(t.textContent).toContain("Адрес занимает другая наша статья: числа недели показаны у нее");
    expect(document.querySelector('[data-note="incomplete"]')).toBeTruthy();
    expect(document.querySelector('[data-block="reading-goals"]')!.textContent).toContain("адрес занимает другая статья, числа у нее");
  });

  it("режим поддержки: чтение закрыто, сказано словами и без кнопки повтора", async () => {
    show(new ApiRequestError("support_forbidden", 403));
    const el = await vi.waitFor(() => {
      const found = document.querySelector('[data-state="support"]');
      if (!found) throw new Error("ждем блок");
      return found;
    });
    expect(el.textContent).toContain("В режиме поддержки чтение статьи не показывается");
    expect(screen.queryByRole("button", { name: /Повторить/ })).toBeNull();
  });

  it("метод API отсутствует: ошибка в блоке, а не обвал", async () => {
    render(
      <ApiProvider api={{} as unknown as Api}>
        <ReaderBehavior articleId="a1" />
      </ApiProvider>,
    );
    expect(await screen.findByText("Не удалось загрузить чтение статьи")).toBeTruthy();
  });
});
