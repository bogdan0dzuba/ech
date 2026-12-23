import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Connection, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { reconnectNotice } from "../setup";
import { GA4_SCOPE, GOOGLE_UNVERIFIED_NOTE, GSC_SCOPE } from "../google";
import { ReconnectBanner } from "./Layout";

const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};
const withYa = (c: Partial<Connection>, role: Me["membership_role"] = "owner"): Me => ({
  ...base,
  membership_role: role,
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null, ...c }],
});
const assign = vi.fn();

/** Как в кабинете: плашка рисуется только после загрузки сессии. */
function Ready() {
  const { state } = useSession();
  if (state.status !== "ready") return null;
  return (
    <>
      <ReconnectBanner />
      <span>экран</span>
    </>
  );
}

async function show(me: Me) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    startConnect: () => Promise.resolve("https://oauth.yandex.ru/authorize?c=1"),
    startGoogleConnect: vi.fn(() => Promise.resolve("https://accounts.google.com/o/oauth2/v2/auth?c=1")),
  } as unknown as Api;
  render(
    <ApiProvider api={api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByText("экран");
  return api;
}

describe("плашка «Подключить заново» (Issue #111)", () => {
  it("доступ давал клиент по ссылке: сотруднику предлагаем новую ссылку, а не свой аккаунт (Issue #1206)", async () => {
    await show(withYa({ status: "action_required", reason: "refresh_rejected", delegated: true }));
    expect(screen.getByText(/по ссылке клиента перестал работать/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Подключить заново" })).toBeNull();
    expect(screen.getByRole("link", { name: "Запросить доступ" }).getAttribute("href")).toBe("/connect#access-invite");
    cleanup();
    await show(withYa({ status: "action_required", reason: "refresh_rejected", delegated: true }, "member"));
    expect(screen.queryByRole("link", { name: "Запросить доступ" })).toBeNull();
  });

  beforeEach(() => {
    assign.mockReset();
    Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
  });

  it("нет плашки, пока подключение работает, не подключено или отозвано самим клиентом", () => {
    expect(reconnectNotice(withYa({ status: "connected" }))).toBeNull();
    expect(reconnectNotice(withYa({ status: "revoked" }))).toBeNull();
    expect(reconnectNotice(base)).toBeNull();
  });

  it("причина от сервера объясняется простыми словами", () => {
    expect(reconnectNotice(withYa({ status: "action_required", reason: "refresh_rejected" }))?.text).toContain("отозвали");
    expect(reconnectNotice(withYa({ status: "action_required", reason: "scopes_missing" }))?.text).toContain("не все права");
    expect(reconnectNotice(withYa({ status: "action_required" }))?.text).toContain("Подключите заново");
  });

  it("участник видит, что подключает владелец, и кнопки не получает", () => {
    const n = reconnectNotice(withYa({ status: "action_required", reason: "api_rejected" }, "member"));
    expect(n?.canReconnect).toBe(false);
    expect(n?.text).toContain("владелец");
  });

  it("владелец нажимает кнопку и уходит в Яндекс", async () => {
    await show(withYa({ status: "action_required", reason: "refresh_rejected" }));
    await userEvent.click(screen.getByRole("button", { name: "Подключить заново" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://oauth.yandex.ru/authorize?c=1"));
  });

  it("кнопка нажата на экране «Подключения»: после согласия вернемся туда же; с других экранов места не запоминаем (Issue #695)", async () => {
    sessionStorage.clear();
    Object.defineProperty(window, "location", { value: { ...window.location, pathname: "/connect", search: "", assign }, writable: true });
    await show(withYa({ status: "action_required", reason: "refresh_rejected" }));
    await userEvent.click(screen.getByRole("button", { name: "Подключить заново" }));
    await waitFor(() => expect(assign).toHaveBeenCalled());
    expect(JSON.parse(sessionStorage.getItem("echo.connect.return.v1")!)).toMatchObject({ provider: "yandex", path: "/connect" });

    sessionStorage.clear();
    cleanup();
    Object.defineProperty(window, "location", { value: { ...window.location, pathname: "/articles", search: "", assign }, writable: true });
    await show(withYa({ status: "action_required", reason: "refresh_rejected" }));
    await userEvent.click(screen.getByRole("button", { name: "Подключить заново" }));
    await waitFor(() => expect(assign).toHaveBeenCalledTimes(2));
    expect(sessionStorage.getItem("echo.connect.return.v1")).toBeNull();
  });

  it("при работающем подключении на экране плашки нет", async () => {
    await show(withYa({ status: "connected" }));
    expect(screen.queryByRole("button", { name: "Подключить заново" })).toBeNull();
  });
});

describe("плашка «нужно действие» для Google отдельно от Яндекса", () => {
  const google = (c: Partial<Connection> = {}): Connection => ({ provider: "google", status: "action_required", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: null, reason: "refresh_rejected", ...c });
  const both = (ya: Partial<Connection>, g: Partial<Connection>): Me => ({
    ...base,
    google_available: true,
    connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null, ...ya }, google(g)],
  });
  beforeEach(() => {
    assign.mockReset();
    Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
  });

  it("действие нужно только Google: одна плашка про Google, Яндекс молчит", async () => {
    await show(both({}, {}));
    expect(screen.getByText(/Доступ к Google перестал работать/)).toBeTruthy();
    expect(screen.queryByText(/Доступ к Яндексу/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Подключить заново" })).toBeNull();
  });

  it("нужно и Яндексу, и Google: две плашки, у каждой своя кнопка", async () => {
    await show(both({ status: "action_required", reason: "refresh_rejected" }, {}));
    expect(screen.getByText(/Доступ к Яндексу перестал работать/)).toBeTruthy();
    expect(screen.getByText(/Доступ к Google перестал работать/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Подключить заново" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Подключить Google заново" })).toBeTruthy();
  });

  it("кнопка Google уводит на адрес Google, не Яндекса", async () => {
    await show(both({}, {}));
    await userEvent.click(screen.getByRole("button", { name: "Подключить Google заново" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?c=1"));
  });

  it("кнопка Google сама GA4 не просит, даже если право было выдано (решение 802: GA4 добавит сервер при выбранном ресурсе)", async () => {
    const api = await show(both({}, {}));
    await userEvent.click(screen.getByRole("button", { name: "Подключить Google заново" }));
    await waitFor(() => expect(api.startGoogleConnect).toHaveBeenCalledWith(undefined));
  });

  it("GA4 выбран: под кнопкой Google пояснение об экране непроверенного приложения, без GA4 его нет (Issue #557)", async () => {
    const site = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: null, webmaster_host_id: null, gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: "111" };
    await show({ ...both({}, {}), site });
    expect(screen.getByRole("button", { name: "Подключить Google заново" })).toBeTruthy();
    expect(screen.getByText(GOOGLE_UNVERIFIED_NOTE)).toBeTruthy();
    cleanup();
    await show({ ...both({}, {}), site: { ...site, ga4_property_id: null } });
    expect(screen.getByRole("button", { name: "Подключить Google заново" })).toBeTruthy();
    expect(screen.queryByText(GOOGLE_UNVERIFIED_NOTE)).toBeNull();
    // сервер GA4 больше не просит (выбор Кати 24.12.2026): предупреждать не о чем, при добавлении сайта тоже
    for (const over of [{}, { google_site_add: true, site: { ...site, gsc_site_url: null } }]) {
      cleanup();
      await show({ ...both({}, {}), site, google_offered: ["gsc"], ...over });
      expect(screen.getByRole("button", { name: "Подключить Google заново" })).toBeTruthy();
      expect(document.body.textContent).not.toContain("не прошло проверку");
      expect(document.body.textContent).toContain("его числа перестанут обновляться"); // новое согласие отнимет GA4
    }
  });

  it("GA4 выбран, но кнопки нет (участник): пояснения нет", async () => {
    const site = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: null, webmaster_host_id: null, gsc_site_url: null, ga4_property_id: "111" };
    await show({ ...both({}, {}), membership_role: "member", site });
    expect(screen.queryByRole("button", { name: "Подключить Google заново" })).toBeNull();
    expect(screen.queryByText(GOOGLE_UNVERIFIED_NOTE)).toBeNull();
  });

  it("Google работает: плашки нет", async () => {
    await show(both({}, { status: "connected", reason: null }));
    expect(screen.queryByText(/Google/)).toBeNull();
  });
});
