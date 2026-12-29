import { useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import type { FreshNumbers, FreshSource } from "../api/types";
import { errorText } from "../errors";
import { dayText, dayValue, FRESH_ROWS, freshFoot, freshHint, freshNeedsConnect, freshReason, shownSources, weekValue } from "../fresh";
import { Hint } from "../ui/Hint";
import { ErrorState, LoadingBlock, sentence } from "../ui/kit";
import { ConnectLink, useSeatText } from "./ConnectLink";
import { type SetupWhy, useSetupWhy } from "./setupWhy";

/** Сколько раз переспрашивать, пока сервер обновляет числа в фоне, и с каким шагом. */
const POLL_TRIES = 4;
const POLL_MS = 15_000;

/**
 * «Сейчас на сайте» (решение 937): сегодня, вчера и последние 7 дней, предварительные, с временем обновления. Отдельно
 * от чисел для анализа (28, 90 дней), которые кончаются за несколько дней до сегодня. Пустого места без объяснения нет:
 * у каждого источника либо числа, либо причина.
 */
export function FreshNow({ system = "all", google = { gsc: true, ga4: true } }: { system?: "all" | "yandex" | "google"; google?: { gsc: boolean; ga4: boolean } }) {
  const api = useApi();
  const [state, setState] = useState<{ data: FreshNumbers | null; error: unknown }>({ data: null, error: null });
  const [n, setN] = useState(0);
  const tries = useRef(0);
  useEffect(() => {
    let alive = true;
    // прежние числа остаются на экране, пока идет повторный запрос: блок не мигает загрузкой
    // сбой самого вызова (не только ответа) тоже показывается ошибкой блока, а не роняет экран
    Promise.resolve().then(() => api.getFreshNumbers()).then(
      (data) => alive && setState({ data, error: null }),
      (error) => alive && setState((s) => ({ data: s.data, error })),
    );
    return () => {
      alive = false;
    };
  }, [api, n]);
  const refreshing = Boolean(state.data?.refreshing);
  useEffect(() => {
    if (!refreshing || tries.current >= POLL_TRIES) return;
    const t = setTimeout(() => {
      tries.current += 1;
      setN((x) => x + 1);
    }, POLL_MS);
    return () => clearTimeout(t);
  }, [refreshing, state.data]);
  const setupWhy = useSetupWhy((state.data?.sources ?? []).map(stopOf), true);
  if (!state.data && state.error) {
    return <ErrorState title="Не удалось загрузить свежие числа" hint={errorText(state.error)} onRetry={() => setN((x) => x + 1)} />;
  }
  if (!state.data) return <LoadingBlock rows={3} label="Загружаем свежие числа" />;
  const data = state.data;
  // фильтр системы «Аналитики» и показ Google (режим поддержки, GA4 по согласию, решения 110 и 802): данные другой
  // системы не подставляются
  const sources = shownSources(data).filter((s) => {
    if (s.source === "google_search") return system !== "yandex" && google.gsc;
    if (s.source === "google_traffic") return system !== "yandex" && google.ga4;
    // визиты и заявки Метрики по всем источникам вместе, по системам не делятся: только при «Все системы» (как плитки)
    if (s.source === "goals") return system === "all";
    return system !== "google";
  });
  if (!sources.length) return <p className="small muted">По выбранной системе свежих чисел нет, причина выше на странице.</p>;
  return (
    <div className="stack fresh-now" data-role="fresh-now">
      {sources.map((s) => (
        <FreshSourceBlock key={s.source} s={s} today={data.today} lead={setupWhy(stopOf(s))} />
      ))}
      {refreshing && tries.current < POLL_TRIES && <p className="small muted" role="status">Обновляем числа: блок обновится сам.</p>}
      {refreshing && tries.current >= POLL_TRIES && <p className="small muted" role="status">Обновление идет дольше обычного: откройте страницу позже.</p>}
    </div>
  );
}

const stopOf = (s: FreshSource) => ({ key: s.source, reason: s.reason });

/** lead: числа ждут «Настройку сайта» (счетчик, сайт в Вебмастере или код на сайте): ее шаг вместо причины источника. */
function FreshSourceBlock({ s, today, lead }: { s: FreshSource; today: string; lead: SetupWhy | null }) {
  const all = (FRESH_ROWS[s.source] ?? []).filter((r) => s.metrics.some((m) => m.key === r.key));
  // роботов не было: «все» и «без роботов» совпали, вторая одинаковая строка ничего не добавляет
  const cells = (key: string) => [dayValue(s.today, key).text, dayValue(s.yesterday, key).text, weekValue(s, key).text].join();
  const rows = all.filter((r) => r.key !== "visits" || !all.some((x) => x.key === "visits_no_robots") || cells("visits") !== cells("visits_no_robots"));
  const own = useSeatText();
  const reason = lead ? sentence(lead.note) : freshReason(s);
  const why = reason && own(reason);
  const hasNumbers = s.status === "ok";
  return (
    <div className={`stack fresh-src${hasNumbers ? "" : " fresh-line"}`} data-fresh-source={s.source} data-status={s.status} style={{ gap: 6 }}>
      <strong>{s.origin}</strong>
      {hasNumbers && rows.length > 0 && (
        <div className="table-wrap">
          <table className="t fresh-table">
            <thead>
              <tr>
                <th>Показатель</th>
                <th className="r">Сегодня, {dayText(today)}</th>
                <th className="r">Вчера</th>
                <th className="r">7 дней</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const t = dayValue(s.today, r.key);
                const y = dayValue(s.yesterday, r.key);
                const w = weekValue(s, r.key);
                return (
                  <tr key={r.key} data-row={r.key}>
                    <td>{r.label}</td>
                    <td className={`r${t.known ? "" : " muted"}`}>{t.text}</td>
                    <td className={`r${y.known ? "" : " muted"}`}>{y.text}</td>
                    <td className={`r${w.known ? "" : " muted"}`}>
                      {w.text}
                      {w.note && <div className="small muted">{w.note}</div>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {why && (
        <p className="small" data-role="fresh-reason">
          {why}
          {(lead || freshNeedsConnect(s)) && (
            <>
              {" "}
              <ConnectLink lead={lead} />
            </>
          )}
        </p>
      )}
      {(hasNumbers || s.fetched_at) && <p className="small muted" data-role="fresh-foot">{freshFoot(s)}{freshHint(s) && <> <Hint label="О свежих числах">{freshHint(s)}</Hint></>}</p>}
      {hasNumbers && (s.today?.state === "empty" || s.yesterday?.state === "empty") && (
        <p className="small muted">«Не зафиксировано»: сервис за этот день строк не прислал, это не ноль.</p>
      )}
    </div>
  );
}
