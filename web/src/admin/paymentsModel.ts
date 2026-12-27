// Логика экрана «Оплаты клиентов» (Issue #93): разбор суммы в копейки без дробных чисел, форматы, тексты.
// Без React и сети. Решает всегда сервер: здесь только удобство и честные подписи («нет данных», а не ноль).
import { ApiRequestError, type ClientPayment, type ClientStatus, type FinCommerce, type FinClient, type FinClientCard, type FinCommerceSummary, type PaymentState } from "../api/types";
import { plural } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeysModel";

export const STATUS_LABEL: Record<ClientStatus, string> = {
  trial: "Пробный",
  active: "Активен",
  suspended: "Приостановлен",
  closed: "Закрыт",
  deleted: "Данные удалены",
};
/** Статусы, которые админ выбирает сам: deleted ставит только исполнение удаления (Issue #627). */
export const STATUSES: ClientStatus[] = ["trial", "active", "suspended", "closed"];

/** Сумма в рублях из поля ввода в копейки. «1 500», «1500,5», «1500.50». Больше двух знаков после запятой, минус,
 * буквы: null (не округляем). Считается строками, без чисел с плавающей точкой. */
export function parseRubles(text: string): number | null {
  const t = text.replace(/[\s  ]/g, "").replace(",", ".");
  const m = /^(\d{1,10})(?:\.(\d{1,2}))?$/.exec(t);
  if (!m) return null;
  const minor = Number(m[1]) * 100 + Number((m[2] ?? "").padEnd(2, "0"));
  return minor > 0 && Number.isSafeInteger(minor) ? minor : null;
}

/** Копейки в «1 500,50 ₽»; для другой валюты код валюты («12,00 USD»): пересчета нет. */
export function fmtMoney(minor: number, currency: string): string {
  const sign = minor < 0 ? "-" : "";
  const abs = Math.abs(minor);
  const whole = Math.floor(abs / 100)
    .toString()
    .replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  const kop = String(abs % 100).padStart(2, "0");
  return `${sign}${whole},${kop} ${currency === "RUB" ? "₽" : currency}`;
}

/** Рубли для списка: целая сумма без «,00», копейки показываются, если они есть. */
export const fmtRub = (minor: number): string => fmtMoney(minor, "RUB").replace(/,00(?=\s)/, "");

/** «2026-12-01» в «01.12.2026» без перевода часовых поясов. Нет даты: «нет данных». */
export function fmtDay(iso: string | null | undefined): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso ?? "");
  return m ? `${m[3]}.${m[2]}.${m[1]}` : "нет данных";
}

export function plusMonthsMinusDay(from: string, months: number): string | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(from);
  if (!m) return null;
  const y = Number(m[1]);
  const mo = Number(m[2]) - 1 + months;
  const day = Number(m[3]);
  const ty = y + Math.floor(mo / 12);
  const tm = mo % 12;
  const last = new Date(Date.UTC(ty, tm + 1, 0)).getUTCDate();
  const d = new Date(Date.UTC(ty, tm, Math.min(day, last)) - 86_400_000);
  return d.toISOString().slice(0, 10);
}

/** Первый день новой оплаты. Пока тариф ждет первой статьи, сервер следующий платеж не называет: берем день после
 * последнего внесенного периода, иначе вторая оплата легла бы поверх первой. */
export function nextPeriodFrom(c: Pick<FinClientCard, "today" | "commerce" | "payments">): string {
  if (c.commerce?.next_payment_on) return c.commerce.next_payment_on;
  if (!c.commerce?.awaits_first_article) return c.today;
  const last = c.payments.filter((p) => !p.voided_at).map((p) => p.period_to).sort().pop();
  return last && last >= c.today ? new Date(Date.parse(last) + 86_400_000).toISOString().slice(0, 10) : c.today;
}

/** Действующие оплаты, чей период пересекается с введенным: показать до отправки и спросить подтверждение. */
export function overlapping(payments: ClientPayment[], from: string, to: string): ClientPayment[] {
  return payments.filter((p) => !p.voided_at && p.period_from <= to && p.period_to >= from);
}

const WAITS = { label: "Оплачен, срок начнется с первой статьи", tone: "ok" } as const;
const waits = (c: FinCommerce | null | undefined) => c?.awaits_first_article === true && c.finance_status === "paid";

export function stateText(s: PaymentState, c?: FinCommerce | null): { label: string; tone?: "ok" | "warn" | "crit" } {
  if (waits(c)) return WAITS;
  switch (s.state) {
    case "paid":
      return { label: `Оплачен до ${fmtDay(s.period_to)}`, tone: "ok" };
    case "expiring":
      return { label: s.days_left === 0 ? "Истекает сегодня" : `Истекает через ${s.days_left ?? "?"} дн.`, tone: "warn" };
    case "upcoming":
      return { label: `Оплачен с ${fmtDay(s.period_from)}` };
    case "expired":
      return { label: `Просрочен с ${fmtDay(nextDay(s.period_to))}${s.next_from ? `, оплачен снова с ${fmtDay(s.next_from)}` : ""}`, tone: "crit" };
    default:
      return { label: "Нет данных" };
  }
}

function nextDay(iso: string | null): string | null {
  if (!iso) return null;
  const t = Date.parse(`${iso}T00:00:00Z`);
  return Number.isNaN(t) ? null : new Date(t + 86_400_000).toISOString().slice(0, 10);
}

export const LINK_LABEL: Record<ClientPayment["link"], string> = {
  none: "Ждет выписки",
  ok: "Подтверждена выпиской",
  mismatch: "Расхождение с выпиской",
  deleted: "Операция удалена, ждет выписки",
};

export function paymentErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "section_closed":
        return "Раздел «ДДС и финансы» вам не открыт. Его открывает суперадмин в «Команде».";
      case "super_admin_only":
        return "Вернуть клиента из статуса «Закрыт» может только суперадмин: он снимает полную остановку по заявке на удаление.";
      case "invalid_amount":
        return "Сумма: больше нуля, в рублях, не больше двух знаков после запятой.";
      case "invalid_currency":
        return "Валюта: код из трех латинских заглавных букв, например RUB.";
      case "invalid_period":
        return "Период: даты «с» и «по», «по» не раньше «с», не длиннее трех лет, не раньше 2020 года.";
      case "invalid_paid_on":
        return "Дата оплаты указана неверно.";
      case "paid_on_in_future":
        return "Дата оплаты в будущем. Оплату вносим, когда она уже прошла.";
      case "period_overlap":
        return "Период пересекается с другой оплатой клиента. Проверьте и подтвердите пересечение.";
      case "invalid_product_label":
        return "Метка продукта: до 200 символов в одну строку.";
      case "invalid_note":
        return "В заметке есть недопустимые символы.";
      case "invalid_status":
        return "Такого статуса нет.";
      case "status_unchanged":
        return "У клиента уже этот статус.";
      case "client_deleted":
        return "Данные клиента удалены по заявке: статус и оплаты больше не меняются, прежние записи хранятся для учета.";
      case "reason_required":
        return "Укажите причину аннулирования.";
      case "invalid_reason":
        return "Причина: до 500 символов в одну строку.";
      case "already_voided":
        return "Оплата уже аннулирована. Обновите страницу.";
      case "payment_voided":
        return "Аннулированную оплату нельзя связать с выпиской.";
      case "already_linked":
        return "Оплата уже связана с операцией. Чтобы исправить связь, аннулируйте запись и внесите новую.";
      case "transaction_taken":
        return "Эта операция уже связана с другой оплатой.";
      case "transaction_not_found":
        return "Операция выписки не найдена.";
      case "transaction_deleted":
        return "Операция удалена (импорт выписки отменен).";
      case "transaction_not_income":
        return "Это расход, а не поступление.";
      case "client_mismatch":
        return "Операция отмечена другим клиентом.";
      case "not_found":
        return "Запись не найдена. Обновите страницу.";
    }
  }
  return aiKeyErrorText(e);
}

/** Финансовый статус клиента (решение 945, п. 4): назначенный тариф без оплаты на сегодня это «Ожидается оплата». */
export function financeText(c: FinCommerce | null | undefined): { label: string; tone?: "ok" | "warn" | "crit"; next?: string; beyond?: string } {
  if (!c) return { label: "Нет данных" };
  const t = financeLabel(c);
  return c.paid_beyond_term_until ? { ...t, beyond: `Оплачено сверх срока договора до ${fmtDay(c.paid_beyond_term_until)}` } : t;
}

function financeLabel(c: FinCommerce): { label: string; tone?: "ok" | "warn" | "crit"; next?: string } {
  const next = c.next_payment_on ? `Следующий платеж: ${fmtDay(c.next_payment_on)}` : undefined;
  switch (c.finance_status) {
    case "unissued":
      return { label: c.domain_move === "cancelled" ? "Переход отменен" : "Доступ на новый домен не выдан", tone: "warn" };
    case "no_tariff":
      return { label: "Тариф не назначен" };
    case "awaiting_payment":
      return { label: "Ожидается оплата", tone: "warn", next };
    case "paid":
      if (waits(c)) return WAITS;
      return { label: `Оплачено до ${fmtDay(c.paid_until)}`, tone: "ok", next };
    case "expiring":
      return { label: `Заканчивается ${fmtDay(c.paid_until)}`, tone: "warn", next };
    case "overdue":
      return { label: "Просрочено", tone: "crit", next };
    case "free":
      return { label: "Бесплатно" };
    case "ended":
      return { label: "Договор завершен" };
  }
}

/** Тариф заменили, а оплачен еще прежний: что было и что стало. Решает сотрудник с финансами, запрета нет. */
export function upgradeText(c: FinCommerce | null | undefined): string | null {
  const u = c?.upgrade;
  if (!u) return null;
  const terms = (price: number | null, n: number) => `${price === null ? "цена не задана" : fmtRub(price)}, ${plural(n, "статья", "статьи", "статей")} в месяц`;
  return `Тариф заменили ${fmtDay(u.changed_on)}. Оплачен «${u.title}»: ${terms(u.price_minor, u.articles_per_month)}. Сейчас ${terms(c.price_minor, u.new_articles_per_month)}.`;
}

/** Строка показателей по договорам: обещанные деньги, не поступившие. Пустое значение «нет данных», не ноль. */
export function commerceSummaryText(s: FinCommerceSummary | null): string | null {
  if (!s) return null;
  const rub = (m: number) => fmtMoney(m, "RUB");
  const parts = [
    `Сайтов с действующим договором: ${s.paying}`,
    `сумма договоров в месяц: ${s.paying > 0 && s.paying === s.price_missing ? "нет данных" : rub(s.mrr_minor)}`,
    `средняя цена сайта: ${s.avg_minor === null ? "нет данных" : rub(s.avg_minor)}`,
    `ожидается за 30 дней: ${rub(s.expected_30d_minor)}`,
  ];
  if (s.price_missing) parts.push(`цена не задана: ${s.price_missing}`);
  if (s.internal) parts.push(`внутренних проектов вне расчета: ${s.internal}`);
  return `${parts.join(", ")}. Поступления учитываются отдельно по выпискам.`;
}

/** Одна метка оплаты. Без тарифа или без ответа по договору говорит сам оплаченный период. */
export function payBadge(c: Pick<FinClient, "payment" | "commerce">): { label: string; tone?: "ok" | "warn" | "crit"; note?: string } {
  const f = c.commerce;
  if (!f || f.finance_status === "no_tariff") {
    return c.payment.state === "no_data" ? { label: f ? "Оплат нет" : "Нет данных" } : stateText(c.payment, f);
  }
  const t = financeText(f);
  // доступ к новому домену не выдан, но деньги уже пришли: оплаченный период не теряем
  if (f.finance_status === "unissued") return { ...t, note: c.payment.state === "no_data" ? undefined : stateText(c.payment, f).label };
  const due = f.finance_status === "overdue" || f.finance_status === "awaiting_payment" ? f.next_payment_on : null;
  // внесенный период, который не закрывает первый день договора, остается виден: деньги пришли
  const got = f.finance_status !== "paid" && f.finance_status !== "expiring" && c.payment.state === "paid" ? stateText(c.payment, f).label : null;
  return { label: t.label, tone: t.tone, note: t.beyond ?? ([due && `Платеж с ${fmtDay(due)}`, got].filter(Boolean).join(". ") || undefined) };
}
