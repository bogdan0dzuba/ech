import { describe, expect, it } from "vitest";
import { connectErrorText, emailErrorText, errorText, linkErrorText, sourceErrorText, waitText } from "./errors";
import { ApiRequestError } from "./api/types";

describe("тексты ошибок", () => {
  it.each(["owner_only", "yandex_unavailable", "storage_unavailable", "not_connected", "reconnect_needed", "rate_limited", "webmaster_rate_limited", "yandex_rate_limited", "webmaster_forbidden", "host_mismatch", "site_changed", "yandex_bad_reply"])("код сервера %s превращается в понятный текст без кода", (c) => {
    const t = errorText(new ApiRequestError(c, 403));
    expect(t.length).toBeGreaterThan(20);
    expect(t).not.toContain(c);
  });
  it("сбой одного источника: код превращается в текст", () => {
    expect(sourceErrorText("token_rejected")).toContain("заново");
    expect(sourceErrorText("unavailable")).toContain("не ответил");
    expect(sourceErrorText("zzz")).toContain("zzz");
  });
  it("возврат с подключения: известные и неизвестные коды", () => {
    expect(connectErrorText("scopes_missing")).toContain("не все права");
    expect(connectErrorText("new_code")).toContain("new_code");
    expect(connectErrorText(null)).toBeNull();
  });
});

describe("тексты входа по почте", () => {
  it.each(["bad_email", "consent_required", "bad_code", "code_expired", "rate_limited", "email_login_disabled", "signup_closed", "disabled", "same_email", "merge_needs_support", "already_linked", "bad_credentials", "weak_password", "bad_current_password", "email_required", "reauth_required"])("код %s: понятный текст без кода и без буквы «ё»", (c) => {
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
  it("пароль: точные тексты bad_credentials и reauth_required, 401 не превращается в «сессия закончилась»", () => {
    expect(emailErrorText(new ApiRequestError("bad_credentials", 401))).toBe("Неверная почта или пароль. Если пароль не задавали, войдите по коду из письма.");
    expect(emailErrorText(new ApiRequestError("reauth_required", 403))).toBe("Войдите заново и задайте пароль в течение 10 минут.");
    expect(emailErrorText(new ApiRequestError("weak_password", 422))).toContain("от 8 до 128");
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
