import { describe, expect, it } from "vitest";
import { normalizeHomeResults } from "../../api/client";
import { queueText } from "../../home";
import { emptyHomeResults } from "../homeStubs";
import type { HomeResults, PackageView } from "../../api/types";
import { approveFact, doneFact, firstArticleDay, nextFact, nowFact, planFact, resultFact, STOP_TEXT, stopReason } from "./packageNowModel";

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

  it("тарифа нет (не назначен или завершен): так и пишем, строк «сделано» и «делаем» нет", () => {
    const v = view({ package: null, ends_on: null, totals: null, pipeline: null, months: [] });
    expect(planFact(v).value).toBe("Действующего тарифа нет");
    expect(doneFact(v)).toBeNull();
    expect(nowFact(v)).toBeNull();
  });

  it("пакет еще не начался: не ноль, а «еще не начался» с датой", () => {
    const v = view({ totals: null, pipeline: null });
    const d = doneFact(v)!;
    expect(d.value).toBe("Пакет еще не начался");
    expect(d.progress).toBeUndefined();
    expect(nowFact(v)!.value).toBe("Учет по пакету начнется 04.12.2026");
  });

  it("сделано: вышло из обязательства, остаток, месяц", () => {
    const d = doneFact(view())!;
    expect(d.value).toBe("Вышло 2 из 24");
    expect(d.progress).toEqual({ done: 2, total: 24 });
    expect(d.note).toContain("Осталось выпустить 22 статьи.");
    expect(d.note).toContain("В этом месяце вышло 2 из 4.");
  });

  it("опережение графика: «вышло 1 из 0» не пишем", () => {
    const v = view({ months: [month({ due: 0, published: 1 })] });
    expect(doneFact(v)!.note).not.toContain("В этом месяце");
    expect(doneFact(view({ months: [month({ due: 3, published: 1 })] }))!.note).toContain("В этом месяце вышло 1 из 3.");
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
    expect(approveFact(2, 1).value).toBe("2 статьи на согласовании, 1 правка статьи");
    expect(approveFact(0, 0).value).toBe("Ничего");
    expect(approveFact(0, null).value).toBe("Нет данных");
    expect(approveFact(null, 0).note).toContain("статьи");
    expect(approveFact(0, 3).value).toBe("3 правки статей");
    expect(approveFact(0, 3).link?.to).toBe("/edit");
    expect(approveFact(1, 0).link?.to).toBe("/articles");
  });

  it("следующая публикация: ближайшая дата, прошедшая дата, нет дат, нет очереди, нет данных", () => {
    const q = (title: string, after: string | null, state: "scheduled" | "awaiting_merge" | "in_progress" = "scheduled") => ({ title, state, after });
    const p = planned({ queue: [q("Вторая", "2026-12-28"), q("Первая", "2026-12-21")], queue_total: 2 });
    expect(nextFact(p, "2026-12-18", null)).toMatchObject({ value: "21.12", note: "Первая" });
    expect(nextFact(planned({ queue: [q("Просрочена", "2026-12-10")], queue_total: 1 }), "2026-12-18", null).value).toBe("В ближайшее время");
    expect(nextFact(planned({ queue: [q("Без даты", null, "in_progress")], queue_total: 1 }), "2026-12-18", null).value).toBe("Дата пока не назначена");
    expect(nextFact(planned(), "2026-12-18", null).value).toBe("Пока не запланирована");
    expect(nextFact(null, "", null).value).toBe("Нет данных");
  });

  it("следующая публикация: первая статья ждет чисел сайта, остановка важнее", () => {
    const p = planned({ queue: [{ title: "Первая", state: "scheduled", after: "2026-12-18", waits_numbers: true }], queue_total: 1 });
    const f = nextFact(p, "2026-12-18", null);
    expect(f.value).toBe("Ждем числа сайта");
    expect(f.note).toContain("Первая. Перед первой статьей");
    expect(nextFact(p, "2026-12-18", "site_off").value).toBe("Сейчас не выходит");
  });

  it("ожидание чисел доходит из ответа сервера, а не теряется в клиенте API", () => {
    const stopped = planned({ queue: [{ title: "Первая", state: "scheduled", after: "2026-12-30", stopped: "index" }], queue_total: 1 });
    expect(nextFact(stopped, "2026-12-29", null)).toMatchObject({ value: "Сейчас не выходит", note: expect.stringContaining("Google") });
    const asked = planned({ queue: [{ title: "Первая", state: "scheduled", after: "2026-12-30", stopped: "merge" }], queue_total: 1 });
    expect(nextFact(asked, "2026-12-29", null)).toMatchObject({ value: "30.12", note: expect.stringContaining("запросом в GitHub") });
    const queue = [{ title: "Первая", state: "scheduled", after: "2026-12-18", waits_numbers: true }, { title: "Вторая", state: "scheduled", after: "2026-12-30", waits_numbers: false }];
    const p = normalizeHomeResults({ ...emptyHomeResults("28"), planned: { queue, queue_total: 2 } }, "28").planned;
    expect(nextFact(p, "2026-12-18", null).value).toBe("Ждем числа сайта");
    expect(p.queue.map(queueText)).toEqual(["ждем числа сайта", "выйдет 30.12"]);
  });

  it("следующая публикация: непроверенная пауза или подключение называются, а не молчат", () => {
    const p = planned({ queue: [{ title: "Первая", state: "scheduled", after: "2026-12-21" }], queue_total: 1 });
    const f = nextFact(p, "2026-12-18", null, ["пауза выпуска"]);
    expect(f.value).toBe("21.12");
    expect(f.note).toContain("Не удалось проверить: пауза выпуска.");
  });

  it("остановка выпуска идет вместо даты, даже в первый месяц, когда reasons пакета пуст (приемка PR 947, Д1)", () => {
    const p = planned({ queue: [{ title: "Первая", state: "scheduled", after: "2026-12-21" }], queue_total: 1 });
    const none = { siteOff: false, paused: null, connection: { state: "connected" as const, publisher: "on" as const }, reasons: [] };
    expect(stopReason(none)).toBeNull();
    const client = stopReason({ ...none, paused: { at: "2026-12-17T10:00:00Z", reason: "ждем", by: "client" } });
    expect(client).toBe("publishing_paused_client");
    expect(nextFact(p, "2026-12-18", client)).toMatchObject({ value: "Сейчас не выходит" });
    expect(nextFact(p, "2026-12-18", client).note).toContain("приостановлен с вашей стороны");
    expect(stopReason({ ...none, paused: { at: "2026-12-17T10:00:00Z", reason: "сверка", by: "admin" } })).toBe("publishing_paused");
    expect(stopReason({ ...none, connection: { state: "action_required" as const } })).toBe("no_publish_target");
    expect(stopReason({ ...none, connection: { state: "error" as const } })).toBe("no_publish_target");
    expect(stopReason({ ...none, connection: { state: "developer_pending" as const } })).toBe("no_publish_target");
    expect(stopReason({ ...none, connection: { state: "team_pending" as const } })).toBe("tilda_setup_pending");
    expect(stopReason({ ...none, connection: { state: "team_pending" as const, reason: "format_pending" } })).toBe("format_pending");
    expect(STOP_TEXT.format_pending).not.toMatch(/Тильд|ничего не нужно/);
    expect(stopReason({ ...none, connection: { state: "error" as const, fix: "blog_dns" } })).toBe("blog_dns");
    expect(stopReason({ ...none, connection: { state: "team_pending" as const, reason: "blog_address" } })).toBe("blog_address");
    // приемка PR 947 (С1, вторая): раздел сайта без доступа и неработающий публикатор тоже останавливают выпуск
    const manual = stopReason({ ...none, connection: { state: "manual" as const, publisher: "on" as const } });
    expect(manual).toBe("manual_section");
    expect(nextFact(p, "2026-12-18", manual).note).toContain("ставите вы сами");
    const hold = stopReason({ ...none, connection: { state: "connected" as const, publisher: "hold" as const } });
    expect(hold).toBe("publisher_hold");
    expect(nextFact(p, "2026-12-18", hold).value).toBe("Сейчас не выходит");
    const off = stopReason({ ...none, connection: { state: "connected" as const, publisher: "off" as const } });
    expect(off).toBe("publisher_off");
    expect(nextFact(p, "2026-12-18", off).note).toContain("Автоматическая публикация статей сейчас не работает");
    // у старого сервера поля publisher нет: не останавливаем
    expect(stopReason({ ...none, connection: { state: "connected" as const } })).toBeNull();
    expect(stopReason({ ...none, siteOff: true })).toBe("site_off");
    expect(nextFact(p, "2026-12-18", "site_off").note).toContain("Сайт отключен владельцем проекта");
    // запасной источник: причины пакета
    expect(stopReason({ ...none, connection: undefined, reasons: ["publishing_paused"] })).toBe("publishing_paused");
  });

  it("результат: визиты из поиска через статьи, иначе «чисел пока нет», не ноль", () => {
    const res = { results: { articles: { metrika: { status: "ok", values: { visits: 64, leads: null } } } } } as unknown as HomeResults;
    expect(resultFact(res, "28 дней").value).toBe("64 визита из поиска");
    const none = { results: { articles: { metrika: { status: "no_data", values: { visits: null } } } } } as unknown as HomeResults;
    expect(resultFact(none, "28 дней").value).toBe("Чисел пока нет");
    expect(resultFact(undefined, "28 дней").value).toBe("Чисел пока нет");
  });

  it.each([[12, "не меньше 12 визитов из поиска"], [21, "не меньше 21 визита из поиска"], [2, "не меньше 2 визитов из поиска"]])(
    "Метрика назвала не все страницы: %i это нижняя граница", (visits, text) => {
      const res = { results: { articles: { metrika: { status: "ok", values: { visits }, unnamed: { visits: 8, leads: 0 } } } } } as unknown as HomeResults;
      expect(resultFact(res, "28 дней").value).toBe(text);
    });
});

describe("«Обзор»: когда выйдет первая статья", () => {
  const item = (date: string | null, stage = "writing", over: Record<string, unknown> = {}) => ({ key: date ?? "-", stage, date, date_kind: "plan" as const, late: false, article_id: null, title: null, url: null, ...over }) as never;
  const plan = (items: never[], basis: "approved" | "preview" = "approved", approved = true, stale: string[] = []) =>
    ({ stale, strategy: { approved, plan: { schedule: { basis }, items, reserve: [], swap: false } } }) as never;
  const q = (after: string | null, over: Record<string, unknown> = {}) => ({ title: "а", state: "scheduled" as const, after, ...over });
  const day = (p: Parameters<typeof firstArticleDay>[0], state: Parameters<typeof firstArticleDay>[1], stop: Parameters<typeof firstArticleDay>[3] = null) => firstArticleDay(p, state, "2026-12-29", stop);
  const ok = () => plan([item("2027-01-05")]);

  it("из очереди выпуска, иначе из согласованного плана; отклоненные и снятые темы и правки страниц не в счет", () => {
    expect(day(planned({ queue: [q("2027-01-05")], queue_total: 1 }), null)).toBe("05.01");
    const items = [item("2027-01-12"), item("2027-01-05"), item("2026-12-02", "rejected"), item("2026-12-03", "withdrawn"), item("2027-01-02", "page_update")];
    expect(day(planned(), plan(items))).toBe("05.01");
    expect(day(planned(), plan([item("2027-01-05")], "approved", true, ["topics_changed"]))).toBe("05.01");
  });

  it.each([
    ["без плана", planned(), null, null],
    ["расписание только предварительное", planned(), plan([item("2027-01-05")], "preview"), null],
    ["план не согласован", planned(), plan([item("2027-01-05")], "approved", false), null],
    ["после согласования изменился бриф", planned(), plan([item("2027-01-05")], "approved", true, ["brief_changed"]), null],
    ["после согласования изменился адрес", planned(), plan([item("2027-01-05")], "approved", true, ["site_changed"]), null],
    ["тема просрочена", planned(), plan([item("2026-12-10", "queued", { late: true }), item("2027-01-05")]), null],
    ["тема на сегодня", planned(), plan([item("2026-12-29"), item("2027-01-05")]), null],
    ["статья ждет решения клиента", planned(), plan([item("2027-01-05", "review", { needs_client: true })]), null],
    ["нет пакета", planned({ package: false }), ok(), null],
    ["выпуск стоит", planned(), ok(), "publisher_off" as const],
    ["в очереди статья на сегодня", planned({ queue: [q("2026-12-29"), q("2027-01-05")], queue_total: 2 }), ok(), null],
    ["выпуск остановлен у статьи", planned({ queue: [q("2027-01-05", { stopped: "index" })], queue_total: 1 }), ok(), null],
    ["ждем числа сайта", planned({ queue: [q("2027-01-05", { waits_numbers: true })], queue_total: 1 }), ok(), null],
    ["ждет слияния", planned({ queue: [q("2027-01-05"), q(null, { state: "awaiting_merge" })], queue_total: 2 }), ok(), null],
  ])("даты нет: %s", (_name, p, state, stop) => {
    expect(day(p, state, stop)).toBeNull();
  });
});
