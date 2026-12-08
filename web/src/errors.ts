import { ApiRequestError } from "./api/types";

// Коды ошибок входа (?auth_error=<код>) заданы сервером. Незнакомый код показываем как есть, без догадок.
const AUTH_ERRORS: Record<string, string> = {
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
    if (e.code === "network") return "Нет связи с сервером. Проверьте интернет и повторите.";
    if (e.status === 401) return "Сессия закончилась. Войдите заново.";
    if (e.status === 403) return "Нет прав на это действие.";
    if (e.status === 422 || e.status === 400) return "Проверьте введенные данные.";
    if (e.status >= 500) return "Сервер не смог выполнить запрос. Повторите чуть позже.";
    return `Не получилось (код: ${e.code}).`;
  }
  return "Не получилось. Повторите чуть позже.";
}
