import { describe, expect, it } from "vitest";
import { normalizeSitePages } from "../api/client";
import { demoSitePages, type MockAnalyticsState } from "../api/mockAnalytics";
import type { Site } from "../api/types";
import type { SearchUpdate } from "./results";
import { collectedWeek, pageChange, pagesBlocked, pagesNotes, pagesUpdates } from "./sitePagesModel";

const st: MockAnalyticsState = { scenario: "connected", site: { url: "https://lida.example" } as Site, connection: "connected", google: null };
const fmt = (s: string) => s;

describe("страницы и статьи (решение 872)", () => {
  it("нет прошлого = нет изменения, не ноль; процент только при базе", () => {
    expect(pageChange(10, null)).toBeNull();
    expect(pageChange(null, 4)).toBeNull();
    expect(pageChange(12, 0)).toEqual({ delta: 12, pct: null });
    expect(pageChange(30, 20)).toEqual({ delta: 10, pct: 50 });
  });

  it("свои причины без чисел и общие тексты", () => {
    const p = demoSitePages(st, "28");
    expect(pagesBlocked(p)).toBeNull();
    expect(pagesBlocked({ ...p, status: "stale" })).toBeNull(); // устаревшие числа показываются с пометкой
    expect(pagesBlocked({ ...p, status: "no_data", reason: "start_unknown", total: null })).toMatch(/Дата начала работы неизвестна/);
    expect(pagesBlocked({ ...p, status: "no_data", reason: "no_visits_yet", total: null })).toMatch(/Это не ноль/);
    expect(pagesBlocked({ ...p, status: "error", reason: "yandex_unavailable", total: null })).toBeTruthy();
    expect(pagesBlocked({ ...p, status: "no_data", reason: "before_counter", total: null })).toMatch(/еще не было ни одного визита/);
    const gap = { ...p, status: "no_data" as const, reason: "incomplete_window", total: null };
    expect(pagesBlocked({ ...gap, days: { from: "2026-12-01", to: "2026-12-20" } })).toMatch(/Сейчас есть дни 01\.12\.2026 - 20\.12\.2026/);
    expect(pagesBlocked(gap)).toMatch(/неполная сумма/);
  });

  it("«7 дней» до конца сбора: семь дней по последний собранный", () => {
    const asked = { from: "2026-12-20", to: "2026-12-26" };
    const p = (days: { from: string; to: string } | null, reason = "incomplete_window") => ({ ...demoSitePages(st, "28"), reason, days });
    expect(collectedWeek(p({ from: "2026-07-01", to: "2026-12-25" }), asked)).toEqual({ from: "2026-12-19", to: "2026-12-25" });
    expect(collectedWeek(p({ from: "2026-12-19", to: "2026-12-25" }), asked)).toEqual({ from: "2026-12-19", to: "2026-12-25" });
    expect(collectedWeek(p({ from: "2026-12-20", to: "2026-12-25" }), asked)).toBeNull(); // собрано меньше семи дней
    expect(collectedWeek(p({ from: "2026-12-22", to: "2026-12-26" }), asked)).toBeNull(); // не хватает ранних дней
    expect(collectedWeek(p({ from: "2026-07-01", to: "2026-12-25" }, "not_collected_yet"), asked)).toBeNull();
    expect(collectedWeek(p(null), asked)).toBeNull();
  });

  it("подписи: раздел статей, страницы вне таблицы, чужие адреса, свежесть", () => {
    const p = demoSitePages(st, "28");
    const notes = pagesNotes({ ...p, status: "stale", rest: { pages: 3, visits: 9, search: 4, leads: null }, no_page: { visits: 2, search: null, leads: null } }, fmt);
    expect(notes.join("\n")).toMatch(/устарели/);
    expect(notes.join("\n")).toMatch(/внутри раздела https:\/\/lida.example\/blog/);
    expect(notes.join("\n")).toMatch(/Еще 3 стр\./);
    expect(notes.join("\n")).toMatch(/зеркала, переводчики/);
    expect(notes.join("\n")).toMatch(/не указала страницу входа: 2/);
    expect(pagesNotes({ ...p, cut: { visits: 40, search: null, leads: null } }, fmt).join("\n")).toMatch(/еще 40 визитов по страницам не разложены/);
    expect(pagesNotes({ ...p, data_from: "2026-12-05" }, fmt)[0]).toBe("Данные с 2026-12-05: раньше визитов на сайте не было.");
    expect(pagesNotes({ ...p, blog_by: "path_names", blog_url: null }, fmt).join("\n")).toMatch(/с обычным именем/);
  });

  it("сравнение периодов: без контрольного сравнения и обновления поиска за оба периода (AGENTS.md)", () => {
    const p = { ...demoSitePages(st, "28"), range: { from: "2026-11-17", to: "2026-12-14" }, previous_range: { from: "2026-10-20", to: "2026-11-16" }, previous_reason: null };
    expect(pagesNotes(p, fmt).join("\n")).toMatch(/без контрольного сравнения/);
    expect(pagesNotes({ ...p, previous_range: null, previous_reason: "no_previous_for_start" }, fmt).join("\n")).not.toMatch(/без контрольного сравнения/);
    const list: SearchUpdate[] = [
      { id: "old", platform: "google", title: "Старое", from: "2026-09-01", to: "2026-09-10", importance: "major" },
      { id: "prev", platform: "yandex", title: "В прошлом", from: "2026-10-25", to: "2026-10-26", importance: "minor" },
      { id: "cur", platform: "google", title: "В нынешнем", from: "2026-12-01", to: "2026-12-20", importance: "major" },
    ];
    expect(pagesUpdates(p, list).shown.map((u) => u.id)).toEqual(["cur", "prev"]);
    expect(pagesUpdates({ ...p, previous_range: null, previous_reason: "no_previous_for_start" }, list).shown.map((u) => u.id)).toEqual(["cur"]);
    expect(pagesUpdates({ ...p, range: null }, list).shown).toEqual([]);
  });

  it("разбор ответа: битые строки и чужие ссылки отбрасываются, неизвестный статус без строк", () => {
    const raw = {
      status: "ok", period: "90", origin: "Яндекс Метрика", range: { from: "2026-09-16", to: "2026-12-14" },
      rows: [
        { key: "a.ru/x", path: "/x", url: "https://a.ru/x", title: "X", group: "blog", visits: 5, search: 4, leads: null, previous: { visits: 1, search: 1, leads: null } },
        { key: "a.ru/y", path: "/y", url: "javascript:alert(1)", title: null, group: "pages", visits: 2, search: 0, leads: null, previous: null },
        { key: "a.ru/z", path: "/z", group: "чужая", visits: 1 },
        { path: "/без ключа", group: "pages" },
      ],
      groups: [{ key: "blog", label: "Статьи блога", pages: 1, visits: 5, search: 4, leads: null }, { key: "x" }],
      total: { visits: 7, search: 4, leads: null, previous: null },
      blog_by: "site", blog_url: "https://a.ru/blog",
    };
    const p = normalizeSitePages(raw, "28");
    expect(p.period).toBe("90");
    expect(p.rows.map((r) => r.path)).toEqual(["/x", "/y"]);
    expect(p.rows[1].url).toBe("");
    expect(p.groups.map((g) => g.key)).toEqual(["blog"]);
    expect(p.total).toEqual({ visits: 7, search: 4, leads: null, previous: null });
    const odd = normalizeSitePages({ ...raw, status: "что-то новое" }, "28");
    expect(odd.status).toBe("no_data");
    expect(odd.rows).toEqual([]);
    expect(() => normalizeSitePages({ status: "ok" }, "28")).toThrow();
  });
});
