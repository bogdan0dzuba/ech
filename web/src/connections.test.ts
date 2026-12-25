import { beforeEach, describe, expect, it } from "vitest";
import type { BlogView, Connection, GoogleSiteAdd, Me, WordPressAccess } from "./api/types";
import { badgeOf, blogState, connectionsSummary, firstOpenService, parseSkipped, publishingLine, readSkipped, serviceViews, setSkipped, summary, type Extras, type ServiceId } from "./connections";
import { GA4_SCOPE, GOOGLE_NOW, GSC_SCOPE } from "./google";

const site = (over: Partial<NonNullable<Me["site"]>> = {}): Me["site"] => ({ url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null, ...over });
const ya = (status: Connection["status"] = "connected"): Connection => ({ provider: "yandex", status, scopes: [], updated_at: null });
const me = (over: Partial<Me> = {}): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
  ...over,
});
const none = new Set<ServiceId>();
const by = (m: Me, skipped: ReadonlySet<ServiceId> = none, extras = {}) => Object.fromEntries(serviceViews(m, skipped, extras).map((v) => [v.id, v]));
const wp = (status: WordPressAccess["status"]) => ({ status: "ready" as const, data: { status } as WordPressAccess });
const blog = (state: BlogView["state"], host: string | null = null) => ({ status: "ready" as const, data: { state, host } as BlogView });

describe("состояния сервисов на экране «Подключения»", () => {
  it("пустой клиент: сайт не подключен, остальным нужен сайт, никто не «подключен»", () => {
    const v = by(me());
    expect(v.site.state).toBe("not_connected");
    expect(v.metrika.needsSite).toBe(true);
    expect(v.webmaster.needsSite).toBe(true);
    expect(v.access.needsSite).toBe(true);
    expect(Object.values(v).filter((x) => x.state === "connected")).toHaveLength(0);
    expect(v.site.skippable).toBe(false);
  });

  it("карточка Вебмастера показывает адрес выбранного сайта, а не «Сайт выбран» (Issue #507)", () => {
    expect(by(me({ connections: [ya()], site: site({ webmaster_host_id: "https:lida-ai.ru:443" }) })).webmaster.note).toBe("lida-ai.ru");
    expect(by(me({ connections: [ya()], site: site({ webmaster_host_id: "http:old.example.ru:80" }) })).webmaster.note).toBe("http://old.example.ru");
    expect(by(me({ connections: [ya()], site: site({ webmaster_host_id: "https:example.ru:8443" }) })).webmaster.note).toBe("example.ru:8443");
    // нечитаемый идентификатор: адрес не выдумываем
    expect(by(me({ connections: [ya()], site: site({ webmaster_host_id: "h1" }) })).webmaster.note).toBe("Сайт выбран");
  });

  it("что осталось выбрать названо и короткое: заметка закрытой строки на компьютере идет в одну строку шириной 250 px (около 36 знаков)", () => {
    const v = by(me({ connections: [ya()], site: site() }));
    expect(v.metrika.note).toBe("Осталось выбрать счетчик Метрики");
    expect(v.webmaster.note).toBe("Осталось выбрать сайт в Вебмастере");
    for (const x of [v.metrika.note, v.webmaster.note, by(me({ connections: [ya()] })).metrika.note]) expect(x.length).toBeLessThanOrEqual(36);
  });

  it("Яндекс подключен, сайта нет: Метрика и Вебмастер ждут сайт, а не «В процессе»", () => {
    const v = by(me({ connections: [ya()] }));
    for (const x of [v.metrika, v.webmaster]) {
      expect(x.state).toBe("not_connected");
      expect(x.note).toBe("Сначала нужен адрес сайта");
    }
  });

  it("порядок любой: Вебмастер подключен раньше Метрики и не зависит от нее", () => {
    const v = by(me({ connections: [ya()], site: site({ webmaster_host_id: "h1" }) }));
    expect(v.webmaster.state).toBe("connected");
    expect(v.webmaster.canDisconnect).toBe(true);
    expect(v.metrika.state).toBe("in_progress");
    expect(v.metrika.canDisconnect).toBe(false);
  });

  it.each([
    ["needs_confirm", "action_required", /Нет доступа к данным сайта в Вебмастере/],
    ["host_missing", "action_required", /нет в Вебмастере/],
    ["checking", "in_progress", /проверяет права/],
    ["unavailable", "no_data", /не ответил/],
  ] as const)("права на сайт %s: Вебмастер не «Подключено» (Issue #454)", (rights, state, note) => {
    const v = by(me({ connections: [ya()], site: site({ webmaster_host_id: "https:lida-ai.ru:443", webmaster_rights: rights }) }));
    expect(v.webmaster.state).toBe(state);
    expect(v.webmaster.note).toMatch(note);
    expect(v.webmaster.canDisconnect).toBe(true); // выбранный сайт по-прежнему можно отключить
  });

  it("права подтверждены или нет данных о правах: Вебмастер подключен как раньше", () => {
    for (const rights of ["ok", null, undefined] as const) {
      const v = by(me({ connections: [ya()], site: site({ webmaster_host_id: "https:lida-ai.ru:443", webmaster_rights: rights }) }));
      expect(v.webmaster.state).toBe("connected");
      expect(v.webmaster.note).toBe("lida-ai.ru");
    }
  });

  it("сайт на адресе Тильды: сразу говорим о своем домене, движок еще не сохранен (№1206)", () => {
    const note = (over: object) => blogState(me({ site: site({ url: "https://kuhni-proba.tilda.ws", ...over }) }), undefined).note;
    expect(note({ engine: "unknown" })).toMatch(/нужен свой домен.*tilda\.ws/);
    expect(note({ engine: "tilda" })).toMatch(/нужен свой домен/);
    expect(note({ engine: "tilda", url: "https://kuhni-proba.ru" })).toMatch(/кабинет сам найдет/);
    expect(note({ engine: "static", url: "https://kuhni.github.io" })).toMatch(/кабинет сам найдет/); // раздел на GitHub Pages бывает
  });

  it("права подтвердит идущая настройка: ждем код, отдельного действия не просим (№1206)", () => {
    const v = (over: object) => by(me({ connections: [ya()], site: site({ webmaster_host_id: "https:lida-ai.ru:443", webmaster_by_setup: true, ...over }) })).webmaster;
    expect(v({ webmaster_rights: "needs_confirm" })).toMatchObject({ state: "in_progress", note: expect.stringMatching(/^Ждет код на сайте/) });
    expect(v({ webmaster_rights: "host_missing" }).state).toBe("action_required"); // сайта в Вебмастере нет: код не поможет
  });

  it("проблема с доступом к Яндексу главнее прав на сайт; без выбранного сайта права не показываются", () => {
    expect(by(me({ connections: [ya("revoked")], site: site({ webmaster_host_id: "h", webmaster_rights: "needs_confirm" }) })).webmaster.note).toMatch(/подключите Яндекс заново/);
    expect(by(me({ connections: [ya()], site: site({ webmaster_rights: "needs_confirm" }) })).webmaster.state).toBe("in_progress"); // сайт не выбран
  });

  it("отложенный Вебмастер с проблемой прав не прячется под «Пропущено»", () => {
    const m = me({ connections: [ya()], site: site({ webmaster_host_id: "h", webmaster_rights: "needs_confirm" }) });
    expect(by(m, new Set<ServiceId>(["webmaster"])).webmaster.state).toBe("action_required");
  });

  it("Метрика подключена без Вебмастера: Вебмастер в процессе, Метрика подключена", () => {
    const v = by(me({ connections: [ya()], site: site({ metrika_counter_id: "123" }) }));
    expect(v.metrika.state).toBe("connected");
    expect(v.metrika.note).toBe("Счетчик 123");
    expect(v.webmaster.state).toBe("in_progress");
  });

  it("Яндекс не подключен: Метрика и Вебмастер «не подключено», а не «ошибка»", () => {
    const v = by(me({ site: site() }));
    expect(v.metrika.state).toBe("not_connected");
    expect(v.webmaster.state).toBe("not_connected");
  });

  it("доступ к Яндексу отозван или перестал работать: «нужно действие», выбранное не прячется", () => {
    expect(by(me({ connections: [ya("action_required")], site: site({ metrika_counter_id: "1" }) })).metrika.state).toBe("action_required");
    expect(by(me({ connections: [ya("revoked")], site: site({ webmaster_host_id: "h" }) })).webmaster.state).toBe("action_required");
    expect(by(me({ connections: [ya("error")], site: site() })).metrika.state).toBe("error");
  });

  it("пропуск: не подключенное становится «пропущено», остальные карточки не затронуты", () => {
    const v = by(me({ connections: [ya()], site: site() }), new Set<ServiceId>(["metrika"]));
    expect(v.metrika.state).toBe("skipped");
    expect(v.metrika.note).toMatch(/можно подключить позже/);
    expect(v.webmaster.state).toBe("in_progress");
    expect(v.site.state).toBe("connected");
  });

  it("пропуск не прячет подключенное и проблемное", () => {
    const skipped = new Set<ServiceId>(["metrika", "webmaster"]);
    expect(by(me({ connections: [ya()], site: site({ metrika_counter_id: "1" }) }), skipped).metrika.state).toBe("connected");
    expect(by(me({ connections: [ya("action_required")], site: site() }), skipped).webmaster.state).toBe("action_required");
  });

  it("сайт нельзя пропустить, даже если пометка записана", () => {
    expect(by(me(), new Set(["site"] as unknown as ServiceId[])).site.state).toBe("not_connected");
  });

  it("доступ WordPress: состояние только из ответа сервера, сбой ответа это «нет данных»", () => {
    const m = me({ site: site() });
    expect(by(m, none, { wordpress: { status: "loading" } }).access.state).toBe("loading");
    expect(by(m, none, { wordpress: { status: "failed" } }).access.state).toBe("no_data");
    expect(by(m, none, { wordpress: wp("connected") }).access.state).toBe("connected");
    const chosen = (source: "auto" | "manual" | null, id: number | null, sections: WordPressAccess["sections"] = []) =>
      by(m, none, { wordpress: { status: "ready" as const, data: { status: "connected", section: { source, id, name: null }, sections } as unknown as WordPressAccess } }).access;
    expect(chosen("auto", null)).toMatchObject({ state: "connected", note: expect.stringContaining("Раздел для статей не нашли") });
    expect(chosen("auto", null, null).note).toContain("Разделы сайта прочитать не удалось");
    expect(chosen(null, null, null).note).toBe("Пароль приложения WordPress сохранен");
    expect(chosen("auto", 7).note).not.toContain("не нашли");
    expect(chosen("manual", null).note).not.toContain("не нашли");
    expect(by(m, none, { wordpress: wp("action_required") }).access.state).toBe("action_required");
    expect(by(m, none, { wordpress: wp("not_connected") }).access.state).toBe("not_connected");
    expect(by(m, none, { wordpress: wp("revoked") }).access.state).toBe("not_connected");
  });

  it("у Тильды, Битрикса, «другого» и «не знаю» строки «Доступ» нет: способ публикации это блог (Issue #567)", () => {
    for (const engine of ["tilda", "bitrix", "other", "unknown"] as const) {
      const m = me({ site: site({ engine }) });
      expect(by(m).access).toBeUndefined();
      expect(by(m).blog).toBeTruthy();
    }
    expect(by(me({ site: site() })).access).toBeTruthy();
  });

  it("строка блога говорит, что доступ в сайт и пароли не нужны (Issue #567)", () => {
    expect(by(me({ site: site({ engine: "tilda", blog_place: "subdomain" }) })).blog.about).toMatch(/доступ в сайт и пароли не нужны/);
  });

  it("без ответа «где выходят статьи» строка блога просит ответить, а не показывает состояние блога (решение 768)", () => {
    const m = me({ site: site({ engine: "tilda", blog_place: null }) });
    const v = by(m, none, { blog: blog("ready", "blog.ventprom.example") }).blog;
    expect(v.state).toBe("not_connected");
    expect(v.note).toBe("Блог не подключен: кабинет сам найдет его на сайте");
  });

  it("честные метки: адрес сайта «Адрес указан», раздел, где ставит клиент, «Настроено» без галочки, а не «Подключено» (решения 804, 809)", () => {
    const v = by(me({ site: site() }));
    expect(badgeOf(v.site).label).toBe("Адрес указан");
    const m = me({ site: site({ engine: "other", blog_place: "path", blog_url: "https://ventprom.example/blog/" }) });
    const b = by(m, none, { blog: blog("not_configured") }).blog;
    expect(b.state).toBe("configured"); // шаг пройден: клиент ответил, где выходят статьи; мы не публикуем сами
    expect(badgeOf(b).label).toBe("Настроено");
    expect(b.note).toMatch(/Мы не публикуем сами/);
    // блог на поддомене ведем мы: там «Подключено» честное
    const sub = by(me({ site: site({ engine: "tilda", blog_place: "subdomain" }) }), none, { blog: blog("ready", "blog.ventprom.example") }).blog;
    expect(badgeOf(sub).label).toBe("Подключено");
    // проблемное своей меткой не закрывается
    expect(badgeOf({ ...v.site, state: "action_required" }).label).toBe("Нужно действие");
  });

  it("сводка: раздел сайта, где статьи ставит клиент, не дает «Все подключено» (решения 804, 809)", () => {
    const full = { metrika_counter_id: "111", webmaster_host_id: "https:ventprom.example:443" };
    const m = me({ connections: [ya()], site: site({ engine: "tilda", blog_place: "path", blog_url: "https://ventprom.example/blog/", ...full }) });
    const s = connectionsSummary(m, serviceViews(m, none, { blog: blog("not_configured") }));
    expect(s.title).toBe("Шаги пройдены, настроено: 1");
    expect(s.connected).toBe(s.total - 1);
    // блог на поддомене ведем мы: там «Все подключено» честное
    const sub = me({ connections: [ya()], site: site({ engine: "tilda", blog_place: "subdomain", ...full }) });
    expect(connectionsSummary(sub, serviceViews(sub, none, { blog: blog("ready", "blog.ventprom.example") })).title).toBe("Все подключено");
    // указанный адрес сайта в счет «подключено» не входит
    const part = me({ connections: [ya()], site: site({ engine: "tilda", blog_place: "path", blog_url: "https://ventprom.example/blog/" }) });
    expect(connectionsSummary(part, serviceViews(part, none, { blog: blog("not_configured") })).title).toBe("Подключено 1 из 4, настроено: 1");
    // адрес не указан: шаг сайта не пройден, «Все подключено» невозможно даже при пропущенных остальных
    const noSite = me({ connections: [ya()] });
    const skippedAll = new Set<ServiceId>(["metrika", "webmaster", "access", "blog"]);
    const t = connectionsSummary(noSite, serviceViews(noSite, skippedAll)).title;
    expect(t).not.toMatch(/Все подключено/);
    expect(t).toMatch(/^Подключено 1 из \d+/);
  });

  it("раздел сайта при включенном блоге на поддомене: «нужно действие», статьи ждут (решение 768)", () => {
    const m = me({ site: site({ engine: "tilda", blog_place: "path", blog_url: "https://ventprom.example/blog/" }) });
    expect(by(m, none, { blog: blog("ready", "blog.ventprom.example") }).blog.state).toBe("error");
    expect(by(m, none, { blog: blog("ready", "blog.ventprom.example") }).blog.note).toMatch(/блог на поддомене еще работает/);
    expect(by(m, none, { blog: blog("disabled") }).blog.state).toBe("configured");
    // начатый, но не подтвержденный или сломанный блог публикатор не использует: статьи не ждут, «ставите вы»
    for (const st of ["unverified", "blocked"] as const) {
      expect(by(m, none, { blog: blog(st, "blog.ventprom.example") }).blog.state).toBe("configured");
      expect(by(m, none, { blog: blog(st, "blog.ventprom.example") }).blog.note).toMatch(/вы или помощник ставите страницу и вносите адрес/);
    }
    // не «Подключено»: к сайту мы не подключены и сами не публикуем (решение 804)
    const note = by(m, none, { blog: blog("not_configured") }).blog.note;
    expect(note).toMatch(/Раздел https:\/\/ventprom\.example\/blog\/\. Мы не публикуем сами: вы или помощник ставите страницу и вносите адрес/);
    expect(badgeOf({ state: "configured" }).label).toBe("Настроено");
    expect(badgeOf({ state: "configured" }).tone).toBeUndefined();
  });

  it("Тильда подключена админом: раздел сайта ведем мы, «ставите вы» не пишем (решение 813)", () => {
    const m = me({ site: site({ engine: "tilda", blog_place: "path", blog_url: "https://ventprom.example/blog/", tilda_connected: true }) });
    const v = by(m, none, { blog: blog("not_configured") }).blog;
    expect(v.about).toMatch(/ставим мы/);
    expect(v.about).not.toMatch(/ставите их вы/);
    expect(v.note).toMatch(/на Тильде ставим мы/);
  });

  it("блог: только для сайтов не на WordPress; состояния по ответу сервера", () => {
    expect(by(me({ site: site() })).blog).toBeUndefined();
    const m = me({ site: site({ engine: "tilda", blog_place: "subdomain" }) });
    expect(by(m).blog.state).toBe("loading");
    expect(by(m, none, { blog: { status: "failed" } }).blog.state).toBe("no_data");
    expect(by(m, none, { blog: blog("not_configured") }).blog.state).toBe("not_connected");
    expect(by(m, none, { blog: blog("disabled") }).blog.state).toBe("not_connected");
    expect(by(m, none, { blog: blog("unverified") }).blog.state).toBe("in_progress");
    expect(by(m, none, { blog: blog("blocked") }).blog.state).toBe("error");
    const ready = by(m, none, { blog: blog("ready", "blog.ventprom.example") }).blog;
    expect(ready.state).toBe("connected");
    expect(ready.note).toMatch(/blog\.ventprom\.example/);
    // владение подтверждено, а адрес не откроется (раунд 9 №1206)
    const bad = { status: "ready" as const, data: { ...blog("ready").data, dns: { status: "problem", problems: ["caa_critical"], checked_at: null } } as BlogView };
    expect(by(m, none, { blog: bad }).blog).toMatchObject({ state: "error", note: expect.stringContaining("пока не откроется") });
    const ours = { ...bad, data: { ...bad.data, dns: { status: "problem", problems: ["target_caa_blocks"], checked_at: null } } as BlogView };
    expect(by(m, none, { blog: ours }).blog).toMatchObject({ state: "in_progress", note: expect.stringContaining("с нашей стороны") });
  });

  it("Google: без настройки на сервере и без подключения нет ни карточки, ни «скоро»", () => {
    expect(serviceViews(me({ site: site() }), none).map((v) => v.id)).not.toContain("google");
    expect(serviceViews(me({ site: site(), google_available: false }), none).map((v) => v.id)).not.toContain("google");
  });

  it("Google: карточка рядом с Вебмастером, состояние из ответа сервера, сайт и ресурс выбираются раздельно", () => {
    const g = (c: Partial<Connection> = {}): Connection => ({ provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: null, ...c });
    const ids = serviceViews(me({ site: site(), google_available: true }), none).map((v) => v.id);
    expect(ids.slice(0, 4)).toEqual(["site", "metrika", "webmaster", "google"]);
    const gv = (m: Me, sk = none) => serviceViews(m, sk).find((v) => v.id === "google")!;
    expect(gv(me({ site: site(), google_available: true })).state).toBe("not_connected");
    expect(gv(me({ site: site(), google_available: true, connections: [g()] })).state).toBe("in_progress");
    const chosen = gv(me({ site: site({ gsc_site_url: "sc-domain:a.ru", ga4_property_id: "123" }), connections: [g()] }));
    expect(chosen.state).toBe("connected");
    expect(chosen.note).toMatch(/Search Console: подключен, сайт a\.ru\. GA4: подключен, ресурс №123/);
    expect(gv(me({ site: site(), connections: [g({ status: "action_required", reason: "refresh_rejected" })] })).state).toBe("action_required");
    expect(gv(me({ site: site(), connections: [g({ status: "error" })] })).state).toBe("error");
    // подключенный раньше Google виден и без google_available: его надо уметь отключить
    expect(gv(me({ site: site(), google_available: false, connections: [g()] })).state).toBe("in_progress");
    // строка короткая; обещания про «Здоровье сайта» и позиции живут внутри шага Google (GOOGLE_NOW)
    const about = serviceViews(me({ site: site(), google_available: true }), none).find((v) => v.id === "google")!.about;
    expect(about).toContain("раз в сутки");
    expect(about).not.toMatch(/позици|трафик.*обещ|гарант/i);
    expect(GOOGLE_NOW).toContain("выводятся в «Обзоре» и в «Аналитике»");
    expect(GOOGLE_NOW).toContain("не обещаем");
    // выбран только Search Console, GA4 выдан и предлагается: это полное подключение, GA4 назван «по желанию» (решение 802)
    const gscNoGa = gv(me({ site: site({ gsc_site_url: "sc-domain:a.ru" }), google_available: true, connections: [g()] }));
    expect(gscNoGa.state).toBe("connected");
    expect(gscNoGa.note).toBe("Search Console: подключен, сайт a.ru. GA4: не подключен (только если счетчик уже стоит на сайте)");
    expect(gscNoGa.partial).toBeFalsy();
    expect(gscNoGa.longNote).toBe(true); // две части заметки: на широком списке второй строкой, строка про GA4 не уходит в многоточие
    expect(badgeOf(gscNoGa).label).toBe("Подключено");
    expect(gv(me({ site: site({ gsc_site_url: "sc-domain:a.ru", ga4_property_id: "123" }), connections: [g()] })).partial).toBeFalsy();
    expect(badgeOf(chosen).label).toBe("Подключено");
    // GA4 сервер не предлагает и он не выдан: Search Console одна и это полное подключение
    const scOnly = gv(me({ site: site({ gsc_site_url: "sc-domain:a.ru" }), google_available: true, google_offered: ["gsc"], connections: [g({ scopes: [GSC_SCOPE] })] }));
    expect(scOnly.state).toBe("connected");
    expect(scOnly.partial).toBeFalsy();
    // симметрично: выбран только ресурс GA4
    const gaNoGsc = gv(me({ site: site({ ga4_property_id: "123456" }), google_available: true, connections: [g()] }));
    expect(gaNoGsc.state).toBe("connected");
    expect(gaNoGsc.note).toContain("GA4: подключен, ресурс №123456");
    // выбран только GA4, Search Console нет: Search Console нужен для продвижения, это «частично»
    expect(gaNoGsc.note).toContain("Search Console: не подключен, выберите сайт в шаге Google");
    expect(gaNoGsc.partial).toBe(true);
    expect(badgeOf(gaNoGsc).label).toBe("Подключено частично");
    // право GA4 не выдано (выдан только Search Console, как у Лиды): «Подключено», без совета подключить заново
    const noGrant = gv(me({ site: site({ gsc_site_url: "sc-domain:a.ru" }), google_available: true, connections: [g({ scopes: [GSC_SCOPE] })] }));
    expect(noGrant.state).toBe("connected");
    expect(noGrant.note).toBe("Search Console: подключен, сайт a.ru. GA4: не подключен (только если счетчик уже стоит на сайте)");
    expect(noGrant.partial).toBeFalsy();
    // выбранный ресурс GA4 без права: выбранное клиентом не работает, это «частично»
    const stale = gv(me({ site: site({ gsc_site_url: "sc-domain:a.ru", ga4_property_id: "5" }), google_available: true, connections: [g({ scopes: [GSC_SCOPE] })] }));
    expect(stale.partial).toBe(true);
    expect(stale.note).toContain("GA4: ресурс №5 выбран, но доступ не выдан");
    // роль без права менять (участник): тот же текст, имени кнопки нет нигде
    const asMember = gv(me({ site: site({ gsc_site_url: "sc-domain:a.ru" }), google_available: true, membership_role: "member", connections: [g()] }));
    expect(asMember.note).toBe("Search Console: подключен, сайт a.ru. GA4: не подключен (только если счетчик уже стоит на сайте)");
    expect(gscNoGa.note).not.toContain("Изменить");
    // выбор без права (переподключили с меньшим набором): не «Подключено» и не «выбран» без оговорки
    const staleGsc = gv(me({ site: site({ gsc_site_url: "a.ru" }), google_available: true, connections: [g({ scopes: [GA4_SCOPE] })] }));
    expect(staleGsc.state).toBe("in_progress");
    expect(staleGsc.note).toContain("Search Console: сайт a.ru выбран, но доступ не выдан");
    // новое согласие просит оба права, даже если ресурс GA4 не выбран (решение владельца 19.12.2026)
    expect(staleGsc.note).toContain("Подключите Google заново и отметьте оба права");
    const staleBoth = gv(me({ site: site({ gsc_site_url: "a.ru", ga4_property_id: "5" }), google_available: true, connections: [g({ scopes: [GA4_SCOPE] })] }));
    expect(staleBoth.note).toContain("подключите Google заново и отметьте оба права");
    expect(staleGsc.note).not.toContain("осталось выбрать");
    // выдан GA4, но не выбран: и переподключение ради Search Console, и невыбранный ресурс
    expect(staleGsc.note).toContain("GA4: не подключен (только если счетчик");
    expect(staleGsc.note).not.toContain("отметьте это право");
    // выдан только GA4, сервер предлагает только Search Console: «подключите заново» отнимет GA4 (Issue #561), так не советуем
    const lossy = gv(me({ site: site({ gsc_site_url: "a.ru" }), google_available: true, google_offered: ["gsc"], connections: [g({ scopes: [GA4_SCOPE] })] }));
    expect(lossy.note).toContain("только вместо GA4");
    expect(lossy.note).toContain("GA4 перестанет собираться");
    expect(lossy.note).not.toContain("Подключите Google заново");
    expect(lossy.note).not.toContain("отметьте");
    const staleGa = gv(me({ site: site({ ga4_property_id: "123456" }), google_available: true, google_offered: ["gsc"], connections: [g({ scopes: [GSC_SCOPE] })] }));
    expect(staleGa.state).toBe("in_progress");
    expect(staleGa.note).toContain("GA4: ресурс №123456 выбран, но доступ не выдан");
    // GA4 не предлагается: без призыва переподключиться, как «Обзор»; выданный Search Console не выбран
    expect(staleGa.note).toContain("GA4 сейчас не подключаем");
    expect(staleGa.note).not.toContain("Подключите Google заново");
    expect(staleGa.note).not.toContain("..");
    expect(staleGa.note).toContain("Search Console: не подключен, выберите сайт в шаге Google");
    // зеркально: сервер предлагает только GA4, выдан только GA4, выбран сайт Search Console без права
    const staleGscMirror = gv(me({ site: site({ gsc_site_url: "a.ru" }), google_available: true, google_offered: ["ga4"], connections: [g({ scopes: [GA4_SCOPE] })] }));
    expect(staleGscMirror.state).toBe("in_progress");
    expect(staleGscMirror.note).toContain("Search Console: сайт a.ru выбран, но доступ не выдан");
    expect(staleGscMirror.note).toContain("Search Console появится позже");
    expect(staleGscMirror.note).not.toContain("Подключите Google заново");
    expect(staleGscMirror.note).toContain("GA4: не подключен (только если счетчик");
    // оба права сняты и оба предлагаются: «эти права»
    expect(gv(me({ site: site({ gsc_site_url: "a.ru", ga4_property_id: "9" }), google_available: true, connections: [g({ scopes: ["openid"] })] })).note).toContain("отметьте оба права");
    // у выданной половины выбор остается подключенным, у снятой оговорка
    const mixed = gv(me({ site: site({ gsc_site_url: "a.ru", ga4_property_id: "9" }), google_available: true, connections: [g({ scopes: [GA4_SCOPE] })] }));
    expect(mixed.state).toBe("connected");
    expect(mixed.note).toContain("GA4: подключен, ресурс №9");
    expect(mixed.partial).toBe(true);
    // про Search Console сказано один раз (общий текст про недостающее право), без «выбран, но доступ не выдан»
    expect(mixed.note).toContain("Search Console не подключен");
    expect(mixed.note).not.toContain("выбран, но доступ не выдан");
    // общего текста нет (сервер предлагает только Search Console), выбор GA4 остался от прежнего права: про него сказано
    const kept = gv(me({ site: site({ gsc_site_url: "a.ru", ga4_property_id: "9" }), google_available: true, google_offered: ["gsc"], connections: [g({ scopes: [GSC_SCOPE] })] }));
    expect(kept.note).toContain("Search Console: подключен, сайт a.ru");
    expect(kept.note).toContain("GA4: ресурс №9 выбран, но доступ не выдан");
    expect(kept.note).toContain("GA4 сейчас не подключаем");
    // выбранный сервис не работает (право снято, сервер его не предлагает): «Подключено частично», а не «Подключено»
    expect(kept.state).toBe("connected");
    expect(kept.partial).toBe(true);
    expect(badgeOf(kept).label).toBe("Подключено частично");
    // GA4 не предлагается и не выдан: молчим про него
    expect(gv(me({ site: site({ gsc_site_url: "sc-domain:a.ru" }), google_available: true, google_offered: ["gsc"], connections: [g({ scopes: [GSC_SCOPE] })] })).note).not.toMatch(/GA4/);
    // права неизвестны: «подключен» без источника не пишем, метки «частично» не ставим; GA4 не выбран, это факт выбора, а не прав
    const unknown = gv(me({ site: site({ gsc_site_url: "sc-domain:a.ru" }), google_available: true, connections: [g({ scopes: [] })] }));
    expect(unknown.note).toBe("Search Console: сайт a.ru. GA4: не подключен (только если счетчик уже стоит на сайте)");
    expect(unknown.partial).toBe(false);
    expect(badgeOf(unknown).label).toBe("Подключено");
    // выбраны оба: лишнего нет
    expect(chosen.note).not.toContain("не выбран");
    // сервер предлагает только Search Console: осталось выбрать только сайт, GA4 не упоминаем и «отметьте оба права» не говорим
    const gscOnly = gv(me({ site: site(), google_available: true, google_offered: ["gsc"], connections: [g({ scopes: [GSC_SCOPE] })] }));
    expect(gscOnly.state).toBe("in_progress");
    expect(gscOnly.note).toContain("осталось выбрать сайт Search Console");
    // сайт ведет карточка «Сайт в Google»: строка повторяет ее шаг (№1206, замечание 53)
    const wait: GoogleSiteAdd = { status: "active", need: "install_code", busy: false, can_start: false, tag: null, site: null, channel: "other", by_link: true, version: "v1", checked_at: null };
    const row = (m: Me, googleSite: GoogleSiteAdd) => serviceViews(m, new Set(), { googleSite }).find((v) => v.id === "google")!.note;
    const waits = me({ site: site(), google_available: true, google_offered: ["gsc"], connections: [g({ scopes: [GSC_SCOPE] })] });
    expect(row(waits, wait)).toBe("Google подключен. Поставьте код Google на сайт");
    expect(row(waits, { ...wait, status: "off" })).toContain("осталось выбрать сайт Search Console");
    // ход карточки экрану неизвестен («Помощь», Главная): выбирать не зовем, сайта в списке может и не быть
    expect(serviceViews({ ...waits, google_site_add: true }, new Set()).find((v) => v.id === "google")!.note).toBe("Google подключен, сайт в Search Console не выбран");
    const withGa4 = me({ site: site({ ga4_property_id: "5" }), google_available: true, connections: [g({ scopes: [GSC_SCOPE, GA4_SCOPE] })] });
    expect(row(withGa4, wait)).toMatch(/Поставьте код Google на сайт/);
    expect(row(withGa4, wait)).not.toContain("выберите сайт");
    expect(gscOnly.note).not.toMatch(/GA4|оба права|заново/);
    // не предлагается, но GA4 выдан раньше (решение 103, п. 2): GA4 читается, зовем выбрать сайт, GA4 назван «по желанию», «только Search Console» не пишем
    const gscKeptGa4 = gv(me({ site: site(), google_available: true, google_offered: ["gsc"], connections: [g()] }));
    expect(gscKeptGa4.state).toBe("in_progress");
    expect(gscKeptGa4.note).toContain("осталось выбрать сайт Search Console (GA4 по желанию)");
    expect(gscKeptGa4.note).not.toMatch(/только Search Console|оба права/);
    // Google выключен на сервере, у клиента «нужно действие»: честно, что подключить нельзя
    expect(gv(me({ site: site(), google_available: false, connections: [g({ status: "action_required" })] })).note).toContain("отключить Google можно в настройках");
    expect(gv(me({ site: site(), google_available: true, connections: [g({ status: "action_required" })] })).note).toContain("подключите Google заново");
    // пропуск скрывает только неподключенное
    expect(gv(me({ site: site(), google_available: true }), new Set<ServiceId>(["google"])).state).toBe("skipped");
    expect(gv(me({ site: site(), connections: [g({ status: "action_required" })] }), new Set<ServiceId>(["google"])).state).toBe("action_required");
    expect(gv(me({ google_available: true })).needsSite).toBe(true);
  });

  it("сводка: считает подключенные и пропущенные, загружающиеся и «нет данных» не считает", () => {
    const views = serviceViews(me({ connections: [ya()], site: site({ metrika_counter_id: "1" }) }), new Set<ServiceId>(["webmaster"]), { wordpress: { status: "loading" } });
    expect(summary(views)).toEqual({ connected: 2, skipped: 1, total: 4 });
  });

  it("с чего начать «Пройти по шагам»: первое не подключенное и не пропущенное", () => {
    const base = me({ connections: [ya()] });
    expect(firstOpenService(serviceViews(base, none))).toBe("site");
    expect(firstOpenService(serviceViews({ ...base, site: site() }, none))).toBe("metrika");
    expect(firstOpenService(serviceViews({ ...base, site: site() }, new Set<ServiceId>(["metrika"])))).toBe("webmaster");
    expect(firstOpenService(serviceViews({ ...base, site: site({ metrika_counter_id: "1", webmaster_host_id: "h" }) }, none))).toBeNull();
    expect(firstOpenService(serviceViews({ ...base, site: site() }, new Set<ServiceId>(["metrika", "webmaster"])))).toBeNull();
  });
});

describe("пометка «пропущено» в браузере", () => {
  beforeEach(() => window.localStorage.clear());

  it("ставится, читается, снимается; на каждого клиента отдельно", () => {
    expect(setSkipped("c1", "metrika", true)).toBe(true);
    expect([...readSkipped("c1")]).toEqual(["metrika"]);
    expect(readSkipped("c2").size).toBe(0);
    setSkipped("c1", "webmaster", true);
    setSkipped("c1", "metrika", false);
    expect([...readSkipped("c1")]).toEqual(["webmaster"]);
  });

  it("мусор в хранилище и неизвестные сервисы отбрасываются", () => {
    expect(parseSkipped("не json").size).toBe(0);
    expect(parseSkipped('{"a":1}').size).toBe(0);
    expect([...parseSkipped('["metrika","site","google",5]')]).toEqual(["metrika", "google"]);
  });

  it("сайт пропустить нельзя", () => {
    expect(setSkipped("c1", "site" as ServiceId, true)).toBe(false);
    expect(readSkipped("c1").size).toBe(0);
  });

  it("хранилище закрыто: возвращает false и не падает", () => {
    const orig = Storage.prototype.setItem;
    Storage.prototype.setItem = () => {
      throw new Error("quota");
    };
    try {
      expect(setSkipped("c1", "metrika", true)).toBe(false);
    } finally {
      Storage.prototype.setItem = orig;
    }
  });
});

describe("строка итога «Статьи: …» (Issue #567)", () => {
  it("WordPress: пока ответа о доступе нет, это «нет данных», а не «не выдан»", () => {
    const m = me({ site: site() });
    expect(publishingLine(m, { wordpress: { status: "loading" } }, none)).toBe("Статьи: выходят на ваш сайт WordPress, состояние доступа: нет данных");
    expect(publishingLine(m, {}, none)).toBe("Статьи: выходят на ваш сайт WordPress, состояние доступа: нет данных");
    expect(publishingLine(m, { wordpress: { status: "failed" } }, none)).toMatch(/нет данных/);
    expect(publishingLine(m, { wordpress: wp("not_connected") }, none)).toMatch(/доступ пока не выдан/);
    const blog = { status: "ready", data: { state: "ready", host: "blog.site.example" } } as unknown as Extras["blog"];
    expect(publishingLine(m, { wordpress: wp("not_connected"), blog }, none)).toBe("Статьи: сейчас выходят в блоге blog.site.example, доступ к сайту WordPress пока не выдан");
    expect(publishingLine(m, { wordpress: wp("connected"), blog }, none)).toBe("Статьи: выходят на ваш сайт WordPress, доступ выдан");
    expect(publishingLine(me({ site: site({ blog_place: "path" }) }), { wordpress: wp("not_connected"), blog }, none)).toMatch(/без него статьи на сайт не выйдут/);
  });
  it("блог: нет ответа это «нет данных»", () => {
    const m = me({ site: site({ engine: "bitrix", blog_place: "subdomain" }) });
    expect(publishingLine(m, { blog: { status: "loading" } }, none)).toBe("Статьи: состояние блога: нет данных");
    expect(publishingLine(m, { blog: { status: "failed" } }, none)).toBe("Статьи: состояние блога: нет данных");
  });
});

describe("сводка «Подключений» и «Обзора» (connectionsSummary, Issue #568)", () => {
  it("раздел сайта (настроено, не подключено): не входит в «подключено» и не дает «Все подключено» (решение 804)", () => {
    const m = me({ site: site({ engine: "tilda", blog_place: "path", blog_url: "https://ventprom.example/blog/" }) });
    const views = serviceViews(m, none, { blog: blog("not_configured") });
    expect(views.find((v) => v.id === "blog")!.state).toBe("configured");
    const sum = connectionsSummary(m, views);
    expect(sum.title).toMatch(/настроено: 1/);
    expect(sum.title).not.toMatch(/^Все подключено/);
    expect(sum.connected).toBeLessThan(sum.total);
  });

  const full = me({ connections: [ya()], site: site({ metrika_counter_id: "1", webmaster_host_id: "h" }) });
  it("все подключено, кроме ответа о доступе: «Шаги пройдены, нет данных: 1», а не «Подключено N из M»", () => {
    expect(connectionsSummary(full, serviceViews(full, none, { wordpress: { status: "failed" } })).title).toBe("Шаги пройдены, нет данных: 1");
    expect(connectionsSummary(full, serviceViews(full, none, { wordpress: wp("connected") })).title).toBe("Все подключено");
    expect(connectionsSummary(full, serviceViews(full, none, { wordpress: wp("not_connected") })).title).toBe("Подключено 3 из 4");
  });
  it("Search Console есть, GA4 нет: «Все подключено», GA4 не делает Google частичным (решение 802, случай Лиды 17.12)", () => {
    const g: Connection = { provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: null };
    const sc = me({ google_available: true, connections: [ya(), g], site: site({ metrika_counter_id: "1", webmaster_host_id: "h", gsc_site_url: "sc-domain:a.ru" }) });
    expect(connectionsSummary(sc, serviceViews(sc, none, { wordpress: wp("connected") })).title).toBe("Все подключено");
    expect(connectionsSummary(sc, serviceViews(sc, none, { wordpress: wp("connected") })).partial).toBe(0);
    const both = { ...sc, site: { ...sc.site!, ga4_property_id: "5" } };
    expect(connectionsSummary(both, serviceViews(both, none, { wordpress: wp("connected") })).title).toBe("Все подключено");
    // выбранный ресурс GA4 без права: выбранное не работает, честно «частично»
    const stale = { ...both, connections: [ya(), { ...g, scopes: [GSC_SCOPE] }] };
    expect(connectionsSummary(stale, serviceViews(stale, none, { wordpress: wp("connected") })).title).toBe("Подключено, частично: 1");
  });
  it("Метрика и Вебмастер сломаны из-за Яндекса: одно действие", () => {
    const bad = { ...full, connections: [ya("action_required")] };
    expect(connectionsSummary(bad, serviceViews(bad, none, { wordpress: wp("connected") })).title).toBe("Нужно действие: 1");
  });
});

describe("сайт из репозитория GitHub на «Подключениях» (решение 131)", () => {
  const repoAcc = (status: string) => ({ status: "ready" as const, data: { status, reason: null, repo: "o/r", token_mask: "…abcd", expires_at: null, checked_at: null, format: null, consent_version: "v" } as unknown as import("./api/types").RepoAccess });
  const m = me({ site: site({ engine: "static" }) });
  it("строка доступа про репозиторий, без блога и без пароля WordPress", () => {
    const v = by(m, none, { repo: repoAcc("active") });
    expect(v.access.title).toBe("Подключение блога");
    expect(v.access.state).toBe("connected");
    expect(v.blog).toBeUndefined();
  });
  it("нет ответа: загрузка и «нет данных», не «не выдан»", () => {
    expect(by(m, none, {}).access.state).toBe("loading");
    expect(by(m, none, { repo: { status: "failed" } }).access.state).toBe("no_data");
  });
  it("токен не выдан, ждет формат, перестал работать", () => {
    expect(by(m, none, { repo: repoAcc("none") }).access.state).toBe("not_connected");
    expect(by(m, none, { repo: repoAcc("no_format") }).access.state).toBe("in_progress");
    expect(by(m, none, { repo: repoAcc("needs_action") }).access.state).toBe("action_required");
  });
  it("строка итога «Статьи» говорит про файлы сайта на GitHub, без слов «токен» и «запрос на слияние» и честна при отсутствии данных", () => {
    expect(publishingLine(m, { repo: repoAcc("active") }, none)).toMatch(/файлы вашего сайта на GitHub/);
    expect(publishingLine(m, {}, none)).toMatch(/нет данных/);
    expect(publishingLine(m, { repo: repoAcc("no_format") }, none)).toMatch(/Echo AI/);
    const wait = repoAcc("no_format");
    wait.data.proposal = { needs_article: true } as typeof wait.data.proposal;
    expect(publishingLine(m, { repo: wait }, none)).toMatch(/осталось действие по формату/);
    expect(publishingLine(m, { repo: repoAcc("none") }, new Set<ServiceId>(["access"]))).toMatch(/пропущен/);
  });
});
