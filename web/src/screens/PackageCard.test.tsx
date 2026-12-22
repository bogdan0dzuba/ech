import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { normalizePackageView } from "../api/client";
import { ApiProvider } from "../api/context";
import type { Api } from "../api/types";
import { PackageCard } from "./PackageCard";

const withPackage = normalizePackageView({
  package: { id: "p", title: "Рост", articles_per_month: 3, term_months: 3, started_on: "2026-10-01", opening_balance: 0, closed: false, closed_reason: null },
  ends_on: "2026-12-31",
  months: [
    { n: 1, from: "2026-10-01", to: "2026-10-31", state: "past", paid: 3, carried_in: 0, due: 3, prepared: 3, approved: 3, published: 3, shortfall: 0, carried_out: 0 },
    { n: 2, from: "2026-11-01", to: "2026-11-30", state: "past", paid: 3, carried_in: 0, due: 3, prepared: 2, approved: 1, published: 1, shortfall: 2, carried_out: 2 },
    { n: 3, from: "2026-12-01", to: "2026-12-31", state: "future", paid: 3, carried_in: null, due: null, prepared: null, approved: null, published: null, shortfall: null, carried_out: null },
  ],
  totals: { paid: 9, opening_balance: 0, obligation: 9, published: 4, published_in_term: 4, remaining: 5 },
  pipeline: { waiting_client: 0, awaiting_site_merge: 1, publish_problem: 0, queued: 0 },
  reasons: ["waiting_site_merge"],
});

function show(over: Record<string, unknown> = {}) {
  const api = {
    getPackage: vi.fn().mockResolvedValue(withPackage),
    getPackageHistory: vi.fn().mockResolvedValue({
      items: [{ title: "Как выбрать кухню", url: "https://shop.ru/a", published_at: "2026-11-05T09:00:00Z", package: "Рост", month: 2, after_term: false }],
      total: 1,
    }),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <PackageCard />
    </ApiProvider>,
  );
  return api;
}

describe("Тариф и статьи в «Настройках»", () => {
  it("без тарифа пишет «не назначен» и не показывает числа", async () => {
    show({ getPackage: vi.fn().mockResolvedValue(normalizePackageView({})) });
    expect(await screen.findByText("Не назначен")).toBeTruthy();
    expect(screen.queryByRole("table", { name: "Пакет по месяцам" })).toBeNull();
    // вышедшие статьи видны и без тарифа (после снятия тарифа история не пропадает)
    expect(await screen.findByText(/Как выбрать кухню/)).toBeTruthy();
  });

  it("до первой статьи дат и месяцев нет", async () => {
    show({ getPackage: vi.fn().mockResolvedValue({ ...withPackage, package: { ...withPackage.package!, awaits_first_article: true } }) });
    expect((await screen.findByText(/Рост: 3 в месяц/)).textContent).toContain("Срок начнется в день выхода первой статьи на сайте.");
    expect(screen.queryByText(/01\.10\.2026/)).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("показывает условия, итог, месяцы, перенос и причину; ожидание слияния не названо вышедшим", async () => {
    show();
    expect((await screen.findByText(/Рост: 3 в месяц, 3 мес\./)).textContent).toMatch(/3 мес\. Начало работы/); // одна точка
    expect(screen.getByTestId("package-remaining").textContent).toBe("Вышло 4 из 9, осталось 5.");
    expect(screen.getByText(/ждут слияния на вашем сайте/)).toBeTruthy();
    expect(screen.getByText(/переходит на следующий месяц: 2/)).toBeTruthy();
    // у месяца, который не начался, «нет данных», не ноль
    const rows = screen.getAllByRole("row");
    expect(rows[3].textContent).toMatch(/нет данных.*нет данных.*нет данных.*нет данных/);
    expect(rows[3].textContent).toMatch(/перенос пока неизвестен/);
    expect(screen.queryByText(/руб|цена|₽/)).toBeNull();
  });

  it("история работ с месяцем пакета, без кнопок изменения тарифа", async () => {
    show();
    expect(await screen.findByText("Как выбрать кухню")).toBeTruthy();
    expect(screen.getByText(/месяц 2 пакета/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Назначить|Заменить|Снять/ })).toBeNull();
  });

  it("«Показать еще» догружает следующую страницу", async () => {
    const getPackageHistory = vi
      .fn()
      .mockResolvedValueOnce({ items: [{ title: "Первая", url: null, published_at: "2026-11-05T09:00:00Z", package: null, month: null, after_term: false }], total: 2 })
      .mockResolvedValueOnce({ items: [{ title: "Вторая", url: null, published_at: "2026-11-04T09:00:00Z", package: null, month: null, after_term: false }], total: 2 });
    show({ getPackageHistory });
    await userEvent.click(await screen.findByRole("button", { name: "Показать еще" }));
    await waitFor(() => expect(screen.getByText(/Вторая/)).toBeTruthy());
    expect(getPackageHistory).toHaveBeenLastCalledWith(20, 1);
    expect(screen.queryByRole("button", { name: "Показать еще" })).toBeNull();
  });

  it("ссылка истории только https: чужая схема текстом, не ссылкой", async () => {
    show({
      getPackageHistory: vi.fn().mockResolvedValue({
        items: [
          { title: "Опасная", url: "javascript:alert(1)", published_at: "2026-11-05T09:00:00Z", package: null, month: null, after_term: false },
          { title: "Обычная", url: "https://shop.ru/b", published_at: "2026-11-04T09:00:00Z", package: null, month: null, after_term: false },
        ],
        total: 2,
      }),
    });
    expect(await screen.findByRole("link", { name: "Обычная" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Опасная" })).toBeNull();
    expect(screen.getByText(/Опасная/)).toBeTruthy();
  });

  it("причины паузы и отсутствия площадки названы", async () => {
    show({ getPackage: vi.fn().mockResolvedValue({ ...withPackage, reasons: ["publishing_paused", "publishing_paused_client", "revision_requested", "no_publish_target"] }) });
    expect(await screen.findByText(/приостановлен командой Echo AI/)).toBeTruthy();
    expect(screen.getByText(/приостановлен с вашей стороны/)).toBeTruthy();
    expect(screen.getByText(/вернулась на доработку по вашей просьбе/)).toBeTruthy();
    expect(screen.getByText(/доступ к сайту не подключен или с ним есть проблема/)).toBeTruthy();
  });

  it("сбой загрузки не рисует нули", async () => {
    show({ getPackage: vi.fn().mockRejectedValue(new Error("x")) });
    expect(await screen.findByText(/Не удалось загрузить тариф/)).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
  });
});
