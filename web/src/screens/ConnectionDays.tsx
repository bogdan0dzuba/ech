import { useApi } from "../api/context";
import type { MetricPeriods } from "../api/types";
import { useMe } from "../auth/session";
import { google, googleActive, googleAvailable, googleVisible } from "../google";
import { Section } from "../ui/Hint";
import { fmtDate, useAsync } from "../ui/kit";

/**
 * «Данные по дням» на «Подключениях» (макет v10, решение о сверке): за какие из 28 дней периода сервис отдал числа.
 * Ряд тот же, что у графиков «Аналитики»; день без числа это «нет данных», не ноль (решение 805).
 */
export function ConnectionDays() {
  const api = useApi();
  const me = useMe();
  const gsc = !me.support && googleVisible(me) && googleAvailable(me).gsc && googleActive(google(me));
  // async: сбой или отсутствие ответа прячет только этот блок, а не весь экран
  const q = useAsync(
    async () => Promise.all([
      api.getMetricPeriods("goals", "28"),
      api.getMetricPeriods("search", "28"),
      ...(gsc ? [api.getMetricPeriods("google_search", "28")] : []),
    ]),
    [api, gsc],
  );
  if (q.status !== "ready") return null;
  const names = ["Яндекс Метрика", "Яндекс Вебмастер", "Google Search Console"];
  const rows = q.data
    .map((p: MetricPeriods, i: number) => ({ name: names[i], days: p.days ?? [] }))
    .filter((r) => r.days.length > 0);
  if (!rows.length) return null;
  return (
    <Section title="Данные по дням" className="cx-days">
      <ul>
        {rows.map((r) => {
          const got = r.days.filter((d) => d.state === "ok").length;
          return (
            <li key={r.name} data-days={r.name}>
              <div className="row-between">
                <b className="small">{r.name}</b>
                <span className="small muted">{got} из {r.days.length} дней</span>
              </div>
              <div className="cx-cells" aria-hidden="true">
                {r.days.map((d) => (
                  <span key={d.day} data-ok={d.state === "ok"} title={`${fmtDate(d.day)}: ${d.state === "ok" ? "данные есть" : "нет данных"}`} />
                ))}
              </div>
            </li>
          );
        })}
      </ul>
    </Section>
  );
}
