import { Link } from "react-router-dom";
import { normalizeFinCommerceSummary, normalizeStatementDaily } from "../api/client";
import { useApi } from "../api/context";
import { ApiRequestError, type FinCommerceSummary } from "../api/types";
import { Banner, ErrorState, LoadingBlock, useAsync } from "../ui/kit";
import { isAdminOnly, isSectionClosed } from "./aiKeysModel";
import { commerceSummaryText, fmtDay, fmtMoney, paymentErrorText } from "./paymentsModel";

const rub = (amount: number | null) => amount === null || !Number.isSafeInteger(amount) ? "нет данных" : fmtMoney(amount, "RUB");

function Figures({ rows }: { rows: [string, string | number][] }) {
  return (
    <dl className="kpis" style={{ margin: 0 }}>
      {rows.map(([title, value]) => (
        <div key={title} style={{ minWidth: 0 }}>
          <dt className="muted">{title}</dt>
          <dd style={{ margin: 0, overflowWrap: "anywhere", fontVariantNumeric: "tabular-nums" }}>
            <strong>{value}</strong>
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function BusinessFigures({ summary: s, today, refresh }: {
  summary: FinCommerceSummary | null; today: string; refresh?: () => void;
}) {
  if (!s) return <Banner kind="info">Нет данных для финансовой сводки.</Banner>;
  const b = s.business;
  if (!b) return <Banner kind="admin">{commerceSummaryText(s)}</Banner>;
  const withoutPrice = s.paying > 0 && s.price_missing === s.paying;
  return (
    <section className="card stack" aria-label="Финансовая сводка">
      <div className="panel-title">
        <h2>Договоры на {fmtDay(today)}</h2>
        {refresh && <button className="btn sm" onClick={refresh}>Обновить финансы</button>}
      </div>
      <Figures rows={[
        ["Сайтов с действующим договором", s.paying],
        ["Оплачено сайтов на сегодня", b.covered_today],
        ["Платящие организации", b.paid_organizations ?? "нет данных"],
        ["Сумма договоров в месяц", rub(withoutPrice ? null : s.mrr_minor)],
        ["Средняя цена сайта", rub(s.avg_minor)],
        ["Ожидается за 30 дней", rub(b.expected_missing && !s.expected_30d_minor ? null : s.expected_30d_minor)],
        ["Цена не задана", s.price_missing],
      ]} />
      <p className="muted">
        {b.covered_without_organization == null
          ? "Нет данных о группировке оплаченных сайтов."
          : <>Оплаченных сайтов без подтвержденной организации — {b.covered_without_organization}. {b.covered_without_organization > 0 && "Число организаций неполное."}</>}
        {" "}<a href="/admin/finance/organizations">Состав организаций</a>
      </p>
      {(s.price_missing > 0 || b.expected_missing > 0 || b.estimate_missing > 0) && (
        <Banner kind="warn">
          В суммы вошли только договоры с ценой. Без цены среди ожидаемых платежей — {b.expected_missing},
          среди договоров для оценки начислений и долга — {b.estimate_missing}.
        </Banner>
      )}
      <h3>С начала месяца по {fmtDay(today)}</h3>
      <Figures rows={[
        ["Поступило по выпискам от внешних проектов", rub(b.statement_minor)],
        ["Получено по отмеченным оплатам", rub(b.marked_minor)],
        ["Отмечено платежей", b.marked_count],
        ["Разница между отметками и выписками", rub(b.difference_minor)],
        ["Начислено за дни работы в этом месяце, оценка", rub(b.estimated_month_minor)],
        ["Долг на сегодня, оценка за весь срок", rub(b.estimated_debt_minor)],
      ]} />
      {(b.pause_missing ?? 0) > 0 && (
        <Banner kind="warn">Оценка начислений и долга неполная. Из-за неизвестных дат паузы пропущено договоров — {b.pause_missing}.</Banner>
      )}
      {(b.history_missing ?? 0) > 0 && (
        <Banner kind="warn">
          Начисления за месяц неполные. Из-за смены или закрытия договора пропущено сайтов — {b.history_missing}.
          Долг учитывает только открытые договоры.
        </Banner>
      )}
      {!b.statement_complete && (
        <Banner kind="warn">{b.statement_minor === null ? "Нет данных выписок за период." : "Выписки за период неполные."} Разница не рассчитана.</Banner>
      )}
      {b.unassigned_minor !== null && b.unassigned_minor > 0 && (
        <Banner kind="warn">Без привязки к проекту поступило {rub(b.unassigned_minor)}. Для сверки нужна разметка операций.</Banner>
      )}
      <details>
        <summary>Как читать показатели</summary>
        <p>Один сайт соответствует одному проекту. Учитываем действующие платные договоры внешних проектов, включая ожидающие оплату. Оплаченные сайты имеют непрерывное покрытие с начала договора. Внутренних проектов вне расчета — {s.internal}.</p>
        <p>Платящую организацию учитываем один раз, если хотя бы один ее сайт оплачен на сегодня. Состав подтверждает сотрудник. Сайты без связи с организацией входят только в показатели по сайтам и деньгам.</p>
        <p>Пересчет на год при неизменных ценах — {rub(b.annual_minor)}. Это условная сумма за 12 месяцев. Среднюю цену считаем по сайтам с ценой. В ожиданиях учитываем одну месячную цену на договор, включая просрочку и договоры с близкой датой начала.</p>
        <p>Поступления и отметки считаем отдельно в рублях по дате операции и дате оплаты. Аванс учитывается один раз. Разница равна сумме отметок за вычетом поступлений по полным выпискам с разметкой проектов.</p>
        <p>В сумму действующих договоров не входят приостановленные и закрытые проекты. В начисления за месяц по открытым договорам входят и дни работы до приостановки или отключения сайта. Дни паузы исключаем из начислений и долга. Долг по открытому платному договору сохраняется при паузе и отключении сайта. В него входят только дни работы без покрытия. День остановки исключаем, день возобновления учитываем по московскому времени. Оплата во время паузы уменьшает прежний долг, если покрывает эти дни. Историю закрытых договоров в оценку долга не включаем.</p>
      </details>
    </section>
  );
}

/** Накопительные суммы на выбранные даты. Исходный ряд уже сверен со сводкой. */
function ReceiptsChart({ daily, today, total }: { daily: { date: string; amount_minor: number }[]; today: string; total: number }) {
  const last = Number(today.slice(-2));
  const days = [...new Set(Array.from({ length: 7 }, (_, i) => 1 + Math.round(i * (last - 1) / 6)))];
  return <figure className="business-chart">
    <div className="business-chart-bars" aria-label="Накопительные поступления">
      {days.map((day) => {
        const date = today.slice(0, 8) + String(day).padStart(2, "0");
        const value = daily.filter((row) => row.date <= date).reduce((n, row) => n + row.amount_minor, 0);
        const label = fmtDay(date) + " · " + rub(value);
        return <div className="business-chart-point" key={date} aria-label={label} title={label}>
          <div className="business-chart-track">
            <small>{(value / 100).toLocaleString("ru-RU", { notation: value >= 100000000 ? "compact" : "standard", maximumFractionDigits: 0 })}</small>
            <i style={{ height: (total ? value / total * 100 : 0) + "%" }} />
          </div>
          <small>{String(day).padStart(2, "0")}</small>
        </div>;
      })}
    </div>
    <figcaption>Накопительно, в рублях · день месяца</figcaption>
  </figure>;
}

/** Сводка обзора использует те же данные, что и раздел финансов. */
function OverviewFigures({ summary: s, today, refresh }: {
  summary: FinCommerceSummary; today: string; refresh: () => void;
}) {
  const b = s.business;
  if (!b) return <Banner kind="admin">{commerceSummaryText(s)}</Banner>;
  // Без связи с организацией сайт может принадлежать уже учтенному клиенту.
  const incompleteOrganizations = b.paid_organizations == null ||
    (b.covered_today > 0 && (b.covered_without_organization == null || b.covered_without_organization > 0));
  const organizations = incompleteOrganizations
    ? (b.paid_organizations != null && b.paid_organizations > 0 ? "не менее " + b.paid_organizations : "нет данных")
    : b.paid_organizations ?? "нет данных";
  const organizationHint = "Оплачено сайтов · " + b.covered_today + (incompleteOrganizations
    ? " · состав неполный" + (b.paid_organizations != null ? " · подтверждено организаций · " + b.paid_organizations : "")
    : "");
  const validToday = /^\d{4}-\d{2}-\d{2}$/.test(today) && Number.isFinite(Date.parse(today + "T00:00:00Z")) &&
    new Date(today + "T00:00:00Z").toISOString().slice(0, 10) === today;
  const daily = b.statement_complete && b.unassigned_minor === 0 && validToday
    ? normalizeStatementDaily(b.statement_daily, b.statement_minor, today) : null;
  const metrics: [string, string | number, string, string][] = [
    ["Платящие клиенты", organizations, organizationHint, "/admin/finance/organizations"],
    ["Выручка в месяц", rub(s.paying > 0 && s.price_missing === s.paying ? null : s.mrr_minor), s.price_missing > 0 ? "Часть цен не задана" : "По действующим договорам", "/admin/finance"],
    ["Поступило за месяц", rub(b.statement_minor), b.statement_complete ? "По выпискам" : "Выписки неполные", "/admin/finance/transactions"],
    ["Начислено за месяц", rub(b.estimated_month_minor), "Оценка по тарифам", "/admin/finance"],
  ];
  const rows: [string, string, string | number][] = [
    ["Платящие организации", incompleteOrganizations ? "Число неполное: есть сайты без подтвержденной организации" : "Хотя бы один оплаченный сайт", organizations],
    ["Сайты с платным договором", "С учетом ожидающих оплату", s.paying],
    ["Средняя цена сайта в месяц", "По договорам с указанной ценой", rub(s.avg_minor)],
    ["Выручка в пересчете на год", "При текущих ценах", rub(b.annual_minor)],
  ];
  return <>
    <div className="business-kpis" aria-label="Основные показатели">
      {metrics.map(([label, value, hint, to]) => <Link className="business-metric" key={label} to={to}>
        <span>{label}</span><strong>{value}</strong><small>{hint}</small>
      </Link>)}
    </div>
    <section className="business-panel business-receipts" aria-label="Поступления с начала месяца">
      <div className="business-panel-head"><h2>Поступления с начала месяца</h2>
        <Link to="/admin/finance/transactions">Все операции</Link></div>
      <p className="business-caption">По {fmtDay(today)}</p>
      {daily && b.statement_minor !== null && <ReceiptsChart daily={daily} today={today} total={b.statement_minor} />}
      <details className="business-compare" open={!daily}>
        <summary>Сверка и долг</summary>
        <div className="business-table">
        <div><span>По выпискам</span><strong>{rub(b.statement_minor)}</strong></div>
        <div><span>По отмеченным оплатам <small>Отметок · {b.marked_count}</small></span><strong>{rub(b.marked_minor)}</strong></div>
        <div><span>Разница</span><strong>{rub(b.statement_complete ? b.difference_minor : null)}</strong></div>
        <div><span>Долг на сегодня <small>Оценка за весь срок</small></span><strong>{rub(b.estimated_debt_minor)}</strong></div>
        </div>
      </details>
      {b.unassigned_minor !== null && b.unassigned_minor > 0 && <p className="business-caption">Есть поступления без привязки к проекту. График появится после сверки выписки.</p>}
      {!b.statement_complete && <p className="business-caption">Выписки за период неполные. Разница не рассчитана.</p>}
      {(b.estimate_missing > 0 || (b.pause_missing ?? 0) > 0 || (b.history_missing ?? 0) > 0) &&
        <p className="business-caption">Оценка начислений и долга может быть неполной. Подробности в методике.</p>}
    </section>
    <section className="business-panel business-clients" aria-label="Клиенты и сайты">
      <div className="business-panel-head"><h2>Клиенты и сайты</h2>
        <Link to="/admin/finance/organizations">Организации</Link></div>
      <div className="business-table">
        {rows.map(([label, hint, value]) => <div key={label}><span>{label}<small>{hint}</small></span><strong>{value}</strong></div>)}
      </div>
    </section>
    <details className="business-panel business-method">
      <summary>Как читать показатели</summary>
      <BusinessFigures summary={s} today={today} />
    </details>
    <div className="business-refresh"><button className="btn sm" onClick={refresh}>Обновить финансы</button></div>
  </>;
}

/** В обзоре монтируется только с правом finance. При отказе сервера скрываем весь блок. */
export function BusinessFinance({ overview = false }: { overview?: boolean }) {
  const api = useApi();
  const q = useAsync(async () => {
    const { commerce, today } = await api.listPaymentClients(0);
    return { commerce: normalizeFinCommerceSummary(commerce), today };
  }, [api]);
  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем финансовую сводку" />;
  if (q.status === "error") {
    if (isAdminOnly(q.error) || isSectionClosed(q.error) ||
      (q.error instanceof ApiRequestError && ([401, 403].includes(q.error.status) || q.error.code === "account_changed"))) return null;
    return <ErrorState title="Не удалось загрузить финансовую сводку" hint={paymentErrorText(q.error)} onRetry={q.retry} />;
  }
  const { commerce, today } = q.data;
  if (!commerce?.business || !today) {
    return (
      <div className="stack">
        {commerce && today && <BusinessFigures summary={commerce} today={today} />}
        <ErrorState title="Нет данных для полной финансовой сводки" onRetry={q.retry} />
      </div>
    );
  }
  return overview ? <OverviewFigures summary={commerce} today={today} refresh={q.retry} />
    : <BusinessFigures summary={commerce} today={today} refresh={q.retry} />;
}
