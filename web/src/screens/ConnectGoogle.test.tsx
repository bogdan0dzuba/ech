import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Connection, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import Connect from "./Connect";

const site = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: "1", webmaster_host_id: "h", gsc_site_url: null, ga4_property_id: null };
const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
  site,
};
const google: Connection = { provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: null };

function Ready() {
  const { state } = useSession();
  if (state.status !== "ready") return null;
  return <Connect />;
}
async function show(me: Me, path: string) {
  const api = {
    getPublishConnection: vi.fn().mockResolvedValue({ state: "action_required", kind: "blog", reason: "place_unknown", fix: "place_unknown", handoff: null, handoff_at: null, blog_place: null, blog_url: null }),
    me: vi.fn().mockResolvedValue(me),
    siteReport: vi.fn().mockResolvedValue({ week_start: null, week_end: null, lines: [], waiting: "no_sources", bot: true, chats: [] }),
    getDzenAccess: vi.fn().mockResolvedValue({ url: null, telegram: null }),
    getPublishing: vi.fn().mockResolvedValue({ site: null, paused: null, limits: { site_per_day: 1, channel_per_day: 1 }, channels: [] }),
    getThreadsAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, profile: null, profile_url: null, checked_at: null, autopost: false, available: false, ready: false, consent_version: "", problem: null }),
    getVkAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, group: null, group_url: null, checked_at: null, autopost: false, available: true, consent_version: "", problem: null }),
    getTelegramAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, bot: "echo_ai_bot", add_url: null, channel: null, channel_title: null, checked_at: null, pending: null, consent_version: "", problem: null }),
    getProbe: vi.fn().mockResolvedValue(null),
    discover: vi.fn().mockResolvedValue({ metrika: { status: "none", items: [] }, webmaster: { status: "ok", items: [{ id: "h", url: "https://ventprom.example", verified: true }] } }),
    discoverGoogle: vi.fn().mockResolvedValue({ search_console: { status: "none", items: [] }, analytics: { status: "none", items: [] } }),
    startGoogleConnect: vi.fn(),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
    getBlog: vi.fn().mockResolvedValue({ state: "none", host: null }),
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
const steps = () => within(screen.getByRole("list", { name: "Шаги подключения" })).getAllByRole("listitem").map((x) => x.textContent);

describe("мастер подключений: шаг Google", () => {
  it("Google не настроен и не подключен: шага в списке нет, адрес ?step=google открывает другой шаг, текст про пять шагов", async () => {
    await show({ ...base, site: { ...site, metrika_counter_id: null } }, "/connect?step=google&guided=1");
    expect(steps()).toEqual(["Сайт", "Метрика", "Вебмастер", "Блог", "Готово"]);
    expect(screen.queryByText(/Google/)).toBeNull();
  });

  it("Google настроен: шаг между Вебмастером и доступом, по желанию, кнопка подключения", async () => {
    await show({ ...base, google_available: true }, "/connect?step=google&guided=1");
    expect(steps()).toEqual(["Сайт", "Метрика", "Вебмастер", "Google", "Блог", "Готово"]);
    expect(screen.getByRole("heading", { name: "Google: Search Console и GA4" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Подключить Google" })).toBeTruthy();
  });

  it("с шага Вебмастер «Пропустить» ведет на Google, а с Google «Назад» обратно", async () => {
    await show({ ...base, google_available: true }, "/connect?step=webmaster&guided=1");
    await screen.findByRole("heading", { name: "Яндекс Вебмастер" });
    await userEvent.click(screen.getByRole("button", { name: "Пропустить, подключу позже" }));
    await screen.findByRole("heading", { name: "Google: Search Console и GA4" });
    await userEvent.click(screen.getByRole("button", { name: "Назад" }));
    await screen.findByRole("heading", { name: "Яндекс Вебмастер" });
  });

  it("баннер «Яндекс не действует» на шаге Google не появляется", async () => {
    await show({ ...base, google_available: true, connections: [{ provider: "yandex", status: "revoked", scopes: [], updated_at: null }, google] }, "/connect?step=google&guided=1");
    await waitFor(() => expect(screen.getByRole("heading", { name: "Google: Search Console и GA4" })).toBeTruthy());
    expect(screen.queryByText(/Доступ к Яндексу сейчас не действует/)).toBeNull();
  });

  it("не владелец: строки про Google только чтение, без кнопок", async () => {
    await show({ ...base, google_available: true, membership_role: "member", connections: [...base.connections, google] }, "/connect");
    expect(screen.getByText("Search Console: сайт не выбран")).toBeTruthy();
    expect(screen.getByText("GA4: не подключен (только если счетчик уже стоит на сайте)")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("экран «Подключения»: карточка Google есть, только если Google настроен или подключен", async () => {
    await show({ ...base, google_available: true }, "/connect");
    const card = document.querySelector('[data-service="google"]') as HTMLElement;
    expect(card).toBeTruthy();
    expect(card.dataset.state).toBe("not_connected");
    // текущий шаг раскрыт: синяя кнопка ведет в помощника, который продолжит со следующего шага
    expect(card.classList.contains("is-open")).toBe(true);
    expect(within(card).getByRole("link", { name: "Подключить" }).getAttribute("href")).toBe("/connect?step=google&guided=1");
  });

  it("экран «Подключения»: нет настройки и нет подключения: карточки Google нет", async () => {
    await show(base, "/connect");
    expect(document.querySelector('[data-service="google"]')).toBeNull();
  });

  it("экран «Подключения»: подключенный Google без выбора это «в процессе», с выбором «подключено»", async () => {
    await show({ ...base, google_available: true, connections: [...base.connections, google] }, "/connect");
    expect((document.querySelector('[data-service="google"]') as HTMLElement).dataset.state).toBe("in_progress");
  });

  it("экран «Подключения»: Search Console выбран, GA4 нет: «Подключено» с галочкой, GA4 назван «по желанию», счетчик без «частично» (решение 802, случай Лиды 17.12)", async () => {
    await show({ ...base, google_available: true, connections: [...base.connections, google], site: { ...site, gsc_site_url: "sc-domain:ventprom.example" } }, "/connect");
    const card = document.querySelector('[data-service="google"]') as HTMLElement;
    expect(card.dataset.state).toBe("connected");
    expect(within(card).getByText("Подключено", { exact: true })).toBeTruthy();
    expect(within(card).queryByText("Подключено частично")).toBeNull();
    expect(card.querySelector(".cx-ico.ok")).not.toBeNull();
    expect(card.querySelector(".cx-note")!.textContent).toBe("Search Console: подключен, сайт ventprom.example. GA4: не подключен (только если счетчик уже стоит на сайте)");
    expect(screen.queryByText(/частично/)).toBeNull();
  });

  it("экран «Подключения»: выбранный ресурс GA4 без права: «Подключено частично», без зеленой галочки, счетчик «частично: 1»", async () => {
    const gscOnly = { ...google, scopes: [GSC_SCOPE] };
    await show({ ...base, google_available: true, connections: [...base.connections, gscOnly], site: { ...site, gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: "5" } }, "/connect");
    const card = document.querySelector('[data-service="google"]') as HTMLElement;
    expect(card.dataset.state).toBe("connected");
    expect(within(card).getByText("Подключено частично").className).toContain("st-partial"); // свой класс: на телефоне метку не прячем, как у st-connected
    expect(within(card).queryByText("Подключено", { exact: true })).toBeNull();
    expect(card.querySelector(".cx-ico.ok")).toBeNull(); // зеленой галочки нет
    expect(card.querySelector(".cx-note")!.textContent).toContain("GA4: ресурс №5 выбран, но доступ не выдан");
    expect(screen.getByText(/частично: 1/)).toBeTruthy();
  });

  it("шаг Google открыт напрямую: «Пропустить» возвращает на экран, карточка «пропущено», вернуть можно", async () => {
    await show({ ...base, google_available: true }, "/connect?step=google");
    await userEvent.click(screen.getByRole("button", { name: "Пропустить, подключу позже" }));
    await waitFor(() => expect((document.querySelector('[data-service="google"]') as HTMLElement)?.dataset.state).toBe("skipped"));
    await userEvent.click(within(document.querySelector('[data-service="google"]') as HTMLElement).getByRole("button", { name: /^Еще: / }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Не пропускать" }));
    await waitFor(() => expect((document.querySelector('[data-service="google"]') as HTMLElement).dataset.state).toBe("not_connected"));
  });
});
