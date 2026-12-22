import { describe, expect, it } from "vitest";
import { normalizeSites } from "../api/client";
import type { Me, Project, SiteSummary } from "../api/types";
import { sectionFor, siteStep } from "./siteNext";
import { siteMatches } from "./siteSearch";

const project = { id: "p1", name: "Сайт", slug: "s", role: "owner", site_url: "https://example.ru", current: true } as Project;
const me = (role: Me["platform_role"], sections: string[] = []) => ({ platform_role: role, admin_sections: sections }) as unknown as Me;
const row = (code: string, next: Partial<SiteSummary["next"]> = {}) => ({ id: "p1", group: "act", next: { code, who: "me", reason: null, count: null, date: null, ...next }, services: { yandex: "on", google: "on", site: "on", telegram: "off", vk: "off" } }) as unknown as SiteSummary;

describe("следующее действие по сайту", () => {
  it("незнакомый код не показывается человеку и не дает кнопки", () => {
    expect(siteStep(row("new_code"), project, me("admin"))).toEqual({ text: "Нет данных о следующем шаге" });
    expect(siteStep(row("constructor"), project, me("admin")).action).toBeUndefined();
  });

  it("сотрудник просит доступ ссылкой, владелец сайта подключает сам", () => {
    expect(siteStep(row("ask_access"), project, me("admin")).action?.to).toBe("/connect#access-invite");
    expect(siteStep(row("ask_access", { reason: "missing" }), project, me("admin")).text).toBe("В Яндексе клиента нет этого сайта");
    expect(siteStep(row("ask_access"), project, me("client")).action?.to).toBe("/connect?step=metrika");
  });

  it("кнопка в управление есть только у того, кому открыт раздел", () => {
    expect(siteStep(row("no_package"), project, me("admin")).action).toBeUndefined();
    expect(siteStep(row("no_package"), project, me("admin", ["clients"])).action).toEqual({ label: "Открыть карточку", to: "/admin/clients/p1", account: true });
    expect(siteStep(row("publish_problem"), project, me("client")).action).toBeUndefined();
  });

  it("«Все работает» не говорит, если Google или соцсеть требует внимания", () => {
    expect(siteStep(row("ok"), project, me("admin")).text).toBe("Все работает");
    const broken = { ...row("ok"), services: { ...row("ok").services, telegram: "act" as const } };
    expect(siteStep(broken, project, me("admin"))).toEqual({ text: "Telegram: нужно действие", action: { label: "Проверить", to: "/connect#telegram" } });
  });

  it("снять паузу предлагает только тому, кто ее поставил", () => {
    expect(siteStep(row("paused"), project, me("client")).action?.to).toBe("/settings#publishing");
    expect(siteStep(row("paused", { who: "client" }), project, me("client"))).toEqual({ text: "Публикации приостановил другой владелец сайта", action: undefined });
    expect(siteStep(row("paused", { who: "team" }), project, me("admin", ["clients"])).action?.to).toBe("/admin/clients/p1");
  });

  it("участнику остается текст без кнопки", () => {
    expect(siteStep(row("pick_counter"), { ...project, role: "member" }, me("client"))).toEqual({ text: "Не выбран счетчик Метрики" });
  });

  it("число статей согласовано со словом", () => {
    expect(siteStep(row("review_articles", { count: 3 }), project, me("admin")).text).toBe("3 статьи на согласовании");
  });
});

describe("готовая статья, которая не выходит", () => {
  const stopped = (reason: string) => row("queue_stopped", { who: "team", reason });
  it("сотруднику названа причина, клиенту без внутренних слов", () => {
    expect(siteStep(stopped("limit_zero"), project, me("admin", ["clients"]))).toEqual({ text: "Дневной предел публикаций равен нулю", action: { label: "Разобрать", to: "/admin/clients/p1", account: true } });
    expect(siteStep(stopped("limit_zero"), project, me("client")).text).toBe("Публикация статьи задержалась, мы разбираемся");
    expect(siteStep(stopped("new_reason"), project, me("admin")).text).toBe("Согласованная статья не выходит");
  });
  it("остановку на сервере карточка клиента не снимает: кнопки нет", () => {
    for (const r of ["publisher_off", "restore_hold"]) expect(siteStep(stopped(r), project, me("admin", ["clients"])).action).toBeUndefined();
  });
  it("дата выхода и начало пакета названы днем", () => {
    expect(siteStep(row("scheduled", { date: "2026-12-29" }), project, me("admin")).text).toBe("Следующая статья выйдет 29.12.2026");
    expect(siteStep(row("starts", { date: "2027-01-05" }), project, me("admin")).text).toBe("Статьи начнут выходить 05.01.2027, с начала пакета");
  });
});

describe("раздел при смене сайта", () => {
  it("сохраняет раздел и отбрасывает адрес записи прежнего сайта", () => {
    expect(sectionFor("/connect", "/overview")).toBe("/connect");
    expect(sectionFor("/articles/a1", "/overview")).toBe("/articles");
    expect(sectionFor("/aircraft", "/overview")).toBe("/overview");
    for (const path of ["/", "/overview", "/sites", "/admin/clients", "/help"]) expect(sectionFor(path, "/overview")).toBe("/overview");
  });
});

describe("поиск сайта", () => {
  it("находит по вставленному адресу, домену и названию", () => {
    for (const q of ["https://www.example.ru/page", "https://example.ru", "www.example.ru", "EXAMPLE", "сайт", " "]) expect(siteMatches(project, q), q).toBe(true);
    expect(siteMatches(project, "other.ru")).toBe(false);
  });
});

describe("разбор сводки", () => {
  it("незнакомое состояние это «нет данных», строка без группы не показывается", () => {
    const raw = { id: "p1", group: "act", next: { code: "ok", who: "none" }, services: { yandex: "on", google: "strange" }, articles: { published: 2 } };
    const [site, ...rest] = normalizeSites({ sites: [raw, { ...raw, group: "other" }] });
    expect(rest).toEqual([]);
    expect(site.services).toEqual({ yandex: "on", google: "unknown", site: "unknown", telegram: "unknown", vk: "unknown" });
    expect(site.articles).toEqual({ published: 2, in_review: 0 });
    expect(() => normalizeSites({})).toThrow();
  });
});
