import { ApiRequestError } from "../api/types";
import { errorText, waitText } from "../errors";
import { plural } from "../ui/kit";

// Второй фактор входа админа (Issue #64, docs/ADMIN.md правило 5). Тексты без буквы «ё» и без кодов сервера.

export const SETUP_TITLE = "Подключите приложение для кодов";
export const SETUP_WHY = "Второй фактор добровольный, но рекомендуем его включить: кроме Яндекс ID или почты при входе понадобится код из приложения на телефоне. Подойдет Яндекс Ключ, Google Authenticator, 1Password или другое приложение с кодами TOTP.";
export const SETUP_LATE = "Подключить приложение можно только в первые 10 минут после входа. Войдите заново и сразу вернитесь сюда.";
export const OFF_TEXT = "Не подключено. Вход без кода: второй фактор добровольный.";
export const OFF_REAUTH = "Сервер просит подтвердить вход. Войдите заново и повторите.";
export const DISABLE_HINT = "Отключить можно только кодом из приложения или кодом восстановления. После отключения вход в админку без кода.";
export const CHANGE_LATE = "Окно изменений закрылось: подтвердите вход кодом из приложения в плашке выше и повторите.";
export const BLOCKED_TEXT = "Ввод кода закрыт после 20 неверных кодов подряд: похоже, кто-то подбирает код. Админу приложение сбрасывает суперадмин в «Команде», суперадмину команда на сервере (docs/ADMIN.md, раздел 2в). Затем войдите заново и подключите приложение.";
export const VERIFY_TITLE = "Введите код из приложения";
export const VERIFY_HINT = "Код из 6 цифр меняется каждые 30 секунд. Если телефона нет под рукой, введите один из кодов восстановления.";
export const REAUTH_TEXT = "Для изменений подтвердите вход кодом из приложения.";
export const REAUTH_HINT = "После этого повторите действие.";
/** Только «Защита входа»: свое приложение меняют в первые 10 минут после ввода кода. */
export const OWN_REAUTH_HINT = "Для этого действия код должен быть введен не раньше чем 10 минут назад.";
export const RECOVERY_TITLE = "Сохраните коды восстановления";
export const RECOVERY_HINT = "Каждый код срабатывает один раз вместо кода из приложения. Сохраните их в надежном месте: мы покажем их только сейчас.";
export const LOST_HINT = "Потеряли телефон и коды восстановления: админу приложение сбрасывает суперадмин в разделе «Команда», суперадмину на сервере.";

/** Пробелы и дефисы убираем: приложения показывают «123 456», коды восстановления пишутся «abcde-fghjk». */
export const cleanCode = (v: string) => v.replace(/[\s-]/g, "");

/** context: setup (первое подключение: нужен недавний вход) или change (замена приложения, новые коды: нужен свежий код). */
export function totpErrorText(e: unknown, context: "setup" | "change" = "setup"): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "bad_code": {
        const n = e.data.attempts_left;
        if (n === undefined) return "Код не подошел. Проверьте время на телефоне и введите новый код.";
        return `Код не подошел. ${n % 10 === 1 && n % 100 !== 11 ? "Осталась" : "Осталось"} ${plural(n, "попытка", "попытки", "попыток")} до блокировки на 15 минут.`;
      }
      case "blocked":
        return BLOCKED_TEXT;
      case "locked":
        return e.data.retry_after !== undefined
          ? `Слишком много неверных кодов. Ввод закрыт, повторите через ${waitText(e.data.retry_after)}.`
          : "Слишком много неверных кодов. Ввод временно закрыт.";
      case "reauth_required":
        return context === "change" ? CHANGE_LATE : SETUP_LATE;
      case "setup_expired":
      case "no_pending_setup":
        return "Время подключения вышло. Начните заново: появится новый QR-код.";
      case "totp_setup_required":
        return "Приложение еще не подключено.";
      case "totp_unavailable":
        return "Сервер сейчас не может проверить код. Повторите позже или напишите в поддержку.";
      case "admin_only":
        return "Второй фактор нужен только администраторам.";
      case "totp_not_enrolled":
        return context === "change" ? "Приложение уже отключено." : "У этого админа приложение не подключено.";
      case "cannot_change_self":
        return "Свое приложение меняют в разделе «Защита входа».";
      case "cannot_change_super_admin":
        return "Приложение суперадмина сбрасывается только на сервере.";
    }
  }
  return errorText(e);
}

export const isTotpGate = (e: unknown) => e instanceof ApiRequestError && (e.code === "totp_required" || e.code === "totp_setup_required");
