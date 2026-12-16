import { describe, expect, it } from "vitest";
import type { BlogView, WebmasterStatus } from "./api/types";
import { blogAiTask, guideRecords, rowHint, rowState, shortName, webmasterAiTask, zoneFor } from "./dnsGuide";

const TOKEN = "0123456789abcdef0123456789abcdef";
const A = { type: "A", name: "blog.lida-ai.ru", value: "159.194.252.11" };
const TXT = { type: "TXT", name: "_echo-blog.blog.lida-ai.ru", value: "echo-blog-verify=" + TOKEN };
const CNAME = { type: "CNAME", name: "blog.lida-ai.ru", value: TOKEN + ".b.echo-ai.tech." };

type V = Pick<BlogView, "ownership" | "dns">;
const v = (over: { verified?: boolean; method?: "txt" | "cname" | null; status?: "ok" | "problem" | null; problems?: string[]; checked?: boolean } = {}): V => ({
  ownership: { verified: over.verified ?? false, verified_at: over.verified ? "2026-12-16T10:00:00Z" : null, method: over.method ?? null },
  dns: { status: over.status ?? null, problems: over.problems ?? [], checked_at: over.checked === false ? null : "2026-12-16T10:00:00Z" },
});

describe("имя записи: короткое и полное", () => {
  it("зона из пробы точнее домена сайта; без нее домен сайта без www", () => {
    expect(zoneFor("blog.shop.example.ru", "example.ru", "https://shop.example.ru")).toBe("example.ru");
    expect(zoneFor("blog.lida-ai.ru", null, "https://www.lida-ai.ru/")).toBe("lida-ai.ru");
    expect(zoneFor("Blog.Lida-AI.ru.", null, "https://lida-ai.ru")).toBe("lida-ai.ru");
    // зона из пробы не от этого имени: берем домен сайта; имя вне обоих: зоны нет
    expect(zoneFor("blog.lida-ai.ru", "other.ru", "https://lida-ai.ru")).toBe("lida-ai.ru");
    expect(zoneFor("blog.other.ru", null, "https://lida-ai.ru")).toBeNull();
    expect(zoneFor(null, "a.ru", "https://a.ru")).toBeNull();
  });

  it("короткое имя без зоны; сама зона это @; чужое имя без короткого", () => {
    expect(shortName("blog.lida-ai.ru", "lida-ai.ru")).toBe("blog");
    expect(shortName("_echo-blog.blog.lida-ai.ru", "lida-ai.ru")).toBe("_echo-blog.blog");
    expect(shortName("lida-ai.ru.", "lida-ai.ru")).toBe("@");
    expect(shortName("blog.xlida-ai.ru", "lida-ai.ru")).toBeNull(); // граница по точке
    expect(shortName("blog.lida-ai.ru", null)).toBeNull();
  });
});

describe("состояние каждой записи", () => {
  it("до проверки: «еще не проверяли»; проверка без ответа: «нет данных», не «не найдена»", () => {
    for (const k of ["a", "txt", "cname"] as const) expect(rowState(v({ checked: false }), k)).toBe("unchecked");
    for (const k of ["a", "txt", "cname"] as const) expect(rowState(v({ status: null }), k)).toBe("no_data");
  });

  it("запись адреса: не найдена, неверное значение, мешает другая запись, найдена", () => {
    expect(rowState(v({ status: "problem", problems: ["a_missing"] }), "a")).toBe("missing");
    expect(rowState(v({ status: "problem", problems: ["a_wrong"] }), "a")).toBe("wrong");
    expect(rowState(v({ status: "problem", problems: ["aaaa_present"] }), "a")).toBe("conflict");
    expect(rowState(v({ status: "problem", problems: ["cname_present"] }), "a")).toBe("conflict");
    // замечание про сертификат не про эту строку
    expect(rowState(v({ status: "problem", problems: ["caa_blocks"] }), "a")).toBe("found");
    expect(rowState(v({ status: "ok" }), "a")).toBe("found");
  });

  it("подтверждение владения: подтверждено = найдена, иначе не найдена (сервер не отличает «нет» от «другое значение»)", () => {
    expect(rowState(v({ verified: true, method: "txt", status: "problem", problems: ["a_missing"] }), "txt")).toBe("found");
    expect(rowState(v({ verified: true, method: null, checked: false }), "txt")).toBe("found"); // старый блог
    expect(rowState(v({ status: "ok" }), "txt")).toBe("missing");
    expect(rowState(v({ verified: true, method: "cname", status: "ok" }), "txt")).toBe("missing"); // подтвержден другой записью
  });

  it("одна запись CNAME: чужая цель = неверное значение, наша неполадка не вина клиента", () => {
    expect(rowState(v({ status: "problem", problems: ["cname_present"] }), "cname")).toBe("wrong");
    expect(rowState(v({ status: "problem", problems: ["a_missing"] }), "cname")).toBe("missing");
    expect(rowState(v({ status: "problem", problems: ["a_wrong"] }), "cname")).toBe("conflict");
    expect(rowState(v({ verified: true, method: "cname", status: "problem", problems: ["cname_target_missing"] }), "cname")).toBe("found");
    expect(rowState(v({ verified: true, method: "cname", status: null }), "cname")).toBe("found");
    expect(rowState(v({ status: "ok" }), "cname")).toBe("missing"); // адрес верный, но записи с кодом нет
  });

  it("подсказка «не найдена» называет частую ошибку с доменом дважды", () => {
    const [a] = guideRecords([A], "lida-ai.ru");
    expect(rowHint("missing", a, "lida-ai.ru", [])).toContain("blog.lida-ai.ru.lida-ai.ru");
    expect(rowHint("found", a, "lida-ai.ru", [])).toBeNull();
    expect(rowHint("conflict", a, "lida-ai.ru", ["aaaa_present"])).toContain("AAAA");
  });
});

describe("задание для ИИ: блог", () => {
  const zone = "lida-ai.ru";
  const text = blogAiTask({ host: "blog.lida-ai.ru", zone, rows: guideRecords([A, TXT], zone), spare: null, provider: "Cloudflare" });

  it("домен, все записи с точными значениями, короткое и полное имя", () => {
    expect(text).toContain("blog.lida-ai.ru");
    expect(text).toContain("Тип: A");
    expect(text).toContain("Имя: blog (если панель просит полное имя: blog.lida-ai.ru)");
    expect(text).toContain("Значение: 159.194.252.11");
    expect(text).toContain("Имя: _echo-blog.blog (если панель просит полное имя: _echo-blog.blog.lida-ai.ru)");
    expect(text).toContain("Значение: echo-blog-verify=" + TOKEN);
    expect(text).toContain("в панели Cloudflare");
    expect(text).toContain("«DNS only»");
  });

  it("что не менять, как проверить, что сообщить", () => {
    expect(text).toMatch(/Нельзя:[\s\S]*серверы имен[\s\S]*почтовые записи/);
    expect(text).toContain("dig +short A blog.lida-ai.ru @1.1.1.1");
    expect(text).toContain("dig +short TXT _echo-blog.blog.lida-ai.ru @1.1.1.1");
    expect(text).toContain("dig +short AAAA blog.lida-ai.ru @1.1.1.1");
    expect(text).toContain("«Проверить запись»");
    expect(text).toContain("Отчет:");
  });

  it("пароли и ключи не просит, лишнего не содержит, без «ё»", () => {
    expect(text).toContain("не запрашивай и не передавай");
    expect(text).not.toMatch(/[\w.+-]+@[\w-]+\.[a-z]{2,}/i); // нет адресов почты
    expect(text).not.toMatch(/ё/i);
    expect(text).not.toContain("undefined");
    expect(text).not.toContain("null");
  });

  it("одна запись CNAME: запасной вариант A и TXT, другие записи у имени запрещены", () => {
    const t = blogAiTask({ host: "blog.lida-ai.ru", zone, rows: guideRecords([CNAME], zone), spare: guideRecords([A, TXT], zone), provider: null });
    expect(t).toContain("добавить одну запись");
    expect(t).toContain("Значение: " + TOKEN + ".b.echo-ai.tech.");
    expect(t).toContain("Если у этого имени нельзя добавить запись CNAME");
    expect(t).toContain("(A, AAAA, TXT, MX)");
    expect(t).toContain("dig +short CNAME blog.lida-ai.ru @1.1.1.1");
    expect(t).not.toContain("dig +short AAAA");
    expect(t).toContain("регистратор, хостинг или Cloudflare");
  });

  it("имя вне зоны: только полное имя", () => {
    const t = blogAiTask({ host: "blog.other.ru", zone: null, rows: guideRecords([{ ...A, name: "blog.other.ru" }], null), spare: null, provider: null });
    expect(t).toContain("Имя: blog.other.ru\n");
  });
});

describe("задание для ИИ: Вебмастер", () => {
  const st: Pick<WebmasterStatus, "instructions" | "host_url" | "site"> = {
    site: "https://lida-ai.ru",
    host_url: "https://lida-ai.ru",
    instructions: {
      META_TAG: { where: "в блок head главной страницы", code: '<meta name="yandex-verification" content="abc123" />' },
      HTML_FILE: { where: "в корень сайта", file_name: "yandex_abc123.html", url: "https://lida-ai.ru/yandex_abc123.html", content: "<html>Verification: abc123</html>" },
      DNS: { where: "TXT-запись домена lida-ai.ru", record_type: "TXT", value: "yandex-verification: abc123" },
    },
  };

  it("три способа: точный код, где разместить, как проверить", () => {
    const meta = webmasterAiTask(st, "META_TAG")!;
    expect(meta).toContain('<meta name="yandex-verification" content="abc123" />');
    expect(meta).toContain("curl -s https://lida-ai.ru/ | grep yandex-verification");
    const file = webmasterAiTask(st, "HTML_FILE")!;
    expect(file).toContain("yandex_abc123.html");
    expect(file).toContain("<html>Verification: abc123</html>");
    const dns = webmasterAiTask(st, "DNS")!;
    expect(dns).toContain("Значение: yandex-verification: abc123");
    expect(dns).toContain("dig +short TXT lida-ai.ru @1.1.1.1");
    expect(dns).toContain("другие записи TXT");
    for (const t of [meta, file, dns]) {
      expect(t).toContain("не запрашивай и не передавай");
      expect(t).toContain("«Я разместил, проверить»");
      expect(t).not.toMatch(/ё/i);
    }
  });

  it("нет кода от Яндекса: задания нет", () => {
    expect(webmasterAiTask({ ...st, instructions: null }, "META_TAG")).toBeNull();
    expect(webmasterAiTask({ ...st, instructions: { META_TAG: st.instructions!.META_TAG } }, "DNS")).toBeNull();
  });
});
