import { describe, expect, it } from "vitest";
import { normalizeSitePages } from "../api/client";
import { demoSitePages, type MockAnalyticsState } from "../api/mockAnalytics";
import type { Site } from "../api/types";
import { pageChange, pagesBlocked, pagesNotes } from "./sitePages";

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
  });

  it("подписи: раздел статей, страницы вне таблицы, чужие адреса, свежесть", () => {
    const p = demoSitePages(st, "28");
    const notes = pagesNotes({ ...p, status: "stale", rest: { pages: 3, visits: 9, search: 4, leads: null }, no_page: { visits: 2, search: null, leads: null } }, fmt);
    expect(notes.join("\n")).toMatch(/устарели/);
    expect(notes.join("\n")).toMatch(/внутри раздела https:\/\/lida.example\/blog/);
    expect(notes.join("\n")).toMatch(/Еще 3 стр\./);
    expect(notes.join("\n")).toMatch(/зеркала, переводчики/);
    expect(notes.join("\n")).toMatch(/не указала страницу входа: 2/);
    expect(pagesNotes({ ...p, blog_by: "path_names", blog_url: null }, fmt).join("\n")).toMatch(/с обычным именем/);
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
