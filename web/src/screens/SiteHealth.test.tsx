import { cleanup, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeSiteHealth } from "../api/client";
import { ApiRequestError, type Api, type HealthSource, type SiteHealth } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import SiteHealthScreen, { SourceCard } from "./SiteHealth";
import { HEALTH_STATUS, itemValue, managedReasonText, needsConnectLink, reasonText, setupReason } from "./siteHealthModel";

const src = (over: Partial<HealthSource> = {}): HealthSource => ({
  key: "search",
  title: "Показы и клики в Яндексе",
  origin: "Яндекс Вебмастер",
  status: "ok",
  reason: null,
  note: null,
  observed_at: "2026-12-04T03:00:00Z",
  period: { from: "2026-11-05T00:00:00Z", to: "2026-12-03T00:00:00Z" },
  items: [
    { key: "impressions", label: "Показы", value: 1200, text: null, unit: "шт." },
    { key: "clicks", label: "Клики", value: 0, text: null, unit: "шт." },
    { key: "avg_position", label: "Средняя позиция по данным Вебмастера", value: null, text: null, unit: "" },
  ],
  ...over,
});
const health = (sources: HealthSource[]): SiteHealth => ({ generated_at: "2026-12-11T10:00:00Z", site: "https://example.ru", sources });

function show(data: SiteHealth | Error) {
  const getSiteHealth = vi.fn().mockImplementation(() => (data instanceof Error ? Promise.reject(data) : Promise.resolve(data)));
  render(
    <MemoryRouter>
      <ApiProvider api={{ getSiteHealth } as unknown as Api}>
        <SiteHealthScreen />
      </ApiProvider>
    </MemoryRouter>,
  );
  return getSiteHealth;
}

function showSession(view: React.ReactNode, role: "member" | "owner", sources: HealthSource[] = []) {
  const me = { user: { id: "u" }, client: { id: "c" }, platform_role: "client", membership_role: role, decides: true, connections: [], site: { url: "https://example.ru", engine: "other" } };
  const api = { me: vi.fn().mockResolvedValue(me), getSiteHealth: vi.fn().mockResolvedValue(health(sources)) };
  const Ready = () => (useSession().state.status === "ready" ? <>{view}</> : null);
  render(<MemoryRouter><ApiProvider api={api as unknown as Api}><SessionProvider><Ready /></SessionProvider></ApiProvider></MemoryRouter>);
}

describe("Здоровье сайта", () => {
  it.each([
    ["verification_needed", "Права на сайт в Вебмастере не подтверждены."],
    ["google_not_connected", "Google не подключен. Подключение по желанию."],
    ["google_scope_not_granted", "Нет доступа к данным этого сервиса Google."],
    ["google_refresh_rejected", "Доступ к Google отозван или истек."],
    ["group", "Google не подключен"],
  ])("клиент на сопровождении видит причину и помощь менеджера без задания подключить сервис: %s", async (reason, text) => {
    const off = gsc({ status: "no_data", reason: "google_not_connected", items: [], observed_at: null, period: null });
    const sources = reason === "group" ? [off, { ...off, key: "google_traffic", title: "Визиты" }]
      : [reason === "verification_needed" ? src({ key: "webmaster", reason, status: "action_required", items: [] }) : gsc({ ...off, reason, status: reason === "google_refresh_rejected" ? "action_required" : "no_data" })];
    showSession(<SiteHealthScreen />, "member", sources);
    expect(await screen.findByText(/ваш менеджер Echo AI/)).toBeTruthy();
    expect(document.body.textContent).toContain(text);
    expect(document.body.textContent).not.toMatch(/«Подключения|Подтвердите их|вы не выдали|Подключите Google/);
    expect(document.querySelector('a[href^="/connect"]')).toBeNull();

    cleanup();
    showSession(<SiteHealthScreen />, "owner", sources);
    expect((await screen.findByText(reason === "group" ? "Подключить" : "Открыть «Подключения»")).getAttribute("href")).toBe("/connect");
    expect(screen.queryByText(/ваш менеджер Echo AI/)).toBeNull();
    if (reason === "google_refresh_rejected") expect(document.body.textContent).toContain("Подключите Google заново");
  });

  it.each([
    ["google_search", "scope_missing", "Google не дал доступ"],
    ["google_traffic", "forbidden", "Google не дал доступ"],
    ["google_search", "token_rejected", "Google отклонил"],
    ["google_search", "google_unknown", "Подключение Google требует действия"],
    ["search", "not_found", "нет в аккаунте Яндекса"],
    ["search", "forbidden", "Нет доступа"],
    ["search", "token_rejected", "Яндекс не принял"],
    ["search", "wm_not_indexed", "сайта пока нет в поиске"],
    ["search", "subject_changed", "Прежние числа не показываем"],
    ["probe", "other_site", "другому адресу"],
    ["sitemap", "sitemap_not_found", "Карта сайта не найдена"],
  ])("у клиента на сопровождении причина и один ответственный: %s %s", async (key, reason, text) => {
    const status = ["other_site", "subject_changed", "wm_not_indexed"].includes(reason) ? "no_data" : ["sitemap_not_found", "google_unknown"].includes(reason) ? "action_required" : "error";
    showSession(<SourceCard s={src({ key, reason, status })} />, "member");
    expect(await screen.findByText(/ваш менеджер Echo AI/)).toBeTruthy();
    expect(document.body.textContent).toContain(text);
    expect(document.body.textContent).not.toMatch(/У вашего|Добавьте|Запустите|Подключите|Вы сменили|проверьте/);
    expect(screen.queryByRole("link")).toBeNull();
  });

  it.each([
    ["host_not_selected", "Не выбран сайт в Вебмастере."],
    ["counter_not_selected", "Не выбран счетчик Метрики."],
  ])("приоритет причины над заданием менеджера, отключенный сайт без заданий: %s", async (reason, text) => {
    const s = src({ status: "no_data", reason });
    const lead = { note: "Подтвердите, что доступ дал клиент", label: "Настроить", to: "/connect" };
    showSession(<SourceCard s={s} lead={lead} />, "member");
    expect(await screen.findByText(text)).toBeTruthy();
    expect(document.body.textContent).not.toContain(lead.note);
    cleanup();
    showSession(<SourceCard s={s} lead={lead} quiet />, "member");
    await screen.findByRole("article");
    expect(document.body.textContent).not.toMatch(/менеджер|Не выбран|Подтвердите/);
  });

  it("клиент на сопровождении без адреса не получает ссылку на его ввод", async () => {
    const empty = (key: string) => src({ key, status: "no_data", reason: "site_missing", items: [], observed_at: null, period: null });
    showSession(<SiteHealthScreen />, "member", [empty("probe"), empty("webmaster")]);
    expect(await screen.findByText(/ваш менеджер Echo AI/)).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/Сначала укажите сайт/);
    expect(document.querySelector('a[href^="/connect"]')).toBeNull();
  });

  it("отказ в доступе у клиента на сопровождении не путает Google и Яндекс", () => {
    const failure = { status: "error" as const, reason: "token_rejected" };
    expect(managedReasonText(gsc(failure))).toBe("Google отклонил доступ при последнем сборе.");
    expect(managedReasonText(src(failure))).toBe("Яндекс не принял доступ при сборе.");
    expect(managedReasonText(gsc({ ...failure, reason: "support_hidden" }))).toBeNull();
    expect(managedReasonText(src({ ...failure, status: "ok" }))).toBeNull();
  });

  it("у источника есть происхождение, дата и период; ноль показывается нулем, а нет данных словами", async () => {
    show(health([src()]));
    const card = await screen.findByRole("article", { name: "Показы и клики в Яндексе" });
    expect(within(card).getByText(/Источник: Яндекс Вебмастер/)).toBeTruthy();
    expect(within(card).getByText(/Данные на 04\.12\.2026/)).toBeTruthy();
    expect(within(card).getByText(/за период 05\.11\.2026 - 03\.12\.2026/)).toBeTruthy();
    expect(within(card).getByText("1 200 шт.")).toBeTruthy();
    expect(within(card).getByText("0 шт.")).toBeTruthy();
    expect(within(card).getByText("нет данных")).toBeTruthy();
  });

  it("сбой одного источника не прячет другие", async () => {
    show(
      health([
        src({ key: "goals", title: "Цели и визиты", origin: "Яндекс Метрика", status: "error", reason: "yandex_unavailable" }),
        src(),
      ]),
    );
    const bad = await screen.findByRole("article", { name: "Цели и визиты" });
    expect(within(bad).getByText("Сбой сбора данных")).toBeTruthy();
    const good = screen.getByRole("article", { name: "Показы и клики в Яндексе" });
    expect(within(good).getByText("Данные свежие")).toBeTruthy();
  });

  it("неполадки стоят первыми и раскрыты, исправное свернуто", async () => {
    show(health([src(), src({ key: "goals", title: "Цели и визиты", status: "error", reason: "yandex_unavailable" }), src({ key: "indexing", title: "Индексация", status: "stale" })]));
    await screen.findByRole("article", { name: "Цели и визиты" });
    expect(screen.getAllByRole("article").map((a) => [a.getAttribute("data-source"), a.querySelector("details")!.open])).toEqual([
      ["goals", true], ["indexing", true], ["search", false],
    ]);
  });

  it("в Google неполадка тоже первая", async () => {
    show(health([src({ key: "google_search", title: "Показы в Google" }), src({ key: "google_genai", title: "Страницы в Google", status: "error", reason: "error" })]));
    await screen.findByRole("article", { name: "Показы в Google" });
    expect(screen.getAllByRole("article").map((a) => a.getAttribute("data-source"))).toEqual(["google_genai", "google_search"]);
  });

  it.each([
    ["критическая проблема Вебмастера при свежих данных", src({ items: [{ key: "problems_critical", label: "Критические", value: 1, text: null, unit: "" }] }), true],
    ["проблем Вебмастера ноль", src({ items: [{ key: "problems_critical", label: "Критические", value: 0, text: null, unit: "" }] }), false],
    ["статьи долго не в поиске", src({ items: [{ key: "articles_not_in_search_14d", label: "Не в поиске", value: 2, text: null, unit: "" }] }), true],
    ["сайт в Вебмастере не выбран", src({ status: "no_data", reason: "host_not_selected", items: [], observed_at: null }), true],
    ["Google по желанию не подключен", src({ key: "google_search", status: "no_data", reason: "google_not_connected", items: [], observed_at: null }), false],
    ["данных еще нет, ждать нечего", src({ status: "no_data", reason: "no_numbers", items: [], observed_at: null }), false],
    ["проверка не открыла сайт", src({ key: "probe", status: "no_data", reason: "site_unreachable", items: [] }), true],
    ["Яндекс говорит, что сайта нет в поиске", src({ status: "no_data", reason: "wm_not_indexed", items: [], observed_at: null }), true],
    ["проверен прежний адрес", src({ key: "probe", status: "no_data", reason: "other_site", items: [], observed_at: null }), true],
    ["карту отправить нельзя, от человека ничего не нужно", src({ key: "sitemap", status: "no_data", reason: "sitemap_permission_missing", items: [] }), false],
    ["карта сайта не найдена", src({ key: "sitemap", status: "action_required", reason: "sitemap_not_found", items: [] }), true],
    ["в коде другой счетчик", src({ key: "probe", items: [{ key: "metrika_in_code", label: "Метрика в коде главной", value: null, text: "В коде главной другой счетчик", unit: "" }] }), true],
    ["счетчик совпадает", src({ key: "probe", items: [{ key: "metrika_in_code", label: "Метрика в коде главной", value: null, text: "Счетчик в коде главной совпадает с выбранным", unit: "" }] }), false],
    ["Яндекс еще собирает данные", src({ status: "no_data", reason: "wm_not_loaded", items: [], observed_at: null }), false],
  ])("раскрыта ли строка: %s", async (_name, s, open) => {
    show(health([s]));
    expect((await screen.findByRole("article")).querySelector("details")!.open).toBe(open);
  });

  it("нет подключения: объяснение и ссылка на «Подключения»", async () => {
    show(health([src({ status: "not_connected", items: [], observed_at: null, period: null })]));
    const card = await screen.findByRole("article", { name: "Показы и клики в Яндексе" });
    expect(within(card).getByText(/Яндекс не подключен: без него нет данных/)).toBeTruthy();
    expect(within(card).getByRole("link", { name: /Подключения/ }).getAttribute("href")).toBe("/connect");
    expect(within(card).getByText(/Данных пока нет/)).toBeTruthy();
  });

  it("не обещает позиции и трафик и не снимает выдачу", async () => {
    show(health([src()]));
    await screen.findByRole("article", { name: "Показы и клики в Яндексе" });
    const page = document.body.textContent ?? "";
    expect(page).toMatch(/Выдачу сами не снимаем/);
    expect(page).toMatch(/позиции не обещаем/);
    expect(page).not.toMatch(/гарант|рост трафика|топ-/i);
    expect(page).not.toMatch(/\u0451/i);
  });

  it.each([[false, "Числа появятся, когда счетчик заработает на сайте."], [true, "Числа появятся после первого сбора, он идет раз в сутки."]])("первых чисел еще не было, код на сайте %s: одна строка вместо пустых карточек (Issue #1206)", async (code, text) => {
    const wait = (key: string, title: string) => src({ key, title, status: "no_data", reason: "not_collected_yet", items: [], observed_at: null, period: null });
    const data = health([src({ key: "probe", title: "Проверка сайта" }), wait("search", "Показы и клики в Яндексе"), wait("goals", "Цели и визиты"), wait("speed", "Скорость главной страницы")]);
    const me = { user: { id: "u", display_name: "Д" }, client: { id: "c", name: "К", slug: "k" }, platform_role: "admin", membership_role: "owner", admin_sections: [],
      connections: [{ provider: "yandex", status: "connected" }], site: { url: "https://example.ru", engine: "other", metrika_counter_id: "11", webmaster_host_id: null } };
    const api = { me: vi.fn().mockResolvedValue(me), getSiteHealth: vi.fn().mockResolvedValue(data), getSiteSetup: vi.fn().mockResolvedValue({ status: "active", steps: { counter: true, webmaster: false, code, data: false } }) };
    const Ready = () => (useSession().state.status === "ready" ? <SiteHealthScreen /> : null);
    render(<MemoryRouter><ApiProvider api={api as unknown as Api}><SessionProvider><Ready /></SessionProvider></ApiProvider></MemoryRouter>);
    expect(await screen.findByText(text)).toBeTruthy();
    expect(screen.getAllByRole("article").map((a) => a.getAttribute("data-source"))).toEqual(["probe"]);
  });

  it("карточки остаются: ждет один источник, есть прежние числа, это Google или доступ Яндекса отвалился", async () => {
    const wait = (key: string, over: Partial<HealthSource> = {}) => src({ key, title: key, status: "no_data", reason: "not_collected_yet", items: [], observed_at: null, period: null, ...over });
    for (const list of [[wait("search")], [wait("search"), wait("goals", { observed_at: "2026-12-10T00:00:00Z" })], [wait("search"), wait("goals", { items: [{ key: "a", label: "А", value: 1, text: null, unit: "" }] })],
      [wait("google_search"), wait("google_traffic")], [wait("search"), wait("goals"), wait("connection", { status: "action_required", reason: "refresh_rejected" })]]) {
      show(health(list));
      expect(await screen.findAllByRole("article")).toHaveLength(list.length);
      cleanup();
    }
  });

  it("нет сайта: одна карточка вместо блока на каждый источник (Issue #569)", async () => {
    const miss = (key: string, title: string) => src({ key, title, status: "no_data", reason: "site_missing", items: [], observed_at: null, period: null });
    const conn = src({ key: "connection", title: "Подключение Яндекса", status: "no_data", reason: "not_checked_yet", items: [{ key: "access", label: "Доступ", value: null, text: "Подключено", unit: "" }], observed_at: null, period: null });
    show({ ...health([miss("probe", "Проверка сайта"), conn, miss("search", "Показы и клики в Яндексе"), miss("goals", "Цели и визиты"), miss("google_search", "Показы и клики в Google")]), site: null });
    const card = await screen.findByRole("region", { name: "Нет данных" });
    expect(within(card).getByText("Сначала укажите сайт.")).toBeTruthy();
    expect(within(card).queryByText(/Причина|Проверка сайта/)).toBeNull(); // без перечня источников (Issue #907)
    expect(within(card).getByRole("link", { name: "Указать сайт" }).getAttribute("href")).toBe("/connect?step=site");
    expect(screen.queryByRole("article", { name: "Проверка сайта" })).toBeNull();
    expect(screen.queryByRole("article", { name: "Показы и клики в Google" })).toBeNull();
    expect(screen.queryByRole("heading", { name: /^Google/, level: 2 })).toBeNull();
    // у подключения есть строка «Подключено»: это данные, блок остается своим
    expect(screen.getByRole("article", { name: "Подключение Яндекса" })).toBeTruthy();
    expect(screen.queryAllByRole("link", { name: /Подключения/ })).toHaveLength(0);
  });

  it("Яндекс отключен и Google не подключен: причины одной строкой, источник с числами остается блоком", async () => {
    const off = (key: string, title: string) => src({ key, title, status: "not_connected", items: [], observed_at: null, period: null });
    show(health([off("search", "Показы и клики в Яндексе"), off("goals", "Цели и визиты"), gsc({ status: "no_data", reason: "google_not_connected", items: [], observed_at: null, period: null }), src({ key: "speed", title: "Скорость главной страницы", origin: "PageSpeed" })]));
    const card = await screen.findByRole("region", { name: "Нет данных" });
    expect(within(card).getByText("Причина: Яндекс не подключен.")).toBeTruthy();
    // один источник Google без подключения остается своим блоком в разделе «Google», в верхнюю карточку не уходит
    expect(within(card).queryByText(/Google/)).toBeNull();
    expect(screen.getByRole("article", { name: "Показы и клики в Google" })).toBeTruthy();
    expect(within(screen.getByRole("article", { name: "Скорость главной страницы" })).getByText("Данные свежие")).toBeTruthy();
    expect(screen.queryByRole("article", { name: "Цели и визиты" })).toBeNull();
  });

  it("Яндекс с данными, Google не подключен: нет «Нет данных» наверху, Google своей карточкой в разделе «Google» по желанию", async () => {
    const off = (key: string, title: string) => gsc({ key, title, status: "no_data", reason: "google_not_connected", items: [], observed_at: null, period: null });
    show(health([src(), off("google_search", "Показы и клики в Google"), off("google_genai", "Генеративный поиск Google"), off("google_traffic", "Визиты по данным Google Analytics 4")]));
    const group = await screen.findByRole("region", { name: "Google по желанию" });
    expect(screen.queryByRole("region", { name: "Нет данных" })).toBeNull();
    expect(group.textContent).toMatch(/по желанию/);
    const card = within(group).getByRole("region", { name: "Google не подключен" });
    expect(within(card).getByText(/Показы и клики в Google, Генеративный поиск Google, Визиты по данным Google Analytics 4/)).toBeTruthy();
    expect(within(card).queryByText(/Причина/)).toBeNull(); // заголовок уже называет причину
    expect(within(card).getByRole("link", { name: "Подключить" }).getAttribute("href")).toBe("/connect");
    expect(within(screen.getByRole("article", { name: "Показы и клики в Яндексе" })).getByText("Данные свежие")).toBeTruthy();
    // карточка Google стоит после блоков Яндекса
    const yandex = screen.getByRole("article", { name: "Показы и клики в Яндексе" });
    expect(yandex.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("в карточку «Нет данных» не попадают сбой, нужное действие, другие причины и источники с датой или числами", async () => {
    const empty = { items: [], observed_at: null, period: null };
    const miss = (key: string, title: string) => src({ key, title, status: "no_data", reason: "site_missing", ...empty });
    const own: HealthSource[] = [
      src({ key: "goals", title: "Сбой без чисел", status: "error", reason: "yandex_unavailable", ...empty }),
      src({ key: "connection", title: "Нужно действие", status: "action_required", reason: "refresh_rejected", ...empty }),
      src({ key: "webmaster", title: "Сайт Вебмастера не выбран", status: "no_data", reason: "host_not_selected", ...empty }),
      gsc({ key: "google_search", title: "Google без строк", status: "no_data", reason: "google_no_rows", ...empty }),
      src({ key: "indexing", title: "Без сайта, но с датой", status: "no_data", reason: "site_missing", items: [], observed_at: "2026-12-04T03:00:00Z", period: null }),
      src({ key: "sitemap", title: "Не подключен, но с числами", status: "not_connected", reason: null, observed_at: null, period: null }),
    ];
    show(health([miss("probe", "Проверка сайта"), miss("search", "Показы и клики в Яндексе"), ...own]));
    const card = await screen.findByRole("region", { name: "Нет данных" });
    for (const s of own) {
      expect(within(card).queryByText(new RegExp(s.title))).toBeNull();
      expect(screen.getByRole("article", { name: s.title })).toBeTruthy();
    }
  });

  it("setupReason: только нет сайта, Яндекса или Google, без чисел и даты", () => {
    const empty = { items: [], observed_at: null };
    expect(setupReason({ status: "no_data", reason: "site_missing", ...empty })).toBe("site_missing");
    expect(setupReason({ status: "not_connected", reason: null, ...empty })).toBe("not_connected");
    expect(setupReason({ status: "no_data", reason: "google_not_connected", ...empty })).toBe("google_not_connected");
    for (const reason of ["host_not_selected", "google_no_rows", "support_hidden", "subject_changed", "not_collected_yet", "google_scope_not_granted"])
      expect(setupReason({ status: "no_data", reason, ...empty }), reason).toBeNull();
    for (const status of ["error", "action_required", "stale", "pending", "ok"] as const)
      expect(setupReason({ status, reason: "site_missing", ...empty }), status).toBeNull();
    expect(setupReason({ status: "no_data", reason: "site_missing", items: [], observed_at: "2026-12-04T03:00:00Z" })).toBeNull();
    expect(setupReason({ status: "not_connected", reason: null, items: src().items, observed_at: null })).toBeNull();
  });

  it("числа Google скрыты от смотрящего: «Скрыто», а не «Нет данных»", async () => {
    show(health([src({ key: "google_search", title: "Показы в Google", origin: "Google Search Console", status: "no_data", reason: "support_hidden", items: [], observed_at: null, period: null }), src()]));
    const row = await screen.findByRole("article", { name: "Показы в Google" });
    expect(within(row).getByText("Скрыто")).toBeTruthy();
    expect(row.textContent).toMatch(/видит только тот, кто ведет сайт/);
    expect(row.textContent).not.toMatch(/Нет данных|Данных пока нет/);
  });

  it("ошибка загрузки показывает сообщение", async () => {
    show(new ApiRequestError("network", 0));
    expect(await screen.findByText("Не удалось загрузить страницу")).toBeTruthy();
  });
});

const gsc = (over: Partial<HealthSource> = {}): HealthSource =>
  src({
    key: "google_search",
    title: "Показы и клики в Google",
    origin: "Google Search Console",
    observed_at: "2026-12-14T03:00:00Z",
    period: { from: "2026-11-16T00:00:00Z", to: "2026-12-11T00:00:00Z" },
    items: [
      { key: "impressions", label: "Показы", value: 2300, text: null, unit: "шт." },
      { key: "ctr", label: "CTR (доля кликов от показов)", value: 2.65, text: null, unit: "%" },
      { key: "avg_position", label: "Средняя позиция по данным Search Console", value: null, text: null, unit: "" },
    ],
    ...over,
  });

describe("Здоровье сайта: блок Google (Issue #335)", () => {
  it("числа Google в отдельном блоке с подписью источника и датой, Яндекс отдельно", async () => {
    show(health([src(), gsc()]));
    const group = (await screen.findByRole("heading", { name: /^Google/, level: 2 })).closest("section") as HTMLElement;
    const card = within(group).getByRole("article", { name: "Показы и клики в Google" });
    expect(within(card).getByText(/Источник: Google Search Console/)).toBeTruthy();
    expect(within(card).getByText(/Данные на 14\.12\.2026/)).toBeTruthy();
    expect(within(card).getByText(/за период 16\.11\.2026 - 11\.12\.2026/)).toBeTruthy();
    expect(within(card).getByText("2 300 шт.")).toBeTruthy();
    expect(within(card).getByText("2,65 %")).toBeTruthy();
    expect(within(card).getByText("нет данных")).toBeTruthy(); // позиции нет: слова, не ноль
    expect(within(group).queryByRole("article", { name: "Показы и клики в Яндексе" })).toBeNull();
    const yandex = screen.getByRole("article", { name: "Показы и клики в Яндексе" });
    expect(group.contains(yandex)).toBe(false);
    expect(document.body.textContent).toMatch(/числа не складываются/);
  });

  it("нет подключения Google: «нет данных», объяснение и ссылка; Яндекс не затронут", async () => {
    show(health([src(), gsc({ status: "no_data", reason: "google_not_connected", items: [], observed_at: null, period: null })]));
    const card = await screen.findByRole("article", { name: "Показы и клики в Google" });
    expect(within(card).getByText("Нет данных")).toBeTruthy();
    expect(within(card).getByText(/Google не подключен/)).toBeTruthy();
    expect(within(card).getByText(/Данных пока нет/)).toBeTruthy();
    expect(within(card).getByRole("link", { name: /Подключения/ }).getAttribute("href")).toBe("/connect");
    expect(within(screen.getByRole("article", { name: "Показы и клики в Яндексе" })).getByText("Данные свежие")).toBeTruthy();
  });

  it("сбой Google не прячет Яндекс и показывает прежние числа с датой", async () => {
    show(health([src(), gsc({ status: "error", reason: "unavailable" })]));
    const card = await screen.findByRole("article", { name: "Показы и клики в Google" });
    expect(within(card).getByText("Сбой сбора данных")).toBeTruthy();
    expect(within(card).getByText("2 300 шт.")).toBeTruthy();
    expect(within(card).getByText(/Google не ответил/)).toBeTruthy();
    expect(within(screen.getByRole("article", { name: "Показы и клики в Яндексе" })).getByText("1 200 шт.")).toBeTruthy();
  });

  it("сервер без источников Google: блока Google нет", async () => {
    show(health([src()]));
    await screen.findByRole("article", { name: "Показы и клики в Яндексе" });
    expect(screen.queryByRole("heading", { name: /^Google/, level: 2 })).toBeNull();
  });

  it("причины Google названы простыми словами без кодов и ведут на «Подключения»; невыбранный GA4 не зовет выбрать (решение 802)", () => {
    for (const reason of ["google_not_connected", "google_scope_not_granted", "gsc_not_selected", "ga4_not_selected"]) {
      expect(reasonText({ status: "no_data", reason })).toBeTruthy();
      expect(reasonText({ status: "no_data", reason })).not.toContain(reason);
      expect(needsConnectLink({ status: "no_data", reason })).toBe(reason !== "ga4_not_selected");
    }
    expect(reasonText({ status: "no_data", reason: "ga4_not_selected" })).toMatch(/необязателен.*счетчик уже стоит/);
    expect(reasonText({ status: "no_data", reason: "ga4_not_selected" })).not.toMatch(/согласи/);
    // выдан не тот сервис: совет «подключите заново» может отнять выданное (Issue #561), ведем на «Подключения»
    expect(reasonText({ status: "no_data", reason: "google_scope_not_granted" })).not.toMatch(/Подключите Google заново/);
    expect(reasonText({ status: "action_required", reason: "google_refresh_rejected" })).toMatch(/Подключите Google заново/);
    expect(reasonText({ status: "action_required", reason: "google_refresh_rejected" })).not.toMatch(/Яндекс/);
  });

  it("общие коды сбоя: текст по источнику, сбой Яндекса не называет Google и наоборот", () => {
    for (const reason of ["token_rejected", "rate_limited", "forbidden", "bad_response", "unavailable", "scope_missing"]) {
      const yandex = reasonText({ key: "search", status: "error", reason }) ?? "";
      expect(yandex).not.toMatch(/Google/);
      expect(reasonText({ key: "google_search", status: "error", reason })).toMatch(/Google/);
      expect(reasonText({ key: "google_traffic", status: "error", reason })).not.toMatch(/Яндекс|Вебмастер|Метрик/);
    }
  });

  it("сбой Яндекса с общим кодом на экране без слова Google в карточке", async () => {
    show(health([src({ key: "goals", title: "Цели и визиты", origin: "Яндекс Метрика", status: "error", reason: "rate_limited" }), gsc()]));
    const card = await screen.findByRole("article", { name: "Цели и визиты" });
    expect(card.textContent).not.toMatch(/Google/);
    expect(within(card).getByText("Сбой сбора данных")).toBeTruthy();
  });

  it("Google без строк: своя честная причина с датой проверки, не «сбор не подключен»", async () => {
    show(health([gsc({ status: "no_data", reason: "google_no_rows", items: [], observed_at: null, period: null, note: "Проверено: 14.12.2026" })]));
    const card = await screen.findByRole("article", { name: "Показы и клики в Google" });
    expect(within(card).getByText(/Google пока не вернул данных за период/)).toBeTruthy();
    expect(within(card).getByText("Проверено: 14.12.2026")).toBeTruthy();
    expect(within(card).getByText("Нет данных")).toBeTruthy();
    expect(card.textContent).not.toMatch(/еще не подключен/);
    expect(needsConnectLink({ status: "no_data", reason: "google_no_rows" })).toBe(false);
  });

  it("первый день до первого сбора Google: сбор идет раз в сутки, а не «не подключен»", () => {
    const t = reasonText({ key: "google_traffic", status: "no_data", reason: "not_collected_yet" });
    expect(t).toMatch(/раз в сутки/);
    expect(t).not.toMatch(/еще не подключен/);
    expect(reasonText({ key: "speed", status: "no_data", reason: "not_collected_yet" })).toMatch(/еще не подключен/);
  });

  it("первый сбор идет: «собираем первые числа», а не «чисел нет» и не сбой (first_collect)", () => {
    for (const key of ["goals", "search", "google_search"]) {
      const t = reasonText({ key, status: "pending", reason: "first_collect" });
      expect(t).toMatch(/Собираем первые числа/);
      expect(t).not.toMatch(/раз в сутки|не подключен|сбой/i);
    }
  });

  it("не обещает позиции и трафик", async () => {
    show(health([src(), gsc()]));
    await screen.findByRole("article", { name: "Показы и клики в Google" });
    const page = document.body.textContent ?? "";
    expect(page).not.toMatch(/гарант|рост трафика|топ-/i);
    expect(page).not.toMatch(/\u0451/i);
  });
});

describe("Подписи здоровья сайта", () => {
  it("значения: ноль это ноль, нет данных это слова, текст как есть", () => {
    expect(itemValue({ key: "a", label: "", value: 0, text: null, unit: "" })).toBe("0");
    expect(itemValue({ key: "a", label: "", value: null, text: null, unit: "шт." })).toBe("нет данных");
    expect(itemValue({ key: "a", label: "", value: null, text: "WordPress", unit: "" })).toBe("WordPress");
    expect(itemValue({ key: "a", label: "", value: 12.4, text: null, unit: "" })).toBe("12,4");
  });
  it("незнакомая причина ошибки не выдумывается, код не показывается", () => {
    expect(reasonText({ status: "error", reason: "weird_code_42" })).not.toMatch(/weird_code_42/);
    expect(reasonText({ status: "ok", reason: null })).toBeNull();
    expect(reasonText({ status: "no_data", reason: "weird" })).toBeNull();
  });
  it("причины сервера названы простыми словами, сбор не обещается", () => {
    for (const reason of ["subject_changed", "no_numbers", "data_unreadable", "last_check_failed", "not_collected_yet"]) {
      expect(reasonText({ status: "no_data", reason })).toBeTruthy();
    }
    expect(reasonText({ status: "no_data", reason: "wm_not_loaded" })).toMatch(/еще собирает данные.*ничего не нужно/);
    expect(reasonText({ status: "no_data", reason: "wm_not_indexed" })).toMatch(/нет в поиске.*не закрыт ли/);
    expect(needsConnectLink({ status: "no_data", reason: "wm_not_loaded" })).toBe(false);
    expect(reasonText({ status: "no_data", reason: "not_collected_yet" })).toMatch(/еще не собирались/);
    expect(reasonText({ status: "no_data", reason: "not_collected_yet" })).not.toMatch(/по расписанию/);
    expect(reasonText({ status: "stale", reason: null })).toMatch(/давно не обновлялись/);
  });
  it("застывшая история Вебмастера объяснена словами, число не называется свежим (Issue 607)", () => {
    const text = reasonText({ status: "stale", reason: "history_stalled" });
    expect(text).toMatch(/не присылает/);
    expect(text).not.toMatch(/history_stalled/);
    expect(HEALTH_STATUS.stale.label).toBe("Данные устарели");
  });
  it("тон статуса: зеленый только у «Данные свежие», «Нет данных» и «Яндекс не подключен» без цвета", () => {
    expect(HEALTH_STATUS.ok.tone).toBe("ok");
    expect(HEALTH_STATUS.no_data.tone).toBeUndefined();
    expect(HEALTH_STATUS.not_connected.tone).toBeUndefined();
    for (const key of ["pending", "stale", "error", "action_required"] as const) expect(HEALTH_STATUS[key].tone).not.toBe("ok");
  });
  it("скоро истекающий доступ назван словами и ведет на «Подключения», зеленым не показывается", async () => {
    expect(reasonText({ status: "action_required", reason: "token_expiring" })).toMatch(/скоро истечет/);
    expect(needsConnectLink({ status: "action_required", reason: "token_expiring" })).toBe(true);
    show(health([src({ key: "connection", title: "Подключение Яндекса", origin: "Echo AI", status: "action_required", reason: "token_expiring", items: [], period: null })]));
    const card = await screen.findByRole("article", { name: "Подключение Яндекса" });
    expect(within(card).getByText("Нужно действие")).toBeTruthy();
    expect(within(card).queryByText("Данные свежие")).toBeNull();
  });
  it("карта сайта и коды сбоя сбора Вебмастера: простые слова, без ссылки на «Интеграции» для карты", () => {
    for (const reason of ["sitemap_not_found", "sitemap_empty", "sitemap_unreadable", "sitemap_site_unreachable", "sitemap_permission_missing", "sitemap_send_failed", "sitemap_not_sent_yet", "sitemap_send_unknown"]) {
      expect(reasonText({ status: "no_data", reason })).toBeTruthy();
    }
    for (const reason of ["rate_limited", "yandex_unavailable", "token_rejected", "bad_response", "forbidden", "not_found", "timeout", "quota_exceeded", "error"]) {
      const text = reasonText({ status: "error", reason });
      expect(text).toBeTruthy();
      expect(text).not.toContain(reason);
    }
    expect(reasonText({ status: "no_data", reason: "diagnostics_not_checked" })).toMatch(/^Яндекс еще не проверил сайт/);
    expect(reasonText({ status: "no_data", reason: "diagnostics_partial" })).toMatch(/не полностью/);
    expect(reasonText({ status: "no_data", reason: "sitemap_permission_missing" })).toMatch(/в Вебмастер не отправляем/);
    expect(needsConnectLink({ status: "action_required", reason: "sitemap_not_found" })).toBe(false);
    expect(needsConnectLink({ status: "action_required", reason: "sitemap_empty" })).toBe(false);
  });
  it("ссылка на интеграции только там, где клиент может что-то сделать", () => {
    expect(needsConnectLink({ status: "action_required", reason: "refresh_rejected" })).toBe(true);
    expect(needsConnectLink({ status: "no_data", reason: "host_not_selected" })).toBe(true);
    expect(needsConnectLink({ status: "no_data", reason: "not_collected_yet" })).toBe(false);
    expect(needsConnectLink({ status: "ok", reason: null })).toBe(false);
  });
});

describe("normalizeSiteHealth", () => {
  it("неизвестный статус это no_data, число не число это null, а не ноль", () => {
    const h = normalizeSiteHealth({
      generated_at: "x",
      site: null,
      sources: [{ key: "k", title: "T", origin: "O", status: "ok", items: [{ key: "a", label: "A", value: "5", text: null, unit: "" }, { key: "b", label: "B", value: NaN }] }],
    });
    expect(h.sources[0].items.map((i) => i.value)).toEqual([null, null]);
    expect(h.site).toBeNull();
  });
  it("без списка источников это ошибка ответа", () => {
    expect(() => normalizeSiteHealth({ generated_at: "x" })).toThrow();
    expect(() => normalizeSiteHealth(null)).toThrow();
  });
  it("битый элемент не роняет страницу, остальные источники остаются", () => {
    const h = normalizeSiteHealth({ generated_at: "x", site: null, sources: [null, 5, { key: "a", title: "A", origin: "O", status: "ok", items: [null, { key: "i", label: "I", value: 3 }] }] });
    expect(h.sources.length).toBe(1);
    expect(h.sources[0].items.map((i) => i.value)).toEqual([3]);
  });
  it("неизвестный статус: числа и дата рядом с «Нет данных» не показываются", () => {
    const h = normalizeSiteHealth({ generated_at: "x", site: null, sources: [{ key: "a", title: "A", origin: "O", status: "great", observed_at: "2026-12-01T00:00:00Z", items: [{ key: "i", label: "I", value: 3 }] }] });
    expect(h.sources[0]).toMatchObject({ status: "no_data", observed_at: null, items: [] });
  });
  it("копирует только известные поля: лишнее (токен) не доходит до экрана", () => {
    const h = normalizeSiteHealth({
      generated_at: "x",
      site: "https://a.ru",
      sources: [{ key: "k", title: "T", origin: "O", status: "ok", access_token: "SECRET", items: [] }],
    });
    expect(JSON.stringify(h)).not.toContain("SECRET");
  });
});
