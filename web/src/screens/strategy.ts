import type { StrategyDecision, StrategyPriority } from "../api/types";
import type { Tone } from "../ui/kit";
import { ApiRequestError } from "../api/types";
import { errorText } from "../errors";

/** Уровень приоритета темы. Балл не показываем: только уровень и причины (AGENTS.md). */
export const PRIORITY: Record<StrategyPriority, { label: string; tone?: Tone }> = {
  high: { label: "Высокий", tone: "ok" },
  medium: { label: "Средний", tone: "warn" },
  low: { label: "Низкий" },
};

export const DECISION: Record<StrategyDecision, { label: string; tone?: Tone }> = {
  new: { label: "Новая статья", tone: "ok" },
  update: { label: "Обновить свою страницу", tone: "warn" },
  check: { label: "Нужна проверка" },
  refuse: { label: "Отказ", tone: "crit" },
};

/** Что изменилось после сборки версии (поле stale). */
const STALE: Record<string, string> = {
  site_changed: "сменился адрес сайта",
  topics_changed: "загружен новый набор тем",
  vetoes_changed: "вы отклонили или вернули тему",
  brief_changed: "изменилась анкета компании",
  month_changed: "изменилось число статей в месяц",
  plan_changed: "план оптимизации сайта собран заново",
};

export const staleText = (stale: string[]): string => stale.map((s) => STALE[s] ?? "изменились входные данные").join(", ");

/** Почему у источника нет чисел. Незнакомый код: общий текст, причину не придумываем. */
const NO_DATA: Record<string, string> = {
  not_collected_yet: "данные еще не собирались",
  collector_not_ready: "сбор чисел этого сервиса еще не подключен",
  host_not_selected: "сайт в Вебмастере не выбран",
  counter_not_selected: "счетчик Метрики не выбран",
  site_missing: "адрес сайта не указан",
  subject_changed: "числа относятся к прежнему сайту или счетчику",
  health_unavailable: "данные сервисов не удалось прочитать",
  plan_missing: "план оптимизации еще не составлялся",
  plan_other_site: "план оптимизации составлен для прежнего адреса сайта",
  plan_no_data: "проверить сайт не удалось",
};

export const noDataText = (reason: string | null): string => (reason ? (NO_DATA[reason] ?? "нет данных") : "нет данных");

export function strategyErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "no_site") return "Сначала сохраните адрес сайта на странице «Подключения».";
    if (e.code === "rate_limited") return "Собирать стратегию можно не больше 30 раз в сутки. Повторите завтра.";
    if (e.code === "stale") return "После сборки что-то изменилось. Соберите стратегию заново и согласуйте новую версию.";
    if (e.code === "empty_plan") return "В плане месяца нет тем: согласовывать нечего.";
    if (e.code === "already_approved") return "Эта версия уже согласована.";
    if (e.code === "topic_not_found") return "Темы нет в последней версии стратегии.";
  }
  return errorText(e);
}

export const fmtNumber = (n: number): string => n.toLocaleString("ru-RU");

/** Что с согласованным планом дальше (Issue #548): статьи пишутся не сразу после согласования, сначала план передают в подготовку. */
export const generationText = (g: { state: string; handed_at: string | null } | null | undefined, date: string): string =>
  !g
    ? ""
    : g.state === "handed"
    ? `План передан в подготовку статей ${date}. Статьи появятся в разделе «Статьи» после проверки, и вы согласуете каждую перед выходом.`
    : "План согласован и ждет передачи в подготовку статей. Пока статьи по нему не пишутся. Передачу делает Echo AI; она не пройдет, если в анкете не заполнены название компании, услуги и регионы, проверьте их.";
