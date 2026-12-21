import { describe, expect, it } from "vitest";
import type { Me } from "./api/types";
import { getGuide } from "./guides-data";
import {
  HELP_EXTERNAL_HOSTS,
  TOPICS,
  attentionFor,
  buildHelpMessage,
  helpUrl,
  nextConnectUrl,
  resolveTopic,
  safeFrom,
  topicById,
  topicForLocation,
} from "./help";

const me = (over: Partial<Me> = {}): Me => ({
  user: { id: "u-secret-id", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "client-internal-id", name: "ВентПром", slug: "ventprom" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null },
  ...over,
});

describe("Темы помощи: данные", () => {
  it("идентификаторы тем уникальны, у каждой темы есть шаги, причины сбоя и следующий шаг", () => {
    const ids = TOPICS.map((t) => t.id);
    expect(new Set(ids).size).toBe(ids.length);
    for (const t of TOPICS) {
      expect(t.steps.length, t.id).toBeGreaterThan(0);
      expect(t.problems.length, t.id).toBeGreaterThan(0);
      expect(t.next.length, t.id).toBeGreaterThan(0);
      for (const p of t.problems) {
        expect(p.q.length).toBeGreaterThan(0);
        expect(p.a.length).toBeGreaterThan(0);
      }
    }
  });

  it("каждая ссылка на инструкцию ведет на существующий файл src/guides", () => {
    for (const t of TOPICS) {
      for (const l of [...t.links, ...t.problems.flatMap((p) => (p.link ? [p.link] : []))]) {
        if (l.guide) expect(getGuide(l.guide), `${t.id}: ${l.guide}`).not.toBeNull();
      }
    }
  });

  it("внешние ссылки только https и только на разрешенные сервисы, внутренние только внутри кабинета", () => {
    for (const t of TOPICS) {
      for (const l of [...t.links, ...t.problems.flatMap((p) => (p.link ? [p.link] : []))]) {
        if (l.href) {
          const u = new URL(l.href);
          expect(u.protocol, l.href).toBe("https:");
          expect(HELP_EXTERNAL_HOSTS, l.href).toContain(u.hostname);
        }
        if (l.to) expect(l.to).toMatch(/^\/(?!\/)/);
      }
      if (t.open) expect(t.open.to).toMatch(/^\/(?!\/)/);
    }
  });

  it("тексты без буквы «ё» и без технических слов из словаря замен", () => {
    const text = JSON.stringify(TOPICS);
    expect(text).not.toMatch(/ё|Ё/);
    for (const bad of [/\bDNS\b/, /\bTXT\b/, /\bCNAME\b/, /\bTTL\b/, /\bCMS\b/, /OAuth/i, /токен/i]) {
      expect(text, String(bad)).not.toMatch(bad);
    }
  });

  it("не обещаем позиции и рост", () => {
    const text = JSON.stringify(TOPICS).toLowerCase();
    expect(text).not.toMatch(/гарантир|топ-?\d|первое место|вырастет/);
  });
});

describe("Помощь по Google: советы не отнимают выданное (Issue #561, #704)", () => {
  const google = TOPICS.find((t) => t.id === "google");
  const q = (name: string) => google?.problems.find((p) => p.q === name)?.a ?? "";
  it("ресурс на другом аккаунте: сначала доступ подключенному аккаунту, замена аккаунта с оговоркой, пустой ресурс не советуем", () => {
    const a = q("В списке нет ресурса Google Analytics");
    expect(a).toContain("«Читатель»");
    expect(a).toContain("заменит текущее");
    expect(a).toContain("Ресурсы, у которых адрес сайта мы не проверили");
    expect(a).not.toMatch(/ресурс можно создать/);
  });
  it("«дал только часть прав»: подключать заново нельзя, если отнимет выданное", () => {
    expect(q("Я дал только часть прав")).toContain("перестанет работать");
  });
});

describe("Тема по адресу страницы", () => {
  it.each([
    ["/", "", "start"],
    ["/connect", "", "connect"],
    ["/connect", "?step=metrika&guided=1", "metrika"],
    ["/connect", "?step=webmaster", "webmaster"],
    ["/connect", "?step=google", "google"],
    ["/connect", "?step=access", "access"],
    ["/connect", "?step=site", "site"],
    ["/connect", "?step=done", "connect"],
    ["/connect", "?step=__proto__", "connect"],
    ["/brief", "", "brief"],
    ["/connect", "?step=company&guided=1", "brief"], // шаг мастера «О компании» (решение 935)
    ["/strategy", "", "strategy"],
    ["/articles", "", "articles"],
    ["/articles/abc", "", "articles"],
    ["/published", "", "results"],
    ["/health", "", "results"],
    ["/ai", "", "results"],
    ["/notifications", "", "notify"],
    ["/settings", "", "account"],
    ["/plan", "", "sitework"],
    ["/edit", "", "sitework"],
    ["/guides/metrika-install-code", "?counter=1", "metrika"],
    ["/guides/foreign-account", "", "yandex"],
    ["/guides/never-share", "", "access"],
    ["/guides/blog-subdomain", "", "blog"],
    ["/guides/__proto__", "", "start"],
    ["/guides/нет-такой", "", "start"],
    ["/неизвестно", "", "start"],
  ])("%s%s -> %s", (path, search, id) => {
    expect(topicForLocation(path, search)).toBe(id);
  });

  it("каждая тема из таблицы существует", () => {
    for (const id of ["start", "connect", "sitework", "site", "metrika", "webmaster", "google", "access", "brief", "strategy", "articles", "results", "notify", "account"]) {
      expect(topicById(id), id).not.toBeNull();
    }
  });
});

describe("Откуда пришли: только свой адрес", () => {
  it.each(["//evil.example/x", "https://evil.example", "javascript:alert(1)", "/\\evil.example", "evil", "", "/a\nb", "/" + "a".repeat(250)])("отбрасывает %j", (raw) => {
    expect(safeFrom(raw)).toBeNull();
  });
  it("принимает свой путь с параметрами", () => {
    expect(safeFrom("/connect?step=metrika&guided=1")).toEqual({ pathname: "/connect", search: "?step=metrika&guided=1" });
  });
  it("адрес помощи запоминает страницу и не вкладывается сам в себя", () => {
    expect(helpUrl("/connect", "?step=google")).toBe("/help?from=%2Fconnect%3Fstep%3Dgoogle");
    expect(helpUrl("/help", "?from=%2F")).toBe("/help");
  });
  it("длинный адрес с лишними параметрами сокращается до пути и шага", () => {
    expect(helpUrl("/connect", `?step=metrika&x=${"a".repeat(500)}&code=zzz`)).toBe("/help?from=%2Fconnect%3Fstep%3Dmetrika");
    expect(helpUrl("/guides/metrika-find-counter", "?counter=123")).toBe("/help?from=%2Fguides%2Fmetrika-find-counter");
  });
  it("шаг с переводом строки, пробелом или заглавными в адрес помощи не попадает", () => {
    expect(helpUrl("/connect", "?step=metrika%0AАккаунт")).toBe("/help?from=%2Fconnect");
    expect(helpUrl("/connect", "?step=Metrika")).toBe("/help?from=%2Fconnect");
    expect(helpUrl("/connect", "?step=a%20b")).toBe("/help?from=%2Fconnect");
  });
  it("явная тема важнее адреса, неизвестная тема игнорируется", () => {
    expect(resolveTopic(new URLSearchParams("topic=google&from=/brief")).topic.id).toBe("google");
    expect(resolveTopic(new URLSearchParams("topic=нет&from=/brief")).topic.id).toBe("brief");
    expect(resolveTopic(new URLSearchParams("from=//evil.example")).topic.id).toBe("start");
    expect(resolveTopic(new URLSearchParams("")).topic.id).toBe("start");
    // сайт не на WordPress: тема доступа заменяется темой блога (Issue #567); у WordPress и без сайта остается доступ
    const access = new URLSearchParams("from=/connect?step=access");
    expect(resolveTopic(access, "wordpress").topic.id).toBe("access");
    expect(resolveTopic(access, null).topic.id).toBe("access");
    for (const e of ["tilda", "bitrix", "other", "unknown"] as const) expect(resolveTopic(access, e).topic.id).toBe("blog");
    expect(resolveTopic(new URLSearchParams("topic=access"), "tilda").topic.id).toBe("blog");
    expect(resolveTopic(new URLSearchParams("topic=google"), "tilda").topic.id).toBe("google");
  });
});

describe("Готовое сообщение нам", () => {
  const topic = topicById("metrika")!;
  const from = { pathname: "/connect", search: "?step=metrika" };

  it("называет страницу, сайт, движок, проект и состояние подключений", () => {
    const m = buildHelpMessage({ me: me(), skipped: new Set(), topic, from, note: "Не вижу свой счетчик" });
    expect(m).toContain("Что не получается: Не вижу свой счетчик");
    expect(m).toContain("Где я: Яндекс Метрика (/connect?step=metrika)");
    expect(m).toContain("Сайт: https://ventprom.example");
    expect(m).toContain("Движок: WordPress");
    expect(m).toContain("Проект: ВентПром (ventprom)");
    expect(m).toContain("Аккаунт: ivan");
    expect(m).toContain("- Яндекс Метрика: Не подключено");
  });

  it("Google в сообщении назван той же меткой, что на карточке: Search Console без GA4 «Подключено», выбранное без права «Подключено частично»", () => {
    const g = { provider: "google" as const, status: "connected" as const, scopes: ["https://www.googleapis.com/auth/webmasters.readonly", "https://www.googleapis.com/auth/analytics.readonly"], updated_at: null };
    const siteOf = (ga4: string | null) => ({ url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: null, webmaster_host_id: null, gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: ga4 });
    const m = buildHelpMessage({ me: me({ google_available: true, connections: [g], site: siteOf(null) }), skipped: new Set(), topic, from });
    expect(m).toContain("- Google: Search Console и GA4: Подключено (Search Console: подключен, сайт ventprom.example. GA4: не подключен (только если счетчик уже стоит на сайте))");
    const stale = buildHelpMessage({ me: me({ google_available: true, connections: [{ ...g, scopes: ["https://www.googleapis.com/auth/webmasters.readonly"] }], site: siteOf("5") }), skipped: new Set(), topic, from });
    expect(stale).toContain("- Google: Search Console и GA4: Подключено частично (");
  });

  it("без сайта и без пояснения: нет данных, а не пустые значения", () => {
    const m = buildHelpMessage({ me: me({ site: null }), skipped: new Set(), topic, from: null });
    expect(m).toContain("Сайт: адрес не указан");
    expect(m).toContain("Движок: нет данных");
    expect(m).toContain("(опишите своими словами");
    expect(m).toContain("Где я: Яндекс Метрика (страница помощи)");
  });

  it("не содержит внутренних идентификаторов и секретов", () => {
    const m = buildHelpMessage({ me: me(), skipped: new Set(), topic, from, note: "x" });
    expect(m).not.toContain("client-internal-id");
    expect(m).not.toContain("u-secret-id");
    expect(m).not.toMatch(/token|secret|password|пароль:/i);
  });

  it("из адреса в сообщение попадает только путь и шаг", () => {
    const m = buildHelpMessage({ me: me(), skipped: new Set(), topic, from: { pathname: "/connect", search: "?step=google&google=ok&code=abc123" } });
    expect(m).toContain("(/connect?step=google)");
    expect(m).not.toContain("abc123");
  });

  it("подставные строки в шаге не попадают в сообщение, «Где я» содержит только путь и безопасный шаг", () => {
    for (const evil of ["metrika\nАккаунт: x@evil.example", "metrika Подключения: Подключено", "METRIKA", "a".repeat(21), ""]) {
      const from = safeFrom(`/connect?step=${encodeURIComponent(evil)}`);
      expect(from).not.toBeNull();
      const m = buildHelpMessage({ me: me(), skipped: new Set(), topic, from });
      const whereLine = m.split("\n").find((l) => l.startsWith("Где я:"))!;
      expect(whereLine).toBe("Где я: Яндекс Метрика (/connect)");
      expect(m.split("\n").filter((l) => l.startsWith("Аккаунт:"))).toEqual(["Аккаунт: ivan"]);
      expect(m).not.toContain("evil.example");
    }
    // и прямой разбор шага с переводом строки в строке запроса
    const m2 = buildHelpMessage({ me: me(), skipped: new Set(), topic, from: { pathname: "/connect", search: "?step=metrika%0Ax" } });
    expect(m2).toContain("Где я: Яндекс Метрика (/connect)");
  });

  it("пропущенный сервис назван пропущенным", () => {
    const m = buildHelpMessage({ me: me(), skipped: new Set(["metrika"]), topic, from });
    expect(m).toMatch(/Яндекс Метрика: Пропущено/);
  });

  it("аккаунт по почте называется почтой", () => {
    const m = buildHelpMessage({ me: me({ user: { id: "u", display_name: "И", yandex_login: null, email: "ivan@example.ru", yandex_linked: false } }), skipped: new Set(), topic, from });
    expect(m).toContain("Аккаунт: ivan@example.ru");
  });
});

describe("«Сейчас у вас»", () => {
  it("показывает только сервисы темы и только те, где нужно действие или ошибка", () => {
    const views = [
      { id: "metrika", title: "Яндекс Метрика", state: "action_required", note: "Доступ отозван" },
      { id: "webmaster", title: "Яндекс Вебмастер", state: "action_required", note: "x" },
      { id: "google", title: "Google", state: "connected", note: "" },
    ] as never;
    expect(attentionFor(topicById("metrika")!, views).map((v) => v.id)).toEqual(["metrika"]);
    expect(attentionFor(topicById("yandex")!, views).map((v) => v.id)).toEqual(["metrika", "webmaster"]);
    expect(attentionFor(topicById("google")!, views)).toEqual([]);
  });
  it("не показывает сервисы темы, которые не подключены, без данных, в процессе или загружаются", () => {
    const states = ["not_connected", "no_data", "in_progress", "skipped", "loading", "connected"];
    const views = states.map((state) => ({ id: "metrika", title: "Яндекс Метрика", state, note: "" })) as never;
    expect(attentionFor(topicById("metrika")!, views)).toEqual([]);
    expect(attentionFor(topicById("metrika")!, [{ id: "metrika", title: "М", state: "error", note: "" }] as never)).toHaveLength(1);
  });
  it("список разрешенных внешних сервисов точный: лишний хост не добавить молча", () => {
    expect([...HELP_EXTERNAL_HOSTS].sort()).toEqual(["analytics.google.com", "metrika.yandex.ru", "myaccount.google.com", "search.google.com", "webmaster.yandex.ru"]);
  });
  it("следующий шаг: первый незаконченный или общий экран", () => {
    expect(nextConnectUrl("metrika")).toBe("/connect?step=metrika&guided=1");
    expect(nextConnectUrl(null)).toBe("/connect");
  });
});
