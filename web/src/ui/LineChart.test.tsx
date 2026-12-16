import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { LineChart, niceMax, segments } from "./LineChart";

describe("LineChart", () => {
  it("null рвет линию, ноль не подставляется", () => {
    const pts = [{ x: "2026-12-01", y: 5 }, { x: "2026-12-02", y: null }, { x: "2026-12-03", y: 7 }, { x: "2026-12-04", y: 0 }];
    expect(segments(pts)).toEqual([[{ i: 0, y: 5 }], [{ i: 2, y: 7 }, { i: 3, y: 0 }]]);
    const { container } = render(<LineChart ariaLabel="Переходы" series={[{ key: "y", label: "Яндекс", color: "red", points: pts }]} />);
    expect(container.querySelectorAll("polyline")).toHaveLength(1);
    expect(container.querySelectorAll("circle")).toHaveLength(1);
    expect(container.querySelector("table")?.textContent).toContain("нет данных");
  });
  it("верх оси круглый", () => {
    expect(niceMax(0)).toBe(2);
    expect(niceMax(1)).toBe(2);
    expect(niceMax(3)).toBe(4);
    expect(niceMax(5)).toBe(10);
    expect(niceMax(40)).toBe(40);
    // середина оси всегда целая: подписи «0, N/2, N» без повторов и без округления 2,5 до 3
    for (const m of [1, 2, 3, 5, 7, 9, 11, 33, 130, 999]) expect(Number.isInteger(niceMax(m) / 2)).toBe(true);
    expect(niceMax(7)).toBe(10);
    expect(niceMax(130)).toBe(200);
    expect(niceMax(450)).toBe(500);
  });
  it("без чисел: подпись «нет данных»", () => {
    const { container } = render(<LineChart ariaLabel="Пусто" series={[{ key: "g", label: "Google", color: "blue", points: [{ x: "2026-12-01", y: null }] }]} />);
    expect(container.textContent).toContain("Нет данных за этот период");
  });
});
