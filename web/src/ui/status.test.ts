// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { ArticleStatus, ArticleSummary, PublishTarget } from "../api/types";
import { articleBadge, articleDateCaption, formatPending, publishBlocked, publishBlockLink, publishBlockText, releaseStopText, serverPending, workBadge } from "./status";

const fmt = (iso: string) => `d(${iso})`;
const D = "2026-12-20T09:00:00Z";

describe("articleDateCaption (A-UI-01)", () => {
  it("«Выйдет» только для утвержденной и запланированной", () => {
    expect(articleDateCaption("approved", D, fmt)).toBe(`Выйдет: d(${D})`);
    expect(articleDateCaption("scheduled", D, fmt)).toBe(`Выйдет: d(${D})`);
  });
  it("опубликованная подписана фактом", () => {
    expect(articleDateCaption("published", D, fmt)).toBe(`Опубликована: d(${D})`);
  });
  it("черновик, ожидание решения, правки и сбой: только «План»", () => {
    for (const s of ["draft", "in_review", "revision_requested", "failed"] as ArticleStatus[]) {
      const t = articleDateCaption(s, D, fmt)!;
      expect(t).toBe(`План: d(${D})`);
      expect(t).not.toContain("Выйдет");
    }
  });
  it("отклоненная статья не показывает дату выхода", () => {
    expect(articleDateCaption("rejected", D, fmt)).toBeNull();
  });
  it("ждем числа сайта: вместо прошедшей даты срок ожидания, нет площадки важнее", () => {
    expect(articleDateCaption("scheduled", D, fmt, null, true)).toBe("Выйдет, когда соберем числа сайта");
    expect(articleDateCaption("scheduled", D, fmt, { ready: false, kind: "blog", reason: "no_access" }, true)).toBe("Не выйдет, пока не подключен блог");
  });
  it("выпуск стоит: дату не обещаем", () => {
    expect(articleDateCaption("approved", D, fmt, null, false, "index")).toBe("Готова, выпуск приостановлен");
    expect(articleDateCaption("approved", D, fmt, null, true, "publisher")).toBe("Готова, ждет выпуска");
    expect(articleDateCaption("approved", D, fmt, null, true, "merge")).toBe("Готова, ждет чисел сайта");
    expect(articleDateCaption("approved", D, fmt, null, false, "merge")).toBe(`Придет запросом в GitHub: d(${D})`);
    expect(articleDateCaption("published", D, fmt, null, false, "index")).toBe(`Опубликована: d(${D})`);
  });
  it("без даты подписи нет", () => {
    expect(articleDateCaption("scheduled", null, fmt)).toBeNull();
  });
});

describe("автоматическое принятие", () => {
  const item = (publish_target: PublishTarget | null, auto_accept = true) => ({ id: "a", slug: "a", title: "Статья", status: "in_review", publish_at: null, updated_at: D, publish_target, auto_accept }) as ArticleSummary;
  it("решение не нужно, но отсутствие доступа к сайту видно", () => {
    expect(workBadge(item({ ready: true, kind: "wordpress", reason: null })).label).toBe("Решение не нужно");
    expect(workBadge(item({ ready: false, kind: "wordpress", reason: "no_access" })).label).toBe("Ждет подключения блога");
    expect(workBadge(item(null, false)).label).toBe("Ждет вашего решения");
  });
});

describe("запрос на слияние (#764)", () => {
  const item = (site_state: ArticleSummary["site_state"]) => ({ id: "a", slug: "a", title: "Статья", status: "awaiting_merge", publish_at: null, updated_at: D, publish_target: null, site_state }) as ArticleSummary;
  const at = (merged: boolean | null, held = false) => workBadge(item({ kind: "awaiting", merged, pr_url: null, held })).label;
  it("бейдж не спорит с подписью рядом", () => {
    expect([at(false), at(true), at(null), at(false, true)]).toEqual(["Ждет слияния", "Ждет выкладки сайта", "Проверьте запрос", "Ждет выпуска"]);
    expect(workBadge(item(null)).label).toBe("Ждет слияния");
  });
});

describe("статья, которой некуда выйти (Issue #574)", () => {
  const none = { ready: false, kind: "wordpress" as const, reason: "no_access" as const };
  const ok = { ready: true, kind: "wordpress" as const, reason: null };
  it("без площадки вместо даты «Не выйдет», бейдж «Ждет подключения блога»", () => {
    for (const s of ["approved", "scheduled"] as ArticleStatus[]) {
      expect(articleDateCaption(s, D, fmt, none)).toBe("Не выйдет, пока не подключен блог");
      expect(articleBadge(s, none).label).toBe("Ждет подключения блога");
      expect(publishBlocked(s, none)).toBe(true);
    }
  });
  it("с площадкой или без данных о ней прежнее поведение", () => {
    expect(articleDateCaption("scheduled", D, fmt, ok)).toBe(`Выйдет: d(${D})`);
    expect(articleBadge("scheduled", ok).label).toBe("В расписании");
    for (const t of [undefined, null]) {
      expect(articleDateCaption("scheduled", D, fmt, t)).toBe(`Выйдет: d(${D})`);
      expect(publishBlocked("scheduled", t)).toBe(false);
    }
  });
  it("другим статусам площадка не мешает", () => {
    expect(articleDateCaption("published", D, fmt, none)).toBe(`Опубликована: d(${D})`);
    expect(articleBadge("in_review", none).label).toBe("Ждет вашего решения");
  });
  it("текст: у каждой причины свой и называет действие", () => {
    expect(publishBlockText(none)).toContain("Выдайте доступ WordPress");
    expect(publishBlockText({ ready: false, kind: "blog", reason: "no_access" })).toContain("блог на поддомене");
    expect(publishBlockText({ ready: false, kind: "wordpress", reason: "needs_attention" })).toContain("проверка доступа WordPress не прошла");
    expect(publishBlockText({ ready: false, kind: "blog", reason: "engine_changed" })).toContain("движок сайта изменился");
    const unknown = { ready: false, kind: "blog" as const, reason: "engine_unknown" as const };
    expect(publishBlockText(unknown)).toContain("Укажите на шаге «Сайт»");
    expect(publishBlockText(unknown)).toContain("Доступ отключать не нужно");
    expect(publishBlockText(unknown)).not.toContain("подключите блог");
    expect(publishBlockLink(unknown)).toBe("/connect?step=site");
    expect(publishBlockLink(none)).toBe("/connect?step=access");
  });
  it("адрес платформы: про поддомен говорим, что его завести нельзя, остальные причины прежние (№1206)", () => {
    const blog = { ready: false, kind: "blog" as const, reason: "no_access" as const };
    expect(publishBlockText(blog, "https://client.tilda.ws")).toMatch(/^Статья готова, но не выйдет\. .*нет своего домена/);
    expect(publishBlockText(blog, "https://example.ru")).toBe(publishBlockText(blog));
    expect(publishBlockText(none, "https://client.tilda.ws")).toBe(publishBlockText(none));
  });
});

describe("канал Тильды: статусы и подписи (Issue #807)", () => {
  const t = (reason: "place_conflict" | "engine_changed" | "needs_attention" | "place_unknown" | "server_pending") => ({ ready: false, kind: "tilda", reason }) as const;
  it("«ждет открытия страницы» известный статус, а не «вышла» и не «ждет слияния»", () => {
    expect(articleBadge("awaiting_page", null).label).toBe("Ждет открытия страницы");
  });
  it("причины блока говорят про Тильду, а не про WordPress, репозиторий или поддомен", () => {
    for (const reason of ["place_conflict", "engine_changed", "needs_attention"] as const) {
      const text = publishBlockText(t(reason));
      expect(text).toMatch(/Тильд/);
      expect(text).not.toMatch(/WordPress|поддомен/);
    }
    expect(publishBlockLink(t("engine_changed"))).toBe("/connect?step=site");
    expect(publishBlockText(t("place_unknown"))).toMatch(/блог не подключен/);
  });
  it("server_pending: ждем мы, это не блок доступа: свой бейдж и подпись, без «нет доступа»", () => {
    const target = t("server_pending");
    expect(publishBlocked("approved", target)).toBe(false);
    expect(articleBadge("approved", target).label).toBe("Ждет настройки Echo AI");
    expect(articleDateCaption("approved", "2026-12-20T00:00:00Z", () => "20 дек", target)).toMatch(/команда Echo AI настроит/);
    expect(articleDateCaption("approved", "2026-12-20T00:00:00Z", () => "20 дек", target)).not.toMatch(/доступ/);
    expect(serverPending("approved", target)).toBe(true);
    expect(serverPending("published", target)).toBe(false);
  });
  it("учетка Тильды на сервере еще не настроена: честный текст без просьбы ставить статью самим", () => {
    const text = publishBlockText(t("server_pending"));
    expect(text).toMatch(/Тильд/);
    expect(text).toMatch(/ставить статью самим не надо/);
  });
});

describe("канал «репозиторий сайта»: статусы и подписи (решение 131)", () => {
  const pending = { ready: false, kind: "repo", reason: "format_pending" } as const;
  const noAccess = { ready: false, kind: "repo", reason: "no_access" } as const;
  it("«ждет слияния» известный статус, а не сырой код", () => {
    expect(articleBadge("awaiting_merge", null).label).toBe("Ждет слияния");
  });
  it("формат не подтвержден: это не блок доступа клиента, бейдж и подпись об этом", () => {
    expect(publishBlocked("approved", pending)).toBe(false);
    expect(formatPending("approved", pending)).toBe(true);
    expect(formatPending("in_review", pending)).toBe(false);
    expect(articleBadge("scheduled", pending).label).toBe("Ждет настройки формата");
    expect(articleDateCaption("approved", D, fmt, pending)).toMatch(/после подтверждения формата/);
  });
  it("нет доступа к репозиторию: блок клиента с текстом про репозиторий и без слова «WordPress»", () => {
    expect(publishBlocked("approved", noAccess)).toBe(true);
    expect(articleBadge("approved", noAccess).label).toBe("Ждет подключения блога");
    expect(publishBlockText(noAccess)).toMatch(/репозитор/);
    expect(publishBlockText(noAccess)).not.toMatch(/WordPress/);
    expect(publishBlockText({ ...noAccess, reason: "needs_attention" })).toMatch(/перестал работать/);
    expect(publishBlockLink(noAccess)).toBe("/connect?step=access");
  });
});

describe("ответ «где выходят статьи» и площадка (решение 768)", () => {
  it("спор ответа с подключенным каналом: статья ждет, текст называет, что отключить, кнопка на шаг «Доступ»", () => {
    const blog = { ready: false, kind: "blog", reason: "place_conflict" } as const;
    const repo = { ready: false, kind: "repo", reason: "place_conflict" } as const;
    expect(publishBlocked("scheduled", blog)).toBe(true);
    expect(articleBadge("scheduled", repo).label).toBe("Ждет подключения блога");
    expect(publishBlockText(blog)).toMatch(/в разделе сайта, а блог на поддомене еще включен/);
    expect(publishBlockText(repo)).toMatch(/на поддомене, а доступ к репозиторию сайта еще подключен/);
    expect(publishBlockLink(repo)).toBe("/connect?step=access");
  });
  it("раздел сайта, куда ставит клиент: не блок доступа; без ответа: просим ответить", () => {
    const manual = { ready: false, kind: "blog", reason: "manual_section" } as const;
    expect(publishBlocked("scheduled", manual)).toBe(false);
    expect(articleBadge("scheduled", manual).label).toBe("Поставьте на сайт");
    expect(publishBlockText({ ready: false, kind: "blog", reason: "place_unknown" })).toMatch(/Откройте «Подключение блога» и нажмите главную кнопку подключения/);
  });
});

describe("releaseStopText: причина остановки из-за Google", () => {
  const text = (over: object, one = false) => releaseStopText("index", { why: "share", checking: true, needs_google: false, starts_itself: false, next_check: null, then_merge: false, ...over }, (x) => x, one);
  it("без известного дня и ручного приема о них молчит", () => {
    expect(text({}, true)).toBe("Статья готова, но ее выпуск приостановлен: по нашим проверкам Google взял в поиск мало страниц сайта. Проверяем раз в день. Ограничение действует, пока Google не возьмет больше страниц.");
  });
  it("проверка не идет: не обещаем ни дня, ни снятия", () => {
    const t = text({ checking: false, then_merge: true });
    expect(t).toMatch(/выключена.*Возобновить выпуск может владелец проекта/);
    expect(t).not.toMatch(/Проверяем|возьмет|GitHub/);
    expect(text({ checking: false, needs_google: true })).toMatch(/нет доступа к Google и выбранного сайта\.$/);
  });
  it("проверку выключил не человек: включится сама, владельца не зовем", () => {
    const t = text({ checking: false, starts_itself: true });
    expect(t).toMatch(/включится сама в ближайшие сутки, тогда решим заново\.$/);
    expect(t).not.toMatch(/выключена|владелец/);
  });
  it.each([["recent", /последних статей\. Проверяем.*больше последних статей/], ["both", /мало страниц сайта и не взял/], ["low", /мало страниц/], ["unchecked", /еще не все.*страниц в поиске достаточно/], ["stale", /нет свежей/], ["no_data", /еще не проверены/]])("%s: своя причина", (why, re) => expect(text({ why })).toMatch(re));
  it("старый ответ или незнакомая причина: прежняя общая фраза", () => {
    for (const x of [undefined, null, { why: "new", checking: true, next_check: null, then_merge: false }]) expect(releaseStopText("index", x as never, (d) => d)).toMatch(/^Новые статьи пока не выходят/);
    expect(releaseStopText("paused", null, (d) => d)).toMatch(/на паузе/);
  });
});
