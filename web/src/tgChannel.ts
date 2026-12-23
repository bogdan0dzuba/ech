import { CONNECTION_CHANGED } from "./expectedSite";
// Версия текста согласия из сборки. При изменении текста менять вместе с сервером (tg_channel.CONSENT_VERSION).
export const TELEGRAM_CONSENT_VERSION = "2026-12-21.1";
/** Событие окна: клиент продвинулся в подключении канала по ссылке, карточке канала перечитать состояние. */
export const TELEGRAM_CHANGED = "echo-telegram-changed";
export const TELEGRAM_CONSENT_TEXT = "Вы разрешаете Echo AI публиковать в этом канале анонсы новых статей после их выхода на сайте. Отключить можно в любой момент.";

const REASONS: Record<string, string> = {
  bot_unavailable: "Бот Echo AI сейчас недоступен. Повторите позже.",
  code_expired: "Код устарел или уже использован. Получите новый.",
  channel_not_found: "Бот не видит канал. Добавьте его в администраторы.",
  not_channel: "Это группа, а нужен канал.",
  bot_not_admin: "Бот не администратор канала. Добавьте его.",
  no_post_right: "Дайте боту право «Публикация сообщений».",
  bot_removed: "Бота убрали из канала.",
  bot_changed: "У Echo AI новый бот. Подключите канал заново.",
  channel_released: "Этот канал подключили к другому проекту.",
  channel_taken: "Канал уже подключен к другому проекту. Отключите его там или уберите бота из канала и добавьте снова.",
  network: "Telegram не отвечает. Повторите позже.",
  busy: "Сейчас много проверок. Повторите через 10 секунд.",
  rate_limited: "Слишком часто. Повторите через 10 секунд.",
  consent_required: "Нужно согласие на публикации.",
  consent_outdated: "Кабинет обновился. Перезагрузите страницу.",
  autopost_changed: "Сайт, канал или настройка анонсов изменились. Проверьте и нажмите еще раз.",
  reconnect_needed: "Подключите канал заново.",
  connection_changed: CONNECTION_CHANGED,
  not_connected: "Канал не подключен.",
  service_hold: "Проект остановлен, подключить канал нельзя.",
  owner_only: "Каналом управляет владелец проекта.",
  support_forbidden: "В режиме поддержки изменения недоступны.",
  project_not_found: "Проект недоступен. Выберите его заново.",
};

export function telegramReason(code: string | null): string | null {
  return code && Object.hasOwn(REASONS, code) ? REASONS[code] : null;
}

export function telegramError(error: unknown): string {
  // произвольный ответ сервера не показываем
  const code = error && typeof error === "object" && "code" in error && typeof error.code === "string" ? error.code : null;
  return telegramReason(code) ?? "Не получилось. Повторите позже.";
}
