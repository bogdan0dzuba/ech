// Демо-ответы GET /api/company-profile и соседних для режима VITE_API_MODE=mock (решение 935, раздел 8.3 плана). Только
// демо и сквозные проверки: настоящий кабинет их не видит. Вымышленная компания ВентПром, цены и сроки вымышленные.
// Состояния: researching (идет изучение), ready (готово), unavailable (сайт недоступен), browser_site (сайт строится в
// браузере, текста в разметке нет), changes (есть предложения изменений после повторного обхода), price_conflict
// (на разных страницах разные цены: «нужно уточнить»). off: выключатель не включен для клиента (404 feature_off),
// кабинет показывает прежнюю анкету; это вид по умолчанию, как у клиентов на сервере до включения.
import type { AdminCompanyFact, CompanyChange, CompanyField, CompanyItem, CompanyProfileState, CompanyQuestion, CompanySource } from "./types";

export const COMPANY_DEMO_KINDS = ["researching", "ready", "unavailable", "browser_site", "changes", "price_conflict"] as const;
export type CompanyDemoKind = (typeof COMPANY_DEMO_KINDS)[number];
export type CompanyDemoMode = CompanyDemoKind | "off";
export const isCompanyDemoMode = (x: string | null): x is CompanyDemoMode => x === "off" || (COMPANY_DEMO_KINDS as readonly string[]).includes(x ?? "");

const NOW = "2026-12-18T12:00:00Z";
/** Состояние демо в памяти страницы: что выбрано и что клиент уже сделал (версия, подтверждение, решения). */
const demo = { mode: "off" as CompanyDemoMode, version: 3, confirmedAt: null as string | null, startedAt: 0, decided: new Set<string>() };
/** Сколько длится демо-изучение сайта от первого запроса. */
export const DEMO_RESEARCH_MS = 6000;

/** Какое состояние отдает демо-режим (по умолчанию «выключено»: прежняя анкета). Сбрасывает сделанное клиентом. */
export function setCompanyDemoKind(next: CompanyDemoMode): void {
  demo.mode = next;
  demo.version = 3;
  demo.confirmedAt = null;
  demo.startedAt = 0;
  demo.decided = new Set();
}
export function companyDemoMode(): CompanyDemoMode {
  return demo.mode;
}
/** Состояние для разбора демо-ответа (выключенное показывает «готово»: так демо-функции не бросают). */
export function companyDemoKind(): CompanyDemoKind {
  return demo.mode === "off" ? "ready" : demo.mode;
}

const src = (title: string) => [{ page_title: title }];
const found = (id: string, text: string, title: string, extra: Partial<CompanyItem> = {}): CompanyItem =>
  ({ id, text, status: "found", origin: "site", sensitive: false, sources: src(title), conflict: null, ...extra });
const suggested = (id: string, text: string, title: string, reason: string): CompanyItem =>
  ({ id, text, status: "suggested", origin: "system", sensitive: false, sources: src(title), conflict: null, reason });

/** Пять вопросов раздела 6.3: варианты услуг и регионов берутся из черновика. */
const QUESTION_FIELD: Record<string, string> = { q_services: "services", q_audience: "audience", q_regions: "regions", q_goal: "goal", q_avoid: "banned_words" };

function questionsFor(fields: CompanyField[]): CompanyQuestion[] {
  return questionList(fields).map((q) => ({ ...q, field: QUESTION_FIELD[q.id], own: "" }));
}

function questionList(fields: CompanyField[]): CompanyQuestion[] {
  const items = (id: string) => fields.find((f) => f.id === id)?.items ?? [];
  return [
    { id: "q_services", text: "Какие услуги или товары продвигать в первую очередь?", multiple: true,
      options: items("services").map((i) => ({ id: i.id, label: i.text, preselected: i.priority === true })) },
    { id: "q_audience", text: "Каких клиентов хотите привлекать?", multiple: true, options: [
      { id: "private", label: "Частных клиентов", preselected: false }, { id: "business", label: "Компании", preselected: true, suggested: true },
      { id: "wholesale", label: "Оптовых покупателей", preselected: false }, { id: "government", label: "Госзаказчиков", preselected: false },
      ...(items("services").length ? [{ id: "ind_storage", label: "Склады и производства", preselected: true, suggested: true }] : [])] },
    { id: "q_regions", text: "Какие регионы важнее всего?", multiple: true, options: [
      ...items("regions").map((i) => ({ id: i.id, label: i.text, preselected: i.priority === true })),
      { id: "all_russia", label: "Вся Россия", preselected: false }, { id: "online", label: "Онлайн, без привязки к городу", preselected: false }] },
    { id: "q_goal", text: "Какой результат нужен от продвижения?", multiple: true, options: [
      { id: "leads", label: "Больше заявок с сайта", preselected: false }, { id: "calls", label: "Больше звонков", preselected: false },
      { id: "sales", label: "Больше продаж в магазине", preselected: false }, { id: "brand", label: "Узнаваемость компании", preselected: false },
      { id: "new_service", label: "Продвинуть новую услугу", preselected: false }] },
    { id: "q_avoid", text: "Каких тем, ограничений или обещаний избегать?", multiple: true, options: [
      { id: "no_prices", label: "Не называть цены", preselected: false }, { id: "no_compare", label: "Не сравнивать с конкурентами", preselected: false },
      { id: "no_terms", label: "Не обещать сроки", preselected: false }, { id: "no_advice", label: "Не давать медицинских или юридических советов", preselected: false },
      { id: "no_discounts", label: "Не упоминать скидки", preselected: false }] },
  ];
}

function readyFields(): CompanyField[] {
  return [
    { id: "company", required: true, collapsed: false, empty_text: null, items: [found("i1", "Монтаж и обслуживание вентиляции для складов и цехов", "О компании")] },
    { id: "services", required: true, collapsed: false, empty_text: null, items: [
      found("i2", "Монтаж приточной вентиляции", "Услуги", { priority: true }), found("i3", "Обслуживание вентиляции", "Услуги"),
      suggested("i4", "Расчет воздухообмена", "Услуги", "по заголовку «Расчет» на странице «Услуги»")] },
    { id: "regions", required: true, collapsed: false, empty_text: null, items: [found("i5", "Челябинск", "Контакты", { priority: true }), found("i6", "Екатеринбург", "Контакты", { priority: false })] },
    { id: "price_note", required: false, collapsed: false, empty_text: "Цен на сайте не нашли. Можно добавить свои.", items: [
      found("i7", "Монтаж от 7 500 руб за точку", "Цены", { sensitive: true })] },
    { id: "experience", required: false, collapsed: false, empty_text: "Не нашли на сайте", items: [found("i8", "Работаем с 2010 года", "О компании", { sensitive: true })] },
    { id: "facts", required: false, collapsed: false, empty_text: "Не нашли на сайте", items: [found("i10", "Гарантия 2 года на монтаж", "Гарантии", { sensitive: true })] },
    { id: "topic", required: false, collapsed: true, empty_text: "Не нашли на сайте", items: [suggested("i11", "Вентиляция и кондиционирование", "Главная", "по заголовкам 6 страниц")] },
    { id: "sources", required: false, collapsed: true, empty_text: "Не нашли на сайте", items: [found("i12", "Страница «Документы»: сертификаты на оборудование", "Документы")] },
    { id: "tone", required: false, collapsed: true, empty_text: "Не нашли на сайте", items: [] },
    { id: "competitors", required: false, collapsed: true, empty_text: "Не нашли на сайте", items: [] },
  ];
}

function base(analysis: CompanyProfileState["analysis"], fields: CompanyField[], extra: Partial<CompanyProfileState> = {}): CompanyProfileState {
  return {
    enabled: true, analysis, fields, questions: questionsFor(fields), changes_pending: 0, version: 3,
    saved_at: fields.length ? NOW : null, confirmed_at: null, needs_confirm: fields.length > 0, unseen: [],
    required_missing: fields.filter((f) => f.required && f.items.length === 0).map((f) => f.id), ...extra,
  };
}

const emptyMain = (words = "Не нашли на сайте"): CompanyField[] => [
  { id: "company", required: true, collapsed: false, empty_text: words, items: [] },
  { id: "services", required: true, collapsed: false, empty_text: words, items: [] },
  { id: "regions", required: true, collapsed: false, empty_text: words, items: [] },
];

export function demoCompanyProfile(k: CompanyDemoKind = companyDemoKind()): CompanyProfileState {
  switch (k) {
    case "researching": {
      // Изучение идет: первые сведения уже есть, остальное появится само (раздел 3, наложение фактов).
      const first = readyFields().filter((f) => f.id === "company" || f.id === "services").map((f) => (f.id === "services" ? { ...f, items: f.items.slice(0, 1) } : f));
      return base({ status: "running", pages_read: 7, facts: 4, finished_at: null, reason_text: null }, [...first, emptyMain("Ищем на сайте")[2]]);
    }
    case "unavailable":
      return base({ status: "unavailable", pages_read: 0, facts: 0, finished_at: NOW, reason_text: "сайт не отвечает" }, emptyMain("Сайт не прочитан"));
    case "browser_site": {
      const f = emptyMain();
      f[0] = { ...f[0], items: [found("i1", "ВентПром: вентиляция для склада и цеха", "Главная")] };
      return base({ status: "partial", pages_read: 1, facts: 1, finished_at: NOW, reason_text: "Сайт показывает текст только после загрузки в браузере, поэтому мы прочитали только главную. Проверьте найденное и дополните остальное" }, f);
    }
    case "price_conflict": {
      const r = readyFields();
      const price = r.find((f) => f.id === "price_note")!;
      price.items = [{ id: "i7", text: "Монтаж: цена указана по-разному", status: "needs_input", origin: "site", sensitive: true, sources: [{ page_title: "Цены" }, { page_title: "Монтаж" }],
        conflict: [{ text: "7 500 руб за точку", page_title: "Цены", quote: "монтаж от 7 500 руб за точку" }, { text: "8 000 руб за точку", page_title: "Монтаж", quote: "монтаж под ключ от 8 000 руб за точку" }] }];
      return base({ status: "done", pages_read: 14, facts: 31, finished_at: NOW, reason_text: null }, r);
    }
    case "changes":
      return base({ status: "done", pages_read: 14, facts: 31, finished_at: NOW, reason_text: null }, readyFields().map((f) => (f.items.length ? { ...f, items: f.items.map((i) => ({ ...i, status: "confirmed" as const })) } : f)),
        { changes_pending: 2, needs_confirm: false, confirmed_at: "2026-12-10T09:00:00Z" });
    case "ready":
    default:
      return base({ status: "done", pages_read: 14, facts: 31, finished_at: NOW, reason_text: null }, readyFields());
  }
}

export function demoCompanyChanges(k: CompanyDemoKind = companyDemoKind()): CompanyChange[] {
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

/** Факты последнего запуска для админки (раздел 8.3а): из найденного на сайте в демо-черновике. */
export function demoAdminFacts(s: CompanyProfileState): AdminCompanyFact[] {
  const facts: AdminCompanyFact[] = s.fields.flatMap((f) =>
    f.items
      .filter((i) => i.origin === "site" && i.sources.length > 0)
      .map((i) => ({ field: f.id, kind: i.sensitive ? "price" : f.id === "regions" ? "region" : "service", value: i.text, quotes: [i.text.toLowerCase()], page_path: "/uslugi", page_title: i.sources[0].page_title, rule: i.sensitive ? "price_line" : "heading_list", sensitive: i.sensitive })),
  );
  return facts;
}

// ---- Поведение демо-API (mock.ts): версия черновика, подтверждение и решения по предложениям помнятся в памяти страницы.

/** Ответ GET: выключено это 404 feature_off; изучение заканчивается через DEMO_RESEARCH_MS от первого запроса
 * (now для тестов); подтвержденное помечено. */
export function demoGet(now = Date.now()): CompanyProfileState | "off" {
  if (demo.mode === "off") return "off";
  if (demo.mode === "researching") {
    if (!demo.startedAt) demo.startedAt = now;
    if (now - demo.startedAt >= DEMO_RESEARCH_MS) demo.mode = "ready";
  }
  const s = demoCompanyProfile(demo.mode);
  const pending = demoCompanyChanges(demo.mode).filter((c) => !demo.decided.has(c.id)).length;
  const out: CompanyProfileState = { ...s, version: demo.version, changes_pending: pending };
  if (!demo.confirmedAt) return out;
  return {
    ...out,
    confirmed_at: demo.confirmedAt,
    needs_confirm: false,
    fields: out.fields.map((f) => ({ ...f, items: f.items.map((i) => (i.status === "needs_input" ? i : { ...i, status: "confirmed" as const })) })),
  };
}
/** Версия совпала: запись принята, версия растет. Иначе null (409 version_conflict). */
export function demoWrite(version: number): number | null {
  if (version !== demo.version) return null;
  demo.version += 1;
  return demo.version;
}
export function demoConfirmed(at: string): void {
  demo.confirmedAt = at;
}
export function demoDecide(ids: string[]): void {
  for (const id of ids) demo.decided.add(id);
}
export function demoPendingChanges(): CompanyChange[] {
  return demoCompanyChanges(companyDemoKind()).filter((c) => !demo.decided.has(c.id));
}
