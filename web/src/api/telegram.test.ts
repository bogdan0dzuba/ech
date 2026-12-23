import { describe, expect, it, vi } from "vitest";
import { createHttpApi, normalizeTelegram } from "./client";
import { PROJECT_HEADER, setActiveProject } from "./project";

const view = { status: "none", consent_version: "2026-12-21.1" };
const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });

describe("API Telegram", () => {
  it("методы, адреса и заголовок выбранного проекта во всех запросах", async () => {
    setActiveProject("project-a");
    try {
      const fetch = vi.fn().mockImplementation(async () => json({ ...view, code: "kanal-x" }));
      const api = createHttpApi("https://api.test", fetch as unknown as typeof globalThis.fetch);
      const input = { found_at: "2026-12-21T10:00:00+00:00", consent: true, consent_version: view.consent_version };
      await api.getTelegramAccess();
      expect((await api.issueTelegramCode()).code).toBe("kanal-x");
      await api.confirmTelegram(input);
      await api.checkTelegramAccess();
      await api.setTelegramAutopost(false, null);
      await api.disconnectTelegram();
      const base = "https://api.test/api/connections/telegram";
      expect(fetch.mock.calls.map(([url, init]) => `${init.method} ${url}`)).toEqual([
        `GET ${base}`, `POST ${base}/code`, `POST ${base}/confirm`, `POST ${base}/check`, `PUT ${base}/autopost`, `DELETE ${base}`]);
      for (const [, init] of fetch.mock.calls) expect(init.headers[PROJECT_HEADER]).toBe("project-a");
      expect(JSON.parse(fetch.mock.calls[2][1].body)).toEqual(input);
      expect(JSON.parse(fetch.mock.calls[4][1].body)).toEqual({ enabled: false });
    } finally {
      setActiveProject(null);
    }
  });

  it("неизвестный статус это ошибка, чужой адрес и незнакомое состояние отбрасываются", () => {
    expect(() => normalizeTelegram({ status: "unknown" })).toThrow();
    expect(normalizeTelegram({ ...view, add_url: "javascript:alert(1)" }).add_url).toBeNull();
    expect(normalizeTelegram({ ...view, add_url: "https://t.me/bot?startchannel" }).add_url).toBe("https://t.me/bot?startchannel");
    expect(normalizeTelegram({ ...view, pending: { state: "new", expires_at: "x" } }).pending).toBeNull();
    expect(normalizeTelegram({ ...view, code: "kanal-x" })).not.toHaveProperty("code");
  });

  it("анонсы считаются включенными только по явному true", () => {
    expect(normalizeTelegram({ ...view, autopost: true }).autopost).toBe(true);
    for (const autopost of [undefined, null, "true", 1]) expect(normalizeTelegram({ ...view, autopost }).autopost).toBe(false);
  });

  it("решение об анонсах уходит вместе с тем, что показывал экран", async () => {
    const shown = { ...view, status: "active", autopost_version: "v1", site: "https://kuhni.example" };
    expect(normalizeTelegram(shown)).toMatchObject({ autopost_version: "v1", site: "https://kuhni.example" });
    const fetch = vi.fn().mockImplementation(async () => json(shown));
    await createHttpApi("https://api.test", fetch as unknown as typeof globalThis.fetch).setTelegramAutopost(true, "v1");
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ enabled: true, expected: "v1" });
  });

  it("без кода в ответе ошибка, а не пустой код на экране", async () => {
    const api = createHttpApi("https://api.test", vi.fn().mockResolvedValue(json(view)) as unknown as typeof globalThis.fetch);
    await expect(api.issueTelegramCode()).rejects.toThrow();
  });
});
