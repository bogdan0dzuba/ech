import { describe, expect, it } from "vitest";
import type { PublishConnection, PublishConnectionCheck, Site, SiteProbe } from "./api/types";
import { bestMethod, blogAddress, checkNote, connectContext, effectiveEngine, hasAutoConnect, statusView } from "./blogConnect";

const site = (over: Partial<Site> = {}): Site => ({ url: "https://lida.example", engine: "unknown", metrika_counter_id: null, webmaster_host_id: null, blog_place: null, blog_url: null, ...over });
const probe = (over: Partial<SiteProbe> = {}): SiteProbe => ({
  url: "https://lida.example",
  checked_at: null,
  status: "ok",
  reason: null,
  engine: "static",
  generator: "astro",
  counters: { status: "no_data", ids: [] },
  blog: { status: "found", url: "https://lida.example/blog/", via: "link" },
  ...over,
});
const pc = (over: Partial<PublishConnection> = {}): PublishConnection => ({ state: "action_required", kind: "blog", reason: "no_access", fix: "no_access", handoff: null, handoff_at: null, blog_place: null, blog_url: null, ...over });

describe("способ и адрес блога", () => {
  it("сайт как у Лиды: движок не указан, проба узнала Astro и раздел /blog/ = приложение GitHub, адрес найден пробой", () => {
    expect(effectiveEngine(site(), probe())).toBe("static");
    expect(bestMethod(site(), probe())).toBe("github_app");
    expect(blogAddress(site(), probe())).toEqual({ url: "https://lida.example/blog/", found: true });
  });

  it("сохраненный движок важнее пробы, «не знаю» и «другое» уступают пробе", () => {
    expect(effectiveEngine(site({ engine: "wordpress" }), probe())).toBe("wordpress");
    expect(effectiveEngine(site({ engine: "other" }), probe())).toBe("static");
    // проба другого сайта не в счет
    expect(effectiveEngine(site(), probe({ url: "https://other.example" }))).toBe("unknown");
  });

  it("ответ «на поддомене» или «блога нет» ведет к блогу на поддомене при любом движке", () => {
    expect(bestMethod(site({ engine: "static", blog_place: "subdomain" }), null)).toBe("subdomain");
    expect(bestMethod(site({ engine: "wordpress", blog_place: "none" }), null)).toBe("subdomain");
  });

  it("раздел сайта на Битриксе: способа автоматически нет, подключает помощник", () => {
    const m = bestMethod(site({ engine: "bitrix", blog_place: "path", blog_url: "https://lida.example/blog/" }), null);
    expect(m).toBe("section");
    expect(hasAutoConnect(m)).toBe(false);
  });

  it("сохраненный ответ важнее найденного пробой адреса", () => {
    expect(blogAddress(site({ blog_place: "path", blog_url: "https://lida.example/news/" }), probe())).toEqual({ url: "https://lida.example/news/", found: false });
    expect(blogAddress(site({ blog_place: "subdomain" }), probe())).toBeNull();
  });

  it("контекст задания: только несекретные значения и адрес экрана подключения", () => {
    const ctx = connectContext(site(), probe(), "https://app.echo-ai.tech");
    expect(ctx).toEqual({ siteUrl: "https://lida.example", blogUrl: "https://lida.example/blog/", engine: "static", generator: "astro", method: "github_app", cabinetUrl: "https://app.echo-ai.tech/connect?step=access" });
  });
});

describe("статус", () => {
  it("«Подключено» только при connected; ручной раздел и сохраненный адрес не успех", () => {
    expect(statusView(pc({ state: "connected" })).title).toBe("Подключено, автоматическая публикация доступна");
    for (const state of ["action_required", "developer_pending", "team_pending", "manual", "error"] as const)
      expect(statusView(pc({ state, blog_place: "path", blog_url: "https://lida.example/blog/" })).title).not.toMatch(/^Подключено/);
  });

  it("пять однозначных статусов и «настраиваем мы»", () => {
    expect(statusView(pc()).title).toBe("Требуется ваше действие");
    expect(statusView(pc({ state: "developer_pending", handoff: "developer" })).title).toBe("Ожидается подключение разработчиком");
    expect(statusView(pc({ state: "developer_pending", handoff: "agent" })).title).toBe("Ожидается подключение ИИ-агентом");
    expect(statusView(pc({ state: "manual" })).title).toBe("Ручная публикация");
    expect(statusView(pc({ state: "error", kind: "repo", fix: "token_invalid" })).title).toBe("Ошибка подключения");
    expect(statusView(pc({ state: "team_pending", reason: "format_pending" })).text).toMatch(/От вас ничего не нужно/);
  });

  it("ошибка называет способ исправить", () => {
    expect(statusView(pc({ state: "error", fix: "place_conflict" })).text).toMatch(/Поменяйте ответ или отключите лишний способ/);
    expect(statusView(pc({ state: "error", fix: "engine_changed" })).text).toMatch(/сайт указан не на WordPress/);
    expect(statusView(pc({ state: "error", fix: "engine_unknown" })).text).toMatch(/Не знаем, на чем сделан сайт/);
    expect(statusView(pc({ state: "error", kind: "repo", fix: "repo_needs_action" })).text).toMatch(/подключите его заново/);
    expect(statusView(pc({ state: "action_required", fix: "dns_pending" })).text).toMatch(/Добавьте запись домена/);
  });

  it("итог проверки: частота, временный сбой, нечего проверять", () => {
    const r = (check: PublishConnectionCheck["check"], over: Partial<PublishConnection> = {}): PublishConnectionCheck => ({ ...pc(over), check });
    expect(checkNote(r({ ran: false, kind: "repo", error: "rate_limited", problem: null }))).toMatch(/раза в 10 секунд/);
    expect(checkNote(r({ ran: true, kind: "repo", error: null, problem: "network" }))).toMatch(/временной ошибкой/);
    expect(checkNote(r({ ran: false, kind: null, error: null, problem: null }))).toMatch(/проверять пока нечего/);
    expect(checkNote(r({ ran: false, kind: null, error: null, problem: null }, { state: "manual" }))).toMatch(/ставите вы/);
    expect(checkNote(r({ ran: true, kind: "repo", error: null, problem: null }, { state: "connected" }))).toMatch(/все работает/);
  });
});
