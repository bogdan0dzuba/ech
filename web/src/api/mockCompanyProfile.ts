// Демо-ответы GET /api/company-profile и соседних для режима VITE_API_MODE=mock (решение 935, раздел 8.3 плана). Только
// демо и сквозные проверки: настоящий кабинет их не видит. Вымышленная компания ВентПром, цены и сроки вымышленные.
// Состояния: researching (идет изучение), ready (готово), unavailable (сайт недоступен), browser_site (сайт строится в
// браузере, текста в разметке нет), changes (есть предложения изменений после повторного обхода), price_conflict
// (на разных страницах разные цены: «нужно уточнить»).
import type { CompanyChange, CompanyField, CompanyItem, CompanyProfileState, CompanyQuestion, CompanySource } from "./types";

export const COMPANY_DEMO_KINDS = ["researching", "ready", "unavailable", "browser_site", "changes", "price_conflict"] as const;
export type CompanyDemoKind = (typeof COMPANY_DEMO_KINDS)[number];

const NOW = "2026-12-18T12:00:00Z";
let kind: CompanyDemoKind = "ready";
/** Какое состояние отдает демо-режим (по умолчанию «готово»). */
export function setCompanyDemoKind(next: CompanyDemoKind): void {
  kind = next;
}
export function companyDemoKind(): CompanyDemoKind {
  return kind;
}

const src = (title: string) => [{ page_title: title }];
const found = (id: string, text: string, title: string, extra: Partial<CompanyItem> = {}): CompanyItem =>
  ({ id, text, status: "found", origin: "site", sensitive: false, sources: src(title), conflict: null, ...extra });
const suggested = (id: string, text: string, title: string): CompanyItem =>
  ({ id, text, status: "suggested", origin: "system", sensitive: false, sources: src(title), conflict: null });

const QUESTIONS: CompanyQuestion[] = [
  { id: "q_goal", text: "Чего вы хотите от статей?", multiple: false, options: [
    { id: "leads", label: "Больше заявок", preselected: true }, { id: "brand", label: "Узнаваемость", preselected: false }, { id: "expert", label: "Показать экспертизу", preselected: false }] },
  { id: "q_audience", text: "Для кого вы пишете?", multiple: true, options: [
    { id: "b2b", label: "Для бизнеса", preselected: true }, { id: "b2c", label: "Для частных клиентов", preselected: false }] },
  { id: "q_tone", text: "Как писать?", multiple: false, options: [
    { id: "simple", label: "Просто и по делу", preselected: true }, { id: "formal", label: "Официально", preselected: false }] },
];

function readyFields(): CompanyField[] {
  return [
    { id: "company", required: true, collapsed: false, empty_text: null, items: [found("i1", "Монтаж и обслуживание вентиляции для складов и цехов", "О компании")] },
    { id: "services", required: true, collapsed: false, empty_text: null, items: [
      found("i2", "Монтаж приточной вентиляции", "Услуги", { priority: true }), found("i3", "Обслуживание вентиляции", "Услуги"), suggested("i4", "Расчет воздухообмена", "Услуги")] },
    { id: "regions", required: true, collapsed: false, empty_text: null, items: [found("i5", "Челябинск", "Контакты"), found("i6", "Екатеринбург", "Контакты")] },
    { id: "price_note", required: false, collapsed: false, empty_text: "Цен на сайте не нашли. Можно добавить свои.", items: [
      found("i7", "Монтаж от 7 500 руб за точку", "Цены", { sensitive: true })] },
    { id: "experience", required: false, collapsed: false, empty_text: "Не нашли на сайте", items: [found("i8", "Работаем с 2010 года", "О компании", { sensitive: true })] },
    { id: "audience", required: false, collapsed: true, empty_text: "Не нашли на сайте", items: [suggested("i9", "Владельцы складов и производств", "Главная")] },
  ];
}

function base(analysis: CompanyProfileState["analysis"], fields: CompanyField[], extra: Partial<CompanyProfileState> = {}): CompanyProfileState {
  return {
    enabled: true, analysis, fields, questions: fields.length ? QUESTIONS : [], changes_pending: 0, version: fields.length ? 3 : 0,
    saved_at: fields.length ? NOW : null, confirmed_at: null, needs_confirm: fields.length > 0, unseen: [],
    required_missing: fields.filter((f) => f.required && f.items.length === 0).map((f) => f.id), ...extra,
  };
}

export function demoCompanyProfile(k: CompanyDemoKind = kind): CompanyProfileState {
  switch (k) {
    case "researching":
      return base({ status: "running", pages_read: 7, facts: 12, finished_at: null, reason_text: null }, []);
    case "unavailable":
      return base({ status: "unavailable", pages_read: 0, facts: 0, finished_at: NOW, reason_text: "Сайт не отвечает. Проверьте адрес или заполните сведения вручную." }, [
        { id: "company", required: true, collapsed: false, empty_text: "Не нашли на сайте", items: [] },
        { id: "services", required: true, collapsed: false, empty_text: "Не нашли на сайте", items: [] },
        { id: "regions", required: true, collapsed: false, empty_text: "Не нашли на сайте", items: [] }]);
    case "browser_site":
      return base({ status: "partial", pages_read: 1, facts: 1, finished_at: NOW, reason_text: "Сайт собирается в браузере: текст страниц в исходном виде пустой, прочитано мало. Дополните сведения." }, [
        { id: "company", required: true, collapsed: false, empty_text: "Не нашли на сайте", items: [found("i1", "ВентПром: вентиляция для склада и цеха", "Главная")] },
        { id: "services", required: true, collapsed: false, empty_text: "Не нашли на сайте", items: [] },
        { id: "regions", required: true, collapsed: false, empty_text: "Не нашли на сайте", items: [] }]);
    case "price_conflict": {
      const r = readyFields();
      const price = r.find((f) => f.id === "price_note")!;
      price.items = [{ id: "i7", text: "Монтаж: цена указана по-разному", status: "needs_input", origin: "site", sensitive: true, sources: [{ page_title: "Цены" }, { page_title: "Услуги" }],
        conflict: [{ text: "Монтаж от 7 500 руб за точку", page_title: "Цены", quote: "монтаж от 7 500 руб за точку" }, { text: "Монтаж от 9 000 руб за точку", page_title: "Услуги", quote: "монтаж от 9 000 руб за точку" }] }];
      return base({ status: "done", pages_read: 14, facts: 31, finished_at: NOW, reason_text: null }, r);
    }
    case "changes":
      return base({ status: "done", pages_read: 14, facts: 31, finished_at: NOW, reason_text: null }, readyFields().map((f) => f.items.length ? { ...f, items: f.items.map((i) => ({ ...i, status: "confirmed" as const })) } : f),
        { changes_pending: 2, needs_confirm: false, confirmed_at: "2026-12-10T09:00:00Z" });
    case "ready":
    default:
      return base({ status: "done", pages_read: 14, facts: 31, finished_at: NOW, reason_text: null }, readyFields());
  }
}

export function demoCompanyChanges(k: CompanyDemoKind = kind): CompanyChange[] {
  if (k !== "changes") return [];
  return [
    { id: "c1", field: "services", action: "add", item_id: null, old_text: null, new_text: "Шумоглушение вентиляции", sources: [{ page_title: "Услуги", quote: "шумоглушение вентиляции" }] },
    { id: "c2", field: "price_note", action: "replace", item_id: "i7", old_text: "Монтаж от 7 500 руб за точку", new_text: "Монтаж от 8 000 руб за точку", sources: [{ page_title: "Цены", quote: "монтаж от 8 000 руб за точку" }] },
  ];
}

export function demoCompanySource(item: string): CompanySource | null {
  const all = demoCompanyProfile().fields.flatMap((f) => f.items);
  const it = all.find((i) => i.id === item);
  if (!it || it.sources.length === 0) return null;
  return { page_url: "https://ventprom.example/uslugi", page_title: it.sources[0].page_title, quotes: [it.text.toLowerCase()], captured_at: NOW };
}
