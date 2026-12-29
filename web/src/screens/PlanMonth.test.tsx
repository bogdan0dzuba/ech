import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { normalizeStrategy } from "../api/client";
import { ApiProvider } from "../api/context";
import { createMockApi } from "../api/mock";
import type { Api, Me, StrategyPlanItem, StrategyPlanView, StrategyState, StrategyTopic } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { scheduleText, STAGE } from "./planMonthModel";
import Strategy from "./Strategy";

const topic = (key: string, query: string, over: Partial<StrategyTopic> = {}): StrategyTopic => ({
  key,
  cluster: "Мебель",
  query,
  intent: "покупка",
  intent_text: "Купить или заказать",
  asset: "таблица размеров",
  reason_external: null,
  demand: null,
  nearest: null,
  decision: "new",
  decision_reason: "своей страницы под этот запрос не нашли",
  priority: "high",
  reasons: ["спрос: нет данных", "связана с услугами из анкеты"],
  vetoed_now: null,
  page_check: "ok",
  pages_checked: 12,
  ...over,
});

const item = (key: string, over: Partial<StrategyPlanItem> = {}): StrategyPlanItem => ({
  key,
  stage: "topic",
  date: "2027-01-10",
  date_kind: "plan",
  late: false,
  article_id: null,
  url: null,
  ...over,
});

const planView = (over: Partial<StrategyPlanView> = {}): StrategyPlanView => ({
  schedule: { status: "ok", reason: null, basis: "preview", from: "2027-01-10", per_month: 30, window_days: 31, lead_days: 7 },
  items: [item("a"), item("b", { date: "2027-01-11" })],
  reserve: ["c", "d"],
  swap: true,
  ...over,
});

const state = (over: Partial<StrategyState> = {}, plan: StrategyPlanView | null = planView(), approved = false): StrategyState => {
  const topics = [topic("a", "кухонный уголок"), topic("b", "шкаф купе на заказ"), topic("c", "диван угловой"), topic("d", "кровать с матрасом", { intent_text: "Сравнить и выбрать" })];
  return {
    site: "https://shop.ru",
    strategy: {
      version: 2,
      built_at: "2026-12-15T10:00:00Z",
      plan_sha: "abc",
      approved,
      approved_at: approved ? "2026-12-16T10:00:00Z" : null,
      plan,
      result: {
        built_at: "2026-12-15T10:00:00Z",
        site_url: "https://shop.ru",
        goals: { services: { label: "Услуги и товары", value: "Диваны, кровати и шкафы", reason: null } },
        state: [],
        site_actions: { status: "no_data", reason: "plan_missing", built_at: null, items: [] },
        pages: { status: "ok", checked: 12, index: null },
        clusters: [{ name: "Мебель", priority: "high", topics: topics.map((t) => t.key), admitted: 4, reason: "допущено тем: 4 из 4" }],
        topics,
        month_plan: { status: "ok", reason: null, month_articles: 2, topics: ["a", "b"] },
        topic_set: { source: "manual", generator: null, imported_at: "2026-12-15T09:00:00Z", count: 4, brief_match: true },
        note: "Стратегия не обещает ни позиций, ни трафика.",
      },
    },
    versions: [{ version: 2, built_at: "2026-12-15T10:00:00Z", approved_at: null }],
    topic_set: { source: "manual", count: 4, imported_at: "2026-12-15T09:00:00Z" },
    vetoes: [],
    stale: [],
    builds_left: 28,
    ...over,
  };
};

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
  const api = {
    me: vi.fn().mockResolvedValue(me(role)),
    getStrategy: vi.fn().mockResolvedValue(state()),
    getArticle: vi.fn(() => new Promise(() => undefined)),
    buildStrategy: vi.fn().mockResolvedValue(state()),
    rejectStrategyTopic: vi.fn().mockResolvedValue(state()),
    restoreStrategyTopic: vi.fn().mockResolvedValue(state()),
    approveStrategy: vi.fn().mockResolvedValue(state()),
    noteStrategyTopic: vi.fn().mockResolvedValue(state()),
    swapStrategyTopic: vi.fn().mockResolvedValue(state({ stale: ["vetoes_changed"] })),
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

const row = (key: string) => document.querySelector(`.plan-list [data-topic="${key}"]`) as HTMLElement;
/** Открывает тему в списке и отдает правую часть. */
const open = (key: string) => {
  fireEvent.click(within(row(key)).getByRole("button"));
  return screen.getByTestId("plan-topic");
};

describe("План месяца клиента", () => {
  it("тема, польза статьи и плановая дата в строке, основания темы под нажатием", async () => {
    show();
    await screen.findByRole("list", { name: "План месяца" });
    const a = open("a");
    expect(within(a).getByRole("heading", { name: "кухонный уголок" })).toBeTruthy();
    expect(within(a).getByText("таблица размеров").closest("details")).toBeNull();
    const why = within(a).getByText("Почему эта тема").closest("details") as HTMLDetailsElement;
    expect(why.open).toBe(false);
    expect(why.textContent).toContain("связана с услугами из анкеты");
    expect(a.textContent).toContain("10.01.2027");
    expect(a.textContent).toContain("по графику");
    expect(row("b").textContent).toContain("11.01.2027");
  });

  it("замена называет последствие: выбранная тема войдет в план после согласования нового плана", async () => {
    const user = userEvent.setup();
    show();
    await screen.findByRole("list", { name: "План месяца" });
    await user.click(within(open("b")).getByRole("button", { name: "Заменить" }));
    expect((await screen.findByTestId("swap-panel")).textContent).toContain("войдет в него только после того, как вы согласуете новый план");
  });

  it("несогласованный план: даты названы ориентиром, а не обещанием", async () => {
    show();
    const text = (await screen.findByTestId("plan-schedule")).textContent ?? "";
    expect(text).toContain("Даты ориентировочные: так будет, если согласовать план сегодня");
  });

  it("согласованный план: пояснения о датах нет, заменить тему нельзя", async () => {
    const plan = planView({ schedule: { status: "ok", reason: null, basis: "approved", from: "2027-01-10", per_month: 12, window_days: 31, lead_days: 7 }, swap: false });
    show({ getStrategy: vi.fn().mockResolvedValue(state({}, plan, true)) });
    await screen.findByRole("list", { name: "План месяца" });
    expect(screen.queryByTestId("plan-schedule")).toBeNull();
    expect(row("a").textContent).toContain("по графику");
    expect(screen.queryByRole("button", { name: "Заменить" })).toBeNull();
  });

  it("нет блока дат от сервера: «нет данных» вместо придуманных дат", async () => {
    show({ getStrategy: vi.fn().mockResolvedValue(state({}, null)) });
    await screen.findByRole("list", { name: "План месяца" });
    expect(row("a").textContent).toContain("нет данных");
    expect(screen.queryByTestId("plan-schedule")).toBeNull();
    expect(screen.queryByRole("button", { name: "Заменить" })).toBeNull();
  });

  it("готовая статья ждет решения клиента: план говорит об этом прямо", async () => {
    const items = [item("a", { stage: "review", article_id: "art-1", needs_client: true }), item("b")];
    show({ getStrategy: vi.fn().mockResolvedValue(state({}, planView({ items, swap: false }), true)) });
    await screen.findByRole("list", { name: "План месяца" });
    expect(row("a").textContent).toContain("Статья готова и ждет согласования");
  });

  it("путь темы: от темы до опубликованной страницы со ссылками", async () => {
    const items = [
      item("a", { stage: "published", date: "2027-01-12", date_kind: "published", article_id: "art-1", url: "https://shop.ru/kuhonnyj-ugolok" }),
      item("b", { stage: "review", date: "2027-01-20", date_kind: "article", article_id: "art-2" }),
    ];
    show({ getStrategy: vi.fn().mockResolvedValue(state({}, planView({ items, swap: false }), true)) });
    await screen.findByRole("list", { name: "План месяца" });
    expect(row("a").textContent).toContain("вышла");
    const a = open("a");
    expect(a.textContent).toContain("вышла");
    expect(a.textContent).not.toContain("Страница опубликована"); // «вышла» уже сказано у даты
    expect(within(a).queryByRole("button", { name: /Отклонить|Комментарий/ })).toBeNull(); // тему вышедшей статьи не отклонить
    expect(within(a).getByRole("link", { name: "Страница на сайте" }).getAttribute("href")).toBe("https://shop.ru/kuhonnyj-ugolok");
    expect(within(a).getByRole("link", { name: "Статья" }).getAttribute("href")).toBe("/articles/art-1");
    const b = open("b");
    expect(b.textContent).toContain("Статья готова");
    expect(within(b).getByRole("link", { name: "Открыть статью" }).getAttribute("href")).toBe("/articles/art-2");
  });

  it("страница не по https не становится ссылкой", async () => {
    const items = [item("a", { stage: "published", article_id: "art-1", url: "javascript:alert(1)" }), item("b")];
    show({ getStrategy: vi.fn().mockResolvedValue(state({}, planView({ items }), true)) });
    await screen.findByRole("list", { name: "План месяца" });
    expect(within(open("a")).queryByRole("link", { name: "Страница на сайте" })).toBeNull();
  });

  it("комментарий: сохраняется без отклонения, текст виден в строке", async () => {
    const user = userEvent.setup();
    const saved = state();
    saved.strategy!.result.topics[0].note = { text: "Упомяните доставку", at: "2026-12-15T11:00:00Z" };
    const api = show({ noteStrategyTopic: vi.fn().mockResolvedValue(saved) });
    await screen.findByRole("list", { name: "План месяца" });
    await user.click(within(open("a")).getByRole("button", { name: "Комментарий" }));
    const panel = await screen.findByTestId("note-panel");
    expect(panel.textContent).toContain("Комментарий не отклоняет тему и не меняет план");
    await user.type(within(panel).getByRole("textbox"), "Упомяните доставку");
    await user.click(within(panel).getByRole("button", { name: "Сохранить комментарий" }));
    await waitFor(() => expect(api.noteStrategyTopic).toHaveBeenCalledWith("a", "Упомяните доставку"));
    expect(api.rejectStrategyTopic).not.toHaveBeenCalled();
    expect((await screen.findByTestId("note")).textContent).toContain("Ваш комментарий: Упомяните доставку");
    expect(within(open("a")).getByRole("button", { name: "Изменить комментарий" })).toBeTruthy();
  });

  it("комментарий длиннее предела сохранить нельзя", async () => {
    const user = userEvent.setup();
    const api = show();
    await screen.findByRole("list", { name: "План месяца" });
    await user.click(within(open("a")).getByRole("button", { name: "Комментарий" }));
    const panel = await screen.findByTestId("note-panel");
    const box = within(panel).getByRole("textbox") as HTMLTextAreaElement;
    await user.click(box);
    await user.paste("я".repeat(1001));
    expect((within(panel).getByRole("button", { name: "Сохранить комментарий" }) as HTMLButtonElement).disabled).toBe(true);
    expect(panel.textContent).toContain("длиннее 1000 знаков");
    expect(api.noteStrategyTopic).not.toHaveBeenCalled();
  });

  it("замена темы: выбор из резерва, затем сразу новая сборка плана", async () => {
    const user = userEvent.setup();
    const rebuilt = state();
    const api = show({ buildStrategy: vi.fn().mockResolvedValue(rebuilt) });
    await screen.findByRole("list", { name: "План месяца" });
    await user.click(within(open("b")).getByRole("button", { name: "Заменить" }));
    const panel = await screen.findByTestId("swap-panel");
    const replace = within(panel).getByRole("button", { name: "Заменить тему" }) as HTMLButtonElement;
    expect(replace.disabled).toBe(true); // тема из резерва не выбрана
    await user.click(within(panel).getByRole("radio", { name: /кровать с матрасом/ }));
    await user.click(replace);
    await waitFor(() => expect(api.swapStrategyTopic).toHaveBeenCalledWith("b", "d"));
    await waitFor(() => expect(api.buildStrategy).toHaveBeenCalledTimes(1));
    expect(api.rejectStrategyTopic).not.toHaveBeenCalled();
  });

  it("не удалась новая сборка после замены: экран показывает актуальное устаревшее состояние", async () => {
    const user = userEvent.setup();
    const stale = state({ stale: ["vetoes_changed"] });
    const api = show({ buildStrategy: vi.fn().mockRejectedValue(new Error("rate")), getStrategy: vi.fn().mockResolvedValueOnce(state()).mockResolvedValue(stale) });
    await screen.findByRole("list", { name: "План месяца" });
    await user.click(within(open("a")).getByRole("button", { name: "Заменить" }));
    await user.click(await screen.findByRole("radio", { name: /диван угловой/ }));
    await user.click(screen.getByRole("button", { name: "Заменить тему" }));
    expect(await screen.findByText(/вы отклонили, вернули или заменили тему/)).toBeTruthy();
    expect(api.getStrategy).toHaveBeenCalledTimes(2);
  });

  it("выбранная вместо другой тема подписана", async () => {
    const st = state();
    st.strategy!.result.topics[1].pinned = { replaces: "шкаф купе на заказ" };
    show({ getStrategy: vi.fn().mockResolvedValue(st) });
    await screen.findByRole("list", { name: "План месяца" });
    expect(within(open("b")).getByTestId("pinned").textContent).toContain("вместо «шкаф купе на заказ»");
  });

  it("не владелец проекта: ни замены, ни комментария, ни отклонения; комментарий виден", async () => {
    const st = state();
    st.strategy!.result.topics[0].note = { text: "Про доставку", at: null };
    show({ getStrategy: vi.fn().mockResolvedValue(st) }, "member");
    await screen.findByRole("list", { name: "План месяца" });
    const a = open("a");
    expect(within(a).queryByRole("button", { name: /Отклонить|Комментарий|Заменить/ })).toBeNull();
    expect(within(a).getByTestId("note").textContent).toContain("Про доставку");
  });

  it("планы согласует система: замена не просит согласовать план", async () => {
    const user = userEvent.setup();
    show({ getStrategy: vi.fn().mockResolvedValue(state({ auto_approve: true }, planView(), true)) });
    await screen.findByRole("list", { name: "План месяца" });
    await user.click(within(open("b")).getByRole("button", { name: "Заменить" }));
    expect((await screen.findByTestId("swap-panel")).textContent).toContain("новый план будет согласован: это мы сделаем сами");
    cleanup();
    // по теме уже есть статья: замена дала бы статью сверх нее
    show({ getStrategy: vi.fn().mockResolvedValue(state({ auto_approve: true }, planView({ items: [item("a"), item("b", { stage: "review", article_id: "x" })] }), true)) });
    await screen.findByRole("list", { name: "План месяца" });
    expect(within(open("b")).queryByRole("button", { name: "Заменить" })).toBeNull();
    expect(within(open("a")).getByRole("button", { name: "Заменить" })).toBeTruthy();
  });

  it("отклоненная тема: «Вернуть» работает, как прежде", async () => {
    const user = userEvent.setup();
    const st = state();
    st.strategy!.result.topics[0].vetoed_now = { reason: "не продаем", at: null };
    const api = show({ getStrategy: vi.fn().mockResolvedValue(st) });
    await screen.findByRole("list", { name: "План месяца" });
    expect(row("a").textContent).toContain("Отклонена");
    expect(open("a").textContent).toContain("не продаем");
    await user.click(within(open("a")).getByRole("button", { name: "Вернуть" }));
    expect(api.restoreStrategyTopic).toHaveBeenCalledWith("a");
  });
});

describe("план месяца со статьями", () => {
  const Ready = ({ children }: { children: ReactNode }) => (useSession().state.status === "ready" ? <>{children}</> : null);
  const Where = () => <output data-testid="where">{useLocation().search}</output>;
  async function demo(over: (api: Api) => Partial<Api> = () => ({})) {
    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();
    const m = new Map<string, string>();
    const storage = { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v), removeItem: (k: string) => void m.delete(k) } as unknown as Storage;
    const base = createMockApi(storage, "?mock=connected&mock_posts=all&mock_plan=1&mock_login=1");
    const api: Api = { ...base, ...over(base) };
    render(<ApiProvider api={api}><SessionProvider><Ready><MemoryRouter initialEntries={["/strategy"]}><Where /><Strategy /></MemoryRouter></Ready></SessionProvider></ApiProvider>);
    await screen.findByRole("list", { name: "План месяца" });
    return api;
  }
  const first = "вентиляц расчет склад";

  it("в списке заголовок статьи и метки каналов словами, справа открыта статья, которая ждет клиента", async () => {
    await demo();
    expect(row(first).textContent).toContain("Расчет воздухообмена склада: таблица и пример");
    expect(row(first).textContent).toContain("Ждет «Утвердить»: Сайт");
    expect(row(first).textContent).toContain("Утверждать не нужно: Telegram и Дзен, ВКонтакте, Threads");
    const pane = screen.getByTestId("plan-topic");
    expect(await within(pane).findByRole("tab", { name: /^Telegram и Дзен/ })).toBeTruthy();
    expect(pane.textContent).toContain("Как посчитать воздухообмен");
    expect(within(pane).queryByRole("link", { name: "К списку" })).toBeNull(); // заголовок один, у плана
  });

  it("переделали и утвердили пост прямо в плане: метка меняется сама, открытая тема остается, хотя ждет уже другая", async () => {
    // клиент ждет и у второй темы, а у первой после «Утвердить» ничего не ждет
    const api = await demo();
    const real = api.getStrategy;
    api.getStrategy = async () => {
      const s = await real();
      for (const i of s.strategy!.plan!.items) {
        i.needs_client = i.key !== first;
        i.channels = i.channels?.map((c) => i.key === first && c.channel === "site" ? { ...c, state: "approved" } : c);
      }
      return s;
    };
    const pane = screen.getByTestId("plan-topic");
    await userEvent.click(await within(pane).findByRole("tab", { name: /^Telegram/ }));
    const panel = within(pane).getByRole("tabpanel");
    await userEvent.type(within(panel).getByLabelText("Что изменить?"), "Короче");
    await userEvent.click(within(panel).getByRole("button", { name: "Перегенерировать пост" }));
    await waitFor(() => expect(row(first).textContent).toContain("Ждет «Утвердить»: Telegram и Дзен"), { timeout: 3000 });
    expect(within(pane).getByRole("tab", { name: /^Telegram/ }).getAttribute("aria-selected")).toBe("true"); // место не потеряно
    await userEvent.click(within(panel).getByRole("button", { name: "Применить вариант" }));
    await waitFor(() => expect(row(first).textContent).toContain("Утверждено: Сайт, Telegram и Дзен"), { timeout: 3000 });
    expect(row(first).textContent).not.toContain("Ждет «Утвердить»");
    expect(within(row(first)).getByRole("button").getAttribute("aria-current")).toBe("true");
    expect(pane.textContent).toContain("Как посчитать воздухообмен");
  });

  it("другая тема: своя статья, канал сброшен, адрес запоминает выбор; на телефоне «К плану» возвращает список", async () => {
    await demo();
    await userEvent.click(await screen.findByRole("tab", { name: /^ВКонтакте/ }));
    const pane = open("обслуживан приточн установк");
    expect(new URLSearchParams(screen.getByTestId("where").textContent!).get("topic")).toBe("обслуживан приточн установк");
    expect(screen.getByTestId("where").textContent).not.toContain("channel");
    expect(within(pane).getByRole("heading", { name: /Как проверить вентиляцию склада/ })).toBeTruthy();
    expect((await within(pane).findByRole("tab", { name: /^Сайт/ })).getAttribute("aria-selected")).toBe("true");
    const split = document.querySelector(".plan-split") as HTMLElement;
    expect(split.dataset.open).toBe("1");
    await userEvent.click(within(pane).getByRole("button", { name: "← К плану" }));
    expect(split.dataset.open).toBe("0");
  });

  it("тихое обновление меток не вытесняет ответ действия и не показывает ошибку", async () => {
    let slow: ((s: StrategyState) => void) | null = null, calls = 0;
    const api = await demo((base) => ({ getStrategy: () => (++calls === 1 ? base.getStrategy() : new Promise((r) => { slow = r; })) }));
    const old = await api.rejectStrategyTopic("нет", "").then(() => api.restoreStrategyTopic("нет"));
    const pane = screen.getByTestId("plan-topic");
    await userEvent.click(await within(pane).findByRole("button", { name: "Утвердить" }));
    await waitFor(() => expect(slow).not.toBeNull(), { timeout: 3000 });
    await userEvent.click(within(pane).getByRole("button", { name: "Отклонить тему" }));
    await waitFor(() => expect(row(first).dataset.vetoed).toBe("1"), { timeout: 3000 });
    await act(async () => slow!(old));
    expect(row(first).dataset.vetoed).toBe("1");
  });
});

describe("normalizeStrategy: план месяца", () => {
  const raw = (plan: unknown, note: unknown = undefined) => {
    const st = JSON.parse(JSON.stringify(state())) as Record<string, unknown>;
    const s = st.strategy as Record<string, unknown>;
    s.plan = plan;
    ((s.result as Record<string, unknown>).topics as Record<string, unknown>[])[0].note = note;
    return st;
  };

  it("берет даты, этапы и резерв; неизвестный этап и битую дату не придумывает", () => {
    const n = normalizeStrategy(
      raw({
        schedule: { status: "ok", basis: "approved", from: "2027-01-10", per_month: 30, window_days: 31, lead_days: 7 },
        items: [
          { key: "a", stage: "review", date: "2027-01-10", date_kind: "article", late: true, article_id: "x", url: null, needs_client: true, title: "Уголок", channels: [{ channel: "tg", state: "waits", to_dzen: true }, { channel: "vk", state: "wat" }, 7] },
          { key: "b", stage: "teleported", date: "2027-01-11", date_kind: "plan" },
          { key: "c", stage: "queued", date: "2027-01-12", date_kind: "wat" },
          "мусор",
        ],
        reserve: ["d", 5],
        swap: true,
      }, { text: "Про доставку", at: "2026-12-15T11:00:00Z" }),
    );
    const plan = n.strategy!.plan!;
    expect(plan.items.map((i) => i.key)).toEqual(["a", "c"]);
    expect(plan.items[0]).toMatchObject({ stage: "review", date: "2027-01-10", date_kind: "article", late: true, article_id: "x", needs_client: true, title: "Уголок", channels: [{ channel: "tg", state: "waits", to_dzen: true }] });
    expect(plan.items[1]).toMatchObject({ needs_client: false, title: null, channels: [] });
    expect(plan.items[1].date).toBeNull(); // вид даты неизвестен: дату не показываем
    expect(plan.reserve).toEqual(["d"]);
    expect(plan.swap).toBe(true);
    expect(n.strategy!.result.topics[0].note).toEqual({ text: "Про доставку", at: "2026-12-15T11:00:00Z" });
  });

  it("нет блока плана или он не объект: null; пустой комментарий: null", () => {
    expect(normalizeStrategy(raw(undefined)).strategy!.plan).toBeNull();
    expect(normalizeStrategy(raw("x")).strategy!.plan).toBeNull();
    expect(normalizeStrategy(raw(null, { text: "", at: null })).strategy!.result.topics[0].note).toBeNull();
  });
});

describe("тексты плана месяца", () => {
  it("график без плана: честная причина, без дат", () => {
    const txt = scheduleText({ status: "no_data", reason: "нет тарифа", basis: null, from: null, per_month: null, window_days: null, lead_days: null });
    expect(txt).toContain("пока не рассчитаны");
  });

  it("у каждого этапа есть текст", () => {
    for (const s of Object.values(STAGE)) expect(s.length).toBeGreaterThan(10);
  });
});
