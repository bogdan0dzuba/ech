import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { TrafficLine, TrafficSources } from "../../api/types";
import { VisitComparison } from "./VisitComparison";

const line = (key: string, visits: number | null): TrafficLine => ({ key, label: key, visits, leads: null, previous: null, change: null });
const traffic = (rows: TrafficLine[]): TrafficSources => ({
  status: "ok", reason: null, days: 28, period: { from: "2026-11-01", to: "2026-11-28" }, previous_period: null,
  previous_reason: null, data_from: null, fetched_at: null, leads: null, leads_text: null,
  rows, ai: [line("chatgpt", 99)], total: line("total", 100), notes: [],
});

describe("Сравнение визитов", () => {
  it("сравнивает части одного окна и не прибавляет системы нейросетей повторно", () => {
    render(<VisitComparison traffic={traffic([line("search_yandex", 20), line("search_google", 10), line("search_other", 0), line("ai", 3)])} />);
    const region = screen.getByRole("region", { name: "Сравнить визиты" });
    expect(within(region).getByText("100")).toBeTruthy();
    expect(within(region).getByText("30")).toBeTruthy();
    expect(within(region).getByText("3")).toBeTruthy();
    expect(within(region).queryByText("99")).toBeNull();
    expect(region.textContent).toContain("01.11.2026 - 28.11.2026");
    expect(region.textContent).toContain("Последний сбор: нет данных");
  });

  it("указывает дату сбора отдельно от периода чисел", () => {
    const data = { ...traffic([line("search_yandex", 1), line("search_google", 1), line("search_other", 0), line("ai", 0)]), fetched_at: "2026-12-01T10:00:00Z" };
    render(<VisitComparison traffic={data} />);
    expect(screen.getByText("Последний сбор: 01.12.2026.")).toBeTruthy();
  });

  it("не подставляет ноль вместо отсутствующего источника", () => {
    render(<VisitComparison traffic={traffic([line("search_yandex", 20), line("search_google", null), line("search_other", 0), line("ai", 0)])} />);
    expect(screen.getByText("нет данных")).toBeTruthy();
    expect(screen.getByText("0")).toBeTruthy();
  });
});
