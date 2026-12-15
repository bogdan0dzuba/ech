import { describe, expect, it } from "vitest";
import type { ArticleStatus } from "../api/types";
import { articleDateCaption } from "./status";

const fmt = (iso: string) => `d(${iso})`;
const D = "2026-12-20T09:00:00Z";

describe("articleDateCaption (A-UI-01)", () => {
  it("«Выйдет» только для утвержденной и запланированной", () => {
    expect(articleDateCaption("approved", D, fmt)).toBe(`Выйдет: d(${D})`);
    expect(articleDateCaption("scheduled", D, fmt)).toBe(`Выйдет: d(${D})`);
  });
  it("опубликованная подписана фактом", () => {
    expect(articleDateCaption("published", D, fmt)).toBe(`Опубликована: d(${D})`);
  });
  it("черновик, ожидание решения, правки и сбой: только «План»", () => {
    for (const s of ["draft", "in_review", "revision_requested", "failed"] as ArticleStatus[]) {
      const t = articleDateCaption(s, D, fmt)!;
      expect(t).toBe(`План: d(${D})`);
      expect(t).not.toContain("Выйдет");
    }
  });
  it("отклоненная статья не показывает дату выхода", () => {
    expect(articleDateCaption("rejected", D, fmt)).toBeNull();
  });
  it("без даты подписи нет", () => {
    expect(articleDateCaption("scheduled", null, fmt)).toBeNull();
  });
});
