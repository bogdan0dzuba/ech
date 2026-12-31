// Тексты и правила экрана «Заявки аудита» (Issue #202). Без React и без сети.
import { ApiRequestError, type LeadMail, type LeadStatus } from "../api/types";
import { aiKeyErrorText } from "./aiKeysModel";

export const STATUS_LABEL: Record<LeadStatus, string> = { new: "Новая", in_work: "В работе", done: "Обработана" };
export const KIND_LABEL: Record<string, string> = { telegram: "Telegram", phone: "Телефон" };
export const MAIL_REPORT_LABEL: Record<LeadMail["report"], string> = {
  sent: "отчет отправлен", failed: "отчет не ушел", limited: "отчет не ушел: предел писем", unknown: "ушел ли отчет, неизвестно",
};
/** Можно ли писать человеку о предложениях. Без подтвержденного согласия реклама на почту запрещена законом. */
export const MAIL_NEWS_LABEL: Record<LeadMail["news"], string> = {
  none: "на предложения не соглашался", waiting: "согласие не подтверждено, предложения не слать",
  on: "предложения слать можно", off: "отписался, предложения не слать",
};
export const CONSENT_VERSION_RE = /^\d{4}-\d{2}-\d{2}$/;

/** Следующий шаг по заявке: назад статус не возвращается (сервер ответит bad_transition). */
export function nextStatus(s: LeadStatus | null): { to: "in_work" | "done"; label: string } | null {
  if (s === "new" || s === null) return { to: "in_work", label: "Взять в работу" };
  if (s === "in_work") return { to: "done", label: "Отметить обработанной" };
  return null;
}

/** Дата ГГГГ-ММ-ДД сегодня по местному времени браузера: подсказка для поля «когда пришел отзыв». */
export function todayIso(now: Date = new Date()): string {
  const m = String(now.getMonth() + 1).padStart(2, "0");
  const d = String(now.getDate()).padStart(2, "0");
  return `${now.getFullYear()}-${m}-${d}`;
}

/** Сколько дней осталось хранить заявку (отрицательно: срок вышел, очистка удалит ее при ближайшем прогоне). Нет даты: null. */
export function daysLeft(expires: string | null, now: Date = new Date()): number | null {
  if (!expires) return null;
  const t = Date.parse(expires);
  if (Number.isNaN(t)) return null;
  return Math.ceil((t - now.getTime()) / 86_400_000);
}

export function leadErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "not_found":
        return "Такой заявки уже нет. Обновите список.";
      case "pdf_unavailable":
        return "Возьмите заявку в работу и обновите список.";
      case "not_ready":
        return "Отчет пока не готов. Обновите список позже.";
      case "rate_limited":
        return "Превышен лимит скачиваний. Повторите попытку позже.";
      case "demo_pdf":
        return "В демонстрационном режиме нет файла проверки сайта.";
      case "bad_transition":
        return "Статус можно менять только вперед: новая, в работе, обработана. Обновите список.";
      case "bad_status":
        return "Неверный статус.";
      case "bad_reason":
        return "Неверная причина удаления.";
      case "bad_date":
        return "Дата получения отзыва не может быть в будущем или старше года.";
      case "bad_contact":
        return "Контакт не похож на имя в Telegram (@имя), телефон (+7...) или почту.";
      case "key_unavailable":
        return "На сервере не настроен ключ шифрования: контакты читать нельзя. Напишите разработчику.";
      case "contact_unreadable":
        return "Контакт не расшифровался (ключ шифрования сменили без перешифровки). Заявку можно удалить.";
      case "bad_version":
        return "Версия согласия: дата в формате ГГГГ-ММ-ДД, например 2026-12-10.";
      case "retention_not_running":
        return "Очистка заявок по сроку хранения не отрабатывала последние 48 часов: сбор контактов включить нельзя, пока таймер не работает.";
      case "checklist_incomplete":
        return "Подтвердите все условия из списка.";
    }
  }
  return aiKeyErrorText(e);
}
