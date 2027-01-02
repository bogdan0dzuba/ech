import userEvent from "@testing-library/user-event";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { normalizeAiPlaces } from "../api/aiInsights";
import { ApiProvider } from "../api/context";
import { normalizeAdminClients, normalizeClientCard } from "../api/client";
import { onProjectChanged } from "../api/events";
import { ApiRequestError, type Api } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { useTrackMoves } from "../screens/lastMove";
import { addedText } from "./clientAddModel";
import { asksText, lateInMoscow } from "./clients/ClientAsks";
import Clients from "./Clients";

const owner = { email: "owner@example.test", login_methods: ["email"], is_staff: false, members: 1 };
const item = (id: string, over = {}) => ({
  id,
  name: `Клиент ${id}`,
  slug: `c-0000000${id}`,
  slug_locked: null,
  site_url: "https://a.ru",
  created_at: "2026-12-01T00:00:00Z",
  last_login_at: null,
  yandex: null,
  publishing_paused: null,
  baseline: { state: "sealed", waiting: 0 },
  owner,
  last_activity_at: null,
  plan: null,
  stage: "site_added",
  sources: { metrika: "off", webmaster: "off", gsc: "off", ga4: "off" },
  publish: null,
  problem: false,
  ...over,
});
const counts = { registered: 0, site_added: 0, connecting: 0, analytics_connected: 0, problem: 0, no_email: 0, views: { all: 1, mine: 0, stalls: 0, wait: 0, tests: 0 } };
const list = (items: unknown[], over = {}) => ({ total: items.length, with_site: items.length, yandex_connected: 0, matched: items.length, counts, can_rename_slug: false, items, ...over });
const card = (row: ReturnType<typeof item>, over = {}) => ({
  id: row.id,
  name: row.name,
  slug: row.slug,
  created_at: row.created_at,
  site: row.site_url ? { url: row.site_url, engine: "other", blog_place: null } : null,
  owner: row.owner && { ...row.owner, yandex_login: null, disabled: false, last_login_at: null, last_activity_at: null },
  plan: null,
  stage: row.stage,
  sources: ["metrika", "webmaster", "gsc", "ga4"].map((k) => ({ key: k, state: (row.sources as Record<string, string>)[k], reason: null, parts: [] })),
  publish: null,
  problems: [],
  next_action: { code: "connect_yandex", who: "client" },
  next_publish: { code: "publish_action_required", who: "client", reason: null },
  row,
  can_rename_slug: false,
  ...over,
});
// блок «Заявки на удаление данных» (Issue #195) живет в той же странице: пустой список, чтобы не мешать остальным проверкам
const noDeletions = {
  listAttention: vi.fn().mockResolvedValue({ publications: [], articles: [], files: [], formats: [], limit: 200 }),
  getReceiptsWaiting: vi.fn().mockResolvedValue({ total: 0, read_failed: false }),
  listClientInvites: vi.fn().mockResolvedValue({ items: [] }),
  listProjects: vi.fn().mockResolvedValue({ limit: 10, projects: [] }),
  getClientForm: vi.fn().mockResolvedValue({ me: "u", signup_closed: false, staff: [] }),
  findClientBySite: vi.fn().mockResolvedValue({ client_id: null }),
  getReceipts: vi.fn().mockRejectedValue(new ApiRequestError("account_not_chosen", 409)),
  getPaymentClient: vi.fn().mockRejectedValue(new ApiRequestError("not_found", 404)),
  getClientOverview: vi.fn(() => new Promise(() => {})),
  sitesOverview: vi.fn().mockResolvedValue([]),
  teamSetting: vi.fn().mockResolvedValue({ project_id: null }),
  listDeletionRequests: vi.fn().mockResolvedValue({ counts: { new: 0, approved: 0, done: 0, declined: 0, withdrawn: 0 }, response_working_days: 10, can_decide: false, items: [] }),
};
/** Как в приложении: админка рисуется, когда вход уже известен. */
function Screen() {
  return useSession().state.status === "ready" ? <Clients /> : null;
}
function Where() {
  const l = useLocation();
  return <span data-testid="where">{l.pathname + l.search + l.hash}</span>;
}
/** Помощник с одним разделом «Клиенты»: ни оплаты, ни назначения тарифа. */
const helper = { user: { id: "u", display_name: "Помощник", yandex_login: "helper", email: null, yandex_linked: true }, client: { id: "a", name: "К", slug: "k" }, platform_role: "admin", membership_role: "owner", admin_sections: ["clients"], connections: [], site: null };
const mount = (api: Record<string, unknown>, path = "/admin/clients") =>
  render(
    <ApiProvider api={{ ...noDeletions, me: vi.fn().mockResolvedValue(helper), ...api } as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Where />
          <Routes>
            <Route path="/admin/clients/*" element={<Screen />} />
            <Route path="*" element={null} />
          </Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
const openCard = (row: ReturnType<typeof item>, extra: Record<string, unknown> = {}, over = {}) =>
  mount({ getClientOverview: vi.fn().mockResolvedValue(card(row, over)), ...extra }, `/admin/clients/${row.id}`);

it("после удаления источника позволяет только отменить переход из целевой карточки", async () => {
  const row = item("target", { domain_move: "pending", site_url: null, owner: null, stage: "registered" });
  const me = {
    user: { id: "u", display_name: "И", yandex_login: "i", email: null, yandex_linked: true },
    client: { id: "c", name: "К", slug: "k" }, platform_role: "admin",
    membership_role: "owner", admin_sections: ["clients", "finance"], connections: [], site: null,
  };
  const pending = { id: row.id, url: "" };
  const getDomainMove = vi.fn().mockResolvedValue({ available: false, pending });
  const cancelDomainMove = vi.fn().mockResolvedValue(pending);
  const activateDomainMove = vi.fn();
  render(
    <ApiProvider api={{ ...noDeletions, me: vi.fn().mockResolvedValue(me),
      getClientOverview: vi.fn().mockResolvedValue(card(row)), listPaymentClients: vi.fn().mockResolvedValue({ total: 0, items: [] }),
      getDomainMove, cancelDomainMove, activateDomainMove } as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={["/admin/clients/target"]}>
          <Routes><Route path="/admin/clients/*" element={<Screen />} /></Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Проверить переход" }));
  expect(getDomainMove).toHaveBeenCalledWith(row.id);
  expect(screen.queryByRole("button", { name: "Выдать доступ" })).toBeNull();
  expect(screen.queryByRole("link", { name: /Запишите фактическую оплату/ })).toBeNull();
  expect(screen.queryByRole("link", { name: /Назначьте тариф/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Отменить подготовку" }));
  expect(cancelDomainMove).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Подтвердить отмену" }));
  await screen.findByText(/Подготовка отменена/);
  expect(cancelDomainMove).toHaveBeenCalledWith(row.id, {
    expected_url: "", project_id: row.id, url: "", confirmed: true,
  });
  expect(activateDomainMove).not.toHaveBeenCalled();
});

/** Сводка сайта, как ее отдает сервер вместе со строкой. */
const summary = (id: string, over = {}) => ({ id, group: "run", next: { code: "ok" }, services: { yandex: "on", google: "off", site: "on", telegram: "off", vk: "off" }, package: null, visits: null, report: { sent_at: null, problem: null, auto: true, connected: true }, ...over });
const project = (id: string, over = {}) => ({ id, name: id, slug: id, role: "owner", site_url: `https://${id}.example`, current: false, ...over });
const dup = (id: string, over = {}) => ({ id, name: `Клиент ${id}`, slug: `c-${id}`, created_at: "2026-12-09T00:00:00Z", owner: { login_methods: ["yandex"], is_staff: true, email_state: "no_email", members: 1, last_activity_at: null }, stage: "connecting", sources: { metrika: "problem", webmaster: "ok", gsc: "ok", ga4: "off" }, publish: "action_required", plan: null, history_days: 90, articles: 0, published: 0, brief: true, site_off: false, ...over });
const line = async (site: string) => within(await screen.findByRole("article", { name: `Сайт ${site}` }));
/** Строка с раскрытым «Еще». */
const more = async (site: string) => {
  const box = await line(site);
  fireEvent.click(box.getByRole("button", { name: `Еще ${site}` }));
  return box;
};

describe("Клиенты: список", () => {
  it("раздел открывается списком всех клиентов: имя ведет в карточку, рядом шаг, тариф, визиты и кто ведет, владелец под «Еще»", async () => {
    const row = item("1", { name: "Вентпром", site_url: "https://www.vent.ru/", owner: { ...owner, name: "Анна" },
      summary: summary("1", { group: "act", next: { code: "ask_access" }, package: { title: "Старт", ends_on: "2027-03-01", days_left: 60, kind: "paid" }, visits: { count: 1240, previous: 1000, week_start: "2026-12-14" } }) });
    const listClients = vi.fn().mockResolvedValue(list([row]));
    mount({ listClients });
    const box = await line("vent.ru");
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Клиенты");
    expect(listClients).toHaveBeenCalledWith(expect.objectContaining({ view: "all", sort: "created", dir: "desc" }));
    expect(box.getByRole("link", { name: "vent.ru" }).getAttribute("href")).toBe("/admin/clients/1");
    expect(box.getByRole("link", { name: "Карточка клиента: Вентпром" }).getAttribute("href")).toBe("/admin/clients/1");
    expect(box.getByText("owner@example.test")).toBeTruthy(); // ведет сам клиент: его почта
    expect(box.getByText("Нет доступа к Яндексу")).toBeTruthy();
    expect(box.getByText("Старт")).toBeTruthy();
    expect(box.getByText(/^1\s240$/)).toBeTruthy();
    await more("vent.ru");
    expect(box.getByText("Владелец: Анна, owner@example.test")).toBeTruthy();
    // сайт не открыт сотруднику: действий внутри чужого кабинета нет
    expect(box.queryByRole("button", { name: "Запросить доступы" })).toBeNull();
    expect(box.queryByRole("button", { name: /^Кабинет/ })).toBeNull();
    expect(box.queryByRole("button", { name: /^Подключения/ })).toBeNull();
  });

  it("отбор из «Состояния движка»: причина названа, уходит на сервер и снимается кнопкой «Сбросить»", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1", { name: "Вентпром", site_url: "https://vent.ru/" })]));
    mount({ me: vi.fn().mockResolvedValue({ ...helper, platform_role: "super_admin" }), listClients }, "/admin/clients?reason=google");
    await line("vent.ru");
    expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ reason: "google" }));
    expect(screen.getByText(/^Нужно переподключить Google\./)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Сбросить" }));
    await waitFor(() => expect(listClients.mock.lastCall![0]).not.toHaveProperty("reason"));
    expect(screen.getByTestId("where").textContent).toBe("/admin/clients");
  });

  it("отбор по причине подсказывает про архивные проекты и открывает их", async () => {
    const found = list([item("1", { site_url: "https://vent.ru/" })]);
    const listClients = vi.fn().mockResolvedValue({ ...found, counts: { ...found.counts, views: { ...found.counts.views, archive: 2 } } });
    mount({ me: vi.fn().mockResolvedValue({ ...helper, platform_role: "super_admin" }), listClients }, "/admin/clients?reason=yandex");
    await line("vent.ru");
    await userEvent.click(screen.getByRole("button", { name: "Еще в архиве: 2" }));
    await waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ reason: "yandex", view: "archive" })));
  });

  it.each([["/admin/clients?reason=google", "admin"], ["/admin/clients?reason=чужое", "super_admin"]])("отбор %s для роли %s не действует", async (path, role) => {
    const listClients = vi.fn().mockResolvedValue(list([item("1", { site_url: "https://vent.ru/" })]));
    mount({ me: vi.fn().mockResolvedValue({ ...helper, platform_role: role }), listClients }, path);
    await line("vent.ru");
    expect(listClients.mock.lastCall![0]).not.toHaveProperty("reason");
  });

  it("свой сайт ведут прямо из строки: шаг, кабинет, отчет и группа Telegram, подключения", async () => {
    const siteReport = vi.fn().mockResolvedValue({ week_start: "2026-12-14", week_end: "2026-12-20", waiting: null, bot: true, lines: ["Визиты: 5"], chats: [] });
    const connectReportGroup = vi.fn().mockResolvedValue({ id: "k1", link: "https://t.me/bot?startgroup=k", expires_at: "2026-12-24T13:00:00Z" });
    const selectProject = vi.fn().mockResolvedValue(undefined);
    const listClients = vi.fn().mockResolvedValue(list([item("own", { site_url: "https://own.example", owner: { ...owner, is_staff: true }, summary: summary("own", { report: { sent_at: null, problem: null, auto: false, connected: false } }) })]));
    mount({ me: vi.fn().mockResolvedValue({ ...helper, projects: [project("own")] }), listClients, siteReport, connectReportGroup, selectProject });
    const box = await line("own.example");
    expect(box.queryByText(/owner@example\.test/)).toBeNull(); // свой сайт: себя не подписываем
    expect(box.getByText("Вы")).toBeTruthy();
    expect(box.queryByRole("button", { name: /^Подключения/ })).toBeNull(); // в простом списке только шаг и «Еще»
    await more("own.example");
    fireEvent.click(box.getByRole("button", { name: "Группа Telegram для отчета own.example" }));
    const report = within(await screen.findByRole("region", { name: "Отчет own.example" }));
    fireEvent.click(await report.findByRole("button", { name: "Подключить группу" }));
    expect((await report.findByRole("link", { name: "Добавить бота в группу" })).getAttribute("href")).toContain("startgroup=k");
    expect(connectReportGroup).toHaveBeenCalledWith("own");
    // бота добавили в Telegram и вернулись: строка перечитана
    const before = listClients.mock.calls.length;
    fireEvent.focus(window);
    await waitFor(() => expect(listClients.mock.calls.length).toBe(before + 1));
    fireEvent.click((await line("own.example")).getByRole("button", { name: "Кабинет own.example" }));
    await waitFor(() => expect(selectProject).toHaveBeenLastCalledWith("own"));
  });

  it("пауза публикаций видна меткой, если шаг строки говорит о другом, и не повторяется дважды", async () => {
    const publishing_paused = { at: "2026-12-20T10:00:00Z", reason: "Отпуск", by: "client" };
    mount({ listClients: vi.fn().mockResolvedValue(list([
      item("1", { publishing_paused, summary: summary("1", { group: "act", next: { code: "publish_problem" } }) }),
      item("2", { site_url: "https://two.example", publishing_paused, summary: summary("2", { group: "stopped", next: { code: "paused", who: "team" } }) })])) });
    expect((await line("a.ru")).getByText("Публикации на паузе")).toBeTruthy();
    expect((await line("two.example")).queryByText("Публикации на паузе")).toBeNull();
    expect((await line("two.example")).getByText("Публикации приостановила команда Echo AI")).toBeTruthy();
  });

  it("нет визитов: у чужого клиента они в его кабинете, у своего сайта данных пока нет", async () => {
    mount({ me: vi.fn().mockResolvedValue({ ...helper, projects: [project("own")] }), listClients: vi.fn().mockResolvedValue(list([
      item("own", { site_url: "https://own.example", summary: summary("own") }), item("1", { summary: summary("1") })])) });
    expect((await line("own.example")).getByText("нет данных")).toBeTruthy();
    expect((await line("a.ru")).getByText("в кабинете клиента")).toBeTruthy();
  });

  it("свой сайт без Яндекса с включенным отчетом: группой отчета можно управлять", async () => {
    const off = { yandex: "off", google: "off", site: "off", telegram: "off", vk: "off" };
    mount({ me: vi.fn().mockResolvedValue({ ...helper, projects: [project("own")] }),
      listClients: vi.fn().mockResolvedValue(list([item("own", { site_url: "https://own.example", summary: summary("own", { services: off }) })])) });
    expect((await more("own.example")).getByRole("button", { name: "Недельный отчет own.example" })).toBeTruthy();
  });

  it("сайт коллеги: «Кабинет» открывает его кабинет", async () => {
    const selectProject = vi.fn().mockResolvedValue(project("led"));
    mount({ me: vi.fn().mockResolvedValue({ ...helper, projects: [project("led", { role: "team_viewer", lead: "Дарина" })] }), selectProject,
      listClients: vi.fn().mockResolvedValue(list([item("led", { site_url: "https://led.example", owner: { ...owner, is_staff: true, name: "Дарина" }, summary: summary("led") })])) });
    fireEvent.click((await line("led.example")).getByRole("button", { name: "Кабинет led.example" }));
    await waitFor(() => expect(selectProject).toHaveBeenCalledWith("led"));
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/overview"));
  });

  it("«Ведет» у клиента без подтвержденной почты: адрес из Яндекс ID или состояние почты словами", async () => {
    const none = { ...owner, email: null, email_state: "pending" as const };
    mount({ listClients: vi.fn().mockResolvedValue(list([item("1", { owner: none }),
      item("2", { site_url: "https://two.example", owner: { ...none, email_state: "yandex_only", yandex_email: "two@yandex.example" } })])) });
    expect((await line("a.ru")).getByText("Почта ждет подтверждения")).toBeTruthy();
    expect((await line("two.example")).getByText("two@yandex.example")).toBeTruthy();
  });

  it("нажатие по «Не заполнены сведения о компании» открывает их и в чужом кабинете на просмотр", async () => {
    for (const next of [{ code: "fill_company" }, { code: "ok" }]) {
      const gaps = next.code === "ok" ? [{ code: "fill_company", who: "me" }] : [];
      const selectProject = vi.fn().mockResolvedValue(project("led"));
      const view = mount({ me: vi.fn().mockResolvedValue({ ...helper, projects: [project("led", { role: "team_viewer", lead: "Дарина" })] }), selectProject,
        listClients: vi.fn().mockResolvedValue(list([item("led", { site_url: "https://led.example", owner: { ...owner, is_staff: true, name: "Дарина" }, summary: summary("led", { group: "act", next, gaps }) })])) });
      fireEvent.click((await line("led.example")).getByRole("button", { name: "Не заполнены сведения о компании" }));
      await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/brief"));
      expect(selectProject).toHaveBeenCalledWith("led");
      view.unmount();
    }
  });

  it("тариф назначают окном под строкой, список перечитывается; без «Финансов» тариф ведет в карточку", async () => {
    const plans = [{ id: "p1", title: "Старт", articles_per_month: 10, term_months: 3, price_minor: 1_000_000, active: true }];
    const none = { package: null, ends_on: null, months: [], totals: null, after_term: null, pipeline: null, reasons: [], previous: [], plans, client: { internal: false, status: null, status_changed_at: null } };
    const given = { ...none, ends_on: "2027-03-24", package: { id: "k", title: "Старт", articles_per_month: 10, term_months: 3, started_on: "2026-12-25", ends_on: "2027-03-24", opening_balance: 0, closed: false, closed_reason: null, plan_id: "p1", kind: "paid", price_minor: 1_000_000 } };
    const listClients = vi.fn().mockResolvedValue(list([item("1", { summary: summary("1") })]));
    const assignClientPackage = vi.fn().mockResolvedValue(given);
    const { unmount } = mount({ me: vi.fn().mockResolvedValue({ ...helper, admin_sections: ["clients", "finance"] }), listClients, getClientPackage: vi.fn().mockResolvedValue(none), assignClientPackage });
    fireEvent.click((await line("a.ru")).getByRole("button", { name: "Тариф a.ru: не назначен" }));
    fireEvent.click(await screen.findByRole("button", { name: "Назначить" }));
    expect(await screen.findByText(/^Тариф назначен\./)).toBeTruthy();
    expect(assignClientPackage).toHaveBeenCalledWith("1", expect.objectContaining({ plan_id: "p1" }));
    await waitFor(() => expect(listClients.mock.calls.length).toBeGreaterThan(1));
    unmount();
    mount({ listClients });
    expect((await line("a.ru")).getByRole("link", { name: "не назначен" }).getAttribute("href")).toBe("/admin/clients/1");
  });

  it("владелец без почты и клиент без людей названы разными словами", async () => {
    mount({ listClients: vi.fn().mockResolvedValue(list([
      item("2", { name: "Без почты", site_url: null, owner: { ...owner, email: null } }), item("3", { name: "Без людей", site_url: null, owner: null })])) });
    expect((await more("Без почты")).getByText("Владелец: Почта не указана")).toBeTruthy();
    expect((await line("Без почты")).getByText("сайт не указан")).toBeTruthy();
    expect((await more("Без людей")).getByText("Владелец: Владельца нет")).toBeTruthy();
  });

  it("сводка не посчиталась: строки на месте, об этом сказано, «Повторить» перечитывает", async () => {
    const listClients = vi.fn().mockResolvedValueOnce(list([item("1")])).mockResolvedValue(list([item("1", { summary: summary("1") })]));
    mount({ listClients });
    expect((await line("a.ru")).getByRole("link", { name: "a.ru" })).toBeTruthy();
    fireEvent.click(within(screen.getByText(/Не удалось узнать состояние сайтов/)).getByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(screen.queryByText(/Не удалось узнать состояние/)).toBeNull());
  });

  it("поиск уходит на сервер и в адрес; пустой результат с кнопкой сброса", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1")]));
    mount({ listClients });
    await line("a.ru");
    listClients.mockResolvedValue(list([], { total: 5, matched: 0 }));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: " vent " } });
    fireEvent.submit(screen.getByRole("search"));
    expect(await screen.findByText("Никого не нашли")).toBeTruthy();
    expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ q: "vent", offset: 0 }));
    expect(screen.getByTestId("where").textContent).toBe("/admin/clients?q=vent");
    listClients.mockResolvedValue(list([item("1")]));
    fireEvent.click(screen.getByRole("button", { name: "Сбросить поиск и фильтры" }));
    expect(await line("a.ru")).toBeTruthy();
    expect(screen.getByTestId("where").textContent).toBe("/admin/clients");
  });

  it("после Enter отложенный поиск не заменяет следующую навигацию", async () => {
    mount({ listClients: vi.fn().mockResolvedValue(list([item("1")])) });
    await line("a.ru");
    vi.useFakeTimers();
    try {
      fireEvent.change(screen.getByRole("searchbox"), { target: { value: "vent" } });
      await act(async () => { fireEvent.submit(screen.getByRole("search")); });
      expect(screen.getByTestId("where").textContent).toBe("/admin/clients?q=vent");
      await act(async () => {
        fireEvent.change(screen.getByLabelText("Сортировка"), { target: { value: "email:asc" } });
      });
      const address = screen.getByTestId("where");
      expect(address.textContent).toContain("sort=email%3Aasc");
      await act(async () => { await vi.advanceTimersByTimeAsync(500); });
      expect(address.textContent).toContain("sort=email%3Aasc");
      expect(address.textContent).toContain("q=vent");
    } finally {
      vi.useRealTimers();
    }
  });

  it("фильтры свернуты, их число видно на строке; этап, внимание, почта и сортировка уходят на сервер", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1")], { counts: { ...counts, site_added: 3, analytics_connected: 1, problem: 2, no_email: 4 } }));
    mount({ listClients });
    const more = (await screen.findByText("Фильтры")).closest("details")!;
    expect(more.open).toBe(false);
    fireEvent.click(more.querySelector("summary")!);
    const stage = await screen.findByRole("combobox", { name: "Этап аналитики" });
    expect(await within(stage).findByRole("option", { name: "Любой · 4" })).toBeTruthy(); // числа приходят с ответом сервера
    expect(within(stage).getByRole("option", { name: "Добавил сайт · 3" })).toBeTruthy();
    fireEvent.change(stage, { target: { value: "site_added" } });
    await vi.waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ stage: "site_added" })));
    fireEvent.click(screen.getByRole("checkbox", { name: "Нужно внимание · 2" }));
    await vi.waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ problem: true, stage: "site_added" })));
    fireEvent.click(screen.getByRole("checkbox", { name: "Без почты · 4" }));
    await vi.waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ noEmail: true })));
    fireEvent.change(screen.getByLabelText("Сортировка"), { target: { value: "email:asc" } });
    await vi.waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ sort: "email", dir: "asc" })));
    expect(screen.getByTestId("where").textContent).toContain("sort=email%3Aasc");
    expect(more.querySelector("summary")!.textContent).toBe("Фильтры 3");
    fireEvent.click(screen.getByRole("button", { name: "Сбросить" }));
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/admin/clients"));
  });

  it("сортировка по активности показывает, когда клиент был в кабинете", async () => {
    mount({ listClients: vi.fn().mockResolvedValue(list([item("1")])) }, "/admin/clients?sort=activity:desc");
    expect((await line("a.ru")).getByText("в кабинете: Еще не входил")).toBeTruthy();
  });

  it("неизвестный фильтр в адресе игнорируется, а не уходит на сервер", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1")]));
    mount({ listClients }, "/admin/clients?stage=bogus&sort=hack&page=-3&tab=bogus");
    await line("a.ru");
    expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ view: "all", stage: null, sort: "created", dir: "desc", offset: 0 }));
  });

  it("листает страницы по 50 и держит поиск", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1")], { total: 120, matched: 120 }));
    mount({ listClients }, "/admin/clients?q=a");
    fireEvent.click(await screen.findByText("Дальше"));
    await waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 50, q: "a" })));
  });

  it("страница за концом списка: открывается первая, а не «клиентов нет»", async () => {
    const listClients = vi.fn().mockImplementation(async ({ offset }) => (offset ? list([], { total: 2, matched: 2 }) : list([item("1")], { total: 2, matched: 2 })));
    mount({ listClients }, "/admin/clients?tab=stalls&page=1");
    expect(await line("a.ru")).toBeTruthy();
    expect(screen.getByTestId("where").textContent).toBe("/admin/clients?tab=stalls");
  });

  it("смена отбора начинает с первой страницы и своей сортировки", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1")], { total: 120, matched: 120 }));
    mount({ listClients }, "/admin/clients?page=1&sort=name:asc");
    await line("a.ru");
    fireEvent.click(screen.getByRole("button", { name: /^Что стоит/ }));
    await waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ view: "stalls", offset: 0, sort: "waiting" })));
  });

  it("закрытый раздел и сбой", async () => {
    const { unmount } = mount({ listClients: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) });
    expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
    unmount();
    const listClients = vi.fn().mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue(list([item("1")]));
    mount({ listClients });
    expect(await screen.findByText("Не удалось загрузить клиентов")).toBeTruthy();
    fireEvent.click(within(screen.getByText("Не удалось загрузить клиентов").closest(".state")!).getByRole("button", { name: "Повторить" }));
    expect(await line("a.ru")).toBeTruthy();
  });

  it("новый отбор не загрузился: прежние строки за него не выдаются, отборы и поиск остаются", async () => {
    const listClients = vi.fn().mockResolvedValueOnce(list([item("1")])).mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue(list([item("2", { site_url: "https://two.example" })]));
    mount({ listClients });
    await line("a.ru");
    fireEvent.click(screen.getByRole("button", { name: /^Что стоит/ }));
    expect(await screen.findByText("Не удалось загрузить клиентов")).toBeTruthy();
    expect(screen.queryByRole("article")).toBeNull();
    expect(screen.getByRole("searchbox")).toBeTruthy();
    fireEvent.click(within(screen.getByText("Не удалось загрузить клиентов").closest(".state")!).getByRole("button", { name: "Повторить" }));
    expect(await line("two.example")).toBeTruthy();
  });

  it("пустой список без фильтров: клиентов пока нет", async () => {
    mount({ listClients: vi.fn().mockResolvedValue(list([])) });
    expect(await screen.findByText(/^Клиентов пока нет\./)).toBeTruthy();
  });
});

describe("Клиенты: добавить клиента", () => {
  const listClients = vi.fn().mockResolvedValue(list([item("1")]));
  const seller = { ...helper, admin_sections: ["clients", "service_packages", "receipts", "leads"] };
  const plans = [{ id: "p1", title: "Старт", articles_per_month: 8, term_months: 3, price_minor: 1_500_000, active: true }];
  const seen = { articles_per_month: 8, term_months: 3, price_minor: 1_500_000 };
  const receipts = [{ id: "r1", day: "2026-12-26", amount_minor: 4_500_000, currency: "RUB", payer: "ООО Сад", purpose: "По счету 7" }];
  const staff = [{ id: "u", name: "Дарина" }, { id: "v", name: "Валерий" }];
  const sale = { id: "s1", host: "окна.рф", lead_at: "2026-12-20T10:00:00Z", revision: "7", owner_id: "v" };
  const form = (over = {}) => vi.fn().mockResolvedValue({ me: "u", signup_closed: false, staff, ...over });
  const added = { id: "n", name: "new.example", login: null, mail_status: null };
  const type = async (label: string | RegExp, value: string) => fireEvent.change(await screen.findByLabelText(label), { target: { value } });
  const value = (label: string) => (screen.getByLabelText(label) as HTMLInputElement).value;
  const box = () => within(screen.getByRole("region", { name: "Новый клиент" }));
  const send = () => fireEvent.click(box().getByRole("button", { name: "Добавить клиента" }));

  it("достаточно адреса: ведет тот, кто добавляет, и открывается карточка; тариф и оплату без права не предлагаем", async () => {
    const addClient = vi.fn().mockResolvedValue(added);
    mount({ listClients, getClientForm: form(), addClient });
    fireEvent.click(await screen.findByRole("button", { name: "Добавить клиента" }));
    await type("Адрес сайта", " new.example ");
    expect(value("Кто ведет")).toBe("u");
    expect(screen.queryByLabelText("Тариф")).toBeNull();
    expect(screen.getByText(/Тариф назначит сотрудник/)).toBeTruthy();
    send();
    await waitFor(() => expect(addClient).toHaveBeenCalledWith({ site: "new.example", lead_id: "u", invite: false }));
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/admin/clients/n"));
  });

  it("из заявки: ее сайт и ответственный, связь уходит с версией заявки; «Отмена» убирает из адреса и ее", async () => {
    const addClient = vi.fn().mockResolvedValue(added), getClientForm = form({ sale }), findClientBySite = vi.fn().mockResolvedValue({ client_id: null });
    const { unmount } = mount({ listClients, getClientForm, addClient, findClientBySite, me: vi.fn().mockResolvedValue(seller) }, "/admin/clients?add=1&sale=s1");
    expect(((await screen.findByLabelText("Адрес сайта")) as HTMLInputElement).value).toBe("окна.рф");
    expect(getClientForm).toHaveBeenCalledWith("s1");
    // эффект формы идет следом за отрисовкой: под нагрузкой поле видно раньше запроса
    await waitFor(() => expect(findClientBySite).toHaveBeenCalledWith("окна.рф"));
    expect(value("Кто ведет")).toBe("v");
    send();
    await waitFor(() => expect(addClient).toHaveBeenCalledWith({ site: "окна.рф", lead_id: "v", invite: false, sale: { id: "s1", expected_lead_at: sale.lead_at, revision: "7" } }));
    unmount();
    mount({ listClients, getClientForm }, "/admin/clients?add=1&sale=s1");
    fireEvent.click(await screen.findByRole("button", { name: "Отмена" }));
    expect(screen.getByTestId("where").textContent).toBe("/admin/clients");
    fireEvent.click(screen.getByRole("button", { name: "Добавить клиента" }));
    await screen.findByLabelText("Адрес сайта");
    expect(getClientForm).toHaveBeenLastCalledWith(undefined);
  });

  it("из платежа: он выбран, расхождение с ценой видно, оплата уходит с тарифом", async () => {
    const addClient = vi.fn().mockResolvedValue(added);
    mount({ listClients, getClientForm: form({ plans, receipts }), addClient, me: vi.fn().mockResolvedValue(seller) }, "/admin/clients?add=1&receipt=r1");
    await type("Адрес сайта", "new.example");
    expect([value("Оплата от клиента"), value("Тариф")]).toEqual(["r1", "p1"]);
    expect(screen.getByText(/По тарифу за этот срок/)).toBeTruthy();
    await type("Оплачено месяцев", "3");
    expect(screen.queryByText(/По тарифу за этот срок/)).toBeNull();
    send();
    await waitFor(() => expect(addClient).toHaveBeenCalledWith({ site: "new.example", lead_id: "u", invite: false, plan: { plan_id: "p1", kind: "paid", seen }, receipt: { id: "r1", months: 3 } }));
  });

  it("все поля уходят как введены: приглашение, кто привел, контакт, пробный период, своя цена", async () => {
    const addClient = vi.fn().mockResolvedValue({ ...added, login: "invited", mail_status: "disabled" });
    mount({ listClients, getClientForm: form({ plans, signup_closed: true }), addClient, me: vi.fn().mockResolvedValue(seller) }, "/admin/clients?add=1");
    await type("Адрес сайта", "new.example");
    fireEvent.click(screen.getByLabelText("Пригласить клиента в кабинет письмом"));
    expect(screen.getByText(/Регистрация закрыта: новый адрес пригласит только суперадмин/)).toBeTruthy();
    send();
    expect((await screen.findByRole("alert")).textContent).toContain("введите почту клиента");
    for (const [label, v] of [["Почта клиента (необязательно)", "shop@mail.example"], ["Компания (необязательно)", "Сад"], ["Кто ведет", "v"], ["Имя контактного лица", "Анна"], ["Телефон", "+7 900 000-00-00"], ["Кто привел", "u"], ["Тариф", "p1"], ["Своя цена в месяц, ₽", "12 300,50"]]) await type(label, v);
    send();
    const common = { site: "new.example", company: "Сад", lead_id: "v", referred_by: "u", contact_name: "Анна", contact_email: "shop@mail.example", contact_phone: "+7 900 000-00-00", invite: true };
    await waitFor(() => expect(addClient).toHaveBeenLastCalledWith({ ...common, plan: { plan_id: "p1", kind: "paid", seen, price_minor: 1_230_050 } }));
  });

  it("неверные цена, срок и платеж без платного тарифа до сервера не доходят", async () => {
    const addClient = vi.fn().mockResolvedValue(added);
    mount({ listClients, getClientForm: form({ plans, receipts }), addClient, me: vi.fn().mockResolvedValue(seller) }, "/admin/clients?add=1");
    await screen.findByLabelText("Адрес сайта");
    const refused = async (text: RegExp) => { send(); expect((await screen.findByRole("alert")).textContent).toMatch(text); };
    await refused(/Введите адрес сайта/);
    await type("Адрес сайта", "new.example");
    await type("Оплата от клиента", "r1");
    await refused(/нужен платный тариф/);
    await type("Тариф", "p1");
    await type("Условия", "free");
    await refused(/нужен платный тариф/);
    await type("Условия", "paid");
    await type("Своя цена в месяц, ₽", "много");
    await refused(/Цена в месяц/);
    await type("Своя цена в месяц, ₽", "");
    await type("Оплачено месяцев", "37");
    await refused(/от 1 до 36/);
    await type("Оплата от клиента", "");
    await type("Условия", "trial");
    await type("Дней пробного периода", "0");
    await refused(/Пробный период/);
    expect(addClient).not.toHaveBeenCalled();
    // своя цена осталась от платных условий: к пробному периоду она не относится
    await type("Условия", "paid");
    await type("Своя цена в месяц, ₽", "100");
    await type("Условия", "trial");
    await type("Дней пробного периода", "7");
    send();
    await waitFor(() => expect(addClient).toHaveBeenCalledWith({ site: "new.example", lead_id: "u", invite: false, plan: { plan_id: "p1", kind: "trial", seen, trial_days: 7 } }));
  });

  it("сумму сверяем только с платным тарифом и только в рублях; создать тариф предлагаем тому, кто вправе", async () => {
    const warn = () => screen.queryByText(/По тарифу за этот срок/);
    const view = mount({ listClients, getClientForm: form({ plans, receipts }), me: vi.fn().mockResolvedValue(seller) }, "/admin/clients?add=1&receipt=r1");
    await screen.findByLabelText("Тариф");
    expect(warn()).toBeTruthy();
    for (const kind of ["trial", "free"]) { await type("Условия", kind); expect(warn()).toBeNull(); }
    expect(screen.queryByRole("link", { name: "Создайте тариф" })).toBeNull();
    view.unmount();
    mount({ listClients, getClientForm: form({ plans, receipts: receipts.map((r) => ({ ...r, currency: "USD" })) }), me: vi.fn().mockResolvedValue({ ...seller, admin_sections: [...seller.admin_sections, "tariffs"] }) }, "/admin/clients?add=1&receipt=r1");
    expect(await screen.findByRole("link", { name: "Создайте тариф" })).toBeTruthy();
    expect(warn()).toBeNull();
  });

  it("сайт уже есть у клиента: сказано до отправки, со ссылкой на карточку; другой адрес предупреждение убирает", async () => {
    const answers: Record<string, string | null> = { "old.example": "b", "new.example": null };
    let late: (r: { client_id: string }) => void = () => {};
    const findClientBySite = vi.fn((site: string) => (site === "slow.example" ? new Promise<{ client_id: string | null }>((done) => { late = done; }) : site in answers ? Promise.resolve({ client_id: answers[site] }) : Promise.reject(new ApiRequestError("server_error", 500))));
    const addClient = vi.fn();
    mount({ listClients, getClientForm: form({ plans, receipts }), findClientBySite, addClient, me: vi.fn().mockResolvedValue(seller) }, "/admin/clients?add=1");
    const leave = async (site: string) => { await type("Адрес сайта", site); fireEvent.blur(box().getByLabelText("Адрес сайта")); };
    await leave("old.example");
    expect((await screen.findByRole("link", { name: "Открыть карточку" })).getAttribute("href")).toBe("/admin/clients/b");
    await type("Компания (необязательно)", "Другое поле");
    expect(screen.getByText(/уже есть, второй раз добавлять не нужно/)).toBeTruthy();
    await type("Адрес сайта", "old.exampl"); // исправили букву и вернули: спрашиваем заново
    expect(screen.queryByText(/второй раз добавлять не нужно/)).toBeNull();
    await leave("old.example");
    expect(await screen.findByText(/второй раз добавлять не нужно/)).toBeTruthy();
    await leave("slow.example");
    expect(screen.queryByText(/второй раз добавлять не нужно/)).toBeNull();
    await leave("new.example");
    await act(async () => late({ client_id: "z" })); // ответ о прежнем адресе
    expect(screen.queryByText(/второй раз добавлять не нужно/)).toBeNull();
    await leave("broken.example"); // подсказка не ответила: форма работает как раньше
    expect((box().getByRole("button", { name: "Добавить клиента" }) as HTMLButtonElement).disabled).toBe(false);
    expect(addClient).not.toHaveBeenCalled();
    // отправка отказала по другой причине: предупреждение о занятом сайте возвращается
    await leave("old.example");
    await screen.findByText(/второй раз добавлять не нужно/);
    addClient.mockRejectedValue(new ApiRequestError("bad_phone", 422));
    send();
    expect(await screen.findByText(/^Телефон: цифры/)).toBeTruthy();
    expect(await screen.findByText(/второй раз добавлять не нужно/)).toBeTruthy();
  });

  it.each<[string[], RegExp | null]>([[["service_packages"], /нужно\. Тариф назначьте в его карточке\./], [["service_packages", "receipts"], /нужно\. Тариф и оплату отметьте/], [["finance"], /нужно\. Тариф и оплату отметьте/], [[], null], [["receipts"], null]])("сайт уже есть, разделы %s: советуем только то, что человеку открыто", async (sections, advice) => {
    mount({ listClients, getClientForm: form({}), findClientBySite: vi.fn().mockResolvedValue({ client_id: "b" }), me: vi.fn().mockResolvedValue({ ...seller, admin_sections: ["clients", ...sections] }) }, "/admin/clients?add=1");
    await type("Адрес сайта", "old.example");
    fireEvent.blur(box().getByLabelText("Адрес сайта"));
    const text = (await screen.findByText(/второй раз добавлять не нужно/)).textContent!;
    if (advice) expect(text).toMatch(advice);
    else expect(text).not.toMatch(/карточке\./);
  });

  it("отказ сервера оставляет введенное: сайт уже есть, нужен вход заново, другой такой же платеж", async () => {
    const addClient = vi.fn().mockRejectedValueOnce(new ApiRequestError("client_exists", 409, { client_id: "b" }))
      .mockRejectedValueOnce(new ApiRequestError("reauth_required", 403)).mockRejectedValueOnce(new ApiRequestError("similar_project_payment", 409)).mockRejectedValueOnce(new ApiRequestError("similar_project_payment", 409)).mockResolvedValue(added);
    mount({ listClients, getClientForm: form({ plans, receipts }), addClient, me: vi.fn().mockResolvedValue(seller) }, "/admin/clients?add=1&receipt=r1");
    await type("Адрес сайта", "new.example");
    send();
    expect((await screen.findByRole("link", { name: "Открыть карточку" })).getAttribute("href")).toBe("/admin/clients/b");
    send();
    await screen.findByText(/подтвердите вход/);
    expect(value("Адрес сайта")).toBe("new.example");
    send();
    fireEvent.click(await screen.findByLabelText("Это отдельный платеж"));
    await type("Кто ведет", "v"); // другой ведущий: и вопрос, и ответ на него больше не о нем
    expect(screen.queryByLabelText("Это отдельный платеж")).toBeNull();
    send();
    await waitFor(() => expect(addClient.mock.lastCall![0].receipt).toEqual({ id: "r1", months: 1 }));
    const same = await screen.findByLabelText("Это отдельный платеж");
    expect((box().getByRole("button", { name: "Добавить клиента" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(same);
    send();
    await waitFor(() => expect(addClient.mock.lastCall![0].receipt).toEqual({ id: "r1", months: 1, confirm_other_project: true }));
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/admin/clients/n"));
  });

  it("тариф поправили, пока форма открыта: сервер отказал, видны новые условия и расхождение, повтор уходит с ними", async () => {
    const now = [{ ...plans[0], articles_per_month: 2, price_minor: 3_000_000 }];
    const getClientForm = vi.fn().mockResolvedValueOnce({ me: "u", signup_closed: false, staff, plans, receipts }).mockResolvedValue({ me: "u", signup_closed: false, staff, plans: now, receipts });
    const addClient = vi.fn().mockRejectedValueOnce(new ApiRequestError("plan_changed", 409)).mockResolvedValue(added);
    mount({ listClients, getClientForm, addClient, me: vi.fn().mockResolvedValue(seller) }, "/admin/clients?add=1&receipt=r1");
    await type("Адрес сайта", "new.example");
    await type("Оплачено месяцев", "3");
    expect(screen.getByText("8 статей в месяц, срок 3 мес.")).toBeTruthy();
    expect(screen.queryByText(/По тарифу за этот срок/)).toBeNull();
    send();
    expect((await screen.findByRole("alert")).textContent).toContain("тариф поменяли");
    expect(await screen.findByText("2 статьи в месяц, срок 3 мес.")).toBeTruthy();
    expect(screen.getByText(/По тарифу за этот срок/)).toBeTruthy();
    send();
    await waitFor(() => expect(addClient).toHaveBeenCalledTimes(2));
    expect(addClient.mock.calls.map(([b]) => b.plan.seen)).toEqual([seen, { ...seen, articles_per_month: 2, price_minor: 3_000_000 }]);
  });

  it("сотрудника убрали из списка: прежний выбор назван недоступным и не уходит, пока его не сменят", async () => {
    const left = [staff[0]];
    const getClientForm = vi.fn().mockResolvedValueOnce({ me: "u", signup_closed: false, staff }).mockResolvedValue({ me: "u", signup_closed: false, staff: left });
    const addClient = vi.fn().mockRejectedValueOnce(new ApiRequestError("referrer_unavailable", 409)).mockResolvedValue(added);
    mount({ listClients, getClientForm, addClient }, "/admin/clients?add=1");
    await type("Адрес сайта", "new.example");
    await type("Кто ведет", "v");
    await type("Кто привел", "v");
    const shown = (label: string) => (screen.getByLabelText(label) as HTMLSelectElement).selectedOptions[0].textContent;
    send();
    await waitFor(() => expect(shown("Кто привел")).toBe("Сотрудника нет в списке, выберите другого"));
    expect(shown("Кто ведет")).toBe("Выберите сотрудника");
    send();
    expect((await screen.findByRole("alert")).textContent).toContain("Выберите, кто ведет клиента");
    await type("Кто ведет", "u");
    send();
    expect((await screen.findByRole("alert")).textContent).toContain("который привел клиента, больше нет в списке");
    expect(addClient).toHaveBeenCalledTimes(1);
    await type("Кто привел", "");
    send();
    await waitFor(() => expect(addClient).toHaveBeenLastCalledWith({ site: "new.example", lead_id: "u", invite: false }));
  });

  it("после отказа данные свежие: снятый тариф и занятый платеж молча не пропадают, заявка уходит с новой версией", async () => {
    const getClientForm = vi.fn().mockResolvedValueOnce({ me: "u", signup_closed: false, staff, plans, receipts, sale }).mockResolvedValue({ me: "u", signup_closed: false, staff, plans: [], receipts: [], sale: { ...sale, revision: "8" } });
    const addClient = vi.fn().mockRejectedValueOnce(new ApiRequestError("stale_sale", 409)).mockResolvedValue(added);
    mount({ listClients, getClientForm, addClient, me: vi.fn().mockResolvedValue(seller) }, "/admin/clients?add=1&sale=s1&receipt=r1");
    await screen.findByLabelText("Адрес сайта");
    send();
    await screen.findByRole("option", { name: /Тариф убрали/ });
    send();
    await screen.findByText(/Выбранный тариф убрали/);
    await type("Тариф", "");
    send();
    await screen.findByText(/Выбранный платеж уже привязали/);
    expect((screen.getByLabelText("Оплата от клиента") as HTMLSelectElement).selectedOptions[0].textContent).toBe("Платеж уже привязали или разметили");
    await type("Оплата от клиента", "");
    send();
    await waitFor(() => expect(addClient.mock.lastCall![0]).toEqual({ site: "окна.рф", lead_id: "v", invite: false, sale: { id: "s1", expected_lead_at: sale.lead_at, revision: "8" } }));
  });

  it("пока форма открыта, раздел тарифов закрыли, а заявку удалили: сказано про заявку, повтор проходит без них", async () => {
    const getClientForm = vi.fn().mockResolvedValueOnce({ me: "u", signup_closed: false, staff, plans, receipts, sale }).mockResolvedValue({ me: "u", signup_closed: false, staff, sale: { error: "not_found" } });
    const addClient = vi.fn().mockRejectedValueOnce(new ApiRequestError("not_found", 404)).mockResolvedValue(added);
    mount({ listClients, getClientForm, addClient, me: vi.fn().mockResolvedValue(seller) }, "/admin/clients?add=1&sale=s1&receipt=r1");
    await screen.findByLabelText("Адрес сайта");
    send();
    expect((await screen.findByRole("alert")).textContent).toMatch(/Этой заявки уже нет/);
    await waitFor(() => expect(screen.queryByLabelText("Тариф")).toBeNull());
    send();
    await waitFor(() => expect(addClient.mock.lastCall![0]).toEqual({ site: "окна.рф", lead_id: "v", invite: false }));
  });

  it("заявка уже связана или закрыта: об этом сказано, связь не отправляется", async () => {
    const addClient = vi.fn().mockResolvedValue(added);
    mount({ listClients, getClientForm: form({ sale: { error: "already_linked" } }), addClient }, "/admin/clients?add=1&sale=s1");
    await screen.findByText(/уже связана с клиентом/);
    await type("Адрес сайта", "new.example");
    send();
    await waitFor(() => expect(addClient).toHaveBeenCalledWith({ site: "new.example", lead_id: "u", invite: false }));
  });

  it("номер заявки без add=1 форму не открывает и в открытую кнопкой не попадает", async () => {
    const getClientForm = form();
    mount({ listClients, getClientForm }, "/admin/clients?sale=s1&receipt=r1");
    fireEvent.click(await screen.findByRole("button", { name: "Добавить клиента" }));
    await screen.findByLabelText("Адрес сайта");
    expect(getClientForm).toHaveBeenCalledWith(undefined);
  });

  it("форма не загрузилась: повтор", async () => {
    mount({ listClients, getClientForm: vi.fn().mockRejectedValueOnce(new Error("x")).mockResolvedValue({ me: "u", signup_closed: false, staff }) }, "/admin/clients?add=1");
    fireEvent.click(within((await screen.findByText("Форма не загрузилась")).parentElement!).getByRole("button", { name: "Повторить" }));
    await screen.findByLabelText("Адрес сайта");
  });

  it("ушли на другой экран до ответа сервера: поздний ответ назад не возвращает (№1206)", async () => {
    let done!: (v: unknown) => void;
    const addClient = vi.fn().mockReturnValue(new Promise((r) => { done = r; }));
    const Leave = () => { useTrackMoves(); const go = useNavigate(); return <button onClick={() => go("/admin/finance")}>Уйти</button>; };
    render(
      <ApiProvider api={{ ...noDeletions, me: vi.fn().mockResolvedValue(helper), listClients, addClient, getClientForm: form() } as unknown as Api}>
        <SessionProvider>
          <MemoryRouter initialEntries={["/admin/clients?add=1"]}>
            <Where /><Leave />
            <Routes><Route path="/admin/clients/*" element={<Screen />} /><Route path="*" element={null} /></Routes>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    await type("Адрес сайта", "new.example");
    send();
    await waitFor(() => expect(addClient).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: "Уйти" }));
    await act(async () => { done(added); });
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(screen.getByTestId("where").textContent).toBe("/admin/finance");
  });

  it("карточка: кто привел виден и меняется, уйдя из команды остается по имени", async () => {
    const setClientContacts = vi.fn().mockResolvedValue({ contacts: null, changed: true });
    openCard(item("1"), { getClientForm: form(), setClientContacts }, { referred_by: { id: "old", name: "Иван" } });
    expect(await screen.findByText("Иван")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /контакт$/ }));
    expect(((await screen.findByLabelText("Кто привел клиента")) as HTMLSelectElement).selectedOptions[0].textContent).toBe("Иван");
    await type("Кто привел клиента", "v");
    fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(setClientContacts).toHaveBeenCalledWith("1", { referred_by: "v" }));
  });

  it("карточка: «Не указан» стирает, кто привел", async () => {
    const setClientContacts = vi.fn().mockResolvedValue({ contacts: null, changed: true });
    openCard(item("1"), { getClientForm: form(), setClientContacts }, { referred_by: staff[1] });
    fireEvent.click(await screen.findByRole("button", { name: /контакт$/ }));
    await type("Кто привел клиента", "");
    fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(setClientContacts).toHaveBeenCalledWith("1", { referred_by: null }));
  });

  it("вернулись из соседней вкладки: новый тариф в списке, введенное на месте; свои сайты сотруднику не грузим", async () => {
    const getClientForm = vi.fn().mockResolvedValueOnce({ me: "u", signup_closed: false, staff, plans: [] }).mockResolvedValue({ me: "u", signup_closed: false, staff, plans });
    const listProjects = vi.fn();
    mount({ listClients, getClientForm, listProjects, me: vi.fn().mockResolvedValue(seller) }, "/admin/clients?add=1");
    await type("Адрес сайта", "new.example");
    fireEvent.click(screen.getByLabelText("Пригласить клиента в кабинет письмом"));
    expect(screen.queryByText(/Регистрация закрыта/)).toBeNull();
    fireEvent(document, new Event("visibilitychange"));
    await screen.findByRole("option", { name: /^Старт/ });
    expect(value("Адрес сайта")).toBe("new.example");
    expect(listProjects).not.toHaveBeenCalled();
  });

  it("итог говорит о письме правду", () => {
    expect(addedText({ ...added, login: "invited", mail_status: "accepted" })).toMatch(/приглашение отправлено/);
    expect(addedText({ ...added, login: "invited", mail_status: "disabled" })).toMatch(/Письмо не отправлено/);
    expect(addedText({ ...added, login: "opened" })).toMatch(/вход в кабинет открыт/);
  });

  it("разбор карточки: кто привел", () => {
    expect(normalizeClientCard(card(item("1"), { referred_by: { id: "v", name: "Валерий" } })).referred_by).toEqual({ id: "v", name: "Валерий" });
    expect(normalizeClientCard(card(item("1"))).referred_by).toBeNull();
  });
});

describe("Клиенты: разбор подробностей источников (решение 946)", () => {
  it("разбор подробностей: неизвестное не выдумывается", () => {
    const r = normalizeAdminClients({ total: 1, items: [{ ...item("1"), sources: { metrika: "no_visits", webmaster: "reauth" }, source_details: { metrika: { reason: "metrika_no_visits", checked_at: "2026-12-18T13:40:00Z", checked: "weird", fresh_visits: "yes" } } }] });
    expect(r.items[0].sources).toMatchObject({ metrika: "no_visits", webmaster: "reauth", gsc: "off" });
    expect(r.items[0].source_details.metrika).toEqual({ reason: "metrika_no_visits", checked_at: "2026-12-18T13:40:00Z", checked: null, fresh_visits: null });
    expect(r.items[0].source_details.gsc).toEqual({ reason: null, checked_at: null, checked: null });
  });
});

describe("Клиенты: разбор ответов", () => {
  it("неизвестное подключение и состояние: ничего хорошего не выдумываем", () => {
    const r = normalizeAdminClients({ total: "x", items: [{ ...item("1"), yandex: "weird", stage: "weird", sources: { metrika: "great" }, owner: { email: "  ", login_methods: ["yandex", "magic"] } }] });
    expect(r.total).toBe(0);
    expect(r.items[0].yandex).toBeNull();
    expect(r.items[0].stage).toBe("registered");
    expect(r.items[0].sources).toEqual({ metrika: "off", webmaster: "off", gsc: "off", ga4: "off" });
    expect(r.items[0].owner).toMatchObject({ email: null, login_methods: ["yandex"] });
    expect(r.matched).toBe(1);
  });

  it("токены и логин Яндекса из списка не читаются", () => {
    const r = normalizeAdminClients({ total: 1, items: [{ ...item("1"), access_token: "SECRET", owner: { ...owner, yandex_login: "someone" } }] });
    expect(JSON.stringify(r)).not.toContain("SECRET");
    expect(JSON.stringify(r)).not.toContain("someone");
  });

  it("slug, причина запрета и право переименования", () => {
    const r = normalizeAdminClients({ total: 1, can_rename_slug: true, items: [item("1", { slug: "lida", slug_locked: "slug_has_articles" })] });
    expect(r.can_rename_slug).toBe(true);
    expect(r.items[0].slug).toBe("lida");
    expect(r.items[0].slug_locked).toBe("slug_has_articles");
    const bare = normalizeAdminClients({ total: 1, can_rename_slug: "yes", items: [item("1")] });
    expect(bare.can_rename_slug).toBe(false); // только настоящее true
    expect(bare.items[0].slug_locked).toBeNull();
  });

  it("ход работы: неизвестное состояние и «кто» не выдумываются, мешающие шаги считаются по состоянию", () => {
    const base = card(item("1"));
    expect(normalizeClientCard(base).progress).toBeNull(); // старый ответ без поля
    const p = normalizeClientCard({ ...base, progress: { steps: [{ key: "a", state: "blocked", who: "boss" }, { key: "b", state: "??", who: "team" }, { key: "c", state: "done" }], articles: { in_review: 1, bad: "x" }, pubs: null } }).progress;
    expect(p?.blockers).toEqual(["a"]);
    expect(p?.steps.map((s) => [s.state, s.who])).toEqual([["blocked", null], ["wait", "team"], ["done", null]]);
    expect([p?.done, p?.total]).toEqual([1, 3]);
    expect(p?.articles).toEqual({ in_review: 1 });
    expect(p?.pubs).toEqual({});
  });
  it("карточка без массива источников это сбой ответа", () => {
    expect(() => normalizeClientCard({ id: "1", sources: "x" })).toThrow();
  });
});

describe("Клиенты: карточка", () => {
  it("решение 926: канал подключен: «Канал публикации» с меткой «Канал подключен», без обещания выхода статей; «Подключения готовы» в шапке", async () => {
    const row = item("8", { name: "Подключенный", stage: "analytics_connected", publish: "connected", ready: true });
    openCard(row, {}, { ready: true, next_action: { code: "none", who: "none" }, next_publish: { code: "none", who: "none" },
      publish: { state: "connected", kind: "repo", reason: null, fix: null, handoff: null, blog_place: "path" } });
    const pub = (await screen.findByText("Канал публикации")).closest("[data-next]") as HTMLElement;
    expect(within(pub).getByText("Канал подключен")).toBeTruthy();
    expect(screen.getAllByText("Подключения готовы").length).toBeGreaterThan(0);
  });
  it("#1033: у отключенного клиентом сайта остановка видна в шапке, отметки «Подключения готовы» нет", async () => {
    const row = item("6", { name: "Отключенный", stage: "analytics_connected", publish: "connected", ready: false, site_off: { at: "2026-12-10T10:00:00Z" } });
    openCard(row, {}, { ready: false });
    expect(await screen.findByText(/^Сайт отключен клиентом/)).toBeTruthy();
    expect(screen.queryByText("Подключения готовы")).toBeNull();
  });
  it("#918: у отключенного клиентом сайта карточка ничего не просит чинить", async () => {
    const paused = (key: string) => ({ key, state: "paused", reason: "site_off", checked_at: "2026-12-10T10:00:00Z", checked: "access", parts: [] });
    const act = { yandex: "act", google: "act", site: "act", telegram: "act", vk: "unknown" };
    const row = item("6", { stage: "connecting", publish: "error", site_url: "https://six.example", site_off: { at: "2026-12-10T10:00:00Z" }, asks: [],
      summary: summary("6", { group: "stopped", next: { code: "site_off", who: "me" }, services: act, report: { sent_at: "2026-12-08T09:00:00Z", problem: "failed", auto: true, connected: true } }) });
    openCard(row, {}, {
      stage: "connecting", sources: [paused("metrika"), { key: "webmaster", state: "off", reason: "not_connected", parts: [] }, paused("gsc"), paused("ga4")],
      publish: { state: "error", kind: "repo", reason: null, fix: "repo_needs_action", handoff: null, blog_place: "path" }, problems: [],
      next_action: { code: "site_off", who: "client" }, next_publish: { code: "site_off", who: "client" },
    });
    expect(await screen.findAllByText("Сбор остановлен")).toHaveLength(3);
    expect(screen.getAllByText("Чинить ничего не нужно. Включить сайт клиент может в «Настройках».")).toHaveLength(2);
    expect(screen.getAllByText("Ничего: сайт отключен, включить его клиент может в «Настройках».")).toHaveLength(3);
    expect(screen.getByText("Остановлена")).toBeTruthy();
    for (const no of [/нужно действие/i, /заново/, /перестал работать/, /Сбой доступа/, /не ответил/, /Клиенту подключить/, /отправка не прошла/]) expect(document.body.textContent).not.toMatch(no);
  });
  it("кто, как связаться, что подключено, что дальше", async () => {
    const row = item("7", { name: "Ромашка", stage: "connecting", sources: { metrika: "problem", webmaster: "todo", gsc: "off", ga4: "off" }, last_activity_at: "2026-12-10T10:00:00Z" });
    openCard(row, {}, {
      next_action: { code: "fix_metrika", who: "client", reason: "refresh_rejected" },
      next_publish: { code: "publish_action_required", who: "client", reason: "place_unknown" },
      problems: [{ where: "metrika", reason: "refresh_rejected" }],
      plan: { title: "Старт", articles_per_month: 8, term_months: 3, started_on: "2026-12-01" },
      owner: { ...owner, yandex_login: "romashka", disabled: false, last_login_at: null, last_activity_at: "2026-12-10T10:00:00Z" },
      sources: [
        { key: "metrika", state: "problem", reason: "refresh_rejected", parts: [{ key: "goals", title: "Цели и визиты", status: "error", reason: "yandex_unavailable", observed_at: null, have: 0, total: 4 }] },
        { key: "webmaster", state: "todo", reason: "host_not_selected", parts: [] },
        { key: "gsc", state: "waiting", reason: "not_collected_yet", parts: [] },
        { key: "ga4", state: "off", reason: null, parts: [] },
      ],
      publish: { state: "action_required", kind: "blog", reason: "place_unknown", fix: "place_unknown", handoff: null, blog_place: null },
    });
    expect(await screen.findByRole("heading", { name: "a.ru" })).toBeTruthy();
    expect(screen.getByText("Ромашка · Ведет: owner@example.test")).toBeTruthy();
    expect(screen.getByText("Подключение Метрики требует действия клиента")).toBeTruthy();
    // решение 926: аналитика и публикация своими строками, неподключенный блог не заслоняет Метрику
    const an = document.querySelector('[data-next="analytics"]') as HTMLElement;
    expect(within(an).getByText("Подключение Метрики требует действия клиента")).toBeTruthy();
    expect(within(an).getByText("Ждем клиента")).toBeTruthy();
    const pub = document.querySelector('[data-next="publish"]') as HTMLElement;
    expect(within(pub).getByText("Публикация статей не подключена")).toBeTruthy();
    expect(screen.getByRole("list", { name: "Где проблема" }).textContent).toContain("Доступ к Яндексу истек, нужно подключить заново");
    expect(screen.getByText("owner@example.test")).toBeTruthy();
    expect(screen.getByText("romashka")).toBeTruthy();
    expect(screen.getByText("Почта и одноразовый код")).toBeTruthy();
    expect(screen.getByText("Сайт в Вебмастере не выбран")).toBeTruthy();
    expect(screen.getAllByText("Клиент не ответил, где выходят статьи")).toHaveLength(2); // «Что подключено» и «Что дальше»
    expect(screen.getByText("Яндекс не ответил при сборе, показателей 0 из 4")).toBeTruthy();
    expect(screen.getByText(/Данные Яндекса обновлены: нет данных/)).toBeTruthy();
    expect(screen.getByText("Старт")).toBeTruthy();
    expect(screen.queryByText("Скопировать текст")).toBeNull(); // почта есть: просьбу привязать не показываем
  });

  it("ход работы: что мешает и кто действует сверху, шаги по порядку, счетчики статей словами", async () => {
    const step = (key: string, title: string, state: string, who: string | null, text: string, after: string[] = []) => ({ key, title, done: state === "done", state, who, text, code: "x", at: null, after, since: key === "package" ? "2026-12-16T09:00:00Z" : null });
    const row = item("5", { name: "Ход" });
    openCard(row, {}, {
      progress: {
        steps: [
          step("site", "Сайт добавлен", "done", null, ""),
          step("company", "Информация о компании подтверждена", "blocked", "client", "Клиент еще не заполнил анкету о компании."),
          step("package", "Тариф назначен", "blocked", "team", "Нет тарифа: план не строится."),
          step("plan", "План месяца согласован", "wait", null, "Ждет согласования плана клиентом в кабинете.", ["Стратегия готова", "Тариф назначен"]),
        ],
        blockers: ["company", "package"],
        done: 1,
        total: 4,
        articles: { in_review: 2, approved: 0 },
        pubs: {},
      },
    });
    const box = await screen.findByRole("list", { name: "Что мешает сейчас" });
    const company = box.querySelector('[data-blocker="company"]') as HTMLElement;
    expect(within(company).getByText("Ждем клиента")).toBeTruthy();
    expect(within(company).getByText("Клиент еще не заполнил анкету о компании.")).toBeTruthy();
    // первый шаг подробно, остальные раскрываются
    expect(box.querySelectorAll("[data-blocker]")).toHaveLength(1);
    const more = screen.getByText("Мешает еще: 1").closest("details") as HTMLDetailsElement;
    expect(more.open).toBe(false);
    expect(within(more).getByText("За Echo AI")).toBeTruthy();
    expect((more.querySelector('[data-blocker="package"]') as HTMLElement).textContent).toContain("Мешает с 16.12.2026");
    expect((box.querySelector('[data-blocker="company"]') as HTMLElement).textContent).not.toContain("Мешает с");
    expect(screen.getByText("Сделано шагов: 1 из 4")).toBeTruthy();
    // ждущий шаг не выдает свою причину за текущую: «после шага», а не текст сервера
    const plan = document.querySelector('[data-step="plan"]') as HTMLElement;
    expect(plan.textContent).toContain("После шага: Стратегия готова, Тариф назначен");
    expect(plan.textContent).not.toContain("Ждет согласования");
    expect(screen.getByText(/Статьи: ждут клиента 2\. Публикации на сайте: нет\./)).toBeTruthy();
  });

  it("ход работы не прочитался: «нет данных», остальная карточка видна", async () => {
    openCard(item("6", { name: "Без хода" }), {}, { progress: null });
    expect(await screen.findByText("Ход работы не прочитался: нет данных. Откройте карточку позже.")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "a.ru" })).toBeTruthy();
  });

  it("почты нет: честный баннер, просьба клиенту и копирование", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    const row = item("8", { owner: { email: null, login_methods: ["yandex"], is_staff: false, members: 1 } });
    openCard(row, {}, { owner: { ...row.owner, yandex_login: "someone", disabled: false, last_login_at: null, last_activity_at: null } });
    expect(await screen.findByText(/Почты владельца нет: он входит через Яндекс ID/)).toBeTruthy();
    expect(screen.getByText("Почта не указана")).toBeTruthy();
    // пустых строк контакта нет, готовый текст под раскрытием
    for (const name of ["Контактное лицо", "Контактная почта", "Телефон"]) expect(screen.queryByText(name)).toBeNull();
    expect(screen.getByRole("button", { name: "Добавить контакт" })).toBeTruthy();
    expect(screen.getByText("Готовый текст для клиента").closest("details")!.open).toBe(false);
    fireEvent.click(screen.getByText("Готовый текст для клиента"));
    fireEvent.click(screen.getByRole("button", { name: "Скопировать текст" }));
    await vi.waitFor(() => expect(writeText).toHaveBeenCalledWith(expect.stringContaining("Привязать почту")));
    expect(await screen.findByRole("button", { name: "Скопировано" })).toBeTruthy();
    vi.unstubAllGlobals();
  });

  it("владелец из команды: почту просить не у кого (Issue #1778)", async () => {
    const row = item("8", { owner: { email: null, login_methods: ["yandex"], is_staff: true, members: 1 } });
    openCard(row, {}, { owner: { ...row.owner, yandex_login: "someone", disabled: false, last_login_at: null, last_activity_at: null } });
    expect(await screen.findByText(/\(из команды Echo AI\)/)).toBeTruthy();
    expect(screen.queryByText(/Почты владельца нет/)).toBeNull();
    expect(screen.queryByText("Почта владельца")).toBeNull();
    expect(screen.queryByText("Готовый текст для клиента")).toBeNull();
  });

  it("числа и даты Google в карточке не показываются: только состояние и пояснение", async () => {
    const row = item("9", { sources: { metrika: "off", webmaster: "off", gsc: "ok", ga4: "off" } });
    openCard(row, {}, { sources: [{ key: "gsc", state: "ok", reason: null, parts: [{ key: "google_search", title: "Показы и клики в Google", status: "ok", reason: null, observed_at: null, have: 0, total: 0 }] }] });
    expect(await screen.findByText("Числа и даты Google видит только сам клиент.")).toBeTruthy();
    expect(screen.getByText(/данные от нет данных/)).toBeTruthy();
  });

  it("решение 946: Метрика без визитов в карточке не проблема, с датой проверки и действием", async () => {
    const row = item("11", { stage: "analytics_connected", sources: { metrika: "no_visits", webmaster: "ok", gsc: "off", ga4: "off" } });
    openCard(row, {}, {
      stage: "analytics_connected",
      next_action: { code: "check_counter", who: "client", reason: "metrika_no_visits" },
      sources: [
        { key: "metrika", state: "no_visits", reason: "metrika_no_visits", checked_at: "2026-12-18T13:40:00Z", checked: "data", fresh_visits: false, parts: [] },
        { key: "webmaster", state: "ok", reason: null, checked_at: "2026-12-18T08:44:00Z", checked: "data", parts: [] },
        { key: "gsc", state: "off", reason: "google_not_connected", parts: [] },
        { key: "ga4", state: "off", reason: "google_not_connected", parts: [] },
      ],
    });
    expect(await screen.findByText("Метрика подключена, визитов за период нет")).toBeTruthy();
    const m = document.querySelector('li[data-source="metrika"]') as HTMLElement;
    expect(within(m).getByText("Подключено, визитов за период нет")).toBeTruthy();
    expect(within(m).getByText("Последняя проверка данных: 18.12.2026, 16:40 МСК")).toBeTruthy();
    expect(m.textContent).toContain("счетчик стоит на всех страницах");
    expect(screen.queryByRole("list", { name: "Где проблема" })).toBeNull();
  });

  it("клиента нет: понятное сообщение и возврат к списку", async () => {
    mount({ getClientOverview: vi.fn().mockRejectedValue(new ApiRequestError("not_found", 404)) }, "/admin/clients/zzz");
    expect(await screen.findByText("Такого клиента нет")).toBeTruthy();
    expect(screen.getByRole("link", { name: "← Клиенты" }).getAttribute("href")).toBe("/admin/clients");
  });

  it("закрытый раздел в карточке", async () => {
    mount({ getClientOverview: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) }, "/admin/clients/1");
    expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
  });

  it("нажатие на клиента в списке открывает карточку", async () => {
    const row = item("5", { name: "Открой меня", site_url: "https://open.example" });
    mount({ listClients: vi.fn().mockResolvedValue(list([row])), getClientOverview: vi.fn().mockResolvedValue(card(row)) });
    fireEvent.click(await screen.findByRole("link", { name: "open.example" }));
    expect(await screen.findByRole("heading", { name: "open.example" })).toBeTruthy();
    expect(screen.getByTestId("where").textContent).toBe("/admin/clients/5");
  });
});

describe("Клиенты: действия в карточке", () => {
  const row = (over = {}) => item("7", over);
  /** Действие карточки: те же кнопки, что под «Еще» в списке. */
  const tool = async (name: string) => fireEvent.click(await screen.findByRole("button", { name: `${name} a.ru` }));

  it("«Войти как поддержка» открывает кабинет клиента; отказ показывается", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    const startSupport = vi.fn().mockResolvedValueOnce(undefined);
    openCard(row(), { startSupport });
    fireEvent.click(await screen.findByText("Войти как поддержка"));
    const go = screen.getByRole("button", { name: "Войти" }) as HTMLButtonElement;
    expect(go.disabled).toBe(true); // без причины вход закрыт
    fireEvent.change(screen.getByLabelText(/Причина входа/), { target: { value: "Вопрос по оплате" } });
    fireEvent.click(screen.getByRole("button", { name: "Войти" }));
    await vi.waitFor(() => expect(assign).toHaveBeenCalledWith("/"));
    expect(startSupport).toHaveBeenCalledWith("7", "Вопрос по оплате");
    vi.unstubAllGlobals();
  });

  it("отказ входа в поддержку показан текстом, переход не выполняется", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    const startSupport = vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403));
    openCard(row(), { startSupport });
    fireEvent.click(await screen.findByText("Войти как поддержка"));
    fireEvent.change(screen.getByLabelText(/Причина входа/), { target: { value: "причина" } });
    fireEvent.click(screen.getByRole("button", { name: "Войти" }));
    expect(await screen.findByText("Для входа в режим поддержки подтвердите вход кодом из приложения.")).toBeTruthy();
    expect(screen.getByLabelText("Код из приложения")).toBeTruthy();
    expect(assign).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  });

  it("пауза публикаций: нужна причина, затем отправка и обновление карточки", async () => {
    const pause = vi.fn().mockResolvedValue(undefined);
    const getClientOverview = vi.fn().mockResolvedValue(card(row()));
    mount({ getClientOverview, pauseClientPublishing: pause }, "/admin/clients/7");
    await tool("Пауза");
    expect((screen.getByRole("button", { name: "Поставить" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText(/Причина паузы/), { target: { value: "Проверка оплаты" } });
    fireEvent.click(screen.getByRole("button", { name: "Поставить" }));
    await vi.waitFor(() => expect(pause).toHaveBeenCalledWith("7", "Проверка оплаты"));
    await vi.waitFor(() => expect(getClientOverview).toHaveBeenCalledTimes(2));
  });

  it("клиент на паузе: причина, кто поставил и снятие", async () => {
    const resume = vi.fn().mockResolvedValue(undefined);
    const paused = { at: "2026-12-10T10:00:00Z", reason: "ремонт сайта", by: "client" };
    openCard(row({ publishing_paused: paused }), { resumeClientPublishing: resume });
    await tool("Снять паузу");
    expect(await screen.findByText(/На паузе \(клиент\)/)).toBeTruthy();
    expect(screen.getAllByText("ремонт сайта").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Снять паузу" }));
    await vi.waitFor(() => expect(resume).toHaveBeenCalledWith("7"));
  });

  it("метка в карточке: выбирается вид, видна в шапке и так же снимается", async () => {
    const setClientTest = vi.fn().mockResolvedValue(undefined);
    const getClientOverview = vi.fn().mockResolvedValueOnce(card(row())).mockResolvedValue(card(row({ test: true, test_tag: "training" })));
    const reread = vi.fn();
    const off = onProjectChanged(reread);
    mount({ getClientOverview, setClientTest }, "/admin/clients/7");
    await tool("Метка и архив");
    fireEvent.change(await screen.findByRole("combobox", { name: "Метка" }), { target: { value: "training" } });
    await waitFor(() => expect((screen.getByRole("combobox", { name: "Метка" }) as HTMLSelectElement).value).toBe("training"));
    expect(document.querySelector(".site-tags")?.textContent).toBe("Тренировка");
    fireEvent.change(screen.getByRole("combobox", { name: "Метка" }), { target: { value: "" } });
    await waitFor(() => expect(reread).toHaveBeenCalledTimes(2)); // переключатель сайтов перечитывает метки
    off();
    expect(setClientTest.mock.calls).toEqual([["7", true, "training"], ["7", false, null]]);
  });

  it("метку сохранить не удалось: ошибка словами, выбор снова доступен", async () => {
    openCard(row(), { setClientTest: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    await tool("Метка и архив");
    fireEvent.change(await screen.findByRole("combobox", { name: "Метка" }), { target: { value: "test" } });
    expect((await screen.findAllByText(/связ/i)).length).toBeGreaterThan(0);
    expect((screen.getByRole("combobox", { name: "Метка" }) as HTMLSelectElement).disabled).toBe(false);
  });

  it("«Проверить» из списка открывает только проверку сведений", async () => {
    const getClientBriefPublic = vi.fn().mockReturnValue(new Promise(() => {}));
    const getClientOverview = vi.fn().mockResolvedValue(card(row()));
    mount({ getClientOverview, getClientBriefPublic }, "/admin/clients/7#brief");
    await waitFor(() => expect(getClientBriefPublic).toHaveBeenCalledWith("7"));
    // на экране только это дело, остальная карточка по кнопке
    expect(screen.queryByRole("button", { name: "Метка и архив a.ru" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Карточка клиента" }));
    expect(await screen.findByRole("button", { name: "Метка и архив a.ru" })).toBeTruthy();
    expect(screen.queryByText("Загружаем облачный бриф")).toBeNull();
    // текст могли одобрить: карточка прочитана заново, а не показывает прежние дела
    expect(getClientOverview).toHaveBeenCalledTimes(2);
  });

  it("сверху три блока; сбой источника и незаконченный переход домена стоят вне «Технического»", async () => {
    openCard(row({ domain_move: "cancelled" }), {}, { problems: [{ where: "metrika", reason: "refresh_rejected" }] });
    const now = within(await screen.findByRole("region", { name: "Что мешает" }));
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual(["Что мешает", "Контакты и доступы", "Действия"]);
    expect(now.getByRole("list", { name: "Где проблема" })).toBeTruthy();
    expect(now.getByText(/Переход отменен\. Доступ не выдан/)).toBeTruthy();
    const tech = screen.getByText("Техническое").closest("details")!;
    expect(tech.open).toBe(false);
    for (const name of ["Ход работы", "Что подключено", "Аккаунт владельца", "О компании"]) expect(tech.contains(screen.getByRole("region", { name }))).toBe(true);
  });

  it("вход клиента закрыли: карточка перечитана, сверху уже не «ждем клиента»", async () => {
    const step = (who: string) => ({ progress: { steps: [{ key: "published", title: "Первая статья вышла", done: false, code: "waiting_client_approval", who, text: `Согласует: ${who}`, state: "blocked", after: [] }], blockers: ["published"], done: 0, total: 1, articles: { in_review: 1 }, pubs: {} } });
    const waits = card(item("1"), { ...step("client"), login: { status: "joined", user_id: "u7", login: "shop@mail.ru", disabled: false, last_activity_at: null } });
    let answer: (v: unknown) => void = () => {}, fail: (e: unknown) => void = () => {};
    const get = vi.fn().mockResolvedValueOnce(waits).mockImplementationOnce(() => new Promise((_, no) => { fail = no; })).mockImplementationOnce(() => new Promise((ok) => { answer = ok; }));
    openCard(item("1"), { getClientOverview: get, closeClientLogin: vi.fn().mockResolvedValue({ status: "none", can_invite: true }) });
    expect((await screen.findAllByText(/Согласует: client/)).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Закрыть вход" }));
    fireEvent.click(screen.getByRole("button", { name: /^(Изменить|Добавить) контакт$/ }));
    fireEvent.change(screen.getByLabelText("Имя контактного лица"), { target: { value: "Черновик" } });
    fireEvent.click(screen.getByRole("button", { name: "Да, закрыть вход" }));
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    expect(screen.getByDisplayValue("Черновик")).toBeTruthy(); // карточка читается, начатое на месте
    await act(async () => fail(new Error("сеть")));
    expect(screen.getByText("Карточка не обновилась")).toBeTruthy();
    expect(await screen.findByLabelText("Почта клиента")).toBeTruthy(); // вход закрыт, это видно и без новой карточки
    fireEvent.click(screen.getByRole("button", { name: /Повторить|Попробовать/ }));
    await waitFor(() => expect(get).toHaveBeenCalledTimes(3));
    await act(async () => answer(card(item("1"), { ...step("team"), login: { status: "none", can_invite: true } })));
    expect(screen.getByDisplayValue("Черновик")).toBeTruthy();
    expect((await screen.findAllByText(/Согласует: team/)).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Согласует: client/)).toBeNull();
  });

  it("пауза видна и без сводки, свой вход блока не дает; тариф и переход домена только с правом", async () => {
    const paused = { publishing_paused: { at: "2026-12-10T10:00:00Z", reason: null } };
    const getDomainMove = vi.fn().mockResolvedValue({ available: true, pending: null });
    const { unmount } = openCard(row(paused), { getDomainMove }, { login: { status: "own" } });
    expect(await screen.findByText("Публикации на паузе")).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Вход клиента" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Назначить тариф" })).toBeNull();
    expect(getDomainMove).not.toHaveBeenCalled();
    unmount();
    openCard(row(paused), { me: vi.fn().mockResolvedValue({ ...helper, admin_sections: ["clients", "finance"] }), listPaymentClients: vi.fn().mockResolvedValue({ total: 0, items: [] }), getDomainMove });
    expect(await screen.findByRole("button", { name: "Назначить тариф" })).toBeTruthy();
    expect((await screen.findAllByText(/другой домен/i)).length).toBeGreaterThan(0);
  });

  it("подготовленный переход на другой домен стоит в «Что мешает», остальное время блок в «Техническом»", async () => {
    const me = vi.fn().mockResolvedValue({ ...helper, admin_sections: ["clients", "finance"] });
    const paid = summary("7", { package: { title: "Старт", ends_on: "2027-03-01", days_left: 60, kind: "paid" } });
    const extra = (pending: object | null) => ({ me, listPaymentClients: vi.fn().mockResolvedValue({ total: 0, items: [] }), getDomainMove: vi.fn().mockResolvedValue({ available: true, pending }) });
    const { unmount } = openCard(row({ summary: paid }), extra({ id: "9", url: "https://new.example" }));
    const move = await screen.findByRole("region", { name: "Переход на другой домен" });
    expect(screen.getByRole("region", { name: "Что мешает" }).contains(move)).toBe(true);
    expect(screen.queryByText("Все работает")).toBeNull();
    unmount();
    openCard(row({ summary: paid }), extra(null));
    const idle = await screen.findByRole("region", { name: "Переход на другой домен" });
    expect(screen.getByText("Техническое").closest("details")!.contains(idle)).toBe(true);
    expect(screen.getByText("Все работает")).toBeTruthy();
  });

  it("проверка перехода домена не удалась: повтор стоит сверху; нет доступа к ней, ничего не выдумываем", async () => {
    const me = vi.fn().mockResolvedValue({ ...helper, admin_sections: ["clients", "finance"] });
    const extra = (status: number) => ({ me, listPaymentClients: vi.fn().mockResolvedValue({ total: 0, items: [] }), getDomainMove: vi.fn().mockRejectedValue(new ApiRequestError("x", status)) });
    const done = { progress: { done: 1, total: 1, steps: [{ key: "site", title: "Сайт добавлен", state: "done", who: null, text: "", after: [] }], articles: {}, pubs: {} } };
    const { unmount } = openCard(row(), extra(500), done);
    const again = await screen.findByRole("button", { name: /^Повторить проверку перехода/ });
    expect(screen.getByRole("region", { name: "Что мешает" }).contains(again)).toBe(true);
    expect(screen.queryByText("Все шаги пройдены.")).toBeNull();
    unmount();
    const none = extra(403);
    openCard(row(), none, done);
    await waitFor(() => expect(none.getDomainMove).toHaveBeenCalled());
    expect(await screen.findByText("Все шаги пройдены.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Повторить проверку перехода/ })).toBeNull();
  });

  it("новая карточка перехода: пока исходная есть, управляют из нее; сбой источника не соседствует с «все хорошо»", async () => {
    const getDomainMove = vi.fn().mockResolvedValue({ available: false, pending: { id: "7", url: "" } });
    const api = { getDomainMove, me: vi.fn().mockResolvedValue({ ...helper, admin_sections: ["clients", "finance"] }), listPaymentClients: vi.fn().mockResolvedValue({ total: 0, items: [] }) };
    const { unmount } = openCard(row({ domain_move: "pending", domain_move_source_id: "5", domain_move_source_deleted: false }), api);
    expect((await screen.findByRole("link", { name: "Открыть исходную карточку" })).getAttribute("href")).toBe("/admin/clients/5");
    expect(getDomainMove).not.toHaveBeenCalled();
    unmount();
    const done = { done: 1, total: 1, steps: [{ key: "site", title: "Сайт добавлен", state: "done", who: null, text: "", after: [] }], articles: {}, pubs: {} };
    // и вместе с незакрытым делом: без зеленой метки те же слова остались бы обычным текстом
    openCard(row({ summary: summary("7", { gaps: [{ code: "review_articles", who: "me", count: 2 }] }) }), {}, { progress: done, problems: [{ where: "metrika", reason: "refresh_rejected" }] });
    expect(await screen.findByRole("list", { name: "Где проблема" })).toBeTruthy();
    expect(screen.getByText("2 статьи на согласовании")).toBeTruthy();
    expect(screen.queryByText("Все работает")).toBeNull();
    expect(screen.queryByText("Все шаги пройдены.")).toBeNull();
  });

  it("пауза с причиной и автором видна сразу и названа один раз, кодов нет; сводка не прочиталась, так и сказано", async () => {
    openCard(row({ summary: null, site_url: "https://a.ru", publishing_paused: { at: "2026-12-10T10:00:00Z", by: "client", reason: "Ждем до января" } }), {}, { problems: [{ where: "paused", reason: "client" }] });
    const now = within(await screen.findByRole("region", { name: "Что мешает" }));
    expect(now.getByText(/поставил клиент\. Причина: Ждем до января/)).toBeTruthy();
    expect(screen.getAllByText(/Публикации на паузе/)).toHaveLength(1);
    expect(now.queryByRole("list", { name: "Где проблема" })).toBeNull();
    expect(now.getByText(/^Сводка сайта не прочиталась/)).toBeTruthy();
    cleanup();
    openCard(row({ summary: summary("7"), publishing_paused: { at: "2026-12-10T10:00:00Z", by: "admin", reason: null } }));
    expect(await screen.findByText(/поставила команда\. Причина не указана/)).toBeTruthy();
    expect(screen.queryByText("Все работает")).toBeNull();
    expect(screen.getAllByText(/Публикации на паузе/)).toHaveLength(1);
  });

  it("раскрыто одно; тариф изменили и закрыли верхней кнопкой: карточка перечитана, клавиатура осталась в «Действиях»", async () => {
    const plans = [{ id: "p1", title: "Старт", articles_per_month: 10, term_months: 3, price_minor: 1_000_000, active: true }];
    const none = { package: null, ends_on: null, months: [], totals: null, after_term: null, pipeline: null, reasons: [], previous: [], plans, client: { internal: false, status: null, status_changed_at: null } };
    const getClientOverview = vi.fn().mockResolvedValue(card(row({ summary: summary("7", { group: "act", next: { code: "no_package" } }) })));
    const assignClientPackage = vi.fn().mockResolvedValue(none);
    openCard(row(), { getClientOverview, assignClientPackage, me: vi.fn().mockResolvedValue({ ...helper, admin_sections: ["clients", "finance"] }),
      getClientPackage: vi.fn().mockResolvedValue(none), listPaymentClients: vi.fn().mockResolvedValue({ total: 0, items: [] }), getDomainMove: vi.fn().mockResolvedValue({ available: false, pending: null }) });
    fireEvent.click(await screen.findByRole("button", { name: "Пауза a.ru" }));
    expect(screen.getByRole("region", { name: "Пауза a.ru" })).toBeTruthy();
    const top = () => within(screen.getByRole("region", { name: "Что мешает" })).getByRole("button", { name: /^(Назначить|Скрыть|Закрыть|Свернуть)/ });
    fireEvent.click(top());
    expect(screen.queryByRole("region", { name: "Пауза a.ru" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Пауза a.ru" }));
    expect(screen.queryByRole("button", { name: "Назначить тариф" })).toBeTruthy(); // окно тарифа закрылось
    fireEvent.click(top());
    const box = within(screen.getByRole("region", { name: "Тариф клиента" }));
    await box.findByRole("radio", { name: /Старт/ });
    fireEvent.click(box.getByRole("button", { name: /^Назначить/ }));
    await waitFor(() => expect(assignClientPackage).toHaveBeenCalled());
    await waitFor(() => expect(box.queryByText(/Сохраняем|Назначаем/)).toBeNull());
    expect(getClientOverview).toHaveBeenCalledTimes(1);
    fireEvent.click(top());
    await waitFor(() => expect(getClientOverview).toHaveBeenCalledTimes(2));
    await screen.findByRole("region", { name: "Действия" });
    expect(screen.getByRole("region", { name: "Действия" }).contains(document.activeElement)).toBe(true);
  });

  it("мешающий шаг назван: зеленого «Все работает» рядом нет; ничего не мешает, оно есть", async () => {
    const step = (state: string) => ({ progress: { done: 1, total: 2, steps: [{ key: "site", title: "Сайт добавлен", state, who: state === "blocked" ? "client" : null, text: "", after: [] }], articles: {}, pubs: {} } });
    const { unmount } = openCard(row({ summary: summary("7") }), {}, step("blocked"));
    expect(await screen.findByText("Шаг «Сайт добавлен»")).toBeTruthy();
    expect(screen.queryByText("Все работает")).toBeNull();
    unmount();
    openCard(row({ summary: summary("7") }), {}, step("done"));
    expect(await screen.findByText("Все работает")).toBeTruthy();
  });

  it("сайт открыт сотруднику: «Открыть кабинет» без причины, входа как поддержка нет; без адреса остается поддержка", async () => {
    const selectProject = vi.fn().mockResolvedValue(project("7"));
    const me = vi.fn().mockResolvedValue({ ...helper, projects: [project("7", { role: "team_viewer", lead: "Дарина" })] });
    const { unmount } = openCard(row(), { me, selectProject });
    fireEvent.click(await screen.findByRole("button", { name: "Открыть кабинет" }));
    expect(screen.queryByText("Войти как поддержка")).toBeNull();
    await waitFor(() => expect(selectProject).toHaveBeenCalledWith("7"));
    unmount();
    openCard(row({ site_url: null }), { me });
    expect(await screen.findByText("Войти как поддержка")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Открыть кабинет" })).toBeNull();
  });

  it("«Где появиться»: без адреса сайта кнопки нет; проект назван адресом: в письме автору сайт не повторяется", async () => {
    const answer = normalizeAiPlaces({ panel_version: null, runs: [], ok_answers: 0, by_class: { own: { answers: 0 } }, domains: [], total_domains: 0 }, { items: [], competitors_listed: 0 }, null);
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const { unmount } = openCard(row({ site_url: null }));
    await screen.findByRole("button", { name: /^Метка и архив/ });
    expect(screen.queryByRole("button", { name: /^Где появиться/ })).toBeNull();
    unmount();
    openCard(row({ name: "lotos.ru", site_url: "https://lotos.ru" }), { getAiPlaces: vi.fn().mockResolvedValue(answer) });
    fireEvent.click(await screen.findByRole("button", { name: /^Где появиться/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Скопировать письмо автору" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(expect.stringContaining("Наш сайт lotos.ru")));
  });

  it("ссылка из оповещения о поиске открывает страницы этого сайта в кабинете один раз; чужой или закрытый кабинет: остается карточка", async () => {
    const selectProject = vi.fn().mockResolvedValue(project("7"));
    const me = vi.fn().mockResolvedValue({ ...helper, projects: [project("7")] });
    const at = (over: Record<string, unknown>) => mount({ getClientOverview: vi.fn().mockResolvedValue(card(row())), selectProject, ...over }, "/admin/clients/7/search");
    const { unmount } = at({ me });
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/analytics?tab=pages#team-tools"));
    expect(selectProject.mock.calls).toEqual([["7"]]);
    unmount();
    for (const projects of [[], [project("7", { role: "team_viewer", lead: "Дарина" })]]) {
      const page = at({ me: vi.fn().mockResolvedValue({ ...helper, projects }) });
      expect(await screen.findByRole("region", { name: "Что мешает" })).toBeTruthy();
      expect(screen.getByTestId("where").textContent).toBe("/admin/clients/7/search");
      page.unmount();
    }
    expect(selectProject).toHaveBeenCalledTimes(1);
    // без /search карточка остается карточкой и у того, кто ведет сайт
    mount({ getClientOverview: vi.fn().mockResolvedValue(card(row())), selectProject, me }, "/admin/clients/7");
    expect(await screen.findByRole("region", { name: "Что мешает" })).toBeTruthy();
    expect(await screen.findByRole("button", { name: "Открыть кабинет" })).toBeTruthy();
    expect(screen.getByTestId("where").textContent).toBe("/admin/clients/7");
    expect(selectProject).toHaveBeenCalledTimes(1);
  });

  it("ссылка о формате статей открывает его сразу, без поиска по карточке (Issue #1020)", async () => {
    const getClientRepoAccess = vi.fn().mockResolvedValue({ status: "none", reason: null, repo: null, checked_at: null, format: null, proposal: null });
    const at = (path: string) => mount({ getClientOverview: vi.fn().mockResolvedValue(card(row())), getClientRepoAccess }, path);
    const { unmount } = at("/admin/clients/7");
    expect(await screen.findByRole("region", { name: "Что мешает" })).toBeTruthy();
    expect(getClientRepoAccess).not.toHaveBeenCalled();
    unmount();
    at("/admin/clients/7/format");
    const panel = await screen.findByTestId("repo-format");
    expect(panel.closest("details")!.open).toBe(true);
    expect(getClientRepoAccess.mock.calls).toEqual([["7"]]);
  });

  it("следующий шаг тот же, что в строке: «Назначить» открывает тариф в этой карточке, ссылки карточки на саму себя нет", async () => {
    const plans = [{ id: "p1", title: "Старт", articles_per_month: 10, term_months: 3, price_minor: 1_000_000, active: true }];
    const none = { package: null, ends_on: null, months: [], totals: null, after_term: null, pipeline: null, reasons: [], previous: [], plans, client: { internal: false, status: null, status_changed_at: null } };
    const me = vi.fn().mockResolvedValue({ ...helper, admin_sections: ["clients", "finance"] });
    const next = (code: string, over = {}) => row({ summary: summary("7", { group: "act", next: { code }, ...over }) });
    const { unmount } = openCard(next("no_package"), { me, getClientPackage: vi.fn().mockResolvedValue(none), listPaymentClients: vi.fn().mockResolvedValue({ total: 0, items: [] }) });
    const now = within(await screen.findByRole("region", { name: "Что мешает" }));
    expect(now.getByText("Тариф не назначен")).toBeTruthy();
    fireEvent.click(now.getByRole("button", { name: "Назначить" }));
    expect(await within(screen.getByRole("region", { name: "Тариф клиента" })).findByRole("radio", { name: /Старт/ })).toBeTruthy();
    unmount();
    openCard(next("suspended", { group: "stopped" }));
    const stopped = within(await screen.findByRole("region", { name: "Что мешает" }));
    expect(stopped.getByText("Работы приостановлены")).toBeTruthy();
    expect(stopped.queryByRole("button")).toBeNull();
  });

  it("результат отстает от обычного срока: команда видит пометку, без отставания ее нет", async () => {
    const { unmount } = openCard(row(), {}, { outlook_behind: 120 });
    expect(await screen.findByText("Проверьте результат")).toBeTruthy();
    expect(screen.getByText(/с первой статьи прошло дней: 120/)).toBeTruthy();
    unmount();
    openCard(row(), {}, { outlook_behind: null });
    await screen.findByRole("region", { name: "Что мешает" });
    expect(screen.queryByText("Проверьте результат")).toBeNull();
  });

  it("фактов не хватит на оплаченные статьи: строка с числами, вопросы и что делать дальше", async () => {
    const facts = { enough: 11, need: 30, wait: null, asked_at: null, questions: ["Кухни: сколько времени проходит от заявки до готового результата?"] };
    const line = "Фактов хватит на 11 статей из 30. Что спросить";
    for (const [over, next] of [[{}, /уйдут клиенту кнопкой/], [{ asked_at: "2026-12-29T09:00:00Z" }, /спросили 29.12.2026, ждем ответа/], [{ wait: "finds" }, /разберите найденное/], [{ wait: "site" }, /Сначала прочитаем сайт/]] as const) {
      const { unmount } = openCard(row(), {}, { facts: { ...facts, ...over } });
      expect(await screen.findByText(line)).toBeTruthy();
      expect(screen.getByText(facts.questions[0])).toBeTruthy();
      expect(screen.getByText(next)).toBeTruthy();
      unmount();
    }
    const { unmount } = openCard(row(), {}, { facts: { ...facts, enough: 23 } });
    expect(await screen.findByText(/хватит на 23 статьи из 30/)).toBeTruthy();
    unmount();
    openCard(row(), {}, { facts: null });
    await screen.findByRole("region", { name: "Что мешает" });
    expect(screen.queryByText(/Фактов хватит/)).toBeNull();
  });

  it("сводка не прочиталась: готовность аналитики и публикации стоит сверху, а не пропадает", async () => {
    openCard(row());
    const now = within(await screen.findByRole("region", { name: "Что мешает" }));
    expect(now.getByText("Аналитика:")).toBeTruthy();
    expect(now.getByText("Публикация статей:")).toBeTruthy();
  });

  it("slug виден, у обычного админа кнопки переименования нет", async () => {
    openCard(row({ slug: "lida" }));
    expect(await screen.findByText("lida")).toBeTruthy();
    expect(screen.queryByText("Переименовать")).toBeNull();
  });

  it("суперадмин переименовывает: проверка формы, отправка, обновление карточки", async () => {
    const rename = vi.fn().mockResolvedValue({ slug: "lida", previous: "c-00000007" });
    const getClientOverview = vi.fn().mockResolvedValue(card(row(), { can_rename_slug: true }));
    mount({ getClientOverview, renameClientSlug: rename }, "/admin/clients/7");
    fireEvent.click(await screen.findByText("Переименовать"));
    const save = screen.getByRole("button", { name: "Сохранить" }) as HTMLButtonElement;
    fireEvent.change(screen.getByLabelText("Новый slug"), { target: { value: "Лида" } });
    expect(save.disabled).toBe(true);
    expect(screen.getByRole("alert").textContent).toMatch(/От 3 до 32 знаков/);
    fireEvent.change(screen.getByLabelText("Новый slug"), { target: { value: "lida" } });
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    await vi.waitFor(() => expect(rename).toHaveBeenCalledWith("7", "lida"));
    await vi.waitFor(() => expect(getClientOverview).toHaveBeenCalledTimes(2));
  });

  it("привязанный клиент: вместо кнопки причина словами, запрос не уходит", async () => {
    const rename = vi.fn();
    openCard(row({ slug_locked: "slug_has_articles" }), { renameClientSlug: rename }, { can_rename_slug: true });
    expect(await screen.findByText(/уже есть статьи/)).toBeTruthy();
    expect(screen.queryByText("Переименовать")).toBeNull();
    expect(rename).not.toHaveBeenCalled();
  });

  it("отказ сервера показан словами, поле остается; нужен свежий вход: поле кода", async () => {
    const rename = vi.fn().mockRejectedValueOnce(new ApiRequestError("slug_taken", 409)).mockRejectedValue(new ApiRequestError("reauth_required", 403));
    mount({ getClientOverview: vi.fn().mockResolvedValue(card(row(), { can_rename_slug: true })), renameClientSlug: rename }, "/admin/clients/7");
    fireEvent.click(await screen.findByText("Переименовать"));
    fireEvent.change(screen.getByLabelText("Новый slug"), { target: { value: "lida" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    expect(await screen.findByText("Такое имя уже занято другим клиентом.")).toBeTruthy();
    expect((screen.getByLabelText("Новый slug") as HTMLInputElement).value).toBe("lida");
    fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    expect(await screen.findByLabelText("Код из приложения")).toBeTruthy();
  });

  it("у клиента без сайта кнопки «Формат статьи» нет", async () => {
    openCard(row({ site_url: null }));
    await screen.findByText("Войти как поддержка");
    expect(within(document.body).queryByRole("button", { name: "Формат статьи" })).toBeNull();
  });
});

describe("Клиенты: владелец, почта, контакт и дубли (решение 949)", () => {
  it("строка различает «ждет подтверждения» и «почта из Яндекс ID», имя владельца видно, адрес ожидающий не показан", async () => {
    const pending = item("21", { owner: { ...owner, email: null, email_state: "pending", login_methods: ["yandex"], name: "Анна" }, owner_state: "pending" });
    const ya = item("22", { owner: { ...owner, email: null, email_state: "yandex_only", yandex_email: "anna@yandex.example", login_methods: ["yandex"] }, owner_state: "yandex_only" });
    mount({ listClients: vi.fn().mockResolvedValue(list([pending, ya])) });
    for (const x of await screen.findAllByRole("button", { name: "Еще a.ru" })) fireEvent.click(x);
    expect(screen.getByText("Владелец: Анна, почта ждет подтверждения")).toBeTruthy();
    expect(screen.getByText("Владелец: anna@yandex.example (из Яндекс ID)")).toBeTruthy();
  });

  it("возможный дубль: отметка в строке и фильтр уходит на сервер", async () => {
    const a = item("31", { site_url: "https://echo.example", duplicates: ["32"] });
    const listClients = vi.fn().mockResolvedValue(list([a], { counts: { ...counts, dup: 1 } }));
    mount({ listClients });
    expect(await screen.findByText("Возможный дубль")).toBeTruthy();
    fireEvent.click(screen.getByRole("checkbox", { name: "Возможные дубли · 1" }));
    await vi.waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ dup: true })));
  });

  it("без дублей фильтра «Возможные дубли» нет: таблица не перегружена", async () => {
    mount({ listClients: vi.fn().mockResolvedValue(list([item("33")])) });
    expect(await screen.findByRole("link", { name: "a.ru" })).toBeTruthy();
    expect(screen.queryByRole("checkbox", { name: /Возможные дубли/ })).toBeNull();
  });

  it("ссылка на дубль прокручивает к нему, когда карточка загрузилась; без якоря страница остается сверху", async () => {
    const scroll = vi.fn(function (this: Element) { return this.id; });
    const before = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = scroll as unknown as typeof before;
    try {
      const api = { getClientOverview: vi.fn().mockResolvedValue(card(item("7"), { duplicates: [dup("7"), dup("8")] })) };
      const { unmount } = mount(api, "/admin/clients/7");
      await screen.findByText("Возможный дубль");
      expect(scroll).not.toHaveBeenCalled();
      unmount();
      mount(api, "/admin/clients/7#dups");
      await screen.findByText("Возможный дубль");
      await waitFor(() => expect(scroll.mock.results.map((r) => r.value)).toEqual(["dups"])); // прокрутка идет после показа
    } finally {
      Element.prototype.scrollIntoView = before;
    }
  });

  it("карточка: сравнение дублей фактами и порядок решения без удаления", async () => {
    const row = item("41", { duplicates: ["42"] });
    openCard(row, {}, { duplicates: [dup("41"), dup("42", { owner: null, history_days: 3, brief: false })] });
    const table = await screen.findByRole("table", { name: "Сравнение клиентов с одним сайтом" });
    expect(within(table).getByText("Дней истории чисел: 90")).toBeTruthy();
    expect(within(table).getByText("Дней истории чисел: 3")).toBeTruthy();
    expect(within(table).getByRole("link", { name: "Клиент 42" })).toBeTruthy();
    expect(screen.getByText(/Само ничего не объединяется и не удаляется/)).toBeTruthy();
    expect(screen.getByText(/только по заявке владельца штатной процедурой удаления данных/)).toBeTruthy();
  });

  it("карточка: контакт сохраняется, ошибка формата телефона понятна", async () => {
    const setClientContacts = vi.fn().mockRejectedValueOnce(new ApiRequestError("bad_phone", 422)).mockResolvedValue({ contacts: null, changed: true });
    const row = item("51");
    openCard(row, { setClientContacts });
    fireEvent.click(await screen.findByRole("button", { name: "Добавить контакт" }));
    fireEvent.change(screen.getByLabelText("Имя контактного лица"), { target: { value: "  Петр  " } });
    fireEvent.change(screen.getByLabelText("Телефон"), { target: { value: "12" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText(/не меньше 5 цифр/)).toBeTruthy();
    expect(setClientContacts).toHaveBeenCalledWith("51", { name: "Петр", phone: "12" }); // пустая почта не менялась
  });

  it("карточка: правка шлет только измененное поле, «Отмена» сбрасывает набранное", async () => {
    const setClientContacts = vi.fn().mockResolvedValue({ contacts: null, changed: true });
    openCard(item("52"), { setClientContacts }, { contacts: { name: "Ольга", email: "office@a.example", phone: "+7 000 555-01-23", updated_at: null } });
    fireEvent.click(await screen.findByRole("button", { name: "Изменить контакт" }));
    fireEvent.change(screen.getByLabelText("Телефон"), { target: { value: "999" } });
    fireEvent.click(screen.getByRole("button", { name: "Отмена" }));
    fireEvent.click(screen.getByRole("button", { name: "Изменить контакт" }));
    expect((screen.getByLabelText("Телефон") as HTMLInputElement).value).toBe("+7 000 555-01-23");
    fireEvent.change(screen.getByLabelText("Имя контактного лица"), { target: { value: "Ольга Петрова" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(setClientContacts).toHaveBeenCalledWith("52", { name: "Ольга Петрова" }));
  });

  it("карточка: контакт показан, почта из Яндекс ID подписана как не подтвержденная", async () => {
    const row = item("61", { owner: { ...owner, email: null, email_state: "yandex_only", yandex_email: "ivan@yandex.example", login_methods: ["yandex"], name: "Иван" } });
    openCard(row, {}, { contacts: { name: "Ольга", email: "office@a.example", phone: "+7 000 555-01-23", updated_at: null } });
    expect(await screen.findByText("Ольга")).toBeTruthy();
    expect(screen.getByText("+7 000 555-01-23")).toBeTruthy();
    expect(within(screen.getByRole("region", { name: "Контакты и доступы" })).getByText("ivan@yandex.example")).toBeTruthy(); // один раз и не в «Техническом»
    expect(screen.getByText(/кодом не подтверждена, для входа не используется/)).toBeTruthy();
    expect(screen.getByText("Иван")).toBeTruthy();
    cleanup();
    const closed = card(row);
    openCard(row, {}, { owner: { ...closed.owner, disabled: true } });
    expect(await screen.findByText(/вход отключен/)).toBeTruthy();
  });

  it("разбор: старый ответ без новых полей не выдумывает «ждет подтверждения» и дублей", () => {
    const r = normalizeAdminClients({ total: 2, items: [item("71"), item("72", { owner: { ...owner, email: null } })] });
    expect(r.items.map((x) => x.owner_state)).toEqual(["verified", "no_email"]);
    expect(r.items.every((x) => x.duplicates?.length === 0)).toBe(true);
    const c = normalizeClientCard({ ...card(item("73", { owner: null })), contacts: { name: " ", email: "нет", phone: null } });
    expect(c.owner_state).toBe("absent");
    expect(c.contacts).toBeNull();
    expect(c.duplicates).toEqual([]);
  });
});

describe("Клиенты: отборы одного списка", () => {
  const Back = () => {
    const go = useNavigate();
    return <button onClick={() => go(-1)}>История назад</button>;
  };
  const open = (path: string, over: Record<string, unknown> = {}) => render(
    <ApiProvider api={{ ...noDeletions, me: vi.fn().mockResolvedValue(helper), listClients: vi.fn().mockResolvedValue(list([item("1")])), ...over } as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={["/", path]}>
          <Back />
          <Routes><Route path="/admin/clients/*" element={<Screen />} /></Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  const chosen = () => within(screen.getByRole("group", { name: "Каких клиентов показать" })).getAllByRole("button").find((b) => b.getAttribute("aria-pressed") === "true")?.getAttribute("aria-label")?.replace(/ \d+$/, "");

  it("«Что стоит»: те же строки, под каждой ее остановки; первыми те, кто ждет дольше", async () => {
    const stalls = [{ step: "x", title: "Статьи выходят на сайте", text: "Ждут согласования.", who: "client", since: null, hours: 96 }, { step: "y", title: "Темы статей", text: "", who: "team", since: null, hours: 5 }];
    const listClients = vi.fn().mockResolvedValue(list([item("1", { stalls })], { counts: { ...counts, views: { all: 7, mine: 2, stalls: 1 } } }));
    open("/admin/clients", { listClients });
    await line("a.ru");
    expect(screen.queryByRole("list", { name: "Что стоит: a.ru" })).toBeNull(); // остановки видны только в своем отборе
    expect(screen.getByRole("button", { name: "Все 7" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Мои 2" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Что стоит 1" }));
    const box = within(await screen.findByRole("list", { name: "Что стоит: a.ru" }));
    expect(box.getAllByRole("listitem").map((x) => x.textContent)).toEqual(["Статьи выходят на сайте Ждем клиента 4 дн.Ждут согласования.", "Темы статей За Echo AI 5 ч"]);
    expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ view: "stalls", sort: "waiting", dir: "asc" }));
    expect((await line("a.ru")).getByRole("link", { name: "a.ru" })).toBeTruthy();
  });

  it("пустые отборы говорят, чего именно нет", async () => {
    const listClients = vi.fn().mockResolvedValue(list([]));
    const { unmount } = open("/admin/clients?tab=stalls", { listClients });
    expect(await screen.findByText("По клиентам ничего не стоит.")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Куда присылать" })).toBeNull(); // чат выбирает только владелец
    unmount();
    open("/admin/clients?tab=sites", { listClients });
    expect(await screen.findByText("Сайтов, которые ведете вы, пока нет.")).toBeTruthy();
  });

  it("из пустого отбора в другой: пока грузится, «клиентов нет» не говорим", async () => {
    let done!: (v: unknown) => void;
    const listClients = vi.fn().mockResolvedValueOnce(list([])).mockReturnValue(new Promise((r) => { done = r; }));
    open("/admin/clients?tab=sites", { listClients });
    await screen.findByText("Сайтов, которые ведете вы, пока нет.");
    fireEvent.click(screen.getByRole("button", { name: /^Все/ }));
    await waitFor(() => expect(listClients).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(/пока нет/)).toBeNull();
    await act(async () => { done(list([item("1")])); });
    expect(await line("a.ru")).toBeTruthy();
  });

  it("«Пригласить без сайта» под списком, а при возврате из оплаты над ним", async () => {
    for (const [path, before] of [["/admin/clients", false], ["/admin/clients?invite=c9", true]] as const) {
      open(path);
      const invite = await screen.findByText("Пригласить без сайта");
      const filters = screen.getByRole("group", { name: "Каких клиентов показать" });
      expect(Boolean(invite.compareDocumentPosition(filters) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(before);
      cleanup();
    }
  });

  it("каждый обратный порядок из старой ссылки уходит на сервер", async () => {
    for (const sort of ["domain:desc", "waiting:desc", "visits:asc", "plan:asc", "lead:desc", "stage:desc"]) {
      const listClients = vi.fn().mockResolvedValue(list([item("1")]));
      open(`/admin/clients?sort=${sort}`, { listClients });
      const [name, dir] = sort.split(":");
      await waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ sort: name, dir })));
      cleanup();
    }
  });

  it("в сортировке нет обратных пар: обратный порядок дает столбец, старая ссылка работает", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1")]));
    const { unmount } = open("/admin/clients", { listClients });
    await line("a.ru");
    const names = () => within(screen.getByRole("combobox", { name: "Сортировка" })).getAllByRole("option").map((o) => o.textContent);
    expect(names()).toHaveLength(11);
    fireEvent.click(screen.getByRole("button", { name: "Ведет" }));
    fireEvent.click(await screen.findByRole("button", { name: /^Ведет/, pressed: true }));
    await waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ sort: "lead", dir: "desc" })));
    expect(names()).toContain("По сотруднику, с конца");
    unmount();
    open("/admin/clients?sort=visits:asc", { listClients });
    await waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ sort: "visits", dir: "asc" })));
  });

  it("«Назад» из карточки возвращает на тот же отбор", async () => {
    open("/admin/clients", { getClientOverview: vi.fn().mockResolvedValue(card(item("1"))) });
    fireEvent.click(await screen.findByRole("button", { name: /^Что стоит/ }));
    fireEvent.click(await screen.findByRole("link", { name: "a.ru" }));
    expect((await screen.findByRole("link", { name: "← Клиенты" })).getAttribute("href")).toBe("/admin/clients");
    fireEvent.click(screen.getByRole("button", { name: "История назад" }));
    await line("a.ru");
    expect(chosen()).toBe("Что стоит");
  });

  it.each([["", "Все"], ["?q=вент", "Все"], ["?problem=1", "Все"], ["#all-clients", "Все"], ["?tab=all", "Все"], ["?tab=sites", "Мои"], ["?tab=stalls", "Что стоит"], ["?tab=wait", "Ждем клиента"], ["?tab=tests", "Тесты"]])("прежний адрес «%s» открывает отбор «%s»", async (tail, name) => {
    open("/admin/clients" + tail);
    await line("a.ru");
    expect(chosen()).toBe(name);
  });

  it("набрали поиск и сразу сменили отбор: он остается, поиск не теряется", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1")]));
    open("/admin/clients", { listClients });
    await line("a.ru");
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "vent" } });
    fireEvent.click(screen.getByRole("button", { name: /^Что стоит/ }));
    await waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ q: "vent", view: "stalls" })));
    expect(chosen()).toBe("Что стоит");
  });

  it("в списке видно, кто ведет сайт, какой наш и какой тестовый", async () => {
    const staff = (name: string | null, email: string) => ({ ...owner, name, email, is_staff: true });
    const rows = [item("1", { site_url: "https://one.example", owner: staff("Дарина", "d@example.test"), test: true }), item("2", { site_url: "https://two.example", internal: true, owner: staff("Дарина", "d@example.test") }),
      item("3", { site_url: "https://three.example", owner: staff("Я", "me@example.test") }), item("4", { site_url: "https://four.example", owner: staff(null, "helper@example.test") })];
    open("/admin/clients", { me: vi.fn().mockResolvedValue({ ...helper, projects: [project("3")] }), listClients: vi.fn().mockResolvedValue(normalizeAdminClients(list(rows))) });
    const tags = async (site: string) => [...(await screen.findByRole("article", { name: `Сайт ${site}` })).querySelectorAll(".site-name .badge")].map((b) => b.textContent);
    const lead = async (site: string) => (await screen.findByRole("article", { name: `Сайт ${site}` })).querySelector(".cl-lead")!.textContent;
    expect(await tags("one.example")).toEqual(["Тест"]);
    expect(await tags("two.example")).toEqual(["Наш сайт"]);
    expect(await tags("three.example")).toEqual([]);
    expect([await lead("one.example"), await lead("two.example"), await lead("three.example")]).toEqual(["Ведет: Дарина", "Ведет: Дарина", "Ведет: Вы"]);
    expect(await lead("four.example")).toBe("Ведет: helper"); // имени нет: начало почты, как в «Моих сайтах»
  });

  it("чего не хватает, видно в строке вместе с переходом; все хорошо горит зеленым", async () => {
    const all = { yandex: "on", google: "on", site: "on", telegram: "on", vk: "on" };
    const rows = [item("1", { site_url: "https://one.example", summary: summary("1", { group: "act", next: { code: "ask_access" }, gaps: [{ code: "approve_brief", who: "me" }] }) }),
      item("2", { site_url: "https://two.example", summary: summary("2", { services: all }) }),
      item("3", { site_url: "https://three.example", summary: summary("3", { services: all, gaps: [{ code: "approve_brief", who: "me" }] }) })];
    open("/admin/clients", { me: vi.fn().mockResolvedValue({ ...helper, platform_role: "super_admin" }), listClients: vi.fn().mockResolvedValue(list(rows)),
      getClientOverview: vi.fn().mockReturnValue(new Promise(() => {})) });
    const two = await more("two.example"), three = await line("three.example");
    for (const text of ["Все работает", "Все подключено"]) expect(two.getByText(text).className).toContain("badge ok");
    expect(three.getByText("Все работает").className).not.toContain("badge"); // есть незакрытое дело: зеленого шага нет
    const one = await line("one.example");
    expect(one.getByText("Сведения о компании ждут проверки").className).toContain("site-act");
    fireEvent.click(one.getByRole("button", { name: "Сведения о компании ждут проверки" }));
    expect(await screen.findByLabelText("Загружаем карточку клиента")).toBeTruthy();
  });

  it("из строки: метка и архив, после архива «Вернуть»; платящего клиента не убрать", async () => {
    const setClientTest = vi.fn().mockResolvedValue(undefined);
    const setClientArchived = vi.fn().mockRejectedValueOnce(new ApiRequestError("client_pays", 409)).mockResolvedValue(undefined);
    const listClients = vi.fn().mockResolvedValue(list([item("1")]));
    open("/admin/clients", { listClients, setClientTest, setClientArchived });
    fireEvent.click((await more("a.ru")).getByRole("button", { name: "Метка и архив a.ru" }));
    const box = () => within(screen.getByRole("group", { name: "Метка и архив a.ru" }));
    fireEvent.change(box().getByRole("combobox"), { target: { value: "not_client" } });
    await waitFor(() => expect(listClients).toHaveBeenCalledTimes(2));
    expect(setClientTest).toHaveBeenCalledWith("1", true, "not_client");
    fireEvent.click(box().getByRole("button", { name: "Убрать в архив" }));
    expect(await screen.findByText(/действует платный тариф/)).toBeTruthy();
    expect(screen.queryByText(/убран в архив/)).toBeNull();
    fireEvent.click(box().getByRole("button", { name: "Убрать в архив" }));
    expect(await screen.findByText("a.ru убран в архив.")).toBeTruthy();
    await waitFor(() => expect(listClients).toHaveBeenCalledTimes(3)); // список перечитывает эффект, он идет после надписи
    fireEvent.click(screen.getByRole("button", { name: "Вернуть" }));
    await waitFor(() => expect(screen.queryByText("a.ru убран в архив.")).toBeNull());
    expect(setClientArchived.mock.calls).toEqual([["1", true], ["1", true], ["1", false]]);
  });

  it("скрыть сайт от администраторов может только владелец: отметка, метка в строке, причина отказа", async () => {
    const setClientHidden = vi.fn().mockRejectedValueOnce(new ApiRequestError("client_pays", 409)).mockRejectedValueOnce(new ApiRequestError("client_shared", 409)).mockResolvedValue(undefined);
    const rows = (hidden: boolean) => normalizeAdminClients(list([{ ...item("1"), hidden } as never, item("2", { site_url: "https://ours.example", internal: true })]));
    const listClients = vi.fn().mockResolvedValueOnce(rows(false)).mockResolvedValue(rows(true));
    const owner = { ...helper, platform_role: "super_admin" };
    const { unmount } = open("/admin/clients", { me: vi.fn().mockResolvedValue(owner), listClients, setClientHidden });
    expect((await line("a.ru")).queryByText("Скрыт")).toBeNull();
    fireEvent.click((await more("ours.example")).getByRole("button", { name: "Метка и архив ours.example" }));
    expect(screen.queryByRole("checkbox", { name: /^Скрыть/ })).toBeNull(); // в нашем сайте работает команда
    fireEvent.click((await more("a.ru")).getByRole("button", { name: "Метка и архив a.ru" }));
    const box = () => screen.getByRole<HTMLInputElement>("checkbox", { name: "Скрыть от остальных администраторов" });
    fireEvent.click(box());
    expect(await screen.findByText(/действует платный тариф/)).toBeTruthy();
    expect(box().checked).toBe(false);
    fireEvent.click(box());
    expect(await screen.findByText(/работает команда/)).toBeTruthy();
    fireEvent.click(box());
    await waitFor(() => expect(box().checked).toBe(true));
    expect((await line("a.ru")).getByText("Скрыт")).toBeTruthy();
    expect((await line("ours.example")).queryByText("Скрыт")).toBeNull();
    fireEvent.click(box());
    await waitFor(() => expect(setClientHidden.mock.calls).toEqual([["1", true], ["1", true], ["1", true], ["1", false]]));
    unmount();
    open("/admin/clients");
    fireEvent.click((await more("a.ru")).getByRole("button", { name: "Метка и архив a.ru" }));
    expect(screen.queryByRole("checkbox", { name: /^Скрыть/ })).toBeNull();
  });

  it("скрыть сайт можно и в карточке: только владельцу и не сайт компании", async () => {
    const show = (platform_role: string, over: object = {}) => {
      const setClientHidden = vi.fn().mockResolvedValue(undefined);
      const getClientOverview = vi.fn().mockResolvedValueOnce(card(item("1", over))).mockResolvedValue(card(item("1", { hidden: true })));
      return { setClientHidden, ...open("/admin/clients/1", { me: vi.fn().mockResolvedValue({ ...helper, platform_role }), getClientOverview, setClientHidden, getProjectHandoff: vi.fn().mockReturnValue(new Promise(() => {})) }) };
    };
    const first = show("super_admin");
    fireEvent.click(await screen.findByRole("button", { name: "Метка и архив a.ru" }));
    fireEvent.click(await screen.findByRole("checkbox", { name: "Скрыть от остальных администраторов" }));
    await waitFor(() => expect(document.querySelector(".site-tags")?.textContent).toBe("Скрыт"));
    expect(first.setClientHidden.mock.calls).toEqual([["1", true]]);
    first.unmount();
    for (const [role, over] of [["admin", { hidden: true }], ["super_admin", { internal: true }]] as [string, object][]) {
      const next = show(role, over);
      fireEvent.click(await screen.findByRole("button", { name: "Метка и архив a.ru" }));
      await screen.findByRole("combobox", { name: "Метка" });
      expect(screen.queryByRole("checkbox", { name: /^Скрыть/ })).toBeNull();
      next.unmount();
    }
    show("super_admin", { internal: true, hidden: true }); // отметка уже стоит: снять ее можно
    fireEvent.click(await screen.findByRole("button", { name: "Метка и архив a.ru" }));
    expect((await screen.findByRole<HTMLInputElement>("checkbox", { name: /^Скрыть/ })).checked).toBe(true);
  });

  it("отбор «Архив» есть, только когда в нем кто-то есть или он открыт", async () => {
    const { unmount } = open("/admin/clients");
    await line("a.ru");
    expect(screen.queryByRole("button", { name: /^Архив/ })).toBeNull();
    unmount();
    const listClients = vi.fn().mockResolvedValue(list([item("1", { archived: true })], { counts: { ...counts, views: { all: 3, mine: 0, stalls: 0, archive: 1 } } }));
    open("/admin/clients", { listClients });
    fireEvent.click(await screen.findByRole("button", { name: "Архив 1" }));
    await waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ view: "archive" })));
    fireEvent.click((await more("a.ru")).getByRole("button", { name: "Метка и архив a.ru" }));
    expect(screen.getByRole("button", { name: "Вернуть из архива" })).toBeTruthy();
  });

  it("«Развернутый»: действия и сервисы видны у каждой строки без «Еще», выбор помнит браузер", async () => {
    localStorage.clear();
    const { unmount } = open("/admin/clients");
    const box = await line("a.ru");
    expect(box.queryByRole("group", { name: "Действия a.ru" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Развернутый" }));
    expect(box.getByRole("group", { name: "Действия a.ru" })).toBeTruthy();
    expect(box.queryByRole("button", { name: "Еще a.ru" })).toBeNull();
    unmount();
    open("/admin/clients");
    const box2 = await line("a.ru");
    expect(box2.getByRole("group", { name: "Действия a.ru" })).toBeTruthy();
    fireEvent.click(box2.getByRole("button", { name: "Пауза a.ru" }));
    fireEvent.click(screen.getByRole("button", { name: "Простой" }));
    expect(screen.queryByRole("region", { name: "Пауза a.ru" })).toBeNull(); // без кнопки открытого блока не остается
    expect(localStorage.length).toBe(0);
  });

  it("чужой сайт: о сбое сервиса сказано, но кнопки нет; начат переход на другой домен, передачи нет; названа самая давняя остановка", async () => {
    const stall = (title: string, hours: number) => ({ step: title, title, text: "", who: "team", since: null, hours });
    const staff = { ...owner, name: "Дарина", email: "d@example.test", is_staff: true };
    const broken = summary("1", { group: "act", next: { code: "no_package" }, services: { yandex: "act", google: "off", site: "on", telegram: "off", vk: "off" } });
    const rows = [item("1", { owner: staff, summary: broken, stalls: [stall("Недавняя", 5), stall("Давняя", 96)] }),
      item("2", { site_url: "https://moved.example", owner: staff, domain_move: "pending", summary: summary("2") })];
    const boss = { ...helper, platform_role: "super_admin", projects: [project("2")] };
    open("/admin/clients", { me: vi.fn().mockResolvedValue(boss), listClients: vi.fn().mockResolvedValue(list(rows)) });
    const row = await more("a.ru");
    expect(row.getByText(/^Яндекс: /).tagName).toBe("SPAN");
    expect(row.getByText("Давняя: стоит 4 дн.")).toBeTruthy();
    expect(row.getByRole("button", { name: "Передать сотруднику a.ru" })).toBeTruthy();
    expect((await more("moved.example")).queryByRole("button", { name: /Передать сотруднику/ })).toBeNull();
  });

  it("вид списка у каждого входа свой: выбор коллеги в этом браузере чужой список не меняет", async () => {
    localStorage.clear();
    const { unmount } = open("/admin/clients");
    await line("a.ru");
    fireEvent.click(screen.getByRole("button", { name: "Развернутый" }));
    unmount();
    open("/admin/clients", { me: vi.fn().mockResolvedValue({ ...helper, user: { ...helper.user, id: "u-other" } }) });
    expect((await line("a.ru")).queryByRole("group", { name: "Действия a.ru" })).toBeNull();
    localStorage.clear();
  });

  it("поступления не загрузились: сверху так и сказано, а без права строки нет", async () => {
    const getReceiptsWaiting = vi.fn().mockRejectedValueOnce(new ApiRequestError("http_500", 500)).mockRejectedValue(new Error("сбой")); // и отказ сервера не «счет не выбран»
    const { unmount } = open("/admin/clients", { getReceiptsWaiting, me: vi.fn().mockResolvedValue({ ...helper, admin_sections: ["clients", "receipts"] }) });
    expect((await screen.findByRole("link", { name: "Поступления без клиента · не загрузилось" })).getAttribute("href")).toMatch(/receipts/);
    unmount();
    open("/admin/clients", { getReceiptsWaiting, me: vi.fn().mockResolvedValue({ ...helper, admin_sections: ["clients"] }) });
    await line("a.ru");
    expect(screen.queryByText(/Поступления без клиента/)).toBeNull();
  });

  it("счет Echo AI не выбран: это не сбой, сказано, кто выбирает; владельца ведем к выбору", async () => {
    const getReceiptsWaiting = vi.fn().mockRejectedValue(new ApiRequestError("account_not_chosen", 409));
    const { unmount } = open("/admin/clients", { getReceiptsWaiting, me: vi.fn().mockResolvedValue({ ...helper, admin_sections: ["clients", "receipts"] }) });
    expect((await screen.findByRole("link", { name: "Поступления без клиента · не выбран счет, его выбирает владелец" })).getAttribute("href")).toMatch(/receipts/);
    unmount();
    open("/admin/clients", { getReceiptsWaiting, me: vi.fn().mockResolvedValue({ ...helper, platform_role: "super_admin" }) });
    expect((await screen.findByRole("link", { name: "Поступления без клиента · не выбран счет" })).getAttribute("href")).toBe("/admin/telegram-bot#bank");
  });

  it("столбец сортирует, повторное нажатие меняет направление; этот выбор виден и в списке сортировок", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1")]));
    open("/admin/clients", { listClients });
    await line("a.ru");
    const last = (sort: string, dir: string) => waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ sort, dir })));
    const columns = () => within(screen.getByRole("group", { name: "Сортировка по столбцу" }));
    for (const [name, sort, first, second] of [["Клиент", "domain", "asc", "desc"], ["Что дальше", "waiting", "asc", "desc"], ["Визиты / 7 дн.", "visits", "desc", "asc"], ["Тариф", "plan", "desc", "asc"], ["Ведет", "lead", "asc", "desc"]]) {
      fireEvent.click(columns().getByRole("button", { name: name as string }));
      await last(sort, first);
      expect(screen.getByRole<HTMLSelectElement>("combobox", { name: "Сортировка" }).value).toBe(`${sort}:${first}`);
      fireEvent.click(await waitFor(() => columns().getByRole("button", { name: new RegExp(`^${name}.*по ${first === "asc" ? "возрастанию" : "убыванию"}$`), pressed: true })));
      await last(sort, second);
    }
  });

  it("«Ждем клиента» с остановками и сортировкой по ожиданию; «Тесты» предлагаем только владельцу", async () => {
    const views = { all: 7, mine: 2, stalls: 3, wait: 2, tests: 1 };
    const stalls = [{ step: "x", title: "Статьи выходят на сайте", text: "", who: "client", since: null, hours: 96 }];
    const listClients = vi.fn().mockResolvedValue(list([item("1", { stalls })], { counts: { ...counts, views } }));
    const { unmount } = open("/admin/clients", { listClients });
    expect((await line("a.ru")).getByText("Статьи выходят на сайте: ждем 4 дн.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Тесты/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Ждем клиента 2" }));
    expect(await screen.findByRole("list", { name: "Что стоит: a.ru" })).toBeTruthy();
    expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ view: "wait", sort: "waiting", dir: "asc" }));
    unmount();
    open("/admin/clients", { listClients, me: vi.fn().mockResolvedValue({ ...helper, platform_role: "super_admin" }) });
    fireEvent.click(await screen.findByRole("button", { name: "Ждем клиента 2" }));
    expect((await screen.findByRole("link", { name: "Куда присылать" })).getAttribute("href")).toBe("/admin/telegram-bot");
    fireEvent.click(await screen.findByRole("button", { name: "Тесты 1" }));
    await waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ view: "tests", sort: "created" })));
  });

  it("паузу ставят и снимают из строки, список перечитывается", async () => {
    const pauseClientPublishing = vi.fn().mockRejectedValueOnce(new ApiRequestError("server_error", 500)).mockResolvedValue(undefined), resumeClientPublishing = vi.fn().mockResolvedValue(undefined);
    const listClients = vi.fn().mockResolvedValueOnce(list([item("1")])).mockResolvedValue(list([item("1", { publishing_paused: { at: "2026-12-20T10:00:00Z", reason: "Отпуск", by: "admin" } })]));
    open("/admin/clients", { listClients, pauseClientPublishing, resumeClientPublishing });
    fireEvent.click((await more("a.ru")).getByRole("button", { name: "Пауза a.ru" }));
    const box = within(screen.getByRole("region", { name: "Пауза a.ru" }));
    expect(box.getByRole<HTMLButtonElement>("button", { name: "Поставить" }).disabled).toBe(true);
    fireEvent.change(box.getByLabelText("Причина паузы (обязательно)"), { target: { value: "Отпуск" } });
    fireEvent.click(box.getByRole("button", { name: "Поставить" }));
    expect(await box.findByRole("alert")).toBeTruthy();
    fireEvent.click(box.getByRole("button", { name: "Поставить" }));
    await waitFor(() => expect(pauseClientPublishing).toHaveBeenLastCalledWith("1", "Отпуск"));
    fireEvent.click(await screen.findByRole("button", { name: "Снять паузу a.ru" }));
    fireEvent.click(screen.getByRole("button", { name: "Снять паузу" }));
    await waitFor(() => expect(resumeClientPublishing).toHaveBeenCalledWith("1"));
    await waitFor(() => expect(listClients).toHaveBeenCalledTimes(3));
  });

  it("передать сотруднику из строки может только владелец и только проект сотрудника", async () => {
    const staff = { ...owner, name: "Дарина", is_staff: true };
    const rows = list([item("1", { owner: staff }), item("2", { site_url: "https://client.example" }), item("3", { site_url: "https://ours.example", internal: true, owner: staff })]);
    const getProjectHandoff = vi.fn().mockResolvedValue({ owner: { id: "d", name: "Дарина", login: null, problem: null }, staff: [{ id: "e", name: "Анна", login: null, problem: null }], reason: null, personal: [] });
    const { unmount } = open("/admin/clients", { listClients: vi.fn().mockResolvedValue(rows), getProjectHandoff, me: vi.fn().mockResolvedValue({ ...helper, platform_role: "super_admin" }) });
    for (const site of ["client.example", "ours.example"]) expect((await more(site)).queryByRole("button", { name: /^Передать сотруднику/ })).toBeNull();
    fireEvent.click((await more("a.ru")).getByRole("button", { name: "Передать сотруднику a.ru" }));
    expect(await screen.findByRole("combobox", { name: "Кому передать" })).toBeTruthy(); // форма открыта сразу
    expect(getProjectHandoff).toHaveBeenCalledWith("1");
    unmount();
    open("/admin/clients", { listClients: vi.fn().mockResolvedValue(rows) });
    expect((await more("a.ru")).queryByRole("button", { name: /^Передать сотруднику/ })).toBeNull();
  });

  it("сломанный необязательный сервис и несостоявшийся отчет видны в строке без «Еще»", async () => {
    const services = { yandex: "on", google: "on", site: "on", telegram: "act", vk: "off" };
    open("/admin/clients", { listClients: vi.fn().mockResolvedValue(list([item("1", { summary: summary("1", { group: "act", next: { code: "ask_access" }, services, report: { sent_at: null, problem: "failed", auto: true, connected: true } }) })])) });
    const box = await line("a.ru");
    expect(box.getByText("Telegram: нужно действие")).toBeTruthy();
    expect(box.getByText("Отчет: последняя отправка не прошла")).toBeTruthy();
  });

  it("сломанный профиль Threads виден в строке, неподключенный не упоминается", async () => {
    const services = (threads: string) => ({ yandex: "on", google: "on", site: "on", telegram: "on", vk: "on", threads });
    open("/admin/clients", { listClients: vi.fn().mockResolvedValue(list([
      item("1", { site_url: "https://one.example", summary: summary("1", { group: "act", next: { code: "ask_access" }, services: services("act") }) }),
      item("2", { site_url: "https://two.example", summary: summary("2", { group: "act", next: { code: "ask_access" }, services: services("off") }) })])) });
    expect((await line("one.example")).getByText("Threads: нужно действие")).toBeTruthy();
    expect((await line("two.example")).queryByText(/Threads/)).toBeNull();
  });

  it("сбой Яндекса или публикации назван, если шаг говорит о другом, и не повторяет сам шаг", async () => {
    const services = { yandex: "act", google: "unknown", site: "act", telegram: "off", vk: "off" };
    open("/admin/clients", { listClients: vi.fn().mockResolvedValue(list([
      item("1", { site_url: "https://one.example", summary: summary("1", { group: "act", next: { code: "no_package" }, services }) }),
      item("2", { site_url: "https://two.example", summary: summary("2", { group: "act", next: { code: "fix_metrika" }, services }) }),
      item("3", { site_url: "https://three.example", summary: summary("3", { group: "act", next: { code: "publish_error" }, services }) })])) });
    const said = async (site: string) => { const box = await line(site); return ["Яндекс", "Публикация"].filter((x) => box.queryByText(`${x}: нужно действие`)); };
    expect(await said("one.example")).toEqual(["Яндекс", "Публикация"]);
    expect(await said("two.example")).toEqual(["Публикация"]);
    expect(await said("three.example")).toEqual(["Яндекс"]);
    expect((await line("one.example")).getByText("Google: нет данных")).toBeTruthy();
  });

  it("поздний ответ на паузу не закрывает блок, который открыли у другого клиента", async () => {
    let done!: () => void;
    open("/admin/clients", { pauseClientPublishing: vi.fn().mockReturnValue(new Promise<void>((r) => { done = r; })), listClients: vi.fn().mockResolvedValue(list([item("1"), item("2", { site_url: "https://two.example" })])) });
    fireEvent.click((await more("a.ru")).getByRole("button", { name: "Пауза a.ru" }));
    fireEvent.change(screen.getByLabelText("Причина паузы (обязательно)"), { target: { value: "Отпуск" } });
    fireEvent.click(screen.getByRole("button", { name: "Поставить" }));
    fireEvent.click((await more("two.example")).getByRole("button", { name: "Пауза two.example" }));
    fireEvent.change(screen.getByLabelText("Причина паузы (обязательно)"), { target: { value: "Другая" } });
    await act(async () => done());
    expect(screen.getByLabelText<HTMLInputElement>("Причина паузы (обязательно)").value).toBe("Другая");
  });

  it("проект без людей не назван клиентским; при порядке по почте и отборе «Без почты» владелец виден сразу", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1", { owner: null })]));
    const { unmount } = open("/admin/clients", { listClients });
    expect((await line("a.ru")).getByText("Владельца нет")).toBeTruthy();
    expect((await line("a.ru")).queryByText("Почты нет")).toBeNull();
    unmount();
    for (const tail of ["?sort=email:asc", "?no_email=1"]) {
      const next = open("/admin/clients" + tail);
      expect((await line("a.ru")).getByText("owner@example.test")).toBeTruthy();
      next.unmount();
    }
  });

  it("«Ждет решения» сверху: поступления, публикации с числом; сбой назван, а не спрятан", async () => {
    const listAttention = vi.fn().mockResolvedValue({ publications: [], articles: [{ id: "x" }], files: [], formats: [], limit: 1 });
    const receipts = vi.fn().mockResolvedValue({ total: 2, read_failed: false });
    const { unmount } = open("/admin/clients", { getReceiptsWaiting: receipts, me: vi.fn().mockResolvedValue({ ...helper, admin_sections: ["clients", "receipts"] }),
      listDeletionRequests: vi.fn().mockRejectedValue(new ApiRequestError("server_error", 500)), listAttention: vi.fn().mockRejectedValue(new ApiRequestError("server_error", 500)) });
    expect((await screen.findByRole("link", { name: "Поступления без клиента · 2" })).getAttribute("href")).toBe("/admin/finance/receipts");
    expect(await screen.findByRole("link", { name: "Публикации и правки · не загрузилось" })).toBeTruthy();
    expect(await screen.findByRole("link", { name: "Заявки на удаление · не загрузилось" })).toBeTruthy();
    unmount();
    receipts.mockClear();
    listAttention.mockResolvedValue({ publications: [], articles: [], files: [], formats: [], limit: 200, counts_incomplete: true });
    open("/admin/clients", { listAttention, getReceiptsWaiting: receipts });
    expect(await screen.findByRole("link", { name: "Публикации и правки · прочитано не все" })).toBeTruthy();
    expect(receipts).not.toHaveBeenCalled(); // раздел «Поступления» не открыт
    expect(screen.queryByRole("link", { name: /^Формат статей/ })).toBeNull();
  });

  it("«Ждет решения» сверху: формат статей своей ссылкой, в публикации не считается (Issue #1020)", async () => {
    const formats = [{ client_id: "1", client_name: "К", site_url: null, reasons: [], has_format: true, since: "2026-12-28T09:00:00Z" }];
    open("/admin/clients", { listAttention: vi.fn().mockResolvedValue({ publications: [], articles: [], files: [], formats, limit: 200 }) });
    expect((await screen.findByRole("link", { name: "Формат статей · 1" })).getAttribute("href")).toBe("/admin/clients#decisions");
    expect(screen.queryByRole("link", { name: /^Публикации и правки/ })).toBeNull();
  });

  it.each([[0, "выписка не прочиталась"], [3, "3, выписка не прочиталась"]])("выписка не прочиталась, приходов %s: сверху так и сказано", async (total, note) => {
    open("/admin/clients", { getReceiptsWaiting: vi.fn().mockResolvedValue({ total, read_failed: true }), me: vi.fn().mockResolvedValue({ ...helper, admin_sections: ["clients", "receipts"] }) });
    expect(await screen.findByRole("link", { name: `Поступления без клиента · ${note}` })).toBeTruthy();
  });

  it("новая заявка на удаление видна сверху ссылкой, одобренная только у срока удаления", async () => {
    const deletions = (over: Record<string, number>, delete_near = false) => vi.fn().mockResolvedValue({ counts: { new: 0, approved: 0, done: 0, declined: 0, withdrawn: 0, ...over }, response_working_days: 10, can_decide: false,
      items: [{ id: "d", client_id: "1", client_name: "К", status: over.new ? "new" : "approved", created_at: "2026-12-19T10:00:00Z", due_on: "2026-12-20", overdue: true, decided_at: null, note: null, client_ref: null, brief_copies: 0, overdue_from: null, decision_due_on: null, delete_by: over.new ? null : "2027-01-18", delete_near, hold: null }] });
    const { unmount } = open("/admin/clients", { listDeletionRequests: deletions({ new: 1 }) });
    expect(await screen.findByRole("link", { name: "Заявки на удаление · новых 1" })).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: /^Заявки на удаление/ }));
    await waitFor(() => expect(document.querySelector<HTMLDetailsElement>("#deletion")!.open).toBe(true));
    unmount();
    const plain = open("/admin/clients", { listDeletionRequests: deletions({ approved: 1 }) });
    expect(await screen.findByText("Одобрено: 1")).toBeTruthy();
    expect(screen.queryByRole("navigation", { name: "Ждет решения" })).toBeNull(); // прошел срок ответа, а не срок удаления
    plain.unmount();
    open("/admin/clients", { listDeletionRequests: deletions({ approved: 1 }, true) });
    expect(await screen.findByRole("link", { name: "Заявки на удаление · удалить до 18.01.2027: 1" })).toBeTruthy();
  });
});

it("переходит из списка клиента к обслуживанию с доступом к пакетам без финансов", async () => {
  const row = item("service");
  const me = { user: { id: "u", display_name: "Помощник", yandex_login: "helper", email: null, yandex_linked: true }, client: { id: "c", name: "К", slug: "k" }, platform_role: "admin", membership_role: "owner", admin_sections: ["clients", "service_packages"], connections: [], site: null };
  const getServicePackage = vi.fn().mockResolvedValue({ package: null, plans: [] });
  const getServiceActivation = vi.fn().mockResolvedValue({ site_id: null, package_id: null, enabled: false, eligible: false, reason: null, sites: [{ id: "s1", url: "https://a.ru" }] });
  render(
    <ApiProvider api={{ ...noDeletions, me: vi.fn().mockResolvedValue(me), listClients: vi.fn().mockResolvedValue(list([row])),
      getClientOverview: vi.fn().mockResolvedValue(card(row)), getServicePackage, getServiceActivation } as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={["/admin/clients?tab=all"]}>
          <Routes><Route path="/admin/clients/*" element={<Screen />} /></Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  fireEvent.click(await screen.findByRole("link", { name: "a.ru" }));
  fireEvent.click(await screen.findByRole("button", { name: "Настроить" }));
  expect(await screen.findByText("Сайт клиента: https://a.ru")).toBeTruthy();
  expect(getServicePackage).toHaveBeenCalledWith("service");
  expect(getServiceActivation).toHaveBeenCalledWith("service");
  const plan = within(screen.getByRole("region", { name: "Тариф клиента" }));
  expect(plan.getByRole("button", { name: "Назначить тариф" })).toBeTruthy();
  expect(plan.queryByRole("link", { name: /плат/i })).toBeNull(); // оплаты остаются за «Финансами»
});

it("тариф назначают вверху карточки: карточка перечитывается только после изменения и закрытия окна", async () => {
  const row = item("plan");
  const me = { user: { id: "u", display_name: "Помощник", yandex_login: "helper", email: null, yandex_linked: true }, client: { id: "c", name: "К", slug: "k" }, platform_role: "admin", membership_role: "owner", admin_sections: ["clients", "finance"], connections: [], site: null };
  const plans = [{ id: "p1", title: "Старт", articles_per_month: 10, term_months: 3, price_minor: 1_000_000, active: true }];
  const none = { package: null, ends_on: null, months: [], totals: null, after_term: null, pipeline: null, reasons: [], previous: [], plans, client: { internal: false, status: null, status_changed_at: null } };
  const given = { ...none, ends_on: "2027-03-24", package: { id: "k", title: "Старт", articles_per_month: 10, term_months: 3, started_on: "2026-12-25", ends_on: "2027-03-24", opening_balance: 0, closed: false, closed_reason: null, plan_id: "p1", kind: "paid", price_minor: 1_000_000 } };
  const getClientOverview = vi.fn().mockResolvedValue(card(row));
  const assignClientPackage = vi.fn().mockResolvedValue(given);
  render(
    <ApiProvider api={{ ...noDeletions, me: vi.fn().mockResolvedValue(me), listPaymentClients: vi.fn().mockResolvedValue({ items: [] }), getClientOverview, getClientPackage: vi.fn().mockResolvedValue(none), assignClientPackage } as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={["/admin/clients/plan"]}>
          <Routes><Route path="/admin/clients/*" element={<Screen />} /></Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  const top = async () => within(await screen.findByRole("region", { name: "Тариф клиента" }));
  fireEvent.click(await (await top()).findByRole("button", { name: "Назначить тариф" }));
  fireEvent.click(await (await top()).findByRole("button", { name: "Закрыть" }));
  expect(getClientOverview).toHaveBeenCalledTimes(1);
  fireEvent.click((await top()).getByRole("button", { name: "Назначить тариф" }));
  fireEvent.click(await (await top()).findByRole("button", { name: "Назначить" }));
  expect(await screen.findByText(/^Тариф назначен\./)).toBeTruthy();
  expect(assignClientPackage).toHaveBeenCalledWith("plan", expect.objectContaining({ plan_id: "p1", kind: "paid" }));
  expect(getClientOverview).toHaveBeenCalledTimes(1);
  fireEvent.click((await top()).getByRole("button", { name: "Закрыть" }));
  await waitFor(() => expect(getClientOverview).toHaveBeenCalledTimes(2));
  // окно закрыли до ответа: карточка перечитывается, когда ответ придет
  let answer: (v: unknown) => void = () => {};
  assignClientPackage.mockReturnValue(new Promise((r) => { answer = r; }));
  fireEvent.click(await (await top()).findByRole("button", { name: "Назначить тариф" }));
  fireEvent.click(await (await top()).findByRole("button", { name: "Назначить" }));
  await waitFor(() => expect(assignClientPackage).toHaveBeenCalledTimes(2));
  fireEvent.click((await top()).getByRole("button", { name: "Закрыть" }));
  expect(getClientOverview).toHaveBeenCalledTimes(2);
  answer(given);
  await waitFor(() => expect(getClientOverview).toHaveBeenCalledTimes(3));
});

describe("Что отправить клиенту", () => {
  const ask = (code: string, over = {}) => ({ code, title: `Просьба ${code}`, why: `Зачем ${code}`, steps: [`Шаг ${code}`], forward: null, sent_at: null, confirmed: false, recent: false, ...over });
  const group = { id: "g1", title: "Клиент и мы", state: "active" };
  const asks = (over = {}) => ({ head: "Нужна помощь", intro: "Сами не можем:", outro: "Ответьте здесь", version: "v1", nothing: null, can_send: true, bot: true, items: [ask("sitemap"), ask("slow", { forward: "Перешлите это" })], groups: [group], ...over });
  const row = item("1", { asks: [{ code: "sitemap", title: "Нет карты" }, { code: "slow", title: "Медленно" }] });
  const open = async (over = {}, extra = {}) => {
    const api = { listClients: vi.fn().mockResolvedValue(list([row])), getClientAsks: vi.fn().mockResolvedValue(asks(over)), sendClientAsks: vi.fn().mockResolvedValue({ result: "sent" }), clientAsksPdf: vi.fn().mockResolvedValue(new Blob(["x"])), ...extra };
    mount(api);
    fireEvent.click(await screen.findByRole("button", { name: "Отправить клиенту: «Нет карты» и еще 1" }));
    const panel = await screen.findByRole("region", { name: /^Что отправить клиенту/ });
    return { api, panel: within(panel) };
  };

  it("подсвечено в строке, текст виден до отправки, уходит одной кнопкой и только показанное", async () => {
    const { api, panel } = await open();
    expect(await panel.findByText("Шаг sitemap")).toBeTruthy();
    expect(panel.getByText("Перешлите это")).toBeTruthy();
    expect(api.sendClientAsks).not.toHaveBeenCalled();
    fireEvent.click(panel.getByRole("button", { name: "Отправить в группу «Клиент и мы»" }));
    expect(await panel.findByText("Отправлено в группу «Клиент и мы».")).toBeTruthy();
    expect(api.sendClientAsks).toHaveBeenCalledExactlyOnceWith("1", "g1", ["sitemap", "slow"], "v1");
    await waitFor(() => expect(api.listClients).toHaveBeenCalledTimes(2));
  });

  it("снятая галочка не уходит ни в группу, ни в файл; без галочек кнопки не нажимаются", async () => {
    const { api, panel } = await open();
    const box = await panel.findByRole("checkbox", { name: /Просьба sitemap/ });
    fireEvent.click(box);
    fireEvent.click(panel.getByRole("button", { name: "Скачать PDF" }));
    await waitFor(() => expect(api.clientAsksPdf).toHaveBeenCalledWith("1", ["slow"], "v1"));
    const send = panel.getByRole("button", { name: /^Отправить в группу/ }) as HTMLButtonElement;
    await waitFor(() => expect(send.disabled).toBe(false));
    fireEvent.click(panel.getByRole("checkbox", { name: /Просьба slow/ }));
    expect(send.disabled).toBe(true);
    expect((panel.getByRole("button", { name: "Скачать PDF" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(panel.getByRole("checkbox", { name: /Просьба slow/ }));
    fireEvent.click(send);
    await waitFor(() => expect(api.sendClientAsks).toHaveBeenCalledWith("1", "g1", ["slow"], "v1"));
  });

  it("неизвестный исход не выдан за отправку, отказ сказан словами", async () => {
    const send = vi.fn().mockResolvedValueOnce({ result: "unknown" }).mockRejectedValueOnce(new ApiRequestError("already_sent", 409));
    const { panel } = await open({}, { sendClientAsks: send });
    const button = await panel.findByRole("button", { name: /^Отправить в группу/ });
    fireEvent.click(button);
    expect(await panel.findByText(/Отправка не подтверждена/)).toBeTruthy();
    expect(panel.queryByText(/^Отправлено/)).toBeNull();
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    expect((await panel.findByRole("alert")).textContent).toContain("меньше суток назад");
  });

  it("отправленное недавно заранее не отмечено и второй раз не уходит", async () => {
    const { api, panel } = await open({ items: [ask("sitemap", { sent_at: "2026-12-27T10:00:00Z", confirmed: false, recent: true }), ask("ssl")] });
    expect((await panel.findByRole("checkbox", { name: /Просьба sitemap/ }) as HTMLInputElement).checked).toBe(false);
    expect(panel.getByText(/отправка не подтверждена, 27.12.2026/)).toBeTruthy();
    fireEvent.click(panel.getByRole("button", { name: /^Отправить в группу/ }));
    await waitFor(() => expect(api.sendClientAsks).toHaveBeenCalledWith("1", "g1", ["ssl"], "v1"));
  });

  it("связь оборвалась на отправке: не «повторите», а «посмотрите в группе»", async () => {
    const { api, panel } = await open({}, { sendClientAsks: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    fireEvent.click(await panel.findByRole("button", { name: /^Отправить в группу/ }));
    expect(await panel.findByText(/Посмотрите в группе «Клиент и мы»/)).toBeTruthy();
    expect(panel.queryByRole("alert")).toBeNull();
    await waitFor(() => expect(api.getClientAsks).toHaveBeenCalledTimes(2));
  });

  it("список изменился: показан новый текст, сам не ушел", async () => {
    const get = vi.fn().mockResolvedValueOnce(asks()).mockResolvedValue(asks({ version: "v2", items: [ask("robots")] }));
    const { panel } = await open({}, { getClientAsks: get, sendClientAsks: vi.fn().mockRejectedValue(new ApiRequestError("asks_changed", 409)) });
    fireEvent.click(await panel.findByRole("button", { name: /^Отправить в группу/ }));
    expect(await panel.findByText("Шаг robots")).toBeTruthy();
    expect(panel.getByRole("alert").textContent).toContain("список изменился");
  });

  it("нет группы: зовет подключить; не владельцу только файл и текст", async () => {
    const first = await open({ groups: [{ ...group, state: "stopped" }] });
    expect(await first.panel.findByRole("button", { name: "Подключить группу клиента" })).toBeTruthy();
    expect(first.panel.queryByRole("button", { name: /^Отправить в группу/ })).toBeNull();
    expect(first.panel.getByText(/бот не может писать/)).toBeTruthy();
    cleanup();
    const second = await open({ can_send: false, groups: [] });
    expect(await second.panel.findByText(/Отправляет тот, кто ведет сайт/)).toBeTruthy();
    expect(second.panel.queryByRole("button", { name: /группу/ })).toBeNull();
    expect(second.panel.getByRole("button", { name: "Скачать PDF" })).toBeTruthy();
  });

  it("просить не о чем: в строке ничего, в «Еще» честный ответ", async () => {
    mount({ listClients: vi.fn().mockResolvedValue(list([item("1", { asks: [] })])), getClientAsks: vi.fn().mockResolvedValueOnce(asks({ items: [], nothing: "ok" })).mockResolvedValue(asks({ items: [], nothing: "no_data" })) });
    fireEvent.click(await screen.findByRole("button", { name: /^Еще/ }));
    expect(screen.queryByRole("button", { name: /^Отправить клиенту/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Что отправить клиенту/ }));
    expect(await screen.findByText(/просить клиента не о чем/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /^Что отправить клиенту/ }));
    fireEvent.click(screen.getByRole("button", { name: /^Что отправить клиенту/ }));
    expect(await screen.findByText(/Свежей проверки сайта Яндексом пока нет/)).toBeTruthy();
  });

  it("текст для копирования повторяет показанное без снятых просьб, вечер считается по Москве", () => {
    const d = asks() as Parameters<typeof asksText>[0];
    expect(asksText(d, [d.items[1]])).toBe("Нужна помощь\nСами не можем:\n\nПросьба slow\nЗачем slow\n1. Шаг slow\nТекст для пересылки:\nПерешлите это\n\nОтветьте здесь");
    expect(["05:59", "06:00", "16:59", "17:00"].map((t) => lateInMoscow(new Date(`2026-12-28T${t}:00Z`)))).toEqual([true, false, false, true]);
  });
});

describe("Санкции Google (Issue #2037)", () => {
  const links = { actions: "https://search.google.com/search-console/manual-actions?resource_id=sc-domain%3Aa.ru", security: "https://search.google.com/search-console/security-issues?resource_id=sc-domain%3Aa.ru" };
  const row = (over = {}) => item("1", { site_url: "https://a.ru", ...over });
  const show = async (check: Record<string, unknown>, extra: Record<string, unknown> = {}, over = {}) => {
    const api = { getClientOverview: vi.fn().mockResolvedValue(card(row(over))), getGoogleCheck: vi.fn().mockResolvedValue({ links, last: null, ...check }), markGoogleCheck: vi.fn(), ...extra };
    mount(api, "/admin/clients/1/google");
    return { api, panel: within(await screen.findByRole("region", { name: "Санкции Google a.ru" })) };
  };
  const typed = async (panel: Awaited<ReturnType<typeof show>>["panel"], text: string) => {
    fireEvent.click(await panel.findByRole("button", { name: "Есть запись" }));
    fireEvent.change(panel.getByRole("textbox", { name: "Что написал Google" }), { target: { value: text } });
    return panel.getByRole("button", { name: "Сохранить и поставить паузу" }) as HTMLButtonElement;
  };

  it("ссылка из просьбы команде открывает проверку сразу; оба отчета в новой вкладке; закрытая кнопкой не возвращается", async () => {
    const { api, panel } = await show({});
    for (const [name, href] of [["Меры, принятые вручную", links.actions], ["Проблемы безопасности", links.security]]) {
      const a = await panel.findByRole("link", { name });
      expect([a.getAttribute("href"), a.getAttribute("target"), a.getAttribute("rel")]).toEqual([href, "_blank", "noreferrer noopener"]);
    }
    expect(panel.getByText("Еще не проверяли.")).toBeTruthy();
    expect(api.getGoogleCheck).toHaveBeenCalledExactlyOnceWith("1");
    fireEvent.click(panel.getByRole("button", { name: "Закрыть" }));
    expect(screen.queryByRole("region", { name: "Санкции Google a.ru" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Санкции Google a.ru" }));
    expect(screen.getByRole("region", { name: "Санкции Google a.ru" })).toBeTruthy();
  });

  it("обычная карточка открывается без проверки, у клиента без сайта ее нет", async () => {
    openCard(row());
    expect((await screen.findByRole("button", { name: "Санкции Google a.ru" })).getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("region", { name: "Санкции Google a.ru" })).toBeNull();
    cleanup();
    const getGoogleCheck = vi.fn();
    mount({ getClientOverview: vi.fn().mockResolvedValue(card(row({ site_url: null }))), getGoogleCheck }, "/admin/clients/1/google");
    await screen.findByRole("region", { name: "Действия" });
    expect(screen.queryByRole("button", { name: /^Санкции Google/ })).toBeNull();
    expect(getGoogleCheck).not.toHaveBeenCalled();
  });

  it("«Пусто»: отметка без текста, карточка не перечитывается, о паузе сказано", async () => {
    const markGoogleCheck = vi.fn().mockResolvedValue({ links, last: { at: "2026-12-30T08:00:00Z", result: "clean", note: "" }, paused_now: false });
    const { api, panel } = await show({ last: { at: "2026-11-02T08:00:00Z", result: "found", note: "Скрытый текст" } }, { markGoogleCheck });
    expect(await panel.findByText("Скрытый текст")).toBeTruthy();
    fireEvent.click(panel.getByRole("button", { name: "Пусто" }));
    expect((await panel.findByRole("status")).textContent).toBe("Отмечено. Паузу публикаций это не снимает.");
    expect(markGoogleCheck).toHaveBeenCalledExactlyOnceWith("1", "clean", "");
    expect(panel.getByText(/Прошлая проверка: 30\.12\.2026/).textContent).toContain("Пусто");
    expect(panel.queryByText("Скрытый текст")).toBeNull();
    expect(api.getClientOverview).toHaveBeenCalledTimes(1);
  });

  it("«Есть запись»: без текста не сохранить, до нажатия сказано о паузе и о клиенте; после карточка перечитана, проверка открыта", async () => {
    const last = { at: "2026-12-30T08:00:00Z", result: "found", note: "Спам" };
    const markGoogleCheck = vi.fn().mockResolvedValue({ links, last, paused_now: true });
    const { api, panel } = await show({}, { markGoogleCheck });
    const save = await typed(panel, "  ");
    expect(save.disabled).toBe(true);
    expect(panel.getByText("Публикации встанут на паузу, этот текст клиент увидит как причину.")).toBeTruthy();
    fireEvent.change(panel.getByRole("textbox"), { target: { value: "Спам" } });
    api.getGoogleCheck.mockResolvedValue({ links, last });
    fireEvent.click(save);
    await waitFor(() => expect(api.getClientOverview).toHaveBeenCalledTimes(2));
    expect(markGoogleCheck).toHaveBeenCalledExactlyOnceWith("1", "found", "Спам");
    expect(await within(await screen.findByRole("region", { name: "Санкции Google a.ru" })).findByText("Спам")).toBeTruthy();
  });

  it("команда уже поставила паузу: карточка перечитана и показывает ее; «Отмена» ничего не отправляет", async () => {
    const markGoogleCheck = vi.fn().mockResolvedValue({ links, last: { at: "2026-12-30T08:00:00Z", result: "found", note: "Спам" }, paused_now: false });
    const { api, panel } = await show({}, { markGoogleCheck });
    await typed(panel, "Спам");
    fireEvent.click(panel.getByRole("button", { name: "Отмена" }));
    expect(panel.queryByRole("textbox")).toBeNull();
    expect(markGoogleCheck).not.toHaveBeenCalled();
    fireEvent.click(await typed(panel, "Спам"));
    await waitFor(() => expect(api.getClientOverview).toHaveBeenCalledTimes(2));
    expect(markGoogleCheck).toHaveBeenCalledExactlyOnceWith("1", "found", "Спам");
  });

  it("в списке строка остается на месте: сказано, чья пауза стоит", async () => {
    for (const [paused_now, said] of [[true, "Записано, публикации на паузе."], [false, "Записано. Публикации на паузе, которую команда поставила раньше: причина прежняя."]]) {
      const listClients = vi.fn().mockResolvedValue(list([row()]));
      mount({ listClients, getGoogleCheck: vi.fn().mockResolvedValue({ links, last: null }), markGoogleCheck: vi.fn().mockResolvedValue({ links, last: { at: "2026-12-30T08:00:00Z", result: "found", note: "Спам" }, paused_now }) });
      if (!screen.queryByRole("button", { name: "Санкции Google a.ru" })) fireEvent.click(await screen.findByRole("button", { name: /^Еще/ }));
      fireEvent.click(await screen.findByRole("button", { name: "Санкции Google a.ru" }));
      const panel = within(screen.getByRole("region", { name: "Санкции Google a.ru" }));
      fireEvent.click(await typed(panel, "Спам"));
      expect((await panel.findByRole("status")).textContent).toBe(said);
      await waitFor(() => expect(listClients).toHaveBeenCalledTimes(2));
      cleanup();
    }
  });

  it("отказ сервера: набранное не стерто, ложной отметки нет", async () => {
    const { panel } = await show({}, { markGoogleCheck: vi.fn().mockRejectedValue(new ApiRequestError("server_error", 500)) });
    fireEvent.click(await typed(panel, "Спам"));
    expect(await panel.findByRole("alert")).toBeTruthy();
    expect((panel.getByRole("textbox") as HTMLTextAreaElement).value).toBe("Спам");
    expect(panel.getByText("Еще не проверяли.")).toBeTruthy();
    expect(panel.queryByRole("status")).toBeNull();
  });

  it("сайт в Search Console не выбран: ссылок нет, просят снимки у клиента, отметить можно; сбой загрузки повторяется", async () => {
    const getGoogleCheck = vi.fn().mockRejectedValueOnce(new ApiRequestError("server_error", 500)).mockResolvedValue({ links: null, last: null });
    const { panel } = await show({}, { getGoogleCheck });
    fireEvent.click(await panel.findByRole("button", { name: "Повторить" }));
    expect(await panel.findByText(/^Сайт в Search Console не выбран\. Попросите у клиента снимки/)).toBeTruthy();
    expect(panel.queryByRole("link")).toBeNull();
    expect((panel.getByRole("button", { name: "Пусто" }) as HTMLButtonElement).disabled).toBe(false);
  });
});
