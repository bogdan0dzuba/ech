import { describe, expect, it } from "vitest";
import { connectErrorText, errorText, sourceErrorText } from "./errors";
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
