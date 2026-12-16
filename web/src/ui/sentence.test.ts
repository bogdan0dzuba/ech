import { describe, expect, it } from "vitest";
import { sentence } from "./kit";

describe("sentence: причина с сервера внутри нашей фразы (Issue #569)", () => {
  it("русское слово с заглавной и точка в конце", () => {
    expect(sentence("главная ответила кодом 503")).toBe("Главная ответила кодом 503.");
  });
  it("латиница остается как есть", () => {
    expect(sentence("robots.txt ответил кодом 503")).toBe("robots.txt ответил кодом 503.");
  });
  it("готовое предложение не меняется, пустое остается пустым", () => {
    expect(sentence("Сайт не отвечает.")).toBe("Сайт не отвечает.");
    expect(sentence("Сайт не отвечает!")).toBe("Сайт не отвечает!");
    expect(sentence("  ")).toBe("");
  });
});
