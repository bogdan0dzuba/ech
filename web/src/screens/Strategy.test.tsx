import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { normalizeStrategy } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me, type StrategyState, type StrategyTopic } from "../api/types";
import { SessionProvider } from "../auth/session";
import Strategy from "./Strategy";
import { nearestMissingText, staleText, strategyErrorText } from "./strategyModel";

const topic = (over: Partial<StrategyTopic> = {}): StrategyTopic => ({
  key: "калькулятор котл",
  cluster: "Котлы",
  query: "калькулятор мощности котла",
  intent: "сравнение",
  intent_text: "Сравнить и выбрать",
  asset: "калькулятор",
  reason_external: null,
  demand: null,
  nearest: null,
  decision: "new",
  decision_reason: "своей страницы под этот запрос не нашли",
  priority: "medium",
  reasons: ["спрос: нет данных", "намерение: сравнить и выбрать"],
  vetoed_now: null,
  page_check: "ok",
  pages_checked: 12,
  ...over,
});

const state = (over: Partial<StrategyState> = {}, topics: StrategyTopic[] = [topic()], planKeys = ["калькулятор котл"]): StrategyState => ({
  site: "https://shop.ru",
  strategy: {
    version: 2,
    built_at: "2026-12-15T10:00:00Z",
    plan_sha: "abc",
    approved: false,
    approved_at: null,
    result: {
      built_at: "2026-12-15T10:00:00Z",
      site_url: "https://shop.ru",
      goals: { goal: { label: "Цель продвижения", value: null, reason: "в анкете не заполнено" } },
      state: [
        { key: "search", title: "Показы и клики в Яндексе", origin: "Яндекс Вебмастер", status: "no_data", reason: "not_collected_yet", observed_at: null, items: [] },
        { key: "gsc", title: "Показы и клики в Google", origin: "Google", status: "not_connected", reason: null, observed_at: null, items: [] },
      ],
      site_actions: { status: "no_data", reason: "plan_missing", built_at: null, items: [] },
      pages: { status: "ok", checked: 12, index: null },
      clusters: [{ name: "Котлы", priority: "medium", topics: topics.map((t) => t.key), admitted: 1, reason: "допущено тем: 1 из 1" }],
      topics,
      month_plan: planKeys.length
        ? { status: "ok", reason: null, month_articles: 4, topics: planKeys }
        : { status: "no_data", reason: "нет тарифа: потолок статей в месяц берется из тарифа клиента", month_articles: null, topics: [] },
      topic_set: { source: "manual", generator: null, imported_at: "2026-12-15T09:00:00Z", count: topics.length, brief_match: true },
      note: "Стратегия не обещает ни позиций, ни трафика.",
    },
  },
  versions: [{ version: 2, built_at: "2026-12-15T10:00:00Z", approved_at: null }],
  topic_set: { source: "manual", count: topics.length, imported_at: "2026-12-15T09:00:00Z" },
  vetoes: [],
  stale: [],
  builds_left: 28,
  demand_shown: true,
  ...over,
});

const me = (role: "owner" | "member", platform: Me["platform_role"] = "client"): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "Магазин", slug: "m" },
  platform_role: platform,
  membership_role: role,
  admin_sections: [],
  connections: [],
  site: null,
});

function show(over: Record<string, unknown> = {}, role: "owner" | "member" = "owner", platform: Me["platform_role"] = "client") {
  const api = {
    me: vi.fn().mockResolvedValue(me(role, platform)),
    getStrategy: vi.fn().mockResolvedValue(state()),
    getArticle: vi.fn(() => new Promise(() => undefined)), // саму статью проверяют тесты карточки
    buildStrategy: vi.fn().mockResolvedValue(state()),
    rejectStrategyTopic: vi.fn().mockResolvedValue(state()),
    restoreStrategyTopic: vi.fn().mockResolvedValue(state()),
    approveStrategy: vi.fn().mockResolvedValue(state()),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Strategy />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}

describe("Стратегия продвижения", () => {
  it("нет данных у источников и спроса показывается словами, не нулем", async () => {
    show({}, "owner", "admin");
    await screen.findByRole("list", { name: "План месяца" });
    const search = document.querySelector('[data-source="search"]') as HTMLElement;
    expect(search.textContent).toContain("нет данных: данные еще не собирались");
    expect((document.querySelector('[data-source="gsc"]') as HTMLElement).textContent).toContain("не подключено");
    // План месяца короткий (тема, польза, что предлагаем); спрос и своя страница в полной таблице группы.
    expect(screen.getByTestId("month-plan").textContent).not.toContain("Сколько ищут");
    const row = document.querySelector('table[aria-label^="Кластер"] [data-topic="калькулятор котл"]') as HTMLElement;
    expect(within(row).getByText("нет данных")).toBeTruthy();
    expect(within(row).queryByText(/^0/)).toBeNull();
    expect(screen.getByTestId("goals").textContent).toContain("Цель продвижения: нет данных");
  });

  it("клиенту только план: цели, состояние источников и дела на сайте видит команда", async () => {
    show();
    await screen.findByRole("list", { name: "План месяца" });
    for (const id of ["goals", "site-actions"]) expect(screen.queryByTestId(id)).toBeNull();
    expect(document.querySelector("[data-source]")).toBeNull();
  });

  it("дубль с тем же ключом не подменяет тему плана и не теряется в полном списке", async () => {
    const twin = topic({ query: "калькулятор котлов", decision: "refuse", decision_reason: "дубль темы" });
    show({ getStrategy: vi.fn().mockResolvedValue(state({}, [topic(), twin])) }, "owner", "admin");
    const plan = within(await screen.findByRole("list", { name: "План месяца" }));
    expect(plan.getByText("калькулятор мощности котла")).toBeTruthy();
    expect(plan.queryByText("калькулятор котлов")).toBeNull();
    const all = document.querySelector('table[aria-label^="Кластер"]') as HTMLElement;
    expect(all.querySelectorAll("tbody tr")).toHaveLength(2);
  });

  it("спрос показан числом и запросом, чей он", async () => {
    const s = state();
    const topic = s.strategy!.result.topics.find((t) => t.key === "калькулятор котл")!;
    topic.demand = { count: 880, month: "2026-11", region: "Челябинск", checked_at: "2026-12-09", source: "wordstat", phrase: "калькулятор котла" };
    show({ getStrategy: vi.fn().mockResolvedValue(s) });
    await screen.findByRole("list", { name: "План месяца" });
    const row = document.querySelector('table[aria-label^="Кластер"] [data-topic="калькулятор котл"]') as HTMLElement;
    expect(row.textContent).toContain("880");
    expect(row.textContent).toContain("по запросу «калькулятор котла»");
    expect(within(row).queryByText("нет данных")).toBeNull();
  });

  it("внешнему клиенту колонки спроса нет: «нет данных» было бы неправдой", async () => {
    for (const shown of [false, undefined]) {
      show({ getStrategy: vi.fn().mockResolvedValue({ ...state(), demand_shown: shown }) });
      await screen.findByRole("list", { name: "План месяца" });
      const table = document.querySelector('table[aria-label^="Кластер"]') as HTMLElement;
      expect(within(table).queryByText("Сколько ищут")).toBeNull();
      expect(table.querySelectorAll("tbody tr:first-child td")).toHaveLength(table.querySelectorAll("thead th").length);
      cleanup();
    }
  });

  it("признак показа спроса берется из ответа сервера, без него спрос не показан", () => {
    expect([true, false, undefined, "true"].map((v) => normalizeStrategy({ demand_shown: v }).demand_shown)).toEqual([true, false, false, false]);
  });

  it("команда видит «Что сделать на сайте до статей»", async () => {
    show({}, "owner", "admin");
    await screen.findByRole("list", { name: "План месяца" });
    expect((await screen.findByTestId("site-actions")).textContent).toContain("план оптимизации еще не составлялся");
  });

  it("режим поддержки видит «Что сделать на сайте до статей» (Issue #761)", async () => {
    show({ me: vi.fn().mockResolvedValue({ ...me("owner", "client"), support: { expires_at: "2027-01-01T00:00:00Z" } }) });
    await screen.findByRole("list", { name: "План месяца" });
    expect(await screen.findByTestId("site-actions")).toBeTruthy();
  });

  it("короткий план объясняет разницу между числом подходящих тем и тарифом", async () => {
    const st = state();
    st.strategy!.result.month_plan = { status: "ok", reason: "допущенных тем меньше потолка статей в месяц: план короче, объем не цель", month_articles: 4, topics: ["калькулятор котл"] };
    show({ getStrategy: vi.fn().mockResolvedValue(st) });
    const plan = await screen.findByTestId("month-plan");
    expect(plan.textContent).toContain("Тем в плане: 1, по тарифу до 4 в месяц. Для этого месяца нашлось меньше подходящих тем, чем позволяет тариф.");
  });

  it("остальные пояснения плана сохраняются отдельным предложением (Issue #696)", async () => {
    const st = state();
    st.strategy!.result.month_plan.reason = "для остальных тем нужны уточнения";
    show({ getStrategy: vi.fn().mockResolvedValue(st) });
    expect((await screen.findByTestId("month-plan")).textContent).toContain(". Для остальных тем нужны уточнения.");
  });

  it("короткий план: страница не по https названа текстом, без ссылки", async () => {
    const upd = topic({ key: "диван", query: "диваны", decision: "update", decision_reason: "есть своя страница", nearest: { url: "http://shop.ru/a", slug: null, title: "Диваны", kind: "page" } });
    show({ getStrategy: vi.fn().mockResolvedValue(state({}, [upd], ["диван"])) });
    const row = await screen.findByTestId("plan-topic");
    expect(within(row).getByText("Диваны")).toBeTruthy();
    expect(within(row).queryByRole("link")).toBeNull();
  });

  it("тема со своей страницей: «Обновить свою страницу» и адрес страницы", async () => {
    const upd = topic({ key: "диван", query: "диваны", decision: "update", decision_reason: "есть своя страница", nearest: { url: "https://shop.ru/a", slug: null, title: "Диваны", kind: "page" } });
    show({ getStrategy: vi.fn().mockResolvedValue(state({}, [upd], ["диван"])) });
    const list = await screen.findByRole("list", { name: "План месяца" });
    expect((list.querySelector('[data-topic="диван"]') as HTMLElement).dataset.decision).toBe("update");
    const row = screen.getByTestId("plan-topic");
    expect(within(row).getByText("Обновить свою страницу")).toBeTruthy();
    // В коротком плане страница названа ссылкой в «Что предлагаем»: правку своей страницы не согласуют вслепую.
    const link = within(row).getByRole("link", { name: "Диваны" }) as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe("https://shop.ru/a");
    // Потолок по договору виден рядом с числом тем (решение 34).
    expect(screen.getByText(/по тарифу до 4 в месяц/)).toBeTruthy();
    const full = document.querySelector('table[aria-label^="Кластер"] [data-topic="диван"]') as HTMLElement;
    expect(within(full).getByText("https://shop.ru/a")).toBeTruthy();
  });

  it("владелец отклоняет тему и согласует план; участник не видит кнопок", async () => {
    const api = show();
    await userEvent.click(within(await screen.findByTestId("plan-topic")).getByRole("button", { name: "Отклонить тему" }));
    expect(api.rejectStrategyTopic).toHaveBeenCalledWith("калькулятор котл", "");
    await userEvent.click(screen.getByRole("button", { name: "Согласовать план месяца" }));
    expect(api.approveStrategy).toHaveBeenCalledWith(2, "abc");
  });

  describe("планы согласует система", () => {
    const auto = (over: Partial<StrategyState> = {}) => ({ getStrategy: vi.fn().mockResolvedValue(state({ auto_approve: true, ...over })) });

    it("кнопки согласования нет, сказано, что план согласуем сами", async () => {
      show(auto());
      expect((await screen.findByTestId("auto-approve")).textContent).toContain("План согласуем сами");
      expect(screen.queryByRole("button", { name: "Согласовать план месяца" })).toBeNull();
      expect(document.body.textContent).not.toMatch(/Согласуйте план кнопкой/);
      expect(screen.getAllByRole("button", { name: "Отклонить" }).length).toBeGreaterThan(0); // лишнюю тему по-прежнему можно убрать
    });

    it("собирать план клиенту не предлагаем, сотруднику да", async () => {
      show(auto({ strategy: null }));
      await screen.findByText(/Соберем ее сами, когда будут готовы темы/);
      expect(document.body.textContent).not.toMatch(/Собрать стратегию|Собрать заново/);
      document.body.innerHTML = "";
      show(auto({ strategy: null }), "owner", "admin");
      expect(await screen.findByRole("button", { name: "Собрать стратегию" })).toBeTruthy();
      expect(document.body.textContent).toContain("Можно не ждать и нажать «Собрать стратегию».");
    });

    it("согласованная системой версия подписана, согласованная владельцем нет", async () => {
      const done = (approved_by_system: boolean) => ({ ...state().strategy!, approved: true, approved_at: "2026-12-15T11:00:00Z", approved_by_system });
      show(auto({ strategy: done(true) }));
      expect(await screen.findByText(/согласован автоматически 15\.12\.2026/)).toBeTruthy();
      expect(screen.queryByTestId("auto-approve")).toBeNull();
      cleanup();
      show(auto({ strategy: done(false) }));
      expect(await screen.findByText(/согласован 15\.12\.2026/)).toBeTruthy();
    });

    it("устаревшая версия: согласовывать владельцу не предлагаем", async () => {
      show(auto({ stale: ["brief_changed"] }));
      expect((await screen.findByText(/План обновит команда Echo AI\./)).textContent).toContain("изменилась анкета компании");
      expect(document.body.textContent).not.toContain("Соберите");
      cleanup();
      // по устаревшему согласованному плану новые статьи не пишутся: молчать об этом нельзя
      show(auto({ stale: ["brief_changed"], strategy: { ...state().strategy!, approved: true, approved_at: "2026-12-15T11:00:00Z", approved_by_system: true } }));
      await screen.findByText(/согласован автоматически/);
      expect(screen.getByText(/изменилась анкета компании\. План обновит команда Echo AI\./)).toBeTruthy();
      expect(screen.queryByTestId("auto-approve")).toBeNull();
      cleanup();
      show(auto({ stale: ["brief_changed"] }), "owner", "admin");
      expect((await screen.findByText(/изменилась анкета компании/)).textContent).toContain("Соберите стратегию заново");
    });

    it("владелец берет согласование на себя: режим уходит на сервер, появляется кнопка", async () => {
      const setStrategyApprovalMode = vi.fn().mockResolvedValue(state({ auto_approve: false }));
      show({ ...auto(), setStrategyApprovalMode });
      const box = await screen.findByRole<HTMLInputElement>("checkbox", { name: /Согласовывать планы месяца автоматически/ });
      expect(box.checked).toBe(true);
      await userEvent.click(box);
      expect(setStrategyApprovalMode).toHaveBeenCalledWith(false);
      expect(await screen.findByRole("button", { name: "Согласовать план месяца" })).toBeTruthy();
      expect(screen.getByRole<HTMLInputElement>("checkbox", { name: /Согласовывать планы месяца автоматически/ }).checked).toBe(false);
    });

    it("участнику и при прежнем сервере выключателя нет", async () => {
      show(auto(), "member");
      expect(await screen.findByText(/Менять темы может только владелец/)).toBeTruthy();
      expect(screen.queryByRole("checkbox")).toBeNull();
      cleanup();
      show();
      expect(await screen.findByRole("button", { name: "Согласовать план месяца" })).toBeTruthy();
      expect(screen.queryByRole("checkbox")).toBeNull();
    });

    it("нормализация: режим только по явному ответу сервера", () => {
      expect(normalizeStrategy({ ...state(), auto_approve: true }).auto_approve).toBe(true);
      expect(normalizeStrategy({ ...state(), auto_approve: false }).auto_approve).toBe(false);
      expect(normalizeStrategy(state()).auto_approve).toBeUndefined();
      expect(normalizeStrategy({ ...state(), strategy: { ...state().strategy!, approved_by_system: true } }).strategy?.approved_by_system).toBe(true);
    });
  });

  it("согласованный план: ждет передачи в подготовку статей, без обещания, что статьи уже пишутся", async () => {
    const base = state();
    show({ getStrategy: vi.fn().mockResolvedValue({ ...base, strategy: { ...base.strategy!, approved: true, approved_at: "2026-12-15T11:00:00Z", generation: { state: "waiting", handed_at: null } } }) });
    const note = await screen.findByText(/ждет передачи в подготовку/);
    expect(note.textContent).toMatch(/Статьи пока не пишутся/);
    expect(note.textContent).not.toMatch(/готовятся статьи|не заполнены|Она не пройдет/);
    expect(screen.queryByRole("button", { name: "Согласовать план месяца" })).toBeNull();
  });

  it("план передан: одна строка о согласовании, без рассказа о дальнейшем", async () => {
    const base = state();
    show({ getStrategy: vi.fn().mockResolvedValue({ ...base, strategy: { ...base.strategy!, approved: true, approved_at: "2026-12-15T11:00:00Z", generation: { state: "handed", handed_at: "2026-12-16T09:00:00Z" } } }) });
    expect((await screen.findByText(/согласован 15\.12\.2026/)).textContent?.trim()).toBe("План согласован 15.12.2026.");
  });

  it("согласованный план без состояния передачи: только факт согласования, без обещаний", async () => {
    const base = state();
    show({ getStrategy: vi.fn().mockResolvedValue({ ...base, strategy: { ...base.strategy!, approved: true, approved_at: "2026-12-15T11:00:00Z", generation: null } }) });
    const note = await screen.findByText(/согласован 15\.12\.2026/);
    expect(note.textContent).not.toMatch(/ждет передачи|передан|ничего не нужно/);
  });

  it("нормализация: «передан» только по явному ответу, иначе ждет", () => {
    const raw = (g: unknown) => ({ ...state(), strategy: { ...state().strategy!, approved: true, generation: g } });
    expect(normalizeStrategy(raw({ state: "handed", handed_at: "2026-12-16T09:00:00Z" })).strategy?.generation?.state).toBe("handed");
    expect(normalizeStrategy(raw({ state: "что-то новое", handed_at: "2026-12-16T09:00:00Z" })).strategy?.generation).toEqual({ state: "waiting", handed_at: null });
    expect(normalizeStrategy(raw(undefined)).strategy?.generation).toBeNull();
  });

  it("участник только читает", async () => {
    show({}, "member");
    await screen.findByRole("list", { name: "План месяца" });
    await waitFor(() => expect(screen.getByText(/может только владелец проекта/)).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Отклонить" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Согласовать план месяца" })).toBeNull();
  });

  it.each(["scheduled", "paused", "setup", "awaiting_payment", "completed"] as const)("при состоянии %s показывает историю стратегии без новых действий", async (promotion) => {
    const owner = me("owner");
    const saved = state({ stale: ["brief_changed"] });
    saved.strategy!.plan = {
      items: [{ key: "калькулятор котл", stage: "review", date: "2026-12-17", date_kind: "plan", late: true, article_id: "a1", url: null }],
      schedule: { status: "ok", reason: null, basis: "preview", from: "2026-12-17", per_month: 4, window_days: 30, lead_days: 2 },
      reserve: [], swap: false,
    };
    const api = show({
      me: vi.fn().mockResolvedValue({ ...owner, projects: [{ id: "c", name: "Магазин", slug: "m", current: true, role: "owner", site_url: null, promotion }] }),
      getStrategy: vi.fn().mockResolvedValue(saved),
    });
    await screen.findByRole("list", { name: "План месяца" });
    expect(screen.getAllByText("Статья на согласовании")).toHaveLength(2); // в списке и у открытой темы
    expect(screen.getByRole("link", { name: "Открыть статью" }).getAttribute("href")).toBe("/articles/a1");
    expect(document.body.textContent).not.toMatch(/Соберите стратегию|Согласуйте план кнопкой|Лишнюю тему уберите|вашего решения|согласовать план сегодня/);
    expect(screen.queryByRole("button", { name: /Собрать стратегию|Собрать заново/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Согласовать план месяца" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Отклонить" })).toBeNull();
    expect(api.buildStrategy).not.toHaveBeenCalled();
  });

  it.each(["scheduled", "paused", "setup", "awaiting_payment", "completed"] as const)("при состоянии %s не обещает сборку отсутствующей стратегии", async (promotion) => {
    const owner = me("owner");
    const api = show({
      me: vi.fn().mockResolvedValue({ ...owner, projects: [{ id: "c", name: "Магазин", slug: "m", current: true, role: "owner", site_url: null, promotion }] }),
      getStrategy: vi.fn().mockResolvedValue(state({ strategy: null })),
    });
    expect(await screen.findByText({
      scheduled: /можно будет собрать после начала работ/, paused: /можно будет собрать после возобновления работ/,
      setup: /после подключения продвижения/, awaiting_payment: /Сборка стратегии пока недоступна/, completed: /За завершенный период/,
    }[promotion])).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Собрать стратегию" })).toBeNull();
    expect(api.buildStrategy).not.toHaveBeenCalled();
  });

  it("устаревшая версия: баннер с причиной, согласования нет", async () => {
    show({ getStrategy: vi.fn().mockResolvedValue(state({ stale: ["vetoes_changed", "brief_changed"] })) });
    expect(await screen.findByText(/вы отклонили, вернули или заменили тему, изменилась анкета компании/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Согласовать план месяца" })).toBeNull();
  });

  it("план пуст: причина словами, согласовывать нечего", async () => {
    show({ getStrategy: vi.fn().mockResolvedValue(state({}, [topic()], [])) });
    expect(await screen.findByText(/Плана нет: нет тарифа/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Согласовать план месяца" })).toBeNull();
  });

  it("анкета пуста: владельцу ссылка на «О компании», участнику кто заполняет (Лида, 18.12)", async () => {
    show();
    const b = await screen.findByTestId("brief-empty");
    expect(b.textContent).toContain("Анкета не заполнена");
    expect(within(b).getByRole("link").getAttribute("href")).toBe("/brief");
    cleanup();
    show({}, "member");
    expect((await screen.findByTestId("brief-empty")).textContent).toContain("Анкету заполняет владелец проекта");
    expect(within(screen.getByTestId("brief-empty")).queryByRole("link")).toBeNull();
  });

  it("анкета заполнена хоть одним полем: плашки нет", async () => {
    const st = state();
    st.strategy!.result.goals = { goal: { label: "Цель продвижения", value: "Заявки на котлы", reason: null }, regions: { label: "Регионы", value: null, reason: "в анкете не заполнено" } };
    show({ getStrategy: vi.fn().mockResolvedValue(st) });
    await screen.findByRole("list", { name: "План месяца" });
    expect(screen.queryByTestId("brief-empty")).toBeNull();
  });

  it("набор тем не загружен: кто готовит темы и что нужно сначала", async () => {
    const st = state({}, [topic()], []);
    st.strategy!.result.month_plan = { status: "no_data", reason: "набор тем еще не загружен", month_articles: 4, topics: [] };
    show({ getStrategy: vi.fn().mockResolvedValue(st) });
    expect(await screen.findByText(/Плана нет: набор тем еще не загружен\. Темы подбирает команда Echo AI.*Сначала нужна заполненная анкета\./)).toBeTruthy();
  });

  it("сайта нет: ссылка на «Подключения»", async () => {
    show({ getStrategy: vi.fn().mockResolvedValue({ ...state(), site: null, strategy: null }) });
    expect(await screen.findByText("Адрес сайта не указан")).toBeTruthy();
  });

  it("ошибка сборки показывается текстом", async () => {
    show({ buildStrategy: vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429)) });
    await userEvent.click(await screen.findByRole("button", { name: "Собрать заново" }));
    expect(await screen.findByText(/не больше 30 раз в сутки/)).toBeTruthy();
  });

  it("не показывает обещаний позиций и трафика", async () => {
    show();
    await screen.findByRole("list", { name: "План месяца" });
    const text = (document.body.textContent ?? "").toLowerCase();
    expect(text).not.toMatch(/гарантир|топ-?\d|рост трафика на/);
  });
});

describe("normalizeStrategy", () => {
  it("битые поля: неизвестное решение = нужна проверка, спрос не число = нет данных", () => {
    const s = normalizeStrategy({
      site: "https://x.ru",
      strategy: { version: 1, plan_sha: "a", result: { topics: [{ key: "k", query: "q", decision: "publish", priority: "top", demand: { count: "много" } }, 5] } },
    });
    const t = s.strategy?.result.topics ?? [];
    expect(t).toHaveLength(1);
    expect(t[0].decision).toBe("check");
    expect(t[0].priority).toBe("low");
    expect(t[0].demand).toBeNull();
    expect(s.strategy?.result.month_plan.status).toBe("no_data");
  });

  it("тексты: устаревание и ошибки", () => {
    expect(staleText(["site_changed", "x"])).toBe("сменился адрес сайта, изменились входные данные");
    expect(strategyErrorText(new ApiRequestError("stale", 409))).toContain("Соберите стратегию заново");
  });
});

describe("список страниц и решения Echo AI (Issue #624)", () => {
  it("пишет, сколько адресов карты сайта прочитано", async () => {
    const { pagesText, staleText, noDataText } = await import("./strategyModel");
    expect(pagesText({ status: "ok", checked: 431, index: null })).toBe("");
    expect(pagesText({ status: "partial", checked: 100, index: { complete: false, total: 431, read: 100, unreadable: 0, pending: 331, sitemap_state: "complete", running: false } })).toMatch(
      /прочитано 100 из 431, остальное прочитает следующий запуск плана/,
    );
    expect(pagesText({ status: "partial", checked: 100, index: { complete: false, total: 1300, read: 1300, unreadable: 0, pending: 0, sitemap_state: "complete", running: false, lost: 2, cut: true } })).toBe(
      "список страниц сайта неполный: прочитано 1300 из 1300, на прочитанных страницах видны не все ссылки, страниц больше, чем помещается в список",
    );
    expect(pagesText({ status: "none", checked: 0, index: null })).toBe("список страниц сайта не получен");
    expect(staleText(["reviews_changed", "index_changed"])).toBe("Echo AI принял решение по теме, дочитан список страниц сайта");
    expect(noDataText("google_not_connected")).toBe("Google не подключен");
  });
});

describe("похожая страница без находки (E2E #558)", () => {
  it("«не нашли» только при полном списке страниц, иначе нет данных", () => {
    expect(nearestMissingText({ status: "ok", checked: 12 })).toBe("не нашли");
    expect(nearestMissingText({ status: "partial", checked: 5 })).toBe("не нашли среди прочитанных");
    expect(nearestMissingText({ status: "partial", checked: 0 })).toBe("нет данных: страницы сайта еще не прочитаны");
    expect(nearestMissingText({ status: "none", checked: 0 })).toBe("нет данных: список страниц не получен");
    expect(nearestMissingText(undefined)).toBe("нет данных: список страниц не получен");
  });

  const cell = async (pages: { status: string; checked: number; index: null }) => {
    const s = state();
    s.strategy!.result.pages = pages;
    show({ getStrategy: vi.fn().mockResolvedValue(s) });
    await screen.findByRole("list", { name: "План месяца" });
    const row = document.querySelector('table[aria-label^="Кластер"] [data-topic="калькулятор котл"]') as HTMLElement;
    return row.querySelectorAll("td")[2].textContent;
  };

  it.each([
    [{ status: "ok", checked: 12, index: null }, "не нашли"],
    [{ status: "partial", checked: 3, index: null }, "не нашли среди прочитанных"],
    [{ status: "partial", checked: 0, index: null }, "нет данных: страницы сайта еще не прочитаны"],
    [{ status: "none", checked: 0, index: null }, "нет данных: список страниц не получен"],
  ])("экран передает состояние списка страниц в ячейку темы: %o", async (pages, text) => {
    expect(await cell(pages)).toBe(text);
  });
});
