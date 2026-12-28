import { describe, expect, it } from "vitest";
import { greeting } from "./Home";

describe("приветствие на «Обзоре» (Issue #579)", () => {
  it("по имени, а часть адреса почты именем не считаем", () => {
    expect(greeting({ display_name: "Иван Петров", email: "i@example.ru" })).toBe("Здравствуйте, Иван");
    expect(greeting({ display_name: "e2e-client2", email: "E2E-Client2@example.ru" })).toBe("Здравствуйте");
    expect(greeting({ display_name: "", email: null })).toBe("Здравствуйте");
  });
});
