import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { ConnectionDays } from "./ConnectionDays";

const me = { support: null, google_available: false, connections: [] } as unknown as Me;
vi.mock("../auth/session", () => ({ useMe: () => me }));

const day = (n: number, state: string) => ({ day: `2026-12-${String(n).padStart(2, "0")}`, state, values: null });

function show(days: Record<string, ReturnType<typeof day>[]>) {
  const getMetricPeriods = vi.fn(async (source: string) => ({ source, days: days[source] ?? [] }));
  render(<ApiProvider api={{ getMetricPeriods } as unknown as Api}><ConnectionDays /></ApiProvider>);
  return getMetricPeriods;
}

describe("Подключения: данные по дням", () => {
  it("считает дни с числами; день без числа не засчитан", async () => {
    const api = show({ goals: [day(1, "ok"), day(2, "not_collected"), day(3, "ok")] });
    expect(await screen.findByText("2 из 3 дней")).toBeTruthy();
    expect(screen.queryByText("Яндекс Вебмастер")).toBeNull();
    // без подключенного Google ряд Google не запрашивается
    expect(api.mock.calls.map((c) => c[0])).toEqual(["goals", "search"]);
  });

  it("без дней ни у одного источника блока нет", async () => {
    const api = show({});
    await vi.waitFor(() => expect(api).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("Данные по дням")).toBeNull();
  });
});
