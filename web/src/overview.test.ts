// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { ArticleSummary, PublishTarget } from "./api/types";
import { type ArticlesLoad, blockedArticles, calmText, headline, needFromNext, needFromYou } from "./overview";
import type { SetupStep } from "./setup";

// Issue #568: «Обзор» не говорит «все в порядке», когда утвержденная статья никуда не выйдет, и просит одно главное действие.

const st = (id: SetupStep["id"], state: SetupStep["state"], optional = false): SetupStep => ({ id, title: `Шаг ${id}`, state, optional, note: `заметка ${id}` });
const art = (status: ArticleSummary["status"], publish_target?: PublishTarget | null): ArticleSummary => ({ id: status, slug: status, title: status, status, publish_at: null, updated_at: "2026-12-16T00:00:00Z", publish_target });
const ready = (...a: ArticleSummary[]): ArticlesLoad => ({ status: "ready", data: a });
const noAccess: PublishTarget = { ready: false, kind: "wordpress", reason: "no_access" };
const okTarget: PublishTarget = { ready: true, kind: "wordpress", reason: null };
const allDone = [st("login", "done"), st("site", "done"), st("metrika", "done", true), st("access", "done"), st("brief", "done")];

describe("шаг «Моих сайтов» на «Обзоре» (№1206, замечание 16)", () => {
  const next = (action: { to: string; label: string } | null, mine = true) => ({ status: "ready", code: "fill_company", group: mine ? "act" : "wait", mine, step: { text: "Не заполнены сведения о компании", action } }) as Parameters<typeof needFromNext>[0];
  it("дело с кнопкой, «ничего не нужно», загрузка и нет ответа различаются", () => {
    expect(needFromNext(next({ to: "/brief", label: "Заполнить" }))).toMatchObject({ kind: "next", code: "fill_company", title: "Не заполнены сведения о компании", link: "/brief", linkText: "Заполнить" });
    expect(needFromNext(next(null))).toMatchObject({ title: "Не заполнены сведения о компании", link: "" }); // помеха без кнопки все равно помеха
    expect(needFromNext(next({ to: "/articles", label: "Открыть статьи" }, false))).toBeNull(); // дело не за сотрудником
    expect(needFromNext({ status: "loading" })).toBe("loading");
    expect(needFromNext({ status: "off" })).toBeUndefined();
    expect(calmText(next(null, false))).toBe("Сейчас от вас ничего не нужно. Не заполнены сведения о компании.");
    expect([calmText(next(null)), calmText({ status: "off" })]).toEqual([null, null]);
    const paused = next(null, false);
    if (paused.status === "ready") paused.step = { text: "Выпуск на паузе: мало страниц", title: "Статьи готовы, выпуск на паузе", note: "Проверяем раз в день." };
    expect(calmText(paused)).toBe("Статьи готовы, выпуск на паузе. Проверяем раз в день.");
  });
});

describe("блок «Нужно от вас»", () => {
  it("утвержденная статья без доступа важнее всего: и шагов по желанию, и статей на решении", () => {
    const steps = [st("site", "done"), st("metrika", "todo", true), st("access", "todo"), st("brief", "done")];
    const need = needFromYou(steps, ready(art("approved", noAccess), art("in_review")), false);
    expect(need).toMatchObject({ kind: "blocked", title: "1 готовая статья не выйдет", link: "/connect?step=access", linkText: "Подключить блог" });
  });
  it("блог: ведет на шаг доступа с текстом про блог; движок не определен: на шаг «Сайт»", () => {
    const blog = needFromYou(allDone, ready(art("scheduled", { ready: false, kind: "blog", reason: "no_access" })), false);
    expect(blog).toMatchObject({ kind: "blocked", linkText: "Подключить блог", link: "/connect?step=access" });
    const engine = needFromYou(allDone, ready(art("approved", { ready: false, kind: "wordpress", reason: "engine_unknown" }), art("approved", noAccess)), false);
    expect(engine).toMatchObject({ title: "2 готовые статьи не выйдут", link: "/connect?step=site", linkText: "Открыть шаг «Сайт»" });
    expect((engine as { note: string }).note).toMatch(/движок/);
    const changed = needFromYou(allDone, ready(art("approved", { ready: false, kind: "wordpress", reason: "engine_changed" })), false);
    expect(changed).toMatchObject({ link: "/connect?step=site", linkText: "Открыть шаг «Сайт»" });
  });
  it("сайт на адресе платформы: поддомен не советуем, на своем домене прежний текст (№1206)", () => {
    const blog = { ready: false, kind: "blog" as const, reason: "no_access" as const };
    for (const url of ["https://client.tilda.ws", "https://name.github.io"]) {
      const need = needFromYou(allDone, ready(art("approved", blog)), false, true, url);
      expect(need).toMatchObject({ linkText: "Открыть «Подключение блога»", link: "/connect?step=access" });
      expect((need as { note: string }).note).toMatch(/нет своего домена/);
    }
    for (const url of ["https://example.ru", null, undefined]) expect(needFromYou(allDone, ready(art("approved", blog)), false, true, url)).toMatchObject({ linkText: "Подключить блог" });
  });
  it("доступ действует, но для другого адреса (needs_attention): «Обновить доступ», текст про проверку, не «подключить»", () => {
    const need = needFromYou(allDone, ready(art("approved", { ready: false, kind: "wordpress", reason: "needs_attention" })), false);
    expect(need).toMatchObject({ linkText: "Открыть «Подключение блога»", link: "/connect?step=access" });
    expect((need as { note: string }).note).toMatch(/Подключение блога не работает/);
  });
  it("нет данных о площадке (старый ответ) и рабочая площадка: статья не считается стоящей", () => {
    expect(blockedArticles(ready(art("approved"), art("approved", okTarget), art("approved", null)))).toHaveLength(0);
    expect(blockedArticles(ready(art("published", noAccess), art("in_review", noAccess)))).toHaveLength(0);
  });
  it("пропавшие числа и не указанный сайт важнее статей, которые не выйдут (Issue #903)", () => {
    const stuck = ready(art("approved", noAccess));
    expect(needFromYou([st("metrika", "attention", true), st("access", "todo")], stuck, false)).toMatchObject({ kind: "step", stepId: "metrika" });
    expect(needFromYou([st("site", "todo"), st("access", "todo")], stuck, false)).toMatchObject({ kind: "step", stepId: "site" });
    expect(needFromYou([st("site", "done"), st("search_console", "attention", true)], stuck, false)).toMatchObject({ kind: "blocked" });
  });
  it("порядок: пропавшие числа Яндекса > нужно действие > обязательный «не сделано» > статьи на решении > обязательный без данных > по желанию", () => {
    const optBad = st("metrika", "attention", true);
    const reqBad = st("access", "attention");
    expect(needFromYou([optBad, reqBad], ready(), false)).toMatchObject({ stepId: "metrika" }); // Issue #903
    expect(needFromYou([st("search_console", "attention", true), reqBad], ready(), false)).toMatchObject({ stepId: "access", required: true }); // Google по желанию вперед не лезет
    expect(needFromYou([st("metrika", "todo", true), optBad, st("brief", "todo")], ready(), false)).toMatchObject({ stepId: "metrika", required: false });
    expect(needFromYou([st("metrika", "done", true), st("webmaster", "todo", true), st("brief", "todo")], ready(art("in_review")), false)).toMatchObject({ stepId: "brief", required: true, track: "articles" });
    expect(needFromYou([st("metrika", "done", true), st("webmaster", "todo", true), st("access", "unknown")], ready(art("in_review"), art("in_review")), false)).toMatchObject({ kind: "review", title: "2 статьи ждут вашего решения" });
    expect(needFromYou([st("metrika", "done", true), st("webmaster", "todo", true), st("access", "unknown")], ready(), false)).toMatchObject({ stepId: "access" });
    expect(needFromYou([st("metrika", "done", true), st("webmaster", "todo", true), st("access", "done")], ready(), false)).toMatchObject({ stepId: "webmaster", required: false });
  });
  it("решение 926: пока не подключен ни один источник чисел, шаг аналитики раньше шагов статей; сайт раньше всего", () => {
    const steps = [st("site", "done"), st("metrika", "todo", true), st("webmaster", "todo", true), st("access", "todo"), st("brief", "todo")];
    expect(needFromYou(steps, ready(), false)).toMatchObject({ stepId: "metrika", required: false, track: "analytics" });
    // один источник подключен: числа уже идут, дальше шаги статей, остальная аналитика по желанию в конце
    const some = [st("site", "done"), st("metrika", "done", true), st("webmaster", "todo", true), st("access", "todo"), st("brief", "done")];
    expect(needFromYou(some, ready(), false)).toMatchObject({ stepId: "access", track: "articles" });
    expect(needFromYou([st("site", "todo"), st("metrika", "todo", true), st("access", "todo")], ready(), false)).toMatchObject({ stepId: "site", track: "base" });
    // пропущенная аналитика не просится раньше статей
    expect(needFromYou([st("site", "done"), st("metrika", "skipped", true), st("access", "todo")], ready(), false)).toMatchObject({ stepId: "access" });
  });
  it("пропущенный шаг публикации (доступ или блог) не «все в порядке»: действие после статей на решении, раньше шага без данных", () => {
    const steps = [st("site", "done"), st("access", "skipped"), st("brief", "unknown"), st("metrika", "done", true), st("webmaster", "todo", true)];
    expect(needFromYou(steps, ready(), false)).toMatchObject({ stepId: "access", required: true, link: "/connect?step=access" });
    expect(needFromYou(steps, ready(art("in_review")), false)).toMatchObject({ kind: "review" });
    expect(needFromYou(steps, ready(art("in_review")), false, false)).toMatchObject({ stepId: "access" });
    expect(needFromYou(allDone, ready(art("in_review")), false, false)).toBeNull();
    // пропуск по желанию (Метрика) обязательным действием не становится
    expect(needFromYou([st("access", "done"), st("metrika", "skipped", true)], ready(), false)).toBeNull();
  });
  it("шаг по желанию без данных не просится в «Нужно от вас»", () => {
    expect(needFromYou([st("access", "done"), st("metrika", "unknown", true)], ready(), false)).toBeNull();
  });
  it("пока идет ответ о доступе или блоге (pending): известное «не сделано» видно, а шага без данных нет, только «loading»", () => {
    expect(needFromYou([st("access", "unknown"), st("brief", "done")], ready(), true)).toBe("loading");
    expect(needFromYou([st("access", "unknown"), st("brief", "todo")], ready(), true)).toMatchObject({ stepId: "brief" });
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
    expect(headline(allDone, ready(art("approved", noAccess)), false)).toBe("Готовые статьи не выходят: 1.");
    expect(headline(allDone, { status: "failed" }, false)).toBe("Нет данных о статьях.");
    // Тильда: подключение к блогу еще настраиваем мы (решение 813): не «не выходят», не просим доступ
    const pending = ready(art("approved", { ready: false, kind: "tilda", reason: "server_pending" }));
    expect(headline(allDone, pending, false)).toBe("Подключение к блогу на Тильде мы еще настраиваем, от вас ничего не нужно: статей ждет 1.");
    expect(needFromYou(allDone, pending, false)).toBeNull();
    // два блока Тильды на Главной говорят про Тильду, а не про WordPress или поддомен
    const attn = needFromYou(allDone, ready(art("approved", { ready: false, kind: "tilda", reason: "needs_attention" })), false);
    expect(attn).toMatchObject({ kind: "blocked", linkText: "Открыть «Подключение блога»" });
    expect((attn as { note: string }).note).toMatch(/Тильд/);
    const conflict = needFromYou(allDone, ready(art("approved", { ready: false, kind: "tilda", reason: "place_conflict" })), false);
    expect((conflict as { note: string }).note).toMatch(/Тильд/);
    expect((conflict as { note: string }).note).not.toMatch(/выключите блог/);
    expect(headline(allDone, { status: "loading" }, false)).toBe("Загружаем…");
  });
  it("оставшиеся и без данных называются по имени; по желанию не считаются", () => {
    const steps = [st("site", "done"), st("metrika", "todo", true), st("access", "unknown"), st("brief", "todo")];
    expect(headline(steps, ready(), false)).toBe("Аналитика не подключена: Шаг metrika. Для публикации статей осталось: 1 (Шаг brief). Нет данных: Шаг access.");
    // пока ответы идут, «нет данных» не пишем
    expect(headline(steps, ready(), true)).toBe("Аналитика не подключена: Шаг metrika. Для публикации статей осталось: 1 (Шаг brief).");
    // решение 926: шаги статей не «до запуска», сайт да; подключенная аналитика в шапке не упоминается
    expect(headline([st("site", "todo"), st("brief", "todo")], ready(), false)).toBe("Осталось шагов до запуска: 1 (Шаг site). Для публикации статей осталось: 1 (Шаг brief).");
    expect(headline([st("site", "done"), st("metrika", "done", true), st("webmaster", "todo", true), st("access", "done"), st("brief", "done")], ready(), false)).toBe("Все обязательные шаги запуска пройдены.");
    expect(headline([st("access", "unknown")], ready(), true)).toBe("Загружаем…");
  });
  it("пропущенный шаг публикации: шапка не «все пройдены», а «статьи не будут выходить»", () => {
    const steps = [st("site", "done"), { ...st("access", "skipped"), title: "Подключение блога" }, st("brief", "done")];
    expect(headline(steps, ready(), false)).toBe("Статьи не будут выходить: пропущен шаг «Подключение блога».");
    expect(headline([st("access", "done"), st("metrika", "skipped", true)], ready(), false)).toBe("Все обязательные шаги запуска пройдены.");
  });
});

describe("канал «репозиторий сайта» в «Обзоре» (решение 131)", () => {
  const noRepo: PublishTarget = { ready: false, kind: "repo", reason: "no_access" };
  const pendingFmt: PublishTarget = { ready: false, kind: "repo", reason: "format_pending" };
  it("нет подключения: ведет на «Подключение блога» без слов «токен» и «репозиторий»", () => {
    const need = needFromYou(allDone, ready(art("approved", noRepo)), false);
    expect(need).toMatchObject({ kind: "blocked", link: "/connect?step=access", linkText: "Открыть «Подключение блога»" });
    expect((need as { note: string }).note).toMatch(/Блог не подключен/);
    expect((need as { note: string }).note).not.toMatch(/токен|репозитор/);
    const upd = needFromYou(allDone, ready(art("approved", { ...noRepo, reason: "needs_attention" })), false);
    expect(upd).toMatchObject({ linkText: "Открыть «Подключение блога»" });
  });
  it("формат ждет нас: от клиента ничего не нужно, а в итоге статья названа ждущей нас", () => {
    expect(blockedArticles(ready(art("approved", pendingFmt)))).toHaveLength(0);
    expect(needFromYou(allDone, ready(art("approved", pendingFmt)), false)).toBeNull();
    expect(headline(allDone, ready(art("approved", pendingFmt)), false)).toMatch(/подтверждения формата: 1\. Чего не хватает/);
  });
});

describe("две готовности (решение 926)", () => {
  it("аналитика и статьи считаются отдельно: блог не держит аналитику, аналитика не держит статьи", async () => {
    const { readiness } = await import("./setup");
    const r = readiness([st("site", "done"), st("metrika", "done", true), st("webmaster", "done", true), st("access", "todo"), st("brief", "done")]);
    expect(r.analytics.state).toBe("ready");
    expect(r.articles).toMatchObject({ state: "todo", text: "Осталось: Шаг access" });
    const r2 = readiness([st("site", "done"), st("metrika", "todo", true), st("webmaster", "skipped", true), st("access", "done"), st("brief", "done")]);
    expect(r2.analytics).toMatchObject({ state: "todo", text: "Не подключена: Шаг metrika" });
    expect(r2.articles.state).toBe("ready");
    expect(readiness([st("site", "done"), st("metrika", "done", true), st("webmaster", "todo", true), st("access", "skipped"), st("brief", "done")])).toMatchObject({
      analytics: { state: "partial", text: "Подключено: Шаг metrika. Можно добавить: Шаг webmaster" },
      articles: { state: "skipped" },
    });
    // нет сайта: обе «сначала укажите сайт»; нет ответа о доступе: «нет данных», а не «не готова»
    expect(readiness([st("site", "todo")]).analytics.text).toBe("Сначала укажите сайт");
    expect(readiness([st("site", "done"), st("access", "unknown"), st("brief", "done")]).articles.state).toBe("unknown");
    // доступ к репозиторию есть, формат за нами: «настраиваем мы», не «готова»
    expect(readiness([st("site", "done"), { ...st("access", "done"), waitingUs: true }, st("brief", "done")]).articles.state).toBe("waiting_us");
    // раздел сайта, куда статьи ставит клиент: не «готова» (приемка PR 926, Д1)
    expect(readiness([st("site", "done"), { ...st("access", "done"), manual: true }, st("brief", "done")]).articles).toMatchObject({ state: "manual", text: expect.stringMatching(/Ставите сами/) });
  });
});

describe("«Нужно от вас»: Google по желанию не просим", () => {
  it("остался только Search Console или GA4 по желанию: ничего не нужно", () => {
    const steps = [st("site", "done"), st("metrika", "done", true), st("search_console", "todo", true), st("ga4", "todo", true)];
    expect(needFromYou(steps, ready(), false)).toBeNull();
    expect(needFromYou([...steps, st("webmaster", "todo", true)], ready(), false)).toMatchObject({ stepId: "webmaster" });
  });

  it("Яндекс пропущен и из аналитики остался один Google: тоже ничего не нужно", () => {
    const steps = [st("site", "done"), st("metrika", "skipped", true), st("webmaster", "skipped", true), st("search_console", "todo", true), st("ga4", "todo", true)];
    expect(needFromYou(steps, ready(), false)).toBeNull();
  });
});
