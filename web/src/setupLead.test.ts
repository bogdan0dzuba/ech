// Строки Метрики и Вебмастера, пока их ведет «Настройка сайта» (Issue #1206, замечание 15).
import { describe, expect, it } from "vitest";
import type { Connection, Me, Site, SiteSetup, SiteSetupNeed } from "./api/types";
import { firstOpenService, serviceViews } from "./connections";
import { needFromYou } from "./overview";
import { computeSteps } from "./setup";
import { metrikaLead, setupLeads, setupMatters, webmasterLead } from "./setupLead";

const WRITE = ["metrika:read", "metrika:write", "webmaster:verify"];
const ya = (over: Partial<Connection> = {}): Connection => ({ provider: "yandex", status: "connected", scopes: WRITE, updated_at: null, delegated: true, ...over });
const site = (over: Partial<Site> = {}): Site => ({ url: "https://kuhni.example", engine: "tilda", metrika_counter_id: null, webmaster_host_id: null, ...over });
const me = (over: Partial<Me> = {}): Me => ({
  user: { id: "u", display_name: "Дарина", yandex_login: null, email: "d@example.com", yandex_linked: false },
  client: { id: "c", name: "Кухни", slug: "k" },
  platform_role: "admin", membership_role: "owner", admin_sections: [],
  connections: [ya()], site: site(), ...over,
});
const need = (code: string, over: Partial<SiteSetupNeed> = {}): SiteSetupNeed => ({ code, reason: null, counters: [], url: null, connected: false, link: true, ...over });
const setup = (needs: SiteSetupNeed[] = [], over: Partial<SiteSetup> = {}): SiteSetup => ({
  site: "https://kuhni.example", host: "kuhni.example", status: "active", busy: false, held: false, yandex: true, channel: "tilda",
  consent: { at: null, version: "1", actions: ["counter_create", "webmaster_add"], source: "owner" }, offer: { version: "1", actions: [] },
  steps: { counter: false, webmaster: false, code: false, data: false }, needs,
  values: { counter_id: null, counter_code: null, verification_code: null, verification_tag: null, google_tag: null },
  checked_at: null, next_at: null, deadline_at: null, journal: [], ...over,
});
const added = (over: Partial<Site> = {}) => me({ site: site({ webmaster_host_id: "https:kuhni.example:443", webmaster_rights: "needs_confirm", ...over }) });

describe("счетчик ведет настройка", () => {
  it("подтвердите аккаунт или откройте сайт: говорим, что счетчик создадим сами, и ведем в карточку настройки", () => {
    expect(metrikaLead(me(), setup([need("check_account")]))).toEqual({ note: "Счетчик найдем или создадим сами. Подтвердите, что доступ дал клиент", ask: "Подтвердите, что доступ дал клиент", to: "/connect#site-setup", label: "Что сделать", self: false, manual: false });
    expect(metrikaLead(me(), setup([need("site_closed")]))).toMatchObject({ note: "Счетчик найдем или создадим сами. Сайт не открылся для проверки", self: false, manual: true });
    expect(metrikaLead(me(), setup([need("site_no_https")]))).toMatchObject({ note: "Счетчик найдем или создадим сами. На сайте не работает защищенное соединение (https)", self: false, manual: true });
  });

  it("ничего не нужно: человека не зовем", () => {
    expect(metrikaLead(me(), setup())).toMatchObject({ note: "Счетчик найдем или создадим сами", self: true });
    expect(metrikaLead(me(), setup([need("connect_yandex"), need("blog_old_counter")]))?.self).toBe(true);
    expect(metrikaLead(me(), setup([need("webmaster_limit"), need("install_code")]))?.self).toBe(true); // это про Вебмастер
    expect(metrikaLead(me(), setup([need("counter_unknown")]))).toMatchObject({ note: "Проверяем, создался ли счетчик", self: true });
  });

  it("«создадим сами» только при согласии и праве на запись", () => {
    const text = (m: Me, s: SiteSetup) => metrikaLead(m, s)?.note;
    const search = "Ищем счетчик в аккаунте Яндекса";
    expect(text(me({ connections: [ya({ scopes: ["metrika:read"] })] }), setup())).toBe(search);
    expect(text(me(), setup([], { consent: { at: null, version: "1", actions: ["webmaster_add"], source: "owner" } }))).toBe(search);
    expect(text(me({ connections: [ya({ delegated: false })] }), setup([], { consent: { at: null, version: "1", actions: ["counter_create"], source: "link" } }))).toBe(search);
    expect(text(me({ connections: [ya({ delegated: false })] }), setup())).toBe("Счетчик найдем или создадим сами");
  });

  it("нужно разрешение или на сайте чужой счетчик: создать не обещаем", () => {
    expect(metrikaLead(me(), setup([need("write_consent")]))?.note).toBe("Нужно разрешение клиента добавить счетчик и сайт");
    expect(metrikaLead(me(), setup([need("foreign_counter")]))?.note).toBe("На сайте стоит чужой счетчик Метрики");
    expect(metrikaLead(me(), setup([need("reconnect_yandex")]))?.note).toBe("Доступ к Яндексу перестал работать");
    expect(metrikaLead(me(), setup([need("что-то новое")]))).toMatchObject({ note: "Настройка сайта ждет вас", self: false });
  });

  it("выбирает или создает человек: прежние слова и шаг", () => {
    for (const n of [need("choose_counter"), need("counter_in_other_project"), need("create_counter", { reason: "list_full" }), need("create_counter", { reason: "manual", link: false })])
      expect(metrikaLead(me(), setup([n]))).toBeNull();
    expect(metrikaLead(me(), setup([need("create_counter", { reason: "manual" })]))?.note).toBe("Счетчика Метрики нет, его нужно создать"); // просим клиента
    expect(metrikaLead(me(), setup([need("create_counter", { reason: "consent", link: false })]))).not.toBeNull();
  });

  it("остановилась по сроку: зовем продолжить", () => {
    expect(metrikaLead(me(), setup([], { status: "expired" }))).toMatchObject({ note: "Настройка остановилась, нажмите «Продолжить»", self: false, manual: true });
  });

  it("настройка не идет, обслуживание остановлено, ответ про другой сайт или без Яндекса, счетчик уже выбран: прежние слова", () => {
    for (const over of [{ status: "off" }, { status: "done" }, { held: true }, { site: "https://old.example" }, { yandex: false }] as Partial<SiteSetup>[]) {
      expect(metrikaLead(me(), setup([], over))).toBeNull();
      expect(webmasterLead(me(), setup([], over))).toBeNull();
    }
    expect(metrikaLead(me({ connections: [ya({ status: "action_required" })] }), setup())).toBeNull();
    expect(metrikaLead(me({ site: site({ metrika_counter_id: "1" }) }), setup())).toBeNull();
    expect(metrikaLead(me(), null)).toBeNull();
  });
});

describe("Вебмастер ведет настройка", () => {
  it("сайта еще нет: добавим сами; уже добавлен: осталось подтвердить", () => {
    expect(webmasterLead(me(), setup([need("check_account")]))?.note).toBe("Сайт добавим в Вебмастер сами. Подтвердите, что доступ дал клиент");
    expect(webmasterLead(me({ connections: [ya({ scopes: ["metrika:read"] })] }), setup())?.note).toBe("Ищем сайт в Вебмастере");
    expect(webmasterLead(added(), setup([need("site_closed")]))).toMatchObject({ note: "Сайт есть в Вебмастере, осталось подтвердить. Сайт не открылся для проверки", manual: true });
    expect(webmasterLead(added(), setup([need("install_code")]))?.note).toBe("Сайт есть в Вебмастере, осталось подтвердить. Ждем код на сайте");
    expect(webmasterLead(added(), setup())).toMatchObject({ note: "Сайт есть в Вебмастере, осталось подтвердить", self: true });
  });

  it("причина про счетчик строку Вебмастера не держит, своя держит", () => {
    expect(webmasterLead(me(), setup([need("foreign_counter")]))?.self).toBe(true);
    expect(webmasterLead(me(), setup([need("webmaster_limit")]))?.note).toBe("В Вебмастере достигнут предел числа сайтов");
    expect(webmasterLead(me(), setup([need("add_webmaster")]))).toBeNull(); // без согласия сайт добавляет человек
  });

  it("права были и потеряны, сайта нет, Яндекс проверяет или молчит: эти состояния важнее", () => {
    const steps = { counter: true, webmaster: true, code: false, data: false };
    expect(webmasterLead(added(), setup([need("site_closed")], { steps }))).toBeNull();
    for (const webmaster_rights of ["host_missing", "unavailable", "ok", null] as const) expect(webmasterLead(added({ webmaster_rights }), setup())).toBeNull();
  });

  it("Яндекс проверяет код: пока настройка идет, шага от человека не просим (замечание 56)", () => {
    const m = added({ webmaster_rights: "checking" });
    expect(webmasterLead(m, setup())).toMatchObject({ self: true, note: expect.stringContaining("Итог узнаем сами") });
    expect(webmasterLead(m, setup([], { status: "expired" }))).toBeNull();
    expect(webmasterLead(m, setup([need("choose_counter")]))).toMatchObject({ self: true });
    // настройка остановилась на человеке: «от вас ничего не нужно» было бы неправдой
    for (const code of ["check_account", "site_closed", "install_code"]) expect(webmasterLead(m, setup([need(code)])), code).toMatchObject({ self: false, label: "Что сделать" });
    const load = { status: "ready" as const, data: setup() };
    const steps = (on: boolean) => computeSteps(m, { briefFilled: true, ...(on ? { leads: setupLeads(m, load) } : {}) });
    const wm = (on: boolean) => steps(on).filter((s) => s.id === "webmaster");
    expect(needFromYou(wm(true), { status: "ready", data: [] }, false)).toBeNull();
    expect(needFromYou(wm(false), { status: "ready", data: [] }, false)).toMatchObject({ stepId: "webmaster" });
  });
});

describe("одни слова на всех экранах", () => {
  const none = new Set<never>();
  const ready = (s: SiteSetup) => ({ setup: { status: "ready" as const, data: s } });
  const row = (id: string, m: Me, extras: object, skipped: ReadonlySet<never> = none) => serviceViews(m, skipped, extras).find((v) => v.id === id)!;
  const need1 = (m: Me, load: Parameters<typeof setupLeads>[1]) => needFromYou(computeSteps(m, { briefFilled: true, leads: setupLeads(m, load) }), { status: "ready", data: [] }, false);

  it("«Подключения»: вместо «Осталось выбрать счетчик» шаг настройки; не подтвержденный нами сайт не «нужно действие»", () => {
    expect(row("metrika", me(), ready(setup([need("check_account")])))).toMatchObject({ state: "in_progress", note: expect.stringContaining("создадим сами"), lead: { label: "Что сделать" } });
    expect(row("webmaster", added(), ready(setup([need("site_closed")])))).toMatchObject({ state: "in_progress", note: expect.stringContaining("осталось подтвердить") });
  });

  it("ответа нет: пока идет, «загружаем», после сбоя прежние слова; пропущенное остается пропущенным", () => {
    expect(row("metrika", me(), { setup: { status: "loading" } }).state).toBe("loading");
    expect(row("metrika", me(), { setup: { status: "failed" } }).note).toBe("Осталось выбрать счетчик Метрики");
    expect(row("webmaster", added(), { setup: { status: "failed" } }).state).toBe("action_required");
    expect(row("metrika", me({ site: site({ metrika_counter_id: "7" }) }), { setup: { status: "loading" } }).state).toBe("connected");
    expect(row("metrika", me(), ready(setup()), new Set(["metrika"]) as unknown as ReadonlySet<never>).state).toBe("skipped");
  });

  it("«Обзор»: просит шаг настройки, а то, что делаем сами, не просит", () => {
    expect(need1(me(), { status: "ready", data: setup([need("check_account")]) })).toMatchObject({ stepId: "metrika", note: expect.stringContaining("Подтвердите, что доступ дал клиент"), link: "/connect#site-setup", linkText: "Что сделать" });
    const self = need1(me(), { status: "ready", data: setup() });
    expect(self && self !== "loading" ? self.stepId : null).not.toMatch(/metrika|webmaster/);
    expect(need1(me(), { status: "failed" })).toMatchObject({ stepId: "metrika", note: "Не выбрано", link: "/connect?step=metrika" });
  });

  it("пропуск действует на «Обзоре» и там, где шаг ведет настройка: и у счетчика, и у сайта, который мы добавили", () => {
    const steps = (m: Me, id: string) => computeSteps(m, { briefFilled: true, skipped: new Set(["metrika", "webmaster"]), leads: setupLeads(m, { status: "ready", data: setup([need("site_closed")]) }) }).find((s) => s.id === id);
    expect(steps(me(), "metrika")).toMatchObject({ state: "skipped" });
    expect(steps(added(), "webmaster")).toMatchObject({ state: "skipped" });
    expect(steps(added(), "webmaster")?.lead).toBeUndefined();
  });

  it("«Пройти дальше» в помощи не зовет к тому, что делаем сами", () => {
    expect(firstOpenService(serviceViews(me(), none, ready(setup())))).toBeNull();
    expect(firstOpenService(serviceViews(me(), none, ready(setup([need("check_account")]))))).toBe("metrika");
  });

  it("настройку спрашиваем, только если она может что-то изменить", () => {
    expect(setupMatters(me())).toBe(true);
    expect(setupMatters(added({ metrika_counter_id: "7" }))).toBe(true);
    expect(setupMatters(added({ metrika_counter_id: "7", webmaster_rights: "ok" }))).toBe(false);
    expect(setupMatters(me({ connections: [] }))).toBe(false);
    expect(setupMatters(me({ site: null }))).toBe(false);
  });
});
