import { Link } from "react-router-dom";
import { useSessionOptional, useSiteOff, useTeam } from "../auth/session";
import { isSeat } from "../roles";
import { useSeatText } from "./ConnectLink";
import { useApi } from "../api/context";
import type { AnalyticsPeriod, DateRange, InsightChange, Insights } from "../api/types";
import { errorText } from "../errors";
import { Hint } from "../ui/Hint";
import { ErrorState, LoadingBlock, useAsync } from "../ui/kit";

type System = "all" | "yandex" | "google";

/** Сколько заметных изменений показывать строками; остальные («без заметных», «мало данных») одной строкой ниже. */
const MAX_LINES = 3;

const MARK: Record<InsightChange["trend"], { sign: string; cls: string; label: string }> = {
  up: { sign: "↑", cls: "wc-up", label: "рост" },
  down: { sign: "↓", cls: "wc-down", label: "снижение" },
  flat: { sign: "–", cls: "wc-flat", label: "без заметных изменений" },
  small_base: { sign: "–", cls: "wc-flat", label: "мало данных для процента" },
};

const notable = (c: InsightChange) => c.trend === "up" || c.trend === "down";

/** Пунктов «Что делать» на экране; остальные «и еще N». */
const MAX_ACTIONS = 3;

/**
 * Что показать при выбранной системе: Яндекс и Google не смешиваем, «Все системы» показывает оба. «Ничего делать не нужно»
 * считается по той же системе: есть ее сравнение, нет ее пунктов и ни один ее источник не в сбое (приемка PR 871, З2).
 */
export function forSystem(body: Insights, system: System): Insights {
  const pick = <T extends { system: string }>(xs: T[]) => (system === "all" ? xs : xs.filter((x) => x.system === system));
  const changes = pick(body.changes);
  const notCompared = pick(body.not_compared);
  const actions = pick(body.actions);
  return {
    ...body,
    changes,
    not_compared: notCompared,
    actions,
    nothing_to_do: changes.length > 0 && actions.length === 0 && !notCompared.some((m) => m.status === "error"),
  };
}

function Rest({ items: rest }: { items: InsightChange[] }) {
  if (!rest.length) return null;
  return (
    <details className="small muted" data-role="rest">
      {/* С3 «сломай»: сверх трех строк могут остаться заметные изменения, их нельзя называть «без заметных» */}
      <summary>
        {rest.some(notable) ? `Еще изменения и остальное (${rest.length})` : `Остальное без заметных изменений (${rest.length})`}
      </summary>
      <ul className="wc-list">
        {rest.map((c) => (
          <li key={`${c.code}-${c.source}-${c.metric}`} data-trend={c.trend}>
            {notable(c) && <span className={`wc-mark ${MARK[c.trend].cls}`} aria-label={MARK[c.trend].label}>{MARK[c.trend].sign}</span>}
            <span>{c.text}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}

/** Клиенту остается только «Нужно от вас»: пункты «Проверить» это наша работа. */
export const forClient = (data: Insights): Insights => ({ ...data, actions: data.actions.filter((a) => a.kind === "client") });

export function WhatChangedBody({ data: all, team = true }: { data: Insights; team?: boolean }) {
  const state = useSessionOptional()?.state;
  const seat = state?.status === "ready" && isSeat(state.me);
  const own = useSeatText();
  const mine = team ? all : forClient(all);
  // клиенту, чей сайт ведет сотрудник, не даем дел «Подключений» и дел владельца (цели, переподключение, Issue #2009): их делает менеджер
  const data = seat ? { ...mine, actions: mine.actions.filter((a) => a.kind !== "client" && !a.link?.startsWith("/connect")) } : mine;
  const off = useSiteOff(); // сайт отключен: только наблюдения, без причин и дел
  const lines = data.changes.filter(notable).slice(0, MAX_LINES);
  const rest = data.changes.filter((c) => !lines.includes(c));
  const broken = data.not_compared.some((m) => m.status === "error");
  const skipped = data.not_compared.map((m) => `${m.title} (${own(m.text).replace(/\.$/, "")})`).join("; ");
  // клиенту колонка нужна, только когда от него что-то требуется
  const asks = !off && (team || data.actions.length > 0);
  // менять нечего и делать нечего: одна строка вместо двух колонок
  if (data.nothing_to_do && data.changes.length > 0 && !lines.length && !data.not_compared.length) return (
    <div className="wc-quiet" data-role="quiet">
      <p><b>Заметных изменений нет, делать ничего не нужно.</b></p>
      <Rest items={rest} />
      {data.context?.text && <p className="small muted" data-role="context">{data.context.text}</p>}
    </div>
  );
  return (
    <div className={asks ? "wc-grid" : undefined}>
      <div className="stack" style={{ gap: 8 }}>
        <h3 className="wc-h">Что изменилось</h3>
        {lines.length === 0 && rest.length === 0 && (
          <p className="small">Сравнивать пока нечего: за этот период нет полных чисел ни у одного источника.</p>
        )}
        {lines.length > 0 && (
          <ul className="wc-list">
            {lines.map((c) => (
              <li key={`${c.code}-${c.source}-${c.metric}`} data-trend={c.trend}>
                <span className={`wc-mark ${MARK[c.trend].cls}`} aria-label={MARK[c.trend].label}>{MARK[c.trend].sign}</span>
                <span>{c.text}</span>
              </li>
            ))}
          </ul>
        )}
        {lines.length === 0 && rest.length > 0 && <p className="small">Заметных изменений нет.</p>}
        <Rest items={rest} />
        {data.not_compared.length > 0 && !off && (team || broken ? (
          <p className="small muted" data-role="not-compared">Не сравнивали: {skipped}.</p>
        ) : (
          <details className="small muted" data-role="not-compared"><summary>Не сравнивали ({data.not_compared.length})</summary>{skipped}.</details>
        ))}
        {data.context?.text && <p className="small muted" data-role="context">{data.context.text}</p>}
      </div>
      {asks && <div className="stack" style={{ gap: 8 }}>
        <h3 className="wc-h">{team ? "Что делать" : "Нужно от вас"}</h3>
        {data.actions.length > 0 ? (
          <ol className="wc-list wc-actions">
            {data.actions.slice(0, MAX_ACTIONS).map((a) => (
              <li key={`${a.code}-${a.system}`} data-kind={a.kind}>
                {team && <span className="wc-kind">{a.kind === "client" ? "Нужно от вас" : "Проверить"}</span>}
                <span>{a.text}{a.link && a.link_text && <> <Link to={a.link}>{a.link_text}</Link></>}</span>
              </li>
            ))}
          </ol>
        ) : (
          <p className="small">
            {data.nothing_to_do
              ? "Ничего делать не нужно: по собранным числам поводов нет."
              : broken
                ? "Пока нечего предложить: часть чисел сейчас не читается (см. «Не сравнивали»)."
                : "Пока нечего предложить: сначала нужны числа за полный период."}
          </p>
        )}
        {data.actions.length > MAX_ACTIONS && <p className="small muted">И еще {data.actions.length - MAX_ACTIONS}.</p>}
        {/* Д2 «документы»: DO-3 (drop_check) считается за выбранные даты, остальные шаги по сегодняшнему состоянию */}
        {data.period === "custom" && data.actions.some((a) => a.code !== "drop_check") && (
          <p className="small muted" data-role="actions-today">
            {data.actions.some((a) => a.code === "drop_check")
              ? "Шаги, кроме проверки падения, по состоянию на сегодня, а не на выбранные даты."
              : "Шаги по состоянию на сегодня, а не на выбранные даты."}
          </p>
        )}
      </div>}
    </div>
  );
}

/** Блок «Что изменилось и что делать» (docs/WHAT-CHANGED.md, решение 871): те же числа и тот же период, что плитки «Обзора». */
export function WhatChanged({ period, range, system }: { period: AnalyticsPeriod; range?: DateRange | null; system: System }) {
  const api = useApi();
  const team = useTeam();
  const off = useSiteOff();
  // свои даты (решение 879): диапазон уходит в запрос, ключ дат в зависимостях, чтобы смена дат перезапрашивала
  const r = period === "custom" && range ? range : undefined;
  const rk = r ? `${r.from}/${r.to}` : "";
  const q = useAsync(() => api.getInsights(period, r), [api, period, rk]);
  return (
    <section className="card stack wc" aria-label={team && !off ? "Что изменилось и что делать" : "Что изменилось"}>
      {q.status === "loading" && <LoadingBlock rows={3} label="Загружаем выводы" />}
      {q.status === "error" && <ErrorState title="Не удалось загрузить выводы" hint={errorText(q.error)} onRetry={q.retry} />}
      {q.status === "ready" && (
        <>
          <WhatChangedBody data={forSystem(q.data, system)} team={team} />
          <p className="small muted wc-foot">Сравнение {q.data.caption}. <Hint label="О выводах">Только наблюдения по числам: причины не угадываем, позиции и трафик не обещаем.</Hint></p>
        </>
      )}
    </section>
  );
}
