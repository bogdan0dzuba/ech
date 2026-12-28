import { describe, expect, it } from "vitest";
import { authErrorText, connectErrorText, emailErrorText, errorText, googleErrorText, linkErrorText, sourceErrorText, waitText } from "./errors";
import { ApiRequestError } from "./api/types";

describe("тексты ошибок", () => {
  it.each(["owner_only", "yandex_unavailable", "storage_unavailable", "not_connected", "reconnect_needed", "rate_limited", "webmaster_rate_limited", "yandex_rate_limited", "webmaster_forbidden", "host_mismatch", "site_changed", "yandex_bad_reply"])("код сервера %s превращается в понятный текст без кода", (c) => {
    const t = errorText(new ApiRequestError(c, 403));
    expect(t.length).toBeGreaterThan(20);
    expect(t).not.toContain(c);
  });
  it("too_many_requests (общий ограничитель по адресу): время из retry_after, не текст чужого маршрута", () => {
    const e = new ApiRequestError("too_many_requests", 429, { retry_after: 45 });
    expect(errorText(e)).toContain("через 45 секунд");
    expect(emailErrorText(e)).toContain("через 45 секунд");
    expect(errorText(new ApiRequestError("too_many_requests", 429))).toContain("через 1 минуту");
    expect(errorText(e)).not.toContain("Поиск");
    expect(authErrorText("too_many_requests")).toContain("слишком много запросов");
    expect(authErrorText("bad_name")).toContain("имя в профиле Яндекса");
  });
  it("сбой одного источника: код превращается в текст", () => {
    expect(sourceErrorText("token_rejected")).toContain("заново");
    expect(sourceErrorText("unavailable")).toContain("не ответил");
    expect(sourceErrorText("too_many")).toContain("не все");
    expect(sourceErrorText("zzz")).toContain("zzz");
  });
  it("возврат с подключения: известные и неизвестные коды", () => {
    expect(connectErrorText("scopes_missing")).toContain("не все права");
    expect(connectErrorText("new_code")).toContain("new_code");
    expect(connectErrorText(null)).toBeNull();
  });
});

describe("тексты входа по почте", () => {
  it.each(["bad_email", "consent_required", "bad_code", "code_expired", "rate_limited", "email_login_disabled", "signup_closed", "disabled", "use_yandex", "reauth_required", "same_email", "merge_needs_support", "already_linked"])("код %s: понятный текст без кода и без буквы «ё»", (c) => {
    const t = emailErrorText(new ApiRequestError(c, 400));
    expect(t.length).toBeGreaterThan(20);
    expect(t).not.toContain(c);
    expect(t).not.toMatch(/[ёЁ]/);
  });
  it("bad_code: число попыток и склонение", () => {
    expect(emailErrorText(new ApiRequestError("bad_code", 400, { attempts_left: 1 }))).toContain("Осталась 1 попытка");
    expect(emailErrorText(new ApiRequestError("bad_code", 400, { attempts_left: 3 }))).toContain("Осталось 3 попытки");
    expect(emailErrorText(new ApiRequestError("bad_code", 400, { attempts_left: 5 }))).toContain("Осталось 5 попыток");
    expect(emailErrorText(new ApiRequestError("bad_code", 400, { attempts_left: 0 }))).toContain("Запросите новый код");
  });
  it("rate_limited: время из retry_after, при его отсутствии минута", () => {
    expect(emailErrorText(new ApiRequestError("rate_limited", 429, { retry_after: 45 }))).toContain("через 45 секунд");
    expect(emailErrorText(new ApiRequestError("rate_limited", 429))).toContain("через минуту");
    expect(waitText(1)).toBe("1 секунду");
    expect(waitText(120)).toBe("2 минуты");
    expect(waitText(21)).toBe("21 секунду");
  });
  it("остальное уходит в общий разбор", () => {
    expect(emailErrorText(new ApiRequestError("network", 0))).toContain("Нет связи");
    expect(emailErrorText(new Error("x"))).toContain("Не получилось");
  });
  it("возврат с привязки Яндекс ID: известные и неизвестные коды", () => {
    expect(linkErrorText("merge_needs_support")).toContain("объединим вручную");
    expect(linkErrorText("new")).toContain("new");
    expect(linkErrorText(null)).toBeNull();
  });
});

describe("тексты Google и подсказка при слиянии аккаунтов", () => {
  it.each(["not_configured", "oauth_failed", "google_unavailable", "not_connected", "reconnect_needed", "host_mismatch", "bad_gsc_site", "bad_property"])("код %s: свой текст про Google без кода и без «ё»", (c) => {
    const t = googleErrorText(new ApiRequestError(c, 409));
    expect(t).toMatch(/Google|Search Console|GA4/);
    expect(t).not.toContain(c);
    expect(t).not.toMatch(/[ёЁ]/);
    expect(t).not.toMatch(/Яндекс/);
  });
  it("прочие коды идут в общий разбор", () => {
    expect(googleErrorText(new ApiRequestError("owner_only", 403))).toContain("владелец");
    expect(googleErrorText(new Error("x"))).toContain("Не получилось");
  });
  it("merge_needs_support: подсказка «сначала отключите Google» только когда Google в кабинете есть", () => {
    const e = new ApiRequestError("merge_needs_support", 409);
    expect(emailErrorText(e)).not.toContain("Google");
    expect(emailErrorText(e, { googleHint: true })).toContain("сначала отключите его");
    expect(linkErrorText("merge_needs_support")).not.toContain("Google");
    expect(linkErrorText("merge_needs_support", { googleHint: true })).toContain("сначала отключите его");
    expect(linkErrorText("denied", { googleHint: true })).not.toContain("Google");
  });
});

describe("коды привязки ресурса аналитики (Issue #494)", () => {
  it("человеческие тексты без технических слов, для Яндекса и Google одни", () => {
    const cases: [string, number, RegExp][] = [
      ["resource_mismatch", 422, /относится к другому сайту/],
      ["resource_in_other_project", 409, /уже подключен к другому вашему сайту/],
      ["resource_unverifiable", 409, /Не удалось проверить принадлежность, попробуйте через минуту/],
      ["ga4_not_granted", 409, /^Доступ к Google Analytics не выдан, поэтому этот ресурс не подключить\. .*на шаге Google в «Подключениях»\.$/],
    ];
    for (const [code, status, re] of cases) {
      expect(errorText(new ApiRequestError(code, status))).toMatch(re);
      expect(googleErrorText(new ApiRequestError(code, status))).toMatch(re);
      expect(errorText(new ApiRequestError(code, status))).not.toMatch(/[ёЁ]|DNS|CMS|TXT|resource_|ga4_|API|токен/i);
    }
    // постоянная причина не обещает «через минуту»: повтор не поможет, нужно выдать доступ заново
    expect(errorText(new ApiRequestError("ga4_not_granted", 409))).not.toMatch(/через минуту/);
    expect(errorText(new ApiRequestError("resource_unverifiable", 409))).toMatch(/через минуту/);
  });
});
