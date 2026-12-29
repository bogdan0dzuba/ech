// «О компании» с автозаполнением с сайта (решение 935, docs/COMPANY-PROFILE.md, раздел 6, пакет П3): чистая логика экрана
// и шага мастера без React, чтобы каждый случай проверялся тестом. Черновик правит только сервер; здесь его отображение
// с несохраненными правками клиента поверх (те же операции, что уходят в PATCH, раздел 8.3), раскладка по блокам,
// пометки текстом и строка состояния изучения сайта. Нет данных = «Не нашли на сайте», не ноль и не пусто.
import { ALL_FIELDS } from "./brief-fields";
import type { CompanyDraftOp, CompanyField, CompanyItem, CompanyProfileState, CompanyQuestion } from "./api/types";
import { plural, sentence } from "./ui/kit";

/** Блок «Главное» (раздел 6.1): пять полей сверху, остальное свернуто в «Дополнительно» (решение о коротком экране). */
export const MAIN_FIELDS = ["company", "services", "regions", "audience", "goal"] as const;
/** Сервер не считает это поле свернутым, а экран сворачивает: факты с сайта сюда не попадают, только ввод клиента. */
const FOLDED_HERE: readonly string[] = ["banned_words"];
/** Поля, у которых пусто показывается в блоке «Цены, цифры и обещания» (не в «Главном»): цены и опыт с числами. */
export const SENSITIVE_FIELDS = ["price_note", "experience"] as const;
/** Поля списком (строки с порядком), а не одним текстом. */
const LIST_FIELDS = new Set(["services", "regions"]);
/** Поля с одним значением: второе сервер не принимает (company_draft.SINGLE_FIELDS, сверяет test_company_from_site.py). */
export const SINGLE_FIELDS: readonly string[] = ["company", "topic", "tone"];

/** Правки очереди под нынешний черновик сервера. Человек вписал свое значение поля, где допустимо одно, а оно тем
 * временем пришло с сайта: его правка становится заменой пришедшего, иначе сервер отказал бы и текст пропал бы (№1778).
 * Свое значение, которое человек сам же и убрал, чужого не трогает. */
export function fitSingle(ops: CompanyDraftOp[], server: CompanyProfileState | null): CompanyDraftOp[] {
  const taken = (op: CompanyDraftOp) => {
    if (!SINGLE_FIELDS.includes(op.field) || !op.item_id?.startsWith("n")) return null;
    const items = server?.fields.find((f) => f.id === op.field)?.items ?? [];
    return items.length && !items.some((i) => i.id === op.item_id) ? items[0].id : null;
  };
  const dropped = new Set(ops.filter((o) => o.op === "remove" && taken(o)).map((o) => o.item_id));
  return ops.flatMap((op): CompanyDraftOp[] => {
    const id = taken(op);
    if (!id) return [op];
    if (dropped.has(op.item_id)) return [];
    return op.op === "add" || op.op === "set_text" ? [{ ...op, op: "set_text", item_id: id }] : [];
  });
}

/** Сколько первых услуг и регионов помечены «в первую очередь» без отметки сервера (раздел 6.1). */
export const PRIORITY_TOP = 3;

/** Подпись поля для клиента: из анкеты (brief-fields.ts), незнакомое поле словами «Другое», без кода. */
export function fieldLabel(id: string): string {
  return ALL_FIELDS.find((f) => f.id === id)?.label ?? "Другое";
}

export const isListField = (id: string) => LIST_FIELDS.has(id);

/** Предел значения одной правки в знаках, как у сервера (brief.LIMITS, решение 967): у поля анкеты его предел
 * (5000, у цен 2000, у тематики 1000), у своего ответа на вопрос 1000 (MAX_OWN). */
export const QUESTION_OWN_MAX = 1000;
export function valueLimit(field: string): number {
  if (field.startsWith("q_")) return QUESTION_OWN_MAX;
  return ALL_FIELDS.find((f) => f.id === field)?.limit ?? 5000;
}

/** Пометка значения текстом (не только цветом, раздел 6.1). */
export type Mark = { kind: "found" | "suggested" | "confirmed" | "needs_input" | "client"; text: string; reason: string | null };

export function markOf(item: CompanyItem): Mark {
  if (item.status === "needs_input") return { kind: "needs_input", text: "Нужно уточнить", reason: item.reason ?? (item.conflict ? "на сайте разные значения" : null) };
  if (item.status === "confirmed") return { kind: "confirmed", text: "Подтверждено", reason: null };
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
    // противоречие прятать нельзя: оно ждет ответа клиента
    if (f.collapsed || (FOLDED_HERE.includes(f.id) && !plain.some((i) => i.status === "needs_input"))) extra.push(rest);
    else main.push(rest);
  }
  const rank = (id: string) => {
    const i = (MAIN_FIELDS as readonly string[]).indexOf(id);
    return i === -1 ? MAIN_FIELDS.length : i;
  };
  main.sort((a, b) => rank(a.id) - rank(b.id));
  return { main, sensitive, extra };
}

/** Поля, показанные клиенту (seen у подтверждения): все развернутые и вопросы, свернутые только после раскрытия
 * (раздел 6.1). Сервер подтверждает поле из seen целиком (раздел 8.3а), поэтому свернутое поле без раскрытия входит, только
 * если все его значения чувствительные: тогда оно целиком показано в «Цены, цифры и обещания». Если в нем есть и обычные
 * значения, оно ждет раскрытия «Дополнительно», чувствительное в нем тоже. */
export function seenFields(state: CompanyProfileState, extraOpened: boolean): string[] {
  const out: string[] = [];
  const allShown = (f: CompanyField) => f.items.length > 0 && f.items.every((i) => i.sensitive);
  // Свернутое только экраном (banned_words) подтверждается и без раскрытия, пока в нем лишь свое и взятое из анкеты: ответ
  // на вопрос о нем виден на экране и без этого не дошел бы до анкеты. Найденное на сайте ждет раскрытия.
  const waits = (f: CompanyField) => f.collapsed || (FOLDED_HERE.includes(f.id) && !ownOnly(f));
  for (const f of state.fields) if (!waits(f) || extraOpened || allShown(f)) out.push(f.id);
  for (const q of state.questions) out.push(q.id);
  return [...new Set(out)];
}

const ownOnly = (f: CompanyField) => f.items.every((i) => i.origin === "client" || i.origin === "brief");

/** Есть ли в «Дополнительно» что подтверждать (тогда без раскрытия в итоге «Не просмотрено: Дополнительно»). */
export const extraHasItems = (state: CompanyProfileState) =>
  layout(state.fields).extra.some((f) => f.items.length > 0 && !(FOLDED_HERE.includes(f.id) && ownOnly(f)));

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
  const next = applyRaw(state, op);
  return next === state ? state : afterOp(state, next);
}

/** Слова сервера (company_draft.ANSWERED): значений у поля нет, а ответ на вопрос о нем дан и попадет в бриф. */
export const ANSWERED = "Ответ дан ниже, в блоке «Несколько вопросов»";
// как `render` на сервере: свой ответ о регионах и услугах в бриф не попадает, об остальном попадает
const ANSWER_OF: Record<string, { q: string; own: boolean }> = {
  regions: { q: "q_regions", own: false }, audience: { q: "q_audience", own: true },
  goal: { q: "q_goal", own: true }, banned_words: { q: "q_avoid", own: true },
};

/** Ответ на вопрос о поле, у которого нет своих значений: он уходит в бриф. Пусто: ответа нет. */
export function answerOf(state: CompanyProfileState, field: string): string {
  const from = ANSWER_OF[field], q = from && state.questions.find((x) => x.id === from.q);
  return q ? [...q.options.filter((o) => o.preselected).map((o) => o.label), ...(from.own && q.own?.trim() ? [q.own.trim()] : [])].join(", ") : "";
}

/** Правка на экране меняет и слова пустых полей, и список обязательного: сервер пришлет их только при перечитывании. */
function afterOp(before: CompanyProfileState, state: CompanyProfileState): CompanyProfileState {
  const fields = state.fields.map((f) => {
    if (f.items.length > 0) return f;
    if (answerOf(state, f.id)) return f.empty_text === ANSWERED ? f : { ...f, empty_text: ANSWERED };
    return f.empty_text === ANSWERED ? { ...f, empty_text: null } : f;
  });
  const has = (f: CompanyField) => (f.items.length ? f.items.some((i) => i.status !== "needs_input" && i.text.trim()) : f.empty_text === ANSWERED);
  // напоминание уходит, когда поле заполнили, и возвращается, когда эта же правка его опустошила
  const had = new Set(before.fields.filter(has).map((f) => f.id));
  const missing = fields.filter((f) => !has(f) && (state.required_missing.includes(f.id) || (f.required && had.has(f.id)))).map((f) => f.id);
  return { ...state, fields, required_missing: missing };
}

function applyRaw(state: CompanyProfileState, op: CompanyDraftOp): CompanyProfileState {
  const q = state.questions.find((x) => x.id === op.field);
  if (q) {
    // Ответ на вопрос (решение 967): choose несет весь выбор id через запятую, set_text свой ответ текстом.
    if (op.op === "choose") {
      const chosen = (op.value ?? "").split(",").filter(Boolean);
      let next = mapQuestion(state, q.id, (x) => ({ ...x, options: x.options.map((o) => ({ ...o, preselected: chosen.includes(o.id) })) }));
      // Вопросы 1 и 3: варианты это услуги и регионы черновика; выбранные «в первую очередь» и первыми по порядку
      // выбора, невыбранные остаются. Вопрос 2: снятый предложенный вариант-элемент убирается из черновика.
      const target = q.id === "q_services" ? "services" : q.id === "q_regions" ? "regions" : q.id === "q_audience" ? "audience" : null;
      if (target) {
        next = mapField(next, target, (f) => {
          if (target === "audience") {
            const optionIds = new Set(q.options.map((o) => o.id));
            return { ...f, items: f.items.filter((i) => !optionIds.has(i.id) || chosen.includes(i.id) || i.status === "needs_input") };
          }
          const marked = f.items.map((i) => ({ ...i, priority: chosen.includes(i.id) }));
          const head = chosen.flatMap((id) => marked.filter((i) => i.id === id));
          return { ...f, items: [...head, ...marked.filter((i) => !chosen.includes(i.id))] };
        });
      }
      return next;
    }
    if (op.op === "set_text" && !op.item_id) return mapQuestion(state, q.id, (x) => ({ ...x, own: (op.value ?? "").trim() }));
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
        return applyRaw(state, { op: "add", field: op.field, item_id: op.item_id, value: text });
      }
      return mapField(state, f.id, (x) => ({ ...x, items: x.items.map((i, n) => (n === at ? { ...i, text, origin: "client", status: i.status === "needs_input" ? i.status : "suggested", conflict: i.conflict } : i)) }));
    }
    case "add": {
      if (!op.item_id || at !== -1 || !op.value?.trim()) return state;
      const item: CompanyItem = { id: op.item_id, text: op.value.trim(), status: "suggested", origin: "client", sensitive: isSensitiveField(f.id), sources: [], conflict: null };
      return mapField(state, f.id, (x) => ({ ...x, items: [...x.items, item] }));
    }
    case "remove": {
      if (at === -1) return state;
      const id = f.items[at].id; // убранное значение больше не выбранный вариант вопроса
      const next = { ...state, questions: state.questions.map((x) => (x.options.some((o) => o.id === id && o.preselected) ? { ...x, options: x.options.map((o) => (o.id === id ? { ...o, preselected: false } : o)) } : x)) };
      return mapField(next, f.id, (x) => ({ ...x, items: x.items.filter((_, n) => n !== at) }));
    }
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

/** Сколько вариантов противоречия предлагаем кнопками (раздел 6.1). */
const CONFLICT_OPTIONS = 5;

/** Разделяем длинную цитату только для показа. Исходное значение сохраняется целиком. */
export function sensitiveLines(text: string): string[] {
  if (text.length < 160) return [text];
  return text.replace(/([.!?;])\s+(?=[А-ЯA-Z0-9])/gu, "$1\u0000").split("\u0000");
}

/** Вопрос о противоречии: «На сайте разные цены. Какую использовать?» и кнопки «Вариант 1», «Вариант 2». Сами значения и страницы стоят списком над кнопками. */
export function conflictQuestion(fieldId: string, item: CompanyItem): { text: string; options: { value: string; label: string }[] } {
  const c = item.conflict ?? [];
  const price = fieldId === "price_note";
  const options = c.slice(0, CONFLICT_OPTIONS).map((_, n) => ({ value: String(n), label: `Вариант ${n + 1}` }));
  options.push({ value: "both", label: c.length > 2 ? "Все с пояснением" : price ? "Обе с пояснением" : "Оба с пояснением" },
    { value: "none", label: price ? "Не писать цену" : "Не писать" });
  return { text: price ? "На сайте разные цены. Какую использовать?" : "На сайте разные сведения. Что использовать?", options };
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
      return { text: `Сайт не открылся${a.reason_text ? `: ${sentence(a.reason_text).replace(/\.$/, "").replace(/^./, (c) => c.toLowerCase())}` : ""}. Ответьте на вопросы: заполнить анкету можно и без сайта`, tone: "warn", running: false };
    case "skipped":
      return { text: a.reason_text ? sentence(a.reason_text).replace(/\.$/, "") : "Сайт пока не изучали. Ответьте на вопросы и дополните поля", tone: "info", running: false };
    case "not_started":
    default:
      return { text: "Сейчас начнем изучать ваш сайт. Можно отвечать на вопросы", tone: "info", running: false };
  }
}

/** Сколько ждать до новой проверки сайта по 429 (раздел 6.4): retry_after в секундах и, если сервер назвал, время прошлого
 * запуска last_run_at. Без last_run_at «проверяли N минут назад» не пишем: 429 мог прийти от другого предела (замок домена,
 * общий лимит проверок), и вычитание из 10 минут было бы выдумкой. */
export function refreshWaitText(retryAfter: number | undefined, lastRunAt?: string, now: number = Date.now()): string {
  const left = Math.max(1, Math.ceil((retryAfter ?? 60) / 60));
  const next = `следующая проверка через ${plural(left, "минуту", "минуты", "минут")}`;
  const at = lastRunAt ? Date.parse(lastRunAt) : NaN;
  if (!Number.isFinite(at) || at > now + 60_000) return next[0].toUpperCase() + next.slice(1);
  const ago = Math.floor((now - at) / 60_000);
  const agoText = ago <= 0 ? "только что" : `${plural(ago, "минуту", "минуты", "минут")} назад`;
  return `Сайт проверяли ${agoText}, ${next}`;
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
