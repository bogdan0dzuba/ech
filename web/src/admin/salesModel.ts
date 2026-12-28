// Тексты и правила раздела «Продажи» (решение 1052). Без React и без сети.
import { ApiRequestError, type AuditLead, type LeadStatus } from "../api/types";
import { daysLeft, leadErrorText } from "./leadsModel";
import type { NewLead, SaleEvent, SaleReason, SaleResult, SaleSource, SalesQuery } from "./salesTypes";

export const RESULTS: Record<SaleResult, string> = {
  no_answer: "Не дозвонились", callback: "Просит перезвонить", interested: "Есть интерес",
  report_sent: "Отчет отправлен", declined: "Отказ",
};
export const REASONS: Record<SaleReason, string> = {
  budget: "Цена", timing: "Не подходит срок", no_need: "Нет потребности",
  other_supplier: "Выбран другой подрядчик", not_given: "Причину не назвали",
};
export const SOURCES: Record<SaleSource, string> = {
  call: "Позвонил", telegram: "Написал в Telegram", referral: "Рекомендация", event: "Мероприятие", other: "Другое",
};
export const STAGE_TONE: Record<LeadStatus, "warn" | "accent" | "ok"> = { new: "warn", in_work: "accent", done: "ok" };
export const NOTE_MAX = 2000;
export const STEP_MAX = 200;

export const isManual = (lead: AuditLead) => lead.consent_version === "manual";
export const isExpired = (lead: AuditLead) => (daysLeft(lead.expires_at) ?? 1) <= 0;
/** Имя в Telegram форма сайта принимает с согласия этой даты (audit_leads.TELEGRAM_SINCE). Более раннюю заявку с Telegram
 *  сервер вести не дает: по ней доступны только контакт, этап и удаление. */
const TELEGRAM_SINCE = "2026-12-28";
export const isWorkable = (lead: AuditLead) =>
  isManual(lead) || (!!lead.consent_version && (lead.contact_kind === "phone" || lead.consent_version >= TELEGRAM_SINCE));
/** Переговоры (заметки, шаг, отчет) открываются после «Взять в работу». */
export const hasTalks = (lead: AuditLead) =>
  isWorkable(lead) && !isExpired(lead) && (lead.status === "in_work" || lead.status === "done");
export const isChecking = (lead: AuditLead) => lead.report_status === "queued" || lead.report_status === "running";
export const hasReport = (lead: AuditLead) => lead.report_status === "done" && lead.site_status !== "unavailable";

export function personName(who: { me: string; names: Record<string, string> }, id: string | null, none = "Без ответственного"): string {
  if (!id) return none;
  return who.names[id] || (id === who.me ? "Вы" : "Сотрудник");
}

const moscow = (iso: string) => {
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? null : at.toLocaleDateString("sv-SE", { timeZone: "Europe/Moscow" });
};
/** День ГГГГ-ММ-ДД словами относительно сегодняшнего дня по Москве. */
export function dayText(day: string, today: string): string {
  const shift = Math.round((Date.parse(day) - Date.parse(today)) / 86_400_000);
  if (shift === 0) return "Сегодня";
  if (shift === 1) return "Завтра";
  if (shift === -1) return "Вчера";
  return day.split("-").reverse().join(".");
}
export function whenText(iso: string | null, today: string): string {
  const day = iso && moscow(iso);
  return day ? dayText(day, today) : "нет данных";
}

export const FILTERS: { group?: string; boardless?: true; items: [string, string][] }[] = [
  { items: [["", "Все заявки"], ["owner:me", "Мои"], ["due:now", "На сегодня и раньше"], ["owner:none", "Без ответственного"], ["kind:phone", "Телефон"], ["kind:telegram", "Telegram"]] },
  { group: "Этап", boardless: true, items: [["status:new", "Новые"], ["status:in_work", "В работе"], ["status:done", "Обработанные"]] },
  { group: "Результат", items: Object.entries(RESULTS).map(([id, label]) => [`result:${id}`, label]) },
];
/** Отбор из списка: «поле:значение». «Мои» сервер принимает только своим идентификатором, поэтому подставляем его здесь. */
export function filterQuery(filter: string, me: string | null): SalesQuery {
  const [field, value] = filter.split(":");
  if (!field || !value || (value === "me" && !me)) return {};
  return { [field]: value === "me" ? me : value };
}

/** Имя сайта из введенного адреса: им ищут, поэтому без страницы и меток. */
export const siteName = (address: string) =>
  address.trim().replace(/^https?:\/\//i, "").replace(/^www\./i, "").split(/[/?#]/)[0].slice(0, 100);

/** Телефон или имя в Telegram одним полем: буквы, @ или ссылка t.me значат Telegram. */
export const contactKind = (value: string): NewLead["contact_kind"] => (/[a-zа-я@_]/i.test(value) ? "telegram" : "phone");

/** Что произошло, одной строкой. events: вся история, новые сверху; at: место записи в ней. */
export function eventText(events: SaleEvent[], at: number, who: { me: string; names: Record<string, string> }): string {
  const event = events[at];
  const parts: string[] = [];
  if (event.kind === "start") {
    const again = events.slice(at + 1).some((e) => e.kind === "start");
    parts.push(again ? "Возвращена в работу" : event.source ? `Заявка внесена вручную · ${SOURCES[event.source]}` : "Взята в работу");
  }
  if (event.kind === "finish") parts.push("Отмечена обработанной");
  if (event.kind === "link") parts.push("Связана с клиентом");
  if (event.kind === "unlink") parts.push("Связь с клиентом снята");
  if (event.kind === "contact" && event.result) parts.push(RESULTS[event.result]);
  if (event.kind === "contact" && event.reason) parts.push(REASONS[event.reason]);
  if (event.kind === "plan" || event.kind === "contact") {
    if (event.owner_id !== events[at + 1]?.owner_id) parts.push(`Ответственный: ${personName(who, event.owner_id)}`);
    if (event.next_on) parts.push(`Связаться ${event.next_on.split("-").reverse().join(".")}`);
    if (event.step) parts.push(event.step);
  }
  return parts.join(" · ") || "Срок и следующий шаг сняты";
}

export function salesErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "lead_exists": return "Заявка с этим сайтом и контактом уже есть. Найдите ее поиском.";
      case "bad_contact": return "Проверьте контакт: телефон с кодом, например +7 999 000-00-00, или @имя в Telegram.";
      case "bad_url": return "Нужен адрес сайта, например company.ru.";
      case "rate_limited": return "Слишком много запросов подряд. Повторите позже.";
      case "busy": return "Сейчас проверяется много сайтов. Повторите через минуту.";
      case "already_checked": return "Отчет уже готов. Обновите страницу.";
      case "check_running": return "Проверка уже идет.";
      case "stale_sale": case "already_linked": return "Заявку только что изменил другой сотрудник. Проверьте свежие данные и сохраните еще раз.";
      case "bad_transition": return "Этап заявки уже изменил другой сотрудник. Показали свежие данные.";
      case "lead_changed": return "Заявка изменилась. Обновите список.";
      case "bad_note": return `Заметка: от 1 до ${NOTE_MAX} знаков.`;
      case "bad_step": return `Следующий шаг: до ${STEP_MAX} знаков.`;
      case "not_your_note": return "Чужую заметку изменить нельзя.";
      case "note_not_found": return "Этой заметки уже нет.";
      case "bad_result": return "Для повторного звонка укажите дату, для отказа выберите причину.";
      case "bad_next_date": return "Дата: от сегодняшнего дня до конца хранения заявки.";
      case "bad_owner": return "Этот сотрудник больше не работает с заявками. Выберите другого.";
      case "project_unavailable": return "Этот клиент недоступен. Выберите другого.";
    }
  }
  return leadErrorText(e);
}
