import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { normalizeGoogleSiteAdd } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Connection, type GoogleSiteAdd, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { GA4_SCOPE, GOOGLE_ADD_NOTE, GSC_SCOPE, GSC_WRITE_SCOPE, googleReturnNotice } from "../google";
import { addTask, addText } from "../googleSite";
import Connect from "./Connect";
import { GoogleSiteCard } from "./GoogleSiteCard";

const TAG = '<meta name="google-site-verification" content="abcdefghijklmnop" />';
const g: Connection = { provider: "google", status: "connected", scopes: [GSC_SCOPE, GSC_WRITE_SCOPE, GA4_SCOPE], updated_at: null, version: "v1" };
const site = { url: "https://ventprom.example", engine: "tilda" as const, metrika_counter_id: "1", webmaster_host_id: "h", gsc_site_url: null, ga4_property_id: null };
const base: Me = {
  user: { id: "u", display_name: "Дарья", yandex_login: "d", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }, g],
  site,
  google_available: true,
  google_site_add: true,
};
const add = (over: Partial<GoogleSiteAdd> = {}): GoogleSiteAdd => ({ status: "active", need: null, busy: false, can_start: false, tag: null, site: "https://ventprom.example/", channel: "tilda", by_link: false, version: "v1", checked_at: null, ...over });
const assign = vi.fn();

function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}
function show(first: GoogleSiteAdd, me: Me = base, over: Record<string, unknown> = {}, ui: React.ReactNode = <GoogleSiteCard />, path = "/") {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    getGoogleSiteAdd: vi.fn().mockResolvedValue(first),
    checkGoogleSiteAdd: vi.fn().mockResolvedValue(first),
    confirmGoogleAccount: vi.fn().mockResolvedValue(add()),
    startGoogleConnect: vi.fn().mockResolvedValue("https://accounts.google.com/o/oauth2/v2/auth?c=1"),
    sitePluginUrl: () => "https://api.example/plugin.zip",
    getPublishConnection: vi.fn().mockResolvedValue({ state: "none", kind: "blog", reason: null, fix: null, handoff: null, handoff_at: null, blog_place: null, blog_url: null }),
    getProbe: vi.fn().mockResolvedValue(null),
    discoverGoogle: vi.fn().mockResolvedValue({ search_console: { status: "none", items: [] }, analytics: { status: "none", items: [] } }),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
    getBlog: vi.fn().mockResolvedValue({ state: "none", host: null }),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Ready>{ui}</Ready>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}
const card = () => document.querySelector("[data-google-site]") as HTMLElement | null;

beforeEach(() => {
  assign.mockReset();
  sessionStorage.clear();
  Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
});

describe("карточка «Сайт в Google»", () => {
  it("Тильда: код, шаги вставки, задание для другого человека и проверка; после успеха карточка уходит и /api/me перечитан", async () => {
    const api = show(add({ need: "install_code", tag: TAG }), base, { checkGoogleSiteAdd: vi.fn().mockResolvedValue(add({ status: "done" })) });
    expect(await screen.findByText(TAG)).toBeTruthy();
    expect(screen.getByText("Нужны вы")).toBeTruthy();
    expect(screen.getByText(/HTML-код для вставки внутрь HEAD/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Копировать задание с кодом" })).toBeTruthy();
    const before = api.me.mock.calls.length;
    await userEvent.click(screen.getByRole("button", { name: "Код вставлен, проверить" }));
    await waitFor(() => expect(card()).toBeNull());
    expect(api.me.mock.calls.length).toBeGreaterThan(before);
  });

  it("работаем сами: человека ни о чем не просим", async () => {
    show(add({ busy: true }));
    expect(await screen.findByText("Работаем сами")).toBeTruthy();
    expect(screen.getByText(/Делать ничего не нужно/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Проверяем…" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("доступ по ссылке, сайта в аккаунте не видно: сотрудник подтверждает аккаунт, уходит версия с экрана", async () => {
    const api = show(add({ need: "check_account", by_link: true, version: "v7" }));
    await userEvent.click(await screen.findByRole("button", { name: "Да, это аккаунт клиента" }));
    expect(api.confirmGoogleAccount).toHaveBeenCalledWith("v7");
    expect(screen.queryByRole("button", { name: "Проверить сейчас" })).toBeTruthy();
  });

  it("прав на добавление нет: свой доступ дают заново, рядом слова о том, что сделаем; по ссылке просим новую ссылку", async () => {
    const api = show(add({ status: "off", need: "grant" }));
    await userEvent.click(await screen.findByRole("button", { name: "Подключить Google заново" }));
    expect(screen.getByText(GOOGLE_ADD_NOTE)).toBeTruthy();
    await waitFor(() => expect(assign).toHaveBeenCalled());
    expect(api.startGoogleConnect).toHaveBeenCalledWith({ ga4: true, add: true });
  });
  it("прав нет, доступ по ссылке: кнопки согласия сотруднику не даем", async () => {
    show(add({ status: "off", need: "grant", by_link: true }));
    expect(await screen.findByText(/отправьте клиенту новую ссылку/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Подключить Google заново" })).toBeNull();
  });

  it.each([
    ["выключатель снят", { ...base, google_site_add: false }],
    ["сайт уже выбран", { ...base, site: { ...site, gsc_site_url: "sc-domain:ventprom.example" } }],
    ["Google не подключен", { ...base, connections: [base.connections[0]] }],
  ])("%s: карточки нет и сервер не спрашиваем", async (_, me) => {
    const api = show(add(), me as Me, {}, <><GoogleSiteCard /><p>экран</p></>);
    await screen.findByText("экран");
    expect(card()).toBeNull();
    expect(api.getGoogleSiteAdd).not.toHaveBeenCalled();
  });

  it("не владелец видит ход без кнопок", async () => {
    show(add({ need: "install_code", tag: TAG }), { ...base, membership_role: "member" });
    expect(await screen.findByText("Это делает владелец проекта.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Код вставлен, проверить" })).toBeNull();
  });

  it("отказ кнопки назван словами, карточка остается", async () => {
    show(add({ need: "install_code", tag: TAG }), base, { checkGoogleSiteAdd: vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429)) });
    await userEvent.click(await screen.findByRole("button", { name: "Код вставлен, проверить" }));
    expect(await screen.findByText(/Повторите через полминуты/)).toBeTruthy();
    expect(screen.getByText(TAG)).toBeTruthy();
  });

  it("нажали «Код вставлен, проверить», а кода нет: ждем проверку и называем итог (№1206, замечание 53)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const need = add({ need: "install_code", tag: TAG, checked_at: "2026-12-24T07:00:00Z" });
      const again = { ...need, checked_at: "2026-12-24T07:05:00Z" };
      const get = vi.fn().mockResolvedValue(need);
      const states: (string | null)[] = [];
      const onState = (d: GoogleSiteAdd | null) => void states.push(d ? d.need : null);
      show(need, base, { getGoogleSiteAdd: get, checkGoogleSiteAdd: vi.fn().mockResolvedValue(need) }, <GoogleSiteCard onState={onState} />);
      const button = await screen.findByRole("button", { name: "Код вставлен, проверить" });
      expect(screen.queryByText(/Проверили только что/)).toBeNull();
      fireEvent.click(button);
      expect(((await screen.findByRole("button", { name: "Проверяем…" })) as HTMLButtonElement).disabled).toBe(true);
      get.mockResolvedValue({ ...again, busy: true });
      await act(() => vi.advanceTimersByTimeAsync(4100));
      expect(screen.queryByText(/Проверили только что/)).toBeNull(); // проверка еще идет
      get.mockResolvedValue(again);
      await act(() => vi.advanceTimersByTimeAsync(4100));
      expect(screen.getByText(/Google пока не подтвердил сайт. Проверьте, что код стоит на главной странице/)).toBeTruthy();
      expect((screen.getByRole("button", { name: "Код вставлен, проверить" }) as HTMLButtonElement).disabled).toBe(false);
      expect(states).toContain("install_code");
      get.mockResolvedValue({ ...again, checked_at: "2026-12-24T07:15:00Z" });
      await act(() => vi.advanceTimersByTimeAsync(15100));
      expect(screen.queryByText(/Проверили только что/)).toBeNull(); // эту проверку запустило уже не нажатие
    } finally {
      vi.useRealTimers();
    }
  });

  it("итог нажатия не пришел за три минуты: кнопка снова работает, а карточка говорит об этом", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const need = add({ need: "install_code", tag: TAG });
      const get = vi.fn().mockResolvedValue(need);
      show(need, base, { getGoogleSiteAdd: get });
      fireEvent.click(await screen.findByRole("button", { name: "Код вставлен, проверить" }));
      await screen.findByRole("button", { name: "Проверяем…" });
      await act(() => vi.advanceTimersByTimeAsync(181_000));
      expect(screen.getByText(/Проверка затянулась/)).toBeTruthy();
      expect((screen.getByRole("button", { name: "Код вставлен, проверить" }) as HTMLButtonElement).disabled).toBe(false);
      get.mockResolvedValue({ ...need, checked_at: "2026-12-24T07:15:00Z" }); // итог пришел позже: обещание сдержано
      await act(() => vi.advanceTimersByTimeAsync(15_100));
      expect(screen.queryByText(/Проверка затянулась/)).toBeNull();
      expect(screen.getByText(/Google пока не подтвердил сайт/)).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });

  it("у каждой причины сервера есть слова, незнакомая читается как «работаем сами»", () => {
    for (const need of ["check_account", "grant", "reconnect", "app", "refused", "too_many", "waiting", "restart", "code_not_visible", "install_code", "install_plugin", "allow_plugin", "plugin_other_value", "plugin_blocked", "reconnect_wordpress"])
      expect(addText(add({ need })).title).not.toBe(addText(add()).title);
    expect(addText(add({ need: "novaya" }))).toEqual(addText(add()));
    expect(addTask(add({ tag: TAG }))).toContain(TAG);
  });

  it("чужая разметка вместо метатега из ответа не берется", () => {
    expect(normalizeGoogleSiteAdd({ status: "active", tag: '<script src="x"></script>' }).tag).toBeNull();
    expect(normalizeGoogleSiteAdd({ status: "active", tag: TAG }).tag).toBe(TAG);
    expect(normalizeGoogleSiteAdd({ status: "???" })).toMatchObject({ status: "off", can_start: false, channel: "other" });
  });
});

describe("шаг Google с добавлением сайта", () => {
  it("сайта в аккаунте нет: карточка вместо шагов «сделайте в Google», слов «только на чтение» нет", async () => {
    show(add({ need: "install_code", tag: TAG }), base, {}, <Connect />, "/connect?step=google&guided=1");
    expect(await screen.findByText(TAG)).toBeTruthy();
    expect(document.querySelector("[data-google-setup]")).toBeNull();
    expect(screen.queryByText(/только на чтение/)).toBeNull();
  });
  it("право добавить сайт уже выдано, а сайт выбран: слов «только на чтение» нет (решение 1507)", async () => {
    const scopes = [GSC_WRITE_SCOPE, GA4_SCOPE];
    const me = { ...base, site: { ...base.site!, gsc_site_url: "sc-domain:lida.ru" }, connections: [{ provider: "google", status: "connected", scopes, updated_at: "2026-12-08T12:00:00Z" }] } as Me;
    show(add(), me, {}, <Connect />, "/connect?step=google&guided=1");
    expect((await screen.findAllByText(/Это доступ к данным, а не вход в кабинет/)).length).toBeGreaterThan(0);
    expect(screen.queryByText(/только на чтение/)).toBeNull();
  });
  it("выключатель снят: шаги и слова прежние", async () => {
    show(add(), { ...base, google_site_add: false, connections: [{ ...g, scopes: [GSC_SCOPE, GA4_SCOPE] }] }, {}, <Connect />, "/connect?step=google&guided=1");
    await waitFor(() => expect(document.querySelector("[data-google-setup]")).toBeTruthy());
    expect(screen.getByText("Доступ только на чтение, это не вход в кабинет.")).toBeTruthy();
    expect(card()).toBeNull();
  });
  it("возврат из Google: не просим выбирать сайт, которого нет, а говорим, что добавим", () => {
    expect(googleReturnNotice(base).text).toMatch(/мы его добавим/);
    expect(googleReturnNotice({ ...base, google_site_add: false }).text).toMatch(/выберите сайт Search Console/);
  });
});
