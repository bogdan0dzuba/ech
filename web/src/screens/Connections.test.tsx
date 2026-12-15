import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Connection, DiscoverResponse, Me, SiteInput } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Connect from "./Connect";

const ya: Connection = { provider: "yandex", status: "connected", scopes: [], updated_at: null };
const baseMe: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [ya],
  site: null,
};
const discover: DiscoverResponse = {
  metrika: { status: "ok", items: [{ id: "111", name: "Сайт ВентПром", site: "ventprom.example", suggested: true, fits: true, in_other_project: null, selected: false }] },
  webmaster: { status: "ok", items: [{ id: "https:ventprom.example:443", url: "https://ventprom.example", verified: true, suggested: true, fits: true, selected: false }] },
};

function Where() {
  const loc = useLocation();
  return <span data-testid="where">{loc.pathname + loc.search}</span>;
}
function Ready() {
  const { state } = useSession();
  if (state.status !== "ready") return null;
  return (
    <>
      <Where />
      <Connect />
    </>
  );
}

/** Сервер в тесте хранит сайт: сохранение меняет ответ /api/me, как на настоящем сервере. */
async function show(initial: Me, path = "/connect", over: Record<string, unknown> = {}) {
  let current = initial;
  const api = {
    me: vi.fn(async () => current),
    saveSite: vi.fn(async (input: SiteInput) => {
      current = { ...current, site: { url: input.url, engine: input.engine, metrika_counter_id: input.metrika_counter_id, webmaster_host_id: input.webmaster_host_id } };
      return current.site!;
    }),
    probeSite: vi.fn().mockRejectedValue(new Error("нет пробы")),
    getProbe: vi.fn().mockResolvedValue(null),
    discover: vi.fn().mockResolvedValue(discover),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
    getBlog: vi.fn().mockResolvedValue({ configured: false, state: "not_configured", host: null }),
    startConnect: vi.fn().mockResolvedValue("https://oauth.yandex.ru/authorize?c=1"),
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
  return api;
}
const card = (id: string) => document.querySelector(`[data-service="${id}"]`) as HTMLElement;
const where = () => screen.getByTestId("where").textContent;

describe("экран «Подключения»", () => {
  beforeEach(() => window.localStorage.clear());

  it("открывается экран со всеми карточками, а не мастер; Google нет", async () => {
    await show(baseMe);
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    for (const t of ["Сайт и движок", "Яндекс Метрика", "Яндекс Вебмастер", "Доступ к сайту для публикации"]) expect(screen.getByRole("heading", { name: t })).toBeTruthy();
    expect(screen.queryByText("Ваш сайт")).toBeNull();
    expect(screen.queryByText(/Google/)).toBeNull();
    expect(screen.getByRole("link", { name: "Пройти по шагам" })).toBeTruthy();
  });

  it("без сайта: ни одной формы адреса, в карточках «Нужен адрес сайта» и кнопка; форма раскрывается в одной карточке за раз", async () => {
    const api = await show(baseMe);
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(screen.queryAllByLabelText("Адрес сайта")).toHaveLength(0);
    for (const id of ["metrika", "webmaster", "access", "blog"]) {
      expect(within(card(id)).getByText(/сайт/, { selector: "p.small:not(.muted)" })).toBeTruthy(); // что нужно, сказано в строке состояния
      expect(within(card(id)).getByRole("button", { name: "Указать сайт здесь" })).toBeTruthy();
    }
    // остальные карточки доступны, экран не заблокирован
    expect(within(card("site")).getByRole("link", { name: "Указать сайт" })).toBeTruthy();
    expect(within(card("webmaster")).getByRole("button", { name: "Пропустить" })).toBeTruthy();
    const m = within(card("metrika"));
    await userEvent.click(m.getByRole("button", { name: "Указать сайт здесь" }));
    expect(screen.getAllByLabelText("Адрес сайта")).toHaveLength(1);
    expect(document.activeElement).toBe(m.getByLabelText("Адрес сайта"));
    // открыли в другой карточке: форма переезжает, а не размножается
    await userEvent.click(within(card("webmaster")).getByRole("button", { name: "Указать сайт здесь" }));
    expect(screen.getAllByLabelText("Адрес сайта")).toHaveLength(1);
    expect(within(card("webmaster")).getByLabelText("Адрес сайта")).toBeTruthy();
    await userEvent.type(within(card("webmaster")).getByLabelText("Адрес сайта"), "ventprom.example");
    await userEvent.click(within(card("webmaster")).getByRole("button", { name: "Сохранить сайт" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith({ url: "https://ventprom.example", engine: "unknown", metrika_counter_id: null, webmaster_host_id: null }));
    await waitFor(() => expect(within(card("site")).getByText("Подключено")).toBeTruthy());
    expect(screen.queryAllByLabelText("Адрес сайта")).toHaveLength(0);
    // после сохранения фокус на заголовке карточки сайта, а не на body
    await waitFor(() => expect(document.activeElement).toBe(within(card("site")).getByRole("heading", { name: "Сайт и движок" })));
  });

  it("пропуск: карточка «Пропущено», это не ошибка, остальные не блокируются, пометка переживает перезагрузку", async () => {
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await userEvent.click(within(card("metrika")).getByRole("button", { name: "Пропустить" }));
    expect(within(card("metrika")).getByText("Пропущено")).toBeTruthy();
    expect(within(card("metrika")).getByText(/Пропущено, можно подключить позже/)).toBeTruthy();
    expect(document.querySelector('[role="alert"]')).toBeNull();
    expect(within(card("webmaster")).getByRole("link", { name: "Продолжить" })).toBeTruthy();
    expect(screen.getByText(/пропущено: 1/)).toBeTruthy();
    expect(JSON.parse(window.localStorage.getItem("echo.connections.skipped.v1:c1")!)).toEqual(["metrika"]);
    // вернуться: «Не пропускать» снимает пометку, «Подключить» открывает шаг
    await userEvent.click(within(card("metrika")).getByRole("button", { name: "Не пропускать" }));
    expect(within(card("metrika")).queryByText("Пропущено")).toBeNull();
    expect(window.localStorage.getItem("echo.connections.skipped.v1:c1")).toBe("[]");
  });

  it("пропущенный сервис открывается напрямую и подключается", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["metrika"]');
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await userEvent.click(within(card("metrika")).getByRole("link", { name: "Подключить" }));
    await screen.findByRole("heading", { name: "Яндекс Метрика" });
    expect(where()).toBe("/connect?step=metrika");
  });

  it("порядок любой: Вебмастер подключается раньше Метрики, потом экран показывает оба состояния", async () => {
    const api = await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } }, "/connect?step=webmaster");
    await screen.findByRole("heading", { name: "Яндекс Вебмастер" });
    expect(screen.queryByRole("list", { name: "Шаги подключения" })).toBeNull(); // вне помощника полосы шагов нет
    await waitFor(() => expect((screen.getByRole("radio", { name: /ventprom\.example/ }) as HTMLInputElement).checked).toBe(true));
    await userEvent.click(screen.getByRole("button", { name: "Все верно" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith({ url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: "https:ventprom.example:443" }));
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(where()).toBe("/connect");
    expect(within(card("webmaster")).getByText("Подключено")).toBeTruthy();
    expect(within(card("metrika")).getByText("В процессе")).toBeTruthy();
  });

  it("Метрика: пропуск на шаге возвращает на экран, а не ведет дальше по цепочке", async () => {
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } }, "/connect?step=metrika");
    await screen.findByRole("heading", { name: "Яндекс Метрика" });
    await userEvent.click(screen.getByRole("button", { name: "Пропустить, подключу позже" }));
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(where()).toBe("/connect");
    expect(within(card("metrika")).getByText("Пропущено")).toBeTruthy();
  });

  it("шаг без сайта не блокирует: сайт вводится на месте и шаг открывается", async () => {
    const api = await show(baseMe, "/connect?step=webmaster");
    await screen.findByRole("heading", { name: "Яндекс Вебмастер" });
    await userEvent.type(screen.getByLabelText("Адрес сайта"), "ventprom.example");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить сайт" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalled());
    await waitFor(() => expect(api.discover).toHaveBeenCalled());
    await screen.findByText("Сайты в Вебмастере");
  });

  it("отключение Метрики: подтверждение, сохраняется только сброс счетчика, Вебмастер и Яндекс не тронуты", async () => {
    const api = await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: "111", webmaster_host_id: "h" } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await userEvent.click(within(card("metrika")).getByRole("button", { name: "Отключить" }));
    expect(api.saveSite).not.toHaveBeenCalled();
    expect(within(card("metrika")).getByText(/Доступ к Яндексу остается/)).toBeTruthy();
    await userEvent.click(within(card("metrika")).getByRole("button", { name: "Да, отключить" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith({ url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: "h" }));
    await waitFor(() => expect(within(card("metrika")).getByText("В процессе")).toBeTruthy());
    expect(within(card("webmaster")).getByText("Подключено")).toBeTruthy();
  });

  it("Яндекс не подключен: на экране кнопка подключения, у карточек пояснение, вход по почте получает подсказку", async () => {
    const api = await show({ ...baseMe, connections: [], user: { ...baseMe.user, yandex_login: null, yandex_linked: false, email: "ivan@example.ru" }, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(screen.getAllByText(/войдите в Яндекс ID на следующем шаге/).length).toBeGreaterThan(0);
    expect(within(card("metrika")).getByText("Не подключено")).toBeTruthy();
    expect(within(card("yandex")).getByRole("button", { name: "Подключить Яндекс" })).toBeTruthy();
    expect(api.discover).not.toHaveBeenCalled();
  });

  it("сбой ответа о блоге это «нет данных» только у блога, остальное работает", async () => {
    await show({ ...baseMe, site: { url: "https://x.example", engine: "tilda", metrika_counter_id: null, webmaster_host_id: null } }, "/connect", { getBlog: vi.fn().mockRejectedValue(new Error("500")) });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await waitFor(() => expect(within(card("blog")).getByText("Нет данных")).toBeTruthy());
    expect(within(card("metrika")).getByText("В процессе")).toBeTruthy();
  });

  it("не владелец видит только пояснение, без форм и кнопок", async () => {
    await show({ ...baseMe, membership_role: "member" });
    await screen.findByText(/настраивает владелец вашего клиента/);
    expect(screen.queryByLabelText("Адрес сайта")).toBeNull();
    expect(screen.queryByRole("button", { name: "Пропустить" })).toBeNull();
  });

  it("«Пройти по шагам» ведет на первый нужный шаг помощника, где полоса шагов кликается в любом порядке", async () => {
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await userEvent.click(screen.getByRole("link", { name: "Пройти по шагам" }));
    await screen.findByRole("heading", { name: "Яндекс Метрика" });
    expect(where()).toBe("/connect?step=metrika&guided=1");
    const bar = screen.getByRole("list", { name: "Шаги подключения" });
    await userEvent.click(within(bar).getByRole("button", { name: /Доступ/ }));
    await screen.findByRole("heading", { name: "Доступ к сайту для публикации" });
    expect(where()).toBe("/connect?step=access&guided=1");
    await userEvent.click(within(screen.getByRole("list", { name: "Шаги подключения" })).getByRole("button", { name: /Вебмастер/ }));
    await screen.findByRole("heading", { name: "Яндекс Вебмастер" });
  });

  it("помощник: «Дальше» ведет по шагам, а пропущенный шаг в полосе помечен", async () => {
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } }, "/connect?step=metrika&guided=1");
    await screen.findByRole("heading", { name: "Яндекс Метрика" });
    await userEvent.click(screen.getByRole("button", { name: "Пропустить, подключу позже" }));
    await screen.findByRole("heading", { name: "Яндекс Вебмастер" });
    expect(where()).toBe("/connect?step=webmaster&guided=1");
    expect(screen.getByRole("button", { name: "Метрика, пропущено" })).toBeTruthy();
  });

  it("фокус не теряется: после «Пропустить» на «Не пропускать» и обратно, объявляется через уведомление", async () => {
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    const m = within(card("metrika"));
    await userEvent.click(m.getByRole("button", { name: "Пропустить" }));
    expect(document.activeElement).toBe(m.getByRole("button", { name: "Не пропускать" }));
    await userEvent.click(m.getByRole("button", { name: "Не пропускать" }));
    expect(document.activeElement).toBe(m.getByRole("button", { name: "Пропустить" }));
  });

  it("фокус при отключении: на «Да, отключить», при отмене назад на «Отключить», после отключения на заголовок", async () => {
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: "111", webmaster_host_id: null } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    const m = within(card("metrika"));
    await userEvent.click(m.getByRole("button", { name: "Отключить" }));
    expect(document.activeElement).toBe(m.getByRole("button", { name: "Да, отключить" }));
    await userEvent.click(m.getByRole("button", { name: "Отмена" }));
    expect(document.activeElement).toBe(m.getByRole("button", { name: "Отключить" }));
    await userEvent.click(m.getByRole("button", { name: "Отключить" }));
    await userEvent.click(m.getByRole("button", { name: "Да, отключить" }));
    await waitFor(() => expect(document.activeElement).toBe(m.getByRole("heading", { name: "Яндекс Метрика" })));
  });

  it("«нужно действие»: «Отключить» нет, исправление одно", async () => {
    await show({ ...baseMe, connections: [{ ...ya, status: "action_required" }], site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: "111", webmaster_host_id: null } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    expect(within(card("metrika")).getByText("Нужно действие")).toBeTruthy();
    expect(within(card("metrika")).queryByRole("button", { name: "Отключить" })).toBeNull();
    expect(within(card("metrika")).queryByRole("button", { name: "Подключить Яндекс" })).toBeNull();
    expect(within(card("metrika")).getByRole("link", { name: "Исправить" })).toBeTruthy();
  });

  it("отключение само снимает устаревшую пометку «пропущено» (счетчик выбрали в другом браузере)", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["metrika"]');
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: "111", webmaster_host_id: null } });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    const m = within(card("metrika"));
    await userEvent.click(m.getByRole("button", { name: "Отключить" }));
    await userEvent.click(m.getByRole("button", { name: "Да, отключить" }));
    await waitFor(() => expect(m.getByText("В процессе")).toBeTruthy());
    expect(m.queryByText("Пропущено")).toBeNull();
    expect(window.localStorage.getItem("echo.connections.skipped.v1:c1")).toBe("[]");
  });

  it("сбой ответа о доступе WordPress: «нет данных» и кнопка «Повторить», повтор запрашивает снова", async () => {
    const getWordPressAccess = vi.fn().mockRejectedValueOnce(new Error("500")).mockResolvedValue({ status: "connected" });
    await show({ ...baseMe, site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null } }, "/connect", { getWordPressAccess });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await waitFor(() => expect(within(card("access")).getByText("Нет данных")).toBeTruthy());
    await userEvent.click(within(card("access")).getByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(within(card("access")).getByText("Подключено")).toBeTruthy());
    expect(getWordPressAccess).toHaveBeenCalledTimes(2);
    expect(within(card("access")).queryByRole("button", { name: "Повторить" })).toBeNull();
  });

  it("сбой ответа о блоге: тоже есть «Повторить»", async () => {
    const getBlog = vi.fn().mockRejectedValueOnce(new Error("500")).mockResolvedValue({ configured: false, state: "not_configured", host: null });
    await show({ ...baseMe, site: { url: "https://x.example", engine: "tilda", metrika_counter_id: null, webmaster_host_id: null } }, "/connect", { getBlog });
    await screen.findByRole("heading", { name: "Подключения", level: 1 });
    await userEvent.click(await within(card("blog")).findByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(within(card("blog")).getByText("Не подключено")).toBeTruthy());
  });
});
