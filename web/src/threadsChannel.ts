import { CONNECTION_CHANGED } from "./expectedSite";
import type { ThreadsAccess } from "./api/types";

// Версия текста согласия из сборки. При изменении текста менять вместе с сервером (threads_access.CONSENT_VERSION).
export const THREADS_CONSENT_VERSION = "2026-12-28.1";
export const THREADS_CONSENT_TEXT = "Подключая, вы разрешаете Echo AI публиковать в этом профиле посты о новых статьях после их выхода на сайте. Отключить можно в любой момент. Threads принадлежит компании Meta, ее деятельность в России запрещена.";

const REASONS: Record<string, string> = {
  token_invalid: "Threads больше не принимает доступ: его отозвали или он истек. Подключите профиль заново.",
  no_publish_right: "Echo AI не разрешено публиковать в этом профиле. Подключите его заново и оставьте все разрешения включенными.",
  profile_taken: "Этот профиль уже подключен к другому проекту. Сначала отключите его там.",
  profile_released: "Этот профиль подключили к другому проекту.",
  denied: "Вы не дали разрешение в Threads. Профиль не подключен.",
  refused: "Threads не подтвердил вход. Попробуйте подключить еще раз.",
  oauth_failed: "Вход в Threads не завершился. Попробуйте подключить еще раз.",
  session_expired: "Вход в кабинет закончился, пока был открыт Threads. Подключите профиль еще раз.",
  storage: "Не получилось сохранить доступ. Повторите позже.",
  not_configured: "Подключение Threads еще не настроено.",
  no_site: "Сначала укажите адрес сайта проекта.",
  not_open: "Подключение Threads скоро откроется.",
  network: "Threads не отвечает. Повторите позже.",
  rate_limited: "Слишком часто. Повторите через 10 секунд.",
  consent_required: "Нужно согласие на публикации.",
  consent_outdated: "Кабинет обновился. Перезагрузите страницу.",
  connection_changed: CONNECTION_CHANGED,
  not_connected: "Профиль не подключен.",
  service_hold: "Проект остановлен, подключить профиль нельзя.",
  owner_only: "Профилем управляет владелец проекта.",
  support_forbidden: "В режиме поддержки изменения недоступны.",
  project_not_found: "Проект недоступен. Выберите его заново.",
};

export function threadsReason(code: string | null): string | null {
  return code && Object.hasOwn(REASONS, code) ? REASONS[code] : null;
}

export function threadsError(error: unknown): string {
  // произвольный ответ сервера не показываем
  const code = error && typeof error === "object" && "code" in error && typeof error.code === "string" ? error.code : null;
  return threadsReason(code) ?? "Не получилось. Повторите позже.";
}

/** Подключить сейчас нельзя (threads_access.OPEN, нет приложения Meta): карточки нет, пока профиль не подключен. */
export function threadsHidden(data: ThreadsAccess | null): boolean {
  return data !== null && data.status === "none" && !(data.available && data.ready);
}
