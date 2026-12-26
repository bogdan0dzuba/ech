import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { PlanCoverage, PlanItem, SitePlanState } from "../api/types";
import { useSessionOptional } from "../auth/session";
import { errorText } from "../errors";
import { isOwner } from "../roles";
import { retryText } from "../analysis";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, sentence } from "../ui/kit";
import "./Settings.css";
import { planErrorText, PRIORITY, ROLE, stopText, whereText } from "./sitePlanModel";

const POLL_MS = 5000;

const COVER: Record<PlanCoverage["status"], { label: string; tone?: "ok" | "warn" }> = {
  ok: { label: "Замечаний нет", tone: "ok" },
  problem: { label: "Есть замечания", tone: "warn" },
  no_data: { label: "Нет данных" },
};

/** Замечание строкой: название и срочность сразу, подробности по нажатию. Срочное раскрыто. */
function ItemRow({ item }: { item: PlanItem }) {
  const p = PRIORITY[item.priority];
  const where = whereText(item);
  return (
    <li className="set-item" data-item={item.id} data-priority={item.priority}>
      <details className="set-row" open={item.priority === "high"}>
        <summary className="set-head">
          <span className="set-name">{item.title}</span>
          <span className="set-value"><Badge tone={p.tone}>{p.label}</Badge></span>
        </summary>
        <div className="set-body">
          <dl className="plan-dl">
            <div>
              <dt>Что найдено</dt>
              <dd>
                {item.kind === "recommendation" && <span className="muted">Рекомендация. </span>}
                {item.what}
                {item.why && <div className="muted">{item.why}</div>}
              </dd>
            </div>
            <div>
              <dt>Где</dt>
              <dd>
                {where.shown.length === 0 ? <span className="muted">весь сайт</span> : where.shown.map((w) => <div key={w}>{w}</div>)}
                {where.more > 0 && <div className="muted">и еще: {where.more}</div>}
              </dd>
            </div>
            <div>
              <dt>Что сделать</dt>
              <dd>{item.fix}</dd>
            </div>
            <div>
              <dt>Кто исправит</dt>
              <dd>
                <span>{item.fix_by.length ? item.fix_by.map((r) => ROLE[r]).join("; ") : "нет данных"}</span>
                {item.adapter.fits && (
                  <div className="muted" title={item.adapter.note ?? undefined}>
                    Для материалов, опубликованных Echo AI, подойдет <Link to="/edit">безопасная правка</Link> ({item.adapter.available ? "включена" : "пока не включена"}); остальные страницы исправляете вы или разработчик
                  </div>
                )}
              </dd>
            </div>
            <div>
              <dt>Источник</dt>
              <dd>{item.source.name}, {item.source.checked_at ? fmtDate(item.source.checked_at) : "дата неизвестна"}</dd>
            </div>
          </dl>
        </div>
      </details>
    </li>
  );
}

function Plan({ state }: { state: SitePlanState }) {
  const plan = state.plan;
  if (!plan) return null;
  const t = plan.totals;
  const again = retryText(state.retry_at);
  return (
    <div className="stack-lg set">
      {state.outdated && (
        <Banner kind="warn">
          Адрес сайта в кабинете изменился после этой проверки. План относится к прежнему адресу {plan.site_url ?? "нет данных"}: запустите проверку заново.
        </Banner>
      )}
      {plan.status === "no_data" ? (
        <Banner kind="warn">
          Сайт проверить не удалось. {plan.reason ? `${sentence(plan.reason)} ` : ""}Данных нет: это не оценка сайта.{again ? ` ${again}` : ""}
        </Banner>
      ) : (
        <>
          <p className="small" data-testid="plan-summary">
            {t.items === 0
              ? "Замечаний не найдено."
              : `Найдено пунктов: ${t.items} (срочно: ${t.high}, важно: ${t.medium}, можно позже: ${t.low}).`}{" "}
            Проверок без замечаний: {t.ok}. Без данных: {t.no_data}.
          </p>
          <p className="small muted">
            Проверка от {fmtDate(plan.built_at)}. Страниц проверено: {plan.crawl.checked}
            {plan.crawl.found > plan.crawl.checked ? ` из ${plan.crawl.found}` : ""}.
            {plan.crawl.partial ? ` Обход неполный: ${stopText(plan.crawl.stop)}. Проверки, которым нужны все страницы, показаны как «нет данных».` : ""}
          </p>
        </>
      )}
      {plan.items.length > 0 && (
        <section className="set-group" aria-labelledby="plan-items">
          <h2 id="plan-items" className="set-title">Что исправить</h2>
          <ul className="set-list plan-items" aria-labelledby="plan-items">
            {plan.items.map((i) => <ItemRow key={i.id} item={i} />)}
          </ul>
        </section>
      )}
      {plan.coverage.length > 0 && (
        <details className="card">
          <summary>Что проверено ({plan.coverage.length})</summary>
          <ul className="stack" style={{ listStyle: "none", padding: 0, margin: "12px 0 0" }}>
            {plan.coverage.map((c) => (
              <li key={c.id} data-check={c.id} data-status={c.status} className="small">
                <Badge tone={COVER[c.status].tone}>{COVER[c.status].label}</Badge> {c.title}
                {c.status === "no_data" && c.reason ? <span className="muted">: {c.reason}</span> : null}
              </li>
            ))}
          </ul>
        </details>
      )}
      <p className="small muted">{plan.note}</p>
    </div>
  );
}

export default function SitePlan() {
  const api = useApi();
  const session = useSessionOptional();
  const owner = !!session && session.state.status === "ready" && isOwner(session.state.me);
  const [view, setView] = useState<{ status: "loading" } | { status: "error"; error: Error } | { status: "ready"; data: SitePlanState }>({ status: "loading" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    return api.getSitePlan().then(
      (data) => setView({ status: "ready", data }),
      (e) => setView({ status: "error", error: e as Error }),
    );
  }, [api]);

  useEffect(() => {
    let alive = true;
    void api.getSitePlan().then(
      (data) => alive && setView({ status: "ready", data }),
      (e) => alive && setView({ status: "error", error: e as Error }),
    );
    return () => {
      alive = false;
    };
  }, [api]);

  const data = view.status === "ready" ? view.data : null;
  const running = !!data?.running;
  const waitSeconds = data?.retry_after ?? 0;

  // Пока запуск идет, спрашиваем сервер раз в несколько секунд, пока не придет результат.
  useEffect(() => {
    if (!running) return;
    const timer = setTimeout(() => void load(), POLL_MS);
    return () => clearTimeout(timer);
  }, [running, view, load]);

  // Кнопка снова доступна, когда прошел интервал между запусками.
  useEffect(() => {
    if (!data || waitSeconds <= 0 || running) return;
    const timer = setTimeout(() => setView({ status: "ready", data: { ...data, retry_after: 0 } }), waitSeconds * 1000);
    return () => clearTimeout(timer);
  }, [data, waitSeconds, running]);

  async function run() {
    setBusy(true);
    setError(null);
    try {
      setView({ status: "ready", data: await api.runSitePlan() });
    } catch (e) {
      setError(planErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHead title="План оптимизации" />
      {view.status === "loading" && <LoadingBlock rows={4} />}
      {view.status === "error" && <ErrorState title="Не удалось загрузить страницу" hint={errorText(view.error)} onRetry={() => void load()} />}
      {data && (
        <div className="stack-lg">
          {error && <Banner kind="crit">{error}</Banner>}
          {data.site === null ? (
            <EmptyState
              title="Адрес сайта не указан"
              action={
                <Link className="btn primary" to="/connect">
                  Открыть «Подключения»
                </Link>
              }
            >
              Сначала сохраните адрес сайта: проверять нечего.
            </EmptyState>
          ) : (
            <div className="card stack">
              <p className="small">
                Сайт: <strong>{data.site}</strong>.{/* у готового плана то же говорит его пояснение */}{!data.plan && " Проверка только читает его."}
              </p>
              {running && <Banner kind="info">Идет проверка сайта, обычно до нескольких минут. Страница обновится сама.</Banner>}
              {!owner && <Banner kind="info">Запускает проверку только владелец клиента.</Banner>}
              {owner && (
                <div className="row">
                  <button className="btn primary" disabled={busy || running || waitSeconds > 0} onClick={() => void run()}>
                    {data.plan ? "Проверить заново" : "Проверить сайт"}
                  </button>
                  {waitSeconds > 0 && !running && (
                    <span className="small muted">Следующую проверку можно запустить примерно через {Math.max(1, Math.ceil(waitSeconds / 60))} мин.</span>
                  )}
                </div>
              )}
            </div>
          )}
          {data.site !== null && !data.plan && !running && (
            <EmptyState title="План еще не составлялся">Нажмите «Проверить сайт»: мы обойдем страницы сайта и покажем, что стоит исправить.</EmptyState>
          )}
          <Plan state={data} />
        </div>
      )}
    </>
  );
}
