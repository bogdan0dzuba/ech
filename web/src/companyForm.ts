// «О компании» с автозаполнением с сайта (решение 935, docs/COMPANY-PROFILE.md, раздел 6, пакет П3): чистая логика экрана
// и шага мастера без React, чтобы каждый случай проверялся тестом. Черновик правит только сервер; здесь его отображение
// с несохраненными правками клиента поверх (те же операции, что уходят в PATCH, раздел 8.3), раскладка по блокам,
// пометки текстом и строка состояния изучения сайта. Нет данных = «Не нашли на сайте», не ноль и не пусто.
import { ALL_FIELDS } from "./brief-fields";
import type { CompanyDraftOp, CompanyField, CompanyItem, CompanyProfileState, CompanyQuestion } from "./api/types";
import { plural, sentence } from "./ui/kit";

/** Блок «Главное» (раздел 6.1): чем занимается, услуги и товары, регионы. */
export const MAIN_FIELDS = ["company", "services", "regions"] as const;
/** Поля, у которых пусто показывается в блоке «Цены, цифры и обещания» (не в «Главном»): цены и опыт с числами. */
export const SENSITIVE_FIELDS = ["price_note", "experience"] as const;
/** Поля списком (строки с порядком), а не одним текстом. */
const LIST_FIELDS = new Set(["services", "regions"]);
/** Сколько первых услуг и регионов помечены «в первую очередь» без отметки сервера (раздел 6.1). */
export const PRIORITY_TOP = 3;

/** Подпись поля для клиента: из анкеты (brief-fields.ts), незнакомое поле словами «Другое», без кода. */
export function fieldLabel(id: string): string {
  return ALL_FIELDS.find((f) => f.id === id)?.label ?? "Другое";
}

export const isListField = (id: string) => LIST_FIELDS.has(id);

/** Пометка значения текстом (не только цветом, раздел 6.1). */
export type Mark = { kind: "found" | "suggested" | "confirmed" | "needs_input" | "client"; text: string; reason: string | null };

export function markOf(item: CompanyItem): Mark {
  if (item.status === "needs_input") return { kind: "needs_input", text: "Нужно уточнить", reason: item.reason ?? (item.conflict ? "на сайте разные значения" : null) };
  if (item.status === "confirmed") return { kind: "confirmed", text: "Подтверждено вами", reason: null };
  if (item.origin === "client") return { kind: "client", text: item.sources.length ? "Изменено вами" : "Добавлено вами", reason: null };
  if (item.status === "suggested") return { kind: "suggested", text: "Предложено системой", reason: item.reason ?? null };
  return { kind: "found", text: "Найдено на сайте", reason: null };
}

/** У значения есть источник на сайте: показываем «Откуда» (цитата приходит запросом sources). */
export const hasSource = (item: CompanyItem) => item.origin !== "client" && item.origin !== "brief" && item.sources.length > 0;

export interface Layout {
  main: CompanyField[];
  /** Чувствительное: поле и его чувствительные значения; пустое поле цен и опыта с «Не нашли на сайте». */
  sensitive: { field: CompanyField; items: CompanyItem[] }[];
  /** Свернутое «Дополнительно». Чувствительного здесь нет: оно всегда в развернутом блоке. */
  extra: CompanyField[];
}

/** Раскладка полей по блокам раздела 6.1. Порядок «Главного»: company, services, regions, затем остальные поля сервера. */
export function layout(fields: CompanyField[]): Layout {
  const main: CompanyField[] = [];
  const sensitive: Layout["sensitive"] = [];
  const extra: CompanyField[] = [];
  for (const f of fields) {
    const sens = f.items.filter((i) => i.sensitive);
    const plain = f.items.filter((i) => !i.sensitive);
    const sensField = (SENSITIVE_FIELDS as readonly string[]).includes(f.id);
    if (sens.length || (sensField && f.items.length === 0)) sensitive.push({ field: f, items: sens });
    if (sensField && plain.length === 0) continue;
    if (sens.length && plain.length === 0) continue;
    const rest = { ...f, items: plain };
    if (f.collapsed) extra.push(rest);
    else main.push(rest);
  }
  const rank = (id: string) => {
    const i = (MAIN_FIELDS as readonly string[]).indexOf(id);
    return i === -1 ? MAIN_FIELDS.length : i;
  };
  main.sort((a, b) => rank(a.id) - rank(b.id));
  return { main, sensitive, extra };
}

/** Поля, показанные клиенту (seen у подтверждения): все развернутые и вопросы, свернутые только после раскрытия. */
export function seenFields(state: CompanyProfileState, extraOpened: boolean): string[] {
  const out: string[] = [];
  for (const f of state.fields) if (!f.collapsed || extraOpened || f.items.some((i) => i.sensitive)) out.push(f.id);
  for (const q of state.questions) out.push(q.id);
  return [...new Set(out)];
}

/** Есть ли в «Дополнительно» что подтверждать (тогда без раскрытия в итоге «Не просмотрено: Дополнительно»). */
export const extraHasItems = (state: CompanyProfileState) => layout(state.fields).extra.some((f) => f.items.length > 0);

let seq = 0;
/** Id нового элемента: создается кабинетом, поэтому повтор той же операции после 409 не дает второго элемента. */
export function newItemId(): string {
  seq += 1;
  return `n${Date.now().toString(36)}${seq.toString(36)}${Math.floor(Math.random() * 1296).toString(36)}`;
}

function mapField(state: CompanyProfileState, id: string, fn: (f: CompanyField) => CompanyField): CompanyProfileState {
  return { ...state, fields: state.fields.map((f) => (f.id === id ? fn(f) : f)) };
}
function mapQuestion(state: CompanyProfileState, id: string, fn: (q: CompanyQuestion) => CompanyQuestion): CompanyProfileState {
  return { ...state, questions: state.questions.map((q) => (q.id === id ? fn(q) : q)) };
}
const isSensitiveField = (id: string) => (SENSITIVE_FIELDS as readonly string[]).includes(id);

/**
 * Операция поверх черновика на экране: то же, что сделает сервер (раздел 8.3, П2), в объеме, нужном для показа. Повтор
 * той же операции безопасен (add с уже существующим id ничего не добавляет). Незнакомое поле или элемент: без изменений.
 */
export function applyOp(state: CompanyProfileState, op: CompanyDraftOp): CompanyProfileState {
  const q = state.questions.find((x) => x.id === op.field);
  if (q) {
    if (op.op === "choose" && op.item_id) {
      const on = op.value === "1";
      let next = mapQuestion(state, q.id, (x) => ({
        ...x,
        options: x.options.map((o) => (o.id === op.item_id ? { ...o, preselected: on } : !x.multiple && on ? { ...o, preselected: false } : o)),
      }));
      // Вопросы 1 и 3: варианты это услуги и регионы черновика, выбор отмечает их «в первую очередь».
      const target = q.id === "q_services" ? "services" : q.id === "q_regions" ? "regions" : null;
      if (target) next = applyOp(next, { op: "mark_priority", field: target, item_id: op.item_id, value: op.value });
      return next;
    }
    if (op.op === "add" && op.item_id && op.value?.trim()) {
      if (q.options.some((o) => o.id === op.item_id)) return state;
      const fresh = { id: op.item_id, label: op.value.trim(), preselected: true, own: true };
      return mapQuestion(state, q.id, (x) => ({ ...x, options: [...(x.multiple ? x.options : x.options.map((o) => ({ ...o, preselected: false }))), fresh] }));
    }
    if (op.op === "remove" && op.item_id) return mapQuestion(state, q.id, (x) => ({ ...x, options: x.options.filter((o) => !(o.own && o.id === op.item_id)) }));
    return state;
  }
  const f = state.fields.find((x) => x.id === op.field);
  if (!f) return state;
  const at = op.item_id ? f.items.findIndex((i) => i.id === op.item_id) : -1;
  switch (op.op) {
    case "set_text": {
      const text = op.value ?? "";
      if (at === -1) {
        if (!op.item_id || !text.trim()) return state;
        return applyOp(state, { op: "add", field: op.field, item_id: op.item_id, value: text });
      }
      return mapField(state, f.id, (x) => ({ ...x, items: x.items.map((i, n) => (n === at ? { ...i, text, origin: "client", status: i.status === "needs_input" ? i.status : "suggested", conflict: i.conflict } : i)) }));
    }
    case "add": {
      if (!op.item_id || at !== -1 || !op.value?.trim()) return state;
      const item: CompanyItem = { id: op.item_id, text: op.value.trim(), status: "suggested", origin: "client", sensitive: isSensitiveField(f.id), sources: [], conflict: null };
      return mapField(state, f.id, (x) => ({ ...x, items: [...x.items, item] }));
    }
    case "remove":
      if (at === -1) return state;
      return mapField(state, f.id, (x) => ({ ...x, items: x.items.filter((_, n) => n !== at) }));
    case "move": {
      const to = Number(op.value);
      if (at === -1 || !Number.isInteger(to)) return state;
      const items = [...f.items];
      const [it] = items.splice(at, 1);
      items.splice(Math.max(0, Math.min(items.length, to)), 0, it);
      return mapField(state, f.id, (x) => ({ ...x, items }));
    }
    case "mark_priority":
      if (at === -1) return state;
      return mapField(state, f.id, (x) => ({ ...x, items: x.items.map((i, n) => (n === at ? { ...i, priority: op.value === "1" } : i)) }));
    case "resolve": {
      const it = at === -1 ? null : f.items[at];
      if (!it || !it.conflict) return state;
      if (op.value === "none") return mapField(state, f.id, (x) => ({ ...x, items: x.items.filter((_, n) => n !== at) }));
      const texts = op.value === "both" ? it.conflict.map((c) => c.text) : [it.conflict[Number(op.value)]?.text].filter((t): t is string => typeof t === "string");
      if (!texts.length) return state;
      const titles = op.value === "both" ? it.conflict.map((c) => ({ page_title: c.page_title })) : [{ page_title: it.conflict[Number(op.value)].page_title }];
      return mapField(state, f.id, (x) => ({ ...x, items: x.items.map((i, n) => (n === at ? { ...i, text: texts.join("; "), status: "found", origin: "site", conflict: null, reason: null, sources: titles } : i)) }));
    }
    default:
      return state;
  }
}

/** Операции по порядку. Любая правка клиента, кроме rebase, значит «есть что подтверждать» до ответа сервера. */
export function applyOps(state: CompanyProfileState, ops: readonly CompanyDraftOp[]): CompanyProfileState {
  const next = ops.reduce(applyOp, state);
  return ops.some((o) => o.op !== "rebase") && !next.needs_confirm ? { ...next, needs_confirm: true } : next;
}

/** Порядковые слова вариантов противоречия: «Первую», «Вторую»... (раздел 6.1). */
const ORDINAL = ["Первую", "Вторую", "Третью", "Четвертую", "Пятую"];
export const ordinal = (n: number) => ORDINAL[n] ?? `Вариант ${n + 1}`;

/** Вопрос о противоречии: «На сайте разные цены: 7 500 руб (страница «Цены») и 8 000 руб (страница «Монтаж»). Какую писать в статьях?» */
export function conflictQuestion(fieldId: string, item: CompanyItem): { text: string; options: { value: string; label: string }[] } {
  const c = item.conflict ?? [];
  const parts = c.map((o) => (o.page_title ? `${o.text} (страница «${o.page_title}»)` : o.text));
  const list = parts.length <= 2 ? parts.join(" и ") : `${parts.slice(0, -1).join(", ")} и ${parts[parts.length - 1]}`;
  const price = fieldId === "price_note";
  const options = c.slice(0, ORDINAL.length).map((_, n) => ({ value: String(n), label: ordinal(n) }));
  options.push({ value: "both", label: c.length > 2 ? "Все с пояснением" : "Обе с пояснением" }, { value: "none", label: price ? "Не писать цену" : "Не писать" });
  return { text: `${price ? "На сайте разные цены" : "На сайте разные сведения"}: ${list}. ${price ? "Какую писать в статьях?" : "Что писать в статьях?"}`, options };
}

/** Строка состояния изучения сайта (раздел 6.1), одна, без кодов. tone: info обычное, warn сайт не открылся. */
export function analysisLine(a: CompanyProfileState["analysis"]): { text: string; tone: "info" | "warn"; running: boolean } {
  const pages = (n: number) => plural(n, "странице", "страницах", "страницах");
  switch (a.status) {
    case "queued":
    case "running":
      return {
        text: a.pages_read > 0 ? `Изучаем ваш сайт: прочитали ${plural(a.pages_read, "страницу", "страницы", "страниц")}. Можно отвечать на вопросы, остальное появится само` : "Изучаем ваш сайт. Можно отвечать на вопросы, остальное появится само",
        tone: "info",
        running: true,
      };
    case "done":
      return { text: a.facts > 0 ? `Готово: нашли ${plural(a.facts, "сведение", "сведения", "сведений")} на ${pages(a.pages_read)}` : "Готово: на сайте не нашли сведений о компании. Ответьте на вопросы и дополните поля", tone: "info", running: false };
    case "partial":
      return { text: a.reason_text ? sentence(a.reason_text).replace(/\.$/, "") : "Сайт показывает текст только после загрузки в браузере, поэтому мы прочитали не все. Проверьте найденное и дополните остальное", tone: "warn", running: false };
    case "unavailable":
    case "failed":
      return { text: `Сайт не открылся${a.reason_text ? `: ${sentence(a.reason_text).replace(/\.$/, "").replace(/^./, (c) => c.toLowerCase())}` : ""}. Ответьте на вопросы, а сайт мы проверим еще раз позже`, tone: "warn", running: false };
    case "skipped":
      return { text: a.reason_text ? sentence(a.reason_text).replace(/\.$/, "") : "Сайт пока не изучали. Ответьте на вопросы и дополните поля", tone: "info", running: false };
    case "not_started":
    default:
      return { text: "Сейчас начнем изучать ваш сайт. Можно отвечать на вопросы", tone: "info", running: false };
  }
}

/** Сколько минут ждать до новой проверки сайта по retry_after (секунды) у 429: «Сайт проверяли 4 минуты назад, следующая проверка через 6 минут». */
export function refreshWaitText(retryAfter: number | undefined): string {
  const left = Math.max(1, Math.ceil((retryAfter ?? 60) / 60));
  const ago = Math.max(0, 10 - left);
  const agoText = ago === 0 ? "только что" : `${plural(ago, "минуту", "минуты", "минут")} назад`;
  return `Сайт проверяли ${agoText}, следующая проверка через ${plural(left, "минуту", "минуты", "минут")}`;
}

/** Слова итога подтверждения: что осталось неподтвержденным. */
export function confirmLeftText(left: string[], unseen: string[], extraNames: Set<string>): string | null {
  const parts: string[] = [];
  if (left.length) parts.push(`Нужно уточнить: ${left.map(fieldLabel).join(", ")}`);
  if (unseen.some((f) => extraNames.has(f))) parts.push("Не просмотрено: Дополнительно");
  else if (unseen.length) parts.push(`Не просмотрено: ${unseen.map(fieldLabel).join(", ")}`);
  return parts.length ? parts.join(". ") : null;
}

/** Есть ли что подтверждать: сервер говорит needs_confirm или на экране правки после подтверждения. */
export const canConfirm = (state: CompanyProfileState, dirty: boolean) => state.needs_confirm || dirty;
