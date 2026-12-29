// Логика экрана «Telegram-бот»: проверка токена, тексты состояния и ошибок. Без React, без обращений к сети.
// Сам токен здесь только проходит через функции и нигде не сохраняется, не логируется и не попадает в адрес.
import { ApiRequestError, type NotifyBot } from "../api/types";

/** Формат токена BotFather: число, двоеточие, 30+ знаков. Совпадает с проверкой сервера; решает все равно сервер. */
export const TOKEN_RE = /^\d{5,}:[A-Za-z0-9_-]{30,}$/;

export function validateToken(raw: string): string | null {
  const v = raw.trim();
  if (!v) return "Вставьте токен бота.";
  if (!TOKEN_RE.test(v)) return "Токен не похож на токен BotFather: число, двоеточие и длинный набор букв и цифр. Скопируйте его из ответа @BotFather целиком.";
  return null;
}

export type BotState = { tone: "ok" | "warn" | "crit" | undefined; label: string; hint: string };

/** Одно слово для значка и пояснение. Нет данных от Telegram = «Состояние неизвестно», не «все хорошо». */
export function botState(b: NotifyBot): BotState {
  if (!b.configured) return { tone: undefined, label: "Не настроен", hint: "Анонсы и сводки не уходят: токен бота не введен." };
  const w = b.webhook;
  if (b.status === "failed" || w?.state === "failed")
    return { tone: "crit", label: "Webhook не подключен", hint: "Токен сохранен, но Telegram не принял адрес webhook. Нажмите «Сохранить» с тем же токеном, чтобы повторить." };
  if (w?.state === "key_unreadable") return { tone: "crit", label: "Токен не читается", hint: "Сохраненный токен не расшифровался. Вставьте токен заново." };
  if (!w || w.state === "unavailable") return { tone: "warn", label: "Состояние неизвестно", hint: "Telegram не ответил на проверку. Нажмите «Проверить» позже." };
  if (w.state === "ok" && w.url_ours === false) return { tone: "crit", label: "Webhook чужой", hint: "В Telegram указан не наш адрес webhook. Вставьте токен заново: адрес будет подключен." };
  if (w.last_error_at && w.last_error_message) return { tone: "warn", label: "Работает с ошибками", hint: "Telegram сообщает об ошибке доставки на наш адрес." };
  return { tone: "ok", label: "Бот работает", hint: "Клиенты могут подключать каналы и чаты." };
}

export const REAUTH_TEXT = "Для изменения токена подтвердите вход кодом из приложения.";

/** Ошибка запроса к админке бота по-русски. Тело ответа и сам токен не показываем. */
export function notifyBotErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "admin_only":
        return "Раздел только для администраторов.";
      case "super_admin_only":
        return "Менять токен бота может только суперадмин.";
      case "section_closed":
        return "Суперадмин не открыл вам этот раздел.";
      case "reauth_required":
        return REAUTH_TEXT;
      case "bad_token":
        return "Токен не подходит: скопируйте его из ответа @BotFather целиком.";
      case "token_rejected":
        return "Telegram не принял этот токен. Проверьте, что он не отозван (@BotFather, /mybots), и вставьте актуальный.";
      case "telegram_unavailable":
        return "Telegram сейчас не отвечает. Ничего не изменилось: повторите через минуту.";
      case "changed_concurrently":
        return "Другой администратор только что изменил токен. Обновите страницу и проверьте состояние.";
      case "not_configured":
        return "Бот уже удален. Обновите страницу.";
      case "not_linked":
        return "Чат еще не привязан.";
      case "topic_link_bad":
        return "Это не похоже на ссылку темы. Нужна ссылка вида t.me/c/1234567890/77.";
      case "topic_other_group":
        return "Ссылка ведет в другую группу. Скопируйте ссылку темы из подключенной группы.";
      case "topic_not_found":
        return "Такой темы в группе нет. Скопируйте ссылку самой темы, а не сообщения из общего чата.";
      case "topic_closed":
        return "Эта тема закрыта. Откройте ее в Telegram или выберите другую.";
      case "topic_refused":
        return "Бот не может писать в эту тему. Проверьте, что он в группе и ему разрешены сообщения.";
      case "no_topics":
        return "В этой группе темы не включены. Их включает владелец группы в ее настройках в Telegram.";
      case "chat_moved":
        return "Чат только что сменили. Обновите страницу и проверьте, куда пишет бот.";
      case "bank_not_picked":
        return "В этом токене нет счета, который вы выбрали. Токен не сохранен. Выпустите токен с этим счетом или сначала отметьте другие счета.";
      case "bad_accounts":
        return "Отметьте хотя бы один счет в «Получать» и в «Показывать». Если список счетов изменился, обновите страницу.";
      case "bank_not_configured":
        return "Сначала вставьте токен банка.";
      case "bank_rejected":
        return "Банк не принял токен. Проверьте, что он скопирован целиком, открывает просмотр счетов и выписки и не ограничен чужим адресом.";
      case "bank_refused":
        return "Банк принял токен, но не дает выписку. Выпустите токен с просмотром счетов и выписки.";
      case "bank_unavailable":
        return "Банк сейчас не отвечает. Токен не сохранен: повторите через несколько минут.";
      case "bank_tls":
        return "Не удалось проверить сертификат банка, поэтому токен ему не отправлен и не сохранен. Напишите разработчику.";
      case "bank_bad_answer":
        return `Банк ответил не так, как мы ждем. Токен не сохранен. Пришлите разработчику снимок этой строки, сумм и номеров в ней нет: ${e.data.shape || "вид ответа неизвестен"}.`;
      case "invalid_request":
        return "Проверьте токен: он заполнен неверно.";
      case "storage_unavailable":
        return "На сервере не настроен ключ шифрования: токен сейчас сохранять и читать нельзя. Напишите разработчику.";
      case "network":
        return "Нет связи с сервером. Проверьте интернет и повторите.";
      case "bad_response":
        return "Сервер ответил неожиданно. Повторите позже.";
    }
    if (e.status === 401) return "Сессия закончилась. Войдите заново.";
    if (e.status === 403) return "Нет прав на это действие.";
    if (e.status >= 500) return "Сервер не смог выполнить запрос. Повторите чуть позже.";
    return `Не получилось (код: ${e.code.slice(0, 40)}).`;
  }
  return "Не получилось. Повторите чуть позже.";
}

export const isReauth = (e: unknown) => e instanceof ApiRequestError && e.code === "reauth_required";
export const isSectionClosed = (e: unknown) => e instanceof ApiRequestError && e.code === "section_closed";
export const isAdminOnly = (e: unknown) => e instanceof ApiRequestError && e.code === "admin_only";

/** Ссылка на бота в Telegram по имени @name. Незнакомый вид имени: ссылки нет. */
export function botLink(name: string | null): string | null {
  const m = /^@([A-Za-z][A-Za-z0-9_]{2,31})$/.exec(name ?? "");
  return m ? `https://t.me/${m[1]}` : null;
}
