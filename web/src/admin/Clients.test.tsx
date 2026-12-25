import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeAdminClients, normalizeClientCard } from "../api/client";
import { onProjectChanged } from "../api/events";
import { ApiRequestError, type Api } from "../api/types";
import { SessionProvider } from "../auth/session";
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
const counts = { registered: 0, site_added: 0, connecting: 0, analytics_connected: 0, problem: 0, no_email: 0 };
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
  listAttention: vi.fn().mockResolvedValue({ publications: [], articles: [], files: [], limit: 200 }),
  listProjects: vi.fn().mockResolvedValue({ limit: 10, projects: [] }),
  sitesOverview: vi.fn().mockResolvedValue([]),
  teamSetting: vi.fn().mockResolvedValue({ project_id: null }),
  listDeletionRequests: vi.fn().mockResolvedValue({ counts: { new: 0, approved: 0, done: 0, declined: 0, withdrawn: 0 }, response_working_days: 10, can_decide: false, items: [] }),
};
function Where() {
  const l = useLocation();
  return <span data-testid="where">{l.pathname + l.search}</span>;
}
const mount = (api: Record<string, unknown>, path = "/admin/clients") =>
  render(
    <ApiProvider api={{ ...noDeletions, ...api } as unknown as Api}>
      <MemoryRouter initialEntries={[path]}>
        <Where />
        <Routes>
          <Route path="/admin/clients/*" element={<Clients />} />
        </Routes>
      </MemoryRouter>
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
          <Routes><Route path="/admin/clients/*" element={<Clients />} /></Routes>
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

describe("Клиенты: список", () => {
  it("группу для отчета подключает прямо в строке, но только у сайта, который ведет сам сотрудник", async () => {
    const rows = ["own", "led", "client", "empty"].map((id) => item(id, { name: `Клиент ${id}`, site_url: id === "empty" ? null : `https://${id}.example` }));
    const project = (id: string, role: string) => ({ id, name: id, slug: id, role, site_url: `https://${id}.example`, current: false });
    const me = {
      user: { id: "u", display_name: "И", yandex_login: "i", email: null, yandex_linked: true },
      client: { id: "c", name: "К", slug: "k" }, platform_role: "admin", membership_role: "owner", admin_sections: ["clients"], connections: [], site: null,
      projects: [project("own", "owner"), project("led", "team_viewer"), project("empty", "owner")],
    };
    const siteReport = vi.fn().mockResolvedValue({ week_start: "2026-12-14", week_end: "2026-12-20", waiting: null, bot: true, lines: ["Echo AI", "Визиты: 5"], chats: [] });
    const connectReportGroup = vi.fn().mockResolvedValue({ id: "k1", link: "https://t.me/bot?startgroup=k", expires_at: "2026-12-24T13:00:00Z" });
    render(
      <ApiProvider api={{ ...noDeletions, me: vi.fn().mockResolvedValue(me), listClients: vi.fn().mockResolvedValue(list(rows)), siteReport, connectReportGroup } as unknown as Api}>
        <SessionProvider>
          <MemoryRouter initialEntries={["/admin/clients?sort=name:asc"]}>
            <Routes><Route path="/admin/clients/*" element={<Clients />} /></Routes>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    const button = await screen.findByRole("button", { name: "Группа Telegram для отчета own.example" });
    expect(screen.getAllByRole("button", { name: /^Группа Telegram для отчета/ })).toEqual([button]);
    expect(siteReport).not.toHaveBeenCalled();
    fireEvent.click(button);
    const box = await screen.findByRole("region", { name: "Группа для отчета own.example" });
    fireEvent.click(await within(box).findByRole("button", { name: "Подключить группу" }));
    expect((await within(box).findByRole("link", { name: "Добавить бота в группу" })).getAttribute("href")).toContain("startgroup=k");
    expect(connectReportGroup).toHaveBeenCalledWith("own");
    expect(within(box).queryByText("Визиты: 5")).toBeNull();
    fireEvent.click(within(box).getByRole("button", { name: "Закрыть" }));
    expect(screen.queryByRole("region", { name: "Группа для отчета own.example" })).toBeNull();
  });

  it("основное сразу: компания, домен, почта, способ входа, этап, источники, публикация", async () => {
    const row = item("1", { name: "Вентпром", site_url: "https://www.vent.ru/", stage: "analytics_connected", sources: { metrika: "ok", webmaster: "stale", gsc: "problem", ga4: "off" }, publish: "connected", plan: { title: "Старт" }, last_activity_at: new Date().toISOString() });
    mount({ listClients: vi.fn().mockResolvedValue(list([row])) });
    expect(await screen.findByRole("link", { name: "vent.ru" })).toBeTruthy();
    expect(screen.getByText("Вентпром")).toBeTruthy(); // крупно домен без схемы и www, имя проекта рядом
    expect(screen.getByText("owner@example.test")).toBeTruthy();
    expect(screen.getByText("Вход: Почта и одноразовый код")).toBeTruthy();
    expect(screen.getAllByText("Аналитика подключена").length).toBeGreaterThan(0);
    expect(screen.queryByText("Подключения готовы")).toBeNull(); // публикация connected, но отметки сервер не дал
    expect(screen.getByRole("button", { name: "Яндекс Метрика: Данные поступают" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Яндекс Вебмастер: Данные давние" })).toBeTruthy();
    // необязательный Google в сбое: желтый, а не красный (решение 946); оба источника одним значком (Issue #1206)
    const google = screen.getByRole("button", { name: "Google Search Console: Нужно действие клиента; Google Analytics 4: Не подключено (необязательно)" });
    expect(google.className).toContain("warn");
    expect(google.textContent).toBe("!Google");
    expect(within(screen.getByRole("group", { name: "Источники данных" })).getAllByRole("button")).toHaveLength(3);
    expect(screen.getByText("Канал подключен")).toBeTruthy();
    expect(screen.getByText("Старт")).toBeTruthy();
    expect(screen.getByText(/^Сегодня, \d\d:\d\d$/)).toBeTruthy(); // решение 945: время по Москве
  });

  it("решение 926: «Подключения готовы» отметкой сервера (поручение 18.12, п. 4), этап аналитики без нее", async () => {
    const row = item("9", { name: "Готовый", stage: "analytics_connected", publish: "manual", ready: true });
    mount({ listClients: vi.fn().mockResolvedValue(list([row])) });
    expect(await screen.findByText("Подключения готовы")).toBeTruthy();
    expect(screen.getByRole("group", { name: "Этап аналитики" })).toBeTruthy();
  });

  it("нет почты, входов, тарифа и публикации: честные слова, не пусто и не ноль", async () => {
    const row = item("2", { owner: { email: null, login_methods: ["yandex"], is_staff: false, members: 1 }, site_url: null, last_activity_at: null });
    mount({ listClients: vi.fn().mockResolvedValue(list([row])) });
    expect(await screen.findByText("Почта не указана")).toBeTruthy(); // владелец есть, почты нет (решение 949)
    expect(screen.getByText("Вход: Яндекс ID")).toBeTruthy();
    expect(screen.getByText("сайт не указан")).toBeTruthy();
    expect(screen.getAllByText(/Еще не входил/).length).toBeGreaterThan(0);
    expect(screen.getByText("Тариф не назначен")).toBeTruthy();
    expect(screen.getByText("Нет сайта")).toBeTruthy(); // публикация без сайта: «нет сайта», а не «не подключена»
    expect(screen.queryByText(/Оплата/)).toBeNull(); // раздела «ДДС и финансы» у сотрудника нет: об оплате молчим (Issue #1206)
  });

  it("клиент без людей: так и написано", async () => {
    mount({ listClients: vi.fn().mockResolvedValue(list([item("3", { owner: null })])) });
    expect(await screen.findByText("Людей в кабинете нет")).toBeTruthy();
    expect(screen.getByText("Владельца нет")).toBeTruthy(); // отличается от «почта не указана» (решение 949)
  });

  it("поиск уходит на сервер и в адрес; пустой результат с кнопкой сброса", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1")]));
    mount({ listClients });
    await screen.findByText("Клиент 1");
    listClients.mockResolvedValue(list([], { total: 5, matched: 0 }));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: " vent " } });
    fireEvent.submit(screen.getByRole("search"));
    expect(await screen.findByText("Никого не нашли")).toBeTruthy();
    expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ q: "vent", offset: 0 }));
    expect(screen.getByTestId("where").textContent).toBe("/admin/clients?q=vent&tab=all");
    listClients.mockResolvedValue(list([item("1")]));
    fireEvent.click(screen.getByRole("button", { name: "Сбросить поиск и фильтры" }));
    expect(await screen.findByText("Клиент 1")).toBeTruthy();
    expect(screen.getByTestId("where").textContent).toBe("/admin/clients?tab=all");
  });

  it("после Enter отложенный поиск не заменяет следующую навигацию", async () => {
    mount({ listClients: vi.fn().mockResolvedValue(list([item("1")])) });
    await screen.findByText("Клиент 1");
    vi.useFakeTimers();
    try {
      fireEvent.change(screen.getByRole("searchbox"), { target: { value: "vent" } });
      await act(async () => { fireEvent.submit(screen.getByRole("search")); });
      expect(screen.getByTestId("where").textContent).toBe("/admin/clients?q=vent&tab=all");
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

  it("фильтры по этапу, вниманию и почте, счетчики; сортировка", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1")], { counts: { ...counts, site_added: 3, analytics_connected: 1, problem: 2, no_email: 4 } }));
    mount({ listClients });
    expect(await screen.findByRole("button", { name: "Добавил сайт · 3" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Все · 4" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Добавил сайт · 3" }));
    await vi.waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ stage: "site_added" })));
    fireEvent.click(screen.getByRole("checkbox", { name: "Нужно внимание · 2" }));
    await vi.waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ problem: true, stage: "site_added" })));
    fireEvent.click(screen.getByRole("checkbox", { name: "Без почты · 4" }));
    await vi.waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ noEmail: true })));
    fireEvent.change(screen.getByLabelText("Сортировка"), { target: { value: "email:asc" } });
    await vi.waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ sort: "email", dir: "asc" })));
    expect(screen.getByTestId("where").textContent).toContain("sort=email%3Aasc");
  });

  it("неизвестный фильтр в адресе игнорируется, а не уходит на сервер", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1")]));
    mount({ listClients }, "/admin/clients?stage=bogus&sort=hack&page=-3");
    await screen.findByText("Клиент 1");
    expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ stage: null, sort: "created", dir: "desc", offset: 0 }));
  });

  it("листает страницы по 50 и держит поиск", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1")], { total: 120, matched: 120 }));
    mount({ listClients }, "/admin/clients?q=a");
    fireEvent.click(await screen.findByText("Дальше"));
    await screen.findByText("Клиент 1");
    expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 50, q: "a" }));
  });

  it("ждут исходного среза: предупреждение над таблицей", async () => {
    mount({ listClients: vi.fn().mockResolvedValue(list([item("1", { baseline: { state: "none", waiting: 2 } })])) });
    expect(await screen.findByText(/Ждут исходного среза \(на этой странице\): 1/)).toBeTruthy();
  });

  it("оплата из раздела «ДДС и финансы», если он открыт; клиента нет в финансах: «нет данных»", async () => {
    const fin = { id: "1", name: "x", site_url: null, status: "active", status_changed_at: null, created_at: "2026-12-01T00:00:00Z", last_login_at: null, payment: { state: "paid", period_from: "2026-12-01", period_to: "2027-01-01", days_left: 20, days_overdue: null, next_from: null, next_to: null, last: null } };
    const me = { user: { id: "u", display_name: "И", yandex_login: "i", email: null, yandex_linked: true }, client: { id: "c", name: "К", slug: "k" }, platform_role: "super_admin", membership_role: "owner", admin_sections: [], connections: [], site: null };
    render(
      <ApiProvider api={{ ...noDeletions, me: vi.fn().mockResolvedValue(me), listClients: vi.fn().mockResolvedValue(list([item("1"), item("2")])), listPaymentClients: vi.fn().mockResolvedValue({ total: 2, items: [fin] }) } as unknown as Api}>
        <SessionProvider>
          <MemoryRouter initialEntries={["/admin/clients?tab=all"]}>
            <Routes>
              <Route path="/admin/clients/*" element={<Clients />} />
            </Routes>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    expect(await screen.findByText("Оплачен до 01.01.2027")).toBeTruthy();
    expect(screen.getByText("Оплата: нет данных")).toBeTruthy();
  });

  describe("тариф из списка", () => {
    const me = { user: { id: "u", display_name: "И", yandex_login: "i", email: null, yandex_linked: true }, client: { id: "c", name: "К", slug: "k" }, platform_role: "super_admin", membership_role: "owner", admin_sections: [], connections: [], site: null };
    const plans = [
      { id: "p1", title: "Старт", articles_per_month: 30, term_months: 1, price_minor: 1_230_000, active: true },
      { id: "p2", title: "3 месяца", articles_per_month: 30, term_months: 3, price_minor: null, active: true },
    ];
    const view = { package: { title: "Старт", kind: "paid", started_on: "2026-12-18", ends_on: "2027-01-17" }, ends_on: "2027-01-17" };
    const mountFinance = (extra: Record<string, unknown>, rows = [item("1"), item("2", { internal: true })]) =>
      render(
        <ApiProvider api={{ ...noDeletions, me: vi.fn().mockResolvedValue(me), listClients: vi.fn().mockResolvedValue(list(rows)), listPaymentClients: vi.fn().mockResolvedValue({ total: 0, items: [] }), listTariffs: vi.fn().mockResolvedValue(plans), ...extra } as unknown as Api}>
          <SessionProvider>
            <MemoryRouter initialEntries={["/admin/clients?tab=all"]}>
              <Routes>
                <Route path="/admin/clients/*" element={<Clients />} />
              </Routes>
            </MemoryRouter>
          </SessionProvider>
        </ApiProvider>,
      );

    it("выбрать тариф и нажать «Назначить»: без подтверждений, платный, срок и цена из тарифа", async () => {
      const assignClientPackage = vi.fn().mockResolvedValue(view);
      mountFinance({ assignClientPackage, getClientPackage: vi.fn().mockResolvedValue({ package: null }) });
      const select = await screen.findByLabelText("Тариф для клиента Клиент 1");
      expect(within(select).getByRole("option", { name: "Старт" })).toBeTruthy();
      fireEvent.change(select, { target: { value: "p2" } });
      expect(screen.getByText(/30 статей в месяц, 3 мес\., цена не задана/)).toBeTruthy(); // условия под выбором, цена только у «Финансы»
      fireEvent.change(select, { target: { value: "" } });
      const go = screen.getAllByRole("button", { name: "Назначить" })[0] as HTMLButtonElement;
      expect(go.disabled).toBe(true); // тариф не выбран
      fireEvent.change(select, { target: { value: "p1" } });
      fireEvent.click(go);
      await waitFor(() => expect(assignClientPackage).toHaveBeenCalledTimes(1));
      expect(assignClientPackage).toHaveBeenCalledWith("1", expect.objectContaining({ plan_id: "p1", kind: "paid", carry_over: false, started_on: expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/) }));
      expect((assignClientPackage.mock.calls[0][1] as Record<string, unknown>).price_minor).toBeUndefined(); // цена из тарифа
      expect(await screen.findByText(/Тариф назначен\./)).toBeTruthy();
    });

    it("внутреннему проекту назначается «Бесплатно», ошибка сервера показана словами", async () => {
      const assignClientPackage = vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403));
      mountFinance({ assignClientPackage, getClientPackage: vi.fn().mockResolvedValue({ package: null }) });
      const select = await screen.findByLabelText("Тариф для клиента Клиент 2");
      fireEvent.change(select, { target: { value: "p1" } });
      fireEvent.click(screen.getAllByRole("button", { name: "Назначить" })[1]);
      expect(await screen.findByText(/просит подтвердить вход/)).toBeTruthy();
      expect(assignClientPackage).toHaveBeenCalledWith("2", expect.objectContaining({ kind: "free" }));
    });

    it("тариф уже появился после загрузки списка: ничего не заменяется, сказано словами", async () => {
      const assignClientPackage = vi.fn();
      mountFinance({ assignClientPackage, getClientPackage: vi.fn().mockResolvedValue({ package: { title: "Пробный месяц" } }) });
      fireEvent.change(await screen.findByLabelText("Тариф для клиента Клиент 1"), { target: { value: "p1" } });
      fireEvent.click(screen.getAllByRole("button", { name: "Назначить" })[0]);
      expect(await screen.findByText(/У клиента уже есть тариф «Пробный месяц»/)).toBeTruthy();
      expect(assignClientPackage).not.toHaveBeenCalled();
    });

    it("клиент из приглашения «после активации»: условия приглашения не стираются", async () => {
      const assignClientPackage = vi.fn();
      mountFinance({ assignClientPackage, getClientPackage: vi.fn().mockResolvedValue({ package: null, pending_activation: { plan_title: "Пробный", kind: "trial" } }) });
      fireEvent.change(await screen.findByLabelText("Тариф для клиента Клиент 1"), { target: { value: "p1" } });
      fireEvent.click(screen.getAllByRole("button", { name: "Назначить" })[0]);
      expect(await screen.findByText(/ждет активации/)).toBeTruthy();
      expect(assignClientPackage).not.toHaveBeenCalled();
    });

    it("завершенному и приостановленному клиенту выбора нет, ссылка в карточку", async () => {
      mountFinance({}, [item("1", { commerce: "ended" }), item("2", { commerce: "suspended" })]);
      expect((await screen.findAllByRole("link", { name: "в карточке клиента" })).length).toBe(2);
      expect(screen.queryByRole("button", { name: "Назначить" })).toBeNull();
    });

    it("админ только с разделом «Клиенты» выбора тарифа не видит и справочник не читает", async () => {
      const listTariffs = vi.fn().mockResolvedValue(plans);
      const clientsOnly = { ...me, platform_role: "admin", admin_sections: ["clients"] };
      render(
        <ApiProvider api={{ ...noDeletions, me: vi.fn().mockResolvedValue(clientsOnly), listClients: vi.fn().mockResolvedValue(list([item("1")])), listTariffs } as unknown as Api}>
          <SessionProvider>
            <MemoryRouter initialEntries={["/admin/clients?tab=all"]}>
              <Routes>
                <Route path="/admin/clients/*" element={<Clients />} />
              </Routes>
            </MemoryRouter>
          </SessionProvider>
        </ApiProvider>,
      );
      await screen.findByText("Клиент 1");
      expect(screen.queryByText(/Оплата/)).toBeNull();
      expect(screen.queryByRole("button", { name: "Назначить" })).toBeNull();
      expect(listTariffs).not.toHaveBeenCalled();
    });
  });

  it("закрытый раздел и сбой", async () => {
    mount({ listClients: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) });
    expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
  });

  it("пустой список без фильтров: «Клиентов пока нет»", async () => {
    mount({ listClients: vi.fn().mockResolvedValue(list([])) });
    expect(await screen.findByText("Клиентов пока нет")).toBeTruthy();
  });
});

describe("Клиенты: состояния источников (решение 946)", () => {
  const echo = () =>
    item("5", {
      name: "Echo",
      stage: "analytics_connected",
      sources: { metrika: "no_visits", webmaster: "ok", gsc: "ok", ga4: "todo" },
      source_details: {
        metrika: { reason: "metrika_no_visits", checked_at: "2026-12-18T13:40:00Z", checked: "data", fresh_visits: true },
        webmaster: { reason: null, checked_at: "2026-12-18T08:44:00Z", checked: "data" },
        gsc: { reason: "google_chosen", checked_at: "2026-12-18T09:00:00Z", checked: "access" },
        ga4: { reason: "ga4_not_selected", checked_at: null, checked: null },
      },
    });

  it("визитов за период нет: нейтральный значок, не «Нужно внимание»; GA4 не выбран нейтрально, без «?»", async () => {
    mount({ listClients: vi.fn().mockResolvedValue(list([echo()])) });
    const m = await screen.findByRole("button", { name: "Яндекс Метрика: Подключено, визитов за период нет" });
    expect(m.className).toContain("plain");
    expect(m.textContent).not.toContain("!");
    expect(screen.queryByText("Нужно внимание")).toBeNull();
    const google = screen.getByRole("button", { name: "Google Search Console: Подключено и выбрано; Google Analytics 4: Не выбрано (необязательно)" });
    expect(google.className).toContain("ok");
    expect(google.textContent).toBe("✓Google");
  });

  it("нажатие открывает причину, дату последней проверки и что делать; Esc закрывает", async () => {
    mount({ listClients: vi.fn().mockResolvedValue(list([echo()])) });
    const m = await screen.findByRole("button", { name: "Яндекс Метрика: Подключено, визитов за период нет" });
    expect(m.getAttribute("title")).toContain("Последняя проверка данных: 18.12.2026, 16:40 МСК"); // и при наведении
    expect(m.getAttribute("aria-expanded")).toBe("false");
    expect(m.hasAttribute("aria-controls")).toBe(false); // закрыто: ссылки на несуществующий элемент нет (Н2)
    fireEvent.click(m);
    expect(m.getAttribute("aria-expanded")).toBe("true");
    expect(document.getElementById(m.getAttribute("aria-controls") ?? "")).toBeTruthy();
    const pop = screen.getByRole("group", { name: "Яндекс Метрика: Подключено, визитов за период нет" });
    expect(pop.textContent).toContain("Метрика проверена: визитов за период анализа нет");
    expect(pop.textContent).toContain("Последняя проверка данных: 18.12.2026, 16:40 МСК");
    expect(pop.textContent).toContain("визиты за последние дни есть");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("group", { name: "Яндекс Метрика: Подключено, визитов за период нет" })).toBeNull();
    // фокус ушел на соседний значок (Tab): окошко закрывается (Н1)
    fireEvent.click(m);
    const wm = screen.getByRole("button", { name: "Яндекс Вебмастер: Данные поступают" });
    fireEvent.blur(m, { relatedTarget: wm });
    expect(m.getAttribute("aria-expanded")).toBe("false");
    // Google: дата проверки доступа, не данных (решение 110)
    fireEvent.click(screen.getByRole("button", { name: /^Google Search Console: Подключено и выбрано/ }));
    const google = screen.getByRole("group", { name: /^Google Search Console: Подключено и выбрано/ }).textContent;
    expect(google).toContain("Последняя проверка доступа");
    expect(google).toContain("Google Analytics 4: Не выбрано (необязательно)");
  });

  it("повторное разрешение и техническая ошибка различаются; старый ответ без подробностей: «нет данных»", async () => {
    const row = item("6", { sources: { metrika: "reauth", webmaster: "error", gsc: "off", ga4: "off" }, problem: true });
    mount({ listClients: vi.fn().mockResolvedValue(list([row])) });
    const re = await screen.findByRole("button", { name: "Яндекс Метрика: Нужно заново разрешить доступ" });
    expect(re.className).toContain("crit");
    fireEvent.click(re);
    expect(screen.getByRole("group", { name: "Яндекс Метрика: Нужно заново разрешить доступ" }).textContent).toContain("подключить Яндекс заново");
    expect(screen.getByRole("group", { name: "Яндекс Метрика: Нужно заново разрешить доступ" }).textContent).toContain("Последняя проверка: нет данных");
    fireEvent.click(screen.getByRole("button", { name: "Яндекс Вебмастер: Техническая ошибка" }));
    expect(screen.getByRole("group", { name: "Яндекс Вебмастер: Техническая ошибка" }).textContent).toContain("Разобраться нам");
    expect(screen.getByText("Нужно внимание")).toBeTruthy();
  });

  it("разовый сбой при свежих данных: желтый, без «Нужно внимание» (Н3)", async () => {
    const row = item("12", { sources: { metrika: "error", webmaster: "ok", gsc: "off", ga4: "off" }, source_details: { metrika: { reason: "yandex_unavailable", checked_at: "2026-12-18T13:40:00Z", checked: "data", grace: true } } });
    mount({ listClients: vi.fn().mockResolvedValue(list([row])) });
    const m = await screen.findByRole("button", { name: "Яндекс Метрика: Разовый сбой сбора" });
    expect(m.className).toContain("warn");
    fireEvent.click(m);
    expect(screen.getByRole("group", { name: "Яндекс Метрика: Разовый сбой сбора" }).textContent).toContain("сбор повторится сам");
    expect(screen.queryByText("Нужно внимание")).toBeNull();
    // у Google свежесть не раскрывается (решение 110): даже с grace от сервера это не «разовый сбой» и без «данные получены»
    fireEvent.keyDown(document, { key: "Escape" });
  });

  it("значок Google показывает тот источник, где нужно действие", async () => {
    const row = item("14", { sources: { metrika: "ok", webmaster: "ok", gsc: "ok", ga4: "reauth" } });
    mount({ listClients: vi.fn().mockResolvedValue(list([row])) });
    const g = await screen.findByRole("button", { name: /^Google Search Console: Подключено и выбрано; Google Analytics 4: Нужно заново/ });
    expect(g.className).toContain("warn");
    expect(g.textContent).toBe("↻Google");
  });

  it("Google с ошибкой: без слов о свежести данных (Д1)", async () => {
    const row = item("13", { sources: { metrika: "ok", webmaster: "ok", gsc: "error", ga4: "off" }, source_details: { gsc: { reason: "unavailable", checked_at: "2026-12-18T09:00:00Z", checked: "access", grace: true } } });
    mount({ listClients: vi.fn().mockResolvedValue(list([row])) });
    const g = await screen.findByRole("button", { name: /^Google Search Console: Техническая ошибка/ });
    expect(g.className).toContain("warn");
    fireEvent.click(g);
    const text = screen.getByRole("group", { name: /^Google Search Console: Техническая ошибка/ }).textContent ?? "";
    expect(text).not.toContain("получены");
    expect(text).toContain("Последняя проверка доступа");
  });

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
    expect(screen.getAllByText("Ромашка").length).toBeGreaterThan(0);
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
          step("package", "Пакет назначен", "blocked", "team", "Нет тарифа: план не строится."),
          step("plan", "План месяца согласован", "wait", null, "Ждет согласования плана клиентом в кабинете.", ["Стратегия готова", "Пакет назначен"]),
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
    expect(within(box.querySelector('[data-blocker="package"]') as HTMLElement).getByText("За Echo AI")).toBeTruthy();
    expect((box.querySelector('[data-blocker="package"]') as HTMLElement).textContent).toContain("Мешает с 16.12.2026");
    expect((box.querySelector('[data-blocker="company"]') as HTMLElement).textContent).not.toContain("Мешает с");
    expect(screen.getByText("Сделано шагов: 1 из 4")).toBeTruthy();
    // ждущий шаг не выдает свою причину за текущую: «после шага», а не текст сервера
    const plan = document.querySelector('[data-step="plan"]') as HTMLElement;
    expect(plan.textContent).toContain("После шага: Стратегия готова, Пакет назначен");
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
    expect(await screen.findByText(/Почты владельца у нас нет: он вошел через Яндекс ID и не привязал почту/)).toBeTruthy();
    expect(screen.getByText("Почта не указана")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Скопировать текст" }));
    await vi.waitFor(() => expect(writeText).toHaveBeenCalledWith(expect.stringContaining("Привязать почту")));
    expect(await screen.findByRole("button", { name: "Скопировано" })).toBeTruthy();
    vi.unstubAllGlobals();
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
    expect(screen.getByRole("link", { name: "← Все клиенты" }).getAttribute("href")).toBe("/admin/clients?tab=all");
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
    fireEvent.click(await screen.findByText("Поставить на паузу"));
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
    expect(await screen.findByText(/На паузе \(клиент\)/)).toBeTruthy();
    expect(screen.getByText("ремонт сайта")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Снять паузу" }));
    await vi.waitFor(() => expect(resume).toHaveBeenCalledWith("7"));
  });

  it("метка «Тест»: ставится одной кнопкой, видна в карточке и так же снимается", async () => {
    const setClientTest = vi.fn().mockResolvedValue(undefined);
    const getClientOverview = vi.fn().mockResolvedValueOnce(card(row())).mockResolvedValue(card(row({ test: true })));
    const reread = vi.fn();
    const off = onProjectChanged(reread);
    mount({ getClientOverview, setClientTest }, "/admin/clients/7");
    fireEvent.click(await screen.findByRole("button", { name: "Отметить тестовым" }));
    fireEvent.click(await screen.findByRole("button", { name: "Снять метку" }));
    await waitFor(() => expect(reread).toHaveBeenCalledTimes(2)); // переключатель сайтов перечитывает метки
    off();
    expect(setClientTest.mock.calls).toEqual([["7", true], ["7", false]]);
    expect(screen.getByText("Тест")).toBeTruthy();
  });

  it("метку сохранить не удалось: ошибка словами, кнопка снова доступна", async () => {
    openCard(row(), { setClientTest: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    fireEvent.click(await screen.findByRole("button", { name: "Отметить тестовым" }));
    expect((await screen.findAllByText(/связ/i)).length).toBeGreaterThan(0);
    expect((screen.getByRole("button", { name: "Отметить тестовым" }) as HTMLButtonElement).disabled).toBe(false);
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
    expect(await screen.findByText("Почта ждет подтверждения")).toBeTruthy();
    expect(screen.getByText("Анна")).toBeTruthy();
    expect(screen.getByText("anna@yandex.example")).toBeTruthy();
    expect(screen.getByText("из Яндекс ID")).toBeTruthy();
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

  it("карточка: сравнение дублей фактами и порядок решения без удаления", async () => {
    const row = item("41", { duplicates: ["42"] });
    const dup = (id: string, over = {}) => ({ id, name: `Клиент ${id}`, slug: `c-${id}`, created_at: "2026-12-09T00:00:00Z", owner: { login_methods: ["yandex"], is_staff: true, email_state: "no_email", members: 1, last_activity_at: null }, stage: "connecting", sources: { metrika: "problem", webmaster: "ok", gsc: "ok", ga4: "off" }, publish: "action_required", plan: null, history_days: 90, articles: 0, published: 0, brief: true, site_off: false, ...over });
    openCard(row, {}, { duplicates: [dup("41"), dup("42", { owner: null, history_days: 3, brief: false })] });
    const table = await screen.findByRole("table", { name: "Сравнение клиентов с одним сайтом" });
    expect(within(table).getByText("Дней истории чисел: 90")).toBeTruthy();
    expect(within(table).getByText("Дней истории чисел: 3")).toBeTruthy();
    expect(within(table).getByRole("link", { name: "Клиент 42" })).toBeTruthy();
    expect(screen.getByText(/Ничего не объединяется и не удаляется само/)).toBeTruthy();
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
    expect(screen.getByText("ivan@yandex.example")).toBeTruthy();
    expect(screen.getByText(/кодом не подтверждена, для входа не используется/)).toBeTruthy();
    expect(screen.getByText("Иван")).toBeTruthy();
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

describe("Клиенты: один список вместо четырех подряд", () => {
  const me = { user: { id: "u", display_name: "Помощник", yandex_login: "helper", email: null, yandex_linked: true }, client: { id: "a", name: "К", slug: "k" }, platform_role: "admin", membership_role: "owner", admin_sections: ["clients"], connections: [], site: null };
  const project = (id: string) => ({ id, name: id, slug: id, role: "owner", site_url: `https://${id}.example`, current: id === "a" });
  const services = { yandex: "off", google: "off", site: "off", telegram: "off", vk: "off" };
  const row = (id: string, group: string) => ({ id, group, next: { code: "ok" }, services, package: null, visits: null, report: null });
  const Back = () => {
    const go = useNavigate();
    return <button onClick={() => go(-1)}>История назад</button>;
  };
  const open = (path: string, over: Record<string, unknown> = {}) => render(
    <ApiProvider api={{ ...noDeletions, me: vi.fn().mockResolvedValue(me), listClients: vi.fn().mockResolvedValue(list([item("1")])),
      listProjects: vi.fn().mockResolvedValue({ limit: 10, projects: ["a", "b", "c"].map(project) }),
      sitesOverview: vi.fn().mockResolvedValue([row("a", "run"), row("b", "wait"), row("c", "act")]), ...over } as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={["/", path]}>
          <Back />
          <Routes><Route path="/admin/clients/*" element={<Clients />} /></Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  const tabs = () => within(screen.getByRole("group", { name: "Какой список показать" }));
  const chosen = () => tabs().getAllByRole("button").find((b) => b.getAttribute("aria-pressed") === "true")?.getAttribute("aria-label")?.replace(/ \d+$/, "");
  const attention = (queue: unknown[]) => vi.fn().mockResolvedValue({ publications: [], articles: [], files: [], limit: 200, queue });
  const stall = (id: string, step: string, over = {}) => ({ client_id: id, client_name: id, site_url: `https://${id}.example`, step, title: `Шаг ${step}`, text: "", who: "client", hours: 96, ...over });

  it("сначала свои сайты, первыми те, где нужно действие; других списков на экране нет", async () => {
    open("/admin/clients", { listAttention: attention([stall("a", "x")]) });
    await waitFor(() => expect(screen.getAllByRole("article").map((el) => el.getAttribute("aria-label"))).toEqual(["Сайт c.example", "Сайт b.example", "Сайт a.example"]));
    expect(chosen()).toBe("Мои сайты");
    expect(screen.queryByRole("heading", { name: "Все клиенты Echo AI" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Что стоит по клиентам" })).toBeNull();
  });

  it("«Что стоит»: клиент один раз со всеми остановками, самый давний первым; число на вкладке это клиенты", async () => {
    open("/admin/clients", { listAttention: attention([stall("b", "x"), stall("a", "x", { hours: 5, who: "team" }), stall("b", "y", { hours: 3 })]) });
    fireEvent.click(await screen.findByRole("button", { name: "Что стоит 2" }));
    const box = within(await screen.findByRole("region", { name: "Что стоит по клиентам" }));
    expect(box.getAllByRole("link").map((a) => [a.textContent, a.getAttribute("href")])).toEqual([["b.example", "/admin/clients/b"], ["a.example", "/admin/clients/a"]]);
    expect(box.getByText("4 дн.")).toBeTruthy();
    expect(box.getAllByText("Ждем клиента")).toHaveLength(2);
    expect(box.getByText("За нами")).toBeTruthy();
    expect(screen.queryByRole("article")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Ждет решения" })).toBeNull(); // очередь это не решения
  });

  it("ничего не стоит и очередь не загрузилась это разные ответы", async () => {
    const { unmount } = open("/admin/clients?tab=stalls", { listAttention: attention([]) });
    expect(await screen.findByText("По клиентам ничего не стоит.")).toBeTruthy();
    unmount();
    open("/admin/clients?tab=stalls", { listAttention: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    expect(await screen.findByText(/«Что стоит» не загрузилось/)).toBeTruthy();
  });

  it("на вкладке число клиентов, у списка новые за неделю; без новых метки нет", async () => {
    const { unmount } = open("/admin/clients?tab=all", { listClients: vi.fn().mockResolvedValue(normalizeAdminClients({ ...list([item("1")]), total: 12, new: 1 })) });
    expect(await screen.findByRole("button", { name: "Все клиенты 12" })).toBeTruthy();
    expect(screen.getByText("Новых за неделю: 1")).toBeTruthy();
    unmount();
    open("/admin/clients?tab=all", { listClients: vi.fn().mockResolvedValue(normalizeAdminClients({ ...list([item("1")]), total: 12, new: 0 })) });
    await screen.findByRole("button", { name: "Все клиенты 12" });
    expect(screen.queryByText(/Новых за неделю/)).toBeNull();
  });

  it("«Назад» из карточки возвращает на ту же вкладку", async () => {
    open("/admin/clients", { getClientOverview: vi.fn().mockResolvedValue(card(item("1"))) });
    fireEvent.click(await screen.findByRole("button", { name: "Все клиенты 1" }));
    fireEvent.click(await screen.findByRole("link", { name: "a.ru" }));
    await screen.findByRole("link", { name: "← Все клиенты" });
    fireEvent.click(screen.getByRole("button", { name: "История назад" }));
    expect(await screen.findByRole("heading", { name: "Все клиенты Echo AI" })).toBeTruthy();
    expect(chosen()).toBe("Все клиенты");
  });

  it.each(["?q=вент", "?problem=1", "#all-clients", "?tab=all"])("адрес %s открывает список всех клиентов сразу", async (tail) => {
    open("/admin/clients" + tail);
    await screen.findByRole("link", { name: "a.ru" });
    expect(chosen()).toBe("Все клиенты");
  });

  it("поиск по прежней ссылке стерли: список остается, а не сменяется своими сайтами", async () => {
    open("/admin/clients?q=вент");
    fireEvent.change(await screen.findByPlaceholderText(/^Поиск:/), { target: { value: "" } });
    fireEvent.submit(screen.getByRole("search"));
    await screen.findByRole("link", { name: "a.ru" });
    expect(chosen()).toBe("Все клиенты");
  });

  it("набрали поиск и сразу ушли на другую вкладку: она остается открытой, поиск не теряется", async () => {
    const listClients = vi.fn().mockResolvedValue(list([item("1")]));
    open("/admin/clients?tab=all", { listClients });
    fireEvent.change(await screen.findByPlaceholderText(/^Поиск:/), { target: { value: "vent" } });
    fireEvent.click(screen.getByRole("button", { name: /^Что стоит/ }));
    await waitFor(() => expect(listClients).toHaveBeenLastCalledWith(expect.objectContaining({ q: "vent" })));
    expect(chosen()).toBe("Что стоит");
  });

  it("в списке видно, кто ведет сайт, какой наш и какой тестовый; себя не подписываем", async () => {
    const staff = (name: string | null, email: string) => ({ ...owner, name, email, is_staff: true });
    const rows = [item("1", { site_url: "https://one.example", owner: staff("Дарина", "d@example.test"), test: true }), item("2", { site_url: "https://two.example", internal: true, owner: staff("Дарина", "d@example.test") }),
      item("3", { site_url: "https://three.example", owner: staff("Я", "me@example.test") }), item("4", { site_url: "https://four.example", owner: staff(null, "helper@example.test") })];
    open("/admin/clients?tab=all", { me: vi.fn().mockResolvedValue({ ...me, projects: [{ ...project("a"), id: "3" }] }), listClients: vi.fn().mockResolvedValue(normalizeAdminClients(list(rows))) });
    const tags = async (site: string) => [...(await screen.findByRole("link", { name: site })).closest("td")!.querySelectorAll(".badge")].map((b) => b.textContent);
    expect(await tags("one.example")).toEqual(["Тест", "Ведет Дарина"]);
    expect(await tags("two.example")).toEqual(["Наш сайт"]);
    expect(await tags("three.example")).toEqual([]);
    expect(await tags("four.example")).toEqual(["Ведет helper"]); // имени нет: начало почты, как в «Моих сайтах»
  });

  it("новая заявка на удаление видна сверху ссылкой, одобренная только у срока удаления", async () => {
    const deletions = (over: Record<string, number>, delete_near = false) => vi.fn().mockResolvedValue({ counts: { new: 0, approved: 0, done: 0, declined: 0, withdrawn: 0, ...over }, response_working_days: 10, can_decide: false,
      items: [{ id: "d", client_id: "1", client_name: "К", status: over.new ? "new" : "approved", created_at: "2026-12-19T10:00:00Z", due_on: "2026-12-20", overdue: true, decided_at: null, note: null, client_ref: null, brief_copies: 0, overdue_from: null, decision_due_on: null, delete_by: over.new ? null : "2027-01-18", delete_near, hold: null }] });
    const { unmount } = open("/admin/clients", { listDeletionRequests: deletions({ new: 1 }) });
    expect(await screen.findByText(/Новых заявок на удаление данных: 1/)).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "Разобрать" }));
    await waitFor(() => expect(document.querySelector<HTMLDetailsElement>("#deletion")!.open).toBe(true));
    unmount();
    const plain = open("/admin/clients", { listDeletionRequests: deletions({ approved: 1 }) });
    expect(await screen.findByText("Одобрено: 1")).toBeTruthy();
    expect(screen.queryByText(/Новых|Подходит срок/)).toBeNull(); // прошел срок ответа, а не срок удаления
    plain.unmount();
    open("/admin/clients", { listDeletionRequests: deletions({ approved: 1 }, true) });
    expect(await screen.findByText(/^Подходит срок удаления по одобренным заявкам: 1, выполнить до 18\.01\.2027\./)).toBeTruthy();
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
          <Routes><Route path="/admin/clients/*" element={<Clients />} /></Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  fireEvent.click(await screen.findByRole("link", { name: "a.ru" }));
  fireEvent.click(await screen.findByRole("button", { name: "Настроить" }));
  expect(await screen.findByText("Сайт клиента: https://a.ru")).toBeTruthy();
  expect(getServicePackage).toHaveBeenCalledWith("service");
  expect(getServiceActivation).toHaveBeenCalledWith("service");
  expect(within(screen.getByRole("region", { name: "Тариф клиента" })).queryByRole("button")).toBeNull();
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
          <Routes><Route path="/admin/clients/*" element={<Clients />} /></Routes>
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
