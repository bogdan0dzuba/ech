import { describe, expect, it } from "vitest";
import type { HomeResults, PackageView } from "../../api/types";
import { approveFact, doneFact, nextFact, nowFact, planFact, resultFact } from "./packageNow";

const month = (over: Partial<PackageView["months"][number]> = {}) => ({ n: 1, from: "2026-12-04", to: "2027-01-03", state: "current" as const, paid: 4, carried_in: 0, due: 4, prepared: 3, approved: 3, published: 2, shortfall: 2, carried_out: null, ...over });
const view = (over: Partial<PackageView> = {}): PackageView => ({
  package: { title: "Рост", articles_per_month: 4, term_months: 6, started_on: "2026-12-04", opening_balance: 0, closed: false, closed_reason: null },
  ends_on: "2027-06-03",
  months: [month()],
  totals: { paid: 24, opening_balance: 0, obligation: 24, published: 2, published_in_term: 2, remaining: 22 },
  after_term: null,
  pipeline: { waiting_client: 1, revision: 1, awaiting_site_merge: 0, publish_problem: 0, queued: 2 },
  reasons: [],
  previous: [],
  plans: [],
  ...over,
});
const planned = (over: Partial<HomeResults["planned"]> = {}): HomeResults["planned"] => ({ month: null, package: true, queue: [], queue_total: 0, revising: 0, edits_waiting: 0, ...over });

describe("Главная: пакет и ход работы", () => {
  it("за что платит: название, статей в месяц, срок, без цен", () => {
    const f = planFact(view());
    expect(f.value).toBe("Рост: 4 статьи в месяц");
    expect(f.note).toContain("6 месяцев");
    expect(f.note).toContain("до 03.06.2027");
    expect(`${f.value} ${f.note}`).not.toMatch(/₽|руб/);
  });

  it("тариф не назначен: так и пишем, строк «сделано» и «делаем» нет", () => {
    const v = view({ package: null, ends_on: null, totals: null, pipeline: null, months: [] });
    expect(planFact(v).value).toBe("Тариф еще не назначен");
    expect(doneFact(v)).toBeNull();
    expect(nowFact(v)).toBeNull();
  });

  it("пакет еще не начался: не ноль, а «еще не начался» с датой", () => {
    const v = view({ totals: null, pipeline: null });
    const d = doneFact(v)!;
    expect(d.value).toBe("Пакет еще не начался");
    expect(d.progress).toBeUndefined();
    expect(nowFact(v)!.value).toBe("Работа еще не началась");
  });

  it("сделано: вышло из обязательства, остаток, месяц", () => {
    const d = doneFact(view())!;
    expect(d.value).toBe("Вышло 2 из 24");
    expect(d.progress).toEqual({ done: 2, total: 24 });
    expect(d.note).toContain("Осталось выпустить 22 статьи.");
    expect(d.note).toContain("В этом месяце вышло 2 из 4.");
  });

  it("после срока: остаток выходит без доплаты", () => {
    const d = doneFact(view({ after_term: { from: "2027-06-04", remaining_at_end: 3, published_after: 1, remaining: 2 }, totals: { paid: 24, opening_balance: 0, obligation: 24, published: 22, published_in_term: 21, remaining: 2 } }))!;
    expect(d.note).toContain("осталось выпустить 2 статьи");
    expect(d.note).toContain("без доплаты");
  });

  it("делаем сейчас: счетчики очереди; пусто это факт, а не данные", () => {
    expect(nowFact(view())!.note).toBe("в очереди на выход: 2; дорабатываем по вашим правкам: 1.");
    const empty = nowFact(view({ pipeline: { waiting_client: 0, revision: 0, awaiting_site_merge: 0, publish_problem: 0, queued: 0 } }))!;
    expect(empty.value).toBe("Статей в очереди и на доработке нет");
  });

  it("ждет согласия: статьи и правки; «ничего» только когда известны обе половины", () => {
    expect(approveFact(2, 1).value).toBe("2 статьи на согласовании, 1 правка страницы");
    expect(approveFact(0, 0).value).toBe("Ничего");
    expect(approveFact(0, null).value).toBe("Нет данных");
    expect(approveFact(null, 0).note).toContain("статьи");
    expect(approveFact(0, 3).value).toBe("3 правки страниц");
    expect(approveFact(0, 3).link?.to).toBe("/edit");
    expect(approveFact(1, 0).link?.to).toBe("/articles");
  });

  it("следующая публикация: ближайшая дата, прошедшая дата, нет дат, нет очереди, нет данных, остановка", () => {
    const q = (title: string, after: string | null, state: "scheduled" | "awaiting_merge" | "in_progress" = "scheduled") => ({ title, state, after });
    const p = planned({ queue: [q("Вторая", "2026-12-28"), q("Первая", "2026-12-21")], queue_total: 2 });
    expect(nextFact(view(), p, "2026-12-18")).toMatchObject({ value: "21.12", note: "Первая" });
    expect(nextFact(view(), planned({ queue: [q("Просрочена", "2026-12-10")], queue_total: 1 }), "2026-12-18").value).toBe("В ближайшее время");
    expect(nextFact(view(), planned({ queue: [q("Без даты", null, "in_progress")], queue_total: 1 }), "2026-12-18").value).toBe("Дата пока не назначена");
    expect(nextFact(view(), planned(), "2026-12-18").value).toBe("Пока не запланирована");
    expect(nextFact(view(), null, "").value).toBe("Нет данных");
    const stopped = nextFact(view({ reasons: ["publishing_paused_client"] }), p, "2026-12-18");
    expect(stopped.value).toBe("Сейчас не выходит");
    expect(stopped.note).toContain("приостановлен");
  });

  it("результат: визиты из поиска через статьи, иначе «чисел пока нет», не ноль", () => {
    const res = { results: { articles: { metrika: { status: "ok", values: { visits: 64, leads: null } } } } } as unknown as HomeResults;
    expect(resultFact(res, "28 дней").value).toBe("64 визита из поиска");
    const none = { results: { articles: { metrika: { status: "no_data", values: { visits: null } } } } } as unknown as HomeResults;
    expect(resultFact(none, "28 дней").value).toBe("Чисел пока нет");
    expect(resultFact(undefined, "28 дней").value).toBe("Чисел пока нет");
  });
});
