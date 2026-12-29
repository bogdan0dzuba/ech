// Устаревшие данные на открытом экране (Issue #1206, раунд 13): данные сменились в другом окне или ответ опоздал.
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { setActiveProject } from "../api/project";
import { ApiRequestError } from "../api/types";
import type { Api, Connection, DiscoverResponse, GoogleDiscoverResponse, Me, Project, Site } from "../api/types";
import { SessionProvider, useMe, useSession } from "../auth/session";
import { clearDiscoverCache } from "../discoverCache";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import { CONNECTION_CHANGED } from "../expectedSite";
import { VK_CONSENT_VERSION } from "../vkChannel";
import { TELEGRAM_CHANGED, TELEGRAM_CONSENT_VERSION } from "../tgChannel";
import { AUTO_CHECK_MS } from "./BlogCard";
import Connect from "./Connect";
import { Connections } from "./Connections";
import { GoogleCard, GoogleStep } from "./GoogleAccess";
import { RepoAccess } from "./RepoAccess";
import Settings from "./Settings";
import { VkAccess } from "./VkAccess";
import { WordPressAccess } from "./WordPressAccess";
import Layout from "./Layout";
import { MySites } from "./MySites";
import { ProjectSwitcher } from "./ProjectSwitcher";
import { SiteReport } from "./SiteReport";
import { POLL_MS, TelegramAccess } from "./TelegramAccess";

/** Ответ, который приходит, когда тест его отпустит. */
function gate<T>() {
  let open!: (v: T) => void;
  const wait = new Promise<T>((r) => (open = r));
  return { wait, open };
}

const site: Site = { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null, gsc_site_url: null, ga4_property_id: null, blog_place: null };
const yandex: Connection = { provider: "yandex", status: "connected", scopes: ["webmaster:verify"], updated_at: "2026-12-16T07:00:00Z" };
const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client", membership_role: "owner", admin_sections: [], connections: [yandex], site,
};
const pc = (over = {}) => ({ state: "action_required", kind: "blog", reason: "dns_pending", fix: "dns_pending", handoff: null, handoff_at: null, blog_place: "subdomain", blog_url: null, ...over });

let session: ReturnType<typeof useSession>;
let server: Me;
function Ready({ children }: { children: React.ReactNode }) {
  session = useSession();
  return session.state.status === "ready" ? <>{children}</> : null;
}
function Where() {
  const { pathname, search } = useLocation();
  const go = useNavigate();
  return <><span data-testid="where">{pathname + search}</span><button onClick={() => go("/articles/a1")}>к статье</button><button onClick={() => go("/connect?step=site")}>к шагу</button><button onClick={() => go("/connect", { replace: true })}>чистка адреса</button></>;
}
async function show(ui: React.ReactNode, me: Me, path = "/connect", over: Record<string, unknown> = {}) {
  server = me;
  const none = { status: "none", reason: null, checked_at: null, autopost: false, consent_version: "", problem: null };
  const api = {
    me: vi.fn(async () => server),
    siteReport: vi.fn().mockResolvedValue({ week_start: null, week_end: null, lines: [], waiting: "no_sources", bot: true, chats: [] }),
    getDzenAccess: vi.fn().mockResolvedValue({ url: null, telegram: null }),
    getPublishing: vi.fn().mockResolvedValue({ site: null, paused: null, limits: { site_per_day: 1, channel_per_day: 1 }, channels: [] }),
    getThreadsAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, profile: null, profile_url: null, checked_at: null, autopost: false, available: false, ready: false, consent_version: "", problem: null }),
    getVkAccess: vi.fn().mockResolvedValue({ ...none, group: null, group_url: null, available: true }),
    getTelegramAccess: vi.fn().mockResolvedValue({ ...none, bot: "echo_ai_bot", add_url: null, channel: null, channel_title: null, pending: null }),
    getAccessLink: vi.fn(async () => ({ active: false, domain: "", yandex: "missing", google: "missing", expires_at: null })),
    getProbe: vi.fn().mockResolvedValue(null),
    getPublishConnection: vi.fn().mockResolvedValue(pc()),
    getSiteEdit: vi.fn().mockResolvedValue({ old: { open: false } }),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
    getRepoAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, consent_version: "v" }),
    getBlog: vi.fn().mockResolvedValue({ configured: false, state: "not_configured", host: null }),
    webmasterStatus: vi.fn().mockResolvedValue(null),
    saveSite: vi.fn().mockResolvedValue(site),
    ...over,
  };
  await act(async () => {
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter initialEntries={[path]}><Where /><Ready>{ui}</Ready></MemoryRouter></SessionProvider></ApiProvider>);
  });
  return api;
}
/** Данные изменили в другом окне, кабинет перечитал /api/me в фоне. */
const update = (me: Me) => act(async () => { server = me; await session.refreshQuiet(); });
const where = () => screen.getByTestId("where").textContent;

beforeEach(() => {
  localStorage.clear();
  clearDiscoverCache();
  setActiveProject(null);
});
afterEach(() => vi.useRealTimers());

describe("«Подключения» после смены сайта (п. 11)", () => {
  const row = (id: string) => (document.querySelector(`[data-service="${id}"]`) as HTMLElement).dataset.state;
  const wp = { status: "connected", site_url: "https://ventprom.example", username: "echo", reason: null, checked_at: null, updated_at: null };
  const repo = { status: "active", reason: null, repo: "o/r", token_mask: null, expires_at: null, checked_at: null, format: null, format_source: null, proposal: null, consent_version: "v" };
  const blog = { configured: true, enabled: true, state: "ready", host: "blog.ventprom.example", issues: [], records: null, dns: { status: "ok", problems: [], checked_at: null }, ownership: { verified: true, verified_at: null, method: null } };
  it.each([
    ["WordPress", "access", "getWordPressAccess", { engine: "wordpress" as const }, wp],
    ["репозиторий", "access", "getRepoAccess", { engine: "static" as const, repo_kept: true }, repo],
    ["блог", "blog", "getBlog", { engine: "tilda" as const, blog_place: "subdomain" as const }, blog],
  ])("%s: прежний статус скрыт сразу, запрошен новый, поздний ответ прежнего сайта не показан", async (_n, id, method, part, active) => {
    const late = gate<unknown>();
    const second = gate<unknown>();
    const read = vi.fn().mockResolvedValueOnce(active).mockImplementationOnce(() => late.wait).mockImplementationOnce(() => second.wait);
    await show(<Connect />, { ...base, site: { ...site, ...part } }, "/connect", { [method]: read });
    const first = row(id);
    expect(["connected", "configured", "action_required"]).toContain(first);
    await update({ ...base, site: { ...site, ...part, url: "https://www.second.example" } });
    expect(row(id)).toBe("loading");
    expect(read).toHaveBeenCalledTimes(2);
    await update({ ...base, site: { ...site, ...part, url: "https://third.example" } });
    expect(read).toHaveBeenCalledTimes(3);
    await act(async () => late.open(active));
    expect(row(id)).toBe("loading");
    await act(async () => second.open(active));
    expect(row(id)).toBe(first);
  });

  it("поздний ответ прежнего сайта после нового ничего не меняет", async () => {
    const late = gate<unknown>();
    const read = vi.fn().mockResolvedValueOnce(wp).mockImplementationOnce(() => late.wait).mockResolvedValue({ ...wp, status: "not_connected" });
    await show(<Connect />, base, "/connect", { getWordPressAccess: read });
    await update({ ...base, site: { ...site, url: "https://second.example" } });
    await update({ ...base, site: { ...site, url: "https://third.example" } });
    expect(row("access")).toBe("not_connected");
    await act(async () => late.open(wp));
    expect(row("access")).toBe("not_connected");
  });

  it("то же место, меняется другое в профиле: лишнего запроса и мигания нет", async () => {
    const read = vi.fn().mockResolvedValue(wp);
    await show(<Connect />, base, "/connect", { getWordPressAccess: read });
    await update({ ...base, site: { ...site, metrika_counter_id: "1" } });
    expect(read).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["движок", { engine: "static" as const, repo_kept: true }],
    ["место", { blog_place: "subdomain" as const }],
  ])("шаг «Блог»: %s сменили в другом окне, прежний статус скрыт", async (_n, part) => {
    const read = vi.fn().mockResolvedValueOnce(pc({ state: "connected", kind: "wordpress", reason: null, fix: null })).mockImplementation(() => new Promise(() => {}));
    await show(<Connect />, base, "/connect?step=access", { getPublishConnection: read, getBlog: vi.fn(() => new Promise(() => {})) });
    expect(screen.getByText(/^(Подключено|Автопубликация доступна)$/)).toBeTruthy();
    await update({ ...base, site: { ...site, ...part } as Site });
    expect(screen.queryByText(/^(Подключено|Автопубликация доступна)$/)).toBeNull();
  });

  it("шаг «Блог»: новый статус получить не удалось, прежнее «Подключено» не возвращается", async () => {
    const read = vi.fn().mockResolvedValueOnce(pc({ state: "connected", kind: "wordpress", reason: null, fix: null })).mockRejectedValue(new Error("нет сети"));
    await show(<Connect />, base, "/connect?step=access", { getPublishConnection: read });
    await update({ ...base, site: { ...site, engine: "static" } });
    expect(screen.queryByText(/^(Подключено|Автопубликация доступна)$/)).toBeNull();
  });

  it("шаг «Блог»: статус прежнего сайта не остается, пока новый не получен", async () => {
    const read = vi.fn().mockResolvedValueOnce(pc({ state: "connected", kind: "wordpress", reason: null, fix: null })).mockImplementation(() => new Promise(() => {}));
    await show(<Connect />, base, "/connect?step=access", { getPublishConnection: read });
    expect(screen.getByText(/^(Подключено|Автопубликация доступна)$/)).toBeTruthy();
    await update({ ...base, site: { ...site, url: "https://second.example" } });
    expect(screen.queryByText(/^(Подключено|Автопубликация доступна)$/)).toBeNull();
  });
});

describe("мастер: выбор пересматривается после нового поиска (п. 12)", () => {
  const counter = (id: string) => ({ id, name: `Счетчик ${id}`, site: "ventprom.example", suggested: true, fits: true, in_other_project: null, selected: false });
  const host = (id: string, verified = true) => ({ id, url: `https://${id}`, verified, suggested: true, fits: true, selected: false });
  const found = (counters: string[], hosts = [host("ventprom.example"), host("www.ventprom.example")]) =>
    ({ metrika: { status: "ok", items: counters.map(counter) }, webmaster: { status: "ok", items: hosts } }) as DiscoverResponse;
  const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;
  const noProbe = { probeSite: vi.fn().mockRejectedValue(new Error("нет")) };

  it("счетчик пропал из выдачи: отправляется то, что отмечено, а не прежний выбор", async () => {
    const discover = vi.fn().mockResolvedValueOnce(found(["111", "112"])).mockResolvedValue(found(["112", "113"]));
    const api = await show(<Connect />, base, "/connect?step=metrika", { discover, ...noProbe });
    await userEvent.click(screen.getByRole("radio", { name: /111/ }));
    expect(button("Сохранить").disabled).toBe(false);
    await userEvent.click(button("Проверить еще раз"));
    await screen.findByRole("radio", { name: /113/ });
    expect(button("Сохранить").disabled).toBe(true);
    await userEvent.click(screen.getByRole("radio", { name: /112/ }));
    await userEvent.click(button("Сохранить"));
    expect(api.saveSite).toHaveBeenCalledTimes(1);
    expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ metrika_counter_id: "112" }));
  });

  it("пока идет новый поиск, прежний выбор не отправить", async () => {
    const discover = vi.fn().mockResolvedValueOnce(found(["111", "112"])).mockImplementation(() => new Promise(() => {}));
    await show(<Connect />, base, "/connect?step=metrika", { discover, ...noProbe });
    await userEvent.click(screen.getByRole("radio", { name: /111/ }));
    await userEvent.click(button("Проверить еще раз"));
    await waitFor(() => expect(discover).toHaveBeenCalledTimes(2));
    expect(button("Сохранить").disabled).toBe(true);
  });

  it("выбор пропал, а сохраненный счетчик на месте: отмечен он, и кнопка не заперта", async () => {
    const discover = vi.fn().mockResolvedValueOnce(found(["111", "112"])).mockResolvedValue(found(["111", "113"]));
    await show(<Connect />, { ...base, site: { ...site, metrika_counter_id: "111" } }, "/connect?step=metrika", { discover, ...noProbe });
    await userEvent.click(screen.getByRole("radio", { name: /112/ }));
    await userEvent.click(button("Проверить еще раз"));
    await screen.findByRole("radio", { name: /113/ });
    expect((screen.getByRole("radio", { name: /111/ }) as HTMLInputElement).checked).toBe(true);
    expect(button("Сохранить").disabled).toBe(false);
  });

  it.each([
    ["metrika", "Проверить еще раз", { metrika_counter_id: "111" }, /112/],
    ["webmaster", null, { webmaster_host_id: "ventprom.example" }, /www\.ventprom/],
  ])("шаг %s: выбор не подтвержден (поиск идет, не удался или сервис не ответил), сохраненное вместо него не уходит", async (step, again, saved, name) => {
    const slow = gate<DiscoverResponse>();
    const all = found(["111", "112"]);
    const error = { status: "error", error: "unavailable", items: [] };
    const discover = vi.fn().mockResolvedValueOnce(all).mockImplementationOnce(() => slow.wait).mockRejectedValue(new Error("нет сети"));
    const mine = (over = {}) => ({ ...base, site: { ...site, ...saved }, ...over });
    await show(<Connect />, mine(), `/connect?step=${step}`, { discover, ...noProbe });
    await userEvent.click(screen.getByRole("radio", { name }));
    expect(button("Сохранить").disabled).toBe(false);
    const access = (updated_at: string) => update(mine({ connections: [{ ...yandex, updated_at }] }));
    if (again) await userEvent.click(button(again));
    else await access("2026-12-16T08:00:00Z");
    await waitFor(() => expect(discover).toHaveBeenCalledTimes(2));
    expect(button("Сохранить").disabled).toBe(true);
    await act(async () => slow.open({ metrika: error, webmaster: error } as unknown as DiscoverResponse));
    expect(button("Сохранить").disabled).toBe(true);
    await access("2026-12-16T09:00:00Z");
    await screen.findByText(/Не удалось найти/);
    expect(button("Сохранить").disabled).toBe(true);
  });

  it("сайт Вебмастера больше не подтвержден: «Дальше» его не отправляет", async () => {
    const discover = vi.fn().mockResolvedValueOnce(found(["111", "112"])).mockResolvedValue(found(["111", "112"], [host("ventprom.example", false), host("www.ventprom.example", false)]));
    const api = await show(<Connect />, base, "/connect?step=webmaster&guided=1", { discover, ...noProbe });
    await userEvent.click(screen.getAllByRole("radio")[0]);
    expect(button("Дальше").disabled).toBe(false);
    await userEvent.click(button("Назад"));
    await userEvent.click(await screen.findByRole("button", { name: "Проверить еще раз" }));
    await waitFor(() => expect(discover).toHaveBeenCalledTimes(2));
    await userEvent.click(within(screen.getByRole("list", { name: "Шаги подключения" })).getByRole("button", { name: /Вебмастер/ }));
    expect(button("Дальше").disabled).toBe(true);
    expect(api.saveSite).not.toHaveBeenCalled();
  });

  it("сохраненный раньше счетчик, сменившийся в другом окне: отмечен новый, прежний не отправляется", async () => {
    const saved = (id: string) => ({ ...base, site: { ...site, metrika_counter_id: id } });
    const api = await show(<Connect />, saved("111"), "/connect?step=metrika", { discover: vi.fn().mockResolvedValue(found(["111", "112"])) });
    await update(saved("112"));
    expect((screen.getByRole("radio", { name: /112/ }) as HTMLInputElement).checked).toBe(true);
    await userEvent.click(button("Сохранить"));
    expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ metrika_counter_id: "112" }));
  });
});

describe("шаг Google после смены доступа (п. 13)", () => {
  const google = (over: Partial<Connection> = {}): Connection => ({ provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: "2026-12-16T07:00:00Z", ...over });
  const withGoogle = (over: Partial<Connection> = {}): Me => ({ ...base, google_available: true, connections: [yandex, google(over)] });
  const found = (...ids: string[]) => ({
    search_console: { status: "none", items: [] },
    analytics: { status: "ok", items: ids.map((id) => ({ property_id: id, name: `Ресурс ${id}`, account: "", streams: [], suggested: true, fits: true, in_other_project: null, selected: false })) },
  }) as unknown as GoogleDiscoverResponse;

  it("новое подключение: список прочитан заново, поздний ответ прежнего доступа не показан", async () => {
    const late = gate<GoogleDiscoverResponse>();
    const discoverGoogle = vi.fn().mockResolvedValueOnce(found("111", "222")).mockImplementationOnce(() => late.wait).mockResolvedValue(found("333"));
    await show(<Connect />, withGoogle(), "/connect?step=google", { discoverGoogle });
    await screen.findByRole("radio", { name: /Ресурс 222/ });
    await update(withGoogle({ updated_at: "2026-12-16T08:00:00Z" }));
    expect(screen.queryByRole("radio", { name: /Ресурс 222/ })).toBeNull();
    await update(withGoogle({ updated_at: "2026-12-16T09:00:00Z" }));
    await screen.findByRole("radio", { name: /Ресурс 333/ });
    await act(async () => late.open(found("222")));
    expect(screen.queryByRole("radio", { name: /Ресурс 222/ })).toBeNull();
    expect(discoverGoogle).toHaveBeenCalledTimes(3);
  });

  it("права сузили при том же времени подключения: выдача перечитана", async () => {
    const discoverGoogle = vi.fn().mockResolvedValue(found("111", "222"));
    await show(<Connect />, withGoogle(), "/connect?step=google", { discoverGoogle });
    await update(withGoogle({ scopes: [GSC_SCOPE] }));
    expect(discoverGoogle).toHaveBeenCalledTimes(2);
  });

  it("профиль перечитан, доступ тот же: лишнего поиска нет", async () => {
    const discoverGoogle = vi.fn().mockResolvedValue(found("111", "222"));
    await show(<Connect />, withGoogle(), "/connect?step=google", { discoverGoogle });
    await update(withGoogle());
    expect(discoverGoogle).toHaveBeenCalledTimes(1);
  });
});

describe("код Telegram и запоздалое чтение (п. 14)", () => {
  const empty = { status: "none", reason: null, bot: "echo_ai_bot", add_url: null, channel: null, channel_title: null, checked_at: null, pending: null, autopost: false, consent_version: TELEGRAM_CONSENT_VERSION, problem: null };
  const waiting = { ...empty, pending: { state: "waiting", expires_at: "2030-01-01T00:00:00Z" } };
  const connected = { ...empty, status: "active", channel: "kuhni", channel_title: "Кухни" };
  const changed = () => act(async () => void window.dispatchEvent(new Event(TELEGRAM_CHANGED)));
  const start = () => userEvent.click(screen.getByRole("button", { name: /Подключить/ }));

  it("адрес сайта сменили: переключатель анонсов перечитан", async () => {
    const site = { url: "https://old.example", engine: "tilda", metrika_counter_id: null, webmaster_host_id: null } as Me["site"];
    const on = { ...connected, autopost: true, site: "https://old.example" };
    const getTelegramAccess = vi.fn().mockResolvedValueOnce(on).mockResolvedValue({ ...on, autopost: false, site: "https://new.example" });
    await show(<TelegramAccess />, { ...base, site }, "/connect", { getTelegramAccess });
    await screen.findByRole("checkbox", { name: /old\.example/ });
    await update({ ...base, site: { ...site!, url: "https://new.example" } });
    const box = await screen.findByRole<HTMLInputElement>("checkbox", { name: /new\.example/ });
    expect(box.checked).toBe(false);
  });

  const issueTelegramCode = vi.fn(async () => ({ ...waiting, code: "kanal-1" }));

  it("чтение, начатое до выдачи кода, его не убирает", async () => {
    const late = gate<unknown>();
    const getTelegramAccess = vi.fn().mockResolvedValueOnce(empty).mockImplementationOnce(() => late.wait).mockResolvedValue(waiting);
    await show(<TelegramAccess />, base, "/connect", { getTelegramAccess, issueTelegramCode });
    setActiveProject("c");
    await changed();
    await start();
    await screen.findByText("kanal-1");
    await act(async () => late.open(empty));
    expect(screen.getByText("kanal-1")).toBeTruthy();
    expect(getTelegramAccess).toHaveBeenCalledTimes(2);
  });

  it("чтение, начатое во время выдачи кода: устаревший ответ отброшен, состояние прочитано заново", async () => {
    const late = gate<unknown>();
    const issue = gate<unknown>();
    const getTelegramAccess = vi.fn().mockResolvedValueOnce(empty).mockImplementationOnce(() => late.wait).mockResolvedValue(connected);
    await show(<TelegramAccess />, base, "/connect", { getTelegramAccess, issueTelegramCode: vi.fn(() => issue.wait) });
    await start();
    await changed();
    await act(async () => issue.open({ ...waiting, code: "kanal-1" }));
    await screen.findByText("kanal-1");
    await act(async () => late.open(empty));
    await screen.findByText(/Кухни/);
    expect(getTelegramAccess).toHaveBeenCalledTimes(3);
  });

  it("из двух чтений действует начатое позже; опрос после выдачи кода находит канал", async () => {
    const late = gate<unknown>();
    const getTelegramAccess = vi.fn().mockResolvedValueOnce(empty).mockImplementationOnce(() => late.wait).mockResolvedValue(connected);
    await show(<TelegramAccess />, base, "/connect", { getTelegramAccess });
    await changed();
    await changed();
    await screen.findByText(/Кухни/);
    await act(async () => late.open(empty));
    expect(screen.getByText(/Кухни/)).toBeTruthy();
  });

  it("«Отмена» во время опроса: найденный опросом канал показан, а не отброшен", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const [early, poll] = [gate<unknown>(), gate<unknown>()];
    const getTelegramAccess = vi.fn().mockResolvedValueOnce(waiting).mockImplementationOnce(() => early.wait).mockImplementationOnce(() => poll.wait);
    await show(<TelegramAccess />, base, "/connect", { getTelegramAccess });
    await changed();
    await act(async () => void (await vi.advanceTimersByTimeAsync(POLL_MS + 100)));
    expect(getTelegramAccess).toHaveBeenCalledTimes(3);
    await act(async () => screen.getByRole("button", { name: "Отмена" }).click());
    await act(async () => poll.open(connected));
    await act(async () => early.open(waiting));
    expect(screen.getByText(/Кухни/)).toBeTruthy();
  });

  it("первая загрузка упала после более нового ответа: он остается, ошибки нет; упала единственная: видна ошибка", async () => {
    let fail!: () => void;
    const first = new Promise((_, no) => (fail = () => no(new Error("нет сети"))));
    const getTelegramAccess = vi.fn().mockImplementationOnce(() => first).mockResolvedValueOnce(connected).mockRejectedValue(new Error("нет сети"));
    await show(<TelegramAccess />, base, "/connect", { getTelegramAccess });
    await changed();
    await act(async () => fail());
    expect(screen.getByText(/Кухни/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Повторить" })).toBeNull();
    cleanup();
    await show(<TelegramAccess />, base, "/connect", { getTelegramAccess });
    expect(screen.getByRole("button", { name: "Повторить" })).toBeTruthy();
  });

  it("канал отключили: чтение, начатое раньше, его не возвращает", async () => {
    const late = gate<unknown>();
    const reload = gate<unknown>();
    const getTelegramAccess = vi.fn().mockResolvedValueOnce(connected).mockImplementationOnce(() => late.wait).mockImplementationOnce(() => reload.wait);
    await show(<TelegramAccess />, base, "/connect", { getTelegramAccess, disconnectTelegram: vi.fn(async () => ({ disconnected: true })) });
    await changed();
    await userEvent.click(screen.getByRole("button", { name: /Отключить/ }));
    await userEvent.click(screen.getByRole("button", { name: /Да, отключить|^Отключить/ }));
    await act(async () => reload.open(empty));
    await act(async () => late.open(connected));
    expect(screen.queryByText(/Кухни/)).toBeNull();
  });

  it("опрос после выдачи кода по-прежнему замечает подключенный канал", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getTelegramAccess = vi.fn().mockResolvedValueOnce(empty).mockResolvedValue(connected);
    await show(<TelegramAccess />, base, "/connect", { getTelegramAccess, issueTelegramCode });
    await start();
    await act(async () => void (await vi.advanceTimersByTimeAsync(POLL_MS + 100)));
    expect(screen.getByText(/Кухни/)).toBeTruthy();
  });
});

describe("автопроверка записи домена (п. 15)", () => {
  const blog = (over = {}) => ({
    configured: true, enabled: true, state: "unverified", host: "blog.ventprom.example", suggested_host: null, site_url: "https://ventprom.example", description: "", metrika_id: null, indexable: true, issues: [],
    records: { a: { type: "A", name: "blog.ventprom.example", value: "1.1.1.1" }, txt: { type: "TXT", name: "_echo-blog.blog.ventprom.example", value: "x" } }, primary_records: "a_txt",
    ownership: { verified: false, verified_at: null, method: null }, dns: { status: "not_found", checked_at: "2026-12-16T07:00:00Z", problems: [] }, ...over,
  });
  it("домен подтвердился сам: общий статус над карточкой обновлен без перезагрузки, без успеха лишних запросов нет", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const ready = blog({ state: "ready", ownership: { verified: true, verified_at: "2026-12-16T08:00:00Z", method: "a_txt" }, dns: { status: "ok", checked_at: "2026-12-16T08:00:00Z", problems: [] } });
    const checkBlog = vi.fn().mockResolvedValueOnce(blog()).mockResolvedValue(ready);
    const getPublishConnection = vi.fn().mockResolvedValueOnce(pc()).mockResolvedValue(pc({ state: "connected", reason: null, fix: null }));
    const me = { ...base, site: { ...site, engine: "tilda" as const, blog_place: "subdomain" as const } };
    await show(<Connect />, me, "/connect?step=access", { getBlog: vi.fn().mockResolvedValue(blog()), checkBlog, getPublishConnection });
    const open = screen.queryByRole("button", { name: /Подключить блог на поддомене/ });
    if (open) await act(async () => open.click());
    expect(screen.getByText("Требуется ваше действие")).toBeTruthy();
    await act(async () => void (await vi.advanceTimersByTimeAsync(AUTO_CHECK_MS + 100)));
    expect(checkBlog).toHaveBeenCalledTimes(1);
    expect(getPublishConnection).toHaveBeenCalledTimes(1);
    await act(async () => void (await vi.advanceTimersByTimeAsync(AUTO_CHECK_MS + 100)));
    expect(getPublishConnection).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("Требуется ваше действие")).toBeNull();
  });
});

describe("фоновое обновление профиля (п. 19)", () => {
  const named = (name: string): Me => ({ ...base, client: { ...base.client, name } });
  it("третье изменение, пришедшее во время повтора, не теряется, запросы объединены", async () => {
    const [a, b] = [gate<Me>(), gate<Me>()];
    const read = vi.fn().mockResolvedValueOnce(named("A")).mockImplementationOnce(() => a.wait).mockImplementationOnce(() => b.wait).mockResolvedValue(named("C"));
    const Name = () => <b data-testid="name">{useMe().client.name}</b>;
    await show(<Name />, base, "/", { me: read });
    let done: Promise<boolean>[] = [];
    await act(async () => { done = [session.refreshQuiet(), session.refreshQuiet()]; });
    await act(async () => a.open(named("A")));
    expect(read).toHaveBeenCalledTimes(3);
    await act(async () => { done.push(session.refreshQuiet(), session.refreshQuiet()); });
    await act(async () => b.open(named("B")));
    await act(async () => expect(await Promise.all(done)).toEqual([true, true, true, true]));
    expect(screen.getByTestId("name").textContent).toBe("C");
    expect(read).toHaveBeenCalledTimes(4);
    await act(async () => void (await session.refreshQuiet())); // следующее обновление начинает новое чтение
    expect(read).toHaveBeenCalledTimes(5);
  });
});

describe("переход во время переключения сайта (п. 20)", () => {
  const p = (id: string): Project => ({ id, name: id, slug: id, role: "owner", site_url: `https://${id}.example`, current: false });
  const of = (id: string): Me => ({ ...base, client: { id, name: id, slug: id }, projects: [p("one"), p("two")], site: { ...site, url: `https://${id}.example` } });
  async function switching(ui: React.ReactNode, path: string, press: () => Promise<void>, over: Partial<Me> = {}) {
    const slow = gate<Me>();
    const me = vi.fn((project?: string) => (project === "two" ? slow.wait : Promise.resolve({ ...of("one"), ...over })));
    await show(ui, of("one"), path, { me, selectProject: vi.fn(async () => undefined), listProjects: vi.fn(async () => ({ projects: [p("one"), p("two")], current: "one", limit: 10 })), sitesOverview: vi.fn(async () => []) });
    await press();
    await waitFor(() => expect(me).toHaveBeenCalledWith("two"));
    return () => act(async () => slow.open({ ...of("two"), ...over }));
  }
  const pick = async () => {
    await userEvent.click(screen.getByRole("button", { name: /Сменить сайт/ }));
    await userEvent.click(screen.getByRole("menuitemradio", { name: /two/ }));
  };
  const selected = () => session.state.status === "ready" && session.state.me.client.id;

  it.each([
    ["«Все мои сайты»", "Все мои сайты", "/sites"],
    ["шаг мастера на том же экране", "к шагу", "/connect?step=site"],
    ["статья прежнего сайта: открыт ее раздел", "к статье", "/articles"],
  ])("человек сам открыл другой экран, %s", async (_n, name, result) => {
    const finish = await switching(<ProjectSwitcher />, "/connect", pick);
    await userEvent.click(screen.getByText(name));
    await finish();
    expect([selected(), where()]).toEqual(["two", result]);
  });

  it("сотрудник ушел «В управление», где переключателя нет: открытый экран остается", async () => {
    const all = <Routes><Route element={<Layout />}><Route path="*" element={<p>экран</p>} /></Route></Routes>;
    const finish = await switching(all, "/overview", pick, { platform_role: "super_admin", admin_mfa: "off" });
    await userEvent.click(screen.getByRole("link", { name: "В управление" }));
    expect(where()).toBe("/admin/clients");
    expect(screen.queryByRole("button", { name: /Сменить сайт/ })).toBeNull();
    await finish();
    expect([selected(), where()]).toEqual(["two", "/admin/clients"]);
  });

  it("создание сайта: ушел в статью прежнего сайта, открыт раздел", async () => {
    const p = (id: string): Project => ({ id, name: id, slug: id, role: "owner", site_url: `https://${id}.example`, current: false });
    const of = (id: string): Me => ({ ...base, client: { id, name: id, slug: id }, projects: [p("one"), p("two")], site: { ...site, url: `https://${id}.example` } });
    const slow = gate<Me>();
    const me = vi.fn((project?: string) => (project === "new" ? slow.wait : Promise.resolve(of("one"))));
    await show(<MySites />, of("one"), "/sites?add=1", { me, createProject: vi.fn(async () => p("new")), listProjects: vi.fn(async () => ({ projects: [p("one"), p("two")], current: "one", limit: 10 })), sitesOverview: vi.fn(async () => []) });
    await userEvent.type(await screen.findByRole("textbox", { name: /Адрес/ }), "new.example{enter}");
    await waitFor(() => expect(me).toHaveBeenCalledWith("new"));
    await userEvent.click(screen.getByText("к статье"));
    await act(async () => slow.open(of("new")));
    await waitFor(() => expect(where()).toBe("/articles"));
  });

  it("экран сам убрал параметры из адреса: это не выбор человека", async () => {
    const finish = await switching(<ProjectSwitcher />, "/articles/a1", pick);
    await userEvent.click(screen.getByText("чистка адреса"));
    await finish();
    expect([selected(), where()]).toEqual(["two", "/articles"]);
  });

  it("то же из списка «Мои сайты»: ушедшего человека не возвращаем", async () => {
    const finish = await switching(<MySites />, "/sites", async () => {
      const item = (await screen.findAllByText("two.example"))[0].closest("li, article, details")!;
      await userEvent.click(within(item as HTMLElement).getAllByRole("button", { name: /Открыть/ })[0]);
    });
    await userEvent.click(screen.getByText("к шагу"));
    await finish();
    expect([selected(), where()]).toEqual(["two", "/connect?step=site"]);
  });

  it("человек никуда не ушел: открывается тот же раздел без шага прежнего сайта", async () => {
    const finish = await switching(<ProjectSwitcher />, "/connect?step=metrika", pick);
    await finish();
    expect([selected(), where()]).toEqual(["two", "/connect"]);
  });
});

describe("повторная отправка отчета (п. 22)", () => {
  it("сразу после постановки в очередь кнопки у этого чата нет, у другого есть", async () => {
    const chat = (id: string) => ({ id, type: "group", title: id, weekly: true, state: "active", sent: null });
    const report = { week_start: "2026-12-14", week_end: "2026-12-20", waiting: null, bot: true, lines: ["Отчет", "Сайт: ventprom.example"], chats: [chat("Кухни"), chat("Двери")] };
    const siteReport = vi.fn().mockResolvedValueOnce(report).mockImplementation(() => new Promise(() => {}));
    const sendSiteReport = vi.fn(async () => ({ now: true }));
    await show(<SiteReport projectId="p" host="ventprom.example" owner onSetup={() => {}} onClose={() => {}} />, base, "/", { siteReport, sendSiteReport });
    await userEvent.click(screen.getAllByRole("button", { name: "Отправить в Telegram" })[0]);
    expect(siteReport).toHaveBeenCalledTimes(2);
    expect(screen.getByText("В очереди").closest(".site-report-chat")!.textContent).toContain("Кухни");
    expect(screen.getAllByRole("button", { name: "Отправить в Telegram" })).toHaveLength(1);
    expect(sendSiteReport).toHaveBeenCalledTimes(1);
  });
});

const CHANGED = new ApiRequestError("connection_changed", 409);

describe("вопрос «Отключить?» после замены подключения (раунд 14, п. 4)", () => {
  const google = (version: string): Connection => ({ provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: "2026-12-16T07:00:00Z", version });
  const ya = (version: string): Connection => ({ ...yandex, version });
  const tg = (version: string) => ({ version, status: "active", reason: null, bot: "echo_ai_bot", add_url: null, channel: "kuhni", channel_title: `Канал ${version}`, checked_at: null, pending: null, autopost: true, consent_version: TELEGRAM_CONSENT_VERSION, problem: null });
  const vk = (version: string) => ({ version, status: "active", reason: null, group: `Группа ${version}`, group_url: null, checked_at: null, autopost: true, available: true, consent_version: VK_CONSENT_VERSION, problem: null });
  const wp = (version: string) => ({ version, status: "connected", site_url: "https://ventprom.example", username: `user-${version}`, can_reconcile: false, app_password_confirmed: true, reason: null, checked_at: null, updated_at: null });
  const repo = (version: string) => ({ version, status: "active", reason: null, repo: `acme/${version}`, token_mask: "…abcd", expires_at: null, checked_at: null, format: null, format_source: null, proposal: null, consent_version: "v", consent_current: true, auto_merge: false, auto_merge_outdated: false, auto_merge_version: "", method: "token", app_available: false, app_consent_version: "", app_page: null });

  it.each([
    ["Яндекс", <Settings />, "revokeYandex", ya, "Отозвать доступ", "Да, отозвать"],
    ["Google", <GoogleCard />, "revokeGoogle", google, "Отключить Google", /^Да, /],
  ] as const)("%s: подключение заменили, пока вопрос открыт: вопрос закрыт и сам не возвращается", async (_, ui, method, conn, ask, yes) => {
    const revoke = vi.fn().mockRejectedValue(CHANGED);
    const at = (v: string): Me => ({ ...base, google_available: true, connections: [conn(v)] });
    // остальным карточкам «Настроек» ответ здесь не нужен
    const idle = Object.fromEntries(["authMethods", "loginMethods", "listProjects", "listSessions", "sitesOverview", "getPackage", "getPackageHistory", "getPublishing", "getDeletionRequest", "listLeadGoals"].map((k) => [k, () => new Promise(() => undefined)]));
    await show(ui, at("A"), "/settings#connections", { ...idle, [method]: revoke });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("button", { name: ask }));
    expect(screen.getByRole("button", { name: yes })).toBeTruthy();
    await update(at("B"));
    expect(screen.queryByRole("button", { name: yes })).toBeNull();
    await update(at("A"));
    expect(screen.queryByRole("button", { name: yes })).toBeNull();
    // экран не успел узнать о замене: сервер отказал, вопрос закрыт, профиль перечитан
    server = at("C");
    await u.click(screen.getByRole("button", { name: ask }));
    await u.click(screen.getByRole("button", { name: yes }));
    expect(revoke).toHaveBeenCalledExactlyOnceWith("A");
    expect(await screen.findByText(CONNECTION_CHANGED)).toBeTruthy();
    expect(screen.queryByRole("button", { name: yes })).toBeNull();
    revoke.mockResolvedValue({ google_revoked: true });
    await u.click(screen.getByRole("button", { name: ask }));
    await u.click(screen.getByRole("button", { name: yes }));
    expect(revoke).toHaveBeenLastCalledWith("C");
  });

  it.each([
    ["Telegram", <TelegramAccess />, "getTelegramAccess", "disconnectTelegram", tg, /Канал B/],
    ["ВКонтакте", <VkAccess />, "getVkAccess", "disconnectVk", vk, /Группа B/],
    ["WordPress", <WordPressAccess />, "getWordPressAccess", "disconnectWordPress", wp, /user-B/],
    ["GitHub", <RepoAccess />, "getRepoAccess", "disconnectRepoAccess", repo, /acme\/B/],
  ] as const)("%s: сервер не отключил новое подключение, экран его показывает, вопрос закрыт", async (_, ui, read, method, state, now) => {
    const get = vi.fn().mockResolvedValue(state("A"));
    const drop = vi.fn().mockRejectedValue(CHANGED);
    setActiveProject("c");
    await show(ui, base, "/connect", { [read]: get, [method]: drop, getPageEdit: () => new Promise(() => undefined) });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("button", { name: /^Отключить/ }));
    get.mockResolvedValue(state("B"));
    await u.click(screen.getByRole("button", { name: /^Да, отключить/ }));
    expect(drop).toHaveBeenCalledExactlyOnceWith("A");
    expect((await screen.findAllByText(now)).length).toBeGreaterThan(0);
    expect(screen.getByText(CONNECTION_CHANGED)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Да, отключить/ })).toBeNull();
  });
});

describe("подключение уже отключено, а окно об этом не знает (раунд 14, п. 4)", () => {
  it("ВКонтакте, который клиенту больше не предлагают: причина видна, карточка не пропала", async () => {
    const vk = { version: "A", status: "active", reason: null, group: "Кухни", group_url: null, checked_at: null, autopost: true, available: false, consent_version: VK_CONSENT_VERSION, problem: null };
    const get = vi.fn().mockResolvedValue(vk);
    setActiveProject("c");
    await show(<VkAccess />, base, "/connect", { getVkAccess: get, disconnectVk: vi.fn().mockRejectedValue(new ApiRequestError("not_connected", 409)) });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("button", { name: "Отключить" }));
    get.mockResolvedValue({ ...vk, version: undefined, status: "none", group: null });
    await u.click(screen.getByRole("button", { name: "Да, отключить" }));
    expect(await screen.findByText("Сообщество не подключено.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Да, отключить" })).toBeNull();
  });
});

describe("«Отключить» Метрики после смены адреса сайта (раунд 14, п. 11)", () => {
  it("номер счетчика тот же, адрес другой: вопрос закрыт", async () => {
    const at = (url: string): Me => ({ ...base, site: { ...site, url, metrika_counter_id: 11 } as unknown as Site });
    const api = await show(<Connections />, at("https://ventprom.example"));
    const u = userEvent.setup();
    const row = document.querySelector<HTMLElement>('[data-service="metrika"]')!;
    await u.click(row.querySelector<HTMLElement>('[data-act="more"]')!);
    await u.click(within(row).getByRole("menuitem", { name: /Отключить/ }));
    expect(within(row).getByRole("button", { name: "Да, отключить" })).toBeTruthy();
    await update(at("https://www.ventprom.example"));
    expect(screen.queryByRole("button", { name: "Да, отключить" })).toBeNull();
    expect(api.saveSite).not.toHaveBeenCalled();
  });
});

describe("«Снять выбор» Google в старом окне (раунд 14, п. 10)", () => {
  it.each([
    [0, "gsc_site_url", "https://ventprom.example/", "sc-domain:ventprom.example"],
    [1, "ga4_property_id", "111", "222"],
  ] as const)("блок %i, %s: передан показанный выбор, при отказе профиль перечитан", async (at, field, old, now) => {
    const me = (value: string): Me => ({ ...base, google_available: true, connections: [{ provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: "2026-12-16T07:00:00Z" }], site: { ...site, gsc_site_url: "https://ventprom.example/", ga4_property_id: "111", [field]: value } });
    const save = vi.fn().mockRejectedValue(new ApiRequestError("site_changed", 409));
    const empty = { status: "none", items: [] };
    const discover = { state: { status: "ready", data: { search_console: empty, analytics: empty } }, retry: vi.fn(), picks: { gsc: undefined, ga4: undefined }, pick: vi.fn() };
    await show(<GoogleStep onNext={vi.fn()} onBack={vi.fn()} discover={discover as never} />, me(old), "/connect", { saveGoogleSite: save });
    server = me(now);
    const u = userEvent.setup();
    await u.click(screen.getAllByRole("button", { name: "Снять выбор" })[at]);
    expect(save).toHaveBeenCalledExactlyOnceWith({ [field]: null, expected: { url: site.url, [field]: old } });
    expect(await screen.findByText(/Данные сайта изменились/)).toBeTruthy();
    // следующее нажатие относится уже к новому выбору
    await waitFor(() => expect((session.state as { me: Me }).me.site?.[field]).toBe(now));
    await u.click(screen.getAllByRole("button", { name: "Снять выбор" })[at]);
    expect(save).toHaveBeenLastCalledWith({ [field]: null, expected: { url: site.url, [field]: now } });
  });

  it("«Дальше» передает то, что показывал экран, только по меняемому сервису", async () => {
    const me: Me = { ...base, google_available: true, connections: [{ provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: "2026-12-16T07:00:00Z" }] };
    const save = vi.fn().mockResolvedValue(site);
    const item = { site_url: "sc-domain:ventprom.example", permission: "siteOwner", verified: true, fits: true };
    const discover = { state: { status: "ready", data: { search_console: { status: "ok", items: [item] }, analytics: { status: "none", items: [] } } }, retry: vi.fn(), picks: { gsc: item.site_url, ga4: undefined }, pick: vi.fn() };
    await show(<GoogleStep onNext={vi.fn()} onBack={vi.fn()} discover={discover as never} />, me, "/connect", { saveGoogleSite: save });
    await userEvent.setup().click(screen.getByRole("button", { name: /Сохранить|Дальше|Все верно/ }));
    expect(save).toHaveBeenCalledExactlyOnceWith({ gsc_site_url: item.site_url, expected: { url: site.url, gsc_site_url: null } });
  });
});

const rep = (...chats: object[]) => ({ week_start: "2026-12-14", week_end: "2026-12-20", waiting: null, bot: true, lines: ["x"], chats });
const ch = (title: string) => ({ id: title, type: "group", title, weekly: true, state: "active", sent: null });
describe("группа для отчета в «Подключениях»: проект или адрес сменились при открытой карточке", () => {
  for (const platform_role of ["client", "admin"] as const) {
    const me = { ...base, platform_role } as Me;
    const other = { ...me, client: { id: "d", name: "Б", slug: "b" } } as Me; // адрес сайта тот же: различает проекты только сам проект
    const box = () => document.querySelector<HTMLElement>("#report-group")!;
    it(`${platform_role}: опоздавший ответ прежнего проекта не попадает в новый`, async () => {
      const g = gate<object>();
      const siteReport = vi.fn((id: string) => id === "c" ? g.wait : Promise.resolve(rep()));
      await show(<Connections />, me, "/connect#report-group", { siteReport });
      await waitFor(() => expect(siteReport).toHaveBeenCalledWith("c"));
      server = other; await act(async () => { await session.refresh(); });
      await waitFor(() => expect(siteReport).toHaveBeenCalledWith("d"));
      await act(async () => { g.open(rep(ch("Чужая"))); await g.wait; });
      expect(document.body.textContent).not.toContain("Чужая");
      expect(within(box()).getByRole("button", { name: "Подключить группу" })).toBeTruthy();
    });
    it(`${platform_role}: выданная ссылка прежнего проекта исчезает, и опоздавшая тоже`, async () => {
      const g = gate<object>(); let n = 0;
      const connectReportGroup = vi.fn(() => ++n === 1 ? Promise.resolve({ id: "k", link: "https://t.me/x?startgroup=old1", expires_at: "2026-12-24T13:00:00Z" }) : g.wait);
      await show(<Connections />, me, "/connect#report-group", { siteReport: vi.fn(async (id: string) => id === "c" ? rep(ch("Первая")) : rep()), connectReportGroup, reportGroupState: vi.fn(async () => ({ state: "waiting", chat: null })) });
      await userEvent.click(await within(box()).findByRole("button", { name: /^Подключить( другую)? группу$/ }));
      await within(box()).findByRole("link", { name: "Добавить бота в группу" });
      server = other; await act(async () => { await session.refresh(); });
      await waitFor(() => expect(document.body.innerHTML).not.toContain("old1"));
      await waitFor(() => expect(document.body.textContent).not.toContain("Первая"));
      await userEvent.click(await within(box()).findByRole("button", { name: /^Подключить( другую)? группу$/ }));
      server = me; await act(async () => { await session.refresh(); });
      await act(async () => { g.open({ id: "z", link: "https://t.me/x?startgroup=late", expires_at: "2026-12-24T13:00:00Z" }); await g.wait; });
      expect(document.body.innerHTML).not.toContain("startgroup=late");
    });
    it(`${platform_role}: сменили адрес сайта, прежний адрес в шагах не остается`, async () => {
      await show(<Connections />, me, "/connect#report-group", { siteReport: vi.fn(async () => rep()), connectReportGroup: vi.fn(async () => ({ id: "k", link: "https://t.me/x?startgroup=k", expires_at: "2026-12-24T13:00:00Z" })), reportGroupState: vi.fn(async () => ({ state: "waiting", chat: null })) });
      await userEvent.click(await within(box()).findByRole("button", { name: "Подключить группу" }));
      expect((await within(box()).findByText(/где ведете/)).textContent).toContain("ventprom.example");
      server = { ...me, site: { ...site, url: "https://new.example" } } as Me; await act(async () => { await session.refresh(); });
      await waitFor(() => expect(box().textContent).not.toContain("ventprom.example"));
      expect(within(box()).queryByRole("link", { name: "Добавить бота в группу" })).toBeNull();
      // Пока с группой все в порядке, лишней ссылки «Все уведомления» под кнопкой нет
      expect(within(box()).queryByRole("button", { name: "Все уведомления" })).toBeNull();
    });
  }
});
