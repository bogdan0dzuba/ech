/** Тексты и расчеты вкладки «Страницы и статьи» (решение 857): без JSX, чтобы проверять тестами отдельно. */
import type { MetricChange, PageGroup, SitePages } from "../api/types";
import { blockedText, fmtValue } from "./analytics";

export type GroupFilter = "all" | PageGroup;

/** Причины без чисел, у которых здесь свой смысл (у «Здоровья сайта» те же коды значат другое). */
const OWN_REASONS: Record<string, string> = {
  start_unknown: "Дата начала работы неизвестна, поэтому период «С начала работы» посчитать нельзя. Выберите 28 или 90 дней.",
  too_early: "С начала работы еще нет ни одного дня с собранными данными. Выберите 28 или 90 дней.",
  not_collected_yet: "Страницы сайта еще не собраны: это происходит при ежедневном сборе Метрики. Обычно данные появляются в течение суток после подключения счетчика.",
  no_visits_yet: "У счетчика Метрики пока не было ни одного визита, поэтому страниц с визитами нет. Это не ноль, а отсутствие данных.",
  subject_changed: "Вы сменили счетчик Метрики: страницы прежнего счетчика не показываются. Новые появятся после ближайшего сбора.",
};

/** Что показать вместо таблицы (статус не ok или чисел нет); null: таблица есть. stale и no_visits_in_window с числами. */
export function pagesBlocked(p: SitePages): string | null {
  if ((p.status === "ok" || p.status === "stale") && p.total) return null;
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
export function pagesNotes(p: SitePages, fmtDate: (iso: string) => string): string[] {
  const out: string[] = [];
  if (p.status === "stale") out.push(`Данные устарели: последний удачный сбор ${p.fetched_at ? fmtDate(p.fetched_at) : "неизвестно когда"}. Обновятся при ближайшем сборе.`);
  if (p.reason === "no_visits_in_window") out.push("За этот период визитов не было, хотя раньше были. Проверьте, что счетчик Метрики стоит на сайте.");
  if (p.previous_reason && PREVIOUS_REASONS[p.previous_reason]) out.push(PREVIOUS_REASONS[p.previous_reason]);
  if (p.blog_by === "site" && p.blog_url) out.push(`«Статьи блога»: страницы внутри раздела ${p.blog_url}, который вы указали. Сама страница раздела в группе «Страницы».`);
  else out.push("«Статьи блога»: страницы внутри раздела с обычным именем (blog, news, articles и похожие). Если укажете, что статьи выходят в разделе сайта, деление будет точным.");
  out.push("«Статьи Echo AI»: статьи, которые вышли у нас на ваш сайт. Остальное это ваши существующие страницы и материалы.");
  if (p.rest) out.push(`Еще ${fmtValue(p.rest.pages)} стр. с меньшим числом визитов в таблицу не вошли: вместе ${fmtValue(p.rest.visits)} визитов, из поиска ${fmtValue(p.rest.search)}.`);
  if (p.other?.visits) out.push(`Визиты на другие адреса (зеркала, переводчики, копии сайта): ${fmtValue(p.other.visits)}. Адреса не храним.`);
  if (p.no_page?.visits) out.push(`Визиты, у которых Метрика не указала страницу входа: ${fmtValue(p.no_page.visits)}.`);
  return out;
}
