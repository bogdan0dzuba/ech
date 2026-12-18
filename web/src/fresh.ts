/**
 * Оперативные числа (решение 937): тексты блока «Сейчас на сайте». Числа последних дней предварительные: сервисы их
 * еще дорабатывают, поэтому в периоды для анализа (28, 90 дней) они не входят. Нет данных = текст, а не ноль.
 */
import type { FreshNumbers, FreshSource, MetricDay } from "./api/types";

export interface FreshRow {
  key: string;
  label: string;
}

/** Какие числа источника показываем в блоке (главные, без технических). */
export const FRESH_ROWS: Record<string, FreshRow[]> = {
  goals: [
    { key: "visits", label: "Визиты, все" },
    { key: "visits_no_robots", label: "Визиты без роботов" },
    { key: "leads", label: "Заявки" },
  ],
  google_search: [
    { key: "clicks", label: "Клики из Google" },
    { key: "impressions", label: "Показы в Google" },
  ],
  google_traffic: [{ key: "sessions", label: "Сеансы GA4" }],
};

const SERVICE: Record<string, string> = {
  goals: "Метрика",
  search: "Вебмастер",
  google_search: "Search Console",
  google_traffic: "Google Analytics",
};

/** Дата YYYY-MM-DD как «15.12». */
export function dayText(day: string | null | undefined): string {
  if (!day || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return "нет данных";
  return `${day.slice(8, 10)}.${day.slice(5, 7)}`;
}

/** Время ISO как «18.12 в 16:05» по Москве. */
export function momentText(iso: string | null | undefined): string {
  if (!iso) return "нет данных";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "нет данных";
  const m = new Date(d.getTime() + 3 * 3_600_000);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(m.getUTCDate())}.${p(m.getUTCMonth() + 1)} в ${p(m.getUTCHours())}:${p(m.getUTCMinutes())} (МСК)`;
}

/** Число дня: число, «нет строк» (сервис за день ничего не прислал) или «нет данных». Ноль только от сервиса. */
export function dayValue(d: MetricDay | null, key: string): { text: string; known: boolean } {
  if (!d) return { text: "нет данных", known: false };
  if (d.state === "empty") return { text: "не зафиксировано", known: false };
  const v = d.values?.[key];
  if (typeof v !== "number" || !Number.isFinite(v)) return { text: "нет данных", known: false };
  return { text: v.toLocaleString("ru-RU", { maximumFractionDigits: 1 }), known: true };
}

/** Сумма 7 дней с подписью, если числа есть не за все дни. */
export function weekValue(s: FreshSource, key: string): { text: string; note: string | null; known: boolean } {
  const w = s.week;
  const v = w?.values[key];
  if (!w || typeof v !== "number" || !Number.isFinite(v)) {
    const why = key === "users" ? "пользователи по дням не складываются" : null;
    return { text: "нет данных", note: why, known: false };
  }
  const note = w.days_with_data < w.days ? `данные за ${w.days_with_data} из ${w.days} дн.` : null;
  return { text: v.toLocaleString("ru-RU", { maximumFractionDigits: 1 }), note, known: true };
}

const ERRORS: Record<string, string> = {
  token_rejected: "сервис не принял доступ (подключите заново на странице «Подключения»)",
  forbidden: "нет доступа к выбранному счетчику или ресурсу",
  scope_missing: "при подключении не выдан доступ к этому сервису",
  not_found: "выбранный счетчик или ресурс не найден",
  rate_limited: "сервис попросил подождать с запросами",
  quota_exceeded: "исчерпан лимит запросов к сервису",
  unavailable: "сервис не ответил",
  bad_response: "сервис ответил непонятно",
  timeout: "сервис отвечал слишком долго",
  not_active: "подключение не активно",
  app_unavailable: "сбой на нашей стороне",
};

/** Текст сбоя последней попытки обновления по коду. */
export function freshErrorText(code: string | null | undefined): string {
  return (code && ERRORS[code]) || "сбой при обновлении";
}

/** Источники, которые показываем: Google только если он подключен и ресурс выбран (иначе блок не загромождаем). */
export function shownSources(f: FreshNumbers): FreshSource[] {
  const hidden = new Set(["google_not_connected", "gsc_not_selected", "ga4_not_selected", "google_scope_not_granted"]);
  return f.sources.filter((s) => !(s.source.startsWith("google_") && s.reason && hidden.has(s.reason)));
}

/** Почему чисел нет (или что с ними не так): текст для клиента. null: числа есть и объяснять нечего. */
export function freshReason(s: FreshSource): string | null {
  const svc = SERVICE[s.source] ?? s.origin;
  if (s.status === "ok") return s.last_error ? `Последнее обновление не удалось: ${freshErrorText(s.last_error)}. Показаны прежние числа с их временем.` : null;
  switch (s.reason) {
    case "fresh_loading":
      return `Загружаем свежие числа из сервиса «${svc}»: обычно это меньше минуты.`;
    case "fresh_not_loaded":
      return "Свежие числа еще не получены: обновите страницу через несколько минут.";
    case "fresh_no_visits":
      return "За последние 7 дней Метрика не прислала ни одного визита. Это не ноль, а отсутствие данных: так бывает, если код счетчика еще не стоит на сайте. Проверьте счетчик в Метрике.";
    case "fresh_no_rows":
      return `${svc} за последние 7 дней данных не прислал. Это не ноль: у нового сайта или ресурса без визитов их может не быть.`;
    case "webmaster_delay":
      return s.latest_settled_day
        ? `Вебмастер отдает данные поиска с задержкой в несколько дней, свежих чисел у него нет. Последний день с данными: ${dayText(s.latest_settled_day)}.`
        : "Вебмастер отдает данные поиска с задержкой в несколько дней, свежих чисел у него нет. Данных поиска пока нет.";
    case "counter_not_selected":
      return "Счетчик Метрики не выбран: выберите его на странице «Подключения».";
    case "host_not_selected":
      return "Сайт в Вебмастере не выбран: выберите его на странице «Подключения».";
    case "site_missing":
      return "Сайт еще не указан: укажите его на странице «Подключения».";
    case "support_hidden":
      return "Числа Google видят участники аккаунта клиента: в режиме поддержки они скрыты.";
    default:
      break;
  }
  if (s.status === "not_connected") return "Яндекс не подключен: подключите его на странице «Подключения».";
  if (s.status === "action_required") return "Подключение требует действия: подключите сервис заново на странице «Подключения».";
  if (s.status === "error") return `Свежие числа получить не удалось: ${freshErrorText(s.reason)}. Попробуем снова при следующем открытии кабинета.`;
  return "Свежих чисел пока нет.";
}

/** Нужна ли ссылка на «Подключения». */
export function freshNeedsConnect(s: FreshSource): boolean {
  return s.status === "not_connected" || s.status === "action_required" || ["counter_not_selected", "host_not_selected", "site_missing"].includes(s.reason ?? "")
    || (s.status === "error" && ["token_rejected", "forbidden", "scope_missing", "not_found", "not_active"].includes(s.reason ?? ""));
}

/** Подпись под числами источника: предварительные, когда обновлено, до какого дня идут числа для анализа и почему. */
export function freshFoot(s: FreshSource, short = false): string {
  const svc = SERVICE[s.source] ?? s.origin;
  const when = s.fetched_at ? `Предварительные данные, обновлено ${momentText(s.fetched_at)}.` : "Предварительные данные.";
  if (short) return when;
  const settled = s.settled_through
    ? ` В анализ эффективности (28 и 90 дней) входят дни по ${dayText(s.settled_through)}: последние ${s.lag_days} ${daysWord(s.lag_days)} ${svc} еще дорабатывает, числа могут измениться.`
    : "";
  const tz = s.source.startsWith("google_") ? " Дни Google считаются по его часовому поясу." : "";
  return when + settled + tz;
}

export function daysWord(n: number): string {
  const n10 = n % 10;
  const n100 = n % 100;
  if (n10 === 1 && n100 !== 11) return "день";
  if (n10 >= 2 && n10 <= 4 && (n100 < 12 || n100 > 14)) return "дня";
  return "дней";
}
