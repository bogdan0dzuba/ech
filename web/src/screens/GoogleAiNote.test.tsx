import { act, cleanup, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { GoogleAiNote } from "./GoogleAiNote";

let me: Me;
vi.mock("../auth/session", () => ({ useMe: () => me }));

const base = {
  client: { id: "c1" },
  platform_role: "admin", support: null, view_only: false,
  connections: [{ provider: "google", status: "connected", scopes: [], updated_at: null }],
  site: { url: "https://ventprom.example", gsc_site_url: "sc-domain:ventprom.example" },
} as unknown as Me;
const ago = (n: number) => new Date(Date.now() - n * 86_400_000).toISOString().slice(0, 10);
const day = (state: string, impressions?: number, back = 5) => ({ day: ago(back), state, values: impressions === undefined ? null : { impressions, clicks: 0 } });

/** Рисует строку и ждет ответа о показах. */
async function show(answer: () => Promise<unknown>) {
  const getMetricPeriods = vi.fn(answer);
  render(<ApiProvider api={{ getMetricPeriods } as unknown as Api}><GoogleAiNote /></ApiProvider>);
  await act(() => new Promise((done) => setTimeout(done)));
  return getMetricPeriods;
}
const line = () => document.querySelector('[data-note="google-ai"]');

beforeEach(() => { me = base; });

describe("«Подключения», строка Google: допуск сайта в ответы ИИ (Issue #1670)", () => {
  it("Google ответил, показов нет: говорит об этом и ведет в настройки этого ресурса", async () => {
    const api = await show(async () => ({ status: "no_data", reason: "google_no_rows", days: [] })); // так сервер отвечает, когда показов не было никогда
    expect(api).toHaveBeenCalledWith("google_genai", "28");
    const link = await screen.findByRole("link", { name: "настройках Search Console" });
    expect(link.getAttribute("href")).toBe("https://search.google.com/search-console/settings?resource_id=sc-domain%3Aventprom.example");
    expect(line()!.textContent).toContain("Показов в ответах ИИ Google пока не видно");
  });

  it("свежие дни проверены, показов в них нет: говорит об этом", async () => {
    for (const d of [day("empty"), day("ok", 0)]) {
      await show(async () => ({ days: [d, day("missing")] }));
      expect(line()!.textContent).toContain("пока не видно");
      cleanup();
    }
  });

  it("показы были, но давно (окно сервера застыло): просит проверить", async () => {
    await show(async () => ({ status: "ok", days: [day("ok", 40, 60), day("ok", 7, 32)] }));
    expect(line()!.textContent).toMatch(/^Проверьте в настройках/);
    cleanup();
    await show(async () => ({ status: "ok", days: [day("ok", 7, 31)] }));
    expect(line()).toBeNull();
  });

  it("пока ответа нет, строка не мигает", async () => {
    await show(() => new Promise(() => undefined));
    expect(line()).toBeNull();
  });

  it("другой проект с тем же ресурсом: спрашивает заново", async () => {
    const getMetricPeriods = vi.fn(async () => ({ days: [day("ok", 3)] }));
    const ui = () => <ApiProvider api={api}><GoogleAiNote /></ApiProvider>;
    const api = { getMetricPeriods } as unknown as Api;
    const view = render(ui());
    await vi.waitFor(() => expect(getMetricPeriods).toHaveBeenCalledTimes(1));
    me = { ...base, client: { id: "c2" } } as unknown as Me;
    view.rerender(ui());
    await vi.waitFor(() => expect(getMetricPeriods).toHaveBeenCalledTimes(2));
  });

  it("чисел еще не собирали или ответа нет: проверить просит, про показы молчит", async () => {
    for (const answer of [async () => ({ days: [day("missing")] }), async () => ({}), async () => { throw new Error("сбой"); }]) {
      await show(answer);
      await screen.findByRole("link");
      expect(line()!.textContent).toMatch(/^Проверьте в настройках/);
      cleanup();
    }
  });

  it("показы есть: сайт допущен, строки нет", async () => {
    const api = await show(async () => ({ days: [day("empty"), day("ok", 0), day("ok", 3)] }));
    await vi.waitFor(() => expect(api).toHaveBeenCalled());
    expect(line()).toBeNull();
  });

  it.each([
    ["клиент", { platform_role: "client" }],
    ["кабинет клиента на просмотр", { view_only: true }],
    ["режим поддержки", { support: { client_id: "c1" } }],
    ["сайт Search Console не выбран", { site: { url: "https://ventprom.example", gsc_site_url: null } }],
    ["Google отключен", { connections: [] }],
    ["доступ Google сломан", { connections: [{ provider: "google", status: "action_required", scopes: [], updated_at: null }] }],
  ])("%s: ни строки, ни запроса", async (_, over) => {
    me = { ...base, ...over } as unknown as Me;
    const api = await show(async () => ({ days: [day("empty")] }));
    expect(api).not.toHaveBeenCalled();
    expect(line()).toBeNull();
  });
});
