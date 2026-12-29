import { describe, expect, it } from "vitest";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import { createMockApi } from "./mock";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}
const open = async (query = "") => {
  const storage = memoryStorage();
  const api = createMockApi(storage, `?mock=connected&mock_login=1${query}`);
  await api.me();
  return { api, storage };
};

/** Демо Google отвечает формой сервера (app/echo_api/google_routes.py): без этого демо и e2e врали бы про контракт. */
describe("демо-API Google", () => {
  it("по умолчанию настроен и не подключен; ?mock_google=0 выключает (кнопки нет)", async () => {
    const on = (await open()).api;
    expect((await on.me())?.google_available).toBe(true);
    expect((await on.me())?.connections.map((c) => c.provider)).toEqual(["yandex"]);
    const off = (await open("&mock_google=0")).api;
    expect((await off.me())?.google_available).toBe(false);
    await expect(off.startGoogleConnect()).rejects.toMatchObject({ code: "not_configured", status: 503 });
  });

  it("подключение: возврат ?connected=google; сразу оба права на чтение, без отдельного согласия на GA4 (решение владельца 19.12.2026)", async () => {
    const { api } = await open();
    expect(await api.startGoogleConnect()).toMatch(/\/\?connected=google$/);
    expect((await api.me())?.connections.find((c) => c.provider === "google")).toMatchObject({ status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE] });
    const gsc = (await open("&mock_google=gsc")).api;
    await gsc.startGoogleConnect();
    expect((await gsc.me())?.connections.find((c) => c.provider === "google")).toMatchObject({ status: "connected", scopes: [GSC_SCOPE] });
  });

  it("partial: выдан только Search Console, GA4 в поиске not_granted; denied: возврат с отказом без подключения", async () => {
    const { api } = await open("&mock_google=partial");
    await api.startGoogleConnect();
    const r = await api.discoverGoogle();
    expect(r.search_console.status).toBe("ok");
    expect(r.analytics).toEqual({ status: "not_granted", items: [] });
    const d = (await open("&mock_google=denied")).api;
    expect(await d.startGoogleConnect()).toMatch(/connect_error=denied&provider=google$/);
    expect((await d.me())?.connections.some((c) => c.provider === "google")).toBe(false);
  });

  it("поиск Google не чаще раза в 15 секунд: второй сразу дает 429 rate_limited, как на сервере", async () => {
    const { api } = await open("&mock_google=connected");
    await api.discoverGoogle();
    await expect(api.discoverGoogle()).rejects.toMatchObject({ code: "rate_limited", status: 429 });
  });

  it("поиск без подключения: 409 not_connected; у участника 403 owner_only", async () => {
    await expect((await open()).api.discoverGoogle()).rejects.toMatchObject({ code: "not_connected", status: 409 });
    const m = createMockApi(memoryStorage(), "?mock=member&mock_login=1&mock_google=connected");
    await m.me();
    await expect(m.discoverGoogle()).rejects.toMatchObject({ code: "owner_only" });
  });

  it("поиск: подходящий к сайту отмечен suggested, неподтвержденный есть, но не подходит; GA4 по адресу потока; потоки null это «не читали»", async () => {
    const { api } = await open("&mock_google=connected");
    const r = await api.discoverGoogle();
    if (r.search_console.status !== "ok" || r.analytics.status !== "ok") throw new Error("ожидали ok");
    expect(r.search_console.items.find((x) => x.suggested)?.site_url).toBe("sc-domain:ventprom.example");
    expect(r.search_console.items.find((x) => !x.verified)?.suggested).toBe(false);
    expect(r.analytics.items.find((x) => x.suggested)?.property_id).toBe("123456789");
    expect(r.analytics.items.some((x) => x.streams === null)).toBe(true);
    expect(r.analytics.items.some((x) => x.streams?.length === 0)).toBe(true);
  });

  it("выбор раздельно и снятие; непереданное поле не меняется; selected отражает выбор", async () => {
    const { api } = await open("&mock_google=connected");
    let site = await api.saveGoogleSite({ gsc_site_url: "sc-domain:ventprom.example" });
    expect(site).toMatchObject({ gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: null });
    // GA4 сохраняется без отдельного согласия, как на сервере (решение владельца 19.12.2026)
    site = await api.saveGoogleSite({ ga4_property_id: "123456789" });
    expect(site).toMatchObject({ gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: "123456789" });
    const r = await api.discoverGoogle();
    expect(r.search_console.status === "ok" && r.search_console.items.find((x) => x.selected)?.site_url).toBe("sc-domain:ventprom.example");
    site = await api.saveGoogleSite({ gsc_site_url: null });
    expect(site).toMatchObject({ gsc_site_url: null, ga4_property_id: "123456789" });
  });

  it("проверки как на сервере: чужой домен, мусор, номер ресурса", async () => {
    const { api } = await open("&mock_google=connected");
    await expect(api.saveGoogleSite({ gsc_site_url: "sc-domain:other.example" })).rejects.toMatchObject({ code: "host_mismatch", status: 422 });
    await expect(api.saveGoogleSite({ gsc_site_url: "не адрес" })).rejects.toMatchObject({ code: "bad_gsc_site" });
    await expect(api.saveGoogleSite({ ga4_property_id: "abc" })).rejects.toMatchObject({ code: "bad_property" });
  });

  it("выбор Google переживает сохранение сайта того же домена и снимается при смене домена", async () => {
    const { api } = await open("&mock_google=connected");
    await api.saveGoogleSite({ gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: "123456789", ga4_consent: true });
    const same = await api.saveSite({ url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null });
    expect(same).toMatchObject({ gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: "123456789" });
    const other = await api.saveSite({ url: "https://new-site.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null });
    expect(other).toMatchObject({ gsc_site_url: null, ga4_property_id: null });
  });

  it("отключение: подключение отозвано, google_revoked true; unconfirmed: false (совет проверить доступы)", async () => {
    const { api } = await open("&mock_google=connected");
    expect(await api.revokeGoogle()).toEqual({ google_revoked: true });
    expect((await api.me())?.connections.find((c) => c.provider === "google")?.status).toBe("revoked");
    await expect(api.discoverGoogle()).rejects.toMatchObject({ code: "not_connected" });
    const u = (await open("&mock_google=unconfirmed")).api;
    await u.startGoogleConnect();
    expect(await u.revokeGoogle()).toEqual({ google_revoked: false });
    const s = (await open("&mock_google=shared")).api;
    await s.startGoogleConnect();
    expect(await s.revokeGoogle()).toEqual({ google_revoked: false, google_shared: true });
  });

  it("expired: нужно действие, поиск просит подключить заново; failing и empty: сбой одного сервиса и пустые списки", async () => {
    const e = (await open("&mock_google=expired")).api;
    expect((await e.me())?.connections.find((c) => c.provider === "google")).toMatchObject({ status: "action_required", reason: "refresh_rejected" });
    await expect(e.discoverGoogle()).rejects.toMatchObject({ code: "reconnect_needed" });
    const f = (await open("&mock_google=failing")).api;
    await f.startGoogleConnect({ ga4: true });
    const fr = await f.discoverGoogle();
    expect(fr.search_console.status).toBe("ok");
    expect(fr.analytics).toMatchObject({ status: "error", error: "unavailable" });
    const em = (await open("&mock_google=empty")).api;
    await em.startGoogleConnect({ ga4: true });
    expect(await em.discoverGoogle()).toEqual({ search_console: { status: "none", items: [] }, analytics: { status: "none", items: [] } });
  });
});
