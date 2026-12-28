// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { Connection, Me } from "./api/types";
import { GA4_SCOPE, GOOGLE_NOW, GSC_SCOPE, googleAddAdvice, googleConnectErrorText, googleGrants, googleNotOfferedText, googleOffers, googlePartialText, googleReasonText, googleReconnectLoses, googleReconnectNotice, googleReturnNotice, googleSourceErrorText, googleVisible, gscLabel } from "./google";

const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};
const conn = (c: Partial<Connection>): Connection => ({ provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: null, ...c });
const GSC_ONLY = { gsc: true, ga4: false };
const GA4_ONLY = { gsc: false, ga4: true };
const withG = (c: Partial<Connection>, over: Partial<Me> = {}): Me => ({ ...base, google_available: true, connections: [conn(c)], ...over });

describe("Google в кабинете: видимость", () => {
  it("нет google_available и нет подключения: экрана нет (ни кнопки, ни «скоро»)", () => {
    expect(googleVisible(base)).toBe(false);
    expect(googleVisible({ ...base, google_available: false })).toBe(false);
    expect(googleVisible({ ...base, google_available: false, connections: [conn({ status: "revoked" })] })).toBe(false);
  });
  it("настроен на сервере или уже подключен: экран есть", () => {
    expect(googleVisible({ ...base, google_available: true })).toBe(true);
    expect(googleVisible({ ...base, google_available: false, connections: [conn({})] })).toBe(true);
    expect(googleVisible({ ...base, connections: [conn({ status: "action_required" })] })).toBe(true);
  });
});

describe("неполное согласие", () => {
  it("права читаются по адресам, пустой список это нет данных, не «не выдано»", () => {
    expect(googleGrants(conn({}))).toEqual({ gsc: true, ga4: true });
    expect(googleGrants(conn({ scopes: [GSC_SCOPE] }))).toEqual({ gsc: true, ga4: false });
    expect(googleGrants(conn({ scopes: [] }))).toEqual({ gsc: null, ga4: null });
    expect(googleGrants(undefined)).toEqual({ gsc: null, ga4: null });
  });
  it("одно право из двух: честно называем, какого сервиса нет", () => {
    // выдан только Search Console: полное подключение, GA4 необязателен (решение 802)
    expect(googlePartialText(conn({ scopes: [GSC_SCOPE] }))).toBeNull();
    expect(googlePartialText(conn({ scopes: [GA4_SCOPE] }))).toContain("только к GA4");
    expect(googlePartialText(conn({}))).toBeNull();
    expect(googlePartialText(conn({ scopes: [] }))).toBeNull();
    expect(googlePartialText(conn({ status: "action_required", scopes: [GSC_SCOPE] }))).toBeNull();
  });
  it("возврат ?connected=google: полное, частичное и «нужно действие» говорят по-разному", () => {
    expect(googleReturnNotice(withG({})).text).toContain("Google подключен. Теперь выберите");
    const part = googleReturnNotice(withG({ scopes: [GA4_SCOPE] }));
    expect(part.ok).toBe(true);
    expect(part.text).toContain("частично");
    expect(part.text).toContain("только к GA4");
    const bad = googleReturnNotice(withG({ status: "action_required", reason: "no_refresh_token" }));
    expect(bad.ok).toBe(false);
    expect(bad.text).toContain("в течение часа");
    expect(googleReturnNotice(base).ok).toBe(false);
  });
});

describe("плашка «нужно действие» для Google", () => {
  it("только при action_required, причина простыми словами", () => {
    expect(googleReconnectNotice(withG({ status: "connected" }))).toBeNull();
    // доступ давал клиент, а Google на сервере выключен: звать клиента некуда
    const off = googleReconnectNotice({ ...withG({ status: "action_required", delegated: true }), google_available: false });
    expect(off?.text).toMatch(/временно выключено/);
    expect(off?.text).not.toMatch(/клиента войти/);
    expect(googleReconnectNotice(withG({ status: "revoked" }))).toBeNull();
    expect(googleReconnectNotice(base)).toBeNull();
    expect(googleReconnectNotice(withG({ status: "action_required", reason: "refresh_rejected" }))?.text).toContain("отозвали в аккаунте Google");
    expect(googleReasonText("scopes_missing")).toContain("хотя бы одно");
    expect(googleReasonText(null)).toContain("Подключите заново");
  });
  it("Яндекс не включает плашку Google и наоборот", () => {
    const ya: Connection = { provider: "yandex", status: "action_required", scopes: [], updated_at: null, reason: "refresh_rejected" };
    expect(googleReconnectNotice({ ...base, google_available: true, connections: [ya] })).toBeNull();
  });
  it("участник не получает кнопку; без приложения Google на сервере кнопки тоже нет", () => {
    const n = googleReconnectNotice(withG({ status: "action_required", reason: "api_rejected" }, { membership_role: "member" }));
    expect(n?.canReconnect).toBe(false);
    expect(n?.text).toContain("владелец");
    expect(googleReconnectNotice(withG({ status: "action_required" }))?.canReconnect).toBe(true);
    expect(googleReconnectNotice(withG({ status: "action_required" }, { google_available: false }))?.canReconnect).toBe(false);
  });
});

describe("тексты Google", () => {
  it("возврат с ошибкой: известные и неизвестные коды", () => {
    expect(googleConnectErrorText("denied")).toContain("необязательно");
    expect(googleConnectErrorText("scopes_missing")).toContain("хотя бы Search Console или GA4");
    expect(googleConnectErrorText("new_code")).toContain("new_code");
    expect(googleConnectErrorText(null)).toBeNull();
  });
  it("сбой нашего приложения не просит переподключать", () => {
    const t = googleSourceErrorText("app_unavailable");
    expect(t).toContain("на нашей стороне");
    expect(t).toContain("подключать заново не нужно");
    expect(googleSourceErrorText("token_rejected")).toContain("заново");
    expect(googleSourceErrorText("zzz")).toContain("zzz");
  });
  it("ни в одном тексте нет буквы «ё» и слова CMS", () => {
    const all = [...["denied", "scopes_missing", "session_expired", "storage", "oauth_failed"].map((c) => googleConnectErrorText(c)), ...["token_rejected", "scope_missing", "app_unavailable", "forbidden", "rate_limited", "unavailable"].map((c) => googleSourceErrorText(c)), ...["scopes_missing", "refresh_rejected", "no_refresh_token", "api_rejected"].flatMap((r) => [googleReasonText(r), googleReasonText(r, GSC_ONLY), googleReasonText(r, GA4_ONLY)]), googleNotOfferedText("ga4"), googleNotOfferedText("gsc"), googleConnectErrorText("scopes_missing", GSC_ONLY) ?? ""];
    for (const t of all) {
      expect(t).not.toMatch(/[ёЁ]/);
      expect(t).not.toMatch(/CMS/i);
    }
  });
  it("сайт Search Console: свойство домена и адрес-префикс", () => {
    expect(gscLabel("sc-domain:ventprom.example").title).toBe("ventprom.example");
    expect(gscLabel("https://ventprom.example/").title).toBe("ventprom.example/");
    expect(gscLabel("sc-domain:a.ru").kind).toContain("все поддомены");
  });
});

describe("набор прав сервера (google_offered)", () => {
  it("нет поля или пустой список: считаем, что предлагаются оба (ничего не утверждаем без данных)", () => {
    expect(googleOffers({})).toEqual({ gsc: true, ga4: true });
    expect(googleOffers({ google_offered: [] })).toEqual({ gsc: true, ga4: true });
    expect(googleOffers({ google_offered: ["gsc"] })).toEqual({ gsc: true, ga4: false });
    expect(googleOffers({ google_offered: ["ga4"] })).toEqual({ gsc: false, ga4: true });
    expect(googleOffers({ google_offered: ["gsc", "ga4"] })).toEqual({ gsc: true, ga4: true });
  });
  it("выдан только Search Console: не «частично» и без совета подключить заново при любом наборе сервера (решение 802)", () => {
    const c = conn({ scopes: [GSC_SCOPE] });
    expect(googlePartialText(c)).toBeNull();
    expect(googlePartialText(c, { gsc: true, ga4: true })).toBeNull();
    expect(googlePartialText(c, GSC_ONLY)).toBeNull();
    // выдан только GA4, предлагаются оба: Search Console нужен для продвижения, честно «частично» с советом
    expect(googlePartialText(conn({ scopes: [GA4_SCOPE] }))).toContain("отметьте оба права");
    // выдан только GA4, а сервер предлагает только Search Console: совет «отметьте оба права» неверен, говорим про одно право
    expect(googlePartialText(conn({ scopes: [GA4_SCOPE] }), GA4_ONLY)).toBeNull();
    // выдан только GA4, а сервер предлагает только Search Console: «подключите заново» отнимет GA4 (решение 103, п. 2, Issue #561): так не советуем
    const lossy = googlePartialText(conn({ scopes: [GA4_SCOPE] }), { gsc: true, ga4: false });
    expect(lossy).toContain("только вместо GA4");
    expect(lossy).toContain("GA4 перестанет собираться");
    expect(lossy).not.toContain("подключите Google заново");
    expect(lossy).not.toContain("отметьте");
    // зеркально: выдан только Search Console, предлагается только GA4: неполным не считается, GA4 по желанию
    expect(googlePartialText(conn({ scopes: [GSC_SCOPE] }), GA4_ONLY)).toBeNull();
  });
  it("googleReconnectLoses: теряется выданный сервис, которого сервер не предлагает; нет данных о правах: ничего", () => {
    expect(googleReconnectLoses(conn({ scopes: [GA4_SCOPE] }), GSC_ONLY)).toEqual(["ga4"]);
    expect(googleReconnectLoses(conn({ scopes: [GSC_SCOPE] }), GA4_ONLY)).toEqual(["gsc"]);
    expect(googleReconnectLoses(conn({ scopes: [GSC_SCOPE, GA4_SCOPE] }), GSC_ONLY)).toEqual(["ga4"]);
    expect(googleReconnectLoses(conn({ scopes: [GA4_SCOPE] }), { gsc: true, ga4: true })).toEqual([]);
    expect(googleReconnectLoses(conn({ scopes: [] }), GSC_ONLY)).toEqual([]);
    expect(googleReconnectLoses(undefined, GSC_ONLY)).toEqual([]);
  });
  it("googleAddAdvice: без потерь прежний совет, с потерей честный текст", () => {
    expect(googleAddAdvice(conn({ scopes: [GSC_SCOPE] }), { gsc: true, ga4: true })).toBe("Чтобы добавить его, подключите Google заново и отметьте оба права.");
    expect(googleAddAdvice(conn({ scopes: [] }), GSC_ONLY)).toBe("Чтобы добавить его, подключите Google заново и отметьте это право.");
    expect(googleAddAdvice(conn({ scopes: [GA4_SCOPE] }), GSC_ONLY)).toBe("Сейчас его можно подключить только вместо GA4: после повторного подключения GA4 перестанет собираться.");
  });
  it("нейтральный текст про сервис, которого нет: без призыва переподключиться и без «оба права»", () => {
    const t = googleNotOfferedText("ga4");
    expect(t).toContain("GA4 сейчас не подключаем");
    expect(t).not.toContain("позже"); // выбор Кати 24.12.2026: возвращать GA4 не обещаем
    expect(t).not.toMatch(/отметьте|подключите Google заново/i);
    expect(googleNotOfferedText("gsc")).toContain("только GA4");
  });
  it("причина «нужно действие» при одном сервисе не просит оба права", () => {
    expect(googleReasonText("scopes_missing", GSC_ONLY)).not.toMatch(/оба|GA4/);
    expect(googleReasonText("scopes_missing", GSC_ONLY)).toContain("Search Console");
    expect(googleReasonText("api_rejected", GSC_ONLY)).not.toContain("GA4");
    expect(googleReasonText("scopes_missing", GA4_ONLY)).toContain("GA4");
    expect(googleReasonText("scopes_missing")).toContain("хотя бы одно из двух");
    expect(googleConnectErrorText("scopes_missing", GSC_ONLY)).not.toContain("GA4");
  });
  it("возврат из Google при предлагаемом только Search Console: подключен полностью, без «частично»", () => {
    const me = withG({ scopes: [GSC_SCOPE] }, { google_offered: ["gsc"] });
    const n = googleReturnNotice(me);
    expect(n.ok).toBe(true);
    expect(n.text).not.toContain("частично");
    expect(n.text).not.toContain("GA4");
    // тот же состав прав, а сервер предлагает оба: тоже не «частично», GA4 необязателен (решение 802)
    expect(googleReturnNotice(withG({ scopes: [GSC_SCOPE] }, { google_offered: ["gsc", "ga4"] })).text).not.toContain("частично");
  });
  it("возврат из Google: ресурс GA4 выбран раньше, а доступ к GA4 в этот раз не выдан: «частично», без «выбирать заново не нужно»", () => {
    const me = withG({ scopes: [GSC_SCOPE] }, { google_offered: ["gsc", "ga4"] });
    const n = googleReturnNotice({ ...me, site: { ...me.site!, gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: "123456789" } });
    expect(n.text).toContain("частично");
    expect(n.text).toContain("числа GA4 не собираются");
    expect(n.text).not.toContain("выбирать его заново не нужно");
  });
  it("возврат из Google: выдан только GA4, предлагается Search Console: без «подключите заново», честно «только вместо GA4» (Issue #561)", () => {
    const n = googleReturnNotice(withG({ scopes: [GA4_SCOPE] }, { google_offered: ["gsc"] }));
    expect(n.text).toContain("только вместо GA4");
    expect(n.text).not.toContain("подключите Google заново");
    expect(n.text).not.toContain("отметьте");
  });
  it("«нужно действие» при выключенном Google на сервере: прямо говорим, что подключить заново нельзя, отключить можно в настройках", () => {
    const n = googleReconnectNotice(withG({ status: "action_required", reason: "refresh_rejected" }, { google_available: false }));
    expect(n?.canReconnect).toBe(false);
    expect(n?.text).toContain("недоступно");
    expect(n?.text).toContain("Отключить Google можно в настройках");
  });
});

describe("GOOGLE_NOW", () => {
  it("числа выводятся в «Обзоре» и в «Аналитике» раз в сутки, без старой фразы и без обещаний позиций и трафика", () => {
    expect(GOOGLE_NOW).toContain("«Аналитике»");
    expect(GOOGLE_NOW).toContain("раз в сутки");
    expect(GOOGLE_NOW).toContain("не обещаем");
    expect(GOOGLE_NOW).not.toMatch(/пока не выводятся|сохраняет доступ/);
  });
});
