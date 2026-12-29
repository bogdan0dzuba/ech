// Возврат с согласия Яндекса и Google на шаг мастера (Issue #577) и совет «другой аккаунт» (Issue #578).
import { StrictMode } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError } from "../api/types";
import type { Api, Connection, DiscoverResponse, Me, SiteProbe } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { githubChoosePending, rememberReturn } from "../connectReturn";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import Connect from "./Connect";
import Home from "./Home";

const siteBase = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: null as string | null, webmaster_host_id: null as string | null, gsc_site_url: null as string | null, ga4_property_id: null as string | null };
const yandex: Connection = { provider: "yandex", status: "connected", scopes: [], updated_at: null };
const googleConn: Connection = { provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: null };
const meWith = (site: Partial<typeof siteBase> = {}, extra: Partial<Me> = {}): Me => ({
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [yandex],
  site: { ...siteBase, ...site },
  ...extra,
});
const foreign = { id: "222", name: "Чужой сайт", site: "other.example", suggested: false, fits: false, in_other_project: null, selected: false };
const mine = { id: "111", name: "Сайт ВентПром", site: "ventprom.example", suggested: true, fits: true, in_other_project: null, selected: false };
const empty: DiscoverResponse = { metrika: { status: "none", items: [] }, webmaster: { status: "none", items: [] } };
const probeOk = (counters: SiteProbe["counters"]): SiteProbe => ({ url: "https://ventprom.example", status: "ok", engine: "wordpress", counters, checked_at: "2026-12-16T08:00:00Z", reason: null } as unknown as SiteProbe);

function Ready({ children }: { children: React.ReactNode }) {
  const loc = useLocation();
  const { state } = useSession();
  if (state.status !== "ready") return null;
  return (
    <>
      <span data-testid="where">{loc.pathname + loc.search}</span>
      {children}
    </>
  );
}
async function show(me: Me, path: string, over: Record<string, unknown> = {}) {
  const api = {
    getPublishConnection: vi.fn().mockResolvedValue({ state: "action_required", kind: "blog", reason: "place_unknown", fix: "place_unknown", handoff: null, handoff_at: null, blog_place: null, blog_url: null }),
    me: vi.fn().mockResolvedValue(me),
    siteReport: vi.fn().mockResolvedValue({ week_start: null, week_end: null, lines: [], waiting: "no_sources", bot: true, chats: [] }),
    getDzenAccess: vi.fn().mockResolvedValue({ url: null, telegram: null }),
    getPublishing: vi.fn().mockResolvedValue({ site: null, paused: null, limits: { site_per_day: 1, channel_per_day: 1 }, channels: [] }),
    getThreadsAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, profile: null, profile_url: null, checked_at: null, autopost: false, available: false, ready: false, consent_version: "", problem: null }),
    getVkAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, group: null, group_url: null, checked_at: null, autopost: false, available: true, consent_version: "", problem: null }),
    getTelegramAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, bot: "echo_ai_bot", add_url: null, channel: null, channel_title: null, checked_at: null, pending: null, consent_version: "", problem: null }),
    getBrief: vi.fn().mockResolvedValue({ data: {}, updated_at: null }),
    listArticles: vi.fn().mockResolvedValue([]),
    getSitePlan: vi.fn().mockResolvedValue({ site: null, running: false, started_at: null, finished_at: null, plan: null, outdated: false, retry_after: 0, waiting: false }),
    getAnalysis: vi.fn().mockResolvedValue({ stages: [], candidates: [] }),
    getProbe: vi.fn().mockResolvedValue(null),
    discover: vi.fn().mockResolvedValue(empty),
    discoverGoogle: vi.fn().mockResolvedValue({ search_console: { status: "none", items: [] }, analytics: { status: "none", items: [] } }),
    startConnect: vi.fn().mockResolvedValue("https://oauth.yandex.example/authorize"),
    startGoogleConnect: vi.fn().mockResolvedValue("https://accounts.google.example/auth"),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
    getBlog: vi.fn().mockResolvedValue({ state: "none", host: null }),
    webmasterStatus: vi.fn().mockResolvedValue(null),
    ...over,
  };
  render(
    <StrictMode>
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Ready>
            <Routes>
              <Route path="/" element={<Home />} />
              <Route path="/connect" element={<Connect />} />
            </Routes>
          </Ready>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>
    </StrictMode>,
  );
  return api;
}

const assign = vi.fn();
beforeEach(() => {
  window.sessionStorage.clear();
  assign.mockClear();
  Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
});
afterEach(() => window.sessionStorage.clear());

describe("возврат на шаг мастера (Issue #577)", () => {
  it("после согласия Яндекса с шага «Метрика» возврат на тот же шаг мастера, не на «Обзор», итог плашкой, параметры убраны", async () => {
    rememberReturn("yandex", "/connect?step=metrika&guided=1");
    await show(meWith(), "/?connected=1", { discover: vi.fn().mockResolvedValue({ ...empty, metrika: { status: "ok", items: [mine] } }) });
    await screen.findByRole("heading", { name: "Яндекс Метрика" });
    expect(await screen.findByText("Яндекс подключен.")).toBeTruthy();
    expect(screen.getByRole("list", { name: "Шаги подключения" })).toBeTruthy(); // помощник продолжается
    await screen.findByRole("button", { name: "Все верно" }); // выбор ресурса сразу открыт
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/connect?step=metrika&guided=1"));
  });

  it("Google: возврат на шаг «Google», плашка, поиск запущен", async () => {
    rememberReturn("google", "/connect?step=google&guided=1");
    const api = await show(meWith({}, { google_available: true, connections: [yandex, googleConn] }), "/?connected=google");
    await screen.findByRole("heading", { name: "Google: Search Console и GA4" });
    expect(await screen.findByText("Доступ к Google выдан. Осталось выбрать сайт Search Console ниже.")).toBeTruthy();
    await waitFor(() => expect(api.discoverGoogle).toHaveBeenCalled());
  });

  it("отказ в согласии возвращает на шаг с текстом ошибки, а не на «Обзор»", async () => {
    rememberReturn("google", "/connect?step=google&guided=1");
    await show(meWith({}, { google_available: true }), "/?connect_error=denied&provider=google");
    await screen.findByRole("heading", { name: "Google: Search Console и GA4" });
    expect(await screen.findByText(/Вы не дали доступ в Google/)).toBeTruthy();
  });

  it("после отказа можно написать нам с того же шага: уходят шаг и код отказа (Issue #560)", async () => {
    Object.assign(window.location, { pathname: "/connect", search: "?step=google&guided=1" }); // MemoryRouter адрес окна не меняет
    const sendHelp = vi.fn().mockResolvedValue({ number: 12 });
    await show(meWith({}, { google_available: true }), "/connect?step=google&guided=1&connect_error=denied&provider=google", { sendHelp });
    await userEvent.click(await screen.findByRole("button", { name: "Написать нам" }));
    await userEvent.type(screen.getByLabelText("Что не получается"), "не дает войти");
    await userEvent.click(screen.getByRole("button", { name: "Отправить" }));
    expect(await screen.findByText("Обращение № 12 получено.")).toBeTruthy();
    expect(sendHelp).toHaveBeenCalledExactlyOnceWith({ step: "google", code: "denied", note: "не дает войти" });
  });

  it("шаг не запомнен или запомнен для другого поставщика: остается «Обзор» со старой плашкой", async () => {
    rememberReturn("google", "/connect?step=google&guided=1"); // а вернулись из Яндекса
    await show(meWith(), "/?connected=1");
    await screen.findByText("Яндекс подключен. Что осталось сделать, видно на экране «Подключения».");
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/"));
  });

  it("счетчик и сайт уже выбраны: плашка не просит выбирать заново", async () => {
    await show(meWith({ metrika_counter_id: "111", webmaster_host_id: "https:ventprom.example:443" }), "/?connected=1");
    await screen.findByText(/выбирать их заново не нужно/);
    expect(screen.queryByText(/Что осталось сделать/)).toBeNull();
  });

  it("кнопка «Подключить Яндекс» в мастере запоминает шаг перед уходом на согласие", async () => {
    await show(meWith({}, { connections: [{ ...yandex, status: "revoked" }] }), "/connect?step=metrika&guided=1");
    await userEvent.click(await screen.findByRole("button", { name: "Подключить Яндекс" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://oauth.yandex.example/authorize"));
    expect(JSON.parse(window.sessionStorage.getItem("echo.connect.return.v1")!)).toMatchObject({ provider: "yandex", path: "/connect?step=metrika&guided=1" });
  });
});

describe("возврат на экран «Подключения» (Issue #695)", () => {
  it("«Подключить Яндекс» на экране «Подключения» запоминает этот экран", async () => {
    await show(meWith({}, { connections: [] }), "/connect");
    await userEvent.click(await screen.findByRole("button", { name: "Подключить Яндекс" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://oauth.yandex.example/authorize"));
    expect(JSON.parse(window.sessionStorage.getItem("echo.connect.return.v1")!)).toMatchObject({ provider: "yandex", path: "/connect" });
  });

  it("после согласия Яндекса возврат на «Подключения», не на «Обзор»; плашка не отправляет на тот же экран", async () => {
    rememberReturn("yandex", "/connect");
    await show(meWith(), "/?connected=1");
    expect(await screen.findByText("Яндекс подключен. Что осталось сделать, видно ниже.")).toBeTruthy();
    await screen.findByRole("heading", { name: "Подключения" });
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/connect"));
  });

  it("Google с «Подключений»: возврат туда же, выбрать сайт и ресурс предлагаем ниже", async () => {
    rememberReturn("google", "/connect");
    await show(meWith({}, { google_available: true, connections: [yandex, googleConn] }), "/?connected=google");
    expect(await screen.findByText("Google подключен. Теперь выберите сайт Search Console ниже.")).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/connect"));
  });
});

describe("вошли не в тот аккаунт (Issue #578)", () => {
  it("на аккаунте нет счетчиков: совет и кнопка «Подключить другой Яндекс-аккаунт», шаг запоминается", async () => {
    await show(meWith(), "/connect?step=metrika&guided=1");
    await screen.findByText(/Сейчас подключен один Яндекс-аккаунт/);
    expect(screen.getByText(/Новое подключение заменит текущее: сайт в Вебмастере придется выбрать заново/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Подключить другой Яндекс-аккаунт" }));
    await waitFor(() => expect(assign).toHaveBeenCalled());
    expect(JSON.parse(window.sessionStorage.getItem("echo.connect.return.v1")!).path).toBe("/connect?step=metrika&guided=1");
  });

  it("на сайте стоит счетчик, которого нет на аккаунте: говорим про чужой аккаунт, второй счетчик ставить не предлагаем", async () => {
    const probe = probeOk({ status: "found", ids: ["999"] } as SiteProbe["counters"]);
    await show(meWith(), "/connect?step=metrika&guided=1", { getProbe: vi.fn().mockResolvedValue(probe), discover: vi.fn().mockResolvedValue({ ...empty, metrika: { status: "ok", items: [foreign] } }) });
    await screen.findByText(/счетчика № 999, который стоит на вашем сайте, нет/);
    expect(screen.queryByText(/установите его на сайт/)).toBeNull();
    expect(screen.getByRole("button", { name: "Подключить другой Яндекс-аккаунт" })).toBeTruthy();
  });

  it("счетчика нет нигде: прежний совет «установите», кнопка другого аккаунта тоже есть", async () => {
    const probe = probeOk({ status: "none", ids: [] } as unknown as SiteProbe["counters"]);
    await show(meWith(), "/connect?step=metrika&guided=1", { getProbe: vi.fn().mockResolvedValue(probe), discover: vi.fn().mockResolvedValue({ ...empty, metrika: { status: "ok", items: [foreign] } }) });
    await screen.findByText(/В аккаунте нет счетчика для этого сайта: установите его на сайт/);
    expect(screen.getByRole("button", { name: "Подключить другой Яндекс-аккаунт" })).toBeTruthy();
  });

  it("проба прошла, а счетчик по коду не определился: не «сайт проверить не удалось»", async () => {
    const probe = probeOk({ status: "no_data", ids: [] } as unknown as SiteProbe["counters"]);
    await show(meWith(), "/connect?step=metrika&guided=1", { getProbe: vi.fn().mockResolvedValue(probe), discover: vi.fn().mockResolvedValue({ ...empty, metrika: { status: "ok", items: [foreign] } }) });
    await screen.findByText(/Счетчик по коду страницы определить не удалось\. Ниже счетчики/);
    expect(screen.queryByText(/Сайт проверить не удалось/)).toBeNull();
  });

  it("поиск запускали секунды назад (сразу после смены аккаунта): повторяется сам один раз, ошибки не видно", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const discover = vi.fn().mockRejectedValueOnce(new ApiRequestError("rate_limited", 429)).mockResolvedValue({ ...empty, metrika: { status: "ok", items: [mine] } });
      await show(meWith(), "/connect?step=metrika&guided=1", { discover });
      await waitFor(() => expect(discover).toHaveBeenCalledTimes(1));
      expect(screen.queryByText(/Поиск уже запускали/)).toBeNull();
      await vi.advanceTimersByTimeAsync(16500);
      await screen.findByRole("button", { name: "Все верно" });
      expect(discover).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("повторный отказ по частоте показывается как раньше, без бесконечных повторов", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const discover = vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429));
      await show(meWith(), "/connect?step=metrika&guided=1", { discover });
      await waitFor(() => expect(discover).toHaveBeenCalledTimes(1));
      await vi.advanceTimersByTimeAsync(16500);
      await screen.findByText(/Поиск уже запускали/);
      await vi.advanceTimersByTimeAsync(60000);
      expect(discover).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("подходящий счетчик найден: совета про другой аккаунт нет", async () => {
    await show(meWith(), "/connect?step=metrika&guided=1", { discover: vi.fn().mockResolvedValue({ ...empty, metrika: { status: "ok", items: [mine] } }) });
    await screen.findByRole("button", { name: "Все верно" });
    expect(screen.queryByRole("button", { name: "Подключить другой Яндекс-аккаунт" })).toBeNull();
  });

  it("сбой поиска: совета про другой аккаунт нет (это не «нет счетчика»)", async () => {
    await show(meWith(), "/connect?step=metrika&guided=1", { discover: vi.fn().mockResolvedValue({ ...empty, metrika: { status: "error", error: "unavailable", items: [] } }) });
    await screen.findByText(/Яндекс не ответил/);
    expect(screen.queryByRole("button", { name: "Подключить другой Яндекс-аккаунт" })).toBeNull();
  });

  it("Вебмастер: сайта нет на аккаунте: совет и кнопка", async () => {
    await show(meWith(), "/connect?step=webmaster&guided=1");
    await screen.findByText(/Сейчас подключен один Яндекс-аккаунт/);
    await userEvent.click(screen.getByRole("button", { name: "Подключить другой Яндекс-аккаунт" }));
    await waitFor(() => expect(assign).toHaveBeenCalled());
    expect(JSON.parse(window.sessionStorage.getItem("echo.connect.return.v1")!).path).toBe("/connect?step=webmaster&guided=1");
  });

  it("Google: ни сайта, ни ресурса, подходящих к вашему: совет и кнопка, возврат на шаг Google", async () => {
    await show(meWith({}, { google_available: true, connections: [yandex, googleConn] }), "/connect?step=google&guided=1");
    await screen.findByText(/Сейчас подключен один аккаунт Google/);
    await userEvent.click(screen.getByRole("button", { name: "Подключить другой аккаунт Google" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://accounts.google.example/auth"));
    expect(JSON.parse(window.sessionStorage.getItem("echo.connect.return.v1")!)).toMatchObject({ provider: "google", path: "/connect?step=google&guided=1" });
  });

  it("не владелец: кнопок подключения нет", async () => {
    await show(meWith({}, { membership_role: "member" }), "/connect?step=metrika&guided=1");
    await screen.findByText(/настраивает владелец вашего клиента/);
    expect(screen.queryByRole("button", { name: /Подключить/ })).toBeNull();
  });
});

describe("возврат с GitHub (подключение через приложение)", () => {
  const appRepo = { status: "no_format", reason: null, repo: "acme/site", token_mask: null, expires_at: null, checked_at: null, format: null, consent_version: "2026-12-17.1", consent_current: true, auto_merge: false, auto_merge_outdated: false, auto_merge_version: "2026-12-17.1", method: "app", app_available: true, app_consent_version: "2026-12-17.1", app_page: "https://github.com/apps/echo-ai-clients" };
  const noneRepo = { ...appRepo, status: "none", repo: null, method: null, consent_version: "2026-12-16.5" };
  const site = { engine: "static" } as unknown as Partial<typeof siteBase>;

  it("?connected=github: возврат на шаг «Доступ», плашка об итоге, параметры убраны", async () => {
    rememberReturn("github", "/connect?step=access&guided=1");
    await show(meWith(site), "/?connected=github", { getRepoAccess: vi.fn().mockResolvedValue(appRepo) });
    expect(await screen.findByText("Репозиторий подключен через приложение GitHub.")).toBeTruthy();
    expect(await screen.findByText("Подключено через приложение GitHub")).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/connect?step=access&guided=1"));
    expect(githubChoosePending()).toBe(false);
  });

  it("?connected=github&choose=1: открывается выбор репозитория, а после выбора репозиторий подключен", async () => {
    rememberReturn("github", "/connect?step=access&guided=1");
    const choose = vi.fn().mockResolvedValue(appRepo);
    await show(meWith(site), "/?connected=github&choose=1", {
      getRepoAccess: vi.fn().mockResolvedValue(noneRepo),
      getGithubAppChoices: vi.fn().mockResolvedValue({ items: [{ installation_id: 1, repository_id: 2, repo: "acme/site", account: "acme" }, { installation_id: 1, repository_id: 3, repo: "acme/docs", account: "acme" }], more: false, wholeAccount: false }),
      chooseGithubAppRepo: choose,
    });
    expect(await screen.findByText("Приложение установлено. Выберите репозиторий сайта ниже.")).toBeTruthy();
    await userEvent.click(await screen.findByRole("radio", { name: /acme\/site/ }));
    await userEvent.click(screen.getByRole("button", { name: "Подключить выбранный" }));
    await waitFor(() => expect(choose).toHaveBeenCalledWith(1, 2));
    expect(await screen.findByText("Подключено через приложение GitHub")).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/connect?step=access&guided=1"));
  });

  it("шаг не запомнился, репозиториев несколько: ведем на шаг «Доступ» сами", async () => {
    await show(meWith(site), "/?connected=github&choose=1", { getRepoAccess: vi.fn().mockResolvedValue(noneRepo), getGithubAppChoices: vi.fn().mockResolvedValue({ items: [{ installation_id: 1, repository_id: 2, repo: "acme/site", account: "acme" }], more: false, wholeAccount: false }) });
    expect(await screen.findByRole("radio", { name: /acme\/site/ })).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/connect?step=access"));
  });

  it("отказ и «нужно одобрение организации»: на шаге текст ошибки по коду", async () => {
    rememberReturn("github", "/connect?step=access&guided=1");
    await show(meWith(site), "/?connect_error=install_requested&provider=github", { getRepoAccess: vi.fn().mockResolvedValue(noneRepo) });
    expect(await screen.findByText(/GitHub отправил ее владельцу запрос на установку приложения/)).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/connect?step=access&guided=1"));
  });

  it("без запомненного шага: плашка с ошибкой на «Обзоре»", async () => {
    await show(meWith(site), "/?connect_error=no_repo&provider=github", { getRepoAccess: vi.fn().mockResolvedValue(noneRepo) });
    expect(await screen.findByText(/Приложению не передан ни один репозиторий/)).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/"));
  });
});
