import { Link } from "react-router-dom";
import type { HomeResults } from "../../api/types";
import { useSiteOff } from "../../auth/session";
import { doneText, monthLabel, monthText, queueText } from "../../home";
import { fmtDate, plural } from "../../ui/kit";
import { Hint, Section } from "../../ui/Hint";

const ddmm = (iso: string) => (/^\d{4}-\d{2}-\d{2}/.test(iso) ? `${iso.slice(8, 10)}.${iso.slice(5, 7)}` : iso);

/** «Выполнено за период»: выходы статей, правки страниц, согласование плана (решение 880). */
export function Done({ data }: { data: HomeResults }) {
  const off = useSiteOff();
  const more = data.done_total - data.done.length;
  return (
    <Section title="Выполнено за период" aside={<Link className="small" to="/published">Все вышедшие</Link>}>
      {data.done.length === 0 ? (
        <p className="small muted" data-testid="done-empty">
          {data.reason === "start_unknown" ? "Дата начала работы еще не назначена." : data.work.published.total === 0 && !off ? "Первые статьи готовим: они появятся здесь после выхода." : "За этот период выходов и правок не было."}
        </p>
      ) : (
        <ul className="hm-list" data-testid="home-done">
          {data.done.map((d, i) => {
            const t = doneText(d);
            return (
              <li key={`${d.kind}-${d.day}-${i}`}>
                <span className="hm-list-day">{ddmm(d.day)}</span>
                <span className="hm-list-body">
                  {t.text}
                  {t.title ? (
                    <>
                      {": "}
                      {t.href ? (
                        <a href={t.href} target="_blank" rel="noreferrer">
                          {t.title}
                        </a>
                      ) : (
                        <span>{t.title}</span>
                      )}
                    </>
                  ) : null}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {more > 0 && <p className="small muted">И еще {more}.</p>}
    </Section>
  );
}

/**
 * «Дальше»: сколько статей выпустим в месяце, очередь утвержденных статей, доработка. Последняя строка: нужно ли что-то
 * от клиента; если нет, прямо пишем, что Echo AI продолжает работу сам. calm: сотруднику вместо этого говорим, чего ждем
 * (слова «Моих сайтов»): сайт может ждать клиента или быть остановлен.
 */
export function Next({ data, needCount, needFailed = false, calm = null }: { data: HomeResults; needCount: number | null; needFailed?: boolean; calm?: string | null }) {
  const p = data.planned;
  const off = useSiteOff();
  const month = monthText(p.month, off);
  return (
    <Section title="Дальше">
      <ul className="hm-list hm-next" data-testid="home-next">
        {month ? <li data-next="month">{month}</li> : <li className="muted" data-next="month">{p.package ? "Счет месяца еще не начался." : "Тариф еще не назначен: объем статей на месяц появится после назначения."}</li>}
        {p.queue.map((q, i) => (
          <li key={`${q.title}-${i}`} data-next="queue">
            <span className="hm-list-body">
              {q.title}
              <span className="hm-list-meta"> {off && q.state !== "awaiting_merge" ? "выйдет после включения сайта" : queueText(q)}</span>
            </span>
          </li>
        ))}
        {p.queue_total > p.queue.length && <li className="muted">И еще {p.queue_total - p.queue.length} в очереди.</li>}
        {p.revising > 0 && <li data-next="revising">Дорабатываем по вашим правкам: {p.revising}.</li>}
      </ul>
      {needCount === 0 && (
        <p className="hm-calm" data-testid="home-calm">
          {calm ?? "От вас сейчас ничего не нужно: Echo AI продолжает работу сам."}
        </p>
      )}
      {needFailed && (
        <p className="small muted" data-testid="home-need-unknown">
          Нужно ли что-то от вас: нет данных, часть сведений не загрузилась.
        </p>
      )}
    </Section>
  );
}

/** Динамика с начала работы: статьи по месяцам столбцами и нарастающий итог. Нет статей: блока нет. */
export function History({ data }: { data: HomeResults }) {
  const h = data.history;
  if (!h.length || h[h.length - 1].cumulative === 0) return null;
  const max = Math.max(1, ...h.map((m) => m.published));
  const last = h[h.length - 1];
  return (
    <Section
      title="Динамика с начала работы"
      aside={
        <span className="small muted">
          {data.started_on ? `с ${fmtDate(data.started_on)}` : "с первой статьи"}
          {" "}
          <Hint>Статьи по месяцам выхода (по Москве) и сколько всего вышло к концу месяца. Вышедшее до начала работы входит в итог, но не в месяцы.</Hint>
        </span>
      }
    >
      <p className="hm-total">
        Всего вышло <strong>{plural(last.cumulative, "статья", "статьи", "статей")}</strong>
        {h[0].before ? <span className="small muted"> (из них {h[0].before} до начала работы)</span> : null}
      </p>
      <div className="hm-bars" role="img" aria-label={`Статьи по месяцам: ${h.map((m) => `${monthLabel(m.month)} ${m.published}`).join(", ")}`}>
        {h.map((m) => (
          <div key={m.month} className="hm-bar" title={`${monthLabel(m.month)} ${m.month.slice(0, 4)}: вышло ${m.published}, всего ${m.cumulative}`}>
            <span className="hm-bar-n">{m.published}</span>
            <span className="hm-bar-col" style={{ height: `${Math.round((m.published / max) * 100)}%` }} />
            <span className="hm-bar-m">{monthLabel(m.month)}</span>
          </div>
        ))}
      </div>
    </Section>
  );
}
