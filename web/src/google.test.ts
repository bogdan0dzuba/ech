import { describe, expect, it } from "vitest";
import type { Connection, Me } from "./api/types";
import { GA4_SCOPE, GSC_SCOPE, googleConnectErrorText, googleGrants, googlePartialText, googleReasonText, googleReconnectNotice, googleReturnNotice, googleSourceErrorText, googleVisible, gscLabel } from "./google";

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
    expect(googlePartialText(conn({ scopes: [GSC_SCOPE] }))).toContain("только к Search Console");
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
    const all = [...["denied", "scopes_missing", "session_expired", "storage", "oauth_failed"].map((c) => googleConnectErrorText(c)), ...["token_rejected", "scope_missing", "app_unavailable", "forbidden", "rate_limited", "unavailable"].map(googleSourceErrorText), ...["scopes_missing", "refresh_rejected", "no_refresh_token", "api_rejected"].map(googleReasonText)];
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
