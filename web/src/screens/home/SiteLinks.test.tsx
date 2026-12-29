import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { ApiRequestError } from "../../api/types";
import type { Api, Me, SiteConnection } from "../../api/types";
import { SessionProvider, useSession } from "../../auth/session";
import { SiteLinks } from "./SiteLinks";

const link = (key: SiteConnection["key"], state: SiteConnection["state"], more: Partial<SiteConnection> = {}): SiteConnection =>
  ({ key, state, name: null, kind: null, checked_at: null, checked: null, note: null, optional: false, url: null, autopost: null, ...more });
const person: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "v" }, platform_role: "client", membership_role: "owner", admin_sections: [], connections: [],
  site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null, blog_place: null },
};
const ready = [link("metrika", "on", { name: "11" }), link("site", "on", { kind: "wordpress", url: "https://ventprom.example/blog/" }),
  link("telegram", "on", { name: "Новости", url: "https://t.me/ventprom", autopost: true }), link("vk", "on", { name: "Окна", url: "https://vk.com/club7", autopost: true }), link("notify", "on", { name: "Сводки" })];

function Ready() {
  return useSession().state.status === "ready" ? <SiteLinks /> : null;
}
function show(siteConnections: ReturnType<typeof vi.fn>, me: Partial<Me> = {}) {
  render(
    <ApiProvider api={{ me: vi.fn().mockResolvedValue({ ...person, ...me }), siteConnections } as unknown as Api}>
      <SessionProvider><MemoryRouter><Routes><Route path="/" element={<Ready />} /><Route path="/notifications" element={<p>экран уведомлений</p>} /></Routes></MemoryRouter></SessionProvider>
    </ApiProvider>,
  );
}

describe("куда выходят статьи на обзоре сайта", () => {
  it("все подключено: ссылки на блог, канал и сообщество", async () => {
    const load = vi.fn().mockResolvedValue(ready);
    show(load);
    expect(await screen.findByText("Все подключено")).toBeTruthy();
    expect(load).toHaveBeenCalledWith("c1");
    expect(screen.getAllByRole("link").map((a) => [a.textContent, a.getAttribute("href"), a.getAttribute("rel")])).toEqual([
      ["ventprom.example/blog", "https://ventprom.example/blog/", "noreferrer"], ["Новости", "https://t.me/ventprom", "noreferrer"], ["Окна", "https://vk.com/club7", "noreferrer"]]);
    expect(screen.queryByText("Яндекс Метрика")).toBeNull(); // аналитика на обзоре не повторяется
    await userEvent.click(screen.getByRole("button", { name: "Открыть: Уведомления в Telegram" }));
    expect(await screen.findByText("экран уведомлений")).toBeTruthy();
  });

  it("Дзен: ссылка на канал и «Адрес указан», а не «Подключено»", async () => {
    show(vi.fn().mockResolvedValue([...ready, link("dzen", "on", { name: "dzen.ru/okna", url: "https://dzen.ru/okna" })]));
    const row = (await screen.findByText("Дзен")).closest("li")!;
    expect(row.querySelector(".badge")!.textContent).toBe("Адрес указан");
    expect(row.querySelector("a")!.getAttribute("href")).toBe("https://dzen.ru/okna");
  });

  it.each([
    ["dzen_tag", "метатег стоит на сайте, нажмите «Проверить» в Студии Дзена"],
    ["dzen_ready", "лента готова, можно подать заявку"],
    ["dzen_down", "лента на сайте не открывается больше суток"],
  ] as const)("Дзен: видно, что нужно от клиента (%s)", async (note, text) => {
    show(vi.fn().mockResolvedValue([...ready, link("dzen", "act", { name: "dzen.ru/okna", url: "https://dzen.ru/okna", note })]));
    const row = (await screen.findByText("Дзен")).closest("li")!;
    expect(row.querySelector(".badge")!.textContent).toBe("Нужно действие");
    expect(row.textContent).toContain(text);
  });

  it("клиент без сообщества видит, что его можно подключить", async () => {
    show(vi.fn().mockResolvedValue(ready.map((c) => (c.key === "vk" ? link("vk", "off") : c))));
    const row = (await screen.findByText("Сообщество ВКонтакте")).closest("li")!;
    expect(row.textContent).toContain("Подключить");
    expect(screen.queryByText("Все подключено")).toBeNull();
  });

  it("видно, чего не хватает и что анонсы в канал выключены", async () => {
    show(vi.fn().mockResolvedValue([link("metrika", "off"), link("telegram", "on", { name: "Новости", autopost: false }), link("vk", "on", { name: "Окна", url: "https://vk.com/club7", autopost: true }), link("notify", "off", { optional: true })]));
    const row = (await screen.findByText("Telegram-канал")).closest("li")!;
    expect(row.textContent).toBe("!Telegram-каналНовостиНа паузеОткрыть");
    expect(row.querySelector("a")).toBeNull(); // у закрытого канала адреса для всех нет
    expect(screen.getByRole("link", { name: /Окна/ })).toBeTruthy(); // подключенное сообщество клиент видит
    expect(screen.queryByText("Все подключено")).toBeNull();
  });

  it.each([["метрика не подключена", link("metrika", "off")], ["анонсы выключены", link("telegram", "on", { name: "Новости", autopost: false })],
    ["статьи ставит человек", link("site", "on", { kind: "manual", url: "https://ventprom.example/blog/" })],
    ["чат молчит", link("notify", "act", { name: "Сводки", note: "silent" })]])("%s: «Все подключено» не пишем", async (_name, row) => {
    show(vi.fn().mockResolvedValue([...ready.filter((c) => c.key !== row.key), row]));
    await screen.findByRole("link", { name: /ventprom\.example\/blog/ });
    expect(screen.queryByText("Все подключено")).toBeNull();
  });

  it("ручная публикация и молчащий чат не выдаются за работающие, кириллица читается", async () => {
    show(vi.fn().mockResolvedValue([link("site", "on", { kind: "manual", url: "https://xn--80atjc.xn--p1ai/%D0%B1%D0%BB%D0%BE%D0%B3/" }), link("notify", "act", { name: "Сводки", note: "silent" })]));
    expect((await screen.findByText("Публикация статей")).closest("li")!.textContent).toBe("Публикация статейокна.рф/блог, статьи ставит человекНастроеноОткрыть");
    expect(screen.getByText("Уведомления в Telegram").closest("li")!.textContent).toBe("!Уведомления в TelegramСводки, сообщения не приходятНужно действиеИсправить");
  });

  it("ни одной площадки: раздела нет; первая же, даже с неполадкой, его открывает (Issue #1206)", async () => {
    const load = vi.fn().mockResolvedValue([link("metrika", "on"), link("site", "off"), link("telegram", "off"), link("notify", "on", { name: "Сводки" })]);
    show(load);
    await waitFor(() => expect(load).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText("Куда выходят статьи")).toBeNull();
    cleanup();
    show(vi.fn().mockResolvedValue([link("site", "off"), link("telegram", "act", { name: "Новости" })]));
    expect(await screen.findByText("Куда выходят статьи")).toBeTruthy();
    expect(screen.getByText("Публикация статей")).toBeTruthy();
    cleanup();
    show(vi.fn().mockResolvedValue([link("site", "off"), link("notify", "act", { name: "Сводки", note: "silent" })]));
    expect(await screen.findByText("Сводки, сообщения не приходят")).toBeTruthy();
  });

  it("участник видит ссылки без кнопок", async () => {
    show(vi.fn().mockResolvedValue(ready), { membership_role: "member" });
    expect(await screen.findByRole("link", { name: /Новости/ })).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("сбой виден и повторяется, остальной обзор цел", async () => {
    const load = vi.fn().mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue(ready);
    show(load);
    await userEvent.click(await screen.findByRole("button", { name: /повторить|еще раз/i }));
    expect(await screen.findByText("Все подключено")).toBeTruthy();
  });

  it("в режиме поддержки запрос не уходит", async () => {
    const load = vi.fn();
    show(load, { support: { client_name: "ВентПром", expires_at: "2026-12-23T12:00:00Z" } as unknown as Me["support"] });
    await new Promise((r) => setTimeout(r, 50));
    expect(load).not.toHaveBeenCalled();
  });
});
