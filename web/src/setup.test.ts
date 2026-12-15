import { describe, expect, it } from "vitest";
import type { Me } from "./api/types";
import { computeSteps, needsYandexHint } from "./setup";

const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
  site: null,
};
const get = (me: Me, id: string, briefFilled: boolean | null = false) => computeSteps(me, { briefFilled }).find((s) => s.id === id)!;

describe("шаги запуска", () => {
  it("новый клиент: вход сделан, остальное нет", () => {
    expect(get(base, "login").state).toBe("done");
    expect(get(base, "site").state).toBe("todo");
    expect(get(base, "metrika").state).toBe("todo");
  });
  it("сайт и счетчик выбраны: шаги готовы", () => {
    const me = { ...base, site: { url: "https://a.ru", engine: "tilda" as const, metrika_counter_id: "1", webmaster_host_id: "h" } };
    expect(get(me, "site").state).toBe("done");
    expect(get(me, "metrika").state).toBe("done");
    expect(get(me, "webmaster").state).toBe("done");
  });
  it("ошибка подключения требует действия и не выдает шаг за готовый", () => {
    const me = { ...base, connections: [{ provider: "yandex" as const, status: "error" as const, scopes: [], updated_at: null }], site: { url: "https://a.ru", engine: "tilda" as const, metrika_counter_id: "1", webmaster_host_id: "h" } };
    expect(get(me, "metrika").state).toBe("attention");
  });
  it("бриф: нет данных, пока неизвестно (не «пусто»)", () => {
    expect(get(base, "brief", null).note).toBe("Нет данных");
  });
  it("отозванный доступ не просит «войти», а просит подключить заново", () => {
    const me = { ...base, connections: [{ provider: "yandex" as const, status: "revoked" as const, scopes: [], updated_at: null }] };
    expect(get(me, "metrika").state).toBe("attention");
    expect(get(me, "metrika").note).toContain("отозван");
  });
  it("шаги, о которых сервер не сообщает, не считаются ни сделанными, ни оставшимися", () => {
    expect(get(base, "access").state).toBe("unknown");
    expect(get(base, "brief", null).state).toBe("unknown");
  });
  it("вход по почте: шаг входа готов, в заметке почта, а не логин Яндекса", () => {
    const me: Me = { ...base, user: { ...base.user, yandex_login: null, email: "ivan@example.ru", yandex_linked: false }, connections: [] };
    const step = get(me, "login");
    expect(step.state).toBe("done");
    expect(step.note).toBe("Вы вошли как ivan@example.ru");
    expect(step.title).toBe("Вход по почте");
    expect(get(me, "metrika").state).toBe("todo");
  });
  it("нет ни логина, ни почты: показываем имя, не «null»", () => {
    const me: Me = { ...base, user: { ...base.user, yandex_login: null, email: null, yandex_linked: false } };
    expect(get(me, "login").note).toBe("Вы вошли как Иван Петров");
  });
  it("строку про Яндекс ID получает только вошедший без привязки и без подключения", () => {
    const emailUser: Me = { ...base, user: { ...base.user, yandex_login: null, email: "a@b.ru", yandex_linked: false }, connections: [] };
    expect(needsYandexHint(emailUser)).toBe(true);
    expect(needsYandexHint(base)).toBe(false);
    expect(needsYandexHint({ ...emailUser, connections: base.connections })).toBe(false);
  });
});

describe("шаги запуска: пропущенное клиентом (Issue #437)", () => {
  const skipped = new Set(["metrika", "webmaster"]);
  const steps = (me: Me, briefFilled: boolean | null = false) => computeSteps(me, { briefFilled, skipped });
  it("пропущенное не «не сделано», а «пропущено, можно подключить позже»", () => {
    const m = steps(base).find((s) => s.id === "metrika")!;
    expect(m.state).toBe("skipped");
    expect(m.note).toMatch(/можно подключить позже/);
    expect(steps(base).filter((s) => s.state === "todo").map((s) => s.id)).toEqual(["site", "brief"]);
  });
  it("порядок любой: бриф и сайт не зависят от подключений и не блокируются пропуском", () => {
    const all = steps(base, false);
    expect(all.find((s) => s.id === "brief")!.state).toBe("todo");
    expect(all.find((s) => s.id === "site")!.state).toBe("todo");
  });
  it("подключенное остается подключенным, проблемное не прячется за пропуском", () => {
    const connected = { ...base, site: { url: "https://a.ru", engine: "tilda" as const, metrika_counter_id: "1", webmaster_host_id: null } };
    expect(steps(connected).find((s) => s.id === "metrika")!.state).toBe("done");
    const bad = { ...base, connections: [{ provider: "yandex" as const, status: "action_required" as const, scopes: [], updated_at: null }] };
    expect(steps(bad).find((s) => s.id === "metrika")!.state).toBe("attention");
  });
  it("без пометок поведение прежнее", () => {
    expect(computeSteps(base, { briefFilled: false }).find((s) => s.id === "metrika")!.state).toBe("todo");
  });
});
