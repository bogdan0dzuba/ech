// Логика экрана «Уведомления»: подписи, статусы чатов и тексты ошибок. Без React, без обращений к сети.
import { ApiRequestError, type NotifyChat, type NotifyFrequency, type NotifyKind, type NotifyPurpose } from "../api/types";

/** Время слотов по Москве, как на сервере (docs/TELEGRAM-NOTIFY.md, «Расписание»). */
export const FREQUENCY_LABEL: Record<NotifyFrequency, string> = {
  daily1: "Раз в день, в 10:00",
  daily2: "Два раза в день, в 10:00 и 18:00",
  daily3: "Три раза в день, в 9:00, 14:00 и 19:00",
  weekly: "Раз в неделю, в понедельник в 10:00",
};
export const FREQUENCY_NOTE = "Время московское.";

export const KIND_LABEL: Record<NotifyKind, string> = {
  published: "Опубликованные статьи",
  awaiting: "Статьи на согласовании и план на месяц",
  connections: "Подключения, которым нужно действие",
  weekly_report: "Недельный отчет по сайту",
  positions: "Позиции в поиске",
};
export const KIND_HINT: Record<NotifyKind, string> = {
  published: "Название и адрес статьи, когда она вышла.",
  awaiting: "Названия статей, пока вы их не согласовали, и план на месяц: когда он готов или ждет вашего согласования.",
  connections: "Если Яндекс просит войти заново.",
  weekly_report:
    "Раз в неделю, со среды по пятницу, с 10:00 до 20:00 по Москве. Числа всего сайта: показы и клики Яндекса, визиты, заявки, сколько наших статей вышло. Не зависит от выбора «Как часто». Числа видят все участники чата.",
  positions: "Пока не присылаем: этой сводки еще нет, выбрать ее нельзя.",
};

export const PURPOSE_LABEL: Record<NotifyPurpose, string> = { private: "Личный чат", group: "Группа", channel: "Канал" };
export const PURPOSE_HINT: Record<NotifyPurpose, string> = {
  private: "Бот напишет вам в личные сообщения.",
  group: "Бот будет писать в группу, где вы с командой.",
  channel: "Бот должен быть администратором канала с правом публикации.",
};

export const CONSENT_TEXT =
  "Сохранив выбор, вы разрешаете Echo AI присылать выбранные сводки в этот чат. В сводке названия статей, адреса страниц и статусы, без имен и логинов. Сводку и отчет увидят все, кто есть в этом чате. В недельном отчете числа вашего сайта: показы, клики, визиты и заявки. Остановить можно в любой момент: кнопка «Пауза» здесь или команда /stop в чате.";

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
  if (c.paused) return { tone: "warn", label: "На паузе", hint: "Сводки не отправляются, пока вы не включите их." };
  if (!c.consent_at || c.kinds.length === 0) return { tone: undefined, label: "Ждет вашего выбора", hint: "Выберите, что присылать, и сохраните: без этого бот в чат ничего не шлет." };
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
