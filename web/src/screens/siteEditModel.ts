import { ApiRequestError, type SiteEditField, type SiteEditItem, type SiteEditStatus } from "../api/types";
import { errorText } from "../errors";
import type { Tone } from "../ui/kit";

export const FIELD: Record<SiteEditField, string> = { title: "Заголовок записи", excerpt: "Краткое описание записи" };

/** Состояние правки: подпись и тон. Зеленый только у проверенного на сайте результата. */
export const STATUS: Record<SiteEditStatus, { label: string; tone?: Tone }> = {
  proposed: { label: "Ждет вашего согласия", tone: "accent" },
  applying: { label: "Записывается на сайт", tone: "accent" },
  verified: { label: "Выполнено и проверено", tone: "ok" },
  failed: { label: "Не выполнено, сайт без изменений", tone: "warn" },
  unknown: { label: "Исход неизвестен: нужна проверка", tone: "crit" },
  stale: { label: "Запись изменилась, правка не применена", tone: "warn" },
  rolling_back: { label: "Идет откат или проверка", tone: "accent" },
  rolled_back: { label: "Откат выполнен" },
  rejected: { label: "Отклонено" },
  expired: { label: "Срок согласия вышел" },
};

/** Идет работа на сайте: экран опрашивает сервер. */
export const isBusy = (s: SiteEditStatus): boolean => s === "applying" || s === "rolling_back";

const ERROR_CODE: Record<string, string> = {
  changed_on_site: "Запись на сайте изменили после предпросмотра, мы ее не трогали. Сделайте новое предложение.",
  not_ours: "Запись больше не похожа на опубликованную Echo AI (нет нашей метки или другой адрес), мы ее не трогали.",
  not_published: "Запись не опубликована на сайте, мы ее не трогали.",
  permission_off: "Разрешение на правку выключено, ничего не записано.",
  not_applied: "Сайт не применил правку. Запись осталась прежней.",
  mismatch: "После записи сайт изменил что-то лишнее. Мы вернули прежнее значение поля.",
  reply_lost: "Сайт принял правку, но не ответил вовремя. Мы прочитали запись и проверили результат.",
  changed_since: "Откат не сделан: после нашей правки поле на сайте меняли. Мы не затираем чужие изменения, верните значение вручную.",
  interrupted: "Действие оборвалось. Нажмите «Проверить», мы прочитаем запись на сайте.",
  reply_unconfirmed: "Сайт не ответил вовремя: запись могла дойти позже. Нажмите «Проверить» через минуту, мы прочитаем запись и решим, что на сайте.",
  read_stale: "Сайт принял правку, но при проверке показал прежнее значение (возможно, кеш). Нажмите «Проверить» чуть позже.",
  internal: "Внутренняя ошибка. Нажмите «Проверить»: мы прочитаем запись и определим результат.",
  rollback_unverified: "Не удалось подтвердить возврат прежнего значения. Нажмите «Проверить» или проверьте запись на сайте.",
  diverged: "На сайте третье значение, не наше и не прежнее. Проверьте запись на сайте.",
  already: "Прежнее значение уже стояло на сайте, записывать нечего.",
  no_access: "Доступ к WordPress недоступен или отключен.",
  reconnect_needed: "Доступ к WordPress нужно подключить заново.",
  not_started: "Действие не удалось поставить в очередь. Повторите позже.",
};

/** Причина состояния правки. Коды чтения и записи сайта (read_*, write_*, verify_*, check_*, rollback_*) показываются общим текстом. */
export function editReason(item: Pick<SiteEditItem, "error" | "status">): string | null {
  const code = item.error;
  if (!code) return null;
  if (ERROR_CODE[code]) return ERROR_CODE[code];
  if (/^(read|write|verify|check|rollback)_/.test(code)) return "Сайт не ответил или отказал. Подробности в журнале. Если состояние неизвестно, нажмите «Проверить».";
  return "Причина: " + code.slice(0, 40) + ".";
}

const API_CODE: Record<string, string> = {
  permission_off: "Безопасная правка выключена. Сначала включите ее.",
  confirm_required: "Подтвердите условия, чтобы включить правку.",
  no_site: "Сначала сохраните адрес сайта на странице «Подключения».",
  not_wordpress: "Безопасная правка работает только с сайтом на WordPress.",
  site_changed: "Адрес сайта с тех пор изменился, правку мы не включили. Проверьте адрес и доступ к WordPress на странице «Подключения», затем включите правку снова.",
  no_access: "Подключите доступ к WordPress на странице «Подключения».",
  reconnect_needed: "Доступ к WordPress нужно подключить заново на странице «Подключения».",
  bad_value: "Значение не подходит: одна строка без тегов, не пустая, в пределах длины.",
  no_change: "Такое значение уже стоит на сайте.",
  not_ours: "Эта запись не опубликована Echo AI или изменилась: править ее мы не можем.",
  not_published: "Запись не опубликована на сайте.",
  not_eligible: "Эта запись не подходит для правки.",
  not_found: "Не найдено. Обновите страницу.",
  already_proposed: "По этой записи и полю уже есть предложение, ждущее согласия.",
  too_many_open: "Слишком много предложений ждет согласия. Отклоните ненужные.",
  rate_limited: "Слишком много предложений за час. Повторите позже.",
  daily_limit: "Достигнут предел правок за сутки. Повторите завтра.",
  rollback_limit: "Достигнут предел откатов этой правки или за сутки. Верните значение на сайте вручную или повторите завтра.",
  busy: "Сервер сейчас занят. Повторите через полминуты.",
  preview_changed: "Предпросмотр устарел. Сделайте новое предложение.",
  expired: "Срок согласия вышел. Сделайте новое предложение.",
  not_proposed: "Это предложение уже обработано. Обновите страницу.",
  in_progress: "Сейчас идет другое действие на сайте. Дождитесь его окончания.",
  wrong_state: "В этом состоянии действие недоступно. Обновите страницу.",
  storage_unavailable: "Хранилище секретов недоступно. Повторите позже.",
};

const SITE_REASON: Record<string, string> = {
  auth: "сайт не принял пароль приложения",
  forbidden: "сайт запретил доступ",
  not_found: "запись не найдена",
  rate_limited: "сайт просит подождать",
  server: "ошибка на стороне сайта",
  network: "сайт не ответил",
  tls: "сертификат сайта не прошел проверку",
  resolve: "имя сайта не найдено",
  blocked: "адрес сайта недопустим",
  no_reply: "сайт не ответил вовремя",
  unexpected: "сайт ответил неожиданно",
};

export function editErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "site_error") {
      const reason = e.data.reason ? SITE_REASON[e.data.reason] : undefined;
      return `Не удалось прочитать запись на сайте${reason ? `: ${reason}` : ""}. Ничего не изменено.`;
    }
    if (Object.prototype.hasOwnProperty.call(API_CODE, e.code)) return API_CODE[e.code];
  }
  return errorText(e);
}

export const EVENT: Record<string, string> = {
  permission_on: "Правка включена",
  permission_off: "Правка выключена",
  proposed: "Предложение: прочитали запись, показали «было / станет»",
  approved: "Вы согласовали правку",
  rejected: "Предложение отклонено",
  read_before: "Прочитали запись перед правкой",
  write: "Записали значение на сайт",
  verify: "Проверили запись после правки",
  auto_rollback: "Вернули прежнее значение автоматически",
  rollback_start: "Откат запущен",
  rollback_write: "Записали прежнее значение",
  rollback: "Откат",
  check_start: "Проверка запущена",
  check: "Сверка состояния записи",
  limit: "Предел правок за сутки",
  interrupted: "Действие оборвалось",
  finish: "Действие закончено",
};
