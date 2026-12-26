import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeFreshNumbers } from "../api/client";
import type { Api, FreshNumbers, FreshSource } from "../api/types";
import { dayValue, freshFoot, freshHint, freshReason, momentText, weekValue } from "../fresh";
import { FreshNow } from "./FreshNow";

afterEach(cleanup);

const T = "2026-12-18";
const day = (d: string, values: Record<string, number | null> | null, state: "ok" | "empty" | "missing" = values ? "ok" : "empty") => ({ day: d, state, values });

function goals(over: Partial<FreshSource> = {}): FreshSource {
  const days = ["12", "13", "14", "15", "16", "17"].map((d) => day(`2026-12-${d}`, null)).concat([day(T, { visits: 5, visits_no_robots: 5, leads: null })]);
  return {
    source: "goals", title: "Цели и визиты", origin: "Яндекс Метрика", status: "ok", reason: null, preliminary: true,
    fetched_at: "2026-12-18T13:05:00Z", lag_days: 3, settled_through: "2026-12-15", latest_settled_day: null,
    metrics: [{ key: "visits_no_robots", label: "", unit: "" }, { key: "visits", label: "", unit: "" }, { key: "leads", label: "", unit: "" }],
    today: days[6], yesterday: days[5], week: { values: { visits: 5, visits_no_robots: 5, leads: null }, days: 7, days_with_data: 1, from_day: T }, days, last_error: null,
    ...over,
  };
}
const webmaster: FreshSource = {
  ...goals(), source: "search", title: "", origin: "Яндекс Вебмастер", status: "not_supported", reason: "webmaster_delay", fetched_at: null,
  latest_settled_day: "2026-12-14", metrics: [], today: null, yesterday: null, week: null, days: [],
};
const body = (sources: FreshSource[], refreshing = false): FreshNumbers => ({ today: T, generated_at: "2026-12-18T13:06:00Z", refreshing, sources });

function show(api: Partial<Api>, props: Parameters<typeof FreshNow>[0] = {}) {
  render(
    <MemoryRouter>
      <ApiProvider api={api as unknown as Api}>
        <FreshNow {...props} />
      </ApiProvider>
    </MemoryRouter>,
  );
}

describe("Сейчас на сайте (решение 937)", () => {
  it("счетчик поставлен сегодня: 5 визитов сегодня, вчера «не зафиксировано», 7 дней с пометкой о днях с данными", async () => {
    show({ getFreshNumbers: vi.fn().mockResolvedValue(body([goals(), webmaster])) });
    const row = await screen.findByText("Визиты без роботов");
    const cells = [...row.closest("tr")!.querySelectorAll("td")].map((c) => c.textContent);
    expect(cells).toEqual(["Визиты без роботов", "5", "не зафиксировано", "5данные за 1 из 7 дн."]);
    const foot = screen.getByText(/Предварительные данные, обновлено 18\.12 в 16:05 \(МСК\)/);
    expect(foot.textContent).not.toMatch(/входят дни/); // подробность под знаком вопроса
    fireEvent.click(within(foot).getByRole("button", { name: "О свежих числах" }));
    expect(within(foot).getByRole("tooltip").textContent).toMatch(/входят дни по 15\.12: свежее Метрика еще дорабатывает/);
    expect(screen.getByText(/Вебмастер отдает поиск с задержкой/).textContent).toMatch(/14\.12/);
    // заявки без выбранных целей: «нет данных», не ноль
    expect([...screen.getByText("Заявки").closest("tr")!.querySelectorAll("td")].map((c) => c.textContent).slice(1, 2)).toEqual(["нет данных"]);
  });

  it("пояснять нечего: у подписи нет пустого знака вопроса", async () => {
    show({ getFreshNumbers: vi.fn().mockResolvedValue(body([goals({ settled_through: null })])) });
    await screen.findByText(/Предварительные данные, обновлено/);
    expect(screen.queryByRole("button", { name: "О свежих числах" })).toBeNull();
  });

  it("визиты со всеми и без роботов: вторая строка только когда числа разные", async () => {
    show({ getFreshNumbers: vi.fn().mockResolvedValue(body([goals()])) });
    await screen.findByText("Визиты без роботов");
    expect(screen.queryByText("Визиты, все")).toBeNull();
    cleanup();
    show({ getFreshNumbers: vi.fn().mockResolvedValue(body([goals({ today: day(T, { visits: 9, visits_no_robots: 5, leads: null }) })])) });
    const all = await screen.findByText("Визиты, все");
    expect(all.closest("tr")!.querySelectorAll("td")[1].textContent).toBe("9");
  });

  it("строки Google не показываются, когда Google на экране скрыт (поддержка, решение 110)", async () => {
    const hidden = goals({ source: "google_search", origin: "Google Search Console", status: "no_data", reason: "support_hidden", today: null, yesterday: null, week: null, days: [], fetched_at: null });
    show({ getFreshNumbers: vi.fn().mockResolvedValue(body([goals(), hidden])) }, { google: { gsc: false, ga4: false } });
    await screen.findByText("Визиты без роботов");
    expect(screen.queryByText(/Google Search Console/)).toBeNull();
    expect(screen.queryByText(/режиме поддержки/)).toBeNull();
  });

  it("пустой ответ за 7 дней объяснен, чисел и нулей нет", async () => {
    const empty = goals({ status: "no_data", reason: "fresh_no_visits", today: day(T, null), week: { values: { visits: null }, days: 7, days_with_data: 0, from_day: null } });
    show({ getFreshNumbers: vi.fn().mockResolvedValue(body([empty])) });
    expect((await screen.findByText(/не прислала ни одного визита/)).textContent).toMatch(/Это не ноль/);
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("пока сервер обновляет: «загружаем» и повторный запрос без мигания", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const loading = goals({ status: "pending", reason: "fresh_loading", fetched_at: null, today: null, yesterday: null, week: null, days: [] });
    const get = vi.fn().mockResolvedValueOnce(body([loading], true)).mockResolvedValue(body([goals()]));
    show({ getFreshNumbers: get });
    expect(await screen.findByText(/Загружаем свежие числа из сервиса «Метрика»/)).toBeTruthy();
    expect(screen.getByRole("status").textContent).toMatch(/обновится сам/);
    await vi.advanceTimersByTimeAsync(15_000);
    await waitFor(() => expect(screen.getByText("Визиты без роботов")).toBeTruthy());
    expect(get).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });

  it("фильтр систем: при «Яндекс» нет Метрики и Google, при «Google» нет Яндекса", async () => {
    const gsc: FreshSource = { ...goals(), source: "google_search", origin: "Google Search Console", metrics: [{ key: "clicks", label: "", unit: "" }, { key: "impressions", label: "", unit: "" }] };
    show({ getFreshNumbers: vi.fn().mockResolvedValue(body([goals(), webmaster, gsc])) }, { system: "yandex" });
    await screen.findByText(/Вебмастер отдает/);
    expect(screen.queryByText(/^Визиты/)).toBeNull();
    expect(screen.queryByText("Google Search Console")).toBeNull();
    cleanup();
    show({ getFreshNumbers: vi.fn().mockResolvedValue(body([goals(), webmaster, gsc])) }, { system: "google" });
    await screen.findByText("Google Search Console");
    expect(screen.queryByText(/Вебмастер отдает/)).toBeNull();
    expect(screen.queryByText(/^Визиты/)).toBeNull();
  });

  it("Google без подключения не загромождает блок; сбой запроса показан с повтором", async () => {
    const g: FreshSource = { ...goals(), source: "google_traffic", origin: "Google Analytics 4", status: "no_data", reason: "ga4_not_selected" };
    show({ getFreshNumbers: vi.fn().mockResolvedValue(body([goals(), g])) });
    await screen.findByText("Визиты без роботов");
    expect(screen.queryByText("Google Analytics 4")).toBeNull();
    cleanup();
    show({ getFreshNumbers: vi.fn().mockResolvedValue(body([goals(), g])) }, { system: "google" });
    expect(await screen.findByText(/По выбранной системе свежих чисел нет/)).toBeTruthy();  // не пустая карточка с одним заголовком
    cleanup();
    show({ getFreshNumbers: vi.fn().mockRejectedValue(new Error("x")) });
    expect(await screen.findByText("Не удалось загрузить свежие числа")).toBeTruthy();
  });
});

describe("тексты оперативных чисел", () => {
  it("число дня: ноль сервиса это ноль, пустой день и битое число не ноль", () => {
    expect(dayValue(day(T, { visits: 0 }), "visits")).toEqual({ text: "0", known: true });
    expect(dayValue(day(T, null), "visits").text).toBe("не зафиксировано");
    expect(dayValue(null, "visits").text).toBe("нет данных");
    expect(weekValue(goals({ week: { values: { users: null }, days: 7, days_with_data: 7, from_day: T } }), "users").note).toMatch(/не складываются/);
  });

  it("время по Москве, сбой последнего обновления назван, Google с поясом", () => {
    expect(momentText("2026-12-18T21:30:00Z")).toBe("19.12 в 00:30 (МСК)");
    expect(freshReason(goals({ last_error: "rate_limited" }))).toMatch(/попросил подождать.*прежние числа/);
    expect(freshReason(goals({ status: "error", reason: "forbidden", fetched_at: null }))).toMatch(/нет доступа/);
    expect(freshHint({ ...goals(), source: "google_search", lag_days: 3 })).toMatch(/часовому поясу/);
    expect(freshHint(goals({ settled_through: null }))).toBeNull();
    expect(freshFoot({ ...goals(), fetched_at: null })).toBe("Предварительные данные.");
  });

  it("нормализация: неизвестный статус = no_data без чисел, битые числа = null", () => {
    const n = normalizeFreshNumbers({
      today: T, refreshing: true,
      sources: [
        { source: "goals", status: "weird", today: { day: T, state: "ok", values: { visits: 5 } }, week: { values: { visits: 5 } } },
        { source: "google_search", status: "ok", lag_days: 3, settled_through: "2026-12-15", fetched_at: "2026-12-18T10:00:00Z", today: { day: T, state: "ok", values: { clicks: "7" } }, week: { values: { clicks: "x" }, days: 7, days_with_data: 1 } },
        { status: "ok" },
      ],
    });
    expect(n.refreshing).toBe(true);
    expect(n.sources.map((s) => s.source)).toEqual(["goals", "google_search"]);
    expect(n.sources[0].status).toBe("no_data");
    expect(n.sources[0].today).toBeNull();
    expect(n.sources[1].today).toEqual({ day: T, state: "missing", values: null });
    expect(n.sources[1].week!.values.clicks).toBeNull();
    expect(() => normalizeFreshNumbers({})).toThrow();
  });
});
