import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { normalizePageWatch } from "../api/client";
import { demoPageWatch } from "../api/mockPageWatch";
import type { PageCycle } from "../api/types";
import { PageCycleBlock } from "./PageCycle";

const base: PageCycle = { from: "2026-12-07", to: "2026-12-20", before: null, after: null, topics: null, links: null, pace: null };
const text = (c: Partial<PageCycle>) => {
  const { container, unmount } = render(<PageCycleBlock cycle={{ ...base, ...c }} />);
  const out = container.textContent ?? "";
  unmount();
  return out;
};

describe("Итог за две недели", () => {
  it("без чисел края не показывает ноль и советов не выдумывает", () => {
    const t = text({});
    expect(t).toContain("Сравнить пока не с чем");
    expect(t).not.toContain("Что делать дальше");
    expect(t).not.toContain("Групп тем");
  });

  it("называет числа, темы и шаги", () => {
    const t = text({
      before: { day: "2026-12-06", read: 165, indexed: 160, checked: 433, total: 433 }, after: { day: "2026-12-20", read: 171, indexed: 166, checked: 433, total: 433 },
      topics: { at: "2026-12-18T09:00:00Z", raised: 2, lowered: 1 }, links: "links_on", pace: 4,
    });
    for (const part of ["было 165 из 433, стало 171 из 433", "было 160, стало 166", "поднято: 2, опущено: 1", "подтвердила контрольная группа", "не больше 4"]) expect(t).toContain(part);
    expect(text({ pace: 0 })).toContain("доля страниц в индексе Google пока мала");
    for (const links of ["links_start", "links_wait", "links_again"] as const) expect(text({ pace: 0, links })).toContain("До итога проверки ссылок новых статей лучше не выпускать");
  });

  it("говорит, что карта изменилась и что проверены не все страницы", () => {
    const before = { day: "2026-12-06", read: 50, indexed: 20, checked: 80, total: 100 };
    const t = text({ before, after: { ...before, read: 30, checked: 70, total: 70 } });
    expect(t).toContain("было 50 из 100, стало 30 из 70");
    expect(t).toContain("не про все страницы: в начале про 80 из 100.");
    expect(t).toContain("Число страниц в карте сайта изменилось");
    const same = text({ before: { ...before, checked: 100 }, after: { ...before, checked: 100 } });
    expect(same).not.toMatch(/не про все|изменилось/);
  });

  it("битый и старый ответ сервера", () => {
    const raw = demoPageWatch(true, { enabled: true, hold_new: false, decided: [] });
    expect(normalizePageWatch(raw).cycle?.links).toBe("links_start");
    expect(normalizePageWatch({ ...raw, cycle: undefined }).cycle).toBeNull();
    const odd = normalizePageWatch({ ...raw, cycle: { ...raw.cycle, links: "x", before: { read: "1" }, pace: "4" } }).cycle;
    expect([odd?.links, odd?.before, odd?.pace]).toEqual([null, null, null]);
  });
});
