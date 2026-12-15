import { beforeEach, describe, expect, it } from "vitest";
import type { BlogView, Connection, Me, WordPressAccess } from "./api/types";
import { firstOpenService, parseSkipped, readSkipped, serviceViews, setSkipped, summary, type ServiceId } from "./connections";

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

  it("порядок любой: Вебмастер подключен раньше Метрики и не зависит от нее", () => {
    const v = by(me({ connections: [ya()], site: site({ webmaster_host_id: "h1" }) }));
    expect(v.webmaster.state).toBe("connected");
    expect(v.webmaster.canDisconnect).toBe(true);
    expect(v.metrika.state).toBe("in_progress");
    expect(v.metrika.canDisconnect).toBe(false);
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
    expect(by(m, none, { wordpress: wp("action_required") }).access.state).toBe("action_required");
    expect(by(m, none, { wordpress: wp("not_connected") }).access.state).toBe("not_connected");
    expect(by(m, none, { wordpress: wp("revoked") }).access.state).toBe("not_connected");
  });

  it("доступ на другом движке: кабинет не видит, «нет данных», не «не подключено»; пропустить можно", () => {
    const m = me({ site: site({ engine: "tilda" }) });
    expect(by(m).access.state).toBe("no_data");
    expect(by(m, new Set<ServiceId>(["access"])).access.state).toBe("skipped");
  });

  it("блог: только для сайтов не на WordPress; состояния по ответу сервера", () => {
    expect(by(me({ site: site() })).blog).toBeUndefined();
    const m = me({ site: site({ engine: "tilda" }) });
    expect(by(m).blog.state).toBe("loading");
    expect(by(m, none, { blog: { status: "failed" } }).blog.state).toBe("no_data");
    expect(by(m, none, { blog: blog("not_configured") }).blog.state).toBe("not_connected");
    expect(by(m, none, { blog: blog("disabled") }).blog.state).toBe("not_connected");
    expect(by(m, none, { blog: blog("unverified") }).blog.state).toBe("in_progress");
    expect(by(m, none, { blog: blog("blocked") }).blog.state).toBe("error");
    const ready = by(m, none, { blog: blog("ready", "blog.ventprom.example") }).blog;
    expect(ready.state).toBe("connected");
    expect(ready.note).toMatch(/blog\.ventprom\.example/);
  });

  it("Google в этой модели нет: ни карточки, ни «скоро»", () => {
    expect(serviceViews(me({ site: site() }), none).map((v) => v.id)).not.toContain("google");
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
    expect([...parseSkipped('["metrika","site","google",5]')]).toEqual(["metrika"]);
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
