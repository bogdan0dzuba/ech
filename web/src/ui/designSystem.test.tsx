import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { deltaView, withinNoise } from "../change";
import { DayChart, runs, yScale } from "./DayChart";
import { KpiTile } from "./KpiTile";
import { Segmented } from "./Segmented";
import { SortTable, sortRows, type SortColumn } from "./SortTable";
import { sparkPath } from "./Sparkline";

describe("deltaView: цвет по направлению и колебаниям (Issue 865)", () => {
  it("нет данных не ноль, нет прошлого периода серое", () => {
    expect(deltaView({ key: "clicks", kind: "int", prev: 40, cur: null })).toMatchObject({ text: "нет данных", trend: "neutral" });
    expect(deltaView({ key: "clicks", kind: "int", prev: null, cur: 40 })).toMatchObject({ text: "нет сравнения", trend: "neutral" });
  });
  it("малая база: «было N» серым, без процента", () => {
    const d = deltaView({ key: "clicks", kind: "int", prev: 5, cur: 12 });
    expect(d).toMatchObject({ text: "было 5", trend: "neutral" });
    expect(d.title).toContain("мало данных");
  });
  it("заметный рост зеленый, падение красное", () => {
    expect(deltaView({ key: "clicks", kind: "int", prev: 200, cur: 300 })).toMatchObject({ text: "+50%", trend: "good" });
    expect(deltaView({ key: "clicks", kind: "int", prev: 300, cur: 200 }).trend).toBe("bad");
  });
  it("в пределах колебаний серое, хотя процент больше 10", () => {
    // 40 -> 50: +25%, но |10| <= 2 * sqrt(90) = 19: колебание
    expect(withinNoise(40, 50)).toBe(true);
    const d = deltaView({ key: "clicks", kind: "int", prev: 40, cur: 50 });
    expect(d).toMatchObject({ text: "+25%", trend: "neutral" });
    expect(d.title).toContain("колебаний");
  });
  it("меньше 10% серое", () => {
    expect(deltaView({ key: "impressions", kind: "int", prev: 100000, cur: 105000 }).trend).toBe("neutral");
  });
  it("позиция: меньше лучше, сравнение только при 50 показах", () => {
    const imp = { prev: 400, cur: 500 };
    expect(deltaView({ key: "avg_position", kind: "dec", prev: 12.4, cur: 9.1, lowerIsBetter: true, impressions: imp })).toMatchObject({ trend: "good" });
    expect(deltaView({ key: "avg_position", kind: "dec", prev: 9.1, cur: 12.4, lowerIsBetter: true, impressions: imp }).trend).toBe("bad");
    expect(deltaView({ key: "avg_position", kind: "dec", prev: 9.1, cur: 9.6, lowerIsBetter: true, impressions: imp }).trend).toBe("neutral");
    expect(deltaView({ key: "avg_position", kind: "dec", prev: 12, cur: 5, lowerIsBetter: true, impressions: { prev: 10, cur: 500 } })).toMatchObject({ text: "мало показов", trend: "neutral" });
  });
  it("порог позиции по сырой разнице: 0,96 серое, хотя в тексте «+1»", () => {
    const imp = { prev: 400, cur: 500 };
    for (const cur of [5.95, 5.96, 5.99]) {
      const d = deltaView({ key: "avg_position", kind: "dec", prev: 5, cur, lowerIsBetter: true, impressions: imp });
      expect(d.trend).toBe("neutral");
      expect(d.text).toBe("+1");
    }
    expect(deltaView({ key: "avg_position", kind: "dec", prev: 5, cur: 6, lowerIsBetter: true, impressions: imp }).trend).toBe("bad");
    expect(deltaView({ key: "avg_position", kind: "dec", prev: 6, cur: 5, lowerIsBetter: true, impressions: imp }).trend).toBe("good");
  });
});

describe("мини-график и ряды графика", () => {
  it("null рвет линию мини-графика", () => {
    const d = sparkPath([1, 2, null, 3]);
    expect(d.match(/M/g)).toHaveLength(2);
    expect(sparkPath([null, null])).toBe("");
  });
  it("runs: отрезки и полосы пропусков", () => {
    expect(runs([1, null, null, 4, 5, null])).toEqual({
      lines: [[{ i: 0, v: 1 }], [{ i: 3, v: 4 }, { i: 4, v: 5 }]],
      gaps: [
        [1, 2],
        [5, 5],
      ],
    });
  });
  it("yScale: у позиции 1 сверху", () => {
    const s = yScale([3, 9], true, 10, 110);
    expect(s.y(1)).toBe(10);
    expect(s.y(9)).toBe(110);
    const c = yScale([3, 9], false, 10, 110);
    expect(c.y(0)).toBe(110);
  });
});

describe("DayChart", () => {
  const days = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"];
  it("пунктир прошлого периода, штриховка пропуска, таблица для чтения с экрана", () => {
    const { container } = render(<DayChart days={days} current={[5, null, 7, 8]} previous={[3, 4, 4, 6]} label="Клики" ariaLabel="Клики по дням" />);
    expect(container.querySelectorAll('[data-role="previous"]')).toHaveLength(1);
    expect(container.querySelectorAll('[data-role="gap"]')).toHaveLength(1);
    expect(container.querySelector("table")?.textContent).toContain("нет данных");
    expect(container.textContent).toContain("Прошлый период");
  });
  it("подсказка стрелками: дата, число, прошлый период", () => {
    const { container } = render(<DayChart days={days} current={[5, null, 7, 8]} previous={[3, 4, 4, 6]} label="Клики" ariaLabel="Клики по дням" />);
    const svg = container.querySelector("svg")!;
    act(() => {
      fireEvent.keyDown(svg, { key: "ArrowRight" });
      fireEvent.keyDown(svg, { key: "ArrowRight" });
    });
    const tip = screen.getByRole("status");
    expect(tip.textContent).toContain("02.12");
    expect(tip.textContent).toContain("Клики: нет данных");
    expect(tip.textContent).toContain("Прошлый период: 4");
  });
  it("метки публикаций списком со ссылками", () => {
    render(<DayChart days={days} current={[1, 2, 3, 4]} label="Клики" ariaLabel="Клики" markers={[{ day: "2026-12-03", label: "Статья о ценах", href: "/articles/1" }]} />);
    expect(screen.getByRole("link", { name: "Статья о ценах" }).getAttribute("href")).toBe("/articles/1");
  });
  it("без чисел: «Нет данных за этот период»", () => {
    const { container } = render(<DayChart days={days} current={[null, null, null, null]} label="Клики" ariaLabel="Клики" />);
    expect(container.textContent).toContain("Нет данных за этот период");
    expect(container.querySelectorAll('[data-role="gap"]')).toHaveLength(0);
  });
});

describe("KpiTile и Segmented", () => {
  it("плитка-кнопка выбирает показатель", () => {
    let picked = 0;
    render(<KpiTile label="Клики" value="1 240" delta={{ text: "+12%", title: "было", trend: "good" }} selected onSelect={() => picked++} data={{ metric: "clicks" }} />);
    const b = screen.getByRole("button", { name: /Клики/ });
    expect(b.getAttribute("aria-pressed")).toBe("true");
    expect(b.getAttribute("data-metric")).toBe("clicks");
    fireEvent.click(b);
    expect(picked).toBe(1);
  });
  it("вариант без поддержки выключен и с причиной", () => {
    render(<Segmented label="Система" value="all" onChange={() => {}} options={[{ id: "all", label: "Все" }, { id: "google", label: "Google", unsupported: "Google не подключен" }]} />);
    const g = screen.getByRole("button", { name: "Google" });
    expect(g).toHaveProperty("disabled", true);
    expect(g.getAttribute("title")).toBe("Google не подключен");
  });
});

describe("SortTable", () => {
  type Row = { page: string; clicks: number | null };
  const cols: SortColumn<Row>[] = [
    { key: "page", label: "Страница", value: (r) => r.page },
    { key: "clicks", label: "Клики", value: (r) => r.clicks, numeric: true },
  ];
  const rows: Row[] = [
    { page: "/a", clicks: 5 },
    { page: "/b", clicks: null },
    { page: "/c", clicks: 9 },
  ];
  it("нет данных в конце при любом направлении", () => {
    expect(sortRows(rows, cols[1], "desc").map((r) => r.page)).toEqual(["/c", "/a", "/b"]);
    expect(sortRows(rows, cols[1], "asc").map((r) => r.page)).toEqual(["/a", "/c", "/b"]);
  });
  it("нажатие на заголовок сортирует и ставит aria-sort", () => {
    render(<SortTable rows={rows} columns={cols} rowKey={(r) => r.page} caption="Страницы" />);
    fireEvent.click(screen.getByRole("button", { name: /Клики/ }));
    const th = screen.getByRole("columnheader", { name: /Клики/ });
    expect(th.getAttribute("aria-sort")).toBe("descending");
    const first = screen.getAllByRole("rowheader")[0];
    expect(first.textContent).toBe("/c");
    expect(screen.getAllByText("нет данных")).toHaveLength(1);
  });
});
