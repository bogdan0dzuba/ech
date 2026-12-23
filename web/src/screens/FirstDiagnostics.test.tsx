import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me, OptimizationPlan, SitePlanState } from "../api/types";
import FirstDiagnostics, { diagView, MAX_AUTO_TRIES, midSentence } from "./FirstDiagnostics";

const me = (role: "owner" | "member", platform_role: Me["platform_role"] = "admin"): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "Магазин", slug: "m" },
  platform_role,
  membership_role: role,
  admin_sections: [],
  connections: [],
  site: null,
});
const plan = (over: Partial<OptimizationPlan> = {}): OptimizationPlan => ({
  status: "ok",
  reason: null,
  site_url: "https://shop.ru",
  engine: "wordpress",
  checked_at: "2026-12-15T10:00:00Z",
  built_at: "2026-12-15T10:02:00Z",
  crawl: { checked: 12, found: 12, stop: null, partial: false, skipped_by_robots: 0 },
  items: [],
  coverage: [],
  totals: { items: 5, high: 2, medium: 2, low: 1, checks: 20, ok: 15, no_data: 0 },
  groups: {},
  note: "",
  ...over,
});
const state = (over: Partial<SitePlanState> = {}): SitePlanState => ({
  site: "https://shop.ru",
  running: false,
  started_at: null,
  finished_at: null,
  plan: null,
  outdated: false,
  retry_after: 0,
  waiting: false,
  ...over,
});

function show(role: "owner" | "member", api: Partial<Api>, platform: Me["platform_role"] = "admin") {
  return render(
    <ApiProvider api={api as Api}>
      <MemoryRouter>
        <FirstDiagnostics me={me(role, platform)} />
      </MemoryRouter>
    </ApiProvider>,
  );
}

describe("diagView: состояние первой диагностики на «Обзоре»", () => {
  it("сайта нет: нет данных, не «в порядке»", () => {
    expect(diagView(state({ site: null }), true, 0)).toEqual({ kind: "no_site" });
  });
  it("идет: running важнее остального", () => {
    expect(diagView(state({ running: true, waiting: true }), true, 0)).toEqual({ kind: "running" });
  });
  it("готово: числа из плана", () => {
    expect(diagView(state({ plan: plan() }), true, 0)).toEqual({ kind: "ready", items: 5, high: 2, checked: 12 });
  });
  it("план без данных: причина с сервера", () => {
    expect(diagView(state({ plan: plan({ status: "no_data", reason: "сайт не ответил" }) }), true, 0)).toEqual({ kind: "no_data", reason: "сайт не ответил" });
  });
  it("ожидание: минуты округляются вверх, после MAX_AUTO_TRIES экран сдается", () => {
    expect(diagView(state({ waiting: true, retry_after: 61 }), true, 0)).toEqual({ kind: "waiting", minutes: 2, owner: true, gaveUp: false });
    expect(diagView(state({ waiting: true }), true, MAX_AUTO_TRIES)).toMatchObject({ gaveUp: true });
  });
});

describe("блок «Первая диагностика»", () => {
  beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }));
  afterEach(() => vi.useRealTimers());

  it("готовая диагностика: числа и ссылка на план", async () => {
    show("owner", { getSitePlan: vi.fn().mockResolvedValue(state({ plan: plan() })) });
    await screen.findByText(/Найдено пунктов: 5, из них срочных: 2/);
    expect(screen.getByRole("link", { name: "Открыть план" }).getAttribute("href")).toBe("/plan");
  });

  it("клиенту итог без числа пунктов и ссылок на рабочий план; повтор после сбоя запуска за нами", async () => {
    const { unmount } = show("owner", { getSitePlan: vi.fn().mockResolvedValue(state({ plan: plan() })) }, "client");
    expect((await screen.findByText(/Сайт проверен\./)).textContent).toContain("Страниц проверено: 12.");
    expect(document.body.textContent).not.toMatch(/Найдено пунктов|срочных/);
    expect(screen.queryByRole("link")).toBeNull();
    unmount();
    show("owner", { getSitePlan: vi.fn().mockResolvedValue(state({ waiting: true })), autoSitePlan: vi.fn().mockRejectedValue(new Error("network")) }, "client");
    await screen.findByText(/Повторим ее сами/);
    expect(document.body.textContent).not.toMatch(/Запустите вручную/);
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("ожидание у владельца: просит сервер запустить, показывает идущую проверку и потом результат", async () => {
    const getSitePlan = vi.fn().mockResolvedValueOnce(state({ waiting: true })).mockResolvedValue(state({ running: true }));
    const autoSitePlan = vi.fn().mockResolvedValue(state({ running: true }));
    show("owner", { getSitePlan, autoSitePlan });
    await waitFor(() => expect(autoSitePlan).toHaveBeenCalledTimes(1));
    await screen.findByText(/Проверяем сайт/);
    getSitePlan.mockResolvedValue(state({ plan: plan() }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5100);
    });
    await screen.findByText(/Найдено пунктов: 5/);
    expect(autoSitePlan).toHaveBeenCalledTimes(1);
  });

  it("сервер ответил «рано»: ждет интервал и повторяет не больше MAX_AUTO_TRIES раз", async () => {
    const getSitePlan = vi.fn().mockResolvedValue(state({ waiting: true, retry_after: 30 }));
    const autoSitePlan = vi.fn().mockResolvedValue(state({ waiting: true, retry_after: 30 }));
    show("owner", { getSitePlan, autoSitePlan });
    await screen.findByText(/Запустится сама примерно через 1 мин/);
    for (let i = 0; i < MAX_AUTO_TRIES + 2; i++) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(31000);
      });
    }
    expect(autoSitePlan).toHaveBeenCalledTimes(MAX_AUTO_TRIES);
    await screen.findByText(/Автоматически запустить не получилось/);
  });

  it("запрос автозапуска упал: не «Запускаем», а «запустите вручную» без повторов", async () => {
    const autoSitePlan = vi.fn().mockRejectedValue(new Error("network"));
    show("owner", { getSitePlan: vi.fn().mockResolvedValue(state({ waiting: true })), autoSitePlan });
    await screen.findByText(/Автоматически запустить не получилось/);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20 * 60 * 1000);
    });
    expect(autoSitePlan).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/Запускаем\./)).toBeNull();
    expect(screen.getByRole("link", { name: "План оптимизации" }).getAttribute("href")).toBe("/plan");
  });

  it("участник не запускает: видит, что запускает владелец", async () => {
    const autoSitePlan = vi.fn();
    show("member", { getSitePlan: vi.fn().mockResolvedValue(state({ waiting: true })), autoSitePlan });
    await screen.findByText(/ее запустит владелец клиента/);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60000);
    });
    expect(autoSitePlan).not.toHaveBeenCalled();
  });

  it("сайта нет: просьба указать сайт и ссылка на «Подключения»", async () => {
    show("owner", { getSitePlan: vi.fn().mockResolvedValue(state({ site: null })) });
    await screen.findByText("Сначала укажите сайт.");
    expect(screen.getByRole("link", { name: "Указать сайт" }).getAttribute("href")).toBe("/connect?step=site");
  });

  it("сбой загрузки: «нет данных» и кнопка повторить, без выдуманных чисел", async () => {
    const getSitePlan = vi.fn().mockRejectedValueOnce(new Error("x")).mockResolvedValue(state({ retry_at: "2020-01-01T00:00:00Z", plan: plan({ status: "no_data", reason: "сайт не ответил" }) }));
    show("owner", { getSitePlan });
    await screen.findByText(/Нет данных: не удалось загрузить состояние диагностики/);
    screen.getByRole("button", { name: "Повторить" }).click();
    await screen.findByText(/Нет данных: сайт не ответил.*Повторим проверку сами в ближайшие минуты\./);
  });
});

describe("причина «нет данных» внутри предложения (Issue #696)", () => {
  it("заглавная причина сервера идет со строчной, аббревиатура не трогается", () => {
    expect(midSentence("Сайт с таким адресом не найден (проверьте, что адрес написан без ошибок)")).toBe("сайт с таким адресом не найден (проверьте, что адрес написан без ошибок)");
    expect(midSentence("проверка еще не запускалась")).toBe("проверка еще не запускалась");
    expect(midSentence("TLS не прошел")).toBe("TLS не прошел");
    expect(midSentence("")).toBe("");
  });
});
