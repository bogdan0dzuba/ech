import { ApiRequestError } from "./api/types";

// Коды ошибок входа (?auth_error=<код>): denied, oauth_failed, signup_closed, disabled (docs/CABINET.md, раздел 4). Незнакомый код показываем как есть, без догадок.
const AUTH_ERRORS: Record<string, string> = {
  denied: "Вы не дали доступ в Яндексе. Без него войти нельзя: нажмите кнопку еще раз и подтвердите доступ.",
  oauth_failed: "Вход через Яндекс сейчас не сработал. Попробуйте еще раз чуть позже.",
  disabled: "Этот аккаунт отключен. Напишите нам, если это ошибка.",
  access_denied: "Вы не дали доступ в Яндексе. Без него войти нельзя: нажмите кнопку еще раз и подтвердите доступ.",
  consent_required: "Нужно согласие на обработку персональных данных и оферту.",
  signup_closed: "Регистрация сейчас закрыта. Если вам обещали доступ, напишите нам.",
  state_invalid: "Вход не завершился: ссылка устарела. Нажмите кнопку еще раз.",
  state_expired: "Вход не завершился: ссылка устарела. Нажмите кнопку еще раз.",
  account_disabled: "Этот аккаунт отключен. Напишите нам, если это ошибка.",
};

export function authErrorText(code: string | null): string | null {
  if (!code) return null;
  return AUTH_ERRORS[code] ?? `Не удалось войти (код: ${code.slice(0, 40)}). Попробуйте еще раз.`;
}

/** Понятный текст ошибки запроса. Секреты и тела ответов не показываем. */
export function errorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "owner_only") return "Подключение и сайт меняет только владелец клиента. Попросите его выполнить это действие.";
    if (e.code === "yandex_unavailable") return "Яндекс сейчас не отвечает. Ваше подключение не изменилось: повторите через минуту.";
    if (e.code === "storage_unavailable") return "Хранилище доступов временно недоступно. Подключение не изменилось: повторите позже или напишите нам.";
    if (e.code === "rate_limited") return "Поиск уже запускали пару секунд назад. Подождите 15 секунд и повторите.";
    if (e.code === "not_connected") return "Яндекс еще не подключен. Подключите его в настройках.";
    if (e.code === "reconnect_needed") return "Доступ к Яндексу нужно выдать заново. Подключите его в настройках.";
    if (e.code === "consent_required") return "Нужно согласие на обработку персональных данных.";
    if (e.code === "busy") return "Сервер сейчас занят. Попробуйте через минуту.";
    if (e.code === "oauth_failed") return "Вход через Яндекс сейчас недоступен. Попробуйте позже.";
    if (e.code === "no_client") return "Для вашего аккаунта не найдено рабочее пространство. Напишите нам.";
    if (e.code === "bad_login_url") return "Сервер вернул неожиданный адрес входа. Мы его не открываем. Напишите нам.";
    if (e.code === "network") return "Нет связи с сервером. Проверьте интернет и повторите.";
    if (e.status === 401) return "Сессия закончилась. Войдите заново.";
    if (e.status === 403) return "Нет прав на это действие.";
    if (e.status === 422 || e.status === 400) return "Проверьте введенные данные.";
    if (e.status >= 500) return "Сервер не смог выполнить запрос. Повторите чуть позже.";
    return `Не получилось (код: ${e.code}).`;
  }
  return "Не получилось. Повторите чуть позже.";
}

/** Возврат с подключения Яндекса: ?connect_error=<код>. Незнакомый код показываем как есть. */
const CONNECT_ERRORS: Record<string, string> = {
  denied: "Вы не дали доступ в Яндексе. Без него мы не увидим Метрику и Вебмастер.",
  scopes_missing: "Яндекс выдал не все права: нужны чтение Метрики и Вебмастера. Подключите еще раз и отметьте оба права.",
  session_expired: "Время подключения вышло. Начните еще раз.",
  storage: "Хранилище доступов временно недоступно. Подключение не изменилось: повторите позже.",
  oauth_failed: "Подключение к Яндексу не удалось. Повторите позже.",
};
export function connectErrorText(code: string | null): string | null {
  if (!code) return null;
  return CONNECT_ERRORS[code] ?? `Не удалось подключить Яндекс (код: ${code.slice(0, 40)}).`;
}

/** Код сбоя одного источника в ответе discover (token_rejected, unavailable) в понятный текст. */
export function sourceErrorText(code: string): string {
  if (code === "token_rejected") return "Яндекс отклонил доступ. Подключите Яндекс заново в настройках.";
  if (code === "unavailable") return "Яндекс не ответил. Повторите поиск через минуту.";
  return `Не удалось получить данные (код: ${code.slice(0, 40)}).`;
}
