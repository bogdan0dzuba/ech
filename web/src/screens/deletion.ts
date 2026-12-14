// Тексты и правила карточки «Удаление данных» в настройках (Issue #195, решение 79). Без React и без сети.
import { ApiRequestError, type DeletionStatus } from "../api/types";
import { errorText } from "../errors";

/** Слово, которое владелец вводит для подтверждения. Сервер сравнивает без учета регистра и лишних пробелов. */
export const CONFIRM_WORD = "удалить";
export const isConfirmWord = (v: string) => v.trim().replace(/\s+/g, " ").toLowerCase() === CONFIRM_WORD;

export const DELETION_STATUS: Record<DeletionStatus, { label: string; tone?: "ok" | "warn" | "crit" }> = {
  new: { label: "На рассмотрении", tone: "warn" },
  approved: { label: "Одобрена", tone: "warn" },
  done: { label: "Исполнена", tone: "ok" },
  declined: { label: "Отклонена" },
  withdrawn: { label: "Отозвана" },
};

/** Подать новую заявку можно, если действующей нет: ее не было, ее отозвали или отклонили. */
export const canRequestAgain = (s: DeletionStatus | null) => s === null || s === "declined" || s === "withdrawn";

export function deletionErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "confirm_required":
        return "Введите слово «удалить», чтобы подтвердить заявку.";
      case "already_requested":
        return "Заявка уже подана и еще действует. Обновите страницу.";
      case "reauth_required":
        return "Для подачи или отзыва заявки войдите заново: нужен вход не позже 10 минут назад. Если вы админ с приложением для кода, подтвердите вход кодом в «Защите входа».";
      case "too_many_requests":
        return "Сегодня уже подано слишком много заявок. Повторите завтра или напишите нам.";
      case "not_withdrawable":
        return "Одобренную заявку здесь отозвать нельзя. Напишите нам, и мы остановим удаление.";
      case "owner_only":
        return "Заявку подает и отзывает только владелец клиента.";
      case "not_found":
        return "Действующей заявки уже нет. Обновите страницу.";
      case "support_forbidden":
      case "support_read_only":
        return "В режиме просмотра заявку подать нельзя.";
    }
  }
  return errorText(e);
}

export const isReauthError = (e: unknown) => e instanceof ApiRequestError && e.code === "reauth_required";
