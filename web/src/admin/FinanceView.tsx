import { Link, NavLink, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import { useMe } from "../auth/session";
import { hasSection } from "../roles";
import { Badge, Banner, EmptyState, ErrorState, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { fmtDateTime, isAdminOnly, isSectionClosed } from "./aiKeysModel";
import { balanceText, periodTitle, shiftPeriod } from "./ledgerModel";
import { fmtDay, fmtMoney, fmtRub } from "./paymentsModel";
import { ACCRUAL_REASON } from "./Profitability";
import type { FinanceViewTotal } from "./profitabilityTypes";
import { todayMsk } from "./ServicePackage";

// «Прибыль и счет Echo AI» для совладельца (Issue #1671): две вкладки, один месяц, ни одной кнопки записи.

const NO_DATA = "нет данных";
const rub = (value: number | null) => (value === null ? NO_DATA : fmtRub(value));
/** Доля прибыли в начисленном, один знак. Начисления нет или оно ноль: доли нет, а не 0 %. */
const margin = (profit: number | null, accrued: number | null) => (profit === null || !accrued ? null : (profit / accrued) * 100);
const percent = (value: number | null) => (value === null ? NO_DATA : `${value.toLocaleString("ru-RU", { maximumFractionDigits: 1 })} %`);
const tone = (value: number | null) => (value === null || value === 0 ? "" : value < 0 ? "fin-minus" : "fin-plus");

export const FINANCE_VIEW_PATH = "/admin/finance/view";
const TABS = [
  { to: FINANCE_VIEW_PATH, label: "Прибыль по клиентам" },
  { to: `${FINANCE_VIEW_PATH}/account`, label: "Движение по счету" },
];

function useMonth() {
  const [params, setParams] = useSearchParams();
  const now = todayMsk().slice(0, 7);
  const asked = params.get("month") ?? "";
  const month = /^20\d\d-(0[1-9]|1[0-2])$/.test(asked) && asked <= now ? asked : now;
  const months = Array.from({ length: 12 }, (_, i) => shiftPeriod(now, -i) ?? now);
  if (!months.includes(month)) months.push(month);
  return { month, months, setMonth: (value: string) => setParams(value === now ? {} : { month: value }, { replace: true }) };
}

function Frame({ children }: { children: (month: string) => React.ReactNode }) {
  const { month, months, setMonth } = useMonth();
  const finance = hasSection(useMe(), "finance");
  return (
    <div className="stack-lg">
      <PageHead title="Финансы Echo AI" />
      <div className="fin-line">
        <nav className="tabs fin-tabs" aria-label="Финансы Echo AI">
          {TABS.map((t) => <NavLink key={t.to} end to={{ pathname: t.to, search: month === months[0] ? "" : `?month=${month}` }}>{t.label}</NavLink>)}
        </nav>
        <Badge plain>Только просмотр</Badge>
        <select className="input fin-view-month" aria-label="Месяц" value={month} onChange={(e) => setMonth(e.target.value)}>
          {months.map((key) => <option key={key} value={key}>{periodTitle(key)}</option>)}
        </select>
        {finance && <Link to="/admin/finance/more">← Еще</Link>}
      </div>
      {children(month)}
    </div>
  );
}

function Failure({ error, retry }: { error: unknown; retry: () => void }) {
  if (isAdminOnly(error)) return <AdminOnlyNotice />;
  if (isSectionClosed(error)) return <SectionClosedNotice />;
  if (error instanceof ApiRequestError && error.code === "account_not_chosen") {
    return <EmptyState title="Счет Echo AI не выбран">Движение показываем только по одному счету. Владелец выбирает его в «Ключи и боты», «Telegram-бот», «Приходы на счет».</EmptyState>;
  }
  return <ErrorState title="Не удалось загрузить данные" hint="Проверьте связь и повторите." onRetry={retry} />;
}

function Figure({ title, value, note, sign }: { title: string; value: string; note?: string; sign?: string }) {
  return (
    <div className="card fin-view-figure">
      <span className="small muted">{title}</span>
      <strong className={sign}>{value}</strong>
      {note && <span className="xs muted">{note}</span>}
    </div>
  );
}

/** Сумма собрана не по всем клиентам: говорим, по скольким. */
const partly = (total: FinanceViewTotal, all: number) => (total.known > 0 && total.known < all ? `по ${total.known} из ${all} клиентов` : undefined);

function Profit({ month }: { month: string }) {
  const api = useApi();
  const cards = hasSection(useMe(), "clients");
  const q = useAsync(() => api.getFinanceViewProfit(month), [api, month]);
  if (q.status === "loading") return <LoadingBlock rows={4} label="Загружаем прибыль" />;
  if (q.status === "error") return <Failure error={q.error} retry={q.retry} />;
  const d = q.data;
  const total = margin(d.profit.amount_minor, d.profit.accrued_minor);
  return (
    <>
      <div className="kpis">
        <Figure title="Начислено" value={rub(d.accrued.amount_minor)} note={partly(d.accrued, d.rows.length)} />
        <Figure title="Расходы" value={rub(d.cost.amount_minor)} note={[partly(d.cost, d.rows.length), d.cost.incomplete > 0 && `ждут сверки: ${d.cost.incomplete}`].filter(Boolean).join(", ") || undefined} />
        <Figure title="Прибыль до налогов" value={rub(d.profit.amount_minor)} note={partly(d.profit, d.rows.length)} sign={tone(d.profit.amount_minor)} />
        <Figure title="Маржа" value={percent(total)} note={partly(d.profit, d.rows.length)} />
      </div>
      <section className="card">
        <div className="panel-title"><h2>Клиенты Echo AI</h2><span className="small muted">Сначала убыточные</span></div>
        {d.rows.length === 0 ? <p className="muted">В этом месяце клиентов с тарифом или расходами нет.</p> : (
          <div className="table-wrap cards-sm">
            <table className="t t-cards">
              <thead><tr><th>Клиент</th><th>Начислено</th><th>Расходы</th><th>Прибыль</th><th>Маржа</th></tr></thead>
              <tbody>
                {d.rows.map((r) => {
                  const part = margin(r.profit_minor, r.accrued_minor);
                  return (
                    <tr key={r.id}>
                      <td className="card-title" data-label="Клиент">
                        {cards ? <Link to={`/admin/clients/${encodeURIComponent(r.id)}`}>{r.name}</Link> : r.name}
                        {r.site_url && <div className="xs muted">{r.site_url.replace(/^https?:\/\//, "")}</div>}
                      </td>
                      <td data-label="Начислено">{rub(r.accrued_minor)}{r.accrued_minor === null && <div className="xs muted">{ACCRUAL_REASON[r.accrual_state]}</div>}</td>
                      <td data-label="Расходы">{r.cost_minor !== null ? rub(r.cost_minor) : r.cost_incomplete ? NO_DATA : "не внесены"}{r.cost_incomplete && <div className="xs muted">часть ждет сверки</div>}</td>
                      <td data-label="Прибыль"><strong className={tone(r.profit_minor)}>{rub(r.profit_minor)}</strong></td>
                      <td data-label="Маржа">
                        {part !== null && <span className={`fin-view-bar ${tone(part)}`} aria-hidden="true"><i style={{ width: `${Math.min(100, Math.abs(part))}%` }} /></span>}
                        <span className={part !== null && part < 0 ? "fin-minus" : undefined}>{percent(part)}</span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
      <p className="small muted">
        Оценка по {fmtDay(d.through)}. Начислено это стоимость дней работы по тарифу. Расходы это внесенные документы и замеры нейросетей; без них прибыль клиента не считаем.
        {d.shared_minor !== null && ` Общая подписка ${rub(d.shared_minor)} по клиентам не распределена и в прибыль не вошла.`}
        {d.shared_incomplete && " Часть общих расходов ждет сверки с выпиской."}
      </p>
    </>
  );
}

function Account({ month }: { month: string }) {
  const api = useApi();
  const q = useAsync(() => api.getFinanceViewAccount(month), [api, month]);
  if (q.status === "loading") return <LoadingBlock rows={4} label="Загружаем движение по счету" />;
  if (q.status === "error") return <Failure error={q.error} retry={q.retry} />;
  const d = q.data;
  const money = (value: number | null) => (value === null ? NO_DATA : fmtMoney(value, d.account.currency).replace(/,00(?=\s)/, ""));
  const current = d.today.startsWith(d.month);
  const balance = (b: typeof d.opening) => (b.amount_minor === null ? balanceText(b, d.account.currency) : money(b.amount_minor));
  return (
    <>
      {!d.complete && <Banner kind="warn">Выписка есть не за все дни месяца. Итоги могут измениться.</Banner>}
      {d.mismatch && <Banner kind="warn">Остаток по операциям не совпал с остатком в банке. Часть операций могла не дойти, проверяет владелец.</Banner>}
      {d.foreign_rows > 0 && <Banner kind="warn">Операций в другой валюте: {d.foreign_rows}. В строки и суммы они не вошли.</Banner>}
      <div className="kpis">
        <Figure title="На начало месяца" value={balance(d.opening)} />
        <Figure title="Поступило" value={money(d.in_minor)} />
        <Figure title="Списано" value={money(d.out_minor)} />
        <Figure title={current ? "Сейчас" : "На конец месяца"} value={balance(d.closing)} />
      </div>
      <section className="card">
        <div className="panel-title">
          <h2>Счет {d.account.name}</h2>
          {d.account.read_at && <span className="small muted">Банк обновил {fmtDateTime(d.account.read_at)}</span>}
        </div>
        {d.lines.length === 0 ? <p className="muted">{d.in_minor === null ? "Выписки за этот месяц нет." : "Операций за этот месяц нет."}</p> : (
          <ul className="list fin-view-lines">
            {d.lines.map((x, i) => (
              <li key={i}>
                <span className="muted">{x.day ? fmtDay(x.day).slice(0, 5) : ""}</span>
                <strong>{x.title}</strong>
                <span className="muted">{x.category ?? ""}</span>
                <span className={x.direction === "in" ? "fin-plus" : undefined}>{x.direction === "in" ? "+" : "-"}{money(x.amount_minor)}</span>
              </li>
            ))}
          </ul>
        )}
      </section>
      <p className="small muted">Взносы и выводы владельца сложены в одну строку за месяц. «Не размечено» это операции, у которых еще не выбраны клиент или статья.</p>
    </>
  );
}

export function FinanceViewProfit() {
  return <Frame>{(month) => <Profit month={month} />}</Frame>;
}

export function FinanceViewAccount() {
  return <Frame>{(month) => <Account month={month} />}</Frame>;
}
