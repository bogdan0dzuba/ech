import { describe, expect, it, vi } from "vitest";
import { createHttpApi, normalizeTelegram } from "./client";
import { PROJECT_HEADER, setActiveProject } from "./project";

const view = { status: "none", consent_version: "2026-12-17.1" };
const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });

describe("API Telegram", () => {
  it("передает токен только в теле PUT и заголовок выбранного проекта во всех запросах", async () => {
    setActiveProject("project-a");
    try {
      const fetch = vi.fn().mockImplementation(async () => json(view));
      const api = createHttpApi("https://api.test", fetch as unknown as typeof globalThis.fetch);
      await api.getTelegramAccess();
      const input = { token: "123:secret", channel: "@example", consent: true, consent_version: view.consent_version };
      await api.saveTelegramAccess(input);
      await api.checkTelegramAccess();
      await api.disconnectTelegram();
      expect(fetch.mock.calls.map(([, init]) => init.method)).toEqual(["GET", "PUT", "POST", "DELETE"]);
      for (const [url, init] of fetch.mock.calls) {
        expect(url).not.toContain("secret");
        expect(init.headers[PROJECT_HEADER]).toBe("project-a");
        expect(JSON.stringify(init.headers)).not.toContain("secret");
      }
      expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual(input);
      expect(fetch.mock.calls[2][0]).toBe("https://api.test/api/connections/telegram/check");
    } finally {
      setActiveProject(null);
    }
  });

  it("передает версию подключения при изменении автокросспостинга", async () => {
    const fetch = vi.fn().mockImplementation(async () => json({ ...view, autopost_enabled: true, connection_version: "v1" }));
    const api = createHttpApi("https://api.test", fetch as unknown as typeof globalThis.fetch);
    const result = await api.setTelegramAutopost({ enabled: true, connection_version: "v1" });
    expect(result.autopost_enabled).toBe(true);
    expect(fetch.mock.calls[0][0]).toBe("https://api.test/api/connections/telegram/autopost");
    expect(fetch.mock.calls[0][1].method).toBe("PUT");
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ enabled: true, connection_version: "v1" });
  });

  it("отбрасывает секретные поля и отклоняет неизвестный статус", () => {
    expect(normalizeTelegram({ ...view, token: "secret" })).not.toHaveProperty("token");
    expect(() => normalizeTelegram({ status: "unknown" })).toThrow();
  });
});
