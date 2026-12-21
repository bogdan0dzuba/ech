// Версия текста согласия из сборки. При изменении текста согласовать с сервером.
export const TELEGRAM_CONSENT_VERSION = "2026-12-17.1";
export const TELEGRAM_CONSENT_TEXT = "Я разрешаю Echo AI публиковать анонсы моих статей в указанном Telegram-канале от имени моего бота.";

const REASONS: Record<string, string> = {
  connection_changed: "Подключение изменилось. Обновите состояние перед повторной попыткой.",
  site_missing: "Сначала укажите сайт проекта.",
  site_changed: "Адрес сайта изменился. Обновите настройки подключения.",
  bad_token: "Проверьте токен бота из @BotFather.",
  token_invalid: "Telegram отклонил токен. Проверьте его в @BotFather.",
  channel: "Укажите имя, ссылку на публичный канал или числовой ID вида -100… Ссылка-приглашение не подойдет.",
  channel_not_found: "Канал не найден. Проверьте адрес и добавьте бота в канал.",
  not_channel: "Укажите канал Telegram, а не группу или личный чат.",
  bot_not_admin: "Добавьте бота в администраторы канала.",
  no_post_right: "Разрешите боту публикацию сообщений в канале.",
  bot_removed: "Бот больше не имеет доступа к каналу. Проверьте его права.",
  channel_released: "Подключение освобождено после подключения канала другим клиентом. Проверьте канал и бота.",
  channel_taken: "Канал уже подключен к другому клиенту. Проверьте выбранный канал.",
  client: "Подключение отключено вами.",
  network: "Telegram временно недоступен. Повторите проверку позже.",
  busy: "Проверка временно занята. Повторите позже.",
  rate_limited: "Проверять можно раз в 10 секунд. Повторите позже.",
  consent_required: "Для подключения нужно согласие.",
  consent_outdated: "Текст согласия изменился. Обновите страницу и прочитайте его заново.",
  reconnect_needed: "Подключите бота заново.",
  not_connected: "Подключения нет. Обновите состояние.",
  service_hold: "Изменение подключения сейчас недоступно.",
  owner_only: "Подключением управляет только владелец клиента.",
  support_forbidden: "В режиме поддержки изменения недоступны.",
  project_not_found: "Проект недоступен. Выберите проект заново.",
};

export function telegramReason(code: string | null): string | null {
  return code && Object.hasOwn(REASONS, code) ? REASONS[code] : null;
}

export function telegramError(error: unknown): string {
  // Не показываем произвольный ответ сервера: он может содержать введенные данные.
  const code = error && typeof error === "object" && "code" in error && typeof error.code === "string" ? error.code : null;
  return telegramReason(code) ?? "Не удалось выполнить запрос. Обновите состояние подключения и повторите позже.";
}
