// Тексты и правила блока «Заявки на удаление данных» в админке (Issue #195, решение 77). Без React и без сети.
import { ApiRequestError } from "../api/types";
import { aiKeyErrorText } from "./aiKeys";

export function deletionAdminErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "super_admin_only":
        return "Решение по заявке принимает только владелец платформы (суперадмин).";
      case "reauth_required":
        return "Для решения войдите заново: нужен вход не позже 10 минут назад.";
      case "reason_required":
        return "Для отказа укажите причину: ее увидит клиент.";
      case "reason_too_long":
        return "Причина слишком длинная: до 500 символов.";
      case "invalid_reason":
        return "В причине есть недопустимые символы.";
      case "bad_transition":
        return "Заявка уже рассмотрена или отозвана клиентом. Обновите список.";
      case "client_gone":
        return "Клиента уже нет в базе: решение по заявке не нужно.";
      case "not_found":
        return "Такой заявки нет. Обновите список.";
    }
  }
  return aiKeyErrorText(e);
}
