import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { PackageHistoryItem, PackageView } from "../api/types";
import { Badge, Banner, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { safeHttps } from "./ManualPublishing";
import { awaitsText, carryText, countText, MONTH_STATE_TEXT, PACKAGE_REASON_TEXT, planLabel, remainingText, shortText } from "./packageText";

/** Месяцы пакета таблицей: оплачено, перенесено, подготовлено, согласовано, вышло. Общая для кабинета и админки. */
export function PackageMonths({ view }: { view: PackageView }) {
  return (
    <div className="table-wrap cards-sm">
      <table className="t t-cards dense" aria-label="Пакет по месяцам">
        <thead>
          <tr>
            <th>Месяц</th>
            <th>Период</th>
            <th>К выпуску</th>
            <th>Подготовлено</th>
            <th>Согласовано</th>
            <th>Вышло</th>
            <th>Состояние</th>
          </tr>
        </thead>
        <tbody>
          {view.months.map((m) => (
            <tr key={m.n}>
              <td className="card-title">Месяц {m.n}</td>
              <td data-label="Период">
                {fmtDate(m.from)} – {fmtDate(m.to)}
              </td>
              <td data-label="К выпуску">
                {m.state === "future" && m.due === null ? `${m.paid} по тарифу` : countText(m.due)}
              </td>
              <td data-label="Подготовлено">{countText(m.prepared)}</td>
              <td data-label="Согласовано">{countText(m.approved)}</td>
              <td data-label="Вышло">{countText(m.published)}</td>
              <td data-label="Состояние">
                {MONTH_STATE_TEXT[m.state]}
                {carryText(m) && <span className="small muted"> · {carryText(m)}</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function History() {
  const api = useApi();
  const [extra, setExtra] = useState<PackageHistoryItem[]>([]);
  const [busy, setBusy] = useState(false);
  const q = useAsync(() => api.getPackageHistory(20, 0), [api]);
  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем историю" />;
  if (q.status === "error") return <p className="small muted">История работ не загрузилась. Обновите страницу.</p>;
  const items = [...q.data.items, ...extra];
  if (q.data.total === 0) return <p className="small muted">Вышедших статей пока нет.</p>;
  async function more() {
    setBusy(true);
    try {
      setExtra([...extra, ...(await api.getPackageHistory(20, items.length)).items]);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="stack" data-testid="package-history">
      <ul className="plain">
        {items.map((i, n) => (
          <li key={`${i.published_at}-${n}`} className="small">
            {fmtDate(i.published_at)}: {safeHttps(i.url) ? <a href={safeHttps(i.url) ?? undefined} rel="noopener noreferrer" target="_blank">{i.title}</a> : i.title}
            {i.package && <span className="muted"> · {i.after_term ? "после срока пакета" : `месяц ${i.month} пакета`}</span>}
          </li>
        ))}
      </ul>
      {items.length < q.data.total && (
        <button className="btn sm" disabled={busy} onClick={() => void more()}>
          {busy ? "Загружаем…" : "Показать еще"}
        </button>
      )}
    </div>
  );
}

/** Тариф и учет оплаченных статей в «Настройках» клиента: только чтение, без цен. Тариф назначает администратор. */
export function PackageCard({ onSummary }: { onSummary?: (text: string | null) => void } = {}) {
  const api = useApi();
  const q = useAsync(() => api.getPackage(), [api]);
  // строка «Настроек» свернута: главное число видно в ней
  const summary = q.status !== "ready" ? (q.status === "error" ? "Нет данных" : null) : !q.data.package ? "Тариф не назначен" : shortText(q.data);
  useEffect(() => onSummary?.(summary), [onSummary, summary]);
  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем тариф" />;
  if (q.status === "error") {
    return (
      <section className="card stack" aria-labelledby="pkg-h">
        <h2 id="pkg-h">Тариф и статьи</h2>
        <p className="small muted">Не удалось загрузить тариф. Обновите страницу.</p>
      </section>
    );
  }
  const v = q.data;
  const p = v.package;
  return (
    <section className="card stack" aria-labelledby="pkg-h" data-testid="package-card">
      <div className="panel-title">
        <h2 id="pkg-h">Тариф и статьи</h2>
        {p ? <Badge tone="ok">Назначен</Badge> : <Badge tone="warn">Не назначен</Badge>}
      </div>
      {!p && <p className="small">Тариф еще не назначен. Его назначает администратор Echo AI, учет статей начнется с даты начала работы.</p>}
      {!p && (
        <>
          <h3>Выполненные работы</h3>
          <History />
        </>
      )}
      {p && v.totals && (
        <>
          <p className="small">
            {planLabel(p.title, p.articles_per_month, p.term_months)} {p.awaits_first_article ? awaitsText(p.started_on) : `Начало работы: ${fmtDate(p.started_on)}, срок до ${fmtDate(v.ends_on)}.`} Всего оплачено статей: {v.totals.paid}
            {v.totals.opening_balance > 0 ? `, плюс ${v.totals.opening_balance} перенесено из прежнего тарифа` : ""}.
          </p>
          <p data-testid="package-remaining">{remainingText(v)}</p>
          {v.reasons.length > 0 && (
            <Banner kind="info">
              <b>Почему вышло меньше, чем по графику.</b>
              <ul className="plain">
                {v.reasons.map((r) => (
                  <li key={r}>{PACKAGE_REASON_TEXT[r]}</li>
                ))}
              </ul>
            </Banner>
          )}
          {!p.awaits_first_article && <PackageMonths view={v} />}
          <p className="small muted">Недостающие статьи месяца переносятся на следующий месяц, остаток после срока выпускается без доплаты. Тариф меняет только администратор.</p>
          <h3>Выполненные работы</h3>
          <History />
        </>
      )}
    </section>
  );
}
