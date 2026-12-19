import { useApi } from "../api/context";
import type { FinCommerceSummary } from "../api/types";
import { Banner, ErrorState, LoadingBlock, useAsync } from "../ui/kit";
import { isAdminOnly, isSectionClosed } from "./aiKeys";
import { commerceSummaryText, fmtDay, fmtMoney, paymentErrorText } from "./payments";

const rub = (amount: number | null) => amount === null ? "нет данных" : fmtMoney(amount, "RUB");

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

export function BusinessFigures({ summary: s, today }: { summary: FinCommerceSummary | null; today: string }) {
  if (!s) return <Banner kind="info">Нет данных для финансовой сводки.</Banner>;
  const b = s.business;
  if (!b) return <Banner kind="admin">{commerceSummaryText(s)}</Banner>;
  const withoutPrice = s.paying > 0 && s.price_missing === s.paying;
  return (
    <section className="card stack" aria-label="Финансовая сводка">
      <h2>Договоры на {fmtDay(today)}</h2>
      <Figures rows={[
        ["Сайтов с действующим договором", s.paying],
        ["Оплачено сайтов на сегодня", b.covered_today],
        ["Платящие компании", b.paid_organizations ?? "нет данных"],
        ["Сумма договоров в месяц", rub(withoutPrice ? null : s.mrr_minor)],
        ["Средняя цена сайта", rub(s.avg_minor)],
        ["Ожидается за 30 дней", rub(b.expected_missing && !s.expected_30d_minor ? null : s.expected_30d_minor)],
        ["Цена не задана", s.price_missing],
      ]} />
      <p className="muted">
        {b.covered_without_organization == null
          ? "Нет данных о группировке оплаченных сайтов."
          : <>Оплаченных сайтов без подтвержденной организации — {b.covered_without_organization}. {b.covered_without_organization > 0 && "Число компаний неполное."}</>}
        {" "}<a href="/admin/finance/organizations">Состав компаний</a>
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
        ["Начислено за месяц, оценка", rub(b.estimated_month_minor)],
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
        <p>Платящую компанию учитываем один раз, если хотя бы один ее сайт оплачен на сегодня. Состав подтверждает сотрудник. Сайты без связи с компанией входят только в показатели по сайтам и деньгам.</p>
        <p>Пересчет на год при неизменных ценах — {rub(b.annual_minor)}. Это условная сумма за 12 месяцев. Среднюю цену считаем по сайтам с ценой. В ожиданиях учитываем одну месячную цену на договор, включая просрочку и договоры с близкой датой начала.</p>
        <p>Поступления и отметки считаем отдельно в рублях по дате операции и дате оплаты. Аванс учитывается один раз. Разница равна сумме отметок за вычетом поступлений по полным выпискам с разметкой проектов.</p>
        <p>Месячную сумму и начисления считаем без приостановленных и закрытых проектов. После возобновления исключаем дни паузы из начислений и долга. Долг по открытому платному договору сохраняется при паузе и отключении сайта. В него входят только дни работы без покрытия. День остановки исключаем, день возобновления учитываем по московскому времени. Оплата во время паузы уменьшает прежний долг, если покрывает эти дни. Историю закрытых договоров в оценку долга не включаем.</p>
      </details>
    </section>
  );
}

/** В обзоре монтируется только с правом finance. При отказе сервера скрываем весь блок. */
export function BusinessFinance() {
  const api = useApi();
  const q = useAsync(async () => {
    const { commerce, today } = await api.listPaymentClients(0);
    return { commerce, today };
  }, [api]);
  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем финансовую сводку" />;
  if (q.status === "error") {
    if (isAdminOnly(q.error) || isSectionClosed(q.error)) return null;
    return <ErrorState title="Не удалось загрузить финансовую сводку" hint={paymentErrorText(q.error)} onRetry={q.retry} />;
  }
  return <BusinessFigures summary={q.data.commerce} today={q.data.today} />;
}
