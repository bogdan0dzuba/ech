import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { PlanCoverage, PlanItem, SitePlanState } from "../api/types";
import { useSessionOptional } from "../auth/session";
import { errorText } from "../errors";
import { isOwner } from "../roles";
import { retryText } from "../analysis";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, sentence } from "../ui/kit";
import { planErrorText, PRIORITY, ROLE, stopText, whereText } from "./sitePlanModel";

const POLL_MS = 5000;

const COVER: Record<PlanCoverage["status"], { label: string; tone?: "ok" | "warn" }> = {
  ok: { label: "Замечаний нет", tone: "ok" },
  problem: { label: "Есть замечания", tone: "warn" },
  no_data: { label: "Нет данных" },
};

function ItemRow({ item }: { item: PlanItem }) {
  const p = PRIORITY[item.priority];
  const where = whereText(item);
  return (
    <tr data-item={item.id} data-priority={item.priority}>
      <td>
        <Badge tone={p.tone}>{p.label}</Badge>
        {item.kind === "recommendation" && (
          <div className="small muted" style={{ marginTop: 4 }}>
            Рекомендация
          </div>
        )}
      </td>
      <td>
        <strong>{item.title}</strong>
        <div className="small">{item.what}</div>
        {item.why && <div className="small muted">{item.why}</div>}
      </td>
      <td>
        {where.shown.length === 0 ? (
          <span className="small muted">весь сайт</span>
        ) : (
          <ul className="small" style={{ margin: 0, paddingLeft: 16 }}>
            {where.shown.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        )}
        {where.more > 0 && <div className="small muted">и еще: {where.more}</div>}
      </td>
      <td>
        <div className="small">{item.fix}</div>
      </td>
      <td>
        <div className="small">{item.fix_by.length ? item.fix_by.map((r) => ROLE[r]).join("; ") : "нет данных"}</div>
        {item.adapter.fits && (
          <div className="small muted" title={item.adapter.note ?? undefined}>
            Для материалов, опубликованных Echo AI, подойдет <Link to="/edit">безопасная правка</Link> ({item.adapter.available ? "включена" : "пока не включена"}); остальные страницы исправляете вы или разработчик
          </div>
        )}
      </td>
      <td>
        <div className="small">{item.source.name}</div>
        <div className="small muted">{item.source.checked_at ? fmtDate(item.source.checked_at) : "дата неизвестна"}</div>
      </td>
    </tr>
  );
}

function Plan({ state }: { state: SitePlanState }) {
  const plan = state.plan;
  if (!plan) return null;
  const t = plan.totals;
  const again = retryText(state.retry_at);
  return (
    <div className="stack-lg">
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
        <div className="table-wrap">
          <table className="t" aria-label="План оптимизации">
            <thead>
              <tr>
                <th>Срочность</th>
                <th>Что найдено</th>
                <th>Где</th>
                <th>Что сделать</th>
                <th>Кто исправит</th>
                <th>Источник, дата</th>
              </tr>
            </thead>
            <tbody>
              {plan.items.map((i) => (
                <ItemRow key={i.id} item={i} />
              ))}
            </tbody>
          </table>
        </div>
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
      <PageHead
        title="План оптимизации"
        sub="Что на сайте мешает поиску, где именно, почему и кто может это исправить. Сайт только читается, ничего на нем не меняется."
      />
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
                Сайт: <strong>{data.site}</strong>. План не обещает позиций и трафика: это список найденных технических замечаний.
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
