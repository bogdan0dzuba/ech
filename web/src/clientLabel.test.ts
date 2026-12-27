import { describe, expect, it } from "vitest";
import { clientLabel, isSiteName, readableSite } from "./domain";

describe("клиент показывается один раз и чисто", () => {
  it("адрес без протокола, www и косой черты", () => {
    expect(readableSite("https://www.kuhnimsc.ru/")).toBe("kuhnimsc.ru");
    expect(readableSite("https://www.ru/")).toBe("www.ru");
  });

  it("название, равное сайту, не повторяется", () => {
    expect(clientLabel("kuhnimsc.ru", "https://kuhnimsc.ru/")).toBe("kuhnimsc.ru");
    expect(clientLabel("Trendum.ru", "https://www.trendum.ru")).toBe("Trendum.ru");
  });

  it("название адресом в другом регистре это тот же сайт", () => {
    expect(isSiteName("SITE.RU", "https://www.site.ru/")).toBe(true);
    expect(isSiteName("Ромашка", "https://site.ru")).toBe(false);
    expect(isSiteName("Ромашка", null)).toBe(false);
  });

  it("разные название и сайт идут вместе", () => {
    expect(clientLabel("Кухни на заказ", "https://kuhnimsc.ru/")).toBe("Кухни на заказ · kuhnimsc.ru");
    expect(clientLabel("Ромашка", null)).toBe("Ромашка");
    expect(clientLabel("Ромашка", null, "без сайта")).toBe("Ромашка · без сайта");
  });
});
