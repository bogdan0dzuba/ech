import { describe, expect, it } from "vitest";
import type { Site, SiteProbe } from "./api/types";
import { initialPathUrl, placeExamples, placeFlow, placeHint, placeSummary, publishKind, sectionAiTask } from "./blogPlace";
import { repoAiTask } from "./setupTasks";

// Решение 768: сначала ответ клиента «где выходят статьи», шаги и задание для ИИ по ответу; поддомен по умолчанию не предлагаем.

const probe = (blog: SiteProbe["blog"], url = "https://lida-ai.ru", status: SiteProbe["status"] = "ok"): SiteProbe =>
  ({ status, url, engine: "unknown", counters: { status: "not_in_html", ids: [] }, blog }) as unknown as SiteProbe;
const site = (over: Partial<Site> = {}): Site => ({ url: "https://lida-ai.ru", engine: "unknown", metrika_counter_id: null, webmaster_host_id: null, ...over });

describe("подсказка ответа по проверке сайта", () => {
  it("раздел на самом сайте: path с адресом раздела", () => {
    expect(placeHint(probe({ status: "found", url: "https://lida-ai.ru/blog", via: "link" }), "https://lida-ai.ru")).toEqual({ place: "path", url: "https://lida-ai.ru/blog/" });
    expect(placeHint(probe({ status: "found", url: "https://www.lida-ai.ru/blog/", via: "sitemap" }), "https://lida-ai.ru")).toEqual({ place: "path", url: "https://lida-ai.ru/blog/" });
  });
  it("блог на поддомене этого домена: subdomain только как сведение", () => {
    expect(placeHint(probe({ status: "subdomain_found", url: "https://blog.lida-ai.ru/", via: "subdomain" }), "https://lida-ai.ru")).toEqual({ place: "subdomain", url: "https://blog.lida-ai.ru/" });
  });
  it("проверено, блога нет: none", () => {
    expect(placeHint(probe({ status: "none", url: null, via: null }), "https://lida-ai.ru")).toEqual({ place: "none", url: null });
  });
  it("нет данных, сбой, чужой сайт, корень сайта, чужой домен, странная схема: подсказки нет", () => {
    expect(placeHint(probe({ status: "no_data", url: null, via: null }), "https://lida-ai.ru")).toBeNull();
    expect(placeHint(probe({ status: "found", url: "https://lida-ai.ru/blog/", via: "link" }, "https://lida-ai.ru", "unreachable" as SiteProbe["status"]), "https://lida-ai.ru")).toBeNull();
    expect(placeHint(probe({ status: "found", url: "https://other.ru/blog/", via: "link" }, "https://other.ru"), "https://lida-ai.ru")).toBeNull();
    expect(placeHint(probe({ status: "found", url: "https://lida-ai.ru/", via: "link" }), "https://lida-ai.ru")).toBeNull();
    expect(placeHint(probe({ status: "found", url: "https://medium.com/@lida", via: "link" }), "https://lida-ai.ru")).toBeNull();
    expect(placeHint(probe({ status: "found", url: "javascript:alert(1)", via: "link" }), "https://lida-ai.ru")).toBeNull();
    expect(placeHint(probe({ status: "found", url: null, via: "wp_json" }), "https://lida-ai.ru")).toBeNull();
    expect(placeHint(null, "https://lida-ai.ru")).toBeNull();
  });
  it("поле ввода: сохраненный адрес раздела важнее подсказки", () => {
    const hint = { place: "path" as const, url: "https://lida-ai.ru/blog/" };
    expect(initialPathUrl(site({ blog_place: "path", blog_url: "https://lida-ai.ru/articles/" }), hint)).toBe("https://lida-ai.ru/articles/");
    expect(initialPathUrl(site(), hint)).toBe("https://lida-ai.ru/blog/");
    expect(initialPathUrl(site(), null)).toBe("");
  });
  it("примеры на домене клиента", () => {
    expect(placeExamples("https://www.lida-ai.ru")).toEqual({ path: "lida-ai.ru/blog/", subdomain: "blog.lida-ai.ru" });
    expect(placeExamples(null)).toEqual({ path: "ваш-сайт.ru/blog/", subdomain: "blog.ваш-сайт.ru" });
  });
});

describe("что показывать по ответу", () => {
  it("без ответа у сайта не из репозитория: только вопрос", () => {
    for (const e of ["tilda", "bitrix", "other", "unknown"] as const) expect(placeFlow(e, null)).toBe("ask");
    expect(placeFlow("static", null)).toBe("repo");
  });
  it("раздел сайта: репозиторий у static, иначе ручная публикация", () => {
    expect(placeFlow("static", "path")).toBe("repo");
    expect(placeFlow("tilda", "path")).toBe("manual");
    expect(placeFlow("unknown", "path")).toBe("manual");
  });
  it("поддомен и «блога нет»: блог на поддомене, и у static тоже", () => {
    expect(placeFlow("tilda", "subdomain")).toBe("blog");
    expect(placeFlow("static", "none")).toBe("blog");
    expect(publishKind("static", "subdomain")).toBe("blog");
    expect(publishKind("static", "none")).toBe("blog"); // «блога нет» у сайта из репозитория: блог, не PR
    // доступ к репозиторию сохранен при другом движке: как у публикатора, репозиторий (решение 768, Б5)
    expect(publishKind("tilda", "path", true)).toBe("repo");
    expect(publishKind("unknown", null, true)).toBe("repo");
    expect(publishKind("tilda", "subdomain", true)).toBe("blog");
    expect(placeFlow("tilda", "path", true)).toBe("repo");
    expect(placeFlow("tilda", "path", false)).toBe("manual");
    expect(publishKind("static", "path")).toBe("repo");
    expect(publishKind("static", null)).toBe("repo");
    expect(publishKind("wordpress", "subdomain")).toBe("wordpress");
    expect(publishKind("tilda", "path")).toBe("blog");
  });
  it("короткий итог ответа", () => {
    expect(placeSummary(site({ blog_place: "path", blog_url: "https://lida-ai.ru/blog/" }))).toBe("в разделе вашего сайта https://lida-ai.ru/blog/");
    expect(placeSummary(site({ blog_place: "subdomain" }))).toBe("в блоге на поддомене вашего домена");
    expect(placeSummary(site())).toBeNull();
  });
});

describe("задания для ИИ подставляются по ответу", () => {
  it("раздел сайта без канала: адрес раздела, без записей домена, поддомена и паролей", () => {
    const t = sectionAiTask("https://lida-ai.ru/blog", "Другое");
    expect(t).toContain("в разделе https://lida-ai.ru/blog/ сайта\n");
    expect(t).not.toMatch(/Другое|Не знаю/); // «Другое» и «Не знаю» о сайте ничего не говорят
    expect(sectionAiTask("https://x.ru/blog/", "Тильда")).toContain("сайта (по нашим данным: Тильда)");
    expect(t).toContain("адрес страницы на этом сайте (саму страницу Echo AI не открывает)");
    expect(t).toContain("выясни сам"); // универсальное задание: как устроен сайт и где блог, агент клиента определяет сам
    expect(t).toContain("где на самом деле находится блог");
    expect(t).not.toMatch(/blog\.lida|A-запис|CNAME|TXT|DNS|159\.194/);
    expect(t).toMatch(/Паролей и доступов к сайту в этом задании нет/);
  });
  it("сайт из репозитория с разделом: задание про токен называет раздел и просит найти папку, токен в отчет не идет", () => {
    const t = repoAiTask({ repo: "owner/site", siteUrl: "https://lida-ai.ru", blogUrl: "https://lida-ai.ru/blog/" });
    expect(t).toContain("Статьи будут выходить в разделе https://lida-ai.ru/blog/");
    expect(t).toContain("Ничего в репозитории не меняй");
    expect(t).toContain("Сам токен в отчет не включай");
    expect(t).not.toMatch(/A-запис|CNAME|TXT|159\.194/);
  });
  it("без раздела задание про репозиторий прежнее", () => {
    const t = repoAiTask({ repo: null, siteUrl: "https://lida-ai.ru" });
    expect(t).not.toContain("Куда статьи");
    expect(t).toContain("Отчет: какие шаги пройдены, что не получилось и почему. Сам токен в отчет не включай.");
  });
});
