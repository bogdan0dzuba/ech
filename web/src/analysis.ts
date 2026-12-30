import type { AnalysisKey, AnalysisStage, AnalysisStageState } from "./api/types";
import type { Tone } from "./ui/kit";

/** Тексты этапов анализа бизнеса и сайта (решение 958, app/echo_api/client_analysis.py). Простые слова для клиента:
 * что изучено, что идет и почему что-то ждет. Нет данных не ноль и не «готово». */

export const STAGE_TITLE: Record<AnalysisKey, string> = {
  site: "Изучение сайта",
  company: "Информация о компании",
  pages: "Страницы и статьи сайта",
  tech: "Техническое состояние",
  demand: "Поисковый спрос",
  sources: "Данные Яндекса и Google",
  competitors: "Конкуренты",
  directions: "Направления продвижения",
};

export const STATE_LABEL: Record<AnalysisStageState, string> = {
  done: "Готово",
  partial: "Частично",
  running: "Идет",
  queued: "В очереди",
  waiting: "Ждет",
  action: "Нужно ваше действие",
  failed: "Не получилось",
  off: "Пока недоступно",
};

export const STATE_TONE: Record<AnalysisStageState, Tone | undefined> = {
  done: "ok",
  partial: "accent",
  running: "accent",
  queued: undefined,
  waiting: undefined,
  action: "warn",
  failed: "crit",
  off: undefined,
};

/** Причина простыми словами. Код, которого здесь нет, показывается общими словами, а не кодом. */
export const REASON_TEXT: Record<string, string> = {
  no_site: "Укажите адрес сайта: с него начинается анализ.",
  service_held: "Работа по сайту остановлена: сайт отключен в настройках или по проекту подана заявка на удаление данных.",
  site_pending: "Начнется, когда закончится изучение сайта.",
  plan_queued: "Сайт стоит в очереди на проверку, она запустится сама в течение нескольких минут.",
  plan_running: "Проверяем сайт, обычно это несколько минут.",
  plan_failed: "Сайт проверить не удалось. Проверьте, что сайт открывается, и запустите проверку заново в «Плане оптимизации».",
  plan_interrupted: "Проверка сайта несколько раз подряд прервалась, сама она больше не повторится. Запустите ее заново в «Плане оптимизации» или напишите нам.",
  crawl_partial: "Проверена часть страниц: сайт ограничил обход или страниц больше предела одной проверки.",
  index_reading: "Дочитываем страницы из карты сайта.",
  index_none: "Список страниц собрать не удалось: на сайте нет доступных страниц или карты сайта.",
  brief_empty: "Заполните сведения «О компании»: из них берутся факты для статей.",
  brief_partial: "В анкете о компании не заполнены обязательные поля.",
  brief_review: "Анкета заполнена, команда Echo AI ее проверяет.",
  brief_pii: "Команда Echo AI проверяет анкету: в ней нашлись личные данные, их не передают авторам статей.",
  deletion_pending: "Работа остановлена: по проекту подана заявка на удаление данных.",
  company_draft_pending: "Собираем сведения о компании с сайта, обычно это несколько минут.",
  company_draft_ready: "Собрали сведения о компании с сайта: проверьте их и подтвердите.",
  company_draft_gaps: "Собрали сведения о компании с сайта, но нашли не все: дополните их и подтвердите.",
  company_draft_unread: "Сайт не открылся, поэтому сведения о компании с него не собраны: заполните их сами.",
  wm_queries_off: "Сбор запросов из Яндекс Вебмастера сейчас выключен.",
  wm_not_connected: "Подключите Яндекс Вебмастер и выберите сайт: по нему видно, что люди ищут.",
  wm_waiting: "Запросы из Яндекс Вебмастера придут с ближайшим сбором данных.",
  wm_empty: "Яндекс пока не показывает запросов по сайту: у новых сайтов так бывает.",
  wm_not_loaded: "Яндекс еще собирает запросы по сайту: так бывает, если он недавно добавлен в Вебмастер.",
  wm_not_indexed: "Яндекс отвечает, что сайта нет в поиске, поэтому новых запросов нет.",
  wm_error: "Запросы из Яндекс Вебмастера получить не удалось, повторим при следующем сборе.",
  sources_none: "Подключите Яндекс Метрику и Вебмастер в «Подключениях».",
  sources_partial: "Часть источников подключена, остальные можно добавить в «Подключениях».",
  sources_no_numbers: "Метрика и Вебмастер подключены, но числа пришли не все. Проверим при следующем сборе.",
  sources_waiting: "Источники подключены, первые данные придут в ближайшее время.",
  competitors_none: "Конкурентов пока не нашли. Можно указать их в анкете о компании.",
  competitors_candidates: "Нашли сайты, которые нейросети называют в ответах по вашей теме. Проверьте и укажите настоящих конкурентов в анкете.",
  ai_probe_off: "Конкуренты не указаны. Укажите их в анкете о компании.",
  topic_set_missing: "Команда Echo AI готовит набор тем по сайту, анкете и спросу.",
  strategy_not_built: "Темы готовы: соберите стратегию в разделе «Статьи».",
  strategy_stale: "После сборки стратегии изменились данные: соберите ее заново в разделе «Статьи».",
};

const FALLBACK = "Подробности уточнит команда Echo AI.";

/** Когда сервер сам повторит неудачную проверку сайта; null: сам не повторит, остается кнопка. */
export function retryText(iso: unknown, now = Date.now()): string | null {
  const at = typeof iso === "string" ? new Date(iso) : null;
  if (!at || Number.isNaN(at.getTime())) return null;
  if (at.getTime() <= now) return "Повторим проверку сами в ближайшие минуты.";
  const f = (o: Intl.DateTimeFormatOptions) => at.toLocaleString("ru-RU", { ...o, timeZone: "Europe/Moscow" });
  return `Повторим проверку сами ${f({ day: "2-digit", month: "2-digit" })} в ${f({ hour: "2-digit", minute: "2-digit" })} МСК.`;
}

/** Что показать в строке этапа: готовый этап короткой сводкой, остальные причиной. */
export function stageText(s: AnalysisStage): string {
  const d = s.detail;
  const n = (k: string) => (typeof d[k] === "number" ? (d[k] as number) : null);
  if (s.state === "done") {
    if (s.key === "pages" && n("pages") !== null) return `Нашли страниц: ${n("pages")}.`;
    if (s.key === "tech" && n("items") !== null) return n("items") === 0 ? "Замечаний не найдено." : `Пунктов в плане оптимизации: ${n("items")}${n("high") ? `, срочных: ${n("high")}` : ""}.`;
    if (s.key === "demand" && n("queries") !== null) return `Запросов, по которым сайт показывается в Яндексе: ${n("queries")}.`;
    if (s.key === "competitors" && n("brief") !== null) return `Конкурентов в анкете: ${n("brief")}.`;
    if (s.key === "directions" && n("topics") !== null) return `Тем в стратегии: ${n("topics")}.`;
    if (s.key === "site" && n("checked") !== null) return `Страниц проверено: ${n("checked")}.`;
    return "Готово.";
  }
  if (s.state === "failed" && s.key === "site" && typeof d.text === "string" && d.text) {
    const again = retryText(d.retry_at);
    return `Сайт проверить не удалось: ${d.text}${again ? `${/[.!?]$/.test(d.text) ? "" : "."} ${again}` : ""}`;
  }
  return (s.reason && REASON_TEXT[s.reason]) || FALLBACK;
}

/** Ссылка на место, где клиент делает нужное действие (только у состояния action). */
export function stageLink(s: AnalysisStage): { to: string; label: string } | null {
  if (s.state !== "action") return null;
  if (s.reason === "no_site") return { to: "/connect?step=site", label: "Указать сайт" };
  if (s.key === "company" || s.key === "competitors") return { to: "/brief", label: ["company_draft_ready", "company_draft_gaps"].includes(s.reason ?? "") ? "Проверить" : "Анкета" };
  if (s.key === "sources" || s.reason === "wm_not_connected") return { to: "/connect", label: "Подключения" };
  if (s.reason === "strategy_not_built") return { to: "/strategy", label: "Стратегия" };
  return null;
}

/** Что показать вместо просьбы. null в полях: как обычно. */
export interface StageView {
  state: AnalysisStageState;
  badge: { label: string; tone: Tone | undefined };
  /** Свои слова вместо stageText. */
  note: string | null;
  link: boolean;
}

export const SEAT_STAGE = "Этим занимается ваш менеджер Echo AI, от вас ничего не нужно.";
/** Частичные этапы, чья обычная строка тоже просит что-то сделать. */
const PARTIAL_ASKS = ["sources_partial", "competitors_candidates"];

/** «Нужно ваше действие» только у того, кто может это сделать (Issue #2009, #2010). seat: приглашенный клиент, кабинет ведет
 * менеджер. owner: владелец проекта, только он собирает стратегию; team: сотрудник, ему кнопка есть и при автосогласовании. */
export function stageView(s: AnalysisStage, who: { seat: boolean; owner: boolean; team: boolean }, state: AnalysisStageState = s.state): StageView {
  const plain: StageView = { state, badge: { label: STATE_LABEL[state], tone: STATE_TONE[state] }, note: null, link: true };
  const waits = (note: string, next: AnalysisStageState = state): StageView => ({ state: next, badge: { label: STATE_LABEL[next], tone: STATE_TONE[next] }, note, link: false });
  const calm = state === "action" || state === "failed" ? "waiting" : state;
  const stale = s.reason === "strategy_stale";
  const auto = s.detail.auto === true;
  if ((stale || s.reason === "strategy_not_built") && !(who.owner && (who.team || !auto))) {
    // сама стратегия пересобирается только при автосогласовании: без него не обещаем
    const note = who.seat && !(stale && auto) ? SEAT_STAGE
      : !auto ? `Стратегию ${stale ? "обновит" : "соберет"} владелец проекта.`
      : stale ? "После сборки стратегии изменились данные: обновим ее сами." : "Темы готовы: стратегию соберем сами, от вас ничего не нужно.";
    return waits(note, stale ? state : calm);
  }
  // конкуренты не обязательны: без них работа идет; сведения о компании приглашенный клиент может дополнить, но не обязан
  if (state === "action" && (s.reason === "competitors_none" || s.reason === "ai_probe_off" || (who.seat && (s.key === "company" || s.key === "competitors"))))
    return { ...plain, badge: { label: "По желанию", tone: undefined } };
  if (who.seat && (state === "action" || state === "failed" || PARTIAL_ASKS.includes(s.reason ?? ""))) return waits(SEAT_STAGE, calm);
  return plain;
}
