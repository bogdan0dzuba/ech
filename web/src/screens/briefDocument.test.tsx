import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { BriefPublic } from "../api/types";
import { demoCompanyProfile } from "../api/mockCompanyProfile";
import BriefDownload, { briefDocument } from "./BriefDownload";
import CompanyDraftDownload, { companyDraftDocument } from "./CompanyDraftDownload";
import { hasPrivateText, renderBriefDocument } from "./briefDocument";

const brief: BriefPublic = {
  text: "# Облачный бриф\n\ndomain: example.ru\n\nchannels: site, tg\n\n## Компания\n\nМонтаж вентиляции\n\n## Факты и ограничения\n\nГарантия 2 года\n",
  sha: "abcdef123456", full_sha: "abcdef123456".padEnd(64, "0"), findings: [], missing: [],
  ready: true, approved: false, approved_at: null, exported_sha: null, exported_at: null,
  deletion_pending: false, schema_version: 2, path: "content/private/brief-public.md",
};

afterEach(() => vi.restoreAllMocks());

describe("автономная выгрузка", () => {
  it("показывает версию, статус и факты без служебных полей", () => {
    const doc = briefDocument(brief)!;
    const html = renderBriefDocument(doc);
    expect(html).toContain("abcdef123456");
    expect(html).toContain("На проверке");
    expect(html).toContain("Гарантия 2 года");
    expect(html).toContain("@media print");
    expect(html).toContain("example.ru");
    expect(html).toContain("Telegram");
    expect(html).not.toContain("channels:");
    expect(html).not.toContain("content/private");
    expect(html).not.toMatch(/<script|<link|<img/i);
  });

  it("экранирует текст во всех позициях", () => {
    const html = renderBriefDocument({ title: "<script>", version: '"', status: "&", sections: [{ title: "<img>", entries: ["<script>alert(1)</script>"] }] });
    expect(html).toContain("&lt;script&gt;");
    expect(html).not.toContain("<script>");
    expect(html).toContain("&quot;");
  });

  it.each(["test@example.org", "+7 (999) 123-45-67", "пароль: secret123", "sk-abcdefghijklmnopqrstuv", "Иван Иванов", "https://user:pass@example.org", "https://example.org/?token=abc"])(
    "блокирует личные данные и доступы %s", (value) => {
      expect(hasPrivateText(value)).toBe(true);
      expect(briefDocument({ ...brief, text: `# Облачный бриф\n## Компания\n${value}` })).toBeNull();
    });

  it("сохраняет публичные источники и все разделы схемы", () => {
    const titles = ["Компания", "Услуги и товары", "Цены", "Опыт компании", "Разрешенные источники фактов",
      "Тематика", "Клиенты", "Регионы", "Конкуренты", "Цель", "Тон текстов", "Запретные слова и обещания", "Факты и ограничения"];
    const text = ["# Облачный бриф", "domain: example.ru", "channels: site, tg, vk, max, ok, dzen",
      ...titles.flatMap((title) => ["", "## " + title, "", title === "Разрешенные источники фактов"
        ? "https://example.org/docs?id=12" : "Инновации в вентиляции"])].join("\n");
    const doc = briefDocument({ ...brief, text })!;
    expect(doc).not.toBeNull();
    expect(doc.sections.map((s) => s.title)).toEqual(["Домен проекта", "Каналы публикации", ...titles]);
    expect(renderBriefDocument(doc)).toContain("https://example.org/docs?id=12");
    expect(hasPrivateText("Инновации и инновационные решения")).toBe(false);
    expect(hasPrivateText("В команде финн и швед")).toBe(false);
    expect(hasPrivateText("ИНН: 1234567890")).toBe(true);
    expect(briefDocument({ ...brief, text: text.replace("example.ru", "user@example.ru") })).toBeNull();
    expect(briefDocument({ ...brief, text: text.replace("site, tg", "site, unknown") })).toBeNull();
  });

  it("блокирует непроверенный сервером бриф и удаление", () => {
    expect(briefDocument({ ...brief, ready: false })).toBeNull();
    expect(briefDocument({ ...brief, deletion_pending: true })).toBeNull();
    expect(briefDocument({ ...brief, findings: [{ field: "company", kind: "секрет" }] })).toBeNull();
    expect(briefDocument({ ...brief, text: "# Облачный бриф\n## Контакт\nИмя" })).toBeNull();
  });

  it("выгружает сохраненный черновик с вопросами до подтверждения", () => {
    const profile = demoCompanyProfile("ready");
    const doc = companyDraftDocument(profile)!;
    expect(doc.status).toBe("Ожидает подтверждения");
    expect(doc.sections.some((s) => s.title === "Вопросы и ответы")).toBe(true);
    expect(companyDraftDocument({ ...profile, saved_at: null })).toBeNull();
    const privateField = { ...profile.fields[0], id: "contact_email" };
    const safe = companyDraftDocument({ ...profile, fields: [...profile.fields, privateField] })!;
    expect(safe.sections.filter((s) => s.title === "Чем занимается компания")).toHaveLength(1);
    const field = profile.fields[0];
    expect(companyDraftDocument({ ...profile, fields: [{ ...field, items: [{ ...field.items[0], text: "test@example.org" }] }] })).toBeNull();
  });

  it("отделяет ответы от предложений и не раскрывает спорные цены", () => {
    const profile = demoCompanyProfile("price_conflict");
    const field = profile.fields.find((f) => f.id === "price_note")!;
    const disputed = field.items.find((i) => i.status === "needs_input")!;
    const doc = companyDraftDocument(profile)!;
    const html = renderBriefDocument(doc);
    expect(html).toContain("Что уточнить");
    expect(html).not.toContain(disputed.text);
    expect(html).toContain("Вариант:");
    expect(html).toContain("Предложено системой:");
  });

  it("не скачивает несохраненный черновик и сообщает об ошибке скачивания", () => {
    const { rerender } = render(<CompanyDraftDownload profile={demoCompanyProfile("ready")} disabled />);
    expect((screen.getByRole("button") as HTMLButtonElement).disabled).toBe(true);
    rerender(<BriefDownload brief={brief} />);
    const original = URL.createObjectURL;
    URL.createObjectURL = () => { throw new Error("ошибка"); };
    fireEvent.click(screen.getByRole("button"));
    expect(screen.getByRole("alert").textContent).toContain("Не удалось");
    URL.createObjectURL = original;
  });
});
