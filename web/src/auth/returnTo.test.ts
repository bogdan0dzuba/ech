import { beforeEach, describe, expect, it } from "vitest";
import { clearReturn, hasDraft, registerDraft, rememberReturn, safeReturnPath, takeDraft, takeReturn } from "./returnTo";

const NOW = 1_800_000_000_000;

beforeEach(() => {
  sessionStorage.clear();
  clearReturn();
});

describe("возврат после повторного входа (решение 112)", () => {
  it("адрес только из экранов кабинета, без чужих хостов, строки запроса и лишних знаков", () => {
    for (const ok of ["/overview", "/analytics", "/ai", "/admin", "/admin/team", "/admin/team/", "/admin/ai-keys", "/brief", "/settings", "/articles/42", "/guides/wordpress", "/connect"]) expect(safeReturnPath(ok)).toBe(ok);
    for (const bad of ["//evil.example/admin", "https://evil.example", "/admin/../etc", "/admin/team?x=1", "/admin/team#h", "/login", "/auth/yandex", "/", "/api/me", "/briefcase", "/brief/../login", "javascript:alert(1)", "/admin\\team", "/admin/" + "a".repeat(250), ""])
      expect(safeReturnPath(bad)).toBeNull();
  });

  it("запоминает страницу и введенное, отдает один раз; введенное отдается один раз", () => {
    const un = registerDraft("team-admin-login", () => "new.person@example.com");
    registerDraft("empty", () => "");
    rememberReturn("/admin/team", sessionStorage, NOW);
    expect(takeReturn(sessionStorage, NOW + 1000)).toBe("/admin/team");
    expect(takeReturn(sessionStorage, NOW + 1000)).toBeNull();
    // спросить можно сколько угодно раз: введенное забывается, только когда его забрало поле
    expect([hasDraft("team-admin-login", NOW + 1000), hasDraft("team-admin-login", NOW + 31 * 60_000), hasDraft("empty", NOW + 1000), hasDraft("other", NOW + 1000)]).toEqual([true, false, false, false]);
    expect(takeDraft("team-admin-login", NOW + 1000)).toBe("new.person@example.com");
    expect(takeDraft("team-admin-login", NOW + 1000)).toBe("");
    expect(hasDraft("team-admin-login", NOW + 1000)).toBe(false);
    expect(takeDraft("empty", NOW + 1000)).toBe("");
    un();
  });

  it("мастер подключения: возвращает шаг и режим того же проекта, остальную строку запроса не хранит (№1206)", () => {
    const place = (search: string, project: string | null = "p1") => ({ search, project });
    const go = (search: string, project: string | null = "p1", now: string | null = "p1") => {
      rememberReturn("/connect", sessionStorage, NOW, place(search, project));
      expect(sessionStorage.getItem("echo.returnTo")).not.toMatch(/secret|evil/);
      return takeReturn(sessionStorage, NOW + 1000, now);
    };
    expect(go("?step=metrika&guided=1")).toBe("/connect?step=metrika&guided=1");
    expect(go("?step=company&code=secret&next=https://evil.example")).toBe("/connect?step=company");
    expect(go("?step=evil&guided=1")).toBe("/connect");
    expect(go("?step=metrika&guided=1", "p1", "p2")).toBe("/connect"); // вошли в другой проект
    expect(go("?step=metrika", null, "p2")).toBe("/connect?step=metrika"); // ссылку открыли без входа
    rememberReturn("/brief", sessionStorage, NOW, place("?step=metrika"));
    expect(takeReturn(sessionStorage, NOW, "p1")).toBe("/brief");
    sessionStorage.setItem("echo.returnTo", JSON.stringify({ path: "/connect", at: NOW, drafts: {}, step: "metrika&x=evil" }));
    expect(takeReturn(sessionStorage, NOW, "p1")).toBe("/connect");
  });

  it("неделя отчета: возвращает сайт из ссылки, даже если в кабинете был открыт другой (#2245)", () => {
    const week = "/analytics/weeks/2026-12-21";
    const go = (path: string, search: string) => {
      rememberReturn(path, sessionStorage, NOW, { search, project: "p1" });
      expect(sessionStorage.getItem("echo.returnTo")).not.toMatch(/secret|evil/);
      return takeReturn(sessionStorage, NOW + 1000, "p1");
    };
    expect(go(week, "?project=p2")).toBe(`${week}?project=p2`);
    expect(go(week, "?project=p2&code=secret")).toBe(`${week}?project=p2`);
    expect(go(week, "?project=p2%26next%3Dhttps://evil.example")).toBe(week);
    expect(go(week, "")).toBe(week);
    expect(go("/analytics", "?project=p2")).toBe("/analytics"); // остальные экраны сайт из адреса не читают
    rememberReturn("/analytics", sessionStorage, NOW, { search: "?project=p2", project: "p1" });
    expect(sessionStorage.getItem("echo.returnTo")).not.toContain("p2"); // и в хранилище его не кладут
    sessionStorage.setItem("echo.returnTo", JSON.stringify({ path: week, at: NOW, drafts: {}, site: "p2&x=evil" }));
    expect(takeReturn(sessionStorage, NOW, "p1")).toBe(week);
  });

  it("через 30 минут и из будущего не возвращает", () => {
    rememberReturn("/admin/team", sessionStorage, NOW);
    expect(takeReturn(sessionStorage, NOW + 31 * 60_000)).toBeNull();
    rememberReturn("/admin/team", sessionStorage, NOW);
    expect(takeReturn(sessionStorage, NOW - 5000)).toBeNull();
  });

  it("чужой адрес в хранилище не принимается, испорченное значение не ломает", () => {
    sessionStorage.setItem("echo.returnTo", JSON.stringify({ path: "https://evil.example", at: NOW, drafts: {} }));
    expect(takeReturn(sessionStorage, NOW)).toBeNull();
    sessionStorage.setItem("echo.returnTo", "{не json");
    expect(takeReturn(sessionStorage, NOW)).toBeNull();
    sessionStorage.setItem("echo.returnTo", JSON.stringify({ path: "/admin/team", at: NOW, drafts: { a: 5 } }));
    expect(takeReturn(sessionStorage, NOW)).toBe("/admin/team");
    expect(takeDraft("a", NOW)).toBe("");
  });

  it("длинное введенное обрезается, снятый с экрана источник не читается", () => {
    const un = registerDraft("k", () => "x".repeat(1000));
    rememberReturn("/admin/team", sessionStorage, NOW);
    un();
    expect(takeReturn(sessionStorage, NOW)).toBe("/admin/team");
    expect(takeDraft("k", NOW)).toHaveLength(320);
    const gone = registerDraft("gone", () => "секрет");
    gone();
    rememberReturn("/admin/team", sessionStorage, NOW);
    takeReturn(sessionStorage, NOW);
    expect(takeDraft("gone", NOW)).toBe("");
  });

  it("clearReturn забывает все", () => {
    registerDraft("k2", () => "v")();
    rememberReturn("/admin/team", sessionStorage, NOW);
    clearReturn();
    expect(takeReturn(sessionStorage, NOW)).toBeNull();
  });
});
