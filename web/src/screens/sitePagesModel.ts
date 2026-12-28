/** Тексты и расчеты вкладки «Страницы и статьи» (решение 872): без JSX, чтобы проверять тестами отдельно. */
import type { DateRange, MetricChange, PageGroup, SitePages } from "../api/types";
import { fmtDate } from "../ui/kit";
import { blockedText, fmtValue, periodRange } from "./analyticsModel";
import { updatesBetween, type SearchUpdate } from "./results";

export type GroupFilter = "all" | PageGroup;

/** Причины без чисел, у которых здесь свой смысл (у «Здоровья сайта» те же коды значат другое). */
const OWN_REASONS: Record<string, string> = {
  start_unknown: "Дата начала работы неизвестна, поэтому период «С начала работы» посчитать нельзя. Выберите 28 или 90 дней.",
  too_early: "С начала работы еще нет ни одного дня с собранными данными. Выберите 28 или 90 дней.",
  not_collected_yet: "Страницы сайта еще не собраны: это происходит при ежедневном сборе Метрики. Обычно данные появляются в течение суток после подключения счетчика.",
  no_visits_yet: "У счетчика Метрики пока не было ни одного визита, поэтому страниц с визитами нет. Это не ноль, а отсутствие данных.",
  before_counter: "За эти даты у счетчика Метрики еще не было ни одного визита. Это не ноль, а отсутствие данных: выберите более поздние даты.",
  subject_changed: "Вы сменили счетчик Метрики: страницы прежнего счетчика не показываются. Новые появятся после ближайшего сбора.",
};

/** Семь дней по последний собранный, если за «7 дней» собраны не все; null: окно уже собрано или семи дней подряд нет. */
export function collectedWeek(p: SitePages, asked: DateRange): DateRange | null {
  if (p.reason !== "incomplete_window" || !p.days || p.days.to >= asked.to) return null;
  const from = new Date(Date.parse(`${p.days.to}T00:00:00Z`) - 6 * 86400_000).toISOString().slice(0, 10);
  return from >= p.days.from ? { from, to: p.days.to } : null;
}

/** Что показать вместо таблицы (статус не ok или чисел нет); null: таблица есть. stale и no_visits_in_window с числами. */
export function pagesBlocked(p: SitePages): string | null {
  if ((p.status === "ok" || p.status === "stale") && p.total) return null;
  if (p.status === "no_data" && p.reason === "incomplete_window" && p.days) {
    return `За выбранные даты страницы собраны не за каждый день, а неполную сумму не показываем. Сейчас есть дни ${periodRange(p.days, fmtDate)}: выберите даты внутри них либо период 28 или 90 дней.`;
  }
  if (p.status === "no_data" && p.reason && OWN_REASONS[p.reason]) return OWN_REASONS[p.reason];
  return blockedText(p.status, p.reason, "goals");
}

/** Изменение к прошлому периоду: разница и процент; прошлого нет = null (не ноль). */
export function pageChange(cur: number | null | undefined, prev: number | null | undefined): MetricChange | null {
  if (cur === null || cur === undefined || prev === null || prev === undefined) return null;
  return { delta: cur - prev, pct: prev > 0 ? Math.round(((cur - prev) * 1000) / prev) / 10 : null };
}

const PREVIOUS_REASONS: Record<string, string> = {
  before_first_visit: "Прошлый период начался раньше первого визита на счетчике: сравнения нет, чтобы не выдавать рост с нуля за рост.",
  no_visits_in_previous: "В прошлом периоде визитов не было: сравнения нет.",
  no_previous_window: "Прошлого периода в данных нет: сравнения нет.",
  no_previous_for_start: "Для периода «С начала работы» сравнения по страницам нет.",
};

/** Подписи под таблицей: свежесть, сравнение, раздел статей, страницы вне таблицы. */
/** off: сайт отключен, поэтому без просьб и сроков. */
export function pagesNotes(p: SitePages, fmtDate: (iso: string) => string, off = false): string[] {
  const out: string[] = [];
  if (p.status === "stale") out.push(`Данные устарели: последний удачный сбор ${p.fetched_at ? fmtDate(p.fetched_at) : "неизвестно когда"}.${off ? "" : " Обновятся при ближайшем сборе."}`);
  if (p.data_from) out.push(`Данные с ${fmtDate(p.data_from)}: раньше визитов на сайте не было.`);
  if (p.reason === "no_visits_in_window") out.push(`За этот период визитов не было, хотя раньше были.${off ? "" : " Проверьте, что счетчик Метрики стоит на сайте."}`);
  if (p.previous_reason && PREVIOUS_REASONS[p.previous_reason]) out.push(PREVIOUS_REASONS[p.previous_reason]);
  else if (p.previous_range) out.push("Изменение показано к прошлому периоду той же длины, без контрольного сравнения: это наблюдение, а не вывод о том, что его вызвало, в том числе у статей Echo AI.");
  if (p.blog_by === "site" && p.blog_url) out.push(`«Статьи блога»: страницы внутри раздела ${p.blog_url}, который вы указали. Сама страница раздела в группе «Страницы».`);
  else out.push(`«Статьи блога»: страницы внутри раздела с обычным именем (blog, news, articles и похожие).${off ? "" : " Если укажете, что статьи выходят в разделе сайта, деление будет точным."}`);
  out.push("«Статьи Echo AI»: статьи, которые вышли у нас на ваш сайт и не сняты (до 200 последних). Остальное, в том числе снятые статьи, это ваши существующие страницы и материалы.");
  if (p.rest) out.push(`Еще ${fmtValue(p.rest.pages)} стр. с меньшим числом визитов в таблицу не вошли: вместе ${fmtValue(p.rest.visits)} визитов, из поиска ${fmtValue(p.rest.search)}.`);
  if (p.other?.visits) out.push(`Визиты на другие адреса (зеркала, переводчики, копии сайта): ${fmtValue(p.other.visits)}. Адреса не храним.`);
  if (p.no_page?.visits) out.push(`Визиты, у которых Метрика не указала страницу входа: ${fmtValue(p.no_page.visits)}. Поэтому у страницы без визитов в таблице не ноль, а «нет данных».`);
  if (p.cut?.visits) out.push(`Страниц слишком много: в таблице страницы с наибольшим числом визитов, еще ${fmtValue(p.cut.visits)} визитов по страницам не разложены. Числа страниц в таблице могут быть меньше настоящих (часть визитов страницы могла попасть за предел), страницы вне таблицы показаны как «нет данных».`);
  return out;
}

/** Обновления поиска Google и Яндекса за нынешний и прошлый период (AGENTS.md, «Отчеты клиентам»): при сравнении
 * периодов их называют рядом с числами. Без прошлого периода только за нынешний. */
export function pagesUpdates(p: SitePages, list?: SearchUpdate[]): { shown: SearchUpdate[]; more: number } {
  if (!p.range) return { shown: [], more: 0 };
  const from = p.previous_range && !p.previous_reason ? p.previous_range.from : p.range.from;
  return updatesBetween(from, p.range.to, list);
}
