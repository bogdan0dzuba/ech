import { describe, expect, it } from "vitest";
import { createMockApi } from "./mock";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}

/** Демо должно отвечать как сервер (app/echo_api/site_health.py): подписи, единицы, пункты и статусы совпадают. */
describe("демо «Здоровье сайта» повторяет ответ сервера", () => {
  async function health(scenario = "connected", before?: (api: ReturnType<typeof createMockApi>) => Promise<void>) {
    const api = createMockApi(memoryStorage(), `?mock=${scenario}&mock_login=1`);
    await api.me();
    if (before) await before(api);
    return api.getSiteHealth();
  }
  const item = (h: Awaited<ReturnType<typeof health>>, source: string, key: string) => h.sources.find((s) => s.key === source)?.items.find((i) => i.key === key);

  it("подписи и единицы как у сервера", async () => {
    const h = await health();
    expect(item(h, "goals", "visits")?.label).toBe("Все визиты на сайт без фильтра роботов (все источники трафика)");
    expect(item(h, "goals", "visits_no_robots")?.label).toBe("Визиты на сайт без роботов (все источники трафика)");
    expect(item(h, "indexing", "pages_in_search")).toMatchObject({ label: "Страниц сайта в поиске", unit: "шт.", value: null });
  });

  it("проба: платформа и пункт «Метрика в коде главной»", async () => {
    const h = await health("connected", async (api) => void (await api.probeSite("https://ventprom.example")));
    expect(item(h, "probe", "engine")?.text).toBe("WordPress");
    expect(item(h, "probe", "metrika_in_code")?.text).toBe("Счетчик в коде главной совпадает с выбранным");
    const other = await health("connected", async (api) => void (await api.probeSite("https://foreign.example")));
    expect(item(other, "probe", "metrika_in_code")?.text).toBe("В коде главной другой счетчик");
    const none = await health("connected", async (api) => void (await api.probeSite("https://nocounter.example")));
    expect(item(none, "probe", "metrika_in_code")?.text).toMatch(/не найден/);
    const bitrix = await health("connected", async (api) => void (await api.probeSite("https://tagmanager.example")));
    expect(item(bitrix, "probe", "engine")?.text).toBe("Битрикс");
    expect(item(bitrix, "probe", "metrika_in_code")?.text).toMatch(/Определить не удалось/);
  });

  it("недоступный сайт: у пробы нет пунктов", async () => {
    const h = await health("connected", async (api) => void (await api.probeSite("https://down.example")));
    const probe = h.sources.find((s) => s.key === "probe");
    expect(probe).toMatchObject({ status: "no_data", reason: "site_unreachable", items: [] });
  });

  it("отозванное подключение: четыре источника Яндекса not_connected без чисел, скорость как была", async () => {
    const h = await health("connected", async (api) => void (await api.revokeYandex()));
    for (const key of ["connection", "webmaster", "indexing", "search", "goals"]) {
      expect(h.sources.find((s) => s.key === key)).toMatchObject({ status: "not_connected", items: [], observed_at: null, period: null });
    }
    expect(h.sources.find((s) => s.key === "speed")?.status).toBe("no_data");
  });
});

describe("демо «Здоровье сайта»: Google отдельным блоком (Issue #335)", () => {
  async function healthWith(search: string) {
    const api = createMockApi(memoryStorage(), search);
    await api.me();
    return api.getSiteHealth();
  }
  const source = (h: Awaited<ReturnType<typeof healthWith>>, key: string) => h.sources.find((s) => s.key === key);

  it("без подключения Google источники Google «нет данных», Яндекс не меняется", async () => {
    const h = await healthWith("?mock=connected&mock_login=1");
    expect(source(h, "google_search")).toMatchObject({ status: "no_data", reason: "google_not_connected", items: [], observed_at: null });
    expect(source(h, "google_traffic")).toMatchObject({ status: "no_data", reason: "google_not_connected" });
    expect(source(h, "search")?.origin).toBe("Яндекс Вебмастер");
  });

  it("у каждого источника Google своя подпись источника, это не Яндекс", async () => {
    const h = await healthWith("?mock=connected&mock_login=1");
    expect(source(h, "google_search")?.origin).toBe("Google Search Console");
    expect(source(h, "google_traffic")?.origin).toBe("Google Analytics 4");
    expect(source(h, "google_genai")?.origin).toBe("Google Search Console, генеративный поиск");
  });

  it("генеративный поиск Google без подключения «нет данных», а при подключении отдельный источник без позиции", async () => {
    const off = await healthWith("?mock=connected&mock_login=1");
    expect(source(off, "google_genai")).toMatchObject({ status: "no_data", reason: "google_not_connected", items: [] });
    const api = createMockApi(memoryStorage(), "?mock=connected&mock_login=1&mock_google=connected");
    await api.me();
    await api.saveGoogleSite({ gsc_site_url: "sc-domain:ventprom.example" });
    const on = await api.getSiteHealth();
    const gen = source(on, "google_genai");
    const search = source(on, "google_search");
    expect(gen?.status).toBe("ok");
    expect(gen?.items.map((i) => i.key)).toEqual(["impressions", "clicks", "ctr"]);
    expect(gen?.note).toMatch(/не складывается/);
    expect(search?.items.map((i) => i.key)).toContain("avg_position");
  });
});
