import { describe, expect, it } from "vitest";
import updates from "../generated/search-updates.json";
import type { PublishedResultItem, ResultWindow } from "../api/types";
import { fmtDate } from "../ui/kit";
// @ts-expect-error скрипт сборки на JavaScript, без описания типов
import { forEveryone } from "../../scripts/gen-search-updates.mjs";
import { googleHadImpressions, updatesDuring, windowText } from "./results";

const w = (status: ResultWindow["status"], extra: Partial<ResultWindow> = {}): ResultWindow => ({
  status, from: "2026-11-20", to: "2026-11-26", impressions: null, clicks: null, ctr: null, position: null, fetched_at: null, source: "Google Search Console", ...extra,
});

describe("результаты статьи: подписи", () => {
  it("ноль показов это число, а нет данных это слова", () => {
    expect(windowText(w("ok", { impressions: 0, clicks: 0, ctr: 0, position: null }), fmtDate)).toBe("показы 0 · клики 0 · доля кликов 0,00% · средняя позиция нет данных");
    expect(windowText(w("no_rows"), fmtDate)).toBe("Google не вернул данных за этот период");
    expect(windowText(w("too_early"), fmtDate)).toBe("Рано судить");
    expect(windowText(w("pending", { ready_on: "2026-12-21" }), fmtDate)).toContain("21.12.2026");
    expect(windowText(w("unavailable", { reason: "no_site" }), fmtDate)).toBe("Не выбран сайт Search Console");
    expect(windowText(w("unavailable", { reason: "unknown_code" }), fmtDate)).toBe("Нет данных");
  });

  it("Google «получал показы» только по числам больше нуля, не по статусу", () => {
    const item = (win: ResultWindow) => ({ windows: { before7: win, after7: win, before28: win, after28: win } }) as unknown as PublishedResultItem;
    expect(googleHadImpressions(item(w("ok", { impressions: 3 })))).toBe(true);
    expect(googleHadImpressions(item(w("ok", { impressions: 0 })))).toBe(false);
    expect(googleHadImpressions(item(w("no_rows")))).toBe(false);
  });
});

describe("обновления поиска из справочника", () => {
  it("анонс без запуска в список не попадает, начало это запуск, а не анонс", () => {
    const by = new Map(updates.map((u) => [u.id, u]));
    expect(by.has("google-2027-01-core") && by.get("google-2027-01-core")!.from < "2027-01-01").toBe(false);
    expect(by.has("yandex-2024-03-22-core-announcement-1")).toBe(false);
    expect(by.get("google-2026-12-core")?.from).toBe("2026-12-02");
  });

  it("список собран из справочника: Google и Яндекс, даты ISO, конец не раньше начала", () => {
    expect(updates.length).toBeGreaterThan(10);
    for (const u of updates) {
      expect(["google", "yandex"]).toContain(u.platform);
      expect(u.from).toMatch(/^\d{4}-\d{2}-\d{2}$/);
      expect(u.to >= u.from).toBe(true);
      expect(u.title.length).toBeGreaterThan(5);
    }
  });

  it("попадают только обновления, пересекающиеся с периодом (28 дней до и после выхода)", () => {
    const item = { windows: { before28: w("no_rows", { from: "2026-10-23", to: "2026-11-19" }), after28: w("ok", { from: "2026-11-20", to: "2026-12-17" }) } } as unknown as PublishedResultItem;
    const found = updatesDuring(item, [
      { id: "in", platform: "google", title: "Внутри периода", from: "2026-11-10", to: "2026-11-24", importance: "major" },
      { id: "edge", platform: "yandex", title: "На краю периода", from: "2026-12-17", to: "2026-12-20", importance: "minor" },
      { id: "out-before", platform: "google", title: "До периода", from: "2026-09-01", to: "2026-10-22", importance: "major" },
      { id: "out-after", platform: "google", title: "После периода", from: "2026-12-18", to: "2026-12-18", importance: "major" },
    ]);
    expect(found.shown.map((u) => u.id)).toEqual(["in", "edge"]); // значимое первым
    expect(found.more).toBe(0);
  });
});

describe("предел списка обновлений", () => {
  it("показывает не больше четырех, остальное числом", () => {
    const item = { windows: { before28: w("no_rows", { from: "2026-10-23", to: "2026-11-19" }), after28: w("ok", { from: "2026-11-20", to: "2026-12-17" }) } } as unknown as PublishedResultItem;
    const many = Array.from({ length: 7 }, (_, i) => ({ id: `u${i}`, platform: "google" as const, title: `Событие ${i}`, from: "2026-11-10", to: "2026-11-11", importance: i < 2 ? "minor" : "major" }));
    const found = updatesDuring(item, many);
    expect(found.shown).toHaveLength(4);
    expect(found.shown.every((u) => u.importance === "major")).toBe(true);
    expect(found.more).toBe(3);
  });
});

describe("список обновлений поиска для кабинета", () => {
  it("не берет анонсы и события только для части людей", () => {
    expect(forEveryone({ status: "announced", scope: "global" })).toBe(false);
    expect(forEveryone({ status: "limited", scope: "Участники Лаборатории Поиска" })).toBe(false);
    expect(forEveryone({ status: "published", scope: "opt_in" })).toBe(false);
    expect(forEveryone({ status: "published", scope: "unspecified" })).toBe(true);
    expect(forEveryone({ status: "completed", scope: "global" })).toBe(true);
  });
});
