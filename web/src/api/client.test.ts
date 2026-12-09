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
  it("вход по почте: логин Яндекса null и почта проходят как есть", () => {
    const me = normalizeMe({ ...base, user: { id: "1", display_name: "И", yandex_login: null, email: "a@b.ru", yandex_linked: false }, client: { id: "c", name: "К", slug: "k" } });
    expect(me.user).toMatchObject({ yandex_login: null, email: "a@b.ru", yandex_linked: false });
  });
  it("has_password: true только при явном true, старый ответ без поля дает false", () => {
    const u = { id: "1", display_name: "И", yandex_login: null, email: "a@b.ru", yandex_linked: false };
    const c = { id: "c", name: "К", slug: "k" };
    expect(normalizeMe({ ...base, user: { ...u, has_password: true }, client: c }).user.has_password).toBe(true);
    expect(normalizeMe({ ...base, user: u, client: c }).user.has_password).toBe(false);
  });
  it("старый ответ без email и yandex_linked: вход был через Яндекс", () => {
    const me = normalizeMe({ ...base, user: { id: "1", display_name: "И", yandex_login: "i" }, client: { id: "c", name: "К", slug: "k" } });
    expect(me.user).toMatchObject({ yandex_login: "i", email: null, yandex_linked: true });
  });
});

describe("вход по почте: запросы", () => {
  const mk = (res: Response | Error) => vi.fn().mockImplementation(() => (res instanceof Error ? Promise.reject(res) : Promise.resolve(res)));
  it("способы входа: email=true только при явном true, сбой сети дает только Яндекс", async () => {
    expect(await createHttpApi("https://api.test", mk(json({ yandex: true, email: true })) as unknown as typeof fetch).authMethods()).toEqual({ yandex: true, email: true, password: false });
    expect(await createHttpApi("https://api.test", mk(json({ yandex: true })) as unknown as typeof fetch).authMethods()).toEqual({ yandex: true, email: false, password: false });
    expect(await createHttpApi("https://api.test", mk(new TypeError("offline")) as unknown as typeof fetch).authMethods()).toEqual({ yandex: true, email: false, password: false });
    expect(await createHttpApi("https://api.test", mk(json({ error: "x" }, 500)) as unknown as typeof fetch).authMethods()).toEqual({ yandex: true, email: false, password: false });
  });
  it("способы входа: password=true только при явном true", async () => {
    expect(await createHttpApi("https://api.test", mk(json({ yandex: true, email: true, password: true })) as unknown as typeof fetch).authMethods()).toEqual({ yandex: true, email: true, password: true });
    expect(await createHttpApi("https://api.test", mk(json({ yandex: true, email: true, password: "yes" })) as unknown as typeof fetch).authMethods()).toMatchObject({ password: false });
  });
  it("регистрация с паролем: пароль уходит в теле, без пароля поля нет; verify отдает password_set", async () => {
    const f = mk(json({ sent: true, resend_after: 60, expires_in: 900 }));
    await createHttpApi("https://api.test", f as unknown as typeof fetch).startEmailLogin("a@b.ru", "long-password");
    expect(JSON.parse(f.mock.calls[0][1].body)).toEqual({ email: "a@b.ru", consent: true, password: "long-password" });
    expect(await createHttpApi("https://api.test", mk(json({ ok: true, password_set: true })) as unknown as typeof fetch).verifyEmailLogin("123456")).toEqual({ password_set: true });
    expect(await createHttpApi("https://api.test", mk(json({ ok: true })) as unknown as typeof fetch).verifyEmailLogin("123456")).toEqual({ password_set: false });
  });
  it("вход по паролю: путь, тело с согласием; 401 bad_credentials не считается концом сессии", async () => {
    const f = mk(json({ ok: true }));
    await createHttpApi("https://api.test", f as unknown as typeof fetch).passwordLogin("a@b.ru", "long-password");
    const [url, init] = f.mock.calls[0];
    expect(url).toBe("https://api.test/auth/password/login");
    expect(init.credentials).toBe("include");
    expect(JSON.parse(init.body)).toEqual({ email: "a@b.ru", password: "long-password", consent: true });
    const un = vi.fn();
    const off = onUnauthorized(un);
    await expect(createHttpApi("https://api.test", mk(json({ error: "bad_credentials" }, 401)) as unknown as typeof fetch).passwordLogin("a@b.ru", "x")).rejects.toMatchObject({ code: "bad_credentials", status: 401 });
    expect(un).not.toHaveBeenCalled();
    off();
  });
  it("смена пароля: путь и тело; текущий пароль только если передан; коды ошибок", async () => {
    const f = vi.fn().mockImplementation(() => Promise.resolve(json({ ok: true })));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await api.setPassword("new-password-1");
    await api.setPassword("new-password-2", "old-password");
    expect(f.mock.calls[0][0]).toBe("https://api.test/api/account/password");
    expect(JSON.parse(f.mock.calls[0][1].body)).toEqual({ new_password: "new-password-1" });
    expect(JSON.parse(f.mock.calls[1][1].body)).toEqual({ new_password: "new-password-2", current_password: "old-password" });
    for (const [code, status] of [["bad_current_password", 400], ["weak_password", 422], ["email_required", 409], ["reauth_required", 403]] as const) {
      await expect(createHttpApi("https://api.test", mk(json({ error: code }, status)) as unknown as typeof fetch).setPassword("x")).rejects.toMatchObject({ code, status });
    }
  });
  it("запрос кода: тело с согласием, cookie включены", async () => {
    const f = mk(json({ sent: true, resend_after: 60, expires_in: 900 }));
    const r = await createHttpApi("https://api.test", f as unknown as typeof fetch).startEmailLogin("a@b.ru");
    expect(r).toEqual({ resend_after: 60, expires_in: 900 });
    const [url, init] = f.mock.calls[0];
    expect(url).toBe("https://api.test/auth/email/start");
    expect(init.credentials).toBe("include");
    expect(JSON.parse(init.body)).toEqual({ email: "a@b.ru", consent: true });
  });
  it("bad_code несет attempts_left, rate_limited несет retry_after", async () => {
    const a = createHttpApi("https://api.test", mk(json({ error: "bad_code", attempts_left: 2 }, 400)) as unknown as typeof fetch);
    await expect(a.verifyEmailLogin("111111")).rejects.toMatchObject({ code: "bad_code", status: 400, data: { attempts_left: 2 } });
    const b = createHttpApi("https://api.test", mk(json({ error: "rate_limited", retry_after: 30 }, 429)) as unknown as typeof fetch);
    await expect(b.startEmailLogin("a@b.ru")).rejects.toMatchObject({ code: "rate_limited", data: { retry_after: 30 } });
  });
  it("привязка почты и Яндекса: пути, merged и проверка адреса Яндекса", async () => {
    const f = mk(json({ ok: true, merged: true }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect(await api.verifyAccountEmail("123456")).toEqual({ merged: true });
    expect(f.mock.calls[0][0]).toBe("https://api.test/api/account/email/verify");
    expect(await createHttpApi("https://api.test", mk(json({ url: "https://oauth.yandex.ru/x" })) as unknown as typeof fetch).linkYandex()).toBe("https://oauth.yandex.ru/x");
    await expect(createHttpApi("https://api.test", mk(json({ url: "https://evil.example/" })) as unknown as typeof fetch).linkYandex()).rejects.toMatchObject({ code: "bad_login_url" });
  });
});

describe("боевой клиент: админы и регистрация", () => {
  const admin = { id: "u2", login: "anna", display_name: "Анна", platform_role: "admin", last_login_at: null, is_me: false };
  it("маршруты и тела запросов", async () => {
    const f = vi
      .fn()
      .mockResolvedValueOnce(json({ items: [admin], invites: [], fresh_until: null }))
      .mockResolvedValueOnce(json({ result: "granted", item: admin }))
      .mockResolvedValueOnce(json({ result: "invited", invite: { id: "i1", login: "x", created_at: "a", expires_at: "b" } }, 201))
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(json({ mode: "open", mode_source: "server", server_allowlist_count: 2, allowlist: [], fresh_until: null }))
      .mockResolvedValueOnce(json({ mode: "closed", mode_source: "interface", server_allowlist_count: 0, allowlist: [], fresh_until: "2026-12-09T10:00:00Z" }))
      .mockResolvedValueOnce(json({ id: "s1", login: "v", created_at: "a", used_at: null }, 201))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    const call = (n: number) => f.mock.calls[n] as [string, RequestInit];
    expect((await api.listAdmins()).items[0].login).toBe("anna");
    expect(call(0)[0]).toBe("https://api.test/api/admin/admins");
    expect(call(0)[1].method).toBe("GET");
    expect((await api.grantAdmin("anna")).result).toBe("granted");
    expect(JSON.parse(call(1)[1].body as string)).toEqual({ login: "anna" });
    expect((await api.grantAdmin("x")).result).toBe("invited");
    await api.revokeAdmin("u 2");
    expect(call(3)[0]).toBe("https://api.test/api/admin/admins/u%202");
    expect(call(3)[1].method).toBe("DELETE");
    await api.cancelAdminInvite("i1");
    expect(call(4)[0]).toBe("https://api.test/api/admin/admin-invites/i1");
    expect((await api.getSignup()).mode_source).toBe("server");
    expect((await api.setSignupMode("closed")).mode).toBe("closed");
    expect(call(6)[1].method).toBe("PUT");
    expect(JSON.parse(call(6)[1].body as string)).toEqual({ mode: "closed" });
    expect((await api.addSignupLogin("v")).used_at).toBeNull();
    expect(call(7)[0]).toBe("https://api.test/api/admin/signup/allowlist");
    await api.removeSignupLogin("s1");
    expect(call(8)[0]).toBe("https://api.test/api/admin/signup/allowlist/s1");
  });

  it("403 super_admin_only и reauth_required приходят кодом", async () => {
    const f = vi.fn().mockResolvedValueOnce(json({ error: "super_admin_only" }, 403)).mockResolvedValueOnce(json({ error: "reauth_required" }, 403));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await expect(api.listAdmins()).rejects.toMatchObject({ code: "super_admin_only", status: 403 });
    await expect(api.grantAdmin("x")).rejects.toMatchObject({ code: "reauth_required", status: 403 });
  });

  it("неожиданный ответ: bad_response, лишние поля не проходят", async () => {
    const f = vi
      .fn()
      .mockResolvedValueOnce(json({ items: "нет" }))
      .mockResolvedValueOnce(json({ result: "unknown" }))
      .mockResolvedValueOnce(json({ mode: "wide-open", allowlist: [] }))
      .mockResolvedValueOnce(json({ items: [{ ...admin, secret: "x" }], invites: [] }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await expect(api.listAdmins()).rejects.toMatchObject({ code: "bad_response" });
    await expect(api.grantAdmin("x")).rejects.toMatchObject({ code: "bad_response" });
    await expect(api.getSignup()).rejects.toMatchObject({ code: "bad_response" });
    const t = await api.listAdmins();
    expect(t.fresh_until).toBeNull();
    expect(t.items[0]).not.toHaveProperty("secret");
  });
});

