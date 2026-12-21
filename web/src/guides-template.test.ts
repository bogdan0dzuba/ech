// @vitest-environment node
import { describe, expect, it } from "vitest";
import { fillGuide, GUIDE_VARS, guideContext, domainOf, substituted } from "./guides-template";
import { getGuide, guideIds } from "./guides-data";

const site = { url: "https://www.Company.ru/about", engine: "wordpress" as const };

describe("подстановка данных клиента в инструкции", () => {
  it("подставляет домен, адрес, номер счетчика и производные ссылки", () => {
    const ctx = guideContext(site, "12345678");
    expect(ctx).toMatchObject({
      domain: "company.ru",
      site_url: "https://company.ru",
      blog_host: "blog.company.ru",
      debug_url: "https://company.ru/?_ym_debug=2",
      counter_id: "12345678",
      counter_url: "https://metrika.yandex.ru/dashboard?id=12345678",
      engine: "wordpress",
    });
    expect(fillGuide("Сайт {{domain}}, счетчик {{counter_id}}, блог {{blog_host|x}}.", ctx)).toBe("Сайт company.ru, счетчик 12345678, блог blog.company.ru.");
  });
  it("нет данных: запасной текст или пусто, ничего не выдумывается", () => {
    const ctx = guideContext(null, null);
    expect(ctx).toEqual({});
    expect(fillGuide("Адрес {{domain|ваш сайт}}, № {{counter_id}}.", ctx)).toBe("Адрес ваш сайт, № .");
  });
  it("в текст попадают только проверенные значения", () => {
    expect(guideContext({ url: "https://evil.ru/\"><script>", engine: "wordpress" }, "1; DROP").counter_id).toBeUndefined();
    expect(guideContext({ url: "javascript:alert(1)", engine: "wordpress" }, null).domain).toBeUndefined();
    expect(guideContext({ url: "not a host", engine: "wordpress" }, null).domain).toBeUndefined();
    expect(guideContext({ url: "https://a.ru", engine: "other" }, null).engine).toBeUndefined();
    expect(guideContext({ url: "https://a.ru", engine: "unknown" }, null).engine).toBeUndefined();
    expect(domainOf("https://xn--80aswg.xn--p1ai")).toBe("xn--80aswg.xn--p1ai");
    expect(domainOf("localhost")).toBeNull();
    expect(domainOf("http://10.0.0.1")).toBeNull();
  });
  it("значение с разметкой не превращается в конструкцию подстановки", () => {
    expect(fillGuide("{{domain}}", { domain: "{{counter_id}}" })).toBe("{{counter_id}}");
    expect(fillGuide("{{unknown_name|запас}} {{__proto__|p}} {{constructor|c}}", {})).toBe("запас p c");
  });
  it("блоки если, иначе, не, равно", () => {
    const t = "до\n[[если counter_id]]\nесть\n[[иначе]]\nнет\n[[/если]]\n[[если !engine]]\nбез движка\n[[/если]]\n[[если engine=tilda]]\nТильда\n[[/если]]\nпосле";
    expect(fillGuide(t, { counter_id: "1", engine: "tilda" })).toBe("до\nесть\nТильда\nпосле");
    expect(fillGuide(t, {})).toBe("до\nнет\nбез движка\nпосле");
    expect(fillGuide(t, { engine: "wordpress" })).toBe("до\nнет\nпосле");
  });
  it("ошибка в разметке не прячет шаги: блок не закрыт, вложен или лишний конец", () => {
    for (const bad of [
      "шаг 1\n[[если domain]]\nшаг 2\nшаг 3",
      "шаг 1\n[[если domain]]\nшаг 2\n[[иначе]]\n[[если engine]]\nшаг 3\n[[/если]]\n[[/если]]",
      "шаг 1\n[[/если]]\nшаг 2\nшаг 3",
    ]) {
      const out = fillGuide(bad, {});
      expect(out, bad).toContain("шаг 1");
      expect(out, bad).toContain("шаг 3");
      expect(out, bad).not.toMatch(/\[\[/);
    }
  });
  it("строка о подстановке показывает только то, что есть", () => {
    expect(substituted(guideContext(site, "12345678"))).toEqual(["company.ru", "счетчик № 12345678"]);
    expect(substituted({})).toEqual([]);
  });
});

describe("тексты инструкций", () => {
  const raw = (id: string) => getGuide(id)!.body;
  const FULL = guideContext({ url: "https://company.ru", engine: "wordpress" }, "12345678");
  const NONE = {};
  const ctxs = [FULL, NONE, guideContext({ url: "https://company.ru", engine: "tilda" }, null), guideContext({ url: "https://company.ru", engine: "bitrix" }, "12345678")];

  it("есть инструкция «поставить код счетчика»", () => {
    expect(guideIds()).toContain("metrika-install-code");
  });
  it("есть инструкции Google (Issue #342) с датой сверки и источниками", () => {
    for (const id of ["google-ga4-find", "google-ga4-create", "google-tag-install", "google-search-console-verify", "google-revoke-access"]) {
      const g = getGuide(id);
      expect(g, id).not.toBeNull();
      expect(g!.checked, id).toBe("2026-12-15");
      expect(g!.verifiedLive, id).toBe(false);
      expect(g!.sources.length, id).toBeGreaterThan(0);
    }
  });
  it("в тексте только известные имена, блоки закрыты, вложенности нет", () => {
    for (const id of guideIds()) {
      const text = raw(id);
      for (const m of text.matchAll(/\{\{\s*([a-z_]+)/g)) expect(GUIDE_VARS as string[], `${id}: {{${m[1]}}}`).toContain(m[1]);
      const lines = text.split("\n");
      let open = false;
      for (const l of lines) {
        if (/^\s*\[\[если\s/.test(l)) {
          expect(open, `${id}: вложенный блок`).toBe(false);
          open = true;
        } else if (/^\s*\[\[\/если\]\]\s*$/.test(l)) {
          expect(open, `${id}: лишний конец блока`).toBe(true);
          open = false;
        }
        if (/\[\[/.test(l)) expect(/^\s*\[\[(если [^\]]+|иначе|\/если)\]\]\s*$/.test(l), `${id}: конструкция не на отдельной строке: ${l}`).toBe(true);
        if (/^\s*\[\[если\s+!?([a-z_]+)/.test(l)) expect(GUIDE_VARS as string[], `${id}: ${l}`).toContain(l.match(/\[\[если\s+!?([a-z_]+)/)![1]);
      }
      expect(open, `${id}: блок не закрыт`).toBe(false);
    }
  });
  it("после подстановки не остается служебных скобок, при любых данных и без них", () => {
    for (const id of guideIds())
      for (const ctx of ctxs) {
        const out = fillGuide(raw(id), ctx);
        expect(out, id).not.toMatch(/\{\{|\}\}|\[\[|\]\]/);
        expect(out.trim().length, id).toBeGreaterThan(100);
      }
  });
  it("правила текстов: нет буквы е с двумя точками, нет слова CMS, нет входа через Google (сам Google как сервис называть можно)", () => {
    for (const id of guideIds()) {
      const g = getGuide(id)!;
      for (const text of [g.title, g.body]) {
        expect(text, id).not.toMatch(/[\u0451\u0401]/);
        expect(text, id).not.toMatch(/\bCMS\b/i);
        expect(text, id).not.toMatch(/(вход\w*|войти|войдите|авториз\w*|sign in|log in)[^.\n]{0,40}google/i);
      }
    }
  });
  it("подстановка действительно меняет текст: домен и номер видны, лишние блоки убраны", () => {
    const foreign = fillGuide(raw("foreign-account"), FULL);
    expect(foreign).toContain("№ 12345678");
    expect(foreign).toContain("company.ru");
    expect(fillGuide(raw("foreign-account"), NONE)).not.toContain("Что мы увидели");
    const install = fillGuide(raw("metrika-install-code"), FULL);
    expect(install).toContain("У вас WordPress");
    expect(install).not.toContain("У вас Тильда");
    expect(install).not.toContain("Способ зависит от движка");
    expect(fillGuide(raw("metrika-install-code"), NONE)).toContain("Способ зависит от движка");
    expect(fillGuide(raw("tilda"), FULL)).toContain("blog.company.ru");
    expect(fillGuide(raw("tilda"), NONE)).toContain("blog.ваш-сайт.ru");
    expect(fillGuide(raw("wordpress"), FULL)).toContain("https://company.ru/wp-json/");
    expect(fillGuide(raw("wordpress"), NONE)).not.toContain("wp-json");
  });
  it("ссылки внутри инструкций ведут на существующие инструкции", () => {
    const ids = guideIds();
    for (const id of ids)
      for (const m of raw(id).matchAll(/\]\(\/guides\/([a-z0-9-]+)(?:\?[^)]*)?\)/g)) expect(ids, `${id} -> ${m[1]}`).toContain(m[1]);
  });
});
