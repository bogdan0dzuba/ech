import { describe, expect, it } from "vitest";
import type { MetricPeriods } from "../../api/types";
import { SITE_TILES, sinceTotal, siteTile } from "./overviewModel";

const def = (id: string) => SITE_TILES.find((t) => t.id === id)!;
const day = (n: number, values: Record<string, number | null> | null, state = values ? "ok" : "empty") => ({ day: `2026-12-${String(n).padStart(2, "0")}`, state, values });
const p = (over: Record<string, unknown> = {}) => ({
  source: "goals", period: "28", status: "no_data", reason: "history_short", data_from: "2026-12-18", previous: null, changes: null,
  current: { from: "2026-12-16", to: "2026-12-20", days: 5, values: { visits_no_robots: null }, days_missing: 0, days_empty: 2 },
  days: [day(16, null), day(17, null), day(18, { visits_no_robots: 3 }), day(19, { visits_no_robots: 0 }), day(20, { visits_no_robots: 4 })], ...over,
}) as unknown as MetricPeriods;

describe("числа начались внутри периода (№1206, замечание 44)", () => {
  const visits = def("goals:visits_no_robots");
  it("на плитке сумма с датой начала, без сравнения", () => {
    expect(siteTile(visits, p())).toMatchObject({ value: "7", foot: "Яндекс Метрика, все источники, с 18.12.2026", delta: null, warn: null, chartable: true });
  });
  it.each([
    ["часть дней не собрана (другая причина)", { reason: "incomplete_period" }],
    ["дата начала неизвестна", { data_from: undefined }],
    ["внутри есть день без числа", { days: [day(18, { visits_no_robots: 3 }), day(19, null, "missing"), day(20, { visits_no_robots: 4 })] }],
    ["у показателя чисел нет", { days: [day(18, { visits_no_robots: null }), day(19, { visits_no_robots: 4 })] }],
    ["дней нет", { days: [] }],
  ])("суммы нет: %s", (_name, over) => {
    expect(sinceTotal(visits, p(over))).toBeNull();
    expect(siteTile(visits, p(over)).value).toBe("нет данных");
  });
  it("позиция днями не складывается", () => {
    expect(sinceTotal(def("search:avg_position"), p({ source: "search", days: [day(18, { avg_position: 5 })] }))).toBeNull();
  });
});
