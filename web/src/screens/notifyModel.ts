// Логика экрана «Уведомления»: подписи, статусы чатов и тексты ошибок. Без React, без обращений к сети.
import { ApiRequestError, type NotifyChat, type NotifyFrequency, type NotifyKind, type NotifyPurpose } from "../api/types";

/** Время слотов по Москве, как на сервере (docs/TELEGRAM-NOTIFY.md, «Расписание»). */
export const FREQUENCY_LABEL: Record<NotifyFrequency, string> = {
  daily1: "Раз в день, в 10:00",
  daily2: "Два раза в день, в 10:00 и 18:00",
  daily3: "Три раза в день, в 9:00, 14:00 и 19:00",
  weekly: "Раз в неделю, в понедельник в 10:00",
};
export const FREQUENCY_NOTE = "время московское";

export const KIND_LABEL: Record<NotifyKind, string> = {
  published: "Опубликованные статьи",
  awaiting: "Статьи на согласовании и план на месяц",
  connections: "Подключения, которым нужно действие",
  weekly_report: "Недельный отчет по сайту",
  monthly_report: "Месячный отчет по сайту",
  positions: "Позиции в поиске",
};
/** Пояснение только там, где из названия не видно, что придет. */
export const KIND_HINT: Partial<Record<NotifyKind, string>> = {
  awaiting: "План на месяц: когда он готов или ждет вашего согласования.",
  weekly_report:
    "Со среды по пятницу, независимо от выбора «Как часто». Показы и клики Яндекса, визиты, заявки, вышедшие статьи. Числа видят все участники чата.",
  monthly_report: "В начале месяца, с 3 по 10 число, независимо от выбора «Как часто». Те же числа за месяц. Их видят все участники чата.",
};

export const PURPOSE_LABEL: Record<NotifyPurpose, string> = { private: "Личный чат", group: "Группа", channel: "Канал" };
export const PURPOSE_HINT: Partial<Record<NotifyPurpose, string>> = {
  channel: "Сначала добавьте бота администратором канала с правом публикации.",
};

export const CONSENT_TEXT =
  "Сохранив выбор, вы разрешаете Echo AI присылать выбранные сводки в этот чат: названия и адреса статей, статусы, а в недельном и месячном отчетах показы, клики, визиты и заявки сайта. Имен и логинов в них нет. Разовую просьбу по сайту сюда может прислать тот, кто его ведет. Сводки увидят все участники чата. Остановить: «Пауза» здесь или /stop в чате.";

export function chatTitle(c: NotifyChat): string {
  if (c.chat_type === "private") return "Личный чат с ботом";
  const kind = c.chat_type === "channel" ? "Канал" : "Группа";
  return c.title ? `${kind} «${c.title}»` : kind;
}

export type ChatState = { tone: "ok" | "warn" | "crit" | undefined; label: string; hint: string };

/** Статус чата для значка. Порядок важен: невозможность писать главнее настроек. */
export function chatState(c: NotifyChat): ChatState {
  if (c.status === "blocked")
    return { tone: "crit", label: "Бот не может писать", hint: "Бота удалили из чата или заблокировали. Привяжите чат заново новым кодом." };
  if (c.status === "stopped") return { tone: "warn", label: "Остановлен в Telegram", hint: "В чате отправили /stop. Вернуть можно только новым кодом." };
  if (c.paused) return { tone: "warn", label: "На паузе", hint: "" };
  if (!c.consent_at || c.kinds.length === 0) return { tone: undefined, label: "Ждет вашего выбора", hint: "Выберите, что присылать, и сохраните." };
  return { tone: "ok", label: "Работает", hint: "" };
}

export function sameKinds(a: NotifyKind[], b: NotifyKind[]): boolean {
  return a.length === b.length && a.every((k) => b.includes(k));
}

/** Ошибка запроса уведомлений по-русски. Тело ответа не показываем. */
export function notifyErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "owner_only":
        return "Уведомления настраивает только владелец клиента. Попросите его.";
      case "bot_not_configured":
        return "Telegram-бот еще не подключен. Мы сообщим, когда он заработает.";
      case "rate_limited":
        return "Кодов привязки можно получить не больше 10 в час. Подождите и повторите позже.";
      case "chat_limit":
        return "Привязано максимальное число чатов. Отвяжите ненужный и повторите.";
      case "group_busy":
        return "В этой группе уже подключен другой сайт, его люди увидели бы этот отчет. Создайте для сайта отдельную группу.";
      case "chat_moved":
        return "Группа только что изменилась в Telegram. Повторите.";
      case "kind_unavailable":
        return "Эту сводку пока выбрать нельзя: данных для нее еще нет.";
      case "invalid_request":
        return "Проверьте выбор: что-то заполнено неверно.";
      case "not_found":
        return "Этого чата уже нет. Обновите страницу.";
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

/** Минуты и секунды до конца кода: «29:41». Прошло: «0:00». */
export function leftText(expiresAt: string, nowMs: number): string {
  const t = Date.parse(expiresAt);
  if (Number.isNaN(t)) return "";
  const s = Math.max(0, Math.floor((t - nowMs) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}
