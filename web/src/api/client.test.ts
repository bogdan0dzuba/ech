import { describe, expect, it, vi } from "vitest";
import { createHttpApi } from "./client";
import { onUnauthorized } from "./events";
import { ApiRequestError } from "./types";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("боевой клиент API", () => {
  it("шлет cookie (credentials: include) и не кладет секреты в заголовки", async () => {
    const f = vi.fn().mockResolvedValue(json({ ok: 1 }));
    await createHttpApi("https://api.test", f as unknown as typeof fetch).discover();
    const [url, init] = f.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("https://api.test/api/connections/yandex/discover");
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("include");
    expect(Object.keys(init.headers as object).map((h) => h.toLowerCase())).not.toContain("authorization");
  });

  it("me(): 401 означает «не вошли», а не ошибку", async () => {
    const f = vi.fn().mockResolvedValue(json({ error: "unauthorized" }, 401));
    expect(await createHttpApi("https://api.test", f as unknown as typeof fetch).me()).toBeNull();
  });

  it("ошибка сервера превращается в код из {error}", async () => {
    const f = vi.fn().mockResolvedValue(json({ error: "invalid_url" }, 422));
    await expect(createHttpApi("https://api.test", f as unknown as typeof fetch).saveSite({ url: "x", engine: "unknown", metrika_counter_id: null, webmaster_host_id: null })).rejects.toMatchObject({
      code: "invalid_url",
      status: 422,
    });
  });

  it("сбой сети дает код network", async () => {
    const f = vi.fn().mockRejectedValue(new TypeError("fail"));
    const e = await createHttpApi("https://api.test", f as unknown as typeof fetch).getBrief().catch((x) => x);
    expect(e).toBeInstanceOf(ApiRequestError);
    expect(e.code).toBe("network");
  });

  it("бриф сохраняется частями: тело {data: patch}", async () => {
    const f = vi.fn().mockResolvedValue(json({ data: { company: "A" }, updated_at: null }));
    await createHttpApi("https://api.test", f as unknown as typeof fetch).saveBrief({ company: "A" });
    const [, init] = f.mock.calls[0] as [string, RequestInit];
    expect(init.method).toBe("PUT");
    expect(JSON.parse(init.body as string)).toEqual({ data: { company: "A" } });
  });

  it("ссылка входа несет согласие consent=1", () => {
    expect(createHttpApi("https://api.test").loginUrl()).toBe("https://api.test/auth/yandex/start?consent=1");
  });

  it("401 на любом запросе кроме проверки входа сообщает «сессия закончилась»", async () => {
    const cb = vi.fn();
    const off = onUnauthorized(cb);
    const f = vi.fn().mockResolvedValue(json({ error: "unauthorized" }, 401));
    await createHttpApi("https://api.test", f as unknown as typeof fetch).getBrief().catch(() => {});
    off();
    expect(cb).toHaveBeenCalledTimes(1);
  });
});
