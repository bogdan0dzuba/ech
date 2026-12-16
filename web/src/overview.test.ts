import { describe, expect, it } from "vitest";
import type { ArticleSummary, PublishTarget } from "./api/types";
import { type ArticlesLoad, blockedArticles, headline, needFromYou } from "./overview";
import type { SetupStep } from "./setup";

// Issue #568: «Обзор» не говорит «все в порядке», когда утвержденная статья никуда не выйдет, и просит одно главное действие.

const st = (id: SetupStep["id"], state: SetupStep["state"], optional = false): SetupStep => ({ id, title: `Шаг ${id}`, state, optional, note: `заметка ${id}` });
const art = (status: ArticleSummary["status"], publish_target?: PublishTarget | null): ArticleSummary => ({ id: status, slug: status, title: status, status, publish_at: null, updated_at: "2026-12-16T00:00:00Z", publish_target });
const ready = (...a: ArticleSummary[]): ArticlesLoad => ({ status: "ready", data: a });
const noAccess: PublishTarget = { ready: false, kind: "wordpress", reason: "no_access" };
const okTarget: PublishTarget = { ready: true, kind: "wordpress", reason: null };
const allDone = [st("login", "done"), st("site", "done"), st("metrika", "done", true), st("access", "done"), st("brief", "done")];

describe("блок «Нужно от вас»", () => {
  it("утвержденная статья без доступа важнее всего: и шагов по желанию, и статей на решении", () => {
    const steps = [st("site", "done"), st("metrika", "todo", true), st("access", "todo"), st("brief", "done")];
    const need = needFromYou(steps, ready(art("approved", noAccess), art("in_review")), false);
    expect(need).toMatchObject({ kind: "blocked", title: "1 утвержденная статья не выйдет", link: "/connect?step=access", linkText: "Подключить доступ к сайту" });
  });
  it("блог: ведет на шаг доступа с текстом про блог; движок не определен: на шаг «Сайт»", () => {
    const blog = needFromYou(allDone, ready(art("scheduled", { ready: false, kind: "blog", reason: "no_access" })), false);
    expect(blog).toMatchObject({ kind: "blocked", linkText: "Подключить блог", link: "/connect?step=access" });
    const engine = needFromYou(allDone, ready(art("approved", { ready: false, kind: "wordpress", reason: "engine_unknown" }), art("approved", noAccess)), false);
    expect(engine).toMatchObject({ title: "2 утвержденные статьи не выйдут", link: "/connect?step=site" });
  });
  it("нет данных о площадке (старый ответ) и рабочая площадка: статья не считается стоящей", () => {
    expect(blockedArticles(ready(art("approved"), art("approved", okTarget), art("approved", null)))).toHaveLength(0);
    expect(blockedArticles(ready(art("published", noAccess), art("in_review", noAccess)))).toHaveLength(0);
  });
  it("порядок: нужно действие (обязательное раньше) > обязательный «не сделано» > статьи на решении > обязательный без данных > по желанию", () => {
    const optBad = st("metrika", "attention", true);
    const reqBad = st("access", "attention");
    expect(needFromYou([optBad, reqBad], ready(), false)).toMatchObject({ stepId: "access", required: true });
    expect(needFromYou([st("metrika", "todo", true), optBad, st("brief", "todo")], ready(), false)).toMatchObject({ stepId: "metrika", required: false });
    expect(needFromYou([st("metrika", "todo", true), st("brief", "todo")], ready(art("in_review")), false)).toMatchObject({ stepId: "brief", required: true });
    expect(needFromYou([st("metrika", "todo", true), st("access", "unknown")], ready(art("in_review"), art("in_review")), false)).toMatchObject({ kind: "review", title: "2 статьи ждут вашего решения" });
    expect(needFromYou([st("metrika", "todo", true), st("access", "unknown")], ready(), false)).toMatchObject({ stepId: "access" });
    expect(needFromYou([st("metrika", "todo", true), st("access", "done")], ready(), false)).toMatchObject({ stepId: "metrika", required: false });
  });
  it("все сделано и статьи в порядке: блока нет; пока грузятся статьи или бриф, решения нет", () => {
    expect(needFromYou(allDone, ready(art("approved", okTarget)), false)).toBeNull();
    expect(needFromYou(allDone, { status: "loading" }, false)).toBe("loading");
    expect(needFromYou(allDone, ready(), true)).toBe("loading");
  });
  it("сбой загрузки статей не прячет обязательный шаг", () => {
    expect(needFromYou([st("access", "todo")], { status: "failed" }, false)).toMatchObject({ stepId: "access" });
  });
});

describe("шапка «Обзора»", () => {
  it("«все пройдены» только когда известно: шаги сделаны и статьи загружены без стоящих", () => {
    expect(headline(allDone, ready(), false)).toBe("Все обязательные шаги запуска пройдены.");
    expect(headline(allDone, ready(art("approved", noAccess)), false)).toBe("Утвержденные статьи не выходят: 1.");
    expect(headline(allDone, { status: "failed" }, false)).toBe("Нет данных о статьях.");
    expect(headline(allDone, { status: "loading" }, false)).toBe("Загружаем…");
  });
  it("оставшиеся и без данных называются по имени; по желанию не считаются", () => {
    const steps = [st("site", "done"), st("metrika", "todo", true), st("access", "unknown"), st("brief", "todo")];
    expect(headline(steps, ready(), false)).toBe("Осталось шагов до запуска: 1 (Шаг brief). Нет данных: Шаг access.");
    // пока ответы идут, «нет данных» не пишем
    expect(headline(steps, ready(), true)).toBe("Осталось шагов до запуска: 1 (Шаг brief).");
    expect(headline([st("access", "unknown")], ready(), true)).toBe("Загружаем…");
  });
});
