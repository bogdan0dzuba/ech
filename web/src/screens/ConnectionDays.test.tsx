import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { ConnectionDays } from "./ConnectionDays";

const me = { support: null, google_available: false, connections: [], site: null } as unknown as Me;
vi.mock("../auth/session", () => ({ useMe: () => me }));

const day = (n: number, state: string) => ({ day: `2026-12-${String(n).padStart(2, "0")}`, state, values: null });

afterEach(() => { me.site = null; });

function show(days: Record<string, ReturnType<typeof day>[]>, folded = false, status = "no_data") {
  const getMetricPeriods = vi.fn(async (source: string) => ({ source, status, days: days[source] ?? [] }));
  render(<ApiProvider api={{ getMetricPeriods } as unknown as Api}><ConnectionDays folded={folded} /></ApiProvider>);
  return getMetricPeriods;
}

describe("Подключения: данные по дням", () => {
  it("считает дни с числами; день без числа не засчитан", async () => {
    const api = show({ goals: [day(1, "ok"), day(2, "not_collected"), day(3, "ok")] });
    expect(await screen.findByText(/2 из 3 дней/)).toBeTruthy();
    expect(screen.queryByText("Яндекс Вебмастер")).toBeNull();
    // без подключенного Google ряд Google не запрашивается
    expect(api.mock.calls.map((c) => c[0])).toEqual(["goals", "search"]);
  });

  it("сервис подключен, а дней еще нет: блок на месте и говорит, когда ждать чисел (отчет TERO)", async () => {
    me.site = { metrika_counter_id: "77", webmaster_host_id: null } as unknown as Me["site"];
    show({}, true);
    const summary = await screen.findByText("Яндекс Метрика: дневных чисел пока нет");
    expect(summary.textContent).not.toMatch(/0 из/); // нет данных это не ноль
    expect(screen.getByText(/не раньше чем через трое суток/)).toBeTruthy();
    expect(screen.queryByText("Яндекс Вебмастер")).toBeNull();
  });

  it("доступ отключен, а счетчик у сайта остался: блока нет, чисел не обещаем", async () => {
    me.site = { metrika_counter_id: "77", webmaster_host_id: null } as unknown as Me["site"];
    const api = show({}, false, "not_connected");
    await vi.waitFor(() => expect(api).toHaveBeenCalledTimes(2));
    await act(() => new Promise((done) => setTimeout(done))); // ответ дошел до экрана
    expect(screen.queryByText("Данные по дням")).toBeNull();
  });

  it("сервис отказал: срок не обещаем", async () => {
    me.site = { metrika_counter_id: "77", webmaster_host_id: null } as unknown as Me["site"];
    show({}, true, "action_required");
    expect(await screen.findByText("Яндекс Метрика: нет данных")).toBeTruthy();
    expect(screen.queryByText(/трое суток/)).toBeNull();
  });

  it("без дней ни у одного источника блока нет", async () => {
    const api = show({});
    await vi.waitFor(() => expect(api).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("Данные по дням")).toBeNull();
  });
});
