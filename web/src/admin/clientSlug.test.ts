import { describe, expect, it } from "vitest";
import { ApiRequestError } from "../api/types";
import { lockedText, SLUG_RE, slugErrorText, slugProblem } from "./clientSlug";

describe("slug клиента: форма и тексты", () => {
  it("границы длины и знаков как на сервере", () => {
    for (const ok of ["abc", "a".repeat(32), "a-b", "0a0", "lida-ai"]) expect(SLUG_RE.test(ok), ok).toBe(true);
    for (const bad of ["", "ab", "a".repeat(33), "-ab", "ab-", "Abc", "a b", "a_b", "лида", "abc\n", "a.b"]) expect(SLUG_RE.test(bad), bad).toBe(false);
  });
  it("проблема формы и то же имя", () => {
    expect(slugProblem("Лида", "c-1")).toMatch(/От 3 до 32/);
    expect(slugProblem("lida", "lida")).toBe("Это имя уже стоит.");
    expect(slugProblem("lida", "c-12345678")).toBeNull();
  });
  it("причины запрета: слова, а не коды", () => {
    expect(lockedText(null)).toBeNull();
    for (const code of ["slug_has_articles", "slug_has_blog", "slug_has_brief_export", "slug_public_repo", "slug_domain_move_pending", "что-то новое"]) {
      const t = lockedText(code)!;
      expect(t).not.toMatch(/slug_|_/);
    }
  });
  it("отказы сервера", () => {
    for (const code of ["invalid_slug", "slug_reserved", "slug_taken", "slug_was_used", "slug_unchanged", "slug_has_articles", "slug_public_repo", "slug_domain_move_pending", "super_admin_only", "not_found", "reauth_required", "unknown_code"]) {
      const t = slugErrorText(new ApiRequestError(code, 409));
      expect(t.length).toBeGreaterThan(5);
      expect(t).not.toMatch(/slug_[a-z]|invalid_|_only/);
    }
    expect(slugErrorText(new ApiRequestError("slug_taken", 409))).toMatch(/занято/);
  });
});
