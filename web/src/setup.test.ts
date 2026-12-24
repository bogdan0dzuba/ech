// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { Connection, Me, PublishConnection, WordPressAccess } from "./api/types";
import { GA4_SCOPE, GSC_SCOPE } from "./google";
import { applyPublishConnection, computeSteps, needsYandexHint, readiness, type PublishConnectionLoad, type WordPressLoad } from "./setup";

const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
  site: null,
};
const get = (me: Me, id: string, briefFilled: boolean | null = false) => computeSteps(me, { briefFilled }).find((s) => s.id === id)!;

describe("шаги запуска", () => {
  it("новый клиент: вход сделан, остальное нет", () => {
    expect(get(base, "login").state).toBe("done");
    expect(get(base, "site").state).toBe("todo");
    expect(get(base, "metrika").state).toBe("todo");
  });
  it("раздел сайта, где статьи ставит клиент: шаг пройден, текст говорит, что Echo AI туда не публикует (решение 809)", () => {
    const me = { ...base, site: { url: "https://a.ru", engine: "tilda" as const, blog_place: "path" as const, blog_url: "https://a.ru/blog/", metrika_counter_id: null, webmaster_host_id: null } };
    const step = get(me, "access");
    expect(step.title).toBe("Статьи в разделе сайта");
    expect(step.state).toBe("done");
    expect(step.note).toBe("Статьи в разделе https://a.ru/blog/. Мы не публикуем сами: вы или помощник ставите страницу и вносите адрес");
  });
  it("решение 926, приемка Д1: раздел сайта без Тильды это «Ставите сами», а не «Готова»; с Тильдой готова (без статуса сервера, итог решает он: ниже)", () => {
    const site = { url: "https://a.ru", engine: "other" as const, blog_place: "path" as const, blog_url: "https://a.ru/blog/", metrika_counter_id: null, webmaster_host_id: null };
    const manual = readiness(computeSteps({ ...base, site }, { briefFilled: true }));
    expect(manual.articles.state).toBe("manual");
    const tilda = readiness(computeSteps({ ...base, site: { ...site, engine: "tilda" as const, tilda_connected: true } }, { briefFilled: true }));
    expect(tilda.articles.state).toBe("ready");
  });

  it("сайт и счетчик выбраны: шаги готовы", () => {
    const me = { ...base, site: { url: "https://a.ru", engine: "tilda" as const, blog_place: "subdomain" as const, metrika_counter_id: "1", webmaster_host_id: "h" } };
    expect(get(me, "site").state).toBe("done");
    expect(get(me, "metrika").state).toBe("done");
    expect(get(me, "webmaster").state).toBe("done");
  });
  it.each([
    ["needs_confirm", "attention"],
    ["host_missing", "attention"],
    ["checking", "todo"],
    ["unavailable", "unknown"],
    ["ok", "done"],
    [null, "done"],
  ] as const)("шаг Вебмастера при правах %s: %s, «Обзор» не говорит «сделано» вопреки отказу (Issue #454)", (rights, state) => {
    const me = { ...base, site: { url: "https://a.ru", engine: "tilda" as const, blog_place: "subdomain" as const, metrika_counter_id: "1", webmaster_host_id: "https:a.ru:443", webmaster_rights: rights } };
    expect(get(me, "webmaster").state).toBe(state);
    if (rights && rights !== "ok") expect(get(me, "webmaster").note).toMatch(/Вебмастер|права|Яндекс/);
  });
  it("шаг Вебмастера называет выбранный сайт (Issue #507)", () => {
    const me = { ...base, site: { url: "https://a.ru", engine: "tilda" as const, blog_place: "subdomain" as const, metrika_counter_id: "1", webmaster_host_id: "https:a.ru:443" } };
    expect(get(me, "webmaster").note).toBe("a.ru");
    expect(get({ ...me, site: { ...me.site, webmaster_host_id: "h" } }, "webmaster").note).toBe("Сайт выбран");
  });
  it("ошибка подключения требует действия и не выдает шаг за готовый", () => {
    const me = { ...base, connections: [{ provider: "yandex" as const, status: "error" as const, scopes: [], updated_at: null }], site: { url: "https://a.ru", engine: "tilda" as const, blog_place: "subdomain" as const, metrika_counter_id: "1", webmaster_host_id: "h" } };
    expect(get(me, "metrika").state).toBe("attention");
  });
  it("бриф: нет данных, пока неизвестно (не «пусто»)", () => {
    expect(get(base, "brief", null).note).toBe("Нет данных");
  });
  it("отозванный доступ не просит «войти», а просит подключить заново", () => {
    const me = { ...base, connections: [{ provider: "yandex" as const, status: "revoked" as const, scopes: [], updated_at: null }] };
    expect(get(me, "metrika").state).toBe("attention");
    expect(get(me, "metrika").note).toContain("отозван");
  });
  it("шаги, о которых сервер не сообщает, не считаются ни сделанными, ни оставшимися", () => {
    expect(get(base, "brief", null).state).toBe("unknown");
  });
  it("вход по почте: шаг входа готов, в заметке почта, а не логин Яндекса", () => {
    const me: Me = { ...base, user: { ...base.user, yandex_login: null, email: "ivan@example.ru", yandex_linked: false }, connections: [] };
    const step = get(me, "login");
    expect(step.state).toBe("done");
    expect(step.note).toBe("Вы вошли как ivan@example.ru");
    expect(step.title).toBe("Вход по почте");
    expect(get(me, "metrika").state).toBe("todo");
  });
  it("нет ни логина, ни почты: показываем имя, не «null»", () => {
    const me: Me = { ...base, user: { ...base.user, yandex_login: null, email: null, yandex_linked: false } };
    expect(get(me, "login").note).toBe("Вы вошли как Иван Петров");
  });
  it("строку про Яндекс ID получает только вошедший без привязки и без подключения", () => {
    const emailUser: Me = { ...base, user: { ...base.user, yandex_login: null, email: "a@b.ru", yandex_linked: false }, connections: [] };
    expect(needsYandexHint(emailUser)).toBe(true);
    expect(needsYandexHint(base)).toBe(false);
    expect(needsYandexHint({ ...emailUser, connections: base.connections })).toBe(false);
  });
});

describe("шаги запуска: Google и «по желанию»", () => {
  const site = { url: "https://a.ru", engine: "tilda" as const, blog_place: "subdomain" as const, metrika_counter_id: "1", webmaster_host_id: "h", gsc_site_url: null, ga4_property_id: null };
  const g = (c: Partial<Connection> = {}): Connection => ({ provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: null, ...c });
  const ids = (me: Me) => computeSteps(me, { briefFilled: false }).map((s) => s.id);

  const ga4Site = { ...site, ga4_property_id: "123" };
  it("Метрика, Вебмастер и Search Console помечены «по желанию», вход, сайт, доступ и бриф нет; невыбранного GA4 шагом нет (решение 802)", () => {
    const steps = computeSteps({ ...base, google_available: true }, { briefFilled: false });
    expect(steps.filter((s) => s.optional).map((s) => s.id)).toEqual(["metrika", "webmaster", "search_console"]);
    expect(steps.filter((s) => !s.optional).map((s) => s.id)).toEqual(["login", "site", "access", "brief"]);
    // выбранный GA4 шаг есть, тоже «по желанию»
    const withGa4 = computeSteps({ ...base, google_available: true, connections: [g()], site: ga4Site }, { briefFilled: false });
    expect(withGa4.filter((s) => s.optional).map((s) => s.id)).toEqual(["metrika", "webmaster", "search_console", "ga4"]);
  });
  it("Google не настроен и не подключен: шагов Google нет", () => {
    expect(ids(base)).not.toContain("search_console");
    expect(ids({ ...base, google_available: false })).not.toContain("ga4");
  });
  it("Google настроен: шаг Search Console рядом с Вебмастером, GA4 не предлагается шагом, пока его не выбрали", () => {
    expect(ids({ ...base, google_available: true }).slice(2, 5)).toEqual(["metrika", "webmaster", "search_console"]);
    expect(ids({ ...base, google_available: true })).not.toContain("ga4");
    expect(ids({ ...base, google_available: true, connections: [g()], site })).not.toContain("ga4"); // право выдано, ресурс не выбран
    expect(get({ ...base, google_available: true }, "search_console").state).toBe("todo");
  });
  it("Google подключен, сайт и ресурс выбраны раздельно: каждый шаг сам по себе", () => {
    const me: Me = { ...base, google_available: true, connections: [g()], site: { ...site, gsc_site_url: "sc-domain:a.ru" } };
    expect(get(me, "search_console").state).toBe("done");
    expect(get(me, "search_console").note).toBe("Сайт a.ru");
    expect(ids(me)).not.toContain("ga4");
    const both: Me = { ...me, site: ga4Site };
    expect(get(both, "ga4").state).toBe("done");
    expect(get(both, "ga4").note).toBe("Ресурс №123");
    expect(get(both, "search_console").state).toBe("todo");
  });
  it("выбран ресурс GA4, а право на GA4 снято: шаг GA4 честно говорит, что доступа нет", () => {
    const me: Me = { ...base, google_available: true, connections: [g({ scopes: [GSC_SCOPE] })], site: ga4Site };
    expect(get(me, "ga4").state).toBe("todo");
    expect(get(me, "ga4").note).toContain("не выдан");
    expect(get(me, "search_console").note).not.toContain("не выдан");
  });
  it("сервер предлагает только GA4: шаг GA4 есть и без выбора (Search Console нет)", () => {
    const me: Me = { ...base, google_available: true, google_offered: ["ga4"], connections: [g({ scopes: [GA4_SCOPE] })], site };
    expect(get(me, "ga4").state).toBe("todo");
    expect(get(me, "search_console").state).toBe("not_offered");
  });
  it("выдан только GA4, предлагаются оба: шаг Search Console советует то, что попросит новое согласие, как карточка (решение владельца 19.12.2026)", () => {
    // новое согласие просит оба права и без выбранного ресурса GA4
    const me: Me = { ...base, google_available: true, connections: [g({ scopes: [GA4_SCOPE] })], site };
    expect(get(me, "search_console").note).toContain("отметьте оба права");
    // ресурс GA4 выбран: так же
    const both: Me = { ...me, site: { ...site, ga4_property_id: "123" } };
    expect(get(both, "search_console").note).toContain("отметьте оба права");
  });
  it("предлагается только Search Console, выдан только GA4: шаг Search Console не советует «подключите заново» (отнимет GA4, Issue #561)", () => {
    const me: Me = { ...base, google_available: true, google_offered: ["gsc"], connections: [g({ scopes: [GA4_SCOPE] })], site };
    const note = get(me, "search_console").note;
    expect(note).toContain("только вместо GA4");
    expect(note).toContain("GA4 перестанет собираться");
    expect(note).not.toContain("отметьте");
    expect(note).not.toContain("оба права");
  });
  it("сервер предлагает только Search Console, ресурс GA4 выбран раньше: шаг GA4 «пока недоступно», без «не выдан» и без «отметьте это право»", () => {
    const me: Me = { ...base, google_available: true, google_offered: ["gsc"], connections: [g({ scopes: [GSC_SCOPE] })], site: ga4Site };
    const ga4 = get(me, "ga4");
    expect(ga4.state).toBe("not_offered");
    expect(ga4.note).toContain("GA4 сейчас не подключаем");
    expect(ga4.note).not.toMatch(/не выдан|отметьте|заново/);
    expect(get(me, "search_console").state).toBe("todo");
    // не предлагается, но право уже выдано раньше: шаг работает как обычно
    expect(get({ ...me, connections: [g()] }, "ga4").state).toBe("done");
  });
  it("не предлагается, но выдан раньше: шаг GA4 работает как обычно, а при «нужно действие» GA4 без права не требует действия", () => {
    const kept: Me = { ...base, google_available: true, google_offered: ["gsc"], connections: [g()], site };
    expect(ids(kept)).not.toContain("ga4"); // не выбран: шага нет
    const withGa4 = { ...kept, site: { ...site, ga4_property_id: "7" } };
    expect(get(withGa4, "ga4").state).toBe("done");
    // «нужно действие» при gsc: выдан только Search Console, GA4 не предлагается и не выдан, действия по нему нет
    const act: Me = { ...base, google_available: true, google_offered: ["gsc"], connections: [g({ status: "action_required", reason: "refresh_rejected", scopes: [GSC_SCOPE] })], site: { ...site, ga4_property_id: "7" } };
    expect(get(act, "search_console").state).toBe("attention");
    expect(get(act, "ga4").state).toBe("not_offered");
    expect(get(act, "ga4").note).not.toContain("Нужно действие");
    // при «нужно действие» с выданным GA4 действие нужно по обоим
    expect(get({ ...act, connections: [g({ status: "action_required", reason: "refresh_rejected" })] }, "ga4").state).toBe("attention");
  });
  it("«нужно действие» у Google не зависит от Яндекса и наоборот", () => {
    const me: Me = { ...base, google_available: true, connections: [base.connections[0], g({ status: "action_required", reason: "refresh_rejected" })], site };
    expect(get(me, "search_console").state).toBe("attention");
    expect(get(me, "metrika").state).toBe("done");
    const yaBad: Me = { ...me, connections: [{ provider: "yandex", status: "action_required", scopes: [], updated_at: null }, g()] };
    expect(get(yaBad, "metrika").state).toBe("attention");
    expect(get(yaBad, "search_console").state).toBe("todo");
  });
  it("отключенный Google: шаг «не сделано», не «нужно действие»", () => {
    const me: Me = { ...base, google_available: true, connections: [g({ status: "revoked", scopes: [] })], site: ga4Site };
    expect(get(me, "ga4").state).toBe("todo");
    expect(get(me, "search_console").state).toBe("todo");
  });
  it("права не пришли списком: нет данных, а не «не выдано»", () => {
    const me: Me = { ...base, google_available: true, connections: [g({ scopes: [] })], site: ga4Site };
    expect(get(me, "ga4").state).toBe("unknown");
  });
});

describe("шаги запуска: пропущенное клиентом (Issue #437)", () => {
  const skipped = new Set(["metrika", "webmaster"]);
  const steps = (me: Me, briefFilled: boolean | null = false) => computeSteps(me, { briefFilled, skipped });
  it("пропущенное не «не сделано», а «пропущено, можно подключить позже»", () => {
    const m = steps(base).find((s) => s.id === "metrika")!;
    expect(m.state).toBe("skipped");
    expect(m.note).toMatch(/можно подключить позже/);
    expect(steps(base).filter((s) => s.state === "todo").map((s) => s.id)).toEqual(["site", "access", "brief"]);
  });
  it("порядок любой: бриф и сайт не зависят от подключений и не блокируются пропуском", () => {
    const all = steps(base, false);
    expect(all.find((s) => s.id === "brief")!.state).toBe("todo");
    expect(all.find((s) => s.id === "site")!.state).toBe("todo");
  });
  it("подключенное остается подключенным, проблемное не прячется за пропуском", () => {
    const connected = { ...base, site: { url: "https://a.ru", engine: "tilda" as const, blog_place: "subdomain" as const, metrika_counter_id: "1", webmaster_host_id: null } };
    expect(steps(connected).find((s) => s.id === "metrika")!.state).toBe("done");
    const bad = { ...base, connections: [{ provider: "yandex" as const, status: "action_required" as const, scopes: [], updated_at: null }] };
    expect(steps(bad).find((s) => s.id === "metrika")!.state).toBe("attention");
  });
  it("без пометок поведение прежнее", () => {
    expect(computeSteps(base, { briefFilled: false }).find((s) => s.id === "metrika")!.state).toBe("todo");
  });
});

describe("шаг «Доступ» у сайта не на WordPress: состояние берется из блога (Issue #567)", () => {
  const tilda = { ...base, site: { url: "https://a.ru", engine: "tilda" as const, blog_place: "subdomain" as const, metrika_counter_id: null, webmaster_host_id: null } };
  const blog = (state: "not_configured" | "disabled" | "unverified" | "blocked" | "ready", host: string | null = null) => ({ status: "ready" as const, data: { state, host } as import("./api/types").BlogView });
  const step = (me: Me, blogLoad?: Parameters<typeof computeSteps>[1]["blog"], skipped?: ReadonlySet<string>) => computeSteps(me, { briefFilled: false, blog: blogLoad, skipped }).find((s) => s.id === "access")!;
  it("название про блог, а не про доступ", () => {
    expect(step(tilda).title).toBe("Блог для публикации статей");
  });
  it("нет ответа сервера: нет данных, не «не сделано»", () => {
    expect(step(tilda).state).toBe("unknown");
    expect(step(tilda, { status: "loading" }).state).toBe("unknown");
    expect(step(tilda, { status: "failed" }).note).toBe("Нет данных о состоянии блога");
  });
  it("блог подтвержден: сделано; ждет подтверждения: осталось; не запускается: нужно действие", () => {
    expect(step(tilda, blog("ready", "blog.a.ru")).state).toBe("done");
    expect(step(tilda, blog("ready", "blog.a.ru")).note).toMatch(/blog\.a\.ru/);
    expect(step(tilda, blog("unverified")).state).toBe("todo");
    expect(step(tilda, blog("blocked")).state).toBe("attention");
  });
  it("домен подтвержден, а адрес не откроется: нужно действие, а помеха у нас: настраиваем мы (раунд 9 №1206)", () => {
    const bad = (status: "ok" | "problem" | null, problems: string[] = []) => ({ status: "ready" as const, data: { state: "ready", host: "blog.a.ru", dns: { status, problems, checked_at: null } } as unknown as import("./api/types").BlogView });
    const alone = (b: ReturnType<typeof bad>) => computeSteps(tilda, { briefFilled: true, blog: b }).find((s) => s.id === "access")!;
    const said = (over: object) => ({ status: "ready", data: { state: "connected", kind: "blog", reason: null, fix: null, handoff: null, handoff_at: null, blog_place: "subdomain", blog_url: null, publisher: "on", ...over } }) as PublishConnectionLoad;
    const full = (over: object) => applyPublishConnection(computeSteps(tilda, { briefFilled: true, blog: { status: "loading" } }), said(over)).find((s) => s.id === "access")!;
    const client = { state: "attention", note: expect.stringContaining("что мешает, видно в карточке блога") };
    const team = { state: "done", waitingUs: true, note: expect.stringContaining("с нашей стороны") };
    expect(alone(bad("problem", ["caa_critical"]))).toMatchObject(client);
    expect(alone(bad("problem", ["caa_critical", "target_caa_blocks"]))).toMatchObject(client);
    expect(alone(bad("problem", ["target_caa_blocks"]))).toMatchObject(team);
    expect(full({ state: "error", fix: "blog_dns" })).toMatchObject(client);
    expect(full({ state: "team_pending", reason: "blog_address" })).toMatchObject(team);
    const waits = (format_wait: string) => full({ state: "team_pending", kind: "repo", reason: "format_pending", format_wait });
    expect(waits("article")).toMatchObject({ state: "attention", note: expect.stringContaining("нужна одна статья") });
    expect(waits("confirm")).toMatchObject({ state: "attention", note: expect.stringContaining("подтверждает владелец кабинета") });
    expect(waits("team")).toMatchObject({ state: "done", waitingUs: true });
    for (const fine of ["ok", null] as const) expect(alone(bad(fine))).toMatchObject({ state: "done", note: expect.stringContaining("домен подтвержден") });
  });
  it("не подключен или выключен: осталось; пропущенное помечено пропущенным", () => {
    expect(step(tilda, blog("not_configured")).state).toBe("todo");
    expect(step(tilda, blog("disabled")).state).toBe("todo");
    expect(step(tilda, blog("not_configured"), new Set(["blog"])).state).toBe("skipped");
    // Как строка «Блог» на «Подключениях» (withSkip, Issue #568): пропуск прячет «ждет подтверждения», а «блог не запускается» нет.
    expect(step(tilda, blog("unverified"), new Set(["blog"])).state).toBe("skipped");
    expect(step(tilda, blog("blocked"), new Set(["blog"])).state).toBe("attention");
    expect(step(tilda, { status: "failed" }, new Set(["blog"])).state).toBe("skipped");
    expect(step(tilda, { status: "loading" }, new Set(["blog"])).state).toBe("unknown");
    // пометка прежней версии («access») у сайта не на WordPress тоже пропуск блога
    expect(step(tilda, blog("not_configured"), new Set(["access"])).state).toBe("skipped");
  });
  it("WordPress и сайт без адреса: прежний шаг про доступ", () => {
    expect(step({ ...tilda, site: { ...tilda.site, engine: "wordpress" as const } }).title).toBe("Доступ к сайту для публикации");
    expect(step(base).title).toBe("Доступ к сайту для публикации");
  });
});

describe("шаг «Доступ» у WordPress по ответу сервера (Issue #568)", () => {
  const wpMe: Me = { ...base, site: { url: "https://lida.example", engine: "wordpress", metrika_counter_id: "1", webmaster_host_id: "h" } };
  const ready = (status: WordPressAccess["status"]) => ({ status: "ready" as const, data: { status } as WordPressAccess });
  const access = (wordpress?: WordPressLoad, skipped?: ReadonlySet<string>) => computeSteps(wpMe, { briefFilled: true, wordpress, skipped }).find((s) => s.id === "access")!;
  it("пароль не выдан: «не сделано» и сказано, что статьи без него не выйдут, а не «нет данных»", () => {
    const s = access(ready("not_connected"));
    expect(s.state).toBe("todo");
    expect(s.note).toMatch(/без него статьи на сайт не выйдут/);
  });
  it("выдан: сделано; перестал работать: нужно действие", () => {
    expect(access(ready("connected")).state).toBe("done");
    expect(access(ready("action_required")).state).toBe("attention");
  });
  it("ответа нет (не запрашивали, грузится, сбой): нет данных, а не «не выдан»", () => {
    expect(access(undefined).state).toBe("unknown");
    expect(access({ status: "loading" }).state).toBe("unknown");
    expect(access({ status: "failed" }).note).toBe("Состояние доступа получить не удалось");
  });
  it("пропущен: «пропущено», но сказано, что статьи не выйдут; сломанный доступ пропуск не прячет", () => {
    const skipped = new Set(["access"]);
    expect(access(ready("not_connected"), skipped).state).toBe("skipped");
    expect(access(ready("not_connected"), skipped).note).toMatch(/не выйдут/);
    expect(access(ready("action_required"), skipped).state).toBe("attention");
    // сбой ответа при пропуске: «пропущено», как строка «Подключений», а не «нет данных» рядом с меткой «Пропущено»
    expect(access({ status: "failed" }, skipped).state).toBe("skipped");
    expect(access({ status: "loading" }, skipped).state).toBe("unknown");
  });
  it("без сайта шаг «не сделано», как строка «Подключений»", () => {
    expect(computeSteps(base, { briefFilled: true }).find((s) => s.id === "access")!.state).toBe("todo");
  });
});

describe("шаг «Доступ» у сайта из репозитория GitHub (решение 131)", () => {
  const stat = { ...base, site: { url: "https://a.ru", engine: "static" as const, metrika_counter_id: null, webmaster_host_id: null } };
  const acc = (status: "none" | "no_format" | "active" | "needs_action") =>
    ({ status: "ready" as const, data: { status, reason: null, repo: null, token_mask: null, expires_at: null, checked_at: null, format: null, consent_version: "v" } as import("./api/types").RepoAccess });
  const step = (repo?: Parameters<typeof computeSteps>[1]["repo"], skipped?: ReadonlySet<string>) => computeSteps(stat, { briefFilled: false, repo, skipped }).find((s) => s.id === "access")!;
  it("название как у экрана блога, без слова «репозиторий»", () => expect(step().title).toBe("Подключение блога"));
  it("нет ответа, загрузка или сбой: нет данных, не «не выдан»", () => {
    expect(step().state).toBe("unknown");
    expect(step({ status: "loading" }).state).toBe("unknown");
    expect(step({ status: "failed" }).state).toBe("unknown");
    expect(step({ status: "failed" }, new Set(["access"])).state).toBe("skipped");
    expect(step({ status: "loading" }, new Set(["access"])).state).toBe("unknown");
  });
  it("состояния по ответу сервера", () => {
    expect(step(acc("none")).state).toBe("todo");
    expect(step(acc("none"), new Set(["access"])).state).toBe("skipped");
    expect(step(acc("active")).state).toBe("done");
    expect(step(acc("needs_action")).state).toBe("attention");
    expect(step(acc("needs_action"), new Set(["access"])).state).toBe("attention");
  });
  it("формат ждет нас: шаг клиента сделан, но заметка честно говорит, что статьи пока не выходят", () => {
    const s = step(acc("no_format"));
    expect(s.state).toBe("done");
    expect(s.note).toMatch(/не выходят/);
  });
});

// Итог места публикации по GET /api/publish-connection, как на экране «Подключение блога» (приемка PR 926, С1).
describe("готовность статей по статусу сервера (приемка PR 926, С1)", () => {
  const site = { url: "https://a.ru", engine: "tilda" as const, blog_place: "path" as const, blog_url: "https://a.ru/blog/", metrika_counter_id: "1", webmaster_host_id: "h", tilda_connected: true };
  const pc = (state: PublishConnection["state"], extra: Partial<PublishConnection> = {}): PublishConnectionLoad => ({
    status: "ready",
    data: { state, kind: "tilda", reason: null, fix: null, handoff: null, handoff_at: null, blog_place: "path", blog_url: "https://a.ru/blog/", publisher: "on", ...extra },
  });
  const run = (me: Me, load: PublishConnectionLoad | undefined, skipped?: ReadonlySet<string>) => applyPublishConnection(computeSteps(me, { briefFilled: true, skipped }), load);
  const access = (steps: ReturnType<typeof run>) => steps.find((s) => s.id === "access")!;
  const me = { ...base, site };

  it("Тильду подключил админ, сервер включает публикацию (server_pending): «Настраиваем мы», не «Готова»", () => {
    const steps = run(me, pc("team_pending", { reason: "server_pending" }));
    const r = readiness(steps).articles;
    expect(r.state).toBe("waiting_us");
    expect(r.text).toMatch(/Тильду включает команда Echo AI/);
  });
  it("ошибка на сервере (engine_changed): «Нужно действие», шаг попадает в нерешенные", () => {
    const steps = run(me, pc("error", { kind: "blog", reason: "engine_changed", fix: "engine_changed" }));
    expect(access(steps).state).toBe("attention");
    expect(readiness(steps).articles.state).toBe("attention");
  });
  it("передано помощнику: «Ждем помощника»", () => {
    expect(readiness(run(me, pc("developer_pending", { handoff: "agent" }))).articles.state).toBe("waiting_helper");
  });
  it("ручной раздел: «Ставите сами»; адрес без канала (action_required): не сделано", () => {
    expect(readiness(run(me, pc("manual"))).articles.state).toBe("manual");
    const todo = run(me, pc("action_required", { fix: "no_access" }));
    expect(access(todo).state).toBe("todo");
  });
  it("подключено, но публикатор у нас не запущен: «Настраиваем мы»; запущен: «Готова»", () => {
    expect(readiness(run(me, pc("connected", { publisher: "off" }))).articles.state).toBe("waiting_us");
    expect(readiness(run(me, pc("connected"))).articles.state).toBe("ready");
  });
  it("нет ответа сервера: «Нет данных», а не «Готова»; пропуск клиента сохраняется, кроме ошибки", () => {
    expect(readiness(run(me, { status: "failed" })).articles.state).toBe("unknown");
    const skip = new Set(["access"]);
    const noPlace = { ...base, site: { ...site, blog_place: null, tilda_connected: false } };
    expect(access(run(noPlace, pc("action_required"), skip)).state).toBe("skipped");
    expect(access(run(noPlace, pc("error", { fix: "engine_changed" }), skip)).state).toBe("attention");
  });
  it("ответ еще идет: шаги не меняются", () => {
    const before = computeSteps(me, { briefFilled: true });
    expect(applyPublishConnection(before, { status: "loading" })).toEqual(before);
  });
});
