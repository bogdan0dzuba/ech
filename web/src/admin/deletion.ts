// Тексты и правила блока «Заявки на удаление данных» в админке (Issue #195, решение 79). Без React и без сети.
import { ApiRequestError, type HoldProcess } from "../api/types";
import { aiKeyErrorText } from "./aiKeysModel";
import { REAUTH_TEXT } from "./totpModel";

export function deletionAdminErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "super_admin_only":
        return "Решение по заявке принимает только владелец платформы (суперадмин).";
      case "reauth_required":
        return REAUTH_TEXT;
      case "reason_required":
        return "Для отказа укажите причину: ее увидит клиент.";
      case "reason_too_long":
        return "Причина слишком длинная: до 500 символов.";
      case "invalid_reason":
        return "В причине есть недопустимые символы.";
      case "bad_transition":
        return "Заявка уже в другом состоянии: рассмотрена, отозвана клиентом или еще не одобрена. Обновите список.";
      case "client_gone":
        return "Клиента уже нет в базе: решение по заявке не нужно.";
      case "not_found":
        return "Такой заявки нет. Обновите список.";
    }
  }
  return aiKeyErrorText(e);
}

/** Подписи процессов, которые останавливает service_hold (Issue #627, docs/DATA-DELETION.md, раздел 4.1). Коды закрытый список сервера. */
export const HOLD_PROCESS: Record<HoldProcess, string> = {
  publisher: "публикация статей",
  site_edit: "правки сайта",
  indexnow: "IndexNow",
  generation: "выгрузка плана и брифа для генерации",
  import: "импорт статей",
  metrika: "сбор Метрики",
  webmaster: "сбор Вебмастера",
  google: "сбор Google",
  article_results: "результаты статей",
  token_health: "проверка токенов",
  notify: "сводки в Telegram",
  reports: "отчеты за неделю и месяц",
};

/** Причина остановки словами для оператора; неизвестный код показывается как есть кодом, а не выдумывается. */
export const HOLD_REASON: Record<string, string> = {
  deletion_request: "заявка на удаление ждет решения",
  deletion_overdue: "заявка без решения дольше срока ответа",
  deletion_approved: "заявка одобрена, исполнения еще не было",
  closed: "клиент закрыт",
  suspended: "клиент приостановлен",
  deleted: "клиент удален",
};

export const holdList = (items: HoldProcess[]): string => (items.length ? items.map((p) => HOLD_PROCESS[p]).join(", ") : "ничего");
