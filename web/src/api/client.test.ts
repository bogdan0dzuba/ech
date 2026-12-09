import { describe, expect, it, vi } from "vitest";
import { createHttpApi, normalizeMe } from "./client";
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

  it("проба сайта: POST с адресом в теле, GET последней пробы, null если проб не было, 429 как код", async () => {
    const view = { url: "https://a.ru", checked_at: null, status: "ok", reason: null, engine: "tilda", counters: { status: "found", ids: ["12345"] } };
    const f = vi.fn().mockResolvedValueOnce(json(view)).mockResolvedValueOnce(json(null)).mockResolvedValueOnce(json({ error: "rate_limited" }, 429));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect(await api.probeSite("a.ru")).toEqual(view);
    const [url, init] = f.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("https://api.test/api/site/probe");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ url: "a.ru" });
    expect(await api.getProbe()).toBeNull();
    expect((f.mock.calls[1] as [string, RequestInit])[1].method).toBe("GET");
    await expect(api.probeSite("a.ru")).rejects.toMatchObject({ code: "rate_limited", status: 429 });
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

  it("вход: POST с согласием, переходим только на https-адрес Яндекса", async () => {
    const f = vi.fn().mockResolvedValue(json({ url: "https://oauth.yandex.ru/authorize?x=1" }));
    expect(await createHttpApi("https://api.test", f as unknown as typeof fetch).startLogin()).toBe("https://oauth.yandex.ru/authorize?x=1");
    const [url, init] = f.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("https://api.test/auth/yandex/start");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ consent: true });
  });

  it.each(["https://evil.example/yandex.ru", "http://oauth.yandex.ru/a", "javascript:alert(1)", "https://notyandex.ru/a"])("чужой адрес входа %s не открываем", async (u) => {
    const f = vi.fn().mockResolvedValue(json({ url: u }));
    await expect(createHttpApi("https://api.test", f as unknown as typeof fetch).startLogin()).rejects.toMatchObject({ code: "bad_login_url" });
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

describe("форма /api/me", () => {
  const base = { connections: [], site: null };
  it("принимает форму PR 82 (роли сверху)", () => {
    const me = normalizeMe({ ...base, user: { id: "1", display_name: "И", yandex_login: "i" }, client: { id: "c", name: "К", slug: "k" }, platform_role: "admin", membership_role: "owner" });
    expect(me.platform_role).toBe("admin");
    expect(me.membership_role).toBe("owner");
  });
  it("принимает форму PR 77 (роли внутри user и client)", () => {
    const me = normalizeMe({ ...base, user: { id: "1", display_name: "И", yandex_login: "i", platform_role: "super_admin" }, client: { id: "c", name: "К", slug: "k", role: "member" } });
    expect(me.platform_role).toBe("super_admin");
    expect(me.membership_role).toBe("member");
    expect(me.client).toEqual({ id: "c", name: "К", slug: "k" });
  });
  it("нет клиента в ответе: ошибка no_client, а не пустой клиент", () => {
    expect(() => normalizeMe({ user: {}, client: null, connections: [] })).toThrowError(expect.objectContaining({ code: "no_client" }));
  });
  it("нет сведений о роли: клиент и не владелец, нет site: null", () => {
    const me = normalizeMe({ user: {}, client: {}, connections: [] });
    expect(me.platform_role).toBe("client");
    expect(me.membership_role).toBe("member");
    expect(me.site).toBeNull();
  });
  it("создание подключения тоже ведет только на адрес Яндекса", async () => {
    const f = vi.fn().mockResolvedValue(json({ url: "https://evil.example/" }));
    await expect(createHttpApi("https://api.test", f as unknown as typeof fetch).startConnect()).rejects.toMatchObject({ code: "bad_login_url" });
  });
});
