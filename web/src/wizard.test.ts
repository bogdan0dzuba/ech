// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { MetrikaCounter, SiteProbe, SourceResult, WebmasterHost } from "./api/types";
import { engineFromProbe, hostOf, metrikaGuide, metrikaVerdict, probeIsFor, webmasterGuide, webmasterVerdict } from "./wizard";

const probe = (over: Partial<SiteProbe> = {}): SiteProbe => ({
  url: "https://company.ru",
  checked_at: "2026-12-09T10:00:00Z",
  status: "ok",
  reason: null,
  engine: "wordpress",
  counters: { status: "found", ids: ["12345678"] },
  ...over,
});
const found = (...ids: string[]): SiteProbe => probe({ counters: { status: "found", ids } });
const account = (...items: Array<[string, string]>): SourceResult<MetrikaCounter> =>
  items.length ? { status: "ok", items: items.map(([id, site]) => ({ id, name: `Счетчик ${id}`, site })) } : { status: "none", items: [] };

describe("мастер: счетчик Метрики (четыре статуса)", () => {
  it("найден на сайте и есть на аккаунте", () => {
    expect(metrikaVerdict(found("12345678"), account(["12345678", "company.ru"]), "company.ru")).toEqual({ kind: "match", counterId: "12345678" });
  });
  it("из нескольких найденных выбирает тот, что есть на аккаунте", () => {
    expect(metrikaVerdict(found("11111111", "12345678"), account(["12345678", "company.ru"]), "company.ru")).toEqual({ kind: "match", counterId: "12345678" });
  });
  it("найден на сайте, но не на аккаунте", () => {
    expect(metrikaVerdict(found("12345678"), account(["99999999", "other.ru"]), "company.ru")).toEqual({ kind: "foreign", counterId: "12345678" });
    expect(metrikaVerdict(found("12345678"), account(), "company.ru")).toEqual({ kind: "foreign", counterId: "12345678" });
  });
  it("найден на сайте, список аккаунта не получен: не говорим ни «есть», ни «нет»", () => {
    const failed: SourceResult<MetrikaCounter> = { status: "error", error: "unavailable", items: [] };
    expect(metrikaVerdict(found("12345678"), failed, "company.ru")).toEqual({ kind: "found_unchecked", counterId: "12345678" });
    expect(metrikaVerdict(found("12345678"), null, "company.ru")).toEqual({ kind: "found_unchecked", counterId: "12345678" });
  });
  it("не найден в коде главной", () => {
    const p = probe({ counters: { status: "not_in_html", ids: [] } });
    expect(metrikaVerdict(p, account(), "company.ru")).toEqual({ kind: "not_found", accountCounterId: null });
  });
  it("не найден на сайте, но на аккаунте есть счетчик под этот сайт: подсказка поставить код", () => {
    const p = probe({ counters: { status: "not_in_html", ids: [] } });
    expect(metrikaVerdict(p, account(["555555", "www.company.ru"], ["666666", "other.ru"]), "company.ru")).toEqual({ kind: "not_found", accountCounterId: "555555" });
  });
  it("не найден на сайте: номер в инструкции тот, что можно выбрать (отчет #1206)", () => {
    const p = probe({ counters: { status: "not_in_html", ids: [] } });
    const c = (id: string, over: Partial<MetrikaCounter> = {}): MetrikaCounter => ({ id, name: id, site: "company.ru", suggested: true, fits: true, ...over });
    const say = (items: MetrikaCounter[], picked: string | null = null) => metrikaVerdict(p, { status: "ok", items }, "company.ru", picked);
    const two = [c("111111"), c("222222")];
    expect(say(two)).toEqual({ kind: "not_found", accountCounterId: null, choose: true });
    expect(metrikaGuide(say(two))).toBeNull();
    for (const items of [two, [...two].reverse()]) for (const id of ["111111", "222222"]) expect(say(items, id)).toEqual({ kind: "not_found", accountCounterId: id });
    const taken = c("111111", { in_other_project: { name: "Лида" } });
    expect(say([taken, c("222222")])).toEqual({ kind: "not_found", accountCounterId: "222222" });
    expect(say([taken], "111111")).toEqual({ kind: "not_found", accountCounterId: null, busy: true });
    expect(metrikaGuide(say([taken]))).toBeNull();
    // сайт указан зеркалом: сервер говорит fits, основной адрес другой
    expect(metrikaGuide(say([c("222222", { site: "old.example", suggested: false })]))).toEqual({ id: "metrika-install-code", counter: "222222" });
    expect(metrikaGuide(say([c("222222", { fits: false })]))).toEqual({ id: "metrika-create-counter", counter: null });
  });
  it("не найден на сайте, а список аккаунта не получен: инструкции «создать счетчик» нет, это нет данных", () => {
    const p = probe({ counters: { status: "not_in_html", ids: [] } });
    const failed: SourceResult<MetrikaCounter> = { status: "error", error: "unavailable", items: [] };
    for (const acc of [failed, null]) {
      const v = metrikaVerdict(p, acc, "company.ru");
      expect(v.kind).toBe("no_data");
      expect(metrikaGuide(v)).toBeNull();
    }
  });
  it("нет данных: сайт не проверен, недоступен, тег-менеджер, нет данных по счетчику", () => {
    const none = account();
    for (const p of [
      null,
      probe({ status: "no_data", reason: "Сайт закрыт проверкой от ботов", engine: null, counters: { status: "no_data", ids: [] } }),
      probe({ counters: { status: "not_determined", ids: [] } }),
      probe({ counters: { status: "no_data", ids: [] } }),
    ]) {
      expect(metrikaVerdict(p, none, "company.ru").kind, JSON.stringify(p)).toBe("no_data");
    }
  });
  it("причина «нет данных» берется из пробы, а не придумывается", () => {
    const p = probe({ status: "no_data", reason: "Главная ответила кодом 503", engine: null, counters: { status: "no_data", ids: [] } });
    expect(metrikaVerdict(p, null, "company.ru")).toEqual({ kind: "no_data", reason: "Главная ответила кодом 503" });
  });
  it("инструкции: чужой аккаунт, создать счетчик, поставить код; в остальных случаях без инструкции", () => {
    expect(metrikaGuide({ kind: "foreign", counterId: "123" })).toEqual({ id: "foreign-account", counter: "123" });
    expect(metrikaGuide({ kind: "not_found", accountCounterId: null })).toEqual({ id: "metrika-create-counter", counter: null });
    expect(metrikaGuide({ kind: "not_found", accountCounterId: "555" })).toEqual({ id: "metrika-install-code", counter: "555" });
    expect(metrikaGuide({ kind: "match", counterId: "1" })).toBeNull();
    expect(metrikaGuide({ kind: "no_data", reason: "x" })).toBeNull();
    expect(metrikaGuide({ kind: "found_unchecked", counterId: "1" })).toBeNull();
  });
});

describe("мастер: Вебмастер", () => {
  const hosts = (...h: Array<[string, boolean]>): SourceResult<WebmasterHost> =>
    h.length ? { status: "ok", items: h.map(([url, verified]) => ({ id: `https:${hostOf(url)}:443`, url, verified })) } : { status: "none", items: [] };
  it("подтвержденный сайт выбирается, неподтвержденный ведет к инструкции", () => {
    expect(webmasterVerdict(hosts(["https://company.ru", true]), "company.ru")).toEqual({ kind: "verified", hostId: "https:company.ru:443" });
    const v = webmasterVerdict(hosts(["https://www.company.ru", false]), "company.ru");
    expect(v.kind).toBe("unverified");
    expect(webmasterGuide(v)).toBe("webmaster-verify");
  });
  it("из двух вариантов адреса предпочитает подтвержденный", () => {
    expect(webmasterVerdict(hosts(["http://company.ru", false], ["https://company.ru", true]), "company.ru").kind).toBe("verified");
  });
  it("сайта нет: absent; ошибка или нет списка: нет данных, инструкция не навязывается", () => {
    expect(webmasterVerdict(hosts(["https://other.ru", true]), "company.ru").kind).toBe("absent");
    expect(webmasterVerdict(hosts(), "company.ru").kind).toBe("absent");
    expect(webmasterVerdict({ status: "error", error: "unavailable", items: [] }, "company.ru").kind).toBe("no_data");
    expect(webmasterVerdict(null, "company.ru").kind).toBe("no_data");
    expect(webmasterGuide({ kind: "no_data" })).toBeNull();
    expect(webmasterGuide({ kind: "verified", hostId: "x" })).toBeNull();
  });
  it("отметка suggested от сервера важнее сравнения адресов", () => {
    const r: SourceResult<WebmasterHost> = { status: "ok", items: [{ id: "h1", url: "https://alias.ru", verified: true, suggested: true }] };
    expect(webmasterVerdict(r, "company.ru")).toEqual({ kind: "verified", hostId: "h1" });
  });
});

describe("мастер: движок и привязка пробы к сайту", () => {
  it("движок берется только из уверенных результатов", () => {
    expect(engineFromProbe(probe({ engine: "tilda" }))).toBe("tilda");
    expect(engineFromProbe(probe({ engine: "unknown" }))).toBeNull();
    expect(engineFromProbe(probe({ engine: null }))).toBeNull();
    expect(engineFromProbe(probe({ status: "no_data", engine: "wordpress" }))).toBeNull();
    expect(engineFromProbe(null)).toBeNull();
  });
  it("кириллический домен из Яндекса и punycode адрес клиента это один сайт", () => {
    expect(hostOf("https://окна.рф")).toBe(hostOf("xn--80atjc.xn--p1ai"));
    const r: SourceResult<WebmasterHost> = { status: "ok", items: [{ id: "h", url: "https://окна.рф", verified: true }] };
    expect(webmasterVerdict(r, hostOf("https://xn--80atjc.xn--p1ai"))).toEqual({ kind: "verified", hostId: "h" });
    expect(hostOf("")).toBe("");
  });
  it("проба другого сайта не используется", () => {
    expect(probeIsFor(probe(), "https://www.company.ru/")).toBe(true);
    expect(probeIsFor(probe(), "https://other.ru")).toBe(false);
    expect(probeIsFor(null, "https://company.ru")).toBe(false);
  });
});

describe("номер в невыполняемом скрипте (отчет #1206)", () => {
  const probe = (inactive: string[]) => ({ status: "ok", counters: { status: "found", ids: ["11111111", "22222222"], inactive } }) as unknown as Parameters<typeof metrikaVerdict>[0];
  it("не называется установленным; из смеси берется действующий", () => {
    expect(metrikaVerdict(probe(["11111111", "22222222"]), null, "shop.example").kind).toBe("no_data");
    const unread = { status: "ok", counters: { status: "not_determined", ids: [], unsure: "number" } } as unknown as Parameters<typeof metrikaVerdict>[0];
    expect(metrikaVerdict(unread, null, "shop.example")).toMatchObject({ kind: "no_data", reason: expect.stringContaining("Второй счетчик не ставьте") });
    expect(metrikaVerdict(probe(["11111111"]), null, "shop.example")).toEqual({ kind: "found_unchecked", counterId: "22222222" });
  });
});
