import { describe, expect, it } from "vitest";
import { getGuide, guideIds, parseGuide } from "./guides-data";
import { accessGuideFor, GUIDE } from "./guides";

describe("инструкции", () => {
  it("разбирает front matter, кавычки и только https-источники", () => {
    const g = parseGuide('---\nid: other\ntitle: "Заголовок"\nchecked: 2026-12-08\nverified_live: false\nsources:\n  - https://a.ru/x\n  - http://b.ru\n---\n# Заголовок\n\nТекст', "file-id");
    expect(g.id).toBe("file-id");
    expect(g.title).toBe("Заголовок");
    expect(g.checked).toBe("2026-12-08");
    expect(g.verifiedLive).toBe(false);
    expect(g.sources).toEqual(["https://a.ru/x"]);
  });
  it("все id, на которые ссылаются экраны, существуют как файлы", () => {
    const ids = guideIds();
    for (const id of Object.values(GUIDE)) expect(ids, id).toContain(id);
  });
  it("чужого id нет, прототипные ключи не находятся", () => {
    expect(getGuide("net-takoj")).toBeNull();
    expect(getGuide("constructor")).toBeNull();
    expect(getGuide(undefined)).toBeNull();
  });
  it("у всех инструкций есть дата проверки", () => {
    for (const id of guideIds()) {
      const g = getGuide(id)!;
      expect(g.checked, id).toBeTruthy();
    }
  });
  it("для движка «другое» выдается инструкция блога на поддомене, для «не знаю» ее нет", () => {
    expect(accessGuideFor("other")).toBe("blog-subdomain");
    expect(getGuide("blog-subdomain")?.checked).toBeTruthy();
    expect(accessGuideFor("unknown")).toBeNull();
  });
});
