import { beforeEach, describe, expect, it } from "vitest";
import type { DiscoverResponse, Site } from "./api/types";
import { clearDiscoverCache, DISCOVER_FRESH_MS, getDiscover, isGoogleDiscover, isYandexDiscover, putDiscover, withSelected, withSelectedGoogle } from "./discoverCache";

const NOW = 1_800_000_000_000;
const data: DiscoverResponse = {
  metrika: { status: "ok", items: [{ id: "111", name: "Сайт", site: "a.example", selected: false }, { id: "222", name: "Другой", site: "b.example", selected: true }] },
  webmaster: { status: "ok", items: [{ id: "h1", url: "https://a.example", verified: true, selected: false }] },
};
const site = (over: Partial<Site> = {}): Site => ({ url: "https://a.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null, ...over });

beforeEach(() => {
  sessionStorage.clear();
  clearDiscoverCache();
});

describe("последний ответ поиска ресурсов (Issue #576)", () => {
  it("моложе 15 секунд свежий, дольше нет; до 30 минут отдается как прежний, позже забыт", () => {
    putDiscover("yandex", "k", data, NOW);
    expect(getDiscover("yandex", "k", isYandexDiscover, NOW + DISCOVER_FRESH_MS - 1)?.fresh).toBe(true);
    expect(getDiscover("yandex", "k", isYandexDiscover, NOW + DISCOVER_FRESH_MS)?.fresh).toBe(false);
    expect(getDiscover("yandex", "k", isYandexDiscover, NOW + 29 * 60_000)).not.toBeNull();
    expect(getDiscover("yandex", "k", isYandexDiscover, NOW + 31 * 60_000)).toBeNull();
    expect(getDiscover("yandex", "k", isYandexDiscover, NOW - 1)).toBeNull(); // часы ушли назад
  });

  it("ключ и поставщик разделяют ответы: чужой клиент или Google не получает чужое", () => {
    putDiscover("yandex", "c1|t|https://a.example", data, NOW);
    expect(getDiscover("yandex", "c2|t|https://a.example", isYandexDiscover, NOW)).toBeNull();
    expect(getDiscover("google", "c1|t|https://a.example", isGoogleDiscover, NOW)).toBeNull();
  });

  it("переживает обновление страницы (вкладка), а память страницы после перезагрузки пуста", () => {
    putDiscover("yandex", "k", data, NOW);
    // перезагрузка: память страницы потеряна, вкладка осталась
    const raw = sessionStorage.getItem("echo.discover:yandex:k");
    expect(raw).not.toBeNull();
    clearDiscoverCache();
    sessionStorage.setItem("echo.discover:yandex:k", raw!);
    expect(getDiscover("yandex", "k", isYandexDiscover, NOW + 1)?.fresh).toBe(true);
  });

  it("испорченная или чужой формы запись не принимается и не ломает", () => {
    sessionStorage.setItem("echo.discover:yandex:k", "{не json");
    expect(getDiscover("yandex", "k", isYandexDiscover, NOW)).toBeNull();
    sessionStorage.setItem("echo.discover:yandex:k", JSON.stringify({ at: NOW, data: { metrika: 5 } }));
    expect(getDiscover("yandex", "k", isYandexDiscover, NOW)).toBeNull();
    sessionStorage.setItem("echo.discover:yandex:k", JSON.stringify({ at: "вчера", data }));
    expect(getDiscover("yandex", "k", isYandexDiscover, NOW)).toBeNull();
  });

  it("clearDiscoverCache (выход, 401) стирает и память, и вкладку, чужие ключи вкладки не трогает", () => {
    putDiscover("yandex", "k", data, NOW);
    putDiscover("google", "k", { search_console: { status: "none", items: [] }, analytics: { status: "none", items: [] } }, NOW);
    sessionStorage.setItem("echo.returnTo", "x");
    clearDiscoverCache();
    expect(getDiscover("yandex", "k", isYandexDiscover, NOW)).toBeNull();
    expect(getDiscover("google", "k", isGoogleDiscover, NOW)).toBeNull();
    expect(sessionStorage.getItem("echo.returnTo")).toBe("x");
    expect(Object.keys(sessionStorage).some((k) => k.startsWith("echo.discover:"))).toBe(false);
  });

  it("отметка «выбрано» пересчитывается по сайту проекта, а не берется из старого ответа", () => {
    const r = withSelected(data, site({ metrika_counter_id: "111", webmaster_host_id: "h1" }));
    expect(r.metrika.items.map((c) => c.selected)).toEqual([true, false]);
    expect(r.webmaster.items.map((h) => h.selected)).toEqual([true]);
    const none = withSelected(data, site());
    expect(none.metrika.items.every((c) => c.selected === false)).toBe(true);
    expect(withSelected(data, null).webmaster.items[0].selected).toBe(false);
    expect(data.metrika.items[1].selected).toBe(true); // исходный ответ не изменен
  });

  it("то же для Google: сайт Search Console и ресурс GA4", () => {
    const g = {
      search_console: { status: "ok" as const, items: [{ site_url: "sc-domain:a.example", permission: "owner", verified: true, selected: false }] },
      analytics: { status: "none" as const, items: [] as [] },
    };
    const r = withSelectedGoogle(g, site({ gsc_site_url: "sc-domain:a.example" }));
    expect(r.search_console.items[0].selected).toBe(true);
    expect(r.analytics.status).toBe("none");
  });
});
