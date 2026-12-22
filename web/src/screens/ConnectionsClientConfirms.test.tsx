import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import AccessInvite from "./AccessInvite";
import { SiteSetupCard } from "./SiteSetupCard";

/** Клиент подтверждает Яндекс по ссылке, пока у сотрудника открыты «Подключения» (живая проверка TERO, 22.12.2026):
 * обе карточки и настоящий сеанс вместе, без перезагрузки страницы. */
function Cards() {
  return useSession().state.status === "ready" ? <><SiteSetupCard /><AccessInvite /></> : null;
}

const state = { me: false, server: false };

function open() {
  const api = {
    me: vi.fn(async () => ({
      user: { id: "u", display_name: "Дарья" }, client: { id: "c", name: "TERO", slug: "tero" },
      platform_role: "admin", membership_role: "owner", admin_sections: [],
      connections: [{ provider: "yandex", status: state.me ? "connected" : "not_connected", scopes: [], updated_at: null, delegated: state.me }],
      site: { url: "https://project.tilda.ws", engine: "tilda", metrika_counter_id: null, webmaster_host_id: null },
    })),
    getSiteSetup: vi.fn(async () => ({
      status: "off", held: false, busy: false, channel: "tilda", site: "project.tilda.ws", yandex: state.server, steps: {}, needs: [],
      journal: [], values: {}, consent: null, offer: { version: "1", actions: [{ code: "webmaster_add", text: "Добавить сайт.", separate: false }] },
    })),
    getAccessLink: vi.fn(async () => ({
      active: true, domain: "project.tilda.ws", yandex: state.server ? "connected" : "pending", google: "pending",
      reasons: { yandex: null, google: null }, expires_at: "2026-12-29T00:00:00Z",
    })),
    sitePluginUrl: () => "",
  };
  render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Cards /></MemoryRouter></SessionProvider></ApiProvider>);
  return api;
}

const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

beforeEach(() => {
  state.me = state.server = false;
  vi.useFakeTimers();
});
afterEach(() => vi.useRealTimers());

it("клиент подтвердил Яндекс при открытом экране: через 30 секунд карточка предлагает настройку", async () => {
  open();
  await wait(100);
  expect(screen.getByRole("button", { name: "Подключить Яндекс и настроить сайт" })).toBeTruthy();
  state.me = state.server = true;
  await wait(30000);
  expect(screen.getByText("Яндекс: подключено")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Настроить сайт" })).toBeTruthy();
});

it("подтвердил, пока экран загружался: /api/me прежний, карточка ссылки уже новая", async () => {
  const api = open();
  state.server = true;
  api.getSiteSetup.mockImplementationOnce(async () => ({ status: "off", held: false, busy: false, channel: "tilda", site: "project.tilda.ws", yandex: false, steps: {}, needs: [], journal: [], values: {}, consent: null, offer: { version: "1", actions: [] } }));
  await wait(100);
  state.me = true;
  await wait(30000);
  expect(screen.getByRole("button", { name: "Настроить сайт" })).toBeTruthy();
  expect(api.me.mock.calls.length).toBeGreaterThan(1); // остальные строки «Подключений» берутся из /api/me
  const calls = api.me.mock.calls.length;
  await wait(60000);
  expect(api.me.mock.calls.length).toBe(calls); // состояния совпали: лишний раз не спрашиваем
});

it("сбой /api/me после подтверждения клиента: выданная ссылка остается на экране, чтение повторяется (№1206)", async () => {
  const api = open();
  await wait(100);
  Object.assign(api, { issueAccessLink: vi.fn(async () => ({ id: "a", active: true, domain: "project.tilda.ws", yandex: "pending", google: "pending",
    reasons: { yandex: null, google: null }, expires_at: "2026-12-29T00:00:00Z", url: "https://api.echo-ai.tech/access-link#token" })) });
  api.getAccessLink.mockImplementation(async () => ({ id: "a", active: true, domain: "project.tilda.ws", yandex: state.server ? "connected" : "pending", google: "pending",
    reasons: { yandex: null, google: null }, expires_at: "2026-12-29T00:00:00Z" }));
  fireEvent.click(screen.getByText("Создать новую ссылку"));
  fireEvent.click(screen.getByText("Да, создать"));
  await wait(100);
  screen.getByDisplayValue("https://api.echo-ai.tech/access-link#token");
  const calls = api.me.mock.calls.length;
  api.me.mockRejectedValueOnce(new Error("сеть"));
  state.me = state.server = true;
  await wait(15000);
  expect(api.me.mock.calls.length).toBeGreaterThan(calls);
  screen.getByDisplayValue("https://api.echo-ai.tech/access-link#token");
  await wait(30000);
  screen.getByDisplayValue("https://api.echo-ai.tech/access-link#token");
  screen.getByRole("button", { name: "Настроить сайт" }); // повтор прошел, экран знает о доступе
});

it("настройка закончилась, а /api/me не ответил: строки «Подключений» дочитываются сами", async () => {
  const api = open();
  state.me = state.server = true;
  const setup = (status: string, webmaster: boolean) => ({ status, held: false, busy: false, channel: "tilda", site: "project.tilda.ws", yandex: true, steps: { webmaster }, needs: [],
    journal: [], values: { counter_id: 1 }, consent: null, offer: { version: "1", actions: [] } });
  api.getSiteSetup.mockImplementation(async () => setup("active", false) as never);
  await wait(100);
  const before = api.me.mock.calls.length;
  api.getSiteSetup.mockImplementation(async () => setup("done", true) as never);
  api.me.mockRejectedValueOnce(new Error("сеть"));
  await wait(60000);
  expect(api.me.mock.calls.length).toBe(before + 2); // сбой и один удачный повтор
  await wait(60000);
  expect(api.me.mock.calls.length).toBe(before + 2);
});
