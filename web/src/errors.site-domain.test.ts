import { describe, expect, it } from "vitest";
import { ApiRequestError } from "./api/types";
import { errorText, projectErrorText } from "./errors";

describe("смена домена сайта", () => {
  it("при сохранении адреса поясняет резерв так же, как при добавлении проекта", () => {
    const error = new ApiRequestError("project_exists", 409);
    expect(errorText(error)).toBe(projectErrorText(error));
    expect(errorText(error)).toContain("зарезервирован для перехода");
    expect(errorText(error)).toContain("свяжитесь с менеджером");
  });

  it("объясняет ограничение и куда обратиться", () => {
    const text = errorText(new ApiRequestError("site_domain_locked", 409));
    expect(text).toContain("Домен этого сайта");
    expect(text).toContain("Напишите нам");
    expect(text).toContain("отдельный проект");
    expect(text).toContain("Оплата автоматически не переносится");
  });
});
