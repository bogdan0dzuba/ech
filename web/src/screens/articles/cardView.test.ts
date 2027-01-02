import { describe, expect, it } from "vitest";
import { fmtDate } from "../../ui/kit";
import { cardItem } from "./cardFixture";
import { cell, indexShort, systemState, totals, windowOf, yandexIndexText } from "./cardView";

const w = (over: Record<string, unknown>) => ({ status: "ok", from: "2026-11-20", to: "2026-11-26", impressions: 10, clicks: 2, ctr: 20, position: 4.2, fetched_at: "x", source: "s", ...over }) as never;

describe("cell: нет данных не ноль", () => {
  it("сайт отключен: готовое число остается, срок и причина становятся «нет данных» (№1206, замечание 46)", () => {
    expect(cell(w({ clicks: 7 }), "clicks", fmtDate, true).value).toBe(7);
    expect(cell(w({ status: "support_hidden" }), "clicks", fmtDate, true).note).toBe("видит только тот, кто ведет сайт");
    for (const over of [{ status: "pending", ready_on: "2026-12-21" }, { status: "error" }, { status: "unavailable", reason: "not_connected" }, { status: "too_early" }])
      expect(cell(w(over as never), "clicks", fmtDate, true)).toEqual({ value: null, note: "нет данных" });
  });

  it("окно ok с отсутствующим числом дает слово, а не 0", () => {
    expect(cell(w({ position: null }), "position", fmtDate)).toEqual({ value: null, note: "нет данных" });
    expect(cell(w({ impressions: null }), "impressions", fmtDate).value).toBeNull();
    expect(cell(w({ clicks: 0 }), "clicks", fmtDate).value).toBe(0); // ноль, который прислал источник, остается нулем
  });
  it("статусы словами", () => {
    expect(cell(w({ status: "too_early" }), "clicks", fmtDate).note).toBe("рано судить");
    expect(cell(w({ status: "pending", ready_on: "2026-12-21" }), "clicks", fmtDate).note).toBe("ждем до 21.12.2026");
    expect(cell(w({ status: "pending" }), "clicks", fmtDate).note).toBe("еще не собрано");
    expect(cell(w({ status: "support_hidden" }), "clicks", fmtDate).note).toBe("видит только тот, кто ведет сайт");
    expect(cell(w({ status: "unavailable", reason: "not_connected" }), "clicks", fmtDate).note).toBe("не подключено");
    expect(cell(w({ status: "error" }), "clicks", fmtDate).value).toBeNull();
    expect(cell(w({ status: "no_rows" }), "clicks", fmtDate).note).toBe("нет данных");
    expect(cell(w({ status: "gap" }), "clicks", fmtDate).note).toBe("нет данных");
    expect(cell(undefined, "clicks", fmtDate).note).toBe("нет данных");
  });
});

describe("totals: только готовые окна одной системы", () => {
  it("окна не ok не входят в сумму, даже если числа в них проставлены", () => {
    const a = cardItem({ windows: { ...cardItem().windows, after7: w({ impressions: 100, clicks: 10 }) } });
    const b = cardItem({ article_id: "a2", windows: { ...cardItem().windows, after7: w({ status: "pending", impressions: 999, clicks: 99 }) } });
    const c = cardItem({ article_id: "a3", windows: { ...cardItem().windows, after7: w({ status: "support_hidden", impressions: 777, clicks: 77 }) } });
    expect(totals([a, b, c], "google", "after7")).toEqual({ impressions: 100, clicks: 10, counted: 1, total: 3 });
  });
  it("нет ни одной готовой статьи: null, не ноль; Яндекс берет свои окна", () => {
    const t = totals([cardItem()], "google", "after28");
    expect(t.impressions).toBeNull();
    expect(t.clicks).toBeNull();
    expect(totals([cardItem()], "yandex", "after7")).toMatchObject({ impressions: 96, clicks: 4, counted: 1 });
    expect(windowOf(cardItem({ yandex_windows: undefined }), "yandex", "after7")).toBeUndefined();
  });
});

describe("состояние страницы в Яндексе и системы", () => {
  it("не найдена: с оговоркой для новой страницы; нет данных не «не найдена»", () => {
    const gone = { source: "Яндекс Вебмастер", state: "not_in_search" as const, checked_at: "2026-12-15T06:00:00Z" };
    expect(yandexIndexText(cardItem({ indexing: gone }), fmtDate)).toBe("в поиске не найдена, проверено 15.12.2026");
    expect(yandexIndexText(cardItem({ indexing: gone, too_early: true }), fmtDate)).toContain("у новой страницы первые дни это обычно");
    expect(yandexIndexText(cardItem({ indexing: { source: "s", state: null, checked_at: null } }), fmtDate)).toBe("нет данных о странице в поиске");
    expect(indexShort(cardItem({ indexing: gone }))).toBe("no");
    expect(indexShort(cardItem({ indexing: { source: "s", state: null, checked_at: null } }))).toBe("unknown");
  });
  it("система закрыта: причина словами", () => {
    expect(systemState({ google: "not_connected", min_age_days: 14, items: [] }, "google")).toEqual({ ok: false, reason: "не подключено" });
    expect(systemState({ google: "ok", min_age_days: 14, items: [] }, "yandex")).toEqual({ ok: false, reason: "сбор еще не включен" });
    expect(systemState({ google: "ok", yandex: "threshold_unset", min_age_days: 14, items: [] }, "yandex")).toEqual({ ok: false, reason: "Яндекс еще уточняет числа" });
    expect(systemState(undefined, "google").ok).toBe(false);
  });
});
