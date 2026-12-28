import { describe, expect, it } from "vitest";
import { ALL_FIELDS, briefFilled, joinChannels, overLimitText, parseChannels, piiFindings, textLength } from "./brief-fields";
import { BRIEF_FIELDS } from "./api/types";

describe("поля брифа", () => {
  it("описаны все поля контракта и только они", () => {
    expect(ALL_FIELDS.map((f) => f.id).sort()).toEqual([...BRIEF_FIELDS].sort());
  });
  it("контакты остаются на сервере, остальное идет в облачный бриф", () => {
    for (const f of ALL_FIELDS) expect(f.where).toBe(f.id.startsWith("contact_") ? "server" : "cloud");
  });
  it("есть раздел опыта и источников, все поля идут в облако", () => {
    const ids = ALL_FIELDS.filter((f) => f.where === "cloud").map((f) => f.id);
    for (const id of ["experience", "sources", "topic", "price_note"]) expect(ids).toContain(id);
  });
  it("заполненность по обязательным полям", () => {
    expect(briefFilled({})).toBe(false);
    expect(briefFilled({ company: "A", services: "B", regions: "C" })).toBe(true);
    expect(briefFilled({ company: "A", services: " ", regions: "C" })).toBe(false);
  });
});

describe("подсказка о личных данных", () => {
  it.each([
    ["пишите на ivan@firma.ru", "почты"],
    ["звоните +7 (912) 345-67-89", "телефона"],
    ["8 912 345 67 89", "телефона"],
    ["79123456789", "телефона"],
    ["7701234567 это ИНН", "ИНН"],
    ["ИНН 7701234567", "ИНН"],
    ["основатель Иван Петрович", "имя и отчество"],
  ])("находит: %s", (t, what) => {
    expect(piiFindings(t).join(" ")).toContain(what);
  });
  it.each(["Монтаж вентиляции для складов", "Гарантия 5 лет, сроки 10-14 дней", "Работаем с 2010 года, 120 объектов"])("не ругается на обычный текст: %s", (t) => {
    expect(piiFindings(t)).toEqual([]);
  });
  it("длина номера считается с начала: 12 цифр не телефон, 11 цифр не ИНН", () => {
    expect(piiFindings("770123456789").join(" ")).not.toContain("телефона");
    expect(piiFindings("ИНН 77012345679").join(" ")).not.toContain("ИНН");
  });
  it("имя и отчество в самом начале текста", () => {
    expect(piiFindings("Иван Петрович ведет проект").join(" ")).toContain("имя и отчество");
  });
});

describe("каналы публикации", () => {
  it("коды в каноническом порядке, незнакомое и «site» отбрасываются", () => {
    expect(parseChannels("vk, tg")).toEqual(["tg", "vk"]);
    expect(parseChannels("site, DZEN; whatsapp")).toEqual(["dzen"]);
    expect(parseChannels(undefined)).toEqual([]);
    expect(joinChannels(["vk", "tg", "dzen"])).toBe("tg, vk, dzen");
    expect(joinChannels([])).toBe("");
  });
  it("поле каналов уходит в облако и не обязательно для запуска", () => {
    const f = ALL_FIELDS.find((x) => x.id === "channels");
    expect(f?.where).toBe("cloud");
    expect(f?.required).toBeFalsy();
    expect(briefFilled({ company: "A", services: "B", regions: "C" })).toBe(true);
  });
});

describe("предел длины поля", () => {
  const company = ALL_FIELDS.find((f) => f.id === "company")!;
  it("ровно предел проходит, на знак больше нет", () => {
    expect(overLimitText(company, "я".repeat(company.limit))).toBeNull();
    expect(overLimitText(company, "я".repeat(company.limit + 1))).toContain("Сократите на 1");
  });
  it("пробелы по краям не считаются", () => {
    expect(overLimitText(company, `  ${"я".repeat(company.limit)}  \n`)).toBeNull();
  });
  it("считает как сервер: эмодзи один знак, \\r\\n один знак, невидимое не в счет", () => {
    expect(textLength("😀😀")).toBe(2);
    expect(textLength("❤\uFE0F❤\uFE0F")).toBe(2);
    expect(textLength("а\r\nб")).toBe(3);
    expect(textLength("а\u200Bб")).toBe(2);
    // редкие невидимые: управляющий, знак-тег, пустышки Брайля и хангыля, невидимый между \r и \n (Issue #800)
    expect(textLength("а\u0007\u{E0041}\u2800\u3164б")).toBe(2);
    expect(textLength("а\r\u200B\nб")).toBe(4);
    expect(textLength("а\tб\nв")).toBe(5);
  });
});
