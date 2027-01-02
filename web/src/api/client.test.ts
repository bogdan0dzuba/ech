import { describe, expect, it, vi } from "vitest";
import { LOOKUP_PATHS, ME_WAIT_MS, createHttpApi, isGithubUrl, isGoogleUrl, normalizeAppPage, normalizeRepoAccess, normalizeGoogleCheck, normalizeGoogleDiscover, normalizeLeadGoals, normalizeMe, normalizeProjectList, normalizeRepoFormatSuggestion, normalizeSiteConnections, normalizeWebmaster, normalizeWordPress } from "./client";
import { errorText } from "../errors";
import { repoStateNote } from "../repoAccess";
import { onLeftUnsaved, onProjectChanged, onProjectLost, onUnauthorized } from "./events";
import { PROJECT_HEADER, activeProject, setActiveProject, setTabView } from "./project";
import { ApiRequestError } from "./types";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("боевой клиент API", () => {
  it("подключения сайта: ссылка только http(s), старый сервер без новых полей не ломает список", () => {
    const row = { key: "telegram", state: "on", name: "Новости", kind: null, checked_at: null, checked: null, note: null, optional: false };
    const got = normalizeSiteConnections({ items: [{ ...row, url: "https://t.me/news", autopost: false }, { ...row, url: "javascript:alert(1)", autopost: "да" }, row] });
    expect(got.map((c) => [c.url, c.autopost])).toEqual([["https://t.me/news", false], [null, null], [null, null]]);
  });

  it("цели-заявки: выбор сервера отмечен, сервер без этого поля считается выбором человека", () => {
    const raw = { counter_id: "777", goals: [], missing: ["8"], max: 19 };
    expect([{ ...raw, auto: true }, { ...raw, auto: "да" }, raw].map((r) => normalizeLeadGoals(r).auto)).toEqual([true, false, false]);
  });

  it("санкции Google: адреса только Search Console и только оба, отметка с датой, чужое не пропускаем", async () => {
    const base = "https://search.google.com/search-console/", links = { actions: `${base}manual-actions?resource_id=x`, security: `${base}security-issues?resource_id=x` };
    const last = { at: "2026-12-30T08:00:00Z", result: "found", note: "Спам" };
    expect(normalizeGoogleCheck({ links, last })).toEqual({ links, last });
    expect(normalizeGoogleCheck({ links: null, last: null })).toEqual({ links: null, last: null });
    for (const bad of ["javascript:alert(1)", "https://search.google.com.evil.example/search-console/", null]) {
      expect(normalizeGoogleCheck({ links: { ...links, actions: bad }, last: null }).links).toBeNull();
      expect(normalizeGoogleCheck({ links: { ...links, security: bad }, last: null }).links).toBeNull();
    }
    for (const bad of [{ ...last, result: "новое" }, { ...last, at: null }]) expect(normalizeGoogleCheck({ links, last: bad }).last).toBeNull();
    const f = vi.fn().mockImplementation(async () => json({ links, last, paused_now: true }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect(await api.markGoogleCheck("a/b", "found", "Спам")).toEqual({ links, last, paused_now: true });
    expect(f.mock.calls[0][0]).toBe("https://api.test/api/admin/clients/a%2Fb/google-check");
    expect(JSON.parse(f.mock.calls[0][1].body)).toEqual({ result: "found", note: "Спам" });
    await api.markGoogleCheck("1", "clean");
    expect(JSON.parse(f.mock.calls[1][1].body)).toEqual({ result: "clean", note: "" });
  });

  it("дополнительное право Вебмастера запрашиваем только по отдельной кнопке", async () => {
    const f = vi.fn().mockImplementation(async () => json({ url: "https://oauth.yandex.ru/authorize?x=1" }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await api.startConnect();
    expect(f.mock.calls[0][1].body).toBeUndefined();
    await api.startConnect({ webmasterAccess: "statistics" });
    expect(f.mock.calls[1][0]).toBe("https://api.test/api/connections/yandex/start");
    expect(JSON.parse(f.mock.calls[1][1].body)).toEqual({ webmaster_access: "statistics" });
    await api.startConnect();
    expect(f.mock.calls[2][1].body).toBeUndefined();
  });

  it("согласие на правку сайта уходит с адресом, который видел человек", async () => {
    const f = vi.fn().mockImplementation(async () => json({ available: true }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await api.setSiteEditEnabled(true, "https://shop.ru");
    expect(f.mock.calls[0][0]).toBe("https://api.test/api/site/edit/permission");
    expect(JSON.parse(f.mock.calls[0][1].body)).toEqual({ enabled: true, confirm: true, site: "https://shop.ru" });
  });

  it("старые записи: разрешение уходит с версией текста и сайтом, действия сотрудника идут на клиента, поля ответа не теряются", async () => {
    const raw = { available: true, old: { open: true, enabled: true, allowed: true, auto: true, text: true, retire: null, current: true }, edits: [{ id: "o 1", publication_id: null, old: true, status: "proposed", before_sha: "s", can_approve: true, field: "link", link: { url: "https://shop.ru/b/", title: "Б", words: "б", before: "а ", after: ".", line: true } }] };
    const f = vi.fn().mockImplementation(async () => json(raw));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    const got = await api.setOldPosts(true, { version: "v", site: "https://shop.ru" });
    await api.setOldPosts(false);
    expect(got.old).toEqual({ open: true, enabled: true, allowed: true, auto: true, text: true, retire: null, current: true });
    expect(got.edits[0]).toMatchObject({ old: true, publication_id: "", can_approve: true, field: "link", link: raw.edits[0].link });
    const own = api.clientOldPosts("c 1");
    await own.getOldPosts();
    await own.proposeOldPost({ url: "https://shop.ru/a/", field: "excerpt", value: "x" });
    await own.actOldPost(got.edits[0], "approve");
    await own.actOldPost(got.edits[0], "rollback");
    const base = "https://api.test/api/admin/clients/c%201/site-edit";
    expect(f.mock.calls.map(([url, init]) => [init.method, url, init.body && JSON.parse(init.body)])).toEqual([
      ["PUT", "https://api.test/api/site/edit/old-posts", { enabled: true, version: "v", site: "https://shop.ru" }],
      ["PUT", "https://api.test/api/site/edit/old-posts", { enabled: false }],
      ["GET", base, undefined],
      ["POST", `${base}/proposals`, { url: "https://shop.ru/a/", field: "excerpt", value: "x" }],
      ["POST", `${base}/o%201/approve`, { before_sha: "s" }],
      ["POST", `${base}/o%201/rollback`, undefined],
    ]);
    f.mockImplementation(async () => json({ old: { open: 1, enabled: "да" }, edits: [{ id: "x" }] }));
    expect(await api.getSiteEdit()).toMatchObject({ old: { open: false, enabled: false, allowed: false, auto: false, text: false, retire: "retire_tick", current: false }, edits: [{ old: false, auto: false, retire: null }] });
  });

  it("новый текст старой записи: адреса запросов, непонятное в ответе показывается простым текстом", async () => {
    const f = vi.fn().mockImplementation(async () => json({ url: "https://shop.ru/a/", title: "А", words: 7, draft: "## Т", min: 500, max: 100000, blocks: [{ kind: "h", text: "Т" }, { kind: "script", text: "x" }], inserts: [{ n: 1, what: "видео" }, { n: 2, what: "картинка", must: false }] }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    const own = api.clientOldPosts("c 1");
    expect(await own.readOldPost("https://shop.ru/a/")).toEqual({
      url: "https://shop.ru/a/", title: "А", words: 7, draft: "## Т", min: 500, max: 100000, inserts: [{ n: 1, what: "видео", must: true }, { n: 2, what: "картинка", must: false }],
      blocks: [{ kind: "h", text: "Т", n: 0 }, { kind: "p", text: "x", n: 0 }],
    });
    f.mockImplementation(async () => json({ before: [{ kind: "insert", text: "видео", n: 2 }], after: "x", dropped: ["картинка", 1] }));
    const pair = { before: [{ kind: "insert", text: "видео", n: 2 }], after: [], dropped: ["картинка"], moved: [] };
    expect([await own.oldPostText("o 1"), await api.getSiteEditText("o 1")]).toEqual([pair, pair]);
    expect(f.mock.calls.map(([url, init]) => [init.method, url, init.body && JSON.parse(init.body)])).toEqual([
      ["POST", "https://api.test/api/admin/clients/c%201/site-edit/text", { url: "https://shop.ru/a/" }],
      ["GET", "https://api.test/api/admin/clients/c%201/site-edit/o%201/text", undefined],
      ["GET", "https://api.test/api/site/edit/o%201/text", undefined],
    ]);
  });

  it("/api/me не отвечает или обрывается на теле: отказ «timeout», а не вечная заставка; свои отказы прежние", async () => {
    vi.useFakeTimers();
    try {
      const abort = (init: RequestInit) => new Promise<never>((_, no) => init.signal!.addEventListener("abort", () => no(new DOMException("x", "AbortError"))));
      const silent = createHttpApi("https://api.test", ((_: string, init: RequestInit) => abort(init)) as unknown as typeof fetch);
      const half = createHttpApi("https://api.test", (async (_: string, init: RequestInit) => ({ ok: true, status: 200, headers: new Headers(), json: () => abort(init) })) as unknown as typeof fetch);
      for (const api of [silent, half]) {
        const got = api.me(undefined, true).catch((e: unknown) => e);
        await vi.advanceTimersByTimeAsync(ME_WAIT_MS);
        const e = await got;
        expect(e).toMatchObject({ code: "timeout", status: 0 });
        expect(errorText(e)).toBe("Сервер не ответил вовремя. Проверьте интернет и повторите.");
      }
      // кабинет уже открыт: медленный ответ ждем дальше
      let done = false;
      void silent.me().catch(() => undefined).finally(() => { done = true; });
      await vi.advanceTimersByTimeAsync(ME_WAIT_MS * 4);
      expect(done).toBe(false);
      const down = createHttpApi("https://api.test", (async () => { throw new TypeError("Failed to fetch"); }) as unknown as typeof fetch);
      await expect(down.me(undefined, true)).rejects.toMatchObject({ code: "network" });
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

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

  it("ответ 500 показывается своим текстом, а не «Нет связи» (Issue #1385)", async () => {
    const api = createHttpApi("https://api.test", vi.fn(async () => json({ error: "internal_error" }, 500)));
    const e = await api.me(undefined, true).catch((x: unknown) => x);
    expect(e).toMatchObject({ code: "internal_error", status: 500 });
    expect(errorText(e)).toBe("Сервер не смог выполнить запрос. Повторите чуть позже.");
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

  it("отказ брифа несет поле и предел (too_long), чужие значения отбрасываются", async () => {
    const f = vi.fn().mockResolvedValue(json({ error: "too_long", field: "company", limit: 5000 }, 422));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await expect(api.saveBrief({ company: "A" })).rejects.toMatchObject({ code: "too_long", status: 422, data: { field: "company", limit: 5000 } });
    const g = vi.fn().mockResolvedValue(json({ error: "too_long", field: "company", limit: "много" }, 422));
    const e = await createHttpApi("https://api.test", g as unknown as typeof fetch).saveBrief({ company: "A" }).catch((x) => x);
    expect(e.data.limit).toBeUndefined();
  });

  it("вход: POST с согласием, переходим только на https-адрес Яндекса", async () => {
    const f = vi.fn().mockResolvedValue(json({ url: "https://oauth.yandex.ru/authorize?x=1" }));
    expect(await createHttpApi("https://api.test", f as unknown as typeof fetch).startLogin(true)).toBe("https://oauth.yandex.ru/authorize?x=1");
    const [url, init] = f.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("https://api.test/auth/yandex/start");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ consent: true, offer: true });
  });

  it("подключение Google: без флага тела нет, с флагом тело {ga4: true} (сервер просит оба права при любом теле, решение владельца 19.12.2026)", async () => {
    const u = "https://accounts.google.com/o/oauth2/v2/auth?x=1";
    const f = vi.fn().mockImplementation(async () => json({ url: u }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect(await api.startGoogleConnect()).toBe(u);
    const [url, init] = f.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("https://api.test/api/connections/google/start");
    expect(init.method).toBe("POST");
    expect(init.body === undefined || JSON.parse(String(init.body)).ga4 !== true).toBe(true);
    await api.startGoogleConnect({ ga4: true });
    const [, init2] = f.mock.calls[1] as [string, RequestInit];
    expect(JSON.parse(init2.body as string)).toEqual({ ga4: true });
  });

  it.each(["https://evil.example/yandex.ru", "http://oauth.yandex.ru/a", "javascript:alert(1)", "https://notyandex.ru/a"])("чужой адрес входа %s не открываем", async (u) => {
    const f = vi.fn().mockResolvedValue(json({ url: u }));
    await expect(createHttpApi("https://api.test", f as unknown as typeof fetch).startLogin(true)).rejects.toMatchObject({ code: "bad_login_url" });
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
  it("admin_sections: список строк берется как есть, нет поля или не список = пусто", () => {
    const raw = { ...base, user: { id: "1", display_name: "И", yandex_login: "i" }, client: { id: "c", name: "К", slug: "k" } };
    expect(normalizeMe({ ...raw, platform_role: "admin", admin_sections: ["finance", "ai_keys"] }).admin_sections).toEqual(["finance", "ai_keys"]);
    expect(normalizeMe({ ...raw, platform_role: "super_admin", admin_sections: [] }).admin_sections).toEqual([]);
    expect(normalizeMe({ ...raw, platform_role: "admin" }).admin_sections).toEqual([]);
    expect(normalizeMe({ ...raw, platform_role: "admin", admin_sections: "finance" }).admin_sections).toEqual([]);
    expect(normalizeMe({ ...raw, platform_role: "admin", admin_sections: ["audit", 5, null] }).admin_sections).toEqual(["audit"]);
  });
  it("start_page: ключ берется как есть, нет поля или не строка = не выбрана", () => {
    const raw = { ...base, user: { id: "1", display_name: "И", yandex_login: "i" }, client: { id: "c", name: "К", slug: "k" } };
    expect(normalizeMe({ ...raw, start_page: "receipts" }).start_page).toBe("receipts");
    expect(normalizeMe(raw).start_page).toBeNull();
    expect(normalizeMe({ ...raw, start_page: 5 }).start_page).toBeNull();
  });
  it("создание подключения тоже ведет только на адрес Яндекса", async () => {
    const f = vi.fn().mockResolvedValue(json({ url: "https://evil.example/" }));
    await expect(createHttpApi("https://api.test", f as unknown as typeof fetch).startConnect()).rejects.toMatchObject({ code: "bad_login_url" });
  });
  it("вход по почте: логин Яндекса null и почта проходят как есть", () => {
    const me = normalizeMe({ ...base, user: { id: "1", display_name: "И", yandex_login: null, email: "a@b.ru", yandex_linked: false }, client: { id: "c", name: "К", slug: "k" } });
    expect(me.user).toMatchObject({ yandex_login: null, email: "a@b.ru", yandex_linked: false });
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
  it("способы входа: пароль только вместе с почтой (Issue #889)", async () => {
    const m = (body: unknown) => createHttpApi("https://api.test", mk(json(body)) as unknown as typeof fetch).authMethods();
    expect(await m({ yandex: true, email: true, password: true })).toEqual({ yandex: true, email: true, password: true });
    expect(await m({ yandex: true, email: false, password: true })).toEqual({ yandex: true, email: false, password: false });
    expect(await m({ yandex: true, email: true, password: "yes" })).toEqual({ yandex: true, email: true, password: false });
  });
  it("вход по паролю: тело с согласием; ответ входа по коду несет created и password_offer", async () => {
    const f = mk(json({ ok: true }));
    await createHttpApi("https://api.test", f as unknown as typeof fetch).loginPassword("a@b.ru", "пароль из слов 1");
    const [url, init] = f.mock.calls[0];
    expect(url).toBe("https://api.test/auth/email/password");
    expect(init.credentials).toBe("include");
    expect(JSON.parse(init.body)).toEqual({ email: "a@b.ru", password: "пароль из слов 1", consent: true });
    const v = createHttpApi("https://api.test", mk(json({ ok: true, created: true, password_offer: true })) as unknown as typeof fetch);
    expect(await v.verifyEmailLogin("123456", true)).toEqual({ created: true, password_offer: true });
    const old = createHttpApi("https://api.test", mk(json({ ok: true })) as unknown as typeof fetch);
    expect(await old.verifyEmailLogin("123456", false)).toEqual({ created: false, password_offer: false });
  });
  it("способы входа и сеансы: разбор ответа, пароль только при текущем, без лишних полей", async () => {
    const lm = createHttpApi("https://api.test", mk(json({
      yandex: { linked: true, login: "ivan" }, email: { address: "a@b.ru" }, password: { set: true, set_at: "2026-12-18T10:00:00Z" },
      available: { email: true, password: true }, fresh_until: null, can_unlink: { yandex: true, email: "да" },
    })) as unknown as typeof fetch);
    expect(await lm.loginMethods()).toEqual({
      yandex: { linked: true, login: "ivan" }, email: { address: "a@b.ru" }, password: { set: true, set_at: "2026-12-18T10:00:00Z" },
      available: { email: true, password: true }, password_needs_totp: false, fresh_until: null, can_unlink: { yandex: true, email: false },
    });
    const f = vi.fn().mockImplementation(() => Promise.resolve(json({ ok: true, sessions_ended: 2 })));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect(await api.setPassword("новый пароль 1")).toEqual({ sessions_ended: 2 });
    expect(JSON.parse(f.mock.calls[0][1].body)).toEqual({ password: "новый пароль 1" });
    await api.setPassword("новый пароль 1", "старый пароль");
    expect(JSON.parse(f.mock.calls[1][1].body)).toEqual({ password: "новый пароль 1", current_password: "старый пароль" });
    const s = createHttpApi("https://api.test", mk(json({ sessions: [{ id: "a", current: true, method: "email", device: null, created_at: null, last_seen_at: null }, { bad: 1 }] })) as unknown as typeof fetch);
    expect(await s.listSessions()).toEqual([{ id: "a", current: true, method: "email", device: null, created_at: null, last_seen_at: null }]);
    const e = mk(json({ ok: true }));
    await createHttpApi("https://api.test", e as unknown as typeof fetch).endSession("a/b");
    expect(e.mock.calls[0][0]).toBe("https://api.test/api/account/sessions/a%2Fb/end");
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
    await expect(a.verifyEmailLogin("111111", false)).rejects.toMatchObject({ code: "bad_code", status: 400, data: { attempts_left: 2 } });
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
  it("разделы: каталог и sections в списке, PUT /sections с полным набором", async () => {
    const cat = { key: "finance", label: "ДДС и финансы", hint: "Остатки", default_for_admin: false, grantable: true };
    const f = vi
      .fn()
      .mockResolvedValueOnce(json({ items: [{ ...admin, sections: ["clients"] }, { ...admin, id: "u3" }], invites: [], catalog: [cat, { key: "team", label: "Команда", hint: "", grantable: false }, { label: "без ключа" }, "мусор"], fresh_until: null }))
      .mockResolvedValueOnce(json({ ...admin, sections: ["clients", "finance"] }))
      .mockResolvedValueOnce(json({ error: "unknown_section" }, 400));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    const call = (n: number) => f.mock.calls[n] as [string, RequestInit];
    const t = await api.listAdmins();
    expect(t.items[0].sections).toEqual(["clients"]);
    expect(t.items[1].sections).toEqual([]);
    expect(t.catalog).toEqual([cat, { key: "team", label: "Команда", hint: "", default_for_admin: false, grantable: false }]);
    const saved = await api.setAdminSections("u 2", ["clients", "finance"]);
    expect(saved.sections).toEqual(["clients", "finance"]);
    expect(call(1)[0]).toBe("https://api.test/api/admin/admins/u%202/sections");
    expect(call(1)[1].method).toBe("PUT");
    expect(JSON.parse(call(1)[1].body as string)).toEqual({ sections: ["clients", "finance"] });
    await expect(api.setAdminSections("u2", ["zzz"])).rejects.toMatchObject({ code: "unknown_section", status: 400 });
  });

  it("список без каталога: catalog пуст, а не ошибка", async () => {
    const f = vi.fn().mockResolvedValueOnce(json({ items: [admin], invites: [], fresh_until: null }));
    const t = await createHttpApi("https://api.test", f as unknown as typeof fetch).listAdmins();
    expect(t.catalog).toEqual([]);
  });

  it("маршруты и тела запросов", async () => {
    const f = vi
      .fn()
      .mockResolvedValueOnce(json({ items: [admin], invites: [], fresh_until: null }))
      .mockResolvedValueOnce(json({ result: "granted", item: admin }))
      .mockResolvedValueOnce(json({ result: "invited", invite: { id: "i1", login: "x", created_at: "a", expires_at: "b", mail_status: "accepted" } }, 201))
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
    expect(await api.grantAdmin("x")).toMatchObject({ result: "invited", invite: { mail_status: "accepted" } });
    await api.revokeAdmin("u 2", ["c/1", "c2"]);
    expect(call(3)[0]).toBe("https://api.test/api/admin/admins/u%202?keep=c%2F1&keep=c2");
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

describe("«Проверить права» в Вебмастере", () => {
  it("исход чтения доходит до экрана, незнакомый это «нет данных» (№1206)", () => {
    expect(["ok", "refused", "pending", "unknown", "other"].map((read) => normalizeWebmaster({ state: "verified", read }).read)).toEqual(["ok", "refused", "pending", "unknown", null]);
  });
});

describe("доступ к WordPress", () => {
  const view = { status: "connected", site_url: "https://a.ru/blog", username: "echo-ai", can_reconcile: true, can_retire: true, app_password_confirmed: true, reason: null, checked_at: "2026-12-14T10:00:00Z", updated_at: null };

  it("normalizeWordPress копирует только известные поля и не пропускает пароль", () => {
    const n = normalizeWordPress({ ...view, app_password: "abcd efgh", secret: "x" });
    expect(n).toEqual({ ...view, section: null, sections: null });
    expect(JSON.stringify(n)).not.toContain("abcd");
    expect(normalizeWordPress({ ...view, problem: "network" }).problem).toBe("network");
    const chosen = normalizeWordPress({ ...view, section: { source: "auto", id: 7, name: "Статьи", x: 1 }, sections: [{ id: 7, name: "Статьи", count: 43, x: 1 }, { id: "8", name: "Б" }, null] });
    expect(chosen.section).toEqual({ source: "auto", id: 7, name: "Статьи" });
    expect(chosen.sections).toEqual([{ id: 7, name: "Статьи", count: 43 }]);
    expect(normalizeWordPress({ status: "strange" }).status).toBe("not_connected");
    expect(normalizeWordPress({})).toMatchObject({ status: "not_connected", site_url: null, can_reconcile: false, can_retire: false });
    expect(() => normalizeWordPress(null)).toThrow();
  });

  it("методы: GET, PUT с телом, POST check, DELETE с remote_revoked, коды ошибок", async () => {
    const f = vi
      .fn()
      .mockResolvedValueOnce(json(view))
      .mockResolvedValueOnce(json(view))
      .mockResolvedValueOnce(json(view))
      .mockResolvedValueOnce(json({ remote_revoked: false }))
      .mockResolvedValueOnce(json({ error: "excessive_rights" }, 422))
      .mockResolvedValueOnce(json({ error: "not_connected" }, 409));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect((await api.getWordPressAccess()).username).toBe("echo-ai");
    await api.saveWordPressAccess({ username: "echo-ai", app_password: "aaaa bbbb" });
    const [url, init] = f.mock.calls[1] as [string, RequestInit];
    expect(url).toBe("https://api.test/api/connections/wordpress");
    expect(init.method).toBe("PUT");
    expect(JSON.parse(init.body as string)).toEqual({ username: "echo-ai", app_password: "aaaa bbbb", path: "" });
    await api.checkWordPressAccess();
    expect((f.mock.calls[2] as [string, RequestInit])[0]).toBe("https://api.test/api/connections/wordpress/check");
    expect(await api.disconnectWordPress()).toEqual({ remote_revoked: false });
    expect((f.mock.calls[3] as [string, RequestInit])[1].method).toBe("DELETE");
    await expect(api.saveWordPressAccess({ username: "admin", app_password: "x" })).rejects.toMatchObject({ code: "excessive_rights", status: 422 });
    await expect(api.checkWordPressAccess()).rejects.toMatchObject({ code: "not_connected", status: 409 });
  });

  it("setWordPressSection: PUT с версией доступа, null это рубрика по умолчанию", async () => {
    const f = vi.fn().mockImplementation(async () => json(view));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await api.setWordPressSection(7, "2026-12-23T10:00:00+00:00");
    await api.setWordPressSection(null);
    const [first, second] = f.mock.calls as [string, RequestInit][];
    expect(first![0]).toBe("https://api.test/api/connections/wordpress/section?expected=2026-12-23T10%3A00%3A00%2B00%3A00");
    expect([first![1].method, JSON.parse(first![1].body as string)]).toEqual(["PUT", { section_id: 7 }]);
    expect([second![0], JSON.parse(second![1].body as string)]).toEqual(["https://api.test/api/connections/wordpress/section", { section_id: null }]);
  });
});

describe("подключение WordPress кнопкой «Разрешить»", () => {
  it("authorizeWordPress: POST с подкаталогом, ответ только с адресом https, коды ошибок", async () => {
    const f = vi
      .fn()
      .mockResolvedValueOnce(json({ authorize_url: "https://a.ru/wp-admin/authorize-application.php?app_name=Echo+AI", extra: "x" }))
      .mockResolvedValueOnce(json({ authorize_url: "http://a.ru/wp-admin/authorize-application.php" }))
      .mockResolvedValueOnce(json({ authorize_url: "javascript:alert(1)" }))
      .mockResolvedValueOnce(json({}))
      .mockResolvedValueOnce(json({ error: "no_authorize" }, 422));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect(await api.authorizeWordPress({ path: "/blog" })).toEqual({ authorize_url: "https://a.ru/wp-admin/authorize-application.php?app_name=Echo+AI" });
    const [url, init] = f.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("https://api.test/api/connections/wordpress/authorize");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ path: "/blog" });
    for (let i = 0; i < 3; i++) await expect(api.authorizeWordPress()).rejects.toMatchObject({ code: "unexpected" });
    await expect(api.authorizeWordPress()).rejects.toMatchObject({ code: "no_authorize", status: 422 });
  });
});

describe("проекты в одном аккаунте (решение 107)", () => {
  const headerOf = (f: ReturnType<typeof vi.fn>, i = 0) => ((f.mock.calls[i] as [string, RequestInit])[1].headers as Record<string, string>)[PROJECT_HEADER];

  it("проект вкладки уходит заголовком в каждом запросе кабинета, без него заголовка нет, на /auth его нет", async () => {
    const f = vi.fn().mockImplementation(async () => json({}));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    setActiveProject(null);
    await api.getBrief();
    expect(headerOf(f, 0)).toBeUndefined();
    setActiveProject("p-2");
    await api.getBrief();
    await api.saveBrief({} as never).catch(() => {});
    await api.logout();
    expect(headerOf(f, 1)).toBe("p-2");
    expect(headerOf(f, 2)).toBe("p-2");
    expect(headerOf(f, 3)).toBeUndefined();
    setActiveProject(null);
  });

  it("404 project_not_found на проект вкладки: проект забывается и подается сигнал, чужой 404 ничего не трогает", async () => {
    const cb = vi.fn();
    const off = onProjectLost(cb);
    const f = vi.fn().mockResolvedValueOnce(json({ error: "project_not_found" }, 404)).mockResolvedValueOnce(json({ error: "not_found" }, 404));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    setActiveProject("gone");
    await expect(api.getBrief()).rejects.toMatchObject({ code: "project_not_found", status: 404 });
    expect(activeProject()).toBeNull();
    expect(cb).toHaveBeenCalledTimes(1);
    setActiveProject("p-2");
    await expect(api.getBrief()).rejects.toMatchObject({ code: "not_found" });
    expect(activeProject()).toBe("p-2");
    expect(cb).toHaveBeenCalledTimes(1);
    off();
    setActiveProject(null);
  });

  it("методы проектов: путь, метод и тело", async () => {
    const project = { id: "p2", name: "Лида", slug: "lida", role: "owner", site_url: "https://lida-ai.ru", current: true };
    const f = vi.fn().mockImplementation(async () => json(project));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect(await api.createProject({ name: "Лида", site_url: "lida-ai.ru" })).toEqual(project);
    expect(await api.selectProject("p2")).toEqual(project);
    expect(await api.renameProject("p/2", "Новое")).toEqual(project);
    const calls = f.mock.calls as [string, RequestInit][];
    expect([calls[0][0], calls[0][1].method, JSON.parse(calls[0][1].body as string)]).toEqual(["https://api.test/api/projects", "POST", { name: "Лида", site_url: "lida-ai.ru" }]);
    expect([calls[1][0], calls[1][1].method, JSON.parse(calls[1][1].body as string)]).toEqual(["https://api.test/api/projects/current", "PUT", { id: "p2" }]);
    expect([calls[2][0], calls[2][1].method]).toEqual(["https://api.test/api/projects/p%2F2", "PATCH"]);
  });

  it("ответ без проекта вместо проекта: ошибка bad_response, а не пустой проект", async () => {
    const f = vi.fn().mockResolvedValue(json({ id: 5 }));
    await expect(createHttpApi("https://api.test", f as unknown as typeof fetch).selectProject("x")).rejects.toMatchObject({ code: "bad_response" });
  });

  it("normalizeMe и normalizeProjectList: роль по умолчанию участник, мусор отбрасывается, нет списка = пусто", () => {
    const raw = { user: {}, client: { id: "c", name: "К", slug: "k" }, connections: [] };
    expect(normalizeMe(raw).projects).toEqual([]);
    const me = normalizeMe({ ...raw, projects: [{ id: "c", name: "К", slug: "k", role: "owner", site_url: "https://k.ru", current: true }, { id: "d", name: "Д" }, null, "x", { name: "без id" }] });
    expect(me.projects).toEqual([
      { id: "c", name: "К", slug: "k", role: "owner", site_url: "https://k.ru", current: true },
      { id: "d", name: "Д", slug: "", role: "member", site_url: null, current: false },
    ]);
    expect(normalizeProjectList({ projects: [], current: "c" })).toEqual({ projects: [], current: "c", limit: 10 });
    expect(normalizeProjectList({ projects: "x", current: 5, limit: 3 })).toEqual({ projects: [], current: "", limit: 3 });
  });
});

describe("Google: клиент API", () => {
  it("адрес согласия: только https и accounts.google.com", () => {
    expect(isGoogleUrl("https://accounts.google.com/o/oauth2/v2/auth?x=1")).toBe(true);
    for (const bad of ["http://accounts.google.com/", "https://accounts.google.com.evil.example/", "https://evil.example/?accounts.google.com", "javascript:alert(1)", "не адрес"]) expect(isGoogleUrl(bad)).toBe(false);
  });

  it("start: POST, адрес Google отдается, чужой адрес отвергается", async () => {
    const f = vi.fn().mockResolvedValueOnce(json({ url: "https://accounts.google.com/o/oauth2/v2/auth?c=1" })).mockResolvedValueOnce(json({ url: "https://evil.example/" })).mockResolvedValueOnce(json({ error: "not_configured" }, 503));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect(await api.startGoogleConnect()).toBe("https://accounts.google.com/o/oauth2/v2/auth?c=1");
    expect((f.mock.calls[0] as [string, RequestInit])[0]).toBe("https://api.test/api/connections/google/start");
    await expect(api.startGoogleConnect()).rejects.toMatchObject({ code: "bad_login_url" });
    await expect(api.startGoogleConnect()).rejects.toMatchObject({ code: "not_configured", status: 503 });
  });

  it("отключение передает показанную версию подключения, без нее адрес прежний", async () => {
    const f = vi.fn().mockImplementation(async () => json({}));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    const v = "2026-12-23T07:00:00.123456+00:00";
    const calls = [[api.revokeYandex, "connections/yandex"], [api.revokeGoogle, "connections/google"], [api.disconnectTelegram, "connections/telegram"], [api.disconnectVk, "connections/vk"], [api.disconnectWordPress, "connections/wordpress"], [api.disconnectRepoAccess, "repo-access"]] as const;
    for (const [call, path] of calls) {
      await call(v);
      await call(null);
      const urls = f.mock.calls.splice(0).map(([url]) => url as string);
      expect(urls).toEqual([`https://api.test/api/${path}?expected=2026-12-23T07%3A00%3A00.123456%2B00%3A00`, `https://api.test/api/${path}`]);
    }
  });

  it("PUT /api/site/google шлет только переданные поля, null снимает выбор", async () => {
    const f = vi.fn().mockResolvedValue(json({ url: "https://a.ru", engine: "tilda", metrika_counter_id: null, webmaster_host_id: null, gsc_site_url: null, ga4_property_id: "1" }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await api.saveGoogleSite({ gsc_site_url: null });
    const [url, init] = f.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("https://api.test/api/site/google");
    expect(init.method).toBe("PUT");
    expect(JSON.parse(init.body as string)).toEqual({ gsc_site_url: null });
  });

  it("DELETE: google_revoked только при явном true, иначе совет проверить доступы", async () => {
    const f = vi.fn().mockResolvedValueOnce(json({ google_revoked: true })).mockResolvedValueOnce(json({ google_revoked: false })).mockResolvedValueOnce(json({})).mockResolvedValueOnce(json({ google_revoked: false, google_shared: true })).mockResolvedValueOnce(json({ google_shared: "да" }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect(await api.revokeGoogle()).toEqual({ google_revoked: true });
    expect((f.mock.calls[0] as [string, RequestInit])[1].method).toBe("DELETE");
    expect(await api.revokeGoogle()).toEqual({ google_revoked: false });
    expect(await api.revokeGoogle()).toEqual({ google_revoked: false });
    expect(await api.revokeGoogle()).toEqual({ google_revoked: false, google_shared: true });
    expect(await api.revokeGoogle()).toEqual({ google_revoked: false });
  });

  it("discover: каждый сервис отдельно, сбой одного не прячет другой", async () => {
    const f = vi.fn().mockResolvedValue(
      json({
        search_console: { status: "ok", items: [{ site_url: "sc-domain:a.ru", permission: "siteOwner", verified: true, suggested: true, selected: false }] },
        analytics: { status: "error", error: "app_unavailable", items: [] },
      }),
    );
    const r = await createHttpApi("https://api.test", f as unknown as typeof fetch).discoverGoogle();
    expect(r.search_console.status).toBe("ok");
    expect(r.analytics).toEqual({ status: "error", error: "app_unavailable", items: [] });
  });

  it("discover: not_granted, none, потоки null и пустые не путаются, мусор это сбой ответа", () => {
    const r = normalizeGoogleDiscover({
      search_console: { status: "not_granted", items: [] },
      analytics: { status: "ok", items: [{ property_id: "1", name: "A", account: "B", streams: null }, { property_id: "2", name: "C", account: "D", streams: [] }, { nope: 1 }] },
    });
    expect(r.search_console).toEqual({ status: "not_granted", items: [] });
    expect(r.analytics.status === "ok" && r.analytics.items.map((x) => x.streams)).toEqual([null, []]);
    expect(normalizeGoogleDiscover({ search_console: { status: "none", items: [] }, analytics: { status: "wat" } })).toEqual({
      search_console: { status: "none", items: [] },
      analytics: { status: "error", error: "bad_response", items: [] },
    });
    // записи пришли, но не разобраны: сбой ответа, не «нет ресурсов»; номер ресурса числом принимается
    expect(normalizeGoogleDiscover({ search_console: { status: "ok", items: [{ nope: 1 }] }, analytics: { status: "ok", items: [{ property_id: 123456789, name: "A", account: "B", streams: [] }] } })).toMatchObject({
      search_console: { status: "error", error: "bad_response" },
      analytics: { status: "ok", items: [{ property_id: "123456789" }] },
    });
    expect(normalizeGoogleDiscover({ search_console: null, analytics: { status: "ok", items: "x" } }).search_console).toMatchObject({ status: "error" });
  });

  it("/api/me: google_available только при явном true", () => {
    const raw = { user: { id: "u", display_name: "И", yandex_login: "i" }, client: { id: "c", name: "К", slug: "k" }, connections: [], site: null };
    expect(normalizeMe(raw).google_available).toBe(false);
    expect(normalizeMe({ ...raw, google_available: "yes" }).google_available).toBe(false);
    expect(normalizeMe({ ...raw, google_available: true }).google_available).toBe(true);
  });

  it("/api/me: google_offered и google_capabilities принимаются по контракту, при отсутствии безопасные значения", () => {
    const raw = { user: { id: "u", display_name: "И", yandex_login: "i" }, client: { id: "c", name: "К", slug: "k" }, connections: [], site: null };
    const old = normalizeMe(raw);
    expect(old.google_offered).toBeUndefined(); // старый сервер: экран считает «предлагаются оба»
    expect(old.google_capabilities).toBeUndefined(); // нет данных, а не «ничего не выдано»
    expect(normalizeMe({ ...raw, google_offered: ["gsc"] }).google_offered).toEqual(["gsc"]);
    expect(normalizeMe({ ...raw, google_offered: ["gsc", "ga4"] }).google_offered).toEqual(["gsc", "ga4"]);
    expect(normalizeMe({ ...raw, google_offered: [] }).google_offered).toEqual([]);
    expect(normalizeMe({ ...raw, google_offered: ["gsc", "bing", 5] }).google_offered).toEqual(["gsc"]);
    expect(normalizeMe({ ...raw, google_offered: "gsc" }).google_offered).toBeUndefined();
    expect(normalizeMe({ ...raw, google_capabilities: { gsc_read: true, ga4_read: false, gsc_write: false, site_verify: false, ga4_edit: false } }).google_capabilities).toEqual({
      gsc_read: true,
      ga4_read: false,
      gsc_write: false,
      site_verify: false,
      ga4_edit: false,
    });
    // неполный объект: только явное true считается выданным правом
    expect(normalizeMe({ ...raw, google_capabilities: { gsc_read: "yes", ga4_read: true } }).google_capabilities).toEqual({ gsc_read: false, ga4_read: true, gsc_write: false, site_verify: false, ga4_edit: false });
    expect(normalizeMe({ ...raw, google_capabilities: "x" }).google_capabilities).toBeUndefined();
    expect(normalizeMe({ ...raw, google_capabilities: [true] }).google_capabilities).toBeUndefined();
  });

  it("discover Google: not_offered это не сбой ответа и не not_granted", () => {
    expect(normalizeGoogleDiscover({ search_console: { status: "ok", items: [] }, analytics: { status: "not_offered", items: [] } })).toEqual({
      search_console: { status: "none", items: [] },
      analytics: { status: "not_offered", items: [] },
    });
    // items у not_offered не нужны
    expect(normalizeGoogleDiscover({ search_console: { status: "not_offered" }, analytics: { status: "not_granted" } })).toEqual({
      search_console: { status: "not_offered", items: [] },
      analytics: { status: "not_granted", items: [] },
    });
  });

  it("discover Google: fits и in_other_project доходят до экрана (Issue #494), fits null это «не удалось проверить»", () => {
    const r = normalizeGoogleDiscover({
      search_console: { status: "ok", items: [{ site_url: "sc-domain:a.ru", permission: "siteOwner", verified: true, fits: true }, { site_url: "https://b.ru/", permission: null, verified: true, fits: false }] },
      analytics: {
        status: "ok",
        items: [
          { property_id: "1", name: "A", account: "", streams: [], fits: true, in_other_project: { name: "Лида", secret: "x" } },
          { property_id: "2", name: "B", account: "", streams: null, fits: null, in_other_project: null },
          { property_id: "3", name: "C", account: "", streams: [], fits: "yes" },
        ],
      },
    });
    expect(r.search_console.items.map((x) => x.fits)).toEqual([true, false]);
    expect(r.analytics.items.map((x) => x.fits)).toEqual([true, null, undefined]);
    expect(r.analytics.items.map((x) => x.in_other_project)).toEqual([{ name: "Лида" }, null, undefined]);
  });
});

describe("доступ к репозиторию сайта: боевой клиент (решение 131)", () => {
  it("копирует только известные поля, токена в ответе нет; неизвестный статус это «не выдан»", async () => {
    const f = vi.fn().mockResolvedValueOnce(json({ status: "active", reason: null, repo: "o/r", token_mask: "…abcd", expires_at: null, checked_at: null, format: null, consent_version: "v1", token: "github_pat_SECRET", extra: 1 })).mockResolvedValueOnce(json({ status: "weird", repo: "o/r", token_mask: "…zz" }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    const a = await api.getRepoAccess();
    expect(JSON.stringify(a)).not.toContain("SECRET");
    expect(a).toMatchObject({ status: "active", repo: "o/r", token_mask: "…abcd", consent_version: "v1" });
    const b = await api.getRepoAccess();
    expect(b.status).toBe("none");
    expect(b.repo).toBeNull();
    expect(b.token_mask).toBeNull();
  });
  it("сохранение: PUT с согласием строго true, отключение: DELETE", async () => {
    const f = vi.fn().mockResolvedValueOnce(json({ status: "active" })).mockResolvedValueOnce(json({ remote_revoked: true }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await api.saveRepoAccess({ repo: "o/r", token: "github_pat_x", consent: "yes" as unknown as boolean, consent_version: "v1" });
    const [url, init] = f.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("https://api.test/api/repo-access");
    expect(init.method).toBe("PUT");
    expect(JSON.parse(init.body as string)).toMatchObject({ repo: "o/r", consent: false, consent_version: "v1" });
    expect(await api.disconnectRepoAccess()).toEqual({ remote_revoked: true });
    expect((f.mock.calls[1] as [string, RequestInit])[1].method).toBe("DELETE");
  });
});

describe("доступ к репозиторию через приложение GitHub: боевой клиент", () => {
  const app = { status: "active", reason: null, repo: "o/r", token_mask: null, expires_at: null, checked_at: null, format: null, consent_version: "2026-12-17.1", method: "app", app_available: true, app_consent_version: "2026-12-17.1", app_page: "https://github.com/apps/echo-ai-clients" };
  it("поля приложения копируются; нет полей: способа нет, приложение не предлагается", () => {
    expect(normalizeRepoAccess(app)).toMatchObject({ method: "app", app_available: true, app_consent_version: "2026-12-17.1", app_page: "https://github.com/apps/echo-ai-clients", token_mask: null, expires_at: null });
    const old = normalizeRepoAccess({ status: "active", repo: "o/r", token_mask: "…abcd" });
    expect(old).toMatchObject({ method: null, app_available: false, app_consent_version: "", app_page: null });
    expect(normalizeRepoAccess({ ...app, status: "none" }).method).toBeNull();
    expect(normalizeRepoAccess({ ...app, method: "ssh" }).method).toBeNull();
    expect(normalizeRepoAccess({ ...app, method: "token" }).method).toBe("token");
    expect(normalizeRepoAccess({ ...app, app_available: "yes" }).app_available).toBe(false);
  });
  it("app_page: только https://github.com/apps/<имя>, иное не ссылка", () => {
    expect(normalizeAppPage("https://github.com/apps/echo-ai-clients")).toBe("https://github.com/apps/echo-ai-clients");
    for (const bad of ["http://github.com/apps/x", "https://github.com/apps/x/installations/new", "https://github.com/apps/Echo", "https://github.com/apps/", "https://evil.example/apps/x", "https://github.com.evil.example/apps/x", "javascript:alert(1)", `https://github.com/apps/${"a".repeat(35)}`, "", null, 5]) expect(normalizeAppPage(bad), String(bad)).toBeNull();
    expect(normalizeRepoAccess({ ...app, app_page: "https://evil.example/" }).app_page).toBeNull();
  });
  it("isGithubUrl: только https и github.com", () => {
    expect(isGithubUrl("https://github.com/apps/echo-ai-clients/installations/new?state=x")).toBe(true);
    for (const bad of ["http://github.com/", "https://github.com.evil.example/", "https://evil.example/?github.com", "javascript:alert(1)", "не адрес"]) expect(isGithubUrl(bad)).toBe(false);
  });
  it("start: POST с согласием и режимом, чужой адрес отвергается, 503 не скрывается", async () => {
    const f = vi
      .fn()
      .mockResolvedValueOnce(json({ url: "https://github.com/apps/echo-ai-clients/installations/new?state=s" }))
      .mockResolvedValueOnce(json({ url: "https://evil.example/" }))
      .mockResolvedValueOnce(json({ error: "not_configured" }, 503));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect(await api.startGithubApp("install", "2026-12-17.1")).toEqual({ url: "https://github.com/apps/echo-ai-clients/installations/new?state=s" });
    const [url, init] = f.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("https://api.test/api/repo-access/github-app/start");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ consent: true, consent_version: "2026-12-17.1", mode: "install" });
    await expect(api.startGithubApp("authorize", "2026-12-17.1")).rejects.toMatchObject({ code: "bad_login_url" });
    await expect(api.startGithubApp("authorize", "2026-12-17.1")).rejects.toMatchObject({ code: "not_configured", status: 503 });
  });
  it("choices: только целые номера и имя владелец/название; 404 no_choice; choose отправляет оба номера", async () => {
    const f = vi
      .fn()
      .mockResolvedValueOnce(json({ items: [{ installation_id: 1, repository_id: 2, repo: "o/r", account: "o" }, { installation_id: "1", repository_id: 2, repo: "o/x", account: "o" }, { installation_id: 1, repository_id: 3, repo: "не репозиторий", account: "o" }, { installation_id: 4, repository_id: 5, repo: "o/z" }], more: true, whole_account: true }))
      .mockResolvedValueOnce(json({ error: "no_choice" }, 404))
      .mockResolvedValueOnce(json(app));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect(await api.getGithubAppChoices()).toEqual({
      items: [
        { installation_id: 1, repository_id: 2, repo: "o/r", account: "o" },
        { installation_id: 4, repository_id: 5, repo: "o/z", account: "o" },
      ],
      more: true,
      wholeAccount: true,
      hidden: false,
    });
    expect((f.mock.calls[0] as [string, RequestInit])[0]).toBe("https://api.test/api/repo-access/github-app/choices");
    await expect(api.getGithubAppChoices()).rejects.toMatchObject({ code: "no_choice", status: 404 });
    expect((await api.chooseGithubAppRepo(1, 2)).method).toBe("app");
    const [url, init] = f.mock.calls[2] as [string, RequestInit];
    expect(url).toBe("https://api.test/api/repo-access/github-app/choose");
    expect(JSON.parse(init.body as string)).toEqual({ installation_id: 1, repository_id: 2 });
  });
  it("отключение приложения: способ и страница приложения доходят, чужая страница нет", async () => {
    const f = vi.fn().mockResolvedValueOnce(json({ remote_revoked: false, method: "app", app_page: "https://github.com/apps/echo-ai-clients" })).mockResolvedValueOnce(json({ remote_revoked: false, method: "app", app_page: "https://evil.example/" }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    expect(await api.disconnectRepoAccess()).toEqual({ remote_revoked: false, method: "app", app_page: "https://github.com/apps/echo-ai-clients" });
    expect(await api.disconnectRepoAccess()).toEqual({ remote_revoked: false, method: "app", app_page: null });
  });
});

describe("предложение формата статьи (админка)", () => {
  it("неразобранные файлы сборки: только строки, нет поля значит пустой список", () => {
    const one = normalizeRepoFormatSuggestion({ repo: "o/r", format: null, warnings: ["workflow_filter_unparsed"], evidence: { unparsed_workflows: ["deploy.yml", 7, null] } });
    expect(one.evidence.unparsed_workflows).toEqual(["deploy.yml"]);
    expect(one.warnings).toEqual(["workflow_filter_unparsed"]);
    expect(normalizeRepoFormatSuggestion({ repo: "o/r", evidence: {} }).evidence.unparsed_workflows).toEqual([]);
  });
});

describe("предложение формата статьи: клиент и разбор", () => {
  const prop = { proposed_at: "2026-12-18T10:00:00Z", hash: "h1", source: "detect", confidence: "high", reasons: ["a", 5], product_code: true, dir: "d", file: "{slug}.md", url: "https://a.ru/{slug}/", body: "markdown", sample_url: "https://a.ru/x/", stale: false };
  it("разбор: известные значения сохраняются, неизвестные становятся null", () => {
    const ok = normalizeRepoAccess({ status: "no_format", repo: "o/r", format_source: "admin", proposal: prop });
    expect(ok.format_source).toBe("admin");
    expect(ok.proposal).toMatchObject({ hash: "h1", source: "detect", confidence: "high", reasons: ["a"], product_code: true, body: "markdown", sample_url: "https://a.ru/x/", stale: false });
    const bad = normalizeRepoAccess({ status: "no_format", repo: "o/r", format_source: "x", proposal: { ...prop, source: "x", body: "mdx", sample_url: "http://a.ru/x/", confidence: "x", product_code: "yes" } });
    expect(bad.format_source).toBeNull();
    expect(bad.proposal).toMatchObject({ source: null, body: null, sample_url: null, confidence: "team", product_code: false });
    expect(ok.proposal!.needs_article).toBe(false);
    // №1206, замечание 49: поле терялось здесь, и список с карточкой писали «ждем команду»
    const article = normalizeRepoAccess({ status: "no_format", repo: "o/r", proposal: { ...prop, confidence: "team", needs_article: true } });
    expect(article.proposal!.needs_article).toBe(true);
    expect(repoStateNote(article).note).toMatch(/Нужна одна статья/);
    expect(normalizeRepoAccess({ status: "no_format", repo: "o/r", proposal: { ...prop, confidence: "team", needs_article: false } }).proposal!.needs_article).toBe(false);
    expect(normalizeRepoAccess({ status: "no_format", proposal: "x" }).proposal).toBeNull();
    expect(normalizeRepoAccess({ status: "none", proposal: prop }).proposal).toBeNull();
    expect(normalizeRepoAccess({ status: "active" }).proposal).toBeNull();
  });
  it("detect и confirm: адреса и тело", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      return new Response(JSON.stringify({ status: "no_format", repo: "o/r", proposal: prop }), { status: 200, headers: { "content-type": "application/json" } });
    });
    const api = createHttpApi("https://api.test", fetchMock as unknown as typeof fetch);
    const d = await api.detectRepoFormat();
    expect(d.proposal?.hash).toBe("h1");
    await api.confirmRepoFormat("h1");
    expect(calls[0].url).toBe("https://api.test/api/repo-access/format/detect");
    expect(calls[0].init?.method).toBe("POST");
    expect(calls[1].url).toBe("https://api.test/api/repo-access/format/confirm");
    expect(JSON.parse(String(calls[1].init?.body))).toEqual({ proposal: "h1" });
  });
  it("429: Retry-After из заголовка попадает в данные ошибки", async () => {
    const f = vi.fn(async () => new Response(JSON.stringify({ error: "rate_limited" }), { status: 429, headers: { "Retry-After": "10" } }));
    await expect(createHttpApi("https://api.test", f as unknown as typeof fetch).detectRepoFormat()).rejects.toMatchObject({ code: "rate_limited", data: { retry_after: 10 } });
  });
});

describe("клиент ответа и режим поддержки (A10-01, A10-07, Issue #623)", () => {
  const served = (body: unknown, client: string, support: boolean, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", "X-Echo-Client": client, "X-Echo-Support": support ? "1" : "0" } });

  it("ответ по другому клиенту или с другим признаком поддержки отбрасывается и подает сигнал перечитать /api/me", async () => {
    const cb = vi.fn();
    const off = onProjectChanged(cb);
    setTabView({ client: "p1", support: false });
    const f = vi
      .fn()
      .mockResolvedValueOnce(served({ data: { company: "чужое" } }, "x", true))
      .mockResolvedValueOnce(served({ data: { company: "свое, но вкладка в поддержке" } }, "p1", true))
      .mockResolvedValueOnce(served({ data: { company: "свое" }, updated_at: null }, "p1", false))
      .mockResolvedValueOnce(json({ data: {}, updated_at: null })); // без заголовка клиента (старый сервер): не сверяется
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await expect(api.getBrief()).rejects.toMatchObject({ code: "project_changed", status: 409 });
    await expect(api.getBrief()).rejects.toMatchObject({ code: "project_changed" });
    expect(cb).toHaveBeenCalledTimes(2);
    await expect(api.getBrief()).resolves.toBeTruthy();
    await expect(api.getBrief()).resolves.toBeTruthy();
    expect(cb).toHaveBeenCalledTimes(2);
    off();
    setTabView(null);
  });

  it("поддержка другого клиента (X закрыли, Y открыли в другой вкладке): признак тот же, клиент другой, ответ отбрасывается", async () => {
    const cb = vi.fn();
    const off = onProjectChanged(cb);
    setTabView({ client: "x", support: true });
    const f = vi.fn().mockImplementation(async () => served({ data: { company: "клиент Y" } }, "y", true));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await expect(api.getBrief()).rejects.toMatchObject({ code: "project_changed", status: 409 });
    expect(cb).toHaveBeenCalledTimes(1);
    off();
    setTabView(null);
  });

  it("/api/me не сверяется: он и задает, что показывает вкладка; до первого /api/me сверять не с чем", async () => {
    const cb = vi.fn();
    const off = onProjectChanged(cb);
    const me = { user: { id: "u" }, client: { id: "x", name: "Икс", slug: "x" }, support: { expires_at: "2026-12-16T12:00:00Z" } };
    const f = vi.fn().mockImplementation(async () => served(me, "x", true));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    setTabView({ client: "p1", support: false });
    expect((await api.me())?.client.id).toBe("x");
    setTabView(null);
    await expect(api.getBrief()).resolves.toBeTruthy();
    expect(cb).not.toHaveBeenCalled();
    off();
  });

  it("дубль сайта у нового клиента: из отказа 409 доходит номер его карточки, чужой тип отбрасываем", async () => {
    const f = vi.fn().mockResolvedValueOnce(json({ error: "client_exists", client_id: "c7" }, 409)).mockResolvedValueOnce(json({ error: "client_exists", client_id: 7 }, 409));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    const input = { site: "site.example" } as Parameters<typeof api.addClient>[0];
    await expect(api.addClient(input)).rejects.toMatchObject({ code: "client_exists", status: 409, data: { client_id: "c7" } });
    const e = await api.addClient(input).catch((x: ApiRequestError) => x);
    expect((e as ApiRequestError).data.client_id).toBeUndefined();
  });

  it("409 project_mismatch и 400 project_required подают сигнал перечитать /api/me", async () => {
    const cb = vi.fn();
    const off = onProjectChanged(cb);
    const f = vi.fn().mockResolvedValueOnce(json({ error: "project_mismatch" }, 409)).mockResolvedValueOnce(json({ error: "project_required" }, 400)).mockResolvedValueOnce(json({ error: "not_found" }, 404));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await expect(api.getBrief()).rejects.toMatchObject({ code: "project_mismatch", status: 409 });
    await expect(api.saveBrief({} as never)).rejects.toMatchObject({ code: "project_required", status: 400 });
    await expect(api.getBrief()).rejects.toMatchObject({ code: "not_found" });
    expect(cb).toHaveBeenCalledTimes(2);
    off();
  });

  it("в режиме поддержки изменяющие запросы кабинета не уходят на сервер; выход из режима и из аккаунта уходят", async () => {
    setTabView({ client: "x", support: true });
    const f = vi.fn().mockImplementation(async () => json({}));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await expect(api.saveBrief({} as never)).rejects.toMatchObject({ code: "support_read_only", status: 403 });
    await expect(api.pausePublishing("r")).rejects.toMatchObject({ code: "support_read_only" });
    expect(f).not.toHaveBeenCalled();
    await api.getBrief();
    await api.endSupport();
    await api.logout();
    await api.linkYandex().catch(() => undefined); // свой аккаунт: в поддержке решает сервер
    expect(f.mock.calls.map((c) => (c as [string])[0])).toEqual([
      "https://api.test/api/brief",
      "https://api.test/api/support/end",
      "https://api.test/auth/logout",
      "https://api.test/api/account/yandex/link",
    ]);
    setTabView(null);
  });

  it("проект вкладки снят (404 project_not_found), /api/me еще не ответил: запись кабинета не уходит без заголовка (приемка PR 700, Н1)", async () => {
    const cb = vi.fn();
    const off = onProjectChanged(cb);
    setTabView({ client: "p1", support: false });
    setActiveProject(null);
    const f = vi.fn().mockImplementation(async () => json({}));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await expect(api.saveBrief({} as never)).rejects.toMatchObject({ code: "project_changed", status: 409 });
    expect(f).not.toHaveBeenCalled();
    expect(cb).toHaveBeenCalledTimes(1);
    await api.getBrief(); // чтение уходит: сервер назовет проект, сверка ответа сработает
    await api.createProject({ name: "Новый", site_url: "new.example" }).catch(() => undefined); // проекту вкладки не нужен
    expect(f.mock.calls.map((c) => (c as [string])[0])).toEqual(["https://api.test/api/brief", "https://api.test/api/projects"]);
    setActiveProject("p1");
    await api.saveBrief({} as never).catch(() => undefined);
    expect(f).toHaveBeenCalledTimes(3);
    off();
    setTabView(null);
    setActiveProject(null);
  });

  it("файлы (raw): чужой ответ отбрасывается, в поддержке изменяющий запрос не уходит (приемка PR 1261)", async () => {
    const cb = vi.fn();
    const off = onProjectChanged(cb);
    setTabView({ client: "p1", support: false });
    const f = vi.fn().mockImplementation(async () => served({}, "x", true));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await expect(api.getStatementTemplate()).rejects.toMatchObject({ code: "project_changed", status: 409 });
    expect(cb).toHaveBeenCalledTimes(1);
    setTabView({ client: "x", support: true });
    await expect(api.downloadRevisions("c1")).rejects.toMatchObject({ code: "support_read_only", status: 403 });
    expect(f).toHaveBeenCalledTimes(1);
    off();
    setTabView(null);
  });

  it("запись выполнена, а вкладка уже сменила кабинет: код отличается от «ничего не сохранено» (приемка PR 1261)", async () => {
    setTabView({ client: "p2", support: false });
    setActiveProject("p2");
    const f = vi.fn().mockResolvedValueOnce(served({ data: {} }, "p1", false)).mockResolvedValueOnce(served({ error: "forbidden" }, "p1", false, 403));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    const done = await api.saveBrief({} as never).catch((e: unknown) => e);
    expect(done).toMatchObject({ code: "project_changed_done", status: 409 });
    expect(errorText(done)).toMatch(/выполнен для прежнего кабинета/);
    const refused = await api.saveBrief({} as never).catch((e: unknown) => e);
    expect(refused).toMatchObject({ code: "project_changed" });
    expect(errorText(refused)).toMatch(/Ничего не сохранено/);
    setTabView(null);
    setActiveProject(null);
  });

  it("forScreen: оставленный экран запросов кабинета не шлет, о прерванной записи есть сигнал (Issue #1269)", async () => {
    const unsaved = vi.fn();
    const off = onLeftUnsaved(unsaved);
    const f = vi.fn().mockImplementation(async () => json({ data: {}, updated_at: null }));
    const own = createHttpApi("https://api.test", f as unknown as typeof fetch).forScreen!({ client: "p1", support: false });
    setTabView({ client: "p1", support: false });
    setActiveProject("p1");
    await own.getBrief();
    await own.saveBrief({} as never);
    expect(f).toHaveBeenCalledTimes(2);
    // экран еще на месте, а сервер ответил по другому клиенту: об ошибке скажет сам экран
    f.mockImplementationOnce(async () => served({ data: {} }, "x", false));
    await expect(own.saveBrief({} as never)).rejects.toMatchObject({ code: "project_changed_done" });
    expect(unsaved).not.toHaveBeenCalled();
    f.mockClear();
    // другой сайт, поддержка того же клиента, выход из аккаунта: экран прежний
    for (const now of [{ client: "p2", support: false }, { client: "p1", support: true }, null]) {
      unsaved.mockClear();
      setTabView(now);
      await expect(own.getBrief()).rejects.toMatchObject({ code: "project_changed", status: 409 });
      expect(unsaved).not.toHaveBeenCalled(); // чтение ничего не теряет
      await expect(own.saveBrief({} as never)).rejects.toMatchObject({ code: "project_changed", status: 409 });
      expect(unsaved.mock.calls).toEqual([["p1"]]);
      await expect(own.getArticleMedia("a", "b.webp")).rejects.toMatchObject({ code: "project_changed" });
    }
    expect(f).not.toHaveBeenCalled();
    // первая запись цепочки ушла до смены, ответила после: вторую экран не начнет, об этом тот же сигнал
    unsaved.mockClear();
    setTabView({ client: "p1", support: false });
    f.mockImplementationOnce(async () => {
      setTabView({ client: "p2", support: false });
      return served({ data: {} }, "p1", false);
    });
    await expect(own.saveBrief({} as never)).rejects.toMatchObject({ code: "project_changed_done" });
    expect(unsaved.mock.calls).toEqual([["p1"]]);
    f.mockClear();
    // то же при обрыве сети и ошибке прокси без заголовка клиента
    for (const fail of [() => Promise.reject(new TypeError("network")), async () => json({ error: "bad_gateway" }, 502)]) {
      unsaved.mockClear();
      setTabView({ client: "p1", support: false });
      f.mockImplementationOnce(() => {
        setTabView({ client: "p2", support: false });
        return fail();
      });
      await expect(own.saveBrief({} as never)).rejects.toBeTruthy();
      expect(unsaved.mock.calls).toEqual([["p1"]]);
    }
    f.mockClear();
    unsaved.mockClear();
    // маршрутам без проекта вкладки смена сайта не мешает
    setTabView({ client: "p2", support: false });
    await own.linkYandex().catch(() => undefined);
    await own.logout();
    expect(f).toHaveBeenCalledTimes(2);
    setTabView({ client: "p1", support: false });
    f.mockImplementationOnce(async () => {
      setTabView({ client: "p2", support: false });
      return served({ url: "https://oauth.yandex.ru/" }, "p1", false);
    });
    await own.linkYandex().catch(() => undefined);
    expect(unsaved).not.toHaveBeenCalled();
    off();
    setTabView(null);
    setActiveProject(null);
  });

  it("прерванный поиск, проверка или начало входа и экран поддержки о несохраненном не говорят (Issue #1269)", async () => {
    const unsaved = vi.fn();
    const off = onLeftUnsaved(unsaved);
    const f = vi.fn();
    const base = createHttpApi("https://api.test", f as unknown as typeof fetch);
    setTabView({ client: "p2", support: false });
    const own = base.forScreen!({ client: "p1", support: false });
    const lookups: (() => Promise<unknown>)[] = [
      () => own.discover(), () => own.discoverGoogle(), () => own.probeSite("a.ru"), () => own.checkPublishConnection(), () => own.checkRepoAccess(),
      () => own.detectRepoFormat(), () => own.checkWordPressAccess(), () => own.checkAuditClaim("k"), () => own.webmasterCheck(), () => own.checkBlog(),
      () => own.startCompanyProfile(), () => own.listLeadGoals(), () => own.startConnect(), () => own.startGoogleConnect(), () => own.authorizeWordPress(),
      () => own.refreshCompanyProfile(), () => own.startGithubApp("install", "v1"), () => own.runSitePlan(), () => own.autoSitePlan(), () => own.notifyNewCode("private"),
    ];
    expect(lookups).toHaveLength(LOOKUP_PATHS.size);
    lookups.push(() => own.checkSiteEdit("e1"), () => own.getManualText("a1", "vk")); // пути с id
    for (const run of lookups) await expect(run()).rejects.toMatchObject({ code: "project_changed" });
    await expect(own.rollbackSiteEdit("e1")).rejects.toMatchObject({ code: "project_changed" }); // решение человека по той же правке
    expect(unsaved).toHaveBeenCalledTimes(1);
    unsaved.mockClear();
    await expect(base.forScreen!({ client: "x", support: true }).saveBrief({} as never)).rejects.toMatchObject({ code: "project_changed" });
    expect(unsaved).not.toHaveBeenCalled();
    expect(f).not.toHaveBeenCalled();
    off();
    setTabView(null);
  });

  it("me(project) читает кабинет с явным проектом, не трогая проект вкладки", async () => {
    setActiveProject("p1");
    const f = vi.fn().mockImplementation(async () => json({ user: { id: "u" }, client: { id: "p2", name: "Лида", slug: "lida" } }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    await api.me("p2");
    await api.me();
    const headers = f.mock.calls.map((c) => ((c as [string, RequestInit])[1].headers as Record<string, string>)[PROJECT_HEADER]);
    expect(headers).toEqual(["p2", "p1"]);
    expect(activeProject()).toBe("p1");
    setActiveProject(null);
  });
});

describe("блог на поддомене: выключение называет показанный блог", () => {
  it("версия и подтверждение уходят в адресе запроса; без версии (прежний сервер) только подтверждение", async () => {
    const f = vi.fn().mockImplementation(async () => json({ configured: true, state: "ready", version: "v1", ownership: { verified: true } }));
    const api = createHttpApi("https://api.test", f as unknown as typeof fetch);
    const seen = await api.getBlog();
    await api.disableBlog(seen);
    await api.disableBlog({ ...seen, version: null });
    expect(f.mock.calls.slice(1).map((c) => (c as [string, RequestInit])[0])).toEqual(["https://api.test/api/blog?version=v1&verified=true", "https://api.test/api/blog?verified=true"]);
    expect((f.mock.calls[1] as [string, RequestInit])[1].method).toBe("DELETE");
  });
});
