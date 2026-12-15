import type { HealthItem, HealthSource, HealthStatus } from "../api/types";
import type { Tone } from "../ui/kit";

/** Подписи статусов страницы «Здоровье сайта». Тон: зеленый только у «в порядке», серый у «нет данных». */
export const HEALTH_STATUS: Record<HealthStatus, { label: string; tone?: Tone }> = {
  ok: { label: "Данные свежие", tone: "ok" },
  pending: { label: "Идет проверка", tone: "accent" },
  stale: { label: "Данные устарели", tone: "warn" },
  no_data: { label: "Нет данных" },
  error: { label: "Сбой сбора данных", tone: "crit" },
  action_required: { label: "Нужно действие", tone: "warn" },
  not_connected: { label: "Яндекс не подключен" },
};

const REASON: Record<string, string> = {
  site_missing: "Адрес сайта не указан. Добавьте его на странице «Подключения».",
  not_checked_yet: "Эту проверку еще не запускали.",
  not_collected_yet: "Сбор этих данных еще не подключен, поэтому числа здесь пока не появятся.",
  subject_changed: "Вы сменили сайт, счетчик или сайт в Вебмастере: числа прежнего не показываются. Новых данных пока нет.",
  no_numbers: "Источник не передал ни одного числа.",
  data_unreadable: "Сохраненные числа не удалось прочитать, поэтому они не показаны.",
  last_check_failed: "Последняя проверка доступа не удалась (сеть, Яндекс или наш сбой). Работает ли доступ, неизвестно; подключение не менялось.",
  unknown: "Причина неизвестна.",
  other_site: "Проверка относится к другому адресу. Запустите ее заново для текущего сайта.",
  site_unreachable: "Сайт не удалось проверить.",
  host_not_selected: "Не выбран сайт в Вебмастере. Выберите его на странице «Подключения».",
  counter_not_selected: "Не выбран счетчик Метрики. Выберите его на странице «Подключения».",
  host_mismatch: "Выбранный сайт в Вебмастере не совпадает с адресом сайта.",
  verification_needed: "Права на сайт в Вебмастере не подтверждены. Подтвердите их на странице «Подключения».",
  verification_failed: "Яндекс не смог подтвердить права на сайт. Подробности на странице «Подключения».",
  verification_running: "Яндекс проверяет права на сайт. Обычно это занимает до нескольких часов.",
  yandex_error: "Яндекс ответил внутренней ошибкой. Данные появятся при следующей проверке.",
  scopes_missing: "При подключении выданы не все права. Подключите Яндекс заново.",
  refresh_rejected: "Доступ к Яндексу отозван или истек. Подключите Яндекс заново.",
  no_refresh_token: "Доступ к Яндексу перестал работать. Подключите Яндекс заново.",
  token_expiring: "Доступ к Яндексу скоро истечет, и продлить его не удалось. Подключите Яндекс заново, пока он еще работает.",
  api_rejected: "Метрика или Вебмастер не принимают доступ. Подключите Яндекс заново.",
  internal: "Не удалось собрать этот блок. Остальные блоки показаны.",
};

/** Объяснение для источника простыми словами. Незнакомый код не выдумываем: общий текст без кода. */
export function reasonText(s: Pick<HealthSource, "status" | "reason">): string | null {
  if (s.status === "not_connected") return "Подключите Яндекс на странице «Подключения»: без этого данные Метрики и Вебмастера недоступны.";
  if (s.status === "ok") return null;
  if (s.status === "stale" && !s.reason) return "Данные давно не обновлялись. Это не значит, что с сайтом что-то не так: новых чисел просто нет.";
  if (!s.reason && s.status !== "error") return null;
  if (s.reason && REASON[s.reason]) return REASON[s.reason];
  if (s.status === "error") return "При последнем сборе произошел сбой. Если прежние числа есть, они показаны с датой.";
  return null;
}

/** Нужна ли ссылка на «Подключения» (подключить, выбрать сайт, подтвердить права). */
export function needsConnectLink(s: Pick<HealthSource, "status" | "reason">): boolean {
  if (s.status === "not_connected" || s.status === "action_required") return true;
  return ["site_missing", "host_not_selected", "counter_not_selected"].includes(s.reason ?? "");
}

const nf = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });

/** Значение показателя. Нет данных = «нет данных», не 0. */
export function itemValue(i: HealthItem): string {
  if (i.value !== null) return i.unit ? `${nf.format(i.value)} ${i.unit}` : nf.format(i.value);
  if (i.text) return i.text;
  return "нет данных";
}

export function periodText(p: HealthSource["period"]): string | null {
  if (!p) return null;
  const f = (iso: string) => {
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? null : d.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", timeZone: "Europe/Moscow" });
  };
  const a = f(p.from);
  const b = f(p.to);
  return a && b ? `за период ${a} - ${b}` : null;
}
