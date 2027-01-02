import { useApi } from "../../api/context";
import { useSiteOff } from "../../auth/session";
import { ApiRequestError, type ArticleReading, type ReadingMarkup, type ReadingShare, type ReadingWeek } from "../../api/types";
import { errorText } from "../../errors";
import { Hint } from "../../ui/Hint";
import { KpiRow, KpiTile } from "../../ui/KpiTile";
import { ErrorState, fmtDate, LoadingBlock, plural, useAsync } from "../../ui/kit";
import { atLeast, hasUnnamed, UNNAMED_WHY } from "../../unnamed";
import { fmtInt } from "./cardView";

/**
 * Блок «Как читают статью» (Issue 858): время активности, глубина прокрутки, доля дочтений, переходы к другим материалам
 * и отдельно входы из поиска с достижениями целей. Источник один: контентная аналитика Яндекс Метрики по закрытым неделям.
 * Правила честности: нет данных не ноль; доли только с подписью, от чего считаны; числа разной разметки и часовых поясов
 * не складываем; посетителей по неделям не суммируем; цели это не чтение.
 */
export default function ReaderBehavior({ articleId }: { articleId: string }) {
  const api = useApi();
  // sync-ошибку (метода нет) превращаем в отказ запроса: блок показывает ошибку, карточка не падает
  const q = useAsync(() => Promise.resolve().then(() => api.getArticleReading(articleId)), [api, articleId]);
  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем, как читают статью" />;
  if (q.status === "error" && q.error instanceof ApiRequestError && q.error.code === "support_forbidden") {
    // в режиме «поддержка» чтение статьи закрыто (решение 886): повтор ничего не изменит, кнопки нет
    return (
      <p className="small muted" data-slot="reader-behavior" data-state="support">
        В режиме поддержки чтение статьи не показывается. Это не ноль, а закрытый раздел.
      </p>
    );
  }
  if (q.status === "error") return <ErrorState title="Не удалось загрузить чтение статьи" hint={errorText(q.error)} onRetry={q.retry} />;
  return <Body r={q.data} />;
}

/** Причины «нет данных» словами: что мешает и что с этим делать. */
export const READING_REASON: Record<string, string> = {
  not_published: "Статья еще не вышла: читать пока нечего.",
  too_early: "Прошло меньше недели с выхода: Метрика отдает чтение по закрытым неделям, первая неделя еще не закончилась.",
  not_connected: "Яндекс не подключен, поэтому чтение статьи мы не собираем.",
  action_required: "Доступ к Яндексу нужно обновить: пока он не обновлен, чтение статьи не собирается.",
  site_missing: "Сайт не указан, поэтому чтение статьи не собирается.",
  no_counter: "У сайта не выбран счетчик Яндекс Метрики, поэтому чтение статьи не собирается.",
  counter_not_selected: "У сайта не выбран счетчик Яндекс Метрики, поэтому чтение статьи не собирается.",
  content_off: "Метрика не отдает чтение статей: в счетчике выключен их учет или выбрана не та разметка. Нужна та, которой размечены сами статьи, у блога, который ведем мы, это Schema.org JSON-LD. Если «Настройка сайта» просит разрешение на это, дайте его, и мы включим учет сами.",
  content_wait: "Учет чтения статей в Метрике включен. Обычно числа появляются после первых просмотров. Это не ноль.",
  not_collected_yet: "Чтение статьи еще не собрано: первые недели появятся после ближайшего сбора.",
  no_rows: "За закрытые недели контентная аналитика Метрики не вернула ни одной строки: аналитика выключена, на сайте нет нужной разметки или просмотров не было. Это не ноль.",
  error: "Сбор чтения не удался, мы повторим. Это не ноль.",
  inconsistent: "Числа Метрики по этой статье не сходятся между собой (дочитавших больше, чем долиставших, или долиставших больше, чем просмотров), поэтому долей не показываем.",
  markup_changed: "На этой неделе мы меняли разметку статей, числа до и после изменения не сравниваем. Данные появятся с ближайшей полной недели.",
  shared_address: "Этот адрес занимает другая наша статья: чтение страницы показано у нее. Это не ноль.",
};

const MARKUP: Record<ReadingMarkup, string> = {
  echo_v1: "разметка Echo, первая версия",
  echo_v2: "разметка Echo, вторая версия",
  mixed: "неделя смены разметки",
  external: "страница вне нашей публикации",
};

const SMALL = "мало просмотров: долю не показываем";

function fmtPct(v: number) {
  return `${v.toLocaleString("ru-RU", { minimumFractionDigits: 0, maximumFractionDigits: 1 })}%`;
}

/** Доля: число с процентом или причина словами. Нет данных не ноль. */
function shareText(s: ReadingShare | undefined | null, minBase: number): string {
  if (!s) return "нет данных";
  if (s.percent !== null) return fmtPct(s.percent);
  if (s.reason === "small_base") return `мало данных (меньше ${minBase})`;
  if (s.reason === "zero") return "просмотров не было";
  return "нет данных";
}

function seconds(w: ReadingWeek["shares"], minBase: number): string {
  const s = w?.seconds_per_view;
  if (!s) return "нет данных";
  if (s.value !== null) return `${s.value.toLocaleString("ru-RU", { maximumFractionDigits: 1 })} с`;
  if (s.reason === "zero") return "просмотров не было";
  return s.reason === "small_base" ? `мало данных (меньше ${minBase})` : "нет данных";
}

const WEEK_NOTE: Record<string, string> = {
  not_in_report: "Метрика не показала статью за эту неделю: данных нет, это не ноль",
  no_rows: "Контентная аналитика за неделю пуста",
  not_collected: "Неделя еще не собрана",
  error: "Сбор недели не удался",
  inconsistent: "Числа недели не сходятся между собой, долей нет",
  markup_changed: "Неделя смены разметки: числа не сравниваем",
  shared_address: "Адрес занимает другая наша статья: числа недели показаны у нее",
};

/** Недели без сбоя: про «Метрика не показала статью» есть своя строка, про другую разметку тоже (other-series). */
const WHOLE = new Set<ReadingWeek["state"]>(["ok", "not_in_report"]);

const rangeText = (from: string, to: string) => `${fmtDate(from)} \u2013 ${fmtDate(to)}`;

function Body({ r }: { r: ArticleReading }) {
  const off = useSiteOff();
  if (r.status !== "ok") {
    return (
      <div className="reader" data-slot="reader-behavior" data-state="no-data" data-reason={r.reason ?? ""}>
        <p className="small muted">{off ? "Нет данных." : (r.reason && READING_REASON[r.reason]) || "Чтение статьи пока не собрано. Данных нет, это не ноль."}</p>
        <Goals r={r} />
      </div>
    );
  }
  const win = r.window;
  const shares = win.shares;
  const series = win.series;
  return (
    <div className="reader" data-slot="reader-behavior" data-state="ok" data-article={r.publication_id}>
      {series ? (
        <p className="small muted">
          {rangeText(series.from, series.to)}: {plural(win.weeks_with_data, "закрытая неделя", "закрытые недели", "закрытых недель")} с данными, {MARKUP[series.markup]}
          {series.tz ? `, часовой пояс счетчика ${series.tz}` : ""}. Источник: {r.source}.
        </p>
      ) : null}
      <KpiRow label="Как читают статью">
        <KpiTile label="Просмотры" value={win.views === null ? "нет данных" : fmtInt(win.views)} foot="за недели с данными" data={{ metric: "reading-views" }} />
        <KpiTile
          label="Долистали до конца"
          value={shareText(shares?.scrolled_of_views, r.min_base)}
          foot={shares?.scrolled_of_views.basis}
          warn={shares?.scrolled_of_views.reason === "small_base" ? SMALL : undefined}
          data={{ metric: "reading-scroll" }}
        />
        <KpiTile
          label="Дочитали"
          value={shareText(shares?.read_of_views, r.min_base)}
          foot={shares ? `${shares.read_of_views.basis}${shares.read_of_scrolled.percent !== null ? `; ${fmtPct(shares.read_of_scrolled.percent)} ${shares.read_of_scrolled.basis}` : ""}` : undefined}
          warn={shares?.read_of_views.reason === "small_base" ? SMALL : undefined}
          data={{ metric: "reading-read" }}
        />
        <KpiTile
          label="Активность на просмотр"
          value={seconds(shares, r.min_base)}
          foot="сумма секунд активности на число просмотров"
          data={{ metric: "reading-seconds" }}
        />
      </KpiRow>
      {win.other_series.length > 0 && (
        <p className="small" data-note="other-series">
          Еще {plural(win.other_series.reduce((n, o) => n + o.weeks, 0), "неделя", "недели", "недель")} с данными относятся к другой разметке или часовому поясу. Мы их не складываем с этими числами, они только в таблице по неделям.
        </p>
      )}
      {win.series && r.weeks.some((w) => !WHOLE.has(w.state)) && (
        <p className="small muted" data-note="incomplete">
          За часть недель чисел нет: итоги выше только по неделям с данными, причина у каждой недели в таблице.
        </p>
      )}
      {!win.series && r.weeks.some((w) => w.state === "not_in_report") && (
        <p className="small muted" data-note="not-in-report">
          Метрика не показала статью ни за одну из закрытых недель: чисел чтения нет, это не ноль.
        </p>
      )}
      {win.weeks_without_rows > 0 && (
        <p className="small muted">
          За {plural(win.weeks_without_rows, "неделю", "недели", "недель")} Метрика не показала статью: числа этих недель неизвестны, в итог они не входят.
        </p>
      )}
      {!r.boundary_confirmed && (
        <p className="small muted" data-note="boundary">
          Границы текста статьи в нашей разметке еще не подтверждены на живом счетчике: доли дочитывания пока предварительные.
        </p>
      )}
      <WeekTable r={r} />
      <Goals r={r} />
      <p className="small muted">
        Числа по закрытым неделям (понедельник-воскресенье) из контентной аналитики Яндекс Метрики. Это наблюдение за поведением читателей, а не вывод о причине.
      </p>
    </div>
  );
}

function WeekTable({ r }: { r: ArticleReading }) {
  if (!r.weeks.length) return null;
  const rows = [...r.weeks].reverse();
  return (
    <div className="stable-wrap">
      <table className="stable acard-table">
        <caption className="sr-only">Чтение статьи по неделям</caption>
        <thead>
          <tr>
            <th scope="col">Неделя</th>
            <th scope="col" className="num">Просмотры</th>
            <th scope="col" className="num">
              Долистали <Hint>Доля просмотров, где читатель дошел до конца текста статьи.</Hint>
            </th>
            <th scope="col" className="num">
              Дочитали <Hint>Доля просмотров, где читатель дошел до конца и провел на странице достаточно времени. Подпись основания есть в итогах выше.</Hint>
            </th>
            <th scope="col" className="num">Активность на просмотр</th>
            <th scope="col" className="num">
              Перешли дальше <Hint>Доля посетителей статьи за неделю, перешедших к другому материалу сайта. По неделям не складывается: посетители могли быть одни и те же.</Hint>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((w) => {
            const note = w.state === "ok" ? null : WEEK_NOTE[w.state];
            return (
              <tr key={w.week_start} data-state={w.state}>
                <th scope="row">
                  <span className="nowrap">{rangeText(w.week_start, w.week_end)}</span>
                  <span className="small faint block">{MARKUP[w.markup]}{w.first_week ? "; неделя выхода" : ""}</span>
                </th>
                {note ? (
                  <td colSpan={5} className="muted small">{note}</td>
                ) : (
                  <>
                    <td className="num">{w.views === null ? "нет данных" : fmtInt(w.views)}</td>
                    <td className="num">{shareText(w.shares?.scrolled_of_views, r.min_base)}</td>
                    <td className="num">{shareText(w.shares?.read_of_views, r.min_base)}</td>
                    <td className="num">{w.time_state && w.time_state !== "ok" ? "нет данных" : seconds(w.shares, r.min_base)}</td>
                    <td className="num">{w.recirc_state && w.recirc_state !== "ok" ? "нет данных" : shareText(w.recirculation, r.min_base)}</td>
                  </>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

const GOAL_PERIOD = { "28": "28 дней", "90": "90 дней", start: "С начала" } as const;

/** Входы из поиска на страницу статьи и достижения целей: это не чтение и не принятые заявки (#604). */
function Goals({ r }: { r: ArticleReading }) {
  const g = r.goals;
  if (!g) return null;
  const rows = (["28", "90", "start"] as const).map((k) => [k, g.periods[k]] as const).filter(([, p]) => p);
  if (!rows.length) return null;
  return (
    <section className="acard-sub" aria-label="Входы из поиска и цели" data-block="reading-goals">
      <h5 className="small" style={{ margin: "8px 0 4px" }}>
        Входы из поиска и цели <Hint>{g.definition}</Hint>
      </h5>
      <div className="stable-wrap">
        <table className="stable acard-table">
          <caption className="sr-only">Входы из поиска на страницу статьи и достижения целей по периодам</caption>
          <thead>
            <tr>
              <th scope="col">Период</th>
              <th scope="col" className="num">Входы из поиска</th>
              <th scope="col" className="num">Достижения целей</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([k, p]) => (
              <tr key={k}>
                <th scope="row">
                  {GOAL_PERIOD[k]}
                  {p?.from && p?.to ? <span className="small faint block">{rangeText(p.from, p.to)}</span> : null}
                </th>
                {p?.status === "ok" ? (
                  <>
                    <td className="num">{p.visits === null ? "нет данных" : atLeast(fmtInt(p.visits), p.unnamed, "visits")}</td>
                    <td className="num">
                      {p.leads !== null ? atLeast(fmtInt(p.leads), p.unnamed, "leads") : <span className="muted">{p.leads_reason === "not_chosen" ? "цели не выбраны" : "нет данных"}</span>}
                    </td>
                  </>
                ) : (
                  <td colSpan={2} className="muted small">{p?.reason === "shared_address" ? "адрес занимает другая статья, числа у нее" : "нет данных"}</td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="small muted">Это визиты людей из поиска, начавшиеся на странице статьи. Они не равны чтению и принятым заявкам.{rows.some(([, p]) => hasUnnamed(p?.unnamed, "visits")) ? ` ${UNNAMED_WHY}, поэтому входов может быть больше.` : ""}</p>
    </section>
  );
}
