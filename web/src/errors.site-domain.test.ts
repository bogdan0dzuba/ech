import { describe, expect, it } from "vitest";
import { ApiRequestError } from "./api/types";
import { errorText } from "./errors";

describe("смена домена сайта", () => {
  it("объясняет ограничение и куда обратиться", () => {
    const text = errorText(new ApiRequestError("site_domain_locked", 409));
    expect(text).toContain("Домен этого сайта");
    expect(text).toContain("Напишите нам");
    expect(text).toContain("отдельный проект");
    expect(text).toContain("Оплата автоматически не переносится");
  });
});
