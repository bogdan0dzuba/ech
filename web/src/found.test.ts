// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { ProbeBlog, ProbeCounters, ProbeDomain, SiteProbe } from "./api/types";
import { foundRows, hostInZone, LABEL, platformOf, providerAccess, type FoundRow } from "./found";
import { PROVIDER_IDS } from "./providers";

const domain = (provider: ProbeDomain["provider"], zone: string | null = "example.ru", extra: Partial<ProbeDomain> = {}): ProbeDomain => ({
  provider, ns: [], zone, legacy: false, reason: null, domain_connect: { status: "not_found", value: null }, ...extra,
});
const probe = (over: Partial<SiteProbe> = {}): SiteProbe => ({
  url: "https://example.ru", checked_at: "2026-12-15T10:00:00Z", status: "ok", reason: null, engine: "tilda",
  counters: { status: "found", ids: ["12345678"] }, ga4: { status: "not_in_html", ids: [] }, verification: { google: true, yandex: false },
  domain: domain("beget"), blog: { status: "none", url: null, via: null }, ...over,
});
const row = (p: SiteProbe, id: FoundRow["id"]) => foundRows(p).find((r) => r.id === id)!;

describe("Зона и хост сайта", () => {
  it("хост равен зоне, www.зона, поддомен зоны", () => {
    expect(hostInZone("example.ru", "example.ru")).toBe(true);
    expect(hostInZone("www.example.ru", "example.ru")).toBe(true);
    expect(hostInZone("shop.example.ru", "example.ru")).toBe(true);
    expect(hostInZone("EXAMPLE.RU", "example.ru")).toBe(true);
  });
  it("чужая зона и совпадение без границы точки не подходят", () => {
    expect(hostInZone("notexample.ru", "example.ru")).toBe(false);
    expect(hostInZone("example.ru", "shop.example.ru")).toBe(false);
    expect(hostInZone("example.ru", null)).toBe(false);
    expect(hostInZone("example.ru", "")).toBe(false);
  });
  it("кириллический домен сравнивается как punycode", () => {
    expect(hostInZone("окна.рф", "xn--80atjc.xn--p1ai")).toBe(true);
  });
});

describe("Платформы", () => {
  it.each(["a.myinsales.ru", "shop.nethouse.ru"])("%s: российский конструктор", (h) => {
    expect(platformOf(h)).not.toBeNull();
  });
  it.each(["client.tilda.ws", "a.wixsite.com", "me.github.io", "x.pages.dev", "x.vercel.app", "x.netlify.app", "x.webflow.io", "www.client.tilda.ws"])("%s: адрес платформы", (h) => {
    expect(platformOf(h)).not.toBeNull();
  });
  it("evilgithub.io и свой домен не платформа", () => {
    expect(platformOf("evilgithub.io")).toBeNull();
    expect(platformOf("example.ru")).toBeNull();
    expect(platformOf("github.io.example.ru")).toBeNull();
  });
});

describe("Инструкция провайдера: когда показывать", () => {
  it.each(PROVIDER_IDS)("%s: хост равен зоне", (id) => {
    expect(providerAccess(probe({ domain: domain(id) }))).toMatchObject({ kind: "provider", provider: id, legacy: false, zone: "example.ru" });
  });
  it("www и поддомен зоны клиента", () => {
    expect(providerAccess(probe({ url: "https://www.example.ru/", domain: domain("beget") })).kind).toBe("provider");
    expect(providerAccess(probe({ url: "https://shop.example.ru", domain: domain("cloudflare") })).kind).toBe("provider");
  });
  it("зона не относится к сайту: инструкцию не показываем", () => {
    expect(providerAccess(probe({ url: "https://other.ru", domain: domain("beget") })).kind).toBe("mismatch");
    expect(providerAccess(probe({ domain: domain("beget", null) })).kind).toBe("mismatch");
  });
  it("сайт на адресе платформы: зона описывает платформу, инструкции нет", () => {
    const p = probe({ url: "https://client.tilda.ws", domain: domain("cloudflare", "tilda.ws") });
    expect(providerAccess(p)).toEqual({ kind: "platform", platform: "tilda.ws" });
    const r = row(p, "domain");
    expect(r.status).toBe("not_found");
    expect(r.text).toContain("Сайт открывается на адресе платформы");
    expect(r.text).toContain("своего домена нет");
    expect(r.text).not.toContain("Cloudflare");
  });
  it("legacy только у Selectel", () => {
    expect(providerAccess(probe({ domain: domain("selectel", "example.ru", { legacy: true }) }))).toMatchObject({ kind: "provider", legacy: true });
    expect(providerAccess(probe({ domain: domain("beget", "example.ru", { legacy: true }) }))).toMatchObject({ kind: "provider", legacy: false });
  });
  it("unknown: не отправляем к месту покупки домена, спрашиваем, кто управляет настройками", () => {
    const r = row(probe({ domain: domain("unknown") }), "domain");
    expect(r.text).not.toMatch(/покупал|купил.*там|там, где вы/);
    expect(r.text).toContain("не тот, у кого домен куплен");
  });
  it("неизвестная причина no_data домена: без «undefined»", () => {
    const r = row(probe({ domain: domain("no_data", null, { reason: "weird" as ProbeDomain["reason"] }) }), "domain");
    expect(r.status).toBe("unknown");
    expect(r.text).not.toMatch(/undefined|null/);
    expect(r.text).toContain("Не удалось проверить");
  });
  it("unknown, no_data, нет поля", () => {
    expect(providerAccess(probe({ domain: domain("unknown", "example.ru") })).kind).toBe("unknown");
    expect(providerAccess(probe({ domain: domain("no_data", null, { reason: "dns_unavailable" }) }))).toEqual({ kind: "no_data", reason: "dns_unavailable" });
    expect(providerAccess(probe({ domain: undefined })).kind).toBe("not_checked");
    expect(providerAccess(null).kind).toBe("not_checked");
  });
});

describe("Строка «Домен»", () => {
  it("найден: провайдер и зона", () => {
    const r = row(probe({ domain: domain("beget") }), "domain");
    expect(r).toMatchObject({ status: "found", label: LABEL.found });
    expect(r.text).toContain("example.ru");
    expect(r.text).toContain("Beget");
    expect(r.warning).toBeUndefined();
  });
  it("Selectel legacy: не «найдено», предупреждение, без фразы про добавление записи", () => {
    const r = row(probe({ domain: domain("selectel", "example.ru", { legacy: true }) }), "domain");
    expect(r.status).toBe("unknown");
    expect(r.label).not.toBe(LABEL.found);
    expect(r.warning).toBe("По документации Selectel старые серверы должны были прекратить работу с 01.12.2026, проверьте, у кого сейчас домен.");
    expect(r.text).not.toContain("добавляется запись");
    expect(r.text).toContain("старые серверы");
  });
  it("RU-CENTER и REG.RU хостинг: найдено, но без обещания шагов", () => {
    for (const id of ["nic_ru", "regru_hosting"] as const) {
      const r = row(probe({ domain: domain(id) }), "domain");
      expect(r.status).toBe("found");
      expect(r.text).not.toContain("там добавляется запись");
      expect(r.text).toContain("не подтвердили");
    }
    expect(row(probe({ domain: domain("beget") }), "domain").text).toContain("там добавляется запись для блога");
  });
  it("не определили: «Не определили, у кого настроен ваш домен», не «нет»", () => {
    const r = row(probe({ domain: domain("unknown") }), "domain");
    expect(r.status).toBe("unknown");
    expect(r.status).not.toBe("not_found");
    expect(r.text).toContain("Не определили, у кого настроен ваш домен");
  });
  it("no_data: «Не удалось проверить», с причиной, отдельно от «нет»", () => {
    const r = row(probe({ domain: domain("no_data", null, { reason: "compound_zone" }) }), "domain");
    expect(r.status).toBe("unknown");
    expect(r.label).toBe("Не удалось проверить");
    expect(r.text).toContain("Не удалось проверить");
    expect(r.text).toContain("составная зона");
    expect(r.text).toContain("Это не значит, что настройки нет");
  });
  it("старая проба без domain: «Не проверялось»", () => {
    const r = row(probe({ domain: undefined }), "domain");
    expect(r.status).toBe("unknown");
    expect(r.label).toBe("Не проверялось");
  });
  it("зона чужая: не показываем провайдера", () => {
    const r = row(probe({ url: "https://other.ru", domain: domain("beget") }), "domain");
    expect(r.status).toBe("unknown");
    expect(r.text).not.toContain("Beget");
  });
});

describe("Строка «Блог»", () => {
  const blog = (b: ProbeBlog, url = "https://example.ru") => row(probe({ url, blog: b }), "blog");
  it("found со ссылкой и способом", () => {
    const r = blog({ status: "found", url: "https://example.ru/blog/", via: "link" });
    expect(r).toMatchObject({ status: "found", label: LABEL.found });
    expect(r.text).toContain("https://example.ru/blog/");
    expect(r.text).toContain("по ссылке на главной");
  });
  it("found без адреса (WordPress)", () => {
    expect(blog({ status: "found", url: null, via: "wp_json" }).text).toContain("по записям WordPress");
  });
  it("subdomain_found: поддомен у хоста сайта, сайт не открывали", () => {
    const r = blog({ status: "subdomain_found", url: null, via: "subdomain" }, "https://www.example.ru");
    expect(r.status).toBe("unknown");
    expect(r.label).toBe("Адрес существует");
    expect(r.label).not.toBe(LABEL.found);
    expect(r.text).toContain("Адрес blog.example.ru существует, сайт по нему не проверяли");
  });
  it("неизвестные blog.via и blog.status: без «undefined» и не «Не нашли»", () => {
    const via = blog({ status: "found", url: null, via: "weird" as ProbeBlog["via"] });
    expect(via.status).toBe("found");
    expect(via.text).not.toMatch(/undefined|null/);
    const st = blog({ status: "weird" as ProbeBlog["status"], url: null, via: null });
    expect(st.status).toBe("unknown");
    expect(st.label).not.toBe(LABEL.not_found);
  });
  it("none: поддомен считается у хоста сайта, не у платформы", () => {
    const r = blog({ status: "none", url: null, via: null }, "https://client.tilda.ws");
    expect(r.status).toBe("not_found");
    expect(r.text).toContain("blog.client.tilda.ws");
    expect(r.text).not.toContain("blog.tilda.ws");
    expect(r.text).toContain("только со своим доменом");
    expect(r.text).not.toContain("Можем вести блог");
  });
  it("no_data: «Не удалось проверить», не «нет»", () => {
    const r = blog({ status: "no_data", url: null, via: null });
    expect(r.status).toBe("unknown");
    expect(r.label).toBe("Не удалось проверить");
    expect(r.text).toContain("Это не значит, что блога нет");
    expect(r.text).not.toContain("не нашли");
  });
  it("старая проба без blog: «Не проверялось»", () => {
    expect(row(probe({ blog: undefined }), "blog")).toMatchObject({ status: "unknown", label: "Не проверялось" });
  });
});

describe("Движок, Метрика, Google, подтверждения", () => {
  it("движок найден и не определен", () => {
    expect(row(probe({ engine: "wordpress" }), "engine")).toMatchObject({ status: "found" });
    expect(row(probe({ engine: "wordpress" }), "engine").text).toContain("WordPress");
    expect(row(probe({ engine: "unknown" }), "engine").status).toBe("unknown");
  });
  it("Метрика: найдена, не в коде (с оговоркой про тег-менеджер), не определена, нет данных", () => {
    expect(row(probe(), "metrika")).toMatchObject({ status: "found" });
    expect(row(probe(), "metrika").text).toContain("12345678");
    const none = row(probe({ counters: { status: "not_in_html", ids: [] } }), "metrika");
    expect(none.status).toBe("not_found");
    expect(none.text).toContain("тег-менеджер");
    expect(row(probe({ counters: { status: "not_determined", ids: [] } }), "metrika").status).toBe("unknown");
    const unread = row(probe({ counters: { status: "not_determined", ids: [], unsure: "number" } }), "metrika");
    expect(unread).toMatchObject({ status: "unknown" });
    expect(unread.text).not.toContain("тег-менеджер");
    expect(row(probe({ counters: { status: "no_data", ids: [] } }), "metrika")).toMatchObject({ status: "unknown", label: "Не удалось проверить" });
  });
  it("неизвестный статус счетчика: «Не удалось определить», не «Не нашли»", () => {
    const m = row(probe({ counters: { status: "weird" as ProbeCounters["status"], ids: [] } }), "metrika");
    expect(m.status).toBe("unknown");
    expect(m.text).toContain("Не удалось определить");
  });
  it("сайт не открылся, а счетчик «найден» (старая или неполная проба): «Не удалось проверить»", () => {
    const p = probe({ status: "no_data", reason: "Сайт не отвечает", counters: { status: "found", ids: ["123"] }, ga4: { status: "found", ids: ["G-1"] } });
    for (const id of ["metrika", "ga4"] as const) {
      expect(row(p, id)).toMatchObject({ status: "unknown", label: "Не удалось проверить" });
      expect(row(p, id).text).toContain("Сайт не отвечает");
    }
  });
  it("найдено, но номеров нет: «Не удалось определить», не «не нашли»", () => {
    const m = row(probe({ counters: { status: "found", ids: [] } }), "metrika");
    expect(m.status).toBe("unknown");
    expect(m.text).toContain("Не удалось определить");
    const g = row(probe({ ga4: { status: "found", ids: [] } }), "ga4");
    expect(g.status).toBe("unknown");
    expect(g.text).toContain("Не удалось определить");
  });
  it("тег Google: найден, нет, нет поля (старая проба)", () => {
    expect(row(probe({ ga4: { status: "found", ids: ["G-ABC123"] } }), "ga4")).toMatchObject({ status: "found" });
    expect(row(probe({ ga4: { status: "found", ids: ["G-ABC123"] } }), "ga4").text).toContain("G-ABC123");
    expect(row(probe(), "ga4").status).toBe("not_found");
    expect(row(probe({ ga4: undefined }), "ga4")).toMatchObject({ status: "unknown", label: "Не проверялось" });
  });
  it("подтверждения: есть у одного, нет у обоих, нет данных, нет поля", () => {
    expect(row(probe(), "verification").status).toBe("found");
    expect(row(probe({ verification: { google: false, yandex: false } }), "verification").status).toBe("not_found");
    expect(row(probe({ verification: { google: null, yandex: false } }), "verification").status).toBe("unknown");
    expect(row(probe({ verification: null }), "verification").label).toBe("Не удалось проверить");
    expect(row(probe({ verification: undefined }), "verification").label).toBe("Не проверялось");
  });
  it("сайт не открылся: все строки по коду сайта «Не удалось проверить», а домен и блог из DNS остаются", () => {
    const p = probe({ status: "no_data", reason: "Сайт не отвечает", engine: null, counters: { status: "no_data", ids: [] }, ga4: { status: "no_data", ids: [] }, verification: null });
    for (const id of ["engine", "metrika", "ga4", "verification"] as const) {
      expect(row(p, id).status).toBe("unknown");
      expect(row(p, id).status).not.toBe("not_found");
    }
    expect(row(p, "domain").status).toBe("found");
    expect(row(p, "blog").status).toBe("not_found");
  });
  it("полностью старая проба: ни одной строки «не нашли» там, где поля нет", () => {
    const old = probe({ domain: undefined, blog: undefined, ga4: undefined, verification: undefined });
    for (const id of ["domain", "blog", "ga4", "verification"] as const) expect(row(old, id)).toMatchObject({ status: "unknown", label: "Не проверялось" });
  });
  it("порядок строк", () => {
    expect(foundRows(probe()).map((r) => r.id)).toEqual(["engine", "domain", "blog", "metrika", "ga4", "verification"]);
  });
  it("тексты без буквы е с двумя точками", () => {
    for (const r of foundRows(probe())) expect(r.text + r.title + r.label).not.toMatch(/ё|Ё/);
  });
});
