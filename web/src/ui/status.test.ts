import { describe, expect, it } from "vitest";
import type { ArticleStatus } from "../api/types";
import { articleBadge, articleDateCaption, publishBlocked, publishBlockLink, publishBlockText } from "./status";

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

describe("статья, которой некуда выйти (Issue #574)", () => {
  const none = { ready: false, kind: "wordpress" as const, reason: "no_access" as const };
  const ok = { ready: true, kind: "wordpress" as const, reason: null };
  it("без площадки вместо даты «Не выйдет», бейдж «Ждет доступа к сайту»", () => {
    for (const s of ["approved", "scheduled"] as ArticleStatus[]) {
      expect(articleDateCaption(s, D, fmt, none)).toBe("Не выйдет, пока нет доступа к сайту");
      expect(articleBadge(s, none).label).toBe("Ждет доступа к сайту");
      expect(publishBlocked(s, none)).toBe(true);
    }
  });
  it("с площадкой или без данных о ней прежнее поведение", () => {
    expect(articleDateCaption("scheduled", D, fmt, ok)).toBe(`Выйдет: d(${D})`);
    expect(articleBadge("scheduled", ok).label).toBe("В расписании");
    for (const t of [undefined, null]) {
      expect(articleDateCaption("scheduled", D, fmt, t)).toBe(`Выйдет: d(${D})`);
      expect(publishBlocked("scheduled", t)).toBe(false);
    }
  });
  it("другим статусам площадка не мешает", () => {
    expect(articleDateCaption("published", D, fmt, none)).toBe(`Опубликована: d(${D})`);
    expect(articleBadge("in_review", none).label).toBe("Ждет вашего решения");
  });
  it("текст: у каждой причины свой и называет действие", () => {
    expect(publishBlockText(none)).toContain("Выдайте доступ WordPress");
    expect(publishBlockText({ ready: false, kind: "blog", reason: "no_access" })).toContain("блог на поддомене");
    expect(publishBlockText({ ready: false, kind: "wordpress", reason: "needs_attention" })).toContain("проверка доступа WordPress не прошла");
    expect(publishBlockText({ ready: false, kind: "blog", reason: "engine_changed" })).toContain("движок сайта изменился");
    const unknown = { ready: false, kind: "blog" as const, reason: "engine_unknown" as const };
    expect(publishBlockText(unknown)).toContain("Укажите на шаге «Сайт»");
    expect(publishBlockText(unknown)).toContain("Доступ отключать не нужно");
    expect(publishBlockText(unknown)).not.toContain("подключите блог");
    expect(publishBlockLink(unknown)).toBe("/connect?step=site");
    expect(publishBlockLink(none)).toBe("/connect?step=access");
  });
});
