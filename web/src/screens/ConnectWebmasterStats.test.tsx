// Кнопка доступа к статистике Вебмастера (решение 838): видна владельцу при выбранном сайте, пока права нет; отправляет тело statistics.
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Connect from "./Connect";

const HOST = "https:ventprom.example:443";
const site = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: "111", webmaster_host_id: HOST, gsc_site_url: null, ga4_property_id: null };
const BUTTON = "Разрешить доступ к статистике Вебмастера";

function meWith(scopes: string[]): Me {
  return {
    user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
    client: { id: "c", name: "ВентПром", slug: "v" },
    platform_role: "client",
    membership_role: "owner",
    admin_sections: [],
    connections: [{ provider: "yandex", status: "connected", scopes, updated_at: "2026-12-16T07:00:00Z" }],
    site,
  } as Me;
}

function Ready() {
  const { state } = useSession();
  if (state.status !== "ready") return null;
  return <Connect />;
}

function show(me: Me) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    getProbe: vi.fn().mockResolvedValue(null),
    discover: vi.fn().mockResolvedValue({
      metrika: { status: "ok", items: [] },
      webmaster: { status: "ok", items: [{ id: HOST, url: "https://ventprom.example", verified: true, suggested: true, fits: true, selected: true }] },
    }),
    saveSite: vi.fn().mockResolvedValue(site),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
    getBlog: vi.fn().mockResolvedValue({ state: "none", host: null }),
    webmasterStatus: vi.fn().mockResolvedValue(null),
    startConnect: vi.fn().mockResolvedValue("https://oauth.yandex.ru/authorize?x=1"),
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={["/connect?step=webmaster"]}>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}

describe("шаг «Вебмастер»: доступ к статистике (решение 838)", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("права нет: кнопка видна и запрашивает расширенный доступ", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    const api = show(meWith(["login:info", "metrika:read", "webmaster:hostinfo"]));
    await userEvent.click(await screen.findByRole("button", { name: BUTTON }));
    await waitFor(() => expect(api.startConnect).toHaveBeenCalledWith({ webmasterAccess: "statistics" }));
  });

  it("право уже выдано: кнопки нет, предприниматель не думает, что доступа нет", async () => {
    show(meWith(["login:info", "metrika:read", "webmaster:hostinfo", "webmaster:verify"]));
    await screen.findByRole("heading", { name: "Яндекс Вебмастер" });
    expect(screen.queryByRole("button", { name: BUTTON })).toBeNull();
  });
});
