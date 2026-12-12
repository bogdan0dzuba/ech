import { beforeEach, describe, expect, it } from "vitest";
import { capturePendingKey, clearPendingKey, extractAuditKey, keyFromHash, pendingKey, PENDING_KEY } from "./auditKey";

const KEY = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-AbCdE";
describe("ключ отчета аудита", () => {
  it("тест-ключ имеет 43 знака", () => expect(KEY).toHaveLength(43));

  it("достает ключ из самого ключа и из ссылки", () => {
    expect(extractAuditKey(KEY)).toBe(KEY);
    expect(extractAuditKey(`  ${KEY}\n`)).toBe(KEY);
    expect(extractAuditKey(`https://app.echo-ai.tech/login#audit=${KEY}`)).toBe(KEY);
    expect(extractAuditKey(`https://echo-ai.tech/audit/?report=${KEY}&x=1`)).toBe(KEY);
  });
  it("не принимает похожее на ключ", () => {
    expect(extractAuditKey("")).toBeNull();
    expect(extractAuditKey(KEY.slice(1))).toBeNull();
    expect(extractAuditKey(KEY + "A")).toBeNull(); // длиннее 43: часть длинной строки ключом не считается
    expect(extractAuditKey("A".repeat(5000))).toBeNull();
  });
  it("фрагмент читается только в форме #audit=<ключ>", () => {
    expect(keyFromHash(`#audit=${KEY}`)).toBe(KEY);
    for (const h of ["", "#", "#audit=", "#audit=short", `#audit=${KEY}&x=1`, `#x=${KEY}`, `#audit=${KEY}A`]) expect(keyFromHash(h), h).toBeNull();
  });
});

describe("откладывание ключа до входа", () => {
  beforeEach(() => sessionStorage.clear());
  const fakeWin = (hash: string) => {
    const calls: unknown[][] = [];
    return {
      calls,
      win: {
        location: { hash, pathname: "/login", search: "?a=1" },
        history: { state: null, replaceState: (...a: unknown[]) => calls.push(a) },
      } as unknown as Pick<Window, "location" | "history">,
    };
  };
  it("сохраняет ключ и убирает фрагмент из адреса", () => {
    const { win, calls } = fakeWin(`#audit=${KEY}`);
    expect(capturePendingKey(win)).toBe(true);
    expect(pendingKey()).toBe(KEY);
    expect(calls).toEqual([[null, "", "/login?a=1"]]);
    clearPendingKey();
    expect(pendingKey()).toBeNull();
  });
  it("чужие фрагменты не трогает", () => {
    const { win, calls } = fakeWin("#section");
    expect(capturePendingKey(win)).toBe(false);
    expect(calls).toEqual([]);
    expect(pendingKey()).toBeNull();
  });
  it("испорченное значение в хранилище ключом не считается", () => {
    sessionStorage.setItem(PENDING_KEY, "not-a-key");
    expect(pendingKey()).toBeNull();
  });
});
