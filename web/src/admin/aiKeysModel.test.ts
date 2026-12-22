import { describe, expect, it } from "vitest";
import { normalizeAiKey, normalizeAiKeyCheck, normalizeAiKeyList } from "../api/client";
import { ApiRequestError, type AiKey } from "../api/types";
import { aiKeyErrorText, buildPatch, checkErrorText, emptyForm, fmtDateTime, isGoodBaseUrl, validateForm, yesNo } from "./aiKeysModel";

const key: AiKey = {
  id: "k1",
  name: "Шлюз ИИ",
  base_url: "https://api-llm.beget.com/v1",
  model: "gpt-4o-mini",
  key_hint: "…a1b2",
  is_primary: true,
  status: "ok",
  check_error: null,
  checked_at: "2026-12-08T12:00:00Z",
  models_count: 5,
  model_found: true,
  updated_at: "2026-12-08T12:00:00Z",
  updated_by: "Иван",
};

describe("форма ключа ИИ", () => {
  it("адрес: только https с доменом, порт 443, без логина и пароля", () => {
    expect(isGoodBaseUrl("https://api-llm.beget.com/v1")).toBe(true);
    expect(isGoodBaseUrl("https://api.example.com:443/v1")).toBe(true);
    for (const bad of ["http://api.example.com/v1", "https://user:pw@api.example.com/v1", "https://api.example.com:8443/v1", "https://10.0.0.1/v1", "https://localhost/v1", "api.example.com", ""]) {
      expect(isGoodBaseUrl(bad)).toBe(false);
    }
  });

  it("при добавлении ключ обязателен, название по умолчанию «Шлюз ИИ», основной у первого", () => {
    const v = emptyForm(true);
    expect(v.name).toBe("Шлюз ИИ");
    expect(v.is_primary).toBe(true);
    expect(validateForm({ ...v, base_url: "https://a.example.com/v1", model: "m" }, null).key).toBeTruthy();
    expect(validateForm({ ...v, base_url: "https://a.example.com/v1", model: "m", key: "k" }, null)).toEqual({});
  });

  it("при изменении без смены адреса ключ не нужен, при смене адреса нужен", () => {
    const same = { name: key.name, base_url: key.base_url, model: "gpt-4o", key: "", is_primary: true };
    expect(validateForm(same, key)).toEqual({});
    expect(validateForm({ ...same, base_url: "https://other.example.com/v1" }, key).key).toContain("вставьте ключ заново");
    expect(validateForm({ ...same, base_url: "https://other.example.com/v1", key: "new" }, key)).toEqual({});
    // слеш в конце не считается сменой адреса
    expect(validateForm({ ...same, base_url: key.base_url + "/" }, key)).toEqual({});
  });

  it("в запрос на изменение попадают только измененные поля, пустой ключ не отправляется", () => {
    const v = { name: key.name, base_url: key.base_url + "/", model: "gpt-4o", key: "", is_primary: true };
    expect(buildPatch(key, v)).toEqual({ model: "gpt-4o" });
    expect(buildPatch(key, { ...v, model: key.model })).toEqual({});
    expect(buildPatch(key, { ...v, key: " new-key " })).toMatchObject({ key: "new-key" });
  });
});

describe("тексты", () => {
  it("каждый код check_error выводится по-русски, без буквы е с двумя точками", () => {
    for (const code of ["unauthorized", "not_found", "unreachable", "tls", "timeout", "blocked_address", "bad_response", "key_unreadable"]) {
      const t = checkErrorText(code);
      expect(t).toMatch(/[а-я]/i);
      expect(t).not.toContain(code);
      expect(t).not.toMatch(/[\u0451\u0401]/);
    }
    expect(checkErrorText("unauthorized")).toContain("отклонил ключ");
    expect(checkErrorText("not_found")).toContain("/v1");
    expect(checkErrorText("strange")).toContain("код: strange");
  });

  it("коды ошибок запросов", () => {
    expect(aiKeyErrorText(new ApiRequestError("reauth_required", 403))).toBe("Для изменения ключей подтвердите вход кодом из приложения.");
    expect(aiKeyErrorText(new ApiRequestError("admin_only", 403))).toContain("только для администраторов");
    expect(aiKeyErrorText(new ApiRequestError("name_taken", 409))).toContain("уже есть");
    expect(aiKeyErrorText(new ApiRequestError("rate_limited", 429))).toContain("10 секунд");
    expect(aiKeyErrorText(new ApiRequestError("storage_unavailable", 503))).toContain("ключ шифрования");
  });

  it("нет данных: пустые значения не превращаются в ноль", () => {
    expect(fmtDateTime(null)).toBe("нет данных");
    expect(fmtDateTime("мусор")).toBe("нет данных");
    expect(yesNo(null)).toBe("нет данных");
    expect(yesNo(false)).toBe("нет");
  });
});

describe("разбор ответа сервера", () => {
  it("копирует только известные поля: сам ключ до экрана не доходит", () => {
    const k = normalizeAiKey({ ...key, key: "sk-SECRET", api_key: "sk-SECRET", id: 7 });
    expect(JSON.stringify(k)).not.toContain("SECRET");
    expect(k.id).toBe("7");
  });

  it("незнакомый статус и мусор в числах дают «нет данных», а не ноль", () => {
    const k = normalizeAiKey({ id: "a", status: "weird", models_count: "5", model_found: "yes" });
    expect(k.status).toBe("unchecked");
    expect(k.models_count).toBeNull();
    expect(k.model_found).toBeNull();
    expect(k.key_hint).toBe("");
  });

  it("не похожий на ключ ответ отклоняется", () => {
    expect(() => normalizeAiKey(null)).toThrow(ApiRequestError);
    expect(() => normalizeAiKey({ name: "x" })).toThrow(ApiRequestError);
    expect(() => normalizeAiKeyList({ items: "no" })).toThrow(ApiRequestError);
  });

  it("список и проверка: fresh_until, модели не длиннее 300 и только строки", () => {
    expect(normalizeAiKeyList({ items: [key] }).fresh_until).toBeNull();
    const many = Array.from({ length: 400 }, (_, i) => `m${i}`);
    const c = normalizeAiKeyCheck({ item: key, models: [...many, 5, null, ""] });
    expect(c.models).toHaveLength(300);
    expect(normalizeAiKeyCheck({ item: key }).models).toEqual([]);
  });
});

describe("models_public", () => {
  it("объясняет, что открытый список моделей не подтверждает ключ", () => {
    expect(checkErrorText("models_public")).toContain("без ключа");
  });
});

describe("статус unverified", () => {
  it("нормализатор сохраняет unverified, неизвестное становится unchecked", () => {
    const base = { id: "1", name: "n", base_url: "https://routerai.ru/api/v1", model: "", key_hint: "", is_primary: true,
      check_error: "models_public", checked_at: null, models_count: 3, model_found: null, updated_at: "2026-12-09T10:00:00Z", updated_by: null };
    expect(normalizeAiKey({ ...base, status: "unverified" }).status).toBe("unverified");
    expect(normalizeAiKey({ ...base, status: "weird" }).status).toBe("unchecked");
  });
});

describe("сверка с сервером после /code-review", () => {
  it("модель необязательна, как на сервере", () => {
    const v = { ...emptyForm(true), name: "Роутер ИИ", base_url: "https://routerai.ru/api/v1", model: "", key: "sk-test-0123456789abcdef" };
    expect(validateForm(v, null).model).toBeUndefined();
  });
  it("коды ввода сервера объясняются по-русски", () => {
    for (const code of ["bad_key", "bad_name", "bad_model", "primary_required", "conflict"]) {
      expect(aiKeyErrorText(new ApiRequestError(code, code === "conflict" ? 409 : 400))).not.toContain("код:");
    }
  });
});

describe("короткие тексты карточки", () => {
  it("каждый код проверки дает короткую фразу без кода, незнакомый показан кодом", async () => {
    const { checkShortText, statusLabel } = await import("./aiKeysModel");
    for (const code of ["unauthorized", "not_found", "unreachable", "tls", "timeout", "blocked_address", "bad_response", "key_unreadable", "models_public"]) {
      const t = checkShortText(code);
      expect(t.length).toBeLessThanOrEqual(55);
      expect(t).not.toContain(code);
    }
    expect(checkShortText("strange")).toContain("strange");
    expect(["ok", "unverified", "failed", "unchecked"].map((s) => statusLabel(s).label)).toEqual(["Ключ работает", "Не подтвержден", "Ошибка", "Не проверен"]);
  });
});
