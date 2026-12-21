import { beforeEach, describe, expect, it } from "vitest";
import { clearReturn, registerDraft, rememberReturn, safeReturnPath, takeDraft, takeReturn } from "./returnTo";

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
    expect(takeDraft("team-admin-login", NOW + 1000)).toBe("new.person@example.com");
    expect(takeDraft("team-admin-login", NOW + 1000)).toBe("");
    expect(takeDraft("empty", NOW + 1000)).toBe("");
    un();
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
