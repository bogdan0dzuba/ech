import type { StrategyDecision, StrategyPageIndex, StrategyPriority, StrategyTopic } from "../api/types";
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

/** Тема по ключу. У дублей в наборе ключ один: сервер ставит допущенную тему раньше отказов, поэтому берем первую. */
export function topicsByKey(topics: StrategyTopic[]): Map<string, StrategyTopic> {
  const out = new Map<string, StrategyTopic>();
  for (const t of topics) if (!out.has(t.key)) out.set(t.key, t);
  return out;
}

/** Что изменилось после сборки версии (поле stale). */
const STALE: Record<string, string> = {
  site_changed: "сменился адрес сайта",
  topics_changed: "загружен новый набор тем",
  vetoes_changed: "вы отклонили, вернули или заменили тему",
  brief_changed: "изменилась анкета компании",
  month_changed: "изменилось число статей в месяц",
  plan_changed: "план оптимизации сайта собран заново",
  index_changed: "дочитан список страниц сайта",
  reviews_changed: "Echo AI принял решение по теме",
};

export const staleText = (stale: string[]): string => stale.map((s) => STALE[s] ?? "изменились входные данные").join(", ");

/** Почему у источника нет чисел. Незнакомый код: общий текст, причину не придумываем. */
const NO_DATA: Record<string, string> = {
  not_collected_yet: "данные еще не собирались",
  collector_not_ready: "сбор чисел этого сервиса еще не подключен",
  google_not_connected: "Google не подключен",
  google_scope_not_granted: "при подключении Google доступ к этому сервису не выдан",
  gsc_not_selected: "сайт в Google Search Console не выбран",
  ga4_not_selected: "ресурс Google Analytics 4 не выбран",
  google_no_rows: "Google не вернул данных за период (это не ноль)",
  wm_not_loaded: "Яндекс еще собирает данные по сайту",
  wm_not_indexed: "Яндекс отвечает, что сайта нет в поиске",
  metrika_no_visits: "Метрика не зафиксировала визитов за период (это не ноль)",
  support_hidden: "числа Google видит только тот, кто ведет сайт",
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
    if (e.code === "work_unavailable") return "Продвижение этого сайта пока недоступно. Свяжитесь с менеджером.";
    if (e.code === "already_written") return "Статья по этой теме уже есть, заменить тему нельзя.";
    if (e.code === "already_approved") return "Эта версия уже согласована.";
    if (e.code === "topic_not_found") return "Темы нет в последней версии стратегии.";
  }
  return errorText(e);
}

/** Ячейка «Похожая страница» без найденной страницы: «не нашли» только при полном или почти полном списке страниц сайта (E2E #558, решение 1287).
 * partial бывает и при нуле прочитанных страниц (индекс по карте сайта есть, чтение не началось): тогда тоже «нет данных». */
export const nearestMissingText = (p: { status: string; checked: number } | null | undefined): string => {
  if (p?.status === "ok") return "не нашли";
  if (p?.status === "partial") return p.checked > 0 ? "не нашли среди прочитанных" : "нет данных: страницы сайта еще не прочитаны";
  return "нет данных: список страниц не получен";
};

/** Список страниц сайта для проверки дублей (Issue #624): сколько прочитано из карты сайта. */
export const pagesText = (p: { status: string; checked: number; index: StrategyPageIndex | null }): string => {
  if (p.status === "ok") return "";
  if (!p.index) return p.status === "partial" ? "список страниц сайта неполный" : "список страниц сайта не получен";
  const i = p.index;
  return (
    `список страниц сайта неполный: прочитано ${i.read} из ${i.total}` +
    (i.pending ? (i.running ? ", чтение идет" : ", остальное прочитает следующий запуск плана оптимизации") : "") +
    (i.lost ? ", на прочитанных страницах видны не все ссылки" : "") +
    (i.cut ? ", страниц больше, чем помещается в список" : "")
  );
};

export const fmtNumber = (n: number): string => n.toLocaleString("ru-RU");

/** Анкета пуста: ни одно поле целей не заполнено (у Лиды 18.12 все «нет данных»). */
export const briefEmpty = (goals: Record<string, { value: string | null }>): boolean => {
  const all = Object.values(goals);
  return all.length > 0 && all.every((g) => !g.value);
};

/**
 * «Плана нет»: причина сервера и что будет дальше, чтобы пустой план не выглядел сбоем. Набор тем готовит команда
 * (docs/CLIENT-PIPELINE.md), клиенту ждать; без анкеты темам не на что опереться, поэтому сначала анкета.
 */
export const planEmptyText = (reason: string | null, noBrief: boolean): string => {
  const base = `Плана нет: ${reason ?? "нет данных"}.`;
  if (reason !== "набор тем еще не загружен") return base;
  return `${base} Темы подбирает команда Echo AI по анкете и данным подключенных сервисов; когда набор будет готов, план месяца появится здесь.${noBrief ? " Сначала нужна заполненная анкета." : " От вас ничего не нужно."}`;
};

/** Только известная причина короткого плана. Другие пояснения сервера сохраняем (Issue #696). */
export function monthPlanNote(reason: string | null): string {
  if (!reason) return "";
  if (reason === "допущенных тем меньше потолка статей в месяц: план короче, объем не цель") {
    return "Для этого месяца нашлось меньше подходящих тем, чем позволяет тариф.";
  }
  return reason.charAt(0).toUpperCase() + reason.slice(1) + ".";
}

/** Что с согласованным планом дальше (Issue #548). Передан в подготовку: этап виден у каждой темы, повторять нечего. */
export const generationText = (g: { state: string } | null | undefined): string =>
  !g || g.state === "handed"
    ? ""
    : "Статьи пока не пишутся: план ждет передачи в подготовку.";

/** Планы, собранные раньше, хранят прежние служебные слова (Issue #2013): показываем нынешние. */
export const reasonText = (reason: string): string =>
  reason === "нет своего актива (таблица, расчет, шаблон): тест допуска"
    ? "не будем писать: пока нечем сделать статью полезнее других (нет таблицы, расчета или образца)"
    : reason.replace(", а своего актива у темы нет", ", а сделать новую статью полезнее пока нечем");
