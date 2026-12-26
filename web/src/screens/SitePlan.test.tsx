import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeSitePlan } from "../api/client";
import { ApiRequestError, type Api, type Me, type OptimizationPlan, type PlanItem, type SitePlanState } from "../api/types";
import { SessionProvider } from "../auth/session";
import SitePlan from "./SitePlan";
import { planErrorText, stopText, whereText } from "./sitePlanModel";

const src = { name: "Обход сайта Echo AI", kind: "crawl", checked_at: "2026-12-15T10:00:00Z" };
const item = (over: Partial<PlanItem> = {}): PlanItem => ({
  id: "broken_links",
  group: "links",
  kind: "problem",
  priority: "high",
  title: "Внутренние ссылки ведут на несуществующие страницы",
  what: "Внутренние ссылки ведут на несуществующие страницы: 1 из 23 адресов",
  where: ["/old (страницы нет, код 404), ссылки с /, /a"],
  count: 1,
  of: 23,
  why: "Ссылки на несуществующие страницы ведут посетителей в тупик.",
  fix: "Исправить ссылку или вернуть страницу.",
  fix_by: ["client"],
  adapter: { fits: false, available: false, note: null },
  source: src,
  ...over,
});
const plan = (over: Partial<OptimizationPlan> = {}): OptimizationPlan => ({
  status: "ok",
  reason: null,
  site_url: "https://shop.ru",
  engine: "wordpress",
  checked_at: "2026-12-15T10:00:00Z",
  built_at: "2026-12-15T10:02:00Z",
  crawl: { checked: 24, found: 24, stop: null, partial: false, skipped_by_robots: 0 },
  items: [item(), item({ id: "lang_missing", priority: "low", title: "У страниц не указан язык (атрибут lang)", what: "2 из 24", where: ["/", "/a"], count: 2, fix_by: ["developer"] })],
  coverage: [
    { id: "robots", title: "Сайт открыт для поисковых роботов (robots.txt)", group: "indexing", status: "ok", reason: null, source: src },
    { id: "speed_pagespeed", title: "Низкая скорость по замеру PageSpeed Insights", group: "speed", status: "no_data", reason: "источник не подключен или данных пока нет", source: null },
  ],
  totals: { items: 2, high: 1, medium: 0, low: 1, checks: 2, ok: 1, no_data: 1 },
  groups: {},
  note: "План не обещает ни позиций, ни трафика.",
  ...over,
});
const state = (over: Partial<SitePlanState> = {}): SitePlanState => ({
  site: "https://shop.ru",
  running: false,
  started_at: "2026-12-15T10:00:00Z",
  finished_at: "2026-12-15T10:02:00Z",
  plan: plan(),
  outdated: false,
  retry_after: 0,
  waiting: false,
  ...over,
});
const me = (role: "owner" | "member"): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "Магазин", slug: "m" },
  platform_role: "client",
  membership_role: role,
  admin_sections: [],
  connections: [],
  site: null,
});

function show(over: Record<string, unknown> = {}, role: "owner" | "member" = "owner") {
  const api = { me: vi.fn().mockResolvedValue(me(role)), getSitePlan: vi.fn().mockResolvedValue(state()), runSitePlan: vi.fn().mockResolvedValue(state()), ...over };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <SitePlan />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}

afterEach(() => vi.useRealTimers());

describe("План оптимизации", () => {
  it("что сайт только читается, сказано один раз: до плана у кнопки, с планом в его пояснении", async () => {
    show({ getSitePlan: vi.fn().mockResolvedValue(state({ plan: null })) });
    expect((await screen.findByText(/Проверка только читает его\./)).textContent).toContain("shop.ru");
    cleanup();
    show({ getSitePlan: vi.fn().mockResolvedValue(state({ plan: plan() })) });
    await screen.findByRole("button", { name: "Проверить заново" });
    expect(screen.queryByText(/Проверка только читает его/)).toBeNull();
  });

  it("список: срочность, что, где, что сделать, кто исправит, источник и дата", async () => {
    show();
    const list = await screen.findByRole("list", { name: "Что исправить" });
    const row = list.querySelector('[data-item="broken_links"]') as HTMLElement;
    expect(within(row).getByText("Срочно")).toBeTruthy();
    expect(within(row).getByText("/old (страницы нет, код 404), ссылки с /, /a")).toBeTruthy();
    expect(within(row).getByText("Исправить ссылку или вернуть страницу.")).toBeTruthy();
    expect(within(row).getByText("Вы вручную в админке сайта")).toBeTruthy();
    expect(within(row).getByText("Обход сайта Echo AI, 15.12.2026")).toBeTruthy();
    // срочное раскрыто сразу, остальное по нажатию, но его срочность видна в строке
    expect(row.querySelector("details")!.open).toBe(true);
    const later = list.querySelector('[data-item="lang_missing"]') as HTMLElement;
    expect(later.querySelector("details")!.open).toBe(false);
    expect(within(later.querySelector("summary")!).getByText("Можно позже")).toBeTruthy();
    expect(screen.getByTestId("plan-summary").textContent).toContain("Найдено пунктов: 2 (срочно: 1, важно: 0, можно позже: 1)");
  });

  it("пункт под безопасную правку: в видимом тексте только материалы Echo AI, не вся страница", async () => {
    const it1 = item({ id: "title_missing", title: "Нет заголовка", adapter: { fits: true, available: false, note: "заметка" } });
    show({ getSitePlan: vi.fn().mockResolvedValue(state({ plan: plan({ items: [it1] }) })) });
    const list = await screen.findByRole("list", { name: "Что исправить" });
    const row = list.querySelector('[data-item="title_missing"]') as HTMLElement;
    expect(row.textContent).toContain("Для материалов, опубликованных Echo AI, подойдет безопасная правка (пока не включена)");
    expect(within(row).getByRole("link", { name: "безопасная правка" }).getAttribute("href")).toBe("/edit");
  });

  it("проверки без данных названы словами, не «в порядке»", async () => {
    show();
    await screen.findByRole("list", { name: "Что исправить" });
    const li = document.querySelector('[data-check="speed_pagespeed"]') as HTMLElement;
    expect(li.dataset.status).toBe("no_data");
    expect(li.textContent).toContain("Нет данных");
    expect(li.textContent).toContain("источник не подключен");
    expect((document.querySelector('[data-check="robots"]') as HTMLElement).textContent).toContain("Замечаний нет");
  });

  it("неполный обход назван неполным, а сайт, который проверить не удалось, это «нет данных»", async () => {
    const partial = state({ plan: plan({ crawl: { checked: 100, found: 340, stop: "cap", partial: true, skipped_by_robots: 0 } }) });
    show({ getSitePlan: vi.fn().mockResolvedValue(partial) });
    expect(await screen.findByText(/Обход неполный: достигнут предел числа страниц/)).toBeTruthy();
    expect(screen.getByText(/Страниц проверено: 100 из 340/)).toBeTruthy();
  });

  it("сайт недоступен: баннер «данных нет», списка нет", async () => {
    const bad = state({ retry_at: "2020-01-01T00:00:00Z", plan: plan({ status: "no_data", reason: "Сайт закрыт проверкой от ботов", items: [], totals: { items: 0, high: 0, medium: 0, low: 0, checks: 0, ok: 0, no_data: 0 } }) });
    show({ getSitePlan: vi.fn().mockResolvedValue(bad) });
    expect(await screen.findByText(/Сайт проверить не удалось\. Сайт закрыт проверкой от ботов/)).toBeTruthy();
    expect(screen.getByText(/Данных нет: это не оценка сайта\. Повторим проверку сами в ближайшие минуты\./)).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Что исправить" })).toBeNull();
    expect(screen.queryByText("Замечаний не найдено.")).toBeNull();
  });

  it("адрес сайта сменился после проверки: план помечен устаревшим", async () => {
    show({ getSitePlan: vi.fn().mockResolvedValue(state({ outdated: true, site: "https://new.example" })) });
    expect(await screen.findByText(/План относится к прежнему адресу https:\/\/shop\.ru/)).toBeTruthy();
  });

  it("не показывает обещаний позиций и трафика", async () => {
    show();
    await screen.findByRole("list", { name: "Что исправить" });
    const text = document.body.textContent ?? "";
    expect(text).toContain("План не обещает ни позиций, ни трафика");
    expect(text).not.toMatch(/гарантир|вырастет|поднимет в топ/i);
  });

  it("владелец запускает проверку; запуск идет и экран опрашивает сервер до результата", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = state({ running: true, plan: null, finished_at: null });
    const getSitePlan = vi.fn().mockResolvedValueOnce(state({ plan: null, finished_at: null })).mockResolvedValueOnce(state());
    const runSitePlan = vi.fn().mockResolvedValue(running);
    show({ getSitePlan, runSitePlan });
    const button = await screen.findByRole("button", { name: "Проверить сайт" });
    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(button);
    expect(runSitePlan).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(/Идет проверка сайта/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Проверить сайт" }) as HTMLButtonElement).disabled).toBe(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5100);
    });
    expect(await screen.findByRole("list", { name: "Что исправить" })).toBeTruthy();
    expect(getSitePlan).toHaveBeenCalledTimes(2);
  });

  it("участник без роли владельца видит план, но кнопки запуска нет", async () => {
    const api = show({}, "member");
    await screen.findByRole("list", { name: "Что исправить" });
    await waitFor(() => expect(screen.getByText("Запускает проверку только владелец клиента.")).toBeTruthy());
    expect(screen.queryByRole("button", { name: /Проверить/ })).toBeNull();
    expect(api.runSitePlan).not.toHaveBeenCalled();
  });

  it("слишком частый запуск: кнопка недоступна с подсказкой, ошибка 429 объяснена", async () => {
    show({ getSitePlan: vi.fn().mockResolvedValue(state({ retry_after: 540 })) });
    const button = (await screen.findByRole("button", { name: "Проверить заново" })) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(screen.getByText(/примерно через 9 мин/)).toBeTruthy();
  });

  it("ошибка запуска показывается простыми словами", async () => {
    const runSitePlan = vi.fn().mockRejectedValue(new ApiRequestError("busy", 503));
    show({ runSitePlan, getSitePlan: vi.fn().mockResolvedValue(state({ plan: null, finished_at: null })) });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить сайт" }));
    expect(await screen.findByText("Сервер сейчас занят проверками. Повторите через полминуты.")).toBeTruthy();
  });

  it("сайта нет: предлагаем указать адрес, проверка не запускается", async () => {
    const api = show({ getSitePlan: vi.fn().mockResolvedValue(state({ site: null, plan: null })) });
    expect(await screen.findByText("Адрес сайта не указан")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Проверить/ })).toBeNull();
    expect(api.runSitePlan).not.toHaveBeenCalled();
  });

  it("сбой загрузки: ошибка с повтором", async () => {
    show({ getSitePlan: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    expect(await screen.findByText("Не удалось загрузить страницу")).toBeTruthy();
  });
});

describe("тексты плана", () => {
  it("whereText считает остаток, planErrorText знает коды запуска, stopText не придумывает причину", () => {
    expect(whereText({ where: ["a", "b", "c", "d", "e", "f"], count: 30 })).toEqual({ shown: ["a", "b", "c", "d", "e"], more: 25 });
    expect(whereText({ where: [], count: 0 })).toEqual({ shown: [], more: 0 });
    expect(planErrorText(new ApiRequestError("no_site", 409))).toContain("сохраните адрес сайта");
    expect(planErrorText(new ApiRequestError("rate_limited", 429, { retry_after: 125 }))).toContain("примерно через 3 мин");
    expect(stopText(null)).toBe("");
    expect(stopText("странное")).toBe("причина неизвестна");
  });
});

describe("normalizeSitePlan", () => {
  it("битые пункты пропускаются, неизвестные значения не придумываются", () => {
    const n = normalizeSitePlan({
      site: "https://shop.ru",
      running: "да",
      plan: {
        status: "ok",
        items: [null, { id: "x", priority: "срочно", kind: "?", where: ["/a", 5], count: -3, fix_by: ["client", "alien"], adapter: { fits: "yes" }, source: 7 }],
        coverage: [{ id: "c", title: "t", status: "превосходно" }, "bad"],
        totals: { items: "7" },
      },
    });
    expect(n.running).toBe(false);
    expect(n.plan!.items).toHaveLength(1);
    const it = n.plan!.items[0];
    expect(it.priority).toBe("low");
    expect(it.kind).toBe("problem");
    expect(it.where).toEqual(["/a"]);
    expect(it.count).toBe(0);
    expect(it.fix_by).toEqual(["client"]);
    expect(it.adapter).toEqual({ fits: false, available: false, note: null });
    expect(it.source).toEqual({ name: "нет данных", kind: "", checked_at: null });
    expect(n.plan!.coverage).toHaveLength(1);
    expect(n.plan!.coverage[0].status).toBe("no_data");
    expect(n.plan!.totals.items).toBe(0);
  });

  it("нет плана: plan null, остальное по умолчанию", () => {
    expect(normalizeSitePlan({ site: null, plan: null })).toEqual({ site: null, running: false, started_at: null, finished_at: null, plan: null, outdated: false, retry_after: 0, waiting: false, retry_at: null });
    expect(() => normalizeSitePlan("строка")).toThrow();
  });
});
