import { useApi } from "../api/context";
import { useMe } from "../auth/session";
import { google, googleActive, googleAvailable, googleVisible } from "../google";
import { Section } from "../ui/Hint";
import { fmtDate, useAsync } from "../ui/kit";

/**
 * «Данные по дням» на «Подключениях» (макет v10, решение о сверке): за какие из 28 дней периода сервис отдал числа.
 * Ряд тот же, что у графиков «Аналитики»; день без числа это «нет данных», не ноль (решение 805).
 * Сервис подключен, а дней еще нет (первые трое суток): строка говорит об этом, иначе блок просто не найти (отчет TERO).
 * `folded`: строкой со сводкой, раскрывается по нажатию (у сотрудника, Issue #1316).
 */
export function ConnectionDays({ folded = false }: { folded?: boolean }) {
  const api = useApi();
  const me = useMe();
  const gsc = !me.support && googleVisible(me) && googleAvailable(me).gsc && googleActive(google(me));
  // async: сбой или отсутствие ответа прячет только этот блок, а не весь экран
  const q = useAsync(
    // сбой одного источника не убирает остальные
    async () => Promise.allSettled([
      api.getMetricPeriods("goals", "28"),
      api.getMetricPeriods("search", "28"),
      ...(gsc ? [api.getMetricPeriods("google_search", "28")] : []),
    ]),
    // отключили или сменили счетчик или сайт: прежние дни не показываем
    [api, gsc, me.site?.metrika_counter_id, me.site?.webmaster_host_id, me.site?.gsc_site_url],
  );
  if (q.status !== "ready") return null;
  const sources = [
    { name: "Яндекс Метрика", on: Boolean(me.site?.metrika_counter_id) },
    { name: "Яндекс Вебмастер", on: Boolean(me.site?.webmaster_host_id) },
    { name: "Google Search Console", on: Boolean(me.site?.gsc_site_url) },
  ];
  const all = q.data.map((r, i) => {
    const state = r.status === "fulfilled" ? r.value.status : "error";
    return {
      ...sources[i],
      // срок обещаем, только пока сбор впереди: у отключенного сервиса и при отказе числа сами не появятся
      off: state === "not_connected",
      failed: r.status === "rejected",
      refused: state === "error" || state === "action_required",
      days: r.status === "fulfilled" ? (r.value.days ?? []) : [],
    };
  });
  const rows = all.filter((r) => r.failed || (r.on && !r.off) || r.days.length > 0);
  if (!rows.length) return null;
  const list = (
    <ul>
      {rows.map((r) => {
        if (r.failed) return (
          <li key={r.name} data-days={r.name}><b className="small">{r.name}</b> <span className="small muted">Нет данных: не удалось загрузить.</span></li>
        );
        if (!r.days.length && r.refused) return (
          <li key={r.name} data-days={r.name}><b className="small">{r.name}</b> <span className="small muted">Нет данных: сервис не отдает числа. Что сделать, написано в строке подключения выше.</span></li>
        );
        if (!r.days.length) return (
          <li key={r.name} data-days={r.name}><b className="small">{r.name}</b> <span className="small muted">Дневных чисел пока нет. Числа за день появляются здесь не раньше чем через трое суток.</span></li>
        );
        const got = r.days.filter((d) => d.state === "ok").length;
        return (
          <li key={r.name} data-days={r.name}>
            <div className="row-between">
              <b className="small">{r.name}</b>
              <span className="small muted">{got} из {r.days.length} дней, {fmtDate(r.days[0].day)} - {fmtDate(r.days[r.days.length - 1].day)}</span>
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
  );
  if (!folded) return <Section title="Данные по дням" className="cx-days">{list}</Section>;
  const short = rows.map((r) => `${r.name}: ${r.failed || (r.refused && !r.days.length) ? "нет данных" : !r.days.length ? "дневных чисел пока нет" : `${r.days.filter((d) => d.state === "ok").length} из ${r.days.length}`}`).join(", ");
  return (
    <details className="card cx-days cx-fold">
      <summary><b>Данные по дням</b> <span className="small muted">{short}</span></summary>
      {list}
    </details>
  );
}
