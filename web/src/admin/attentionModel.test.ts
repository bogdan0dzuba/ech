import { describe, expect, it } from "vitest";
import { publicationStatusView } from "./attentionModel";

describe("метка строки «Ждет решения» (решение 813)", () => {
  it("строка Тильды ждет страницу, а не слияние PR; причина словами", () => {
    const v = publicationStatusView({ status: "awaiting", reason: "tilda_page_not_live_6h" });
    expect(v.label).toBe("Ждет страницы Тильды");
    expect(v.label).not.toMatch(/PR/);
    expect(v.reason).toMatch(/6 часов/);
    expect(v.reason).not.toMatch(/tilda_page/);
  });
  it("failed через 48 часов: причина словами, метка про страницу", () => {
    const v = publicationStatusView({ status: "failed", reason: "tilda_page_not_live_48h" });
    expect(v.tone).toBe("crit");
    expect(v.label).toMatch(/страница Тильды/);
    expect(v.reason).toMatch(/48 часов/);
  });
  it("строка блога на поддомене ждет страницу, а не слияние PR (Issue #620)", () => {
    for (const [reason, text] of [["blog_not_live_48h", /проверьте доставку/], ["blog_mismatch_48h", /не совпали/], ["blog_target_gone", /блог выключен/]] as const) {
      const v = publicationStatusView({ status: "awaiting", reason });
      expect(v.label).toBe("Ждет страницы блога");
      expect(v.reason).toMatch(text);
    }
  });
  it("у репозитория прежняя метка и причина как есть", () => {
    expect(publicationStatusView({ status: "awaiting", reason: "pr_open" })).toMatchObject({ label: "Ждет слияния PR", reason: "pr_open" });
    expect(publicationStatusView({ status: "failed", reason: "x" }).label).toBe("Не вышла");
  });
});
