import { describe, expect, it } from "vitest";
import type { PublishConnection, PublishConnectionCheck, Site, SiteProbe } from "./api/types";
import { autoAvailable, bestMethod, blogAddress, checkNote, connectContext, effectiveEngine, engineSource, hasAutoConnect, leadText, primaryAction, statusView } from "./blogConnect";

const site = (over: Partial<Site> = {}): Site => ({ url: "https://lida.example", engine: "unknown", metrika_counter_id: null, webmaster_host_id: null, blog_place: null, blog_url: null, ...over });
const probe = (over: Partial<SiteProbe> = {}): SiteProbe => ({
  url: "https://lida.example",
  checked_at: null,
  status: "ok",
  reason: null,
  engine: "static",
  generator: "astro",
  counters: { status: "no_data", ids: [] },
  blog: { status: "found", url: "https://lida.example/blog/", via: "link" },
  ...over,
});
const pc = (over: Partial<PublishConnection> = {}): PublishConnection => ({ state: "action_required", kind: "blog", reason: "no_access", fix: "no_access", handoff: null, handoff_at: null, blog_place: null, blog_url: null, ...over });

describe("способ и адрес блога", () => {
  it("сайт как у Лиды: движок не указан, проба узнала Astro и раздел /blog/ = приложение GitHub, адрес найден пробой", () => {
    expect(effectiveEngine(site(), probe())).toBe("static");
    expect(bestMethod(site(), probe())).toBe("github_app");
    expect(blogAddress(site(), probe())).toEqual({ url: "https://lida.example/blog/", found: true });
  });

  it("выбор клиента важнее пробы, даже «другое»; уступает пробе только «не знаю» (поручение владельца 18.12, пункт 1)", () => {
    expect(effectiveEngine(site({ engine: "wordpress" }), probe())).toBe("wordpress");
    expect(effectiveEngine(site({ engine: "other" }), probe())).toBe("other");
    expect(effectiveEngine(site({ engine: "static" }), probe({ engine: "wordpress" }))).toBe("static");
    expect(engineSource(site({ engine: "static" }), probe({ engine: "wordpress" }))).toBe("client");
    expect(engineSource(site(), probe())).toBe("probe");
    expect(engineSource(site(), probe({ engine: "unknown" }))).toBeNull();
    // проба другого сайта не в счет
    expect(effectiveEngine(site(), probe({ url: "https://other.example" }))).toBe("unknown");
  });

  it("ответ «на поддомене» или «блога нет» ведет к блогу на поддомене при любом движке", () => {
    expect(bestMethod(site({ engine: "static", blog_place: "subdomain" }), null)).toBe("subdomain");
    expect(bestMethod(site({ engine: "wordpress", blog_place: "none" }), null)).toBe("subdomain");
  });

  it("адрес платформы: поддомен не предлагаем ни при каком ответе; Тильда со своим доменом, как раньше (№1206)", () => {
    const tilda = (url: string, blog_place: Site["blog_place"] = null) => site({ url, engine: "tilda", blog_place });
    for (const place of [null, "none", "subdomain"] as const) {
      const s = tilda("https://client.tilda.ws", place);
      expect(bestMethod(s, null)).toBeNull();
      expect(bestMethod(s, null, true)).toBe("tilda");
      expect(bestMethod(site({ url: "https://client.github.io", engine: "static", blog_place: place }), null)).toBe("github_app");
      expect(bestMethod(tilda("https://client.example", place), null)).toBe("subdomain");
    }
    expect(primaryAction(null, "tilda", "tilda.ws")).toBe("later");
    expect(primaryAction(null, "unknown", "tilda.ws")).toBe("engine");
    expect(leadText(null, false, "tilda", "tilda.ws")).toMatch(/адресе tilda\.ws.*Отложите подключение/);
    const st = statusView(pc({ fix: "dns_pending" }), 0, "tilda", "tilda.ws");
    expect(st).toMatchObject({ title: "Автопубликация не подключена", text: "" });
    expect(statusView(pc({ state: "manual", fix: null }), 0, "tilda", "tilda.ws").text).toBe("");
    // подключенное не прячем
    expect(statusView(pc({ state: "connected", kind: "tilda", fix: null }), 0, "tilda", "tilda.ws").tone).toBe("ok");
  });

  it("одно главное действие по движку (пункт 3): GitHub, WordPress, Тильда, поддомен; неизвестный = выбрать движок", () => {
    expect(primaryAction(bestMethod(site({ engine: "static" }), null), "static")).toBe("auto");
    expect(primaryAction(bestMethod(site({ engine: "tilda", blog_place: "path", blog_url: "https://lida.example/blog/" }), null), "tilda")).toBe("auto");
    // Тильда: своя кнопка только при включенной у нас учетной записи, без нее главный способ блог на поддомене (не тупик)
    expect(bestMethod(site({ engine: "tilda", blog_place: "path", blog_url: "https://lida.example/blog/" }), null)).toBe("subdomain");
    expect(bestMethod(site({ engine: "tilda", blog_place: "path", blog_url: "https://lida.example/blog/" }), null, true)).toBe("tilda");
    // как echo-ai.tech 18.12: движок «не знаю», проба движок не узнала, а раздел блога нашла
    const echo = site({ url: "https://echo.example", engine: "unknown" });
    const p = probe({ url: "https://echo.example", engine: "unknown", generator: undefined, blog: { status: "found", url: "https://echo.example/blog/", via: "link" } });
    const m = bestMethod(echo, p);
    expect(m).toBe("section");
    expect(primaryAction(m, effectiveEngine(echo, p))).toBe("engine");
    expect(leadText(m, true, effectiveEngine(echo, p))).toMatch(/на чем сделан сайт/);
    // клиент выбрал GitHub: дальше способ приложения, проба не перекрывает
    expect(bestMethod({ ...echo, engine: "static" }, p)).toBe("github_app");
    expect(connectContext({ ...echo, engine: "static" }, p, "https://app.echo-ai.tech")).toMatchObject({ engine: "static", engineBy: "client", method: "github_app" });
    expect(primaryAction(bestMethod(site({ engine: "bitrix", blog_place: "path", blog_url: "https://lida.example/blog/" }), null), "bitrix")).toBe("agent");
  });

  it("раздел сайта на Битриксе: способа автоматически нет, подключает помощник", () => {
    const m = bestMethod(site({ engine: "bitrix", blog_place: "path", blog_url: "https://lida.example/blog/" }), null);
    expect(m).toBe("section");
    expect(hasAutoConnect(m)).toBe(false);
  });

  it("Битрикс и самописный без раздела статей: первым блог на поддомене, помощнику способ не навязан (№1206)", () => {
    for (const engine of ["bitrix", "other"] as const) {
      const s = site({ engine });
      expect(bestMethod(s, null)).toBe("subdomain");
      expect(primaryAction("subdomain", engine)).toBe("auto");
      expect(connectContext(s, null, "https://app.echo-ai.tech").method).toBeNull();
      expect(bestMethod({ ...s, url: "https://client.github.io" }, null)).toBeNull(); // своего домена нет
      expect(bestMethod(s, probe({ engine: "unknown", generator: undefined, blog: { status: "found", url: "https://lida.example/blog/", via: "link" } }))).toBe("section");
    }
    expect(bestMethod(site({ engine: "unknown" }), null)).toBeNull(); // сначала спросим движок
  });

  it("сохраненный ответ важнее найденного пробой адреса", () => {
    expect(blogAddress(site({ blog_place: "path", blog_url: "https://lida.example/news/" }), probe())).toEqual({ url: "https://lida.example/news/", found: false });
    expect(blogAddress(site({ blog_place: "subdomain" }), probe())).toBeNull();
  });

  it("контекст задания: только несекретные значения и адрес экрана подключения", () => {
    const ctx = connectContext(site(), probe(), "https://app.echo-ai.tech");
    expect(ctx).toEqual({ siteUrl: "https://lida.example", blogUrl: "https://lida.example/blog/", engine: "static", engineBy: "probe", generator: "astro", method: "github_app", cabinetUrl: "https://app.echo-ai.tech/connect?step=access" });
  });
});

describe("статус", () => {
  it("«Автопубликация доступна» только при connected без помех; ручной раздел и сохраненный адрес не успех", () => {
    expect(statusView(pc({ state: "connected", publisher: "on" })).title).toBe("Автопубликация доступна");
    for (const state of ["action_required", "developer_pending", "team_pending", "manual", "error"] as const)
      expect(statusView(pc({ state, publisher: "on", blog_place: "path", blog_url: "https://lida.example/blog/" })).title).not.toBe("Автопубликация доступна");
  });

  it("не обещаем выход статей при ручном слиянии и при выключенном публикаторе (пункт 8)", () => {
    const merge = pc({ state: "connected", kind: "repo", publisher: "on", merge: "manual" });
    expect(statusView(merge).title).toBe("Подключено");
    expect(statusView(merge).tone).toBe("ok");
    expect(statusView(pc({ state: "error" })).tone).toBe("crit");
    expect(statusView(pc({ state: "manual" })).tone).toBe("warn");
    expect(statusView(merge).text).toMatch(/когда вы его сливаете/);
    expect(autoAvailable(merge)).toBe(false);
    expect(autoAvailable(pc({ state: "connected", kind: "repo", publisher: "on", merge: "auto" }))).toBe(true);
    for (const publisher of ["off", "hold"] as const) {
      const v = statusView(pc({ state: "connected", kind: "wordpress", publisher }));
      expect(v.title).toBe("Подключено");
      expect(v.text).toMatch(/От вас ничего не нужно/);
    }
    // формат не настроен: доступ есть, сами статьи не выйдут
    const fmt = statusView(pc({ state: "team_pending", reason: "format_pending" }));
    expect(fmt.title).toBe("Доступ предоставлен");
    expect(fmt.text).toMatch(/сами пока не выйдут/);
  });

  it("формат ждет статью или подтверждение: говорим это первым, без «ничего не нужно» (№1206, замечание 48)", () => {
    for (const [format_wait, want] of [["article", /в репозитории сайта нет ни одной статьи/], ["confirm", /подтвердит их формат/]] as const) {
      const p = pc({ state: "team_pending", kind: "repo", reason: "format_pending", format_wait });
      expect(statusView(p)).toMatchObject({ tone: "warn", title: "Требуется ваше действие", text: expect.stringMatching(want) });
      expect(statusView(p).text).not.toMatch(/ничего не нужно/);
      expect(checkNote({ ...p, check: { ran: true, kind: "repo", error: null, problem: null } })).toMatch(format_wait === "article" ? /не хватает одной статьи/ : /осталось подтвердить/);
    }
    for (const format_wait of ["study", "team", null] as const)
      expect(statusView(pc({ state: "team_pending", kind: "repo", reason: "format_pending", format_wait })).title).toBe("Доступ предоставлен");
    expect(statusView(pc({ state: "team_pending", kind: "repo", reason: "format_pending", format_wait: "study" })).text).toMatch(/открывает владелец кабинета/);
  });

  it("раздельные статусы и причина вместо «ручной публикации» (пункты 4 и 7)", () => {
    expect(statusView(pc()).title).toBe("Требуется ваше действие");
    expect(statusView(pc({ state: "developer_pending", handoff: "developer" })).title).toBe("Ожидается настройка");
    expect(statusView(pc({ state: "developer_pending", handoff: "agent" })).text).toMatch(/ИИ-агенту/);
    expect(statusView(pc({ state: "developer_pending", handoff: "agent" })).text).not.toMatch(/Проверить подключение/);
    expect(statusView(pc({ state: "developer_pending", handoff: "agent", checkable: true })).text).toMatch(/Проверить подключение/);
    const manual = statusView(pc({ state: "manual" }), Date.now(), "unknown");
    expect(manual.title).toBe("Автопубликация не подключена");
    expect(manual.text).toMatch(/не знаем, на чем сделан сайт/);
    expect(manual.text).not.toMatch(/ставите вы/);
    expect(statusView(pc({ state: "manual" }), Date.now(), "bitrix").text).toMatch(/1С-Битрикс/);
    expect(statusView(pc({ state: "manual", tilda_ready: false }), Date.now(), "tilda").text).toMatch(/еще не включена/);
    expect(statusView(pc({ state: "manual", tilda_ready: true }), Date.now(), "tilda").text).toMatch(/Подключить блог Тильды/);
    expect(statusView(pc({ state: "error", kind: "repo", fix: "token_invalid" })).title).toBe("Ошибка подключения");
    expect(statusView(pc({ state: "team_pending", reason: "format_pending" })).text).toMatch(/От вас ничего не нужно/);
  });

  it("ошибка называет способ исправить", () => {
    expect(statusView(pc({ state: "error", fix: "place_conflict" })).text).toMatch(/Поменяйте ответ или отключите лишний способ/);
    expect(statusView(pc({ state: "error", fix: "engine_changed" })).text).toMatch(/сайт указан не на WordPress/);
    expect(statusView(pc({ state: "error", fix: "engine_unknown" })).text).toMatch(/Не знаем, на чем сделан сайт/);
    expect(statusView(pc({ state: "error", kind: "repo", fix: "repo_needs_action" })).text).toMatch(/подключите его заново/);
    expect(statusView(pc({ state: "action_required", fix: "dns_pending" })).text).toMatch(/Добавьте запись домена/);
  });

  it("итог проверки: частота, временный сбой, нечего проверять", () => {
    const r = (check: PublishConnectionCheck["check"], over: Partial<PublishConnection> = {}): PublishConnectionCheck => ({ ...pc(over), check });
    expect(checkNote(r({ ran: false, kind: "repo", error: "rate_limited", problem: null }))).toMatch(/раза в 10 секунд/);
    expect(checkNote(r({ ran: true, kind: "repo", error: null, problem: "network" }))).toMatch(/временной ошибки/);
    expect(checkNote(r({ ran: true, kind: "wordpress", error: null, problem: "network" }))).toMatch(/сайт не ответил/); // молчит сайт, а не сервис (№1206, замечание 52)
    expect(checkNote(r({ ran: true, kind: "wordpress", error: null, problem: null }, { state: "connected", kind: "wordpress" }))).toBe("Проверили только что: доступ работает.");
    // «проверять нечего» больше не говорим: кнопки без сохраненного доступа нет (пункт 5)
    expect(checkNote(r({ ran: false, kind: null, error: null, problem: null }))).toBeNull();
    expect(checkNote(r({ ran: false, kind: null, error: null, problem: null }, { state: "manual" }))).toBeNull();
    expect(checkNote(r({ ran: true, kind: "repo", error: null, problem: null }, { state: "connected" }))).toMatch(/доступ работает/);
    // проверка прошла, а статьи еще не выходят: молчать нельзя (№1206, замечание 47)
    const ran = { ran: true, kind: "repo", error: null, problem: null } as const;
    expect(checkNote(r(ran, { state: "team_pending", kind: "repo", reason: "format_pending" }))).toBe("Проверили только что: доступ к репозиторию есть, ждем настройку формата статей.");
    for (const state of ["error", "action_required", "developer_pending", "manual"] as const) expect(checkNote(r(ran, { state, reason: "needs_attention" }))).toMatch(/статьи пока не выходят, подробности выше/);
  });
});
