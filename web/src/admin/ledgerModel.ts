// Логика экранов «Финансы» (Issue #69): периоды ДДС, тексты покрытия и остатков, ошибки, разбор фильтров адреса.
// Без React и сети. Считает и решает сервер: здесь только подписи. Нет данных = «нет данных», не ноль.
import { ApiRequestError, type FinAccountBank, type FinBalance, type FinCategory, type FinCategoryDirection, type FinCoverage, type FinOverview, type LedgerFilters } from "../api/types";
import { aiKeyErrorText } from "./aiKeysModel";
import { REAUTH_TEXT } from "./totpModel";
import { fmtDay, fmtMoney } from "./paymentsModel";

export const SECTION_LABEL = { operating: "Операционная деятельность", investing: "Инвестиционная деятельность", financing: "Финансовая деятельность" } as const;
export const DIRECTION_LABEL: Record<FinCategoryDirection, string> = { in: "Поступление", out: "Выплата", transfer: "Перевод между счетами" };
export const KIND_LABEL = { bank: "Банк", cash: "Касса", payment_system: "Платежная система" } as const;
export const STATUS_LABEL = { new: "Не разнесена", categorized: "Разнесена", confirmed: "Подтверждена" } as const;
export const MONTHS = ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];
const MONTH_NAMES = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"];

export type PeriodKind = "month" | "quarter" | "year";

/** Ключ периода для сервера: 2026-12, 2026-Q4, 2026. */
export function periodKey(kind: PeriodKind, year: number, n: number): string {
  if (kind === "year") return String(year);
  if (kind === "quarter") return `${year}-Q${n}`;
  return `${year}-${String(n).padStart(2, "0")}`;
}

export function parsePeriodKey(key: string): { kind: PeriodKind; year: number; n: number } | null {
  let m = /^(\d{4})-(\d{2})$/.exec(key);
  if (m && Number(m[2]) >= 1 && Number(m[2]) <= 12) return { kind: "month", year: Number(m[1]), n: Number(m[2]) };
  m = /^(\d{4})-Q([1-4])$/.exec(key);
  if (m) return { kind: "quarter", year: Number(m[1]), n: Number(m[2]) };
  m = /^(\d{4})$/.exec(key);
  if (m) return { kind: "year", year: Number(m[1]), n: 1 };
  return null;
}

/** Соседний период: shift -1 назад, +1 вперед. */
export function shiftPeriod(key: string, shift: number): string {
  const p = parsePeriodKey(key);
  if (!p) return key;
  if (p.kind === "year") return String(p.year + shift);
  const per = p.kind === "month" ? 12 : 4;
  const idx = p.year * per + (p.n - 1) + shift;
  return periodKey(p.kind, Math.floor(idx / per), (idx % per) + 1);
}

export function periodTitle(key: string): string {
  const p = parsePeriodKey(key);
  if (!p) return key;
  if (p.kind === "year") return `${p.year} год`;
  if (p.kind === "quarter") return `${p.n} квартал ${p.year}`;
  return `${MONTH_NAMES[p.n - 1]} ${p.year}`;
}

/** Ключ текущего периода по дате «сегодня» с сервера (ГГГГ-ММ-ДД). */
export function currentKey(kind: PeriodKind, today: string): string {
  const y = Number(today.slice(0, 4));
  const m = Number(today.slice(5, 7));
  return periodKey(kind, y, kind === "quarter" ? Math.floor((m - 1) / 3) + 1 : m);
}

const span = ([a, b]: [string, string]) => (a === b ? fmtDay(a) : `${fmtDay(a)} – ${fmtDay(b)}`);

/** Покрытие счета выписками за период: подпись и тон. */
export function coverageText(c: FinCoverage): { label: string; tone?: "ok" | "warn" | "crit" } {
  switch (c.state) {
    case "full":
      return { label: `Выписки есть по ${fmtDay(c.until)}`, tone: "ok" };
    case "future":
      return { label: "Период еще не начался" };
    case "closed":
      return { label: `Счет закрыт ${fmtDay(c.until)}` };
    case "none":
      return { label: "Нет выписки за период", tone: "crit" };
    default: {
      const parts = [];
      if (c.gaps.length) parts.push(`нет выписки: ${c.gaps.map(span).join(", ")}`);
      if (c.error_ranges.length) parts.push(`в выписке есть непринятые строки: ${c.error_ranges.map(span).join(", ")}`);
      return { label: `Неполные данные (${parts.join("; ")})`, tone: "warn" };
    }
  }
}

/** Остаток: сумма или причина, почему его нет. Ноль не подставляется. */
export function balanceText(b: FinBalance, currency: string): string {
  if (b.amount_minor !== null) return fmtMoney(b.amount_minor, currency);
  switch (b.reason) {
    case "no_opening":
      return "нет данных: не задан начальный остаток";
    case "before_opening":
      return "нет данных: раньше даты начального остатка";
    case "no_statement":
      return "нет данных: не хватает выписок";
    case "future":
      return "нет данных: дата в будущем";
    default:
      return "нет данных";
  }
}

export const moneyOrNoData = (v: number | null, currency: string) => (v === null ? "нет данных" : fmtMoney(v, currency));

/** Доля неразмеченного в процентах с одним знаком; без приходов: null (не 0 %). */
export function share(part: number, total: number): string | null {
  if (total <= 0) return null;
  const tenth = Math.round((part * 1000) / total);
  return `${Math.floor(tenth / 10)},${tenth % 10} %`;
}

/** Нарастающий итог по месяцам. */
export function cumulative(months: number[]): number[] {
  let s = 0;
  return months.map((m) => (s += m));
}

/** Какие статьи можно поставить выбранным операциям: активные и подходящие по направлению (перевод подходит всем). */
export function assignable(categories: FinCategory[], directions: Set<"in" | "out">): FinCategory[] {
  return categories.filter((c) => c.is_active && (c.direction === "transfer" || (directions.size > 0 && [...directions].every((d) => d === c.direction))));
}

export const FILTER_KEYS: (keyof LedgerFilters)[] = ["account_id", "date_from", "date_to", "category_id", "client_id", "status", "direction", "import_id", "q"];

export function filtersFrom(search: URLSearchParams): LedgerFilters {
  const f: LedgerFilters = {};
  for (const k of FILTER_KEYS) {
    const v = search.get(k);
    if (v) f[k] = v;
  }
  return f;
}

export function filtersTo(f: LedgerFilters): URLSearchParams {
  const q = new URLSearchParams();
  for (const k of FILTER_KEYS) if (f[k]) q.set(k, f[k] as string);
  return q;
}

/** Ссылка на операции, из которых получена цифра отчета. */
export function ledgerLink(f: LedgerFilters): string {
  const q = filtersTo(f).toString();
  return `/admin/finance/transactions${q ? `?${q}` : ""}`;
}

/** Сумма в рублях со знаком для начального остатка: «-1 500,50» допустим. null: неверный ввод (не округляем). */
export function parseSignedRubles(text: string): number | null {
  const t = text.replace(/[\s  ]/g, "").replace(",", ".");
  const m = /^(-?)(\d{1,13})(?:\.(\d{1,2}))?$/.exec(t);
  if (!m) return null;
  const minor = Number(m[2]) * 100 + Number((m[3] ?? "").padEnd(2, "0"));
  if (!Number.isSafeInteger(minor)) return null;
  return m[1] ? -minor : minor;
}

const ROW_ERRORS: Record<string, string> = {
  amount: "сумма",
  direction: "направление",
  currency: "валюта",
  inn: "ИНН",
  date: "дата",
  columns: "число колонок",
  text: "недопустимые символы",
};
export const rowErrorText = (code: string) => ROW_ERRORS[code] ?? code;

export function ledgerErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "reauth_required":
        return REAUTH_TEXT;
      case "section_closed":
        return "Раздел «ДДС и финансы» вам не открыт. Его открывает суперадмин в «Команде».";
      case "category_direction":
        return "Статья не подходит по направлению: приходу нужна статья поступления, расходу статья выплаты (перевод между счетами подходит всем).";
      case "category_inactive":
        return "Статья выключена. Включите ее на экране «Счета и статьи» или выберите другую.";
      case "transaction_linked":
        return "Операция связана с оплатой клиента. Чтобы сменить клиента, сначала аннулируйте оплату в «Оплатах».";
      case "client_already_set":
        return "Часть платежей уже привязана к другому клиенту. Список обновлен.";
      case "transaction_hidden":
        return "Среди выбранных есть операция скрытого проекта, менять ее может только владелец. Снимите с нее отметку.";
      case "transaction_deleted":
        return "Среди выбранных есть удаленная операция (импорт отменен). Обновите список.";
      case "transaction_not_found":
        return "Операция не найдена. Обновите список.";
      case "category_not_found":
        return "Статья не найдена. Обновите страницу.";
      case "client_not_found":
        return "Клиент не найден. Обновите страницу.";
      case "nothing_to_change":
        return "Выберите, что изменить.";
      case "invalid_note":
        return "В заметке есть недопустимые символы.";
      case "name_taken":
        return "Статья с таким названием уже есть.";
      case "invalid_name":
      case "bad_name":
        return "Название: от 1 до 200 символов в одну строку.";
      case "category_in_use":
        return "У статьи есть операции: направление менять нельзя. Создайте новую статью.";
      case "categories_exist":
        return "Статьи уже есть: стартовый набор добавляется только в пустой список.";
      case "bad_balance":
        return "Начальный остаток указан неверно.";
      case "bad_closed_date":
        return "Последний день счета: не позже сегодняшнего и не раньше даты начального остатка.";
      case "operations_after_closing":
        return "По счету есть операции позже этого дня, возможно, и те, что мы не разобрали. Укажите день последней операции или более поздний.";
      case "account_closed":
        return "В файле есть операции позже дня закрытия счета. Исправьте этот день в «Счетах и статьях» и подтвердите выписку снова.";
      case "account_not_removable":
        return "Убрать можно только счет без номера и операций, которого больше нет в банке. Для остальных укажите последний день счета.";
      case "bad_date":
        return "Дата указана неверно (не раньше 2020 года).";
      case "bad_currency":
        return "Валюта: код из трех латинских заглавных букв, например RUB.";
      case "bad_period":
        return "Период указан неверно.";
      case "period_in_future":
        return "Период выписки заканчивается в будущем.";
      case "period_excludes_rows":
        return "В файле есть операции вне указанного периода выписки.";
      case "period_required":
        return "В файле нет операций: укажите период выписки, тогда отчет покажет, что движения не было.";
      case "needs_profile":
        return "Формат файла не наш шаблон. Скачайте шаблон CSV и перенесите в него операции; формат банка добавим отдельно.";
      case "duplicate_file":
        return "Этот файл уже загружен.";
      case "too_large":
        return "Файл больше 10 МБ.";
      case "too_many_rows":
        return "Слишком много строк. Сузьте фильтр или разбейте файл.";
      case "empty":
        return "Файл пустой.";
      case "bad_encoding":
        return "Файл не в кодировке UTF-8.";
      case "not_parsed":
        return "Импорт уже подтвержден или отменен. Обновите страницу.";
      case "already_rejected":
        return "Импорт уже отменен.";
      case "later_import_overlaps":
        return "Другой импорт этого счета пропустил строки как повторы этого: отмените сначала его.";
      case "file_missing":
      case "file_changed":
        return "Файл импорта на сервере недоступен. Отмените импорт и загрузите файл заново.";
      case "bank_account":
        return "Этот счет ведет банк: файл добавил бы операции второй раз. Так и после отключения банка.";
      case "bank_import":
        return "Эти операции пришли из банка, отменить их нельзя: следующее чтение вернуло бы их.";
      case "bad_filter":
        return "Фильтр указан неверно.";
      case "not_found":
        return "Запись не найдена. Обновите страницу.";
    }
  }
  return aiKeyErrorText(e);
}

/** Почему операции из банка сейчас не обновляются. null: все в порядке. */
export function bankReadProblem(bank: FinOverview["bank"]): string | null {
  switch (bank?.error ?? null) {
    case null:
      return null;
    case "unavailable":
      return "Банк не ответил на последнюю проверку. Повторяем каждые 10 минут, операции не потеряются.";
    case "tls":
      return "Не удалось проверить сертификат банка. Повторяем каждые 10 минут. Если не пройдет за час, напишите разработчику.";
    case "rejected":
      return "Банк не принимает токен. Новый токен вставляет суперадмин: «Telegram-бот», «Приходы на счет».";
    case "key_unreadable":
      return "Сохраненный токен банка не читается. Его заново вставляет суперадмин: «Telegram-бот», «Приходы на счет».";
    case "account":
      return "Операции прочитаны не по всем счетам: причина указана у счета. Пока счет не прочитан, отчеты неполные.";
    default:
      return "Банк ответил не так, как мы ждем: операции не обновились. Напишите разработчику.";
  }
}

/** Пометка у счета, который ведет банк. */
export function bankAccountProblem(bank: FinAccountBank): string | null {
  if (!bank.error) return null;
  if (bank.error === "missing") return "счета больше нет в ответе банка, операции не обновляются. Если счет закрыт, укажите его последний день в «Счетах и статьях»";
  if (bank.error === "bad_answer") return "ответ банка или часть операций не разобрали, данные неполные";
  return "банк не дает выписку по этому счету";
}

/** Остаток по операциям и остаток, который назвал банк, разошлись. null: сошлись или сравнить нельзя. */
export function bankDiff(bank: FinAccountBank, latest: FinOverview["balances"][number]["latest"] | undefined, today: string): number | null {
  if (bank.error || bank.balance_minor === null || !latest || latest.amount_minor === null || latest.end_of !== today) return null;
  return bank.balance_minor === latest.amount_minor ? null : bank.balance_minor - latest.amount_minor;
}

/** Банк назвал счет без номера, а потом перестал: вместо него появился обычный. */
export const isReplaced = (bank: FinAccountBank | null) => bank !== null && !bank.last4 && bank.error === "missing";

export { saveBlob } from "../saveBlob";

/** Месяц из адреса (`?month=2026-11`). Нет, испорчен или позже now: undefined. */
export function monthFrom(params: URLSearchParams, now: string): string | undefined {
  const asked = params.get("month") ?? "";
  return /^20\d\d-(0[1-9]|1[0-2])$/.test(asked) && asked <= now ? asked : undefined;
}
