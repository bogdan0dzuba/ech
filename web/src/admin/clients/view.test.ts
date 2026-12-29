// @vitest-environment node
import { describe, expect, it } from "vitest";
import { activityText, nextActionText, publishLabel, READY_LABEL, sourceAdvice, sourceLook, whenText } from "./view";

// 18.12.2026 12:00 по Москве = 09:00 UTC
const NOW = Date.parse("2026-12-18T09:00:00Z");

describe("даты по Москве (решение 945)", () => {
  it("сегодня, вчера и дата с временем, граница суток по Москве, а не по UTC", () => {
    expect(whenText("2026-12-18T05:42:00Z", NOW)).toBe("Сегодня, 08:42");
    expect(whenText("2026-12-17T21:30:00Z", NOW)).toBe("Сегодня, 00:30"); // по UTC это вчера
    expect(whenText("2026-12-17T08:20:00Z", NOW)).toBe("Вчера, 11:20");
    expect(whenText("2026-12-15T06:35:00Z", NOW)).toBe("15.12.2026, 09:35");
    expect(whenText(null, NOW)).toBeNull();
    expect(whenText("мусор", NOW)).toBeNull();
  });

  it("активность: не входил, входил без записанной активности, есть активность", () => {
    expect(activityText(null, null, NOW)).toBe("Еще не входил");
    expect(activityText(null, "2026-12-10T10:00:00Z", NOW)).toBe("нет данных");
    expect(activityText("2026-12-18T08:00:00Z", "2026-12-10T10:00:00Z", NOW)).toBe("Сегодня, 11:00");
  });
});

describe("следующий шаг: настройка сайта", () => {
  it("называет причину настройки, а не общий код", () => {
    expect(nextActionText({ code: "site_setup", who: "team", reason: "check_account" }).title).toBe("Подтвердите, что доступ дал клиент");
    expect(nextActionText({ code: "site_setup", who: "client", reason: null }).title).toBe("Настройка сайта ждет вас");
    expect(nextActionText({ code: "publish_action_required", who: "team", reason: "place_unknown" }).hint).toMatch(/^Выберите за клиента/);
    expect(nextActionText({ code: "publish_action_required", who: "client", reason: "place_unknown" }).hint).toMatch(/^Клиент не ответил/);
    // формат ждет клиента (#1802): не «настраиваем мы»; в проекте сотрудника за клиента подтверждает он
    expect(nextActionText({ code: "publish_action_required", who: "client", reason: "format_confirm" }).title).toBe("Клиенту нужно подтвердить формат статей");
    expect(nextActionText({ code: "publish_action_required", who: "team", reason: "format_confirm" }).title).toBe("Подтвердите формат статей");
    expect(nextActionText({ code: "publish_action_required", who: "client", reason: "format_article" }).hint).toMatch(/^Клиенту нужно опубликовать/);
    expect(nextActionText({ code: "publish_action_required", who: "team", reason: "format_article" }).hint).toMatch(/^Попросите клиента/);
    expect(nextActionText({ code: "setup_running", who: "team" }).title).toBe("Настройка сайта идет");
    // Вебмастер без данных (№1206, замечание 50): совет про поиск только там, где сайта нет в поиске
    const next = (reason: string) => nextActionText({ code: "wait_first_data", who: "team", reason }).hint;
    const advice = (state: "waiting" | "error", reason: string) => sourceAdvice("webmaster", state, { reason, fresh_visits: null, grace: false });
    for (const t of [next("wm_not_indexed"), advice("waiting", "wm_not_indexed"), advice("error", "wm_not_indexed")]) expect(t).toMatch(/не закрыт ли/);
    for (const t of [next("wm_not_loaded"), advice("waiting", "wm_not_loaded")]) expect(t).not.toMatch(/не закрыт ли/);
    expect(sourceLook("webmaster", "error", { grace: false, reason: "wm_not_indexed" })).toMatchObject({ label: "Сайта нет в поиске Яндекса", tone: "crit" });
    expect(sourceLook("webmaster", "error", { grace: true, reason: "wm_not_indexed" })).toMatchObject({ label: "Сайта нет в поиске Яндекса", tone: "warn" });
    expect(sourceLook("webmaster", "error", { grace: false, reason: "yandex_unavailable" }).label).toBe("Техническая ошибка");
  });
});

describe("готовность подключений и канал публикации", () => {
  it("различает подключенный, ручной, отключенный и неизвестный канал", () => {
    expect(READY_LABEL).toBe("Подключения готовы");
    expect(publishLabel("connected").label).toBe("Канал подключен");
    expect(publishLabel("manual").label).toBe("Публикует клиент");
    expect(publishLabel("action_required").label).toBe("Не подключена");
    expect(publishLabel("error").label).toBe("Сбой доступа");
    expect(publishLabel(null).label).toBe("Нет данных");
    expect(publishLabel("unexpected").label).toBe("Нет данных");
  });
});
