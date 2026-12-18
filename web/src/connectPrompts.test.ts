import { describe, expect, it } from "vitest";
import {
  agentConnectPrompt,
  CONTRACT_FILE,
  contractExample,
  defaultMethod,
  developerSpec,
  engineText,
  handoffHash,
  handoffLink,
  parseHandoffHash,
  probeFile,
  selfSteps,
  type ConnectContext,
} from "./connectPrompts";

const CAB = "https://app.echo-ai.tech/connect";
// Лида: первый реальный пример (статический сайт, блог в разделе /blog/, репозиторий на GitHub)
const LIDA: ConnectContext = { siteUrl: "https://lida-ai.ru", blogUrl: "https://lida-ai.ru/blog/", engine: "static", generator: null, method: "github_app", cabinetUrl: CAB };
const UNKNOWN: ConnectContext = { siteUrl: "https://shop.example.ru/", blogUrl: "https://shop.example.ru/stati", engine: "unknown", generator: null, method: "section", cabinetUrl: CAB };
const WP: ConnectContext = { siteUrl: "https://wp.example.ru", blogUrl: null, engine: "wordpress", generator: null, method: null, cabinetUrl: CAB };

// слова, которых в задании быть не должно: просьба прислать секрет
const ASKS_SECRET = /пришли (пароль|токен|ключ)|отправь (пароль|токен|ключ)|дай (пароль|токен|ключ)|логин и пароль/i;

describe("задание ИИ-агенту на подключение", () => {
  it("это разовое подключение, а не публикация каждой статьи", () => {
    for (const c of [LIDA, UNKNOWN, WP]) {
      const t = agentConnectPrompt(c);
      expect(t.split("\n")[0]).toMatch(/^Задание: один раз подключить сайт https:\/\/\S+ к автоматической публикации статей Echo AI$/);
      expect(t).toContain("Статьи по одной публиковать не нужно");
      // прежнее задание просило ставить каждую утвержденную статью и вставлять адрес в кабинет
      expect(t).not.toMatch(/каждую утвержденную статью/);
      expect(t).not.toContain("Публикация статьи»");
    }
  });

  it("содержит адрес, движок, задачу, порядок, ограничения, критерии успеха и проверку", () => {
    const t = agentConnectPrompt(LIDA);
    expect(t).toContain("- сайт: https://lida-ai.ru");
    expect(t).toContain("- раздел статей: https://lida-ai.ru/blog/");
    expect(t).toContain("- движок: статический сайт, собирается из файлов");
    expect(t).toContain("- рекомендованный способ: репозиторий сайта на GitHub через приложение Echo AI");
    expect(t).toContain(`- кабинет Echo AI, экран подключения: ${CAB}`);
    expect(t).toContain("Часть 1. Изучи сайт и выбери способ");
    expect(t).toContain("Чего у тебя нет и быть не должно:");
    expect(t).toContain("Нельзя:");
    expect(t).toContain("Критерии успеха (все сразу):");
    expect(t).toContain("Проверь совместимость без настоящей статьи");
    expect(t).toContain('"echo_ai_connect": 1');
    expect(t).toContain(CONTRACT_FILE);
    expect(t).toContain("например https://lida-ai.ru/blog/primer-stati/");
  });

  it("секреты: агент их не получает и не просит, шаги со входом делает владелец", () => {
    for (const c of [LIDA, UNKNOWN, WP]) {
      const t = agentConnectPrompt(c);
      expect(t).toContain("Ты их не получаешь, не просишь, не создаешь и не принимаешь");
      expect(t).not.toMatch(ASKS_SECRET);
      expect(t).not.toMatch(/Personal access token|Fine-grained|classic token|Generate new token/i);
    }
    expect(agentConnectPrompt(LIDA)).toContain("«Подключить автоматически»");
  });

  it("известный способ: подробно только он; неизвестный: агент выбирает из всех", () => {
    const lida = agentConnectPrompt(LIDA);
    expect(lida).toContain("Часть 2. Если сайт собирается из файлов в репозитории на GitHub");
    expect(lida).not.toContain("Если сайт на WordPress");
    const u = agentConnectPrompt(UNKNOWN);
    expect(u).toContain("- движок: не определен, определи сам");
    expect(u).toContain("- рекомендованный способ: не выбран, выбери сам по части 1");
    expect(u).toContain("Часть 2. Если сайт собирается из файлов");
    expect(u).toContain("Часть 3. Если сайт на WordPress");
    expect(u).toContain("Часть 4. Если подходящего канала нет: блог на поддомене от Echo AI");
    expect(u).toContain("blog.shop.example.ru");
    const w = agentConnectPrompt(WP);
    expect(w).toContain("Часть 2. Если сайт на WordPress");
    expect(w).toContain("curl -s https://wp.example.ru/wp-json/");
    expect(w).not.toContain("Если сайт собирается из файлов");
  });

  it("договор канала совпадает с repo_format: кавычки, тело HTML, без .mdx, H1 из заголовка", () => {
    const t = agentConnectPrompt(LIDA);
    expect(t).toContain("каждое значение строкой в двойных кавычках");
    expect(t).toContain("Тело статьи: HTML без пустых строк");
    expect(t).toContain("Файлы .mdx не поддерживаются");
    expect(t).toContain("Заголовка H1 в теле нет");
    expect(t).toContain("Пуш в ветки echo/* сайт выкладывать не должен");
  });
});

describe("пробный файл и образец договора", () => {
  it("пробный файл: шапка в кавычках с экранированием, тело без пустых строк после шапки", () => {
    const f = probeFile();
    const [, head, body] = f.split("---");
    expect(head).toContain('title: "Проверка Echo AI: заголовок с \\"кавычками\\" и двоеточием"');
    expect(head).toContain('pubDate: "2026-01-15"');
    expect(body.trim()).not.toContain("\n");
    expect(body).toContain("<table>");
  });

  it("образец договора разбирается как JSON и проходит правила формата", () => {
    const j = JSON.parse(contractExample(LIDA));
    expect(j.echo_ai).toBe(1);
    expect(j.format.generator).toBe("astro");
    expect(["{slug}.md", "{slug}/index.md"]).toContain(j.format.file);
    expect(j.format.url).toBe("https://lida-ai.ru/blog/{slug}/");
    expect(j.format.url.split("{slug}").length).toBe(2);
    expect(Object.keys(j.format.fields)).toContain("title");
    expect(Object.keys(j.format).sort()).toEqual(["body", "date_format", "dir", "fields", "file", "generator", "static", "url"]);
  });
});

describe("ТЗ разработчику", () => {
  it("разделы ТЗ, договор канала, приемка, без секретов", () => {
    const t = developerSpec(LIDA);
    expect(t.split("\n")[0]).toBe("Техническое задание: подключить сайт https://lida-ai.ru к автоматической публикации статей Echo AI");
    for (const h of ["1. Цель", "2. Исходные данные", "3. Выбор способа", "4. Канал «репозиторий сайта»", "6. Ограничения и безопасность", "7. Приемка", "8. Что передать владельцу"]) expect(t).toContain(h);
    expect(t).not.toContain("5. WordPress");
    expect(t).toContain("Checks и Commit statuses на чтение, без Workflows");
    expect(t).not.toMatch(ASKS_SECRET);
    const w = developerSpec(WP);
    expect(w).toContain("5. WordPress");
    expect(w).not.toContain("4. Канал");
  });
});

describe("шаги для человека и выбор способа", () => {
  it("не больше 5 шагов, без технических слов у способа по умолчанию", () => {
    for (const m of ["github_app", "wordpress", "tilda", "subdomain", "section", null] as const) {
      const s = selfSteps({ ...LIDA, method: m });
      expect(s.length).toBeGreaterThan(0);
      expect(s.length).toBeLessThanOrEqual(5);
      expect(s.at(-1)).toMatch(/Проверить подключение|разработчика»/);
    }
    expect(selfSteps({ ...UNKNOWN, method: null }).join(" ")).not.toMatch(/Astro|YAML|CNAME|репозитори/);
  });

  it("способ по движку и подпись движка", () => {
    expect(defaultMethod("static")).toBe("github_app");
    expect(defaultMethod("wordpress")).toBe("wordpress");
    expect(defaultMethod("unknown")).toBeNull();
    expect(engineText("static", "astro")).toBe("статический сайт, похоже на Astro, собирается из файлов");
    expect(engineText("other", null)).toBeNull();
    expect(engineText("unknown", "hugo")).toBe("похоже на Hugo");
  });
});

describe("ссылка на задание", () => {
  it("туда и обратно: только адрес, раздел, движок, способ", () => {
    const link = handoffLink("https://app.echo-ai.tech/", LIDA, "dev");
    expect(link.startsWith("https://app.echo-ai.tech/handoff#v=1&for=dev&site=")).toBe(true);
    const back = parseHandoffHash(link.slice(link.indexOf("#")), CAB)!;
    expect(back.kind).toBe("dev");
    expect(back.ctx).toEqual({ ...LIDA, blogUrl: "https://lida-ai.ru/blog/" });
    expect(developerSpec(back.ctx)).toBe(developerSpec(LIDA));
    // в ссылке нет ничего, кроме перечисленного
    expect([...new URLSearchParams(handoffHash(LIDA, "agent")).keys()].sort()).toEqual(["engine", "for", "m", "site", "v", "blog"].sort());
  });

  it("чужие и испорченные значения не принимаются", () => {
    const ok = new URLSearchParams(handoffHash(LIDA, "dev"));
    const bad = (k: string, v: string | null) => {
      const p = new URLSearchParams(ok);
      if (v === null) p.delete(k);
      else p.set(k, v);
      return parseHandoffHash(p.toString(), CAB);
    };
    expect(parseHandoffHash(ok.toString(), CAB)).not.toBeNull();
    expect(bad("v", "2")).toBeNull();
    expect(bad("for", "admin")).toBeNull();
    expect(bad("site", null)).toBeNull();
    expect(bad("site", "http://lida-ai.ru")).toBeNull();
    expect(bad("site", "javascript:alert(1)")).toBeNull();
    expect(bad("site", "https://user:pw@lida-ai.ru")).toBeNull();
    expect(bad("site", "https://lida-ai.ru:8443")).toBeNull();
    expect(bad("blog", "https://evil.example/blog/")).toBeNull();
    expect(bad("blog", "https://lida-ai.ru.evil.example/blog/")).toBeNull();
    expect(bad("blog", "https://blog.lida-ai.ru/")?.ctx.blogUrl).toBe("https://blog.lida-ai.ru");
    expect(bad("engine", "joomla")).toBeNull();
    expect(bad("m", "ftp")).toBeNull();
    expect(bad("gen", "<script>")).toBeNull();
    expect(parseHandoffHash("", CAB)).toBeNull();
  });
});
