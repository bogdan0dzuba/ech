import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { normalizeMetricPeriods } from "../api/client";
import { deltaView, withinNoise } from "../change";
import { DayChart, runs, yScale } from "./DayChart";
import { Hint } from "./Hint";
import { DeltaChip, KpiTile } from "./KpiTile";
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
  it("порог позиции по разнице, округленной до 0,1, как у блока выводов PR 871", () => {
    const imp = { prev: 400, cur: 500 };
    const pos = (prev: number, cur: number) => deltaView({ key: "avg_position", kind: "dec", prev, cur, lowerIsBetter: true, impressions: imp });
    expect(pos(5, 5.96)).toMatchObject({ text: "+1", trend: "bad" });
    expect(pos(8.1, 9.1)).toMatchObject({ text: "+1", trend: "bad" }); // 0,9999999999999991 в плавающей точке
    expect(pos(5, 5.94)).toMatchObject({ text: "+0,9", trend: "neutral" });
    expect(pos(5, 6).trend).toBe("bad");
    expect(pos(6, 5).trend).toBe("good");
    expect(pos(5, 5.02)).toMatchObject({ text: "без изменений", trend: "neutral" });
  });
  it("позиция без явных подсказок: меньше лучше и без показов не сравнивается", () => {
    expect(deltaView({ key: "avg_position", kind: "dec", prev: 9, cur: 12, impressions: { prev: 400, cur: 400 } }).trend).toBe("bad");
    expect(deltaView({ key: "avg_position", kind: "dec", prev: 9, cur: 3 })).toMatchObject({ text: "мало показов", trend: "neutral" });
  });
  it("CTR всегда серый, даже при большом изменении", () => {
    const d = deltaView({ key: "ctr", kind: "pct", prev: 1, cur: 9 });
    expect(d).toMatchObject({ text: "+8 п. п.", trend: "neutral" });
    expect(deltaView({ key: "ctr", kind: "pct", prev: 9, cur: 1 }).trend).toBe("neutral");
  });
  it("граница колебаний ровно 2 * sqrt(было + стало) включительно", () => {
    expect(withinNoise(12, 24)).toBe(true); // 12 = 2 * sqrt(36)
    expect(withinNoise(12, 25)).toBe(false); // 13 > 2 * sqrt(37)
    expect(withinNoise(24, 12)).toBe(true);
    expect(withinNoise(25, 12)).toBe(false);
    // шум считается по сумме было и стало, а не по одному числу
    expect(withinNoise(1000, 930)).toBe(true); // 70 <= 2 * sqrt(1930) = 87,9; по одному «стало» было бы 61
    expect(withinNoise(930, 1000)).toBe(true);
  });
  it("без базы и с нулем в прошлом: разница без процента, серым", () => {
    expect(deltaView({ key: "articles", kind: "int", prev: 0, cur: 5 })).toMatchObject({ text: "+5", trend: "neutral" });
    expect(deltaView({ key: "articles", kind: "int", prev: 0, cur: 5 }).title).toContain("процент не считаем");
    expect(deltaView({ key: "clicks", kind: "int", prev: 1000, cur: 1000 })).toMatchObject({ text: "без изменений", trend: "neutral" });
    expect(deltaView({ key: "clicks", kind: "int", prev: 100000, cur: 100040 })).toMatchObject({ text: "без изменений", trend: "neutral" });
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
  it("одиночные точки обоих периодов видны и доступны с клавиатуры", () => {
    const { container } = render(<DayChart days={days} current={[null, null, null, 4]} previous={[3, null, null, null]}
      label="Визиты людей" ariaLabel="Визиты людей по дням" />);
    expect(container.querySelector('circle[data-role="current"]')).toBeTruthy();
    expect(container.querySelector('circle[data-role="previous"]')).toBeTruthy();
    expect(container.querySelector('[data-role="single-point"]')?.textContent).toContain("04.12: Визиты людей — 4");
    fireEvent.focus(container.querySelector("svg")!);
    expect(screen.getByRole("status").textContent).toContain("Визиты людей: 4");
  });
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
  it("подсказка: дата дня прошлого периода; прошлый ряд не длиннее нынешнего", () => {
    const { container } = render(
      <DayChart days={days} current={[5, 6, 7, 8]} previous={[3, 4, 4, 6, 99, 99]} previousDays={["2026-11-27", "2026-11-28", "2026-11-29", "2026-11-30"]} label="Клики" ariaLabel="Клики" />,
    );
    const prevLine = container.querySelector('[data-role="previous"]')!;
    expect(prevLine.getAttribute("points")!.split(" ")).toHaveLength(4);
    act(() => {
      fireEvent.keyDown(container.querySelector("svg")!, { key: "End" });
    });
    expect(screen.getByRole("status").textContent).toContain("Прошлый период (30.11): 6");
  });
  it("движение мышью не озвучивает подсказку, стрелки озвучивают", () => {
    const { container } = render(<DayChart days={days} current={[5, 6, 7, 8]} label="Клики" ariaLabel="Клики" />);
    const svg = container.querySelector("svg")!;
    act(() => {
      fireEvent.pointerMove(svg, { clientX: 10, pointerType: "mouse" });
    });
    expect(container.querySelector(".dchart-tip")).not.toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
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
  it("вариант без поддержки: нажатие показывает причину текстом и не переключает", () => {
    let changed = 0;
    render(<Segmented label="Система" value="all" onChange={() => changed++} options={[{ id: "all", label: "Все" }, { id: "google", label: "Google", unsupported: "Google не подключен" }]} />);
    const g = screen.getByRole("button", { name: "Google" });
    expect(g.getAttribute("aria-disabled")).toBe("true");
    expect(g.getAttribute("title")).toBe("Google не подключен");
    fireEvent.click(g);
    expect(changed).toBe(0);
    expect(screen.getByRole("status").textContent).toBe("Google не подключен");
    fireEvent.click(screen.getByRole("button", { name: "Все" }));
    expect(changed).toBe(1);
    expect(screen.getByRole("status").textContent).toBe("");
  });
  it("падение: стрелка вниз, рост: вверх", () => {
    const { container, rerender } = render(<DeltaChip d={{ text: "\u221212%", title: "", trend: "bad" }} />);
    expect(container.textContent).toContain("\u2193");
    rerender(<DeltaChip d={{ text: "+12%", title: "", trend: "good" }} />);
    expect(container.textContent).toContain("\u2191");
    rerender(<DeltaChip d={{ text: "+12%", title: "", trend: "neutral" }} />);
    expect(container.textContent).not.toMatch(/[\u2191\u2193]/);
  });
});

describe("Hint", () => {
  it("касание открывает подсказку (наведение не мышью не считается)", () => {
    render(<Hint>Как считаем</Hint>);
    const b = screen.getByRole("button", { name: "Как считаем" });
    fireEvent.pointerEnter(b.parentElement!, { pointerType: "touch" });
    fireEvent.click(b);
    expect(screen.getByRole("tooltip").textContent).toBe("Как считаем");
    fireEvent.click(b);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });
  it("мышь: наведение открывает, нажатие после наведения не закрывает", () => {
    render(<Hint>Методика</Hint>);
    const b = screen.getByRole("button", { name: "Как считаем" });
    fireEvent.pointerEnter(b.parentElement!, { pointerType: "mouse" });
    expect(screen.getByRole("tooltip")).toBeTruthy();
    fireEvent.click(b);
    expect(screen.getByRole("tooltip")).toBeTruthy();
    fireEvent.pointerLeave(b.parentElement!, { pointerType: "mouse" });
    expect(screen.queryByRole("tooltip")).toBeNull();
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
  it("две строки без данных сохраняют исходный порядок", () => {
    const two: Row[] = [{ page: "/x", clicks: null }, { page: "/a", clicks: 1 }, { page: "/y", clicks: null }];
    expect(sortRows(two, cols[1], "desc").map((r) => r.page)).toEqual(["/a", "/x", "/y"]);
    expect(sortRows(two, cols[1], "asc").map((r) => r.page)).toEqual(["/a", "/x", "/y"]);
  });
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

describe("нормализатор previous_days", () => {
  it("передает дни прошлого периода, пропуск без чисел", () => {
    const p = normalizeMetricPeriods(
      {
        source: "search", period: "28", status: "ok", metrics: [], current: null, previous: null, changes: null,
        days: [{ day: "2026-12-02", state: "ok", values: { clicks: 3 } }],
        previous_days: [{ day: "2026-11-01", state: "ok", values: { clicks: 2 } }, { day: "2026-11-02", state: "missing", values: null }],
      },
      "28",
    );
    expect(p.previous_days).toEqual([
      { day: "2026-11-01", state: "ok", values: { clicks: 2 } },
      { day: "2026-11-02", state: "missing", values: null },
    ]);
  });
});
