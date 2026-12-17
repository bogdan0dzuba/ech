import { describe, expect, it } from "vitest";
import { publicationStatusView } from "./attention";

describe("метка строки «Ждет решения» (решение 813)", () => {
  it("строка Тильды ждет страницу, а не слияние PR; причина словами", () => {
    const v = publicationStatusView({ status: "awaiting", reason: "tilda_page_not_live_6h" });
    expect(v.label).toBe("Ждет страницы Тильды");
    expect(v.label).not.toMatch(/PR/);
    expect(v.reason).toMatch(/6 часов/);
    expect(v.reason).not.toMatch(/tilda_page/);
  });
  it("у репозитория прежняя метка и причина как есть", () => {
    expect(publicationStatusView({ status: "awaiting", reason: "pr_open" })).toMatchObject({ label: "Ждет слияния PR", reason: "pr_open" });
    expect(publicationStatusView({ status: "failed", reason: "x" }).label).toBe("Не вышла");
  });
});
