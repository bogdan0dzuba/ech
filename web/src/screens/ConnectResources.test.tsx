// Шаги «Метрика» и «Вебмастер»: только подходящие ресурсы, единственный предвыбран, чужое скрыто и не выбирается (Issue #494).
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError } from "../api/types";
import type { Api, DiscoverResponse, MetrikaCounter, Me, WebmasterHost } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Connect from "./Connect";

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

function Ready() {
  const { state } = useSession();
  if (state.status !== "ready") return null;
  return <Connect />;
}
async function show(me: Me, path: string, d: DiscoverResponse, over: Record<string, unknown> = {}) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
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
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith({ url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: "111", webmaster_host_id: null }));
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
