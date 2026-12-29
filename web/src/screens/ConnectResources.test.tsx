// Шаги «Метрика» и «Вебмастер»: только подходящие ресурсы, единственный предвыбран, чужое скрыто и не выбирается (Issue #494).
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError } from "../api/types";
import type { Api, DiscoverResponse, MetrikaCounter, Me, SiteProbe, SiteSetup, WebmasterHost } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { setSkipped } from "../connections";
import { setupLeads } from "../setupLead";
import Connect from "./Connect";
import { accessSteps } from "./ConnectAccessHelp";

const siteBase = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: null as string | null, webmaster_host_id: null as string | null, gsc_site_url: null, ga4_property_id: null };
const meWith = (site: Partial<typeof siteBase> = {}): Me => ({
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
  site: { ...siteBase, ...site },
});

const counter = (over: Partial<MetrikaCounter> = {}): MetrikaCounter => ({ id: "111", name: "Сайт ВентПром", site: "ventprom.example", suggested: true, fits: true, in_other_project: null, selected: false, ...over });
const host = (over: Partial<WebmasterHost> = {}): WebmasterHost => ({ id: "https:ventprom.example:443", url: "https://ventprom.example", verified: true, suggested: true, fits: true, selected: false, ...over });
const foreignCounter = counter({ id: "222", name: "Чужой сайт", site: "other.example", suggested: false, fits: false });
const foreignHost = host({ id: "https:other.example:443", url: "https://other.example", suggested: false, fits: false });

let reload: () => Promise<unknown>;
function Ready() {
  const { state, refreshQuiet } = useSession();
  reload = refreshQuiet;
  if (state.status !== "ready") return null;
  return <Connect />;
}
async function show(me: Me, path: string, d: DiscoverResponse, over: Record<string, unknown> = {}) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    siteReport: vi.fn().mockResolvedValue({ week_start: null, week_end: null, lines: [], waiting: "no_sources", bot: true, chats: [] }),
    getDzenAccess: vi.fn().mockResolvedValue({ url: null, telegram: null }),
    getPublishing: vi.fn().mockResolvedValue({ site: null, paused: null, limits: { site_per_day: 1, channel_per_day: 1 }, channels: [] }),
    getThreadsAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, profile: null, profile_url: null, checked_at: null, autopost: false, available: false, ready: false, consent_version: "", problem: null }),
    getVkAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, group: null, group_url: null, checked_at: null, autopost: false, available: true, consent_version: "", problem: null }),
    getTelegramAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, bot: "echo_ai_bot", add_url: null, channel: null, channel_title: null, checked_at: null, pending: null, consent_version: "", problem: null }),
    getProbe: vi.fn().mockResolvedValue(null),
    discover: vi.fn().mockResolvedValue(d),
    saveSite: vi.fn().mockResolvedValue(me.site),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
    getBlog: vi.fn().mockResolvedValue({ state: "none", host: null }),
    webmasterStatus: vi.fn().mockResolvedValue(null),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Подключения", level: 1 });
  return api;
}
const metrika = (items: MetrikaCounter[]): DiscoverResponse => ({ metrika: { status: "ok", items }, webmaster: { status: "none", items: [] } });
const webmaster = (items: WebmasterHost[]): DiscoverResponse => ({ metrika: { status: "none", items: [] }, webmaster: { status: "ok", items } });
const others = (n: number) => screen.getByRole("button", { name: `Показать другие ресурсы этого аккаунта (${n})` });

describe("шаг «Метрика»: подходящие счетчики", () => {
  it("чужой счетчик скрыт по умолчанию и не выбирается; единственный подходящий предвыбран, сохраняется только по «Все верно»", async () => {
    const api = await show(meWith(), "/connect?step=metrika", metrika([counter(), foreignCounter]));
    const r = await screen.findByRole("radio", { name: /Сайт ВентПром/ });
    expect((r as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByText(/Чужой сайт/)).toBeNull();
    expect(screen.getByRole("button", { name: "Все верно" })).toBeTruthy();
    expect(api.saveSite).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Все верно" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith({ url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: "111", expected: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null } }));
  });

  it("ссылка «Показать другие ресурсы этого аккаунта (N)» раскрывает чужое без выбора: «относятся к другому сайту»", async () => {
    await show(meWith(), "/connect?step=metrika", metrika([counter(), foreignCounter, counter({ id: "333", name: "Третий", site: "third.example", suggested: false, fits: false })]));
    await screen.findByRole("radio", { name: /Сайт ВентПром/ });
    await userEvent.click(others(2));
    expect(screen.getByText(/Не выбираются: относятся к другому сайту/)).toBeTruthy();
    expect(screen.getByText(/Чужой сайт/)).toBeTruthy();
    expect(screen.getByText(/Третий/)).toBeTruthy();
    expect(screen.getAllByRole("radio")).toHaveLength(1); // чужие не выбираются
  });

  it("два подходящих: заранее ничего не выбрано, кнопка «Дальше»/«Сохранить» недоступна до выбора, «Все верно» нет", async () => {
    await show(meWith(), "/connect?step=metrika", metrika([counter(), counter({ id: "112", name: "Второй", suggested: true })]));
    await screen.findByRole("radio", { name: /Сайт ВентПром/ });
    expect(screen.queryByRole("button", { name: "Все верно" })).toBeNull();
    expect((screen.getByRole("button", { name: "Сохранить" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("счетчик в другом проекте: с названием проекта, не выбирается и не предвыбирается", async () => {
    await show(meWith(), "/connect?step=metrika", metrika([counter({ in_other_project: { name: "Лида" } })]));
    const r = await screen.findByRole("radio", { name: /Сайт ВентПром/ });
    expect((r as HTMLInputElement).disabled).toBe(true);
    expect((r as HTMLInputElement).checked).toBe(false);
    expect(screen.getByText(/уже подключен в проекте «Лида»/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Сохранить" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("подходящих нет: понятное сообщение, аналитика по желанию, пропуск работает, чужое за ссылкой", async () => {
    await show(meWith(), "/connect?step=metrika", metrika([foreignCounter]));
    await screen.findByText(/В аккаунте нет счетчика для этого сайта/);
    expect(screen.getByText(/подключите без аналитики позже/)).toBeTruthy();
    expect(screen.queryByRole("radio")).toBeNull();
    expect((screen.getByRole("button", { name: "Сохранить" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByRole("button", { name: "Пропустить, подключу позже" })).toBeTruthy();
    await userEvent.click(others(1));
    expect(screen.getByText(/Чужой сайт/)).toBeTruthy();
  });

  it("сохраненный раньше счетчик не относится к сайту: не снят молча, отмечен, предложена замена; сохранение только после замены", async () => {
    const saved = counter({ id: "222", name: "Чужой сайт", site: "other.example", suggested: false, fits: false, selected: true });
    const api = await show(meWith({ metrika_counter_id: "222" }), "/connect?step=metrika", metrika([saved, counter()]));
    await screen.findByText(/не относится к вашему сайту/);
    expect(screen.getByText(/Выбранный счетчик «Чужой сайт» № 222/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Сохранить" }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Заменить на него" }));
    expect((screen.getByRole("radio", { name: /Сайт ВентПром/ }) as HTMLInputElement).checked).toBe(true);
    expect(api.saveSite).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ metrika_counter_id: "111" })));
  });

  it("сохраненный неподходящий и подходящих нет: подсказка добавить счетчик, кнопки замены нет", async () => {
    const saved = counter({ id: "222", name: "Чужой сайт", site: "other.example", suggested: false, fits: false, selected: true });
    await show(meWith({ metrika_counter_id: "222" }), "/connect?step=metrika", metrika([saved]));
    await screen.findByText(/не относится к вашему сайту/);
    expect(screen.getByText(/добавьте счетчик этого сайта на аккаунт Яндекса/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Заменить на него" })).toBeNull();
  });

  it("счетчик другого адреса с визитами сайта: вопрос без предвыбора, «создайте счетчик» не говорим, сохраняется выбранный", async () => {
    const mine = counter({ id: "222", name: "Старый", site: "old.example", suggested: false, fits: false, by_data: true });
    const probe = { url: "https://ventprom.example", checked_at: "2026-12-14T10:00:00Z", status: "ok", reason: null, engine: "wordpress", counters: { status: "not_in_html", ids: [] } } as unknown as SiteProbe;
    const api = await show(meWith(), "/connect?step=metrika", metrika([mine, foreignCounter]), { getProbe: vi.fn().mockResolvedValue(probe) });
    const r = (await screen.findByRole("radio", { name: /Старый/ })) as HTMLInputElement;
    expect(screen.getByText(/Похоже, это счетчик вашего сайта/)).toBeTruthy();
    expect([r.checked, r.disabled]).toEqual([false, false]);
    expect(screen.queryByText(/Совпадает с вашим сайтом/)).toBeNull();
    expect(screen.queryByText(/Как создать|как это сделать|нет счетчика для этого сайта|Подключить другой Яндекс-аккаунт/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Все верно" })).toBeNull();
    expect((screen.getByRole("button", { name: "Сохранить" }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(r);
    await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ metrika_counter_id: "222" })));
  });

  it("выбранный по визитам остается выбранным; Метрика о визитах не ответила: «не относится» не говорим", async () => {
    const saved = (by_data: boolean | null) => counter({ id: "222", name: "Старый", site: "old.example", suggested: false, fits: false, by_data, selected: true });
    for (const by_data of [true, null]) {
      await show(meWith({ metrika_counter_id: "222" }), "/connect?step=metrika", metrika([saved(by_data)]));
      expect(((await screen.findByRole("radio", { name: /Старый/ })) as HTMLInputElement).checked).toBe(true);
      expect(screen.queryByText(/не относится к вашему сайту|нет счетчика для этого сайта|Подключить другой Яндекс-аккаунт/)).toBeNull();
      cleanup();
    }
  });

  const noCode = (over = {}) => ({ getProbe: vi.fn().mockResolvedValue({ url: "https://ventprom.example", checked_at: "2026-12-14T10:00:00Z", status: "ok", reason: null, engine: "wordpress", counters: { status: "not_in_html", ids: [], ...over } } as unknown as SiteProbe) });
  const moved = (over: Partial<MetrikaCounter> = {}) => counter({ id: "222", name: "Старый", site: "old.example", suggested: false, fits: false, by_data: true, ...over });

  it("о посещениях не узнали: «счетчика нет» и «создайте» не говорим", async () => {
    await show(meWith(), "/connect?step=metrika", metrika([moved({ by_data: null })]), noCode());
    expect(await screen.findByText(/Проверить все счетчики этого Яндекс-аккаунта не удалось/)).toBeTruthy();
    expect(screen.queryByText(/Как создать|как это сделать|нет счетчика для этого сайта|подходящие к адресу/)).toBeNull();
  });

  it("счетчик с посещениями сайта занят другим проектом: так и сказано, создать новый не предлагаем", async () => {
    await show(meWith(), "/connect?step=metrika", metrika([moved({ in_other_project: { name: "Лида" } })]), noCode());
    expect(await screen.findByText(/занят другим вашим проектом/)).toBeTruthy();
    expect((screen.getByRole("radio", { name: /Старый/ }) as HTMLInputElement).disabled).toBe(true);
    expect(screen.queryByText(/Как создать|как это сделать/)).toBeNull();
  });

  it("раньше выбран чужой, а другой подошел по посещениям; менеджер тегов: противоречий на экране нет", async () => {
    const old = counter({ id: "333", name: "Чужой сайт", site: "other.example", suggested: false, fits: false, selected: true });
    await show(meWith({ metrika_counter_id: "333" }), "/connect?step=metrika", metrika([old, moved()]), noCode({ status: "not_determined" }));
    expect(await screen.findByText(/Ниже есть счетчик с посещениями вашего сайта/)).toBeTruthy();
    expect(screen.getByText(/Счетчик может стоять через тег-менеджер/).textContent).not.toMatch(/подходящие к адресу/);
    expect(screen.queryByText(/Подходящего счетчика на аккаунте нет/)).toBeNull();
  });

  it("422 resource_mismatch и 409 resource_in_other_project при сохранении: человеческий текст, дальше не идем", async () => {
    const api = await show(meWith(), "/connect?step=metrika&guided=1", metrika([counter()]), { saveSite: vi.fn().mockRejectedValue(new ApiRequestError("resource_mismatch", 422)) });
    await userEvent.click(await screen.findByRole("button", { name: "Все верно" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Этот ресурс относится к другому сайту"));
    expect(screen.getByRole("alert").textContent).not.toContain("Google"); // счетчик Метрики: текст без Google и номера ресурса
    expect(screen.getByRole("heading", { name: "Яндекс Метрика" })).toBeTruthy();
    api.saveSite.mockRejectedValue(new ApiRequestError("resource_in_other_project", 409));
    await userEvent.click(screen.getByRole("button", { name: "Все верно" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("уже подключен к другому вашему сайту"));
    // отказ остается на своем шаге: ни на другом, ни после возвращения его нет
    await userEvent.click(screen.getByRole("button", { name: "Назад" }));
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Яндекс Метрика" })).toBeNull());
    expect(screen.queryByText(/уже подключен к другому вашему сайту/)).toBeNull();
    await userEvent.click(within(screen.getByRole("list", { name: "Шаги подключения" })).getByRole("button", { name: /^Метрика/ }));
    await screen.findByRole("heading", { name: "Яндекс Метрика" });
    expect(screen.queryByText(/уже подключен к другому вашему сайту/)).toBeNull();
  });
});

describe("шаг «Вебмастер»: подходящие сайты", () => {
  it("чужой сайт скрыт, единственный подтвержденный подходящий предвыбран, сохраняется по «Все верно»", async () => {
    const api = await show(meWith(), "/connect?step=webmaster", webmaster([host(), foreignHost]));
    const r = await screen.findByRole("radio", { name: /^ventprom\.example/ });
    expect((r as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByText(/other\.example/)).toBeNull();
    expect(api.saveSite).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Все верно" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ webmaster_host_id: "https:ventprom.example:443" })));
  });

  it("подходящий, но неподтвержденный сайт виден, не выбирается и не предвыбирается", async () => {
    await show(meWith(), "/connect?step=webmaster", webmaster([host({ verified: false }), foreignHost]));
    const r = await screen.findByRole("radio", { name: /^ventprom\.example/ });
    expect((r as HTMLInputElement).disabled).toBe(true);
    expect((r as HTMLInputElement).checked).toBe(false);
    expect(screen.getByText(/Выбрать нельзя, пока сайт не подтвержден/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Все верно" })).toBeNull();
  });

  it("чужие сайты за ссылкой: пояснение одной строкой, выбрать нельзя", async () => {
    await show(meWith(), "/connect?step=webmaster", webmaster([host(), foreignHost]));
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    await userEvent.click(others(1));
    const group = within(screen.getByRole("group", { name: "Другие ресурсы этого аккаунта" }));
    expect(group.getByText(/Не выбираются: относятся к другому сайту/)).toBeTruthy();
    expect(group.getByText(/other\.example/)).toBeTruthy();
    expect(screen.getAllByRole("radio")).toHaveLength(1);
  });

  it("сохраненный сайт Вебмастера не относится к сайту: помечен, предложена замена на подходящий", async () => {
    const saved = { ...foreignHost, selected: true };
    await show(meWith({ webmaster_host_id: foreignHost.id }), "/connect?step=webmaster", webmaster([saved, host()]));
    await screen.findByText(/не относится к вашему сайту/);
    expect((screen.getByRole("button", { name: "Сохранить" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByRole("button", { name: "Заменить на него" })).toBeTruthy();
  });
});

describe("мастер в старом окне: нетронутый выбор не затирает новый", () => {
  const two = metrika([counter(), counter({ id: "112", name: "Второй" })]);
  const hosts = webmaster([host(), host({ id: "https:www.ventprom.example:443", url: "https://www.ventprom.example" })]);
  const cases = [
    ["metrika", two, { metrika_counter_id: "111" }, { metrika_counter_id: "112" }],
    ["webmaster", hosts, { webmaster_host_id: "https:ventprom.example:443" }, { webmaster_host_id: "https:www.ventprom.example:443" }],
  ] as const;

  it.each(cases)("шаг %s: первое нажатие отклонено, второе отправляет новое значение", async (step, d, was, now) => {
    const meFn = vi.fn().mockResolvedValue(meWith(was));
    const saveSite = vi.fn().mockRejectedValueOnce(new ApiRequestError("site_changed", 409)).mockResolvedValue({});
    await show(meWith(was), `/connect?step=${step}`, d, { me: meFn, saveSite });
    const save = await screen.findByRole("button", { name: "Сохранить" });
    meFn.mockResolvedValue(meWith(now));
    await userEvent.click(save);
    await screen.findByText(/Данные сайта изменились/);
    await waitFor(() => expect(meFn).toHaveBeenCalledTimes(2));
    await userEvent.click(await screen.findByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(saveSite).toHaveBeenCalledTimes(2));
    expect(saveSite).toHaveBeenLastCalledWith(expect.objectContaining({ ...now, expected: expect.objectContaining(now) }));
  });

  it.each(cases)("шаг %s: данные перечитались до нажатия, отмечено новое; выбранное человеком остается", async (step, d, was, now) => {
    const meFn = vi.fn().mockResolvedValue(meWith(was));
    await show(meWith(was), `/connect?step=${step}`, d, { me: meFn });
    await screen.findAllByRole("radio"); // кнопка «Сохранить» видна раньше списка
    const picked = () => screen.getAllByRole("radio").findIndex((r) => (r as HTMLInputElement).checked);
    const before = picked();
    meFn.mockResolvedValue(meWith(now));
    await act(async () => void (await reload()));
    expect(picked()).toBe(1 - before);
    await userEvent.click(screen.getAllByRole("radio")[before]);
    meFn.mockResolvedValue(meWith({ metrika_counter_id: null, webmaster_host_id: null }));
    await act(async () => void (await reload()));
    expect(picked()).toBe(before);
  });
});

describe("отчет #1206: инструкция и выбор говорят об одном счетчике", () => {
  const probe = (counters: Record<string, unknown>) => ({ getProbe: vi.fn().mockResolvedValue({ url: "https://ventprom.example", status: "ok", reason: null, checked_at: null, engine: "wordpress", counters }) });
  const missing = probe({ status: "not_in_html", ids: [] });

  it("два подходящих: ссылка появляется после выбора и меняется вместе с ним", async () => {
    await show(meWith(), "/connect?step=metrika", metrika([counter(), counter({ id: "112", name: "Второй" })]), missing);
    await screen.findByText(/несколько подходящих счетчиков/);
    expect(screen.queryByRole("link", { name: /Как поставить код|Как создать/ })).toBeNull();
    for (const [name, id] of [[/Второй/, "112"], [/Сайт ВентПром/, "111"]] as const) {
      await userEvent.click(screen.getByRole("radio", { name }));
      expect(screen.getByRole("link", { name: "Как поставить код счетчика" }).getAttribute("href")).toContain(`counter=${id}`);
    }
  });

  it("сохраненный номер важнее порядка в списке, занятый не предлагается", async () => {
    await show(meWith({ metrika_counter_id: "112" }), "/connect?step=metrika", metrika([counter({ in_other_project: { name: "Лида" } }), counter({ id: "112", name: "Второй", selected: true })]), missing);
    expect((await screen.findByRole("link", { name: "Как поставить код счетчика" })).getAttribute("href")).toContain("counter=112");
  });

  it.each([
    ["аккаунт пуст", { metrika: { status: "none", items: [] }, webmaster: { status: "none", items: [] } } as DiscoverResponse],
    ["на аккаунте только чужой счетчик", metrika([foreignCounter])],
  ])("на сайте выключенная вставка, %s: создавать счетчик не советуем", async (_name, d) => {
    await show(meWith(), "/connect?step=metrika", d, probe({ status: "found", ids: ["555001"], inactive: ["555001"] }));
    expect(await screen.findByText(/Новый не создавайте/)).toBeTruthy();
    expect(screen.queryByText(/установите его на сайт/)).toBeNull();
    for (const a of screen.queryAllByRole("link")) expect(a.getAttribute("href")).not.toContain("metrika-create-counter");
  });

  it.each([
    ["аккаунт пуст", { metrika: { status: "none", items: [] }, webmaster: { status: "none", items: [] } } as DiscoverResponse],
    ["на аккаунте только чужой счетчик", metrika([foreignCounter])],
  ])("на сайте тег-менеджер, %s: сначала проверить, потом создавать", async (_name, d) => {
    await show(meWith(), "/connect?step=metrika", d, probe({ status: "not_determined", ids: [], unsure: "manager" }));
    expect(await screen.findByText(/Сначала проверьте, не стоит ли на сайте другой счетчик/)).toBeTruthy();
    expect(screen.queryByText(/установите его на сайт/)).toBeNull();
  });

  it("сменили адрес сайта: счетчик и сайт Вебмастера прежнего адреса больше не отправляются", async () => {
    const me = meWith({ metrika_counter_id: "111", webmaster_host_id: "https:ventprom.example:443" });
    const next = counter({ id: "333", name: "Новый сайт", site: "new.example" });
    const api = await show(me, "/connect?step=site&guided=1", metrika([next]), {
      me: vi.fn().mockImplementation(async () => structuredClone(me)),
      probeSite: vi.fn().mockResolvedValue({ url: "https://new.example", status: "ok", reason: null, checked_at: null, engine: "wordpress", counters: { status: "not_in_html", ids: [] } }),
      saveSite: vi.fn().mockImplementation(async (body: Partial<typeof siteBase>) => Object.assign(me.site!, body)),
      discover: vi.fn().mockImplementation(async () => ({ metrika: { status: "ok", items: [next] }, webmaster: { status: "ok", items: [host({ id: "https:new.example:443", url: "https://new.example", verified: false })] } })),
    });
    const field = screen.getByRole("textbox", { name: /Адрес/ });
    await userEvent.clear(field);
    await userEvent.type(field, "new.example");
    await userEvent.click(screen.getByRole("button", { name: /Проверить|Дальше/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Дальше" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenLastCalledWith(expect.objectContaining({ metrika_counter_id: null, webmaster_host_id: null })));
    await userEvent.click(await screen.findByRole("button", { name: "Все верно" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenLastCalledWith(expect.objectContaining({ url: "https://new.example", metrika_counter_id: "333" })));
    expect(api.saveSite.mock.lastCall![0]).not.toHaveProperty("webmaster_host_id"); // сохранен пустой, шаг его не меняет
    // в Вебмастере нового сайта подтвержденного нет: прежний не выбран и не отправляется
    await screen.findByRole("heading", { name: "Яндекс Вебмастер" });
    expect((screen.getByRole("button", { name: "Дальше" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("«Проверить еще раз» перечитывает главную страницу и список счетчиков", async () => {
    const found = { url: "https://ventprom.example", status: "ok", reason: null, checked_at: null, engine: "wordpress", counters: { status: "found", ids: ["111"] } };
    const probeSite = vi.fn().mockResolvedValue(found);
    const discover = vi.fn().mockResolvedValueOnce(metrika([foreignCounter])).mockResolvedValue(metrika([counter()]));
    await show(meWith(), "/connect?step=metrika", metrika([]), { ...missing, probeSite, discover });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить еще раз" }));
    expect(await screen.findByRole("radio", { name: /Сайт ВентПром/ })).toBeTruthy();
    expect(probeSite).toHaveBeenCalledWith("https://ventprom.example");
    expect(discover.mock.calls.length).toBeGreaterThan(1);
    expect(screen.queryByRole("button", { name: "Проверить еще раз" })).toBeNull(); // счетчик найден, проверять больше нечего
  });

  it("проверку ограничили по частоте: старый ответ за новый не выдаем, список счетчиков все равно перечитан", async () => {
    const getProbe = vi.fn().mockResolvedValue(await missing.getProbe());
    const discover = vi.fn().mockResolvedValueOnce(metrika([foreignCounter])).mockResolvedValue(metrika([counter()]));
    await show(meWith(), "/connect?step=metrika", metrika([]), { getProbe, discover, probeSite: vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429)) });
    const button = await screen.findByRole("button", { name: "Проверить еще раз" });
    const before = getProbe.mock.calls.length;
    await userEvent.click(button);
    expect(await screen.findByText(/раз в полминуты/)).toBeTruthy();
    expect(getProbe.mock.calls.length).toBe(before);
    expect(await screen.findByRole("radio", { name: /Сайт ВентПром/ })).toBeTruthy();
    expect((screen.getByRole("button", { name: "Проверить еще раз" }) as HTMLButtonElement).disabled).toBe(false);
  });
});

describe("счетчик и сайт ведет «Настройка сайта» (№1206)", () => {
  const linked: Me = { ...meWith(), connections: [{ provider: "yandex", status: "connected", scopes: ["metrika:write", "webmaster:verify"], updated_at: null, delegated: true }] };
  const setup = (code: string | null, over: object = {}) => ({
    site: siteBase.url, host: "ventprom.example", status: "active", busy: false, held: false, yandex: true, channel: "tilda",
    consent: { at: null, version: "1", actions: ["counter_create", "webmaster_add"], source: "owner" }, offer: { version: "1", actions: [] }, steps: {}, values: {}, journal: [],
    needs: code ? [{ code, reason: null, counters: [], url: null, connected: false, link: true }] : [], ...over,
  });
  const empty: DiscoverResponse = { metrika: { status: "none", items: [] }, webmaster: { status: "none", items: [] } };
  const withSetup = (path: string, code: string | null, d = empty, me = linked) => show(me, path, d, { getSiteSetup: vi.fn().mockResolvedValue(setup(code)), sitePluginUrl: () => "#" });

  it("«Метрика»: вместо «как создать счетчик» шаг настройки, «Дальше» не ставит пропуск", async () => {
    await withSetup("/connect?step=metrika&guided=1", "check_account");
    expect(await screen.findByText(/Счетчик найдем или создадим сами\. Подтвердите, что доступ дал клиент/)).toBeTruthy();
    expect(screen.queryByText(/Как создать и поставить/i)).toBeNull();
    expect(screen.getByRole("link", { name: "Что сделать" }).getAttribute("href")).toBe("/connect#site-setup");
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    expect(await screen.findByText(/Сайт добавим в Вебмастер сами/)).toBeTruthy();
    expect(window.localStorage.getItem("echo.connections.skipped.v1:c") ?? "[]").toBe("[]");
    expect(screen.queryByText(/Как добавить сайт/)).toBeNull();
  });

  const own: Me = { ...linked, connections: [{ ...linked.connections[0], delegated: false }] };
  const off = (over: object = {}) => setup(null, { status: "off", consent: null, offer: { version: "1", actions: [{ code: "counter_create", text: "" }, { code: "webmaster_add", text: "" }] }, ...over });

  const clean = { url: siteBase.url, status: "ok", reason: null, checked_at: null, engine: "tilda", counters: { status: "not_in_html", ids: [] } };
  const start = (path: string, over: Record<string, unknown> = {}, d = empty, m = own) => show(m, path, d, { getSiteSetup: vi.fn().mockResolvedValue(off()), getProbe: vi.fn().mockResolvedValue(clean), sitePluginUrl: () => "#", ...over });

  it("настройка не запущена: мастер не посылает создавать счетчик руками, а на последнем шаге дает «Настроить сайт»", async () => {
    await start("/connect?step=metrika&guided=1");
    expect(await screen.findByText(/Создавать его самому не нужно: на последнем шаге нажмите «Настроить сайт» и дайте разрешение, остальное сделаем мы\. Сейчас от вас ничего не нужно/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    expect(await screen.findByText(/Этого сайта в Вебмастере нет\. Добавлять его самому не нужно/)).toBeTruthy();
    expect(screen.queryByText(/Как добавить сайт/)).toBeNull();
    expect(window.localStorage.getItem("echo.connections.skipped.v1:c") ?? "[]").toBe("[]");
    cleanup();
    await start("/connect?step=done&guided=1");
    expect((await screen.findByRole("link", { name: "Настроить сайт" })).getAttribute("href")).toBe("/connect#site-setup");
    expect(await screen.findByText(/^Метрика и Вебмастер: нажмите «Настроить сайт» и дайте разрешение\. Что сможем, подключим сами, а если понадобится ваш шаг/)).toBeTruthy();
  });

  it("настройка не запущена, шаг открыт отдельно: кнопка ведет к ней", async () => {
    await start("/connect?step=metrika");
    expect((await screen.findByRole("link", { name: "Настроить сайт" })).getAttribute("href")).toBe("/connect#site-setup");
  });

  const busy = metrika([counter({ in_other_project: { name: "Лида" } })]);
  const many = metrika(Array.from({ length: 100 }, (_, i) => counter({ id: String(5000 + i), name: "Другой", site: "other.example", suggested: false, fits: false })));
  it.each([
    ["чужой счетчик на сайте", { getProbe: vi.fn().mockResolvedValue({ ...clean, counters: { status: "found", ids: ["99900001"] } }) }, empty, own],
    ["сайт не прочитан", { getProbe: vi.fn().mockResolvedValue({ ...clean, status: "unreachable", reason: "Сайт не ответил" }) }, empty, own],
    ["счетчик занят другим проектом", {}, busy, own],
    ["список счетчиков неполный", {}, many, own],
    ["доступ по ссылке клиента", {}, empty, linked],
    ["создание счетчика не предложено", { getSiteSetup: vi.fn().mockResolvedValue(off({ offer: { version: "1", actions: [] } })) }, empty, own],
    ["ответ настройки о другом сайте", { getSiteSetup: vi.fn().mockResolvedValue(off({ site: "https://other.example" })) }, empty, own],
    ["настройка закончена", { getSiteSetup: vi.fn().mockResolvedValue(off({ status: "done" })) }, empty, own],
    ["обслуживание остановлено", { getSiteSetup: vi.fn().mockResolvedValue(off({ held: true })) }, empty, own],
  ])("%s: новый счетчик не предлагаем, действуют прежние слова", async (_name, over, d, m) => {
    await start("/connect?step=metrika", over, d, m);
    await screen.findByRole("button", { name: "Пропустить, подключу позже" });
    await waitFor(() => expect(screen.queryByLabelText(/Ищем счетчики|Проверяем ход/)).toBeNull());
    expect(document.body.textContent).not.toContain("Создавать его самому не нужно");
    expect(screen.queryByRole("link", { name: "Настроить сайт" })).toBeNull();
  });

  it.each([["занят другим проектом", busy], ["в неполном списке", many]])("последний шаг, счетчик %s: сделать все за человека не обещаем", async (_name, d) => {
    await start("/connect?step=done&guided=1", {}, d);
    expect(await screen.findByText(/^Метрика и Вебмастер: нажмите «Настроить сайт».*если понадобится ваш шаг, напишем какой\.$/)).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/руками не нужно|остальное сделаем мы/);
  });

  it("последний шаг: счетчик и сайт уже выбраны, «Настроить сайт» не предлагаем", async () => {
    await start("/connect?step=done&guided=1", {}, empty, { ...own, site: { ...own.site!, metrika_counter_id: "111", webmaster_host_id: "https:ventprom.example:443" } });
    await screen.findByRole("heading", { name: "Подключение сохранено" });
    await waitFor(() => expect(document.body.textContent).not.toContain("Проверяем ход"));
    expect(screen.queryByRole("link", { name: "Настроить сайт" })).toBeNull();
  });

  it("последний шаг: чужой счетчик на сайте, обещаем только Вебмастер", async () => {
    await start("/connect?step=done&guided=1", { getProbe: vi.fn().mockResolvedValue({ ...clean, counters: { status: "found", ids: ["99900001"] } }) });
    expect(await screen.findByText(/^Вебмастер: нажмите «Настроить сайт»/)).toBeTruthy();
  });

  it("Яндекс проверяет права, а список уже «подтвержден»: рядом не стоят, пока настройка идет или загружается (№1206, замечание 56)", async () => {
    const m = { ...linked, site: { ...linked.site!, webmaster_host_id: "https:ventprom.example:443", webmaster_rights: "checking" as const } };
    const verified: DiscoverResponse = { ...empty, webmaster: { status: "ok", items: [{ id: "https:ventprom.example:443", url: "https://ventprom.example", verified: true, suggested: true, fits: true, selected: true }] } };
    const seen = async (over: Partial<Api>) => {
      const { unmount } = await show(m, "/connect?step=webmaster", verified, { sitePluginUrl: () => "#", ...over }).then(() => ({ unmount: cleanup }));
      await screen.findByText("Сайты в Вебмастере");
      await act(() => new Promise((r) => setTimeout(r, 50)));
      const text = document.body.textContent!;
      unmount();
      return [text.includes("подтвержден."), /Яндекс (еще )?проверяет/.test(text), text.includes("Что сделать")];
    };
    expect(await seen({ getSiteSetup: vi.fn().mockResolvedValue(setup(null)) })).toEqual([true, false, false]);
    expect((await seen({ getSiteSetup: vi.fn(() => new Promise<never>(() => undefined)) }))[1]).toBe(false);
    expect((await seen({ getSiteSetup: vi.fn().mockResolvedValue(setup("check_account")) }))[2]).toBe(true);
  });

  it("сайт не читается: ручной путь остается", async () => {
    await withSetup("/connect?step=metrika", "site_closed");
    expect(await screen.findByRole("link", { name: "как создать и поставить счетчик самому" })).toBeTruthy();
  });

  it("сайт не читается: «Ниже счетчики» без списка ниже не пишем; «Что сделать» снимает пропуск", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c", '["metrika"]');
    await withSetup("/connect?step=metrika&guided=1", "site_closed");
    await screen.findByRole("link", { name: "Что сделать" });
    expect(document.body.textContent).not.toContain("Ниже счетчики");
    await userEvent.click(screen.getByRole("link", { name: "Что сделать" }));
    expect(window.localStorage.getItem("echo.connections.skipped.v1:c")).toBe("[]");
  });

  it.each([
    [{ status: "found", ids: ["99900001"] }, /Нашли на вашем сайте счетчик/],
    [{ status: "not_determined", ids: [], unsure: "number" }, /Второй счетчик не ставьте/],
  ])("на сайте чужой счетчик или непонятный код %#: создать новый не обещаем, шаг настройки называем", async (counters, said) => {
    const probe = { url: siteBase.url, status: "ok", reason: null, checked_at: null, engine: "tilda", counters };
    await show(linked, "/connect?step=metrika", empty, { getSiteSetup: vi.fn().mockResolvedValue(setup("check_account")), getProbe: vi.fn().mockResolvedValue(probe) });
    expect(await screen.findByText(said)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Что сделать" })).toBeTruthy();
    expect(document.body.textContent).toContain("Подтвердите, что доступ дал клиент");
    expect(document.body.textContent).not.toContain("создадим сами");
  });

  it("пока ответ настройки идет, инструкция «создайте сами» не мелькает", async () => {
    await show(linked, "/connect?step=metrika", empty, { getSiteSetup: vi.fn(() => new Promise(() => undefined)) });
    expect(await screen.findByLabelText("Проверяем ход настройки сайта")).toBeTruthy();
    expect(screen.queryByRole("link", { name: /создать и поставить счетчик/i })).toBeNull();
  });

  it("подходящий счетчик в аккаунте есть: выбор остается; ответа настройки нет: прежняя инструкция", async () => {
    await withSetup("/connect?step=metrika", "check_account", metrika([counter()]));
    expect(await screen.findByRole("button", { name: "Все верно" })).toBeTruthy();
    expect(screen.queryByText(/создадим сами/)).toBeNull();
  });

  it("настройка не ответила: прежняя инструкция", async () => {
    await show(linked, "/connect?step=metrika", empty, { getSiteSetup: vi.fn().mockRejectedValue(new Error("сбой")) });
    expect((await screen.findAllByRole("link", { name: /создать и поставить счетчик/i })).length).toBe(1);
    expect(screen.getByRole("button", { name: /Пропустить/ })).toBeTruthy();
  });

  it("сайт уже добавили мы, а список аккаунта еще прежний: не пишем, что сайтов нет", async () => {
    const me = { ...linked, site: { ...linked.site!, webmaster_host_id: "https:ventprom.example:443", webmaster_rights: "needs_confirm" as const, webmaster_by_setup: true } };
    await withSetup("/connect?step=webmaster", "install_code", empty, me);
    expect(await screen.findByText(/Ждет код на сайте: права подтвердим сами/)).toBeTruthy();
    await waitFor(() => expect(screen.getByRole("link", { name: "Что сделать" })).toBeTruthy());
    expect(screen.queryByText(/сайтов нет/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Сохранить" })).toBeNull();
  });

  it("итог мастера и шаг «Сайт» говорят словами настройки, а не «Нет доступа» и «Выберите счетчик»", async () => {
    const me = { ...linked, site: { ...linked.site!, webmaster_host_id: "https:ventprom.example:443", webmaster_rights: "needs_confirm" as const } };
    await withSetup("/connect?step=done&guided=1", "site_closed", empty, me);
    expect(await screen.findByText(/Вебмастер: сайт есть в Вебмастере, осталось подтвердить/)).toBeTruthy();
    expect(document.body.textContent).toContain("Метрика: счетчик найдем или создадим сами");
    expect(document.body.textContent).not.toContain("Нет доступа");
    cleanup();
    const probe = { url: siteBase.url, status: "ok", reason: null, checked_at: null, engine: "tilda", counters: { status: "not_in_html", ids: [] }, ga4: { status: "not_in_html", ids: [] } };
    await show(me, "/connect?step=site&guided=1", empty, { getSiteSetup: vi.fn().mockResolvedValue(setup("site_closed")), getProbe: vi.fn().mockResolvedValue(probe) });
    expect(await screen.findByText(/Сайт не открылся для проверки\. Что сделать, написано в «Подключениях»/)).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/Нет доступа к данным|Выберите счетчик на шаге|его нужно создать/);
  });

  it("Вебмастер пропущен, а сайт туда добавили мы: итог мастера и шаг «Сайт» его не просят, как и «Подключения»", async () => {
    const me = { ...linked, site: { ...linked.site!, webmaster_host_id: "https:ventprom.example:443", webmaster_rights: "needs_confirm" as const, metrika_counter_id: "11" } };
    setSkipped(me.client.id, "webmaster", true);
    await withSetup("/connect?step=done&guided=1", "install_code", empty, me);
    expect(await screen.findByText(/Вебмастер: пропущен, можно подключить позже/)).toBeTruthy();
    const probe = { url: siteBase.url, status: "ok", reason: null, engine: "tilda", counters: { status: "not_in_html", ids: [] }, ga4: { status: "not_in_html", ids: [] } } as unknown as SiteProbe;
    const leads = setupLeads(me, { status: "ready", data: setup("install_code") as unknown as SiteSetup });
    expect(accessSteps(probe, me, new Set(["webmaster"]), leads).join(" ")).not.toMatch(/Вебмастер/);
    expect(accessSteps(probe, me, new Set(), leads).join(" ")).toMatch(/код/i);
    setSkipped(me.client.id, "webmaster", false);
  });

  it("сайт в Вебмастере добавлен и не подтвержден: одна плашка настройки вместо «нет доступа к данным»", async () => {
    const me = { ...linked, site: { ...linked.site!, webmaster_host_id: "https:ventprom.example:443", webmaster_rights: "needs_confirm" as const } };
    await withSetup("/connect?step=webmaster", "site_closed", webmaster([host({ verified: false, selected: true })]), me);
    expect(await screen.findByText(/Сайт есть в Вебмастере, осталось подтвердить/)).toBeTruthy();
    expect(screen.queryByText(/Яндекс не дал их прочитать/)).toBeNull();
  });
});
