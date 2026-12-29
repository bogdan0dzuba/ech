// Рядом с «нет данных»: владельцу ссылка на «Подключения», клиенту, чей сайт ведет сотрудник, кто этим занимается.
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me, SitePages, SiteProbe } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { SEAT_CONNECT } from "./ConnectLink";
import { Found } from "./Found";
import { SitePagesBody } from "./SitePages";

const me = (over: Partial<Me> = {}): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: null, email: null, yandex_linked: false },
  client: { id: "c", name: "Окна", slug: "o" }, platform_role: "client", membership_role: "owner", admin_sections: [], connections: [],
  site: { url: "https://a.ru", engine: "tilda", metrika_counter_id: null, webmaster_host_id: null }, ...over,
});
function show(m: Me, screenOf: React.ReactNode) {
  const Ready = () => (useSession().state.status === "ready" ? <>{screenOf}</> : null);
  render(<ApiProvider api={{ me: vi.fn().mockResolvedValue(m), getSiteSetup: vi.fn().mockResolvedValue(null) } as unknown as Api}><SessionProvider><MemoryRouter><Ready /></MemoryRouter></SessionProvider></ApiProvider>);
}
const pages = <SitePagesBody p={{ status: "not_connected", reason: null, rows: [] } as unknown as SitePages} />;

it("владельцу: ссылка на «Подключения»", async () => {
  show(me(), pages);
  expect((await screen.findByRole("link", { name: "Открыть «Подключения»" })).getAttribute("href")).toBe("/connect");
});

it("клиенту, чей сайт ведет сотрудник: без ссылки, настраивать ему там нечего", async () => {
  show(me({ membership_role: "member", decides: true }), pages);
  expect(await screen.findByText(SEAT_CONNECT)).toBeTruthy();
  expect(screen.queryByRole("link")).toBeNull();
});

const probe = {
  url: "https://a.ru", checked_at: null, status: "ok", reason: null, engine: "tilda", counters: { status: "found", ids: ["1"] },
  ga4: { status: "not_in_html", ids: [] }, verification: { google: false, yandex: false }, blog: { status: "no_data", url: null, via: null },
} as unknown as SiteProbe;

it.each([[me(), true], [me({ platform_role: "super_admin" }), false]])("«Что мы нашли»: клиенту непроверенное под нажатием, команде сразу (%#)", async (m, hidden) => {
  show(m, <Found probe={probe} />);
  const row = (await screen.findByText("Блог")).closest("li")!;
  expect(Boolean(row.closest("details"))).toBe(hidden);
  expect(screen.getByText("Счетчик Яндекс Метрики").closest("details")).toBeNull();
});
