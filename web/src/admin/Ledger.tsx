import { type ReactNode, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import type { DdsCurrency, DdsReport, FinAccount, FinAccountKind, FinCategory, FinCategoryDirection, FinImportPreview, IncomeReport, LedgerFilters, LedgerTx } from "../api/types";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { fmtDateTime, isAdminOnly, isSectionClosed } from "./aiKeysModel";
import { ActionError } from "./Totp";
import {
  assignable,
  balanceText,
  bankAccountProblem,
  bankDiff,
  bankReadProblem,
  coverageText,
  cumulative,
  currentKey,
  DIRECTION_LABEL,
  filtersFrom,
  filtersTo,
  isReplaced,
  KIND_LABEL,
  ledgerErrorText,
  ledgerLink,
  MONTHS,
  moneyOrNoData,
  parsePeriodKey,
  parseSignedRubles,
  periodTitle,
  rowErrorText,
  saveBlob,
  SECTION_LABEL,
  share,
  shiftPeriod,
  STATUS_LABEL,
  type PeriodKind,
} from "./ledgerModel";
import { fmtDay, fmtMoney } from "./paymentsModel";

// Экраны «Финансы» (Issue #69, docs/ADMIN.md, разделы 5-7): обзор, ДДС, приходы по клиентам, операции и разметка,
// загрузка выписок, настройки счетов и статей. Раздел «ДДС и финансы»; деньги считаются только по выпискам.
// Нет выписки = «нет данных», не ноль; остаток без полного покрытия выписками не показывается числом.

function Gatekeeper({ error, title, retry }: { error: unknown; title: string; retry: () => void }) {
  if (isAdminOnly(error)) return <AdminOnlyNotice />;
  if (isSectionClosed(error)) return <SectionClosedNotice />;
  return <ErrorState title={title} hint={ledgerErrorText(error)} onRetry={retry} />;
}

function Coverage({ c }: { c: Parameters<typeof coverageText>[0] }) {
  const t = coverageText(c);
  return t.tone ? <Badge tone={t.tone}>{t.label}</Badge> : <Badge plain>{t.label}</Badge>;
}

const signed = (v: number | null, currency: string) => (v === null ? "нет данных" : v > 0 ? `+${fmtMoney(v, currency)}` : fmtMoney(v, currency));

// --- обзор ---------------------------------------------------------------------------------------------------

export function FinanceOverview() {
  const api = useApi();
  const q = useAsync(() => api.getFinanceOverview(), [api]);
  const head = <PageHead title="Обзор финансов" />;
  if (q.status === "loading") return <div className="stack-lg">{head}<LoadingBlock rows={4} label="Загружаем финансы" /></div>;
  if (q.status === "error") return <div className="stack-lg">{head}<Gatekeeper error={q.error} title="Не удалось загрузить финансы" retry={q.retry} /></div>;
  const d = q.data;
  const bal = new Map(d.balances.map((b) => [b.id, b]));
  const problem = bankReadProblem(d.bank);
  return (
    <div className="stack-lg">
      {head}
      {problem && <Banner kind="warn">{problem}</Banner>}
      {d.bank && !problem && (
        <p className="small muted">
          {d.bank.read_at ? `Т-Банк обновляется раз в час, последний раз ${fmtDateTime(d.bank.read_at)}.` : "Банк подключен. Операции с начала 2026 года появятся здесь в течение 10 минут."}
        </p>
      )}
      {d.accounts.length === 0 && d.bank ? null : d.accounts.length === 0 ? (
        <EmptyState title="Счетов нет" action={<Link className="btn primary" to="/admin/finance/settings">Добавить счет</Link>}>
          Т-Банк подключает суперадмин: «Настройки», «Банк». Для другого банка добавьте счет и загрузите выписку файлом.
        </EmptyState>
      ) : (
        <div className="table-wrap">
          <table className="t">
            <thead>
              <tr>
                <th>Счет</th>
                <th>Остаток</th>
                <th>Последняя выписка</th>
                <th>Выписки за месяц</th>
              </tr>
            </thead>
            <tbody>
              {d.accounts.map((a) => {
                const b = bal.get(a.id);
                const trouble = a.bank && !a.closed_on && bankAccountProblem(a.bank);
                const left = b?.leftover_minor;
                const diff = a.bank && bankDiff(a.bank, b?.latest, d.today);
                return (
                  <tr key={a.id} className={a.is_active ? undefined : "muted"}>
                    <td>
                      {a.name}{!a.is_active && <span className="xs muted"> (выключен)</span>}
                      {a.closed_on && <div className="xs muted">закрыт {fmtDay(a.closed_on)}</div>}
                      {trouble && <div className="xs warn">{trouble}</div>}
                    </td>
                    <td className="nowrap">
                      {b ? balanceText(b.latest, a.currency) : "нет данных"}
                      {b?.latest.end_of && <div className="xs muted">на конец {fmtDay(b.latest.end_of)}{b.latest.end_of !== d.today && b.latest.end_of !== a.closed_on ? ", дальше выписок нет" : ""}</div>}
                      {!!left && <div className="xs warn">у закрытого счета по операциям осталось {moneyOrNoData(left, a.currency)}, а должен быть ноль: проверьте начальный остаток и последние операции</div>}
                      {a.bank && diff !== null && <div className="xs warn">в банке {moneyOrNoData(a.bank.balance_minor, a.currency)}, разница {signed(diff, a.currency)}</div>}
                    </td>
                    <td className="nowrap">{b?.last_statement ? `по ${fmtDay(b.last_statement)}` : "нет выписок"}</td>
                    <td>{b ? <Coverage c={b.coverage} /> : null}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {d.month.currencies.map((c) => (
        <Banner key={c.currency} kind={c.complete ? "admin" : "warn"}>
          {c.no_data ? (
            `${periodTitle(d.month.period)}, ${c.currency}: нет данных, принятых выписок за месяц нет.`
          ) : (
            <>
              {periodTitle(d.month.period)}, {c.currency}: поступления {moneyOrNoData(c.in_minor, c.currency)}, выплаты {moneyOrNoData(c.out_minor, c.currency)}, чистый поток {signed(c.net_minor, c.currency)}.
              {c.uncategorized.count > 0 && ` Без статьи: ${c.uncategorized.count}.`}
              {!c.complete && " Данные неполные: выписки есть не за все дни."}
            </>
          )}
        </Banner>
      ))}
      <div className="row">
        <Link className="btn" to={ledgerLink({ category_id: "none" })}>Разметить: {d.to_label}</Link>
        {d.imports_parsed > 0 && <Link className="btn" to="/admin/finance/import">Ждут подтверждения: {d.imports_parsed}</Link>}
        <Link className="btn ghost" to="/admin/finance/dds">ДДС</Link>
      </div>
    </div>
  );
}

// --- ДДС -------------------------------------------------------------------------------------------------------

function PeriodPicker({ value, today, onChange }: { value: string; today: string; onChange: (key: string) => void }) {
  const p = parsePeriodKey(value);
  const kind: PeriodKind = p?.kind ?? "month";
  return (
    <div className="row" role="group" aria-label="Период">
      {(["month", "quarter", "year"] as PeriodKind[]).map((k) => (
        <button key={k} type="button" className={`btn sm ${k === kind ? "primary" : ""}`} aria-pressed={k === kind} onClick={() => onChange(currentKey(k, today))}>
          {k === "month" ? "Месяц" : k === "quarter" ? "Квартал" : "Год"}
        </button>
      ))}
      <button type="button" className="btn sm" aria-label="Предыдущий период" onClick={() => onChange(shiftPeriod(value, -1))}>←</button>
      <strong>{periodTitle(value)}</strong>
      <button type="button" className="btn sm" aria-label="Следующий период" onClick={() => onChange(shiftPeriod(value, 1))}>→</button>
    </div>
  );
}

function DdsBlock({ b, report }: { b: DdsCurrency; report: DdsReport }) {
  const prev = report.previous?.currencies.find((c) => c.currency === b.currency);
  const cur = b.currency;
  const range = { date_from: report.from, date_to: report.to };
  // прошлый период без выписок: «нет данных»; неполный: число с пометкой, чтобы сравнение не выглядело падением с нуля
  const prevCell = (v: number | null | undefined) => (
    <td className="nowrap muted">{!prev || prev.no_data || v === null || v === undefined ? "нет данных" : `${fmtMoney(v, cur)}${prev.complete ? "" : " (неполные)"}`}</td>
  );
  return (
    <div className="card stack" aria-label={`ДДС, ${cur}`}>
      <h3>{cur === "RUB" ? "Рубли" : cur}</h3>
      {b.no_data && <Banner kind="crit">Нет данных: за период нет ни одной принятой выписки по счетам в {cur}. Суммы неизвестны, это не ноль.</Banner>}
      {!b.complete && !b.no_data && <Banner kind="warn">Данные неполные: по счетам в {cur} есть дни без выписки.</Banner>}
      <div className="table-wrap">
        <table className="t">
          <thead>
            <tr>
              <th>Статья</th>
              <th>Поступления</th>
              <th>Выплаты</th>
              <th>Прошлый период: поступления</th>
              <th>Прошлый период: выплаты</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <th scope="row">Остаток на начало</th>
              <td colSpan={4}>{moneyOrNoData(b.opening_minor, cur)}</td>
            </tr>
            {b.sections.map((s) => (
              <SectionRows key={s.key} s={s} cur={cur} range={range} prev={prev?.categories} prevCell={prevCell} />
            ))}
            <tr>
              <td><Link to={ledgerLink({ ...range, category_id: "none" })}>Без статьи</Link> ({b.uncategorized.count})</td>
              <td className="nowrap">{moneyOrNoData(b.uncategorized.in_minor, cur)}</td>
              <td className="nowrap">{moneyOrNoData(b.uncategorized.out_minor, cur)}</td>
              <td colSpan={2} />
            </tr>
            <tr>
              <th scope="row">Итого</th>
              <td className="nowrap"><strong>{moneyOrNoData(b.in_minor, cur)}</strong></td>
              <td className="nowrap"><strong>{moneyOrNoData(b.out_minor, cur)}</strong></td>
              {prevCell(prev?.in_minor)}
              {prevCell(prev?.out_minor)}
            </tr>
            <tr>
              <th scope="row">Чистый поток</th>
              <td colSpan={2}><strong>{signed(b.net_minor, cur)}</strong></td>
              <td colSpan={2} className="muted">{prev && !prev.no_data ? `${signed(prev.net_minor, cur)}${prev.complete ? "" : " (неполные)"}` : "нет данных"}</td>
            </tr>
            <tr className="muted">
              <td>Переводы между своими счетами ({b.transfers.count}), в итоги не входят</td>
              <td className="nowrap">{moneyOrNoData(b.transfers.in_minor, cur)}</td>
              <td className="nowrap">{moneyOrNoData(b.transfers.out_minor, cur)}</td>
              <td colSpan={2} />
            </tr>
            <tr>
              <th scope="row">Остаток на конец</th>
              <td colSpan={4}>{moneyOrNoData(b.closing_minor, cur)}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  );
}

function SectionRows({ s, cur, range, prev, prevCell }: {
  s: DdsCurrency["sections"][number];
  cur: string;
  range: LedgerFilters;
  prev: Record<string, { in_minor: number; out_minor: number }> | undefined;
  prevCell: (v: number | null | undefined) => ReactNode;
}) {
  if (s.categories.length === 0 && s.key !== "operating") return null;
  return (
    <>
      <tr>
        <th scope="row" colSpan={5}>{SECTION_LABEL[s.key]}: чистый поток {signed(s.net_minor, cur)}</th>
      </tr>
      {s.categories.length === 0 && (
        <tr>
          <td colSpan={5} className="muted">Операций со статьями этого раздела нет.</td>
        </tr>
      )}
      {s.categories.map((c) => (
        <tr key={c.id}>
          <td><Link to={ledgerLink({ ...range, category_id: c.id })}>{c.name}</Link> ({c.count}){!c.is_active && <span className="xs muted"> (выключена)</span>}</td>
          <td className="nowrap">{fmtMoney(c.in_minor, cur)}</td>
          <td className="nowrap">{fmtMoney(c.out_minor, cur)}</td>
          {prevCell(prev ? (prev[c.id]?.in_minor ?? 0) : undefined)}
          {prevCell(prev ? (prev[c.id]?.out_minor ?? 0) : undefined)}
        </tr>
      ))}
    </>
  );
}

export function Dds() {
  const api = useApi();
  const [search, setSearch] = useSearchParams();
  const period = search.get("period") ?? "";
  const q = useAsync(() => api.getDds(period || undefined), [api, period]);
  const head = <PageHead title="ДДС" sub="Только деньги по выпискам: отмеченные вручную оплаты сюда не входят." />;
  if (q.status === "loading") return <div className="stack-lg">{head}<LoadingBlock rows={6} label="Считаем ДДС" /></div>;
  if (q.status === "error") return <div className="stack-lg">{head}<Gatekeeper error={q.error} title="Не удалось посчитать ДДС" retry={q.retry} /></div>;
  const r = q.data;
  return (
    <div className="stack-lg">
      {head}
      <PeriodPicker value={r.period} today={r.today} onChange={(key) => setSearch({ period: key })} />
      <span className="xs muted">{fmtDay(r.from)} – {fmtDay(r.to)}{r.previous ? `; сравнение: ${periodTitle(r.previous.period)}` : "; прошлого периода нет"}</span>
      {r.currencies.length === 0 ? (
        <EmptyState title="Нет данных">Счетов и операций нет. Добавьте счет на экране «Счета и статьи» и загрузите выписку.</EmptyState>
      ) : (
        r.currencies.map((b) => <DdsBlock key={b.currency} b={b} report={r} />)
      )}
      {r.accounts.length > 0 && (
        <div className="card stack" aria-label="Счета и источники">
          <h3>Счета и источники</h3>
          <div className="table-wrap">
            <table className="t">
              <thead>
                <tr>
                  <th>Счет</th>
                  <th>Выписки</th>
                  <th>На начало</th>
                  <th>На конец</th>
                  <th>Источник (импорты)</th>
                </tr>
              </thead>
              <tbody>
                {r.accounts.map((a) => (
                  <tr key={a.id}>
                    <td>
                      {a.name}, {a.currency}
                      {a.foreign_rows > 0 && <div className="xs warn">Операций в другой валюте: {a.foreign_rows}. В остаток счета не входят, показаны отдельным блоком.</div>}
                    </td>
                    <td><Coverage c={a.coverage} /><div className="xs muted">{a.last_statement ? `последняя по ${fmtDay(a.last_statement)}` : "выписок нет"}</div></td>
                    <td className="nowrap">{balanceText(a.opening, a.currency)}</td>
                    <td className="nowrap">{balanceText(a.closing, a.currency)}</td>
                    <td className="xs">
                      {a.sources.length === 0 ? "нет" : a.sources.map((s) => (
                        <div key={s.id}>
                          <Link to={ledgerLink({ import_id: s.id })}>{s.filename}</Link>, {fmtDay(s.period_from)} – {fmtDay(s.period_to)}
                          {s.rows_error > 0 && <span className="crit"> (непринятых строк: {s.rows_error})</span>}
                        </div>
                      ))}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}

// --- приходы по клиентам -------------------------------------------------------------------------------------

/** Откуда цифры (ADMIN.md, раздел 6): одна строка, выписки по счетам под раскрытием. */
function IncomeSources({ accounts, year }: { accounts: IncomeReport["accounts"]; year: number }) {
  const used = accounts.filter((a) => a.sources.length > 0);
  if (used.length === 0) return null;
  return (
    <details className="small muted">
      <summary>Источник: выписки банка, счетов: {used.length}</summary>
      {used.map((a) => (
        <div key={a.id}>
          <Link to={ledgerLink({ account_id: a.id, date_from: `${year}-01-01`, date_to: `${year}-12-31` })}>{a.name}</Link>, выписок: {a.sources.length}, по {fmtDay(a.sources.map((s) => s.period_to).sort().at(-1) ?? "")}
          {a.sources.filter((s) => s.rows_error > 0).map((s) => (
            <span key={s.id} className="crit">; непринятые строки: <Link to={ledgerLink({ import_id: s.id })}>{s.filename}</Link> ({s.rows_error})</span>
          ))}
        </div>
      ))}
    </details>
  );
}

/** Сколько приходов без клиента показываем разом: не больше предела одной разметки на сервере (500). */
const LINK_PAGES = 5;

/** Приходы без клиента по плательщикам: один плательщик обычно один клиент, поэтому выбор сразу на все его приходы.
 * Вместе только платежи с одним ИНН и одним именем; без ИНН каждый отдельно: тезки не должны уйти одному клиенту
 * молча. Посредник с одним ИНН (эквайринг банка) все же соберется в одну строку: ее платежи видны в раскрытии. */
function byPayer(items: LedgerTx[]) {
  const groups = new Map<string, LedgerTx[]>();
  for (const t of items) {
    const key = t.counterparty_inn ? `${t.currency}|${t.counterparty_inn}|${t.counterparty_name.trim().toLowerCase()}` : t.id;
    groups.set(key, [...(groups.get(key) ?? []), t]);
  }
  return [...groups.entries()].map(([key, txs]) => ({ key, txs, sum: txs.reduce((n, t) => n + t.amount_minor, 0) }));
}

function LinkIncome({ year, onDone }: { year: number; onDone: () => void }) {
  const api = useApi();
  const range = { client_id: "none", direction: "in", date_from: `${year}-01-01`, date_to: `${year}-12-31` };
  const q = useAsync(async () => {
    const [first, categories, firstClients] = await Promise.all([api.listLedger(range, 0), api.listFinCategories(), api.listPaymentClients(0)]);
    const clients = [...firstClients.items];
    while (clients.length < firstClients.total) {
      const next = await api.listPaymentClients(clients.length);
      if (next.items.length === 0) break;
      clients.push(...next.items);
    }
    // Все страницы сразу: кнопка обещает привязать все платежи плательщика, а переводы отсеиваются уже здесь.
    const items = [...first.items];
    for (let p = 1; p < LINK_PAGES && items.length < first.total; p++) items.push(...(await api.listLedger(range, p * 100)).items);
    const transfers = new Set(categories.filter((c) => c.direction === "transfer").map((c) => c.id));
    return {
      // Между запросами страниц банк мог дописать приход, и строка на границе пришла бы дважды.
      items: [...new Map(items.map((t) => [t.id, t])).values()].filter((t) => !t.category_id || !transfers.has(t.category_id)),
      more: first.total > items.length,
      clients: clients.filter((c) => c.status !== "deleted").map((c) => ({ id: c.id, name: c.name })),
    };
  }, [api, year]);
  const last = useRef(q.status === "ready" ? q.data : null);
  if (q.status === "ready") last.current = q.data;
  const [choice, setChoice] = useState<Record<string, string>>({});
  const [linked, setLinked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  if (q.status === "error") return <ErrorState title="Не удалось загрузить приходы без клиента" hint={ledgerErrorText(q.error)} onRetry={q.retry} />;
  const d = q.status === "ready" ? q.data : last.current;
  if (!d) return null;
  const clientName = (id: string) => d.clients.find((c) => c.id === id)?.name ?? "";
  const groups = byPayer(d.items.filter((t) => !linked.has(t.id)));
  if (groups.length === 0 && !d.more && !notice && !error) return null;
  async function link(txs: LedgerTx[], clientId: string) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const ids = txs.map((t) => t.id);
      const n = await api.labelLedger(ids, { client_id: clientId, only_without_client: true });
      setLinked((prev) => new Set([...prev, ...ids]));
      setNotice(`Привязано платежей: ${n}. Клиент: ${clientName(clientId)}.`);
      onDone();
    } catch (e) {
      setError(ledgerErrorText(e));
      // Отказ из-за изменившихся операций: без нового списка повтор вернет тот же отказ.
      if (e instanceof ApiRequestError && e.status !== 403) {
        q.reload();
        onDone();
      }
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="card stack" aria-label="Привязать приходы к клиентам">
      <h3>Привязать приходы к клиентам</h3>
      <span className="small muted">Привяжутся все показанные платежи плательщика. Деньги не от клиента оставьте как есть. Исправить можно во <Link to={ledgerLink({ direction: "in", date_from: range.date_from, date_to: range.date_to })}>всех приходах за год</Link>.</span>
      {notice && <Banner kind="info">{notice}</Banner>}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      {d.clients.length === 0 && <Banner kind="warn">Клиентов пока нет: привязывать не к кому.</Banner>}
      {groups.length > 0 && (
        <ul className="list fin-link-list">
          {groups.map(({ key, txs, sum }) => {
            const t = txs[0];
            const name = t.counterparty_name || "плательщик не указан";
            return (
              <li key={key} className="fin-link">
                <span className="fin-more-text">
                  <span>{name}: <strong className="nowrap">{fmtMoney(sum, t.currency)}</strong>{t.counterparty_inn && <span className="xs muted"> ИНН {t.counterparty_inn}</span>}</span>
                  {txs.length === 1 ? <span className="xs muted">{fmtDay(t.occurred_on)}{t.purpose ? `. ${t.purpose}` : ""}</span> : (
                    <details className="xs muted">
                      <summary>платежей: {txs.length}, последний {fmtDay(t.occurred_on)}</summary>
                      {txs.map((x) => <div key={x.id}>{fmtDay(x.occurred_on)}, {fmtMoney(x.amount_minor, x.currency)}{x.purpose ? `. ${x.purpose}` : ""}</div>)}
                    </details>
                  )}
                </span>
                <span className="row">
                  <select className="input" aria-label={`Клиент для «${name}»`} value={choice[key] ?? ""} disabled={busy} onChange={(e) => setChoice({ ...choice, [key]: e.target.value })}>
                    <option value="">выберите клиента</option>
                    {d.clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                  </select>
                  <button type="button" className="btn sm primary" disabled={busy || !choice[key]} onClick={() => void link(txs, choice[key])}>Привязать</button>
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {d.more && <span className="xs muted">Приходов без клиента больше {LINK_PAGES * 100}, здесь последние. Остальные в <Link to={ledgerLink(range)}>операциях</Link>.</span>}
    </section>
  );
}

export function Income() {
  const api = useApi();
  const [search, setSearch] = useSearchParams();
  const year = Number(search.get("year")) || undefined;
  const q = useAsync(() => api.getIncome(year), [api, year]);
  const last = useRef<IncomeReport | null>(null);
  if (q.status === "ready") last.current = q.data;
  const head = <PageHead title="Приходы по клиентам" sub="Без переводов между своими счетами." />;
  if (q.status === "error") return <div className="stack-lg">{head}<Gatekeeper error={q.error} title="Не удалось загрузить приходы" retry={q.retry} /></div>;
  // После привязки отчет перечитывается, а прежний остается на экране: иначе список привязки пропадает под рукой.
  const r = q.status === "ready" ? q.data : year === undefined || last.current?.year === year ? last.current : null;
  if (!r) return <div className="stack-lg">{head}<LoadingBlock rows={5} label="Загружаем приходы" /></div>;
  const incomplete = r.accounts.filter((a) => a.coverage.state !== "full" && a.coverage.state !== "closed");
  return (
    <div className="stack-lg">
      {head}
      <div className="row" role="group" aria-label="Год">
        <button type="button" className="btn sm" aria-label="Предыдущий год" onClick={() => setSearch({ year: String(r.year - 1) })}>←</button>
        <strong>{r.year} год</strong>
        <button type="button" className="btn sm" aria-label="Следующий год" onClick={() => setSearch({ year: String(r.year + 1) })}>→</button>
      </div>
      {incomplete.length > 0 && (
        <Banner kind="warn">Данные неполные: {incomplete.map((a) => `${a.name} (${coverageText(a.coverage).label})`).join("; ")}.</Banner>
      )}
      <IncomeSources accounts={r.accounts} year={r.year} />
      {r.currencies.length > 0 && <LinkIncome key={r.year} year={r.year} onDone={q.reload} />}
      {r.currencies.length === 0 && <EmptyState title="Нет данных">Поступлений за {r.year} год в загруженных выписках нет.</EmptyState>}
      {r.currencies.map((c) => {
        const pct = share(c.unlabeled_minor, c.total_minor);
        const cum = cumulative(c.months);
        const from = `${r.year}-01-01`;
        const to = `${r.year}-12-31`;
        return (
          <div key={c.currency} className="card stack" aria-label={`Приходы, ${c.currency}`}>
            <h3>{c.currency === "RUB" ? "Рубли" : c.currency}</h3>
            <span className={c.unlabeled_minor > 0 ? "warn" : "muted"}>
              Без клиента: {fmtMoney(c.unlabeled_minor, c.currency)}{pct ? ` (${pct} всех поступлений)` : ""}.
            </span>
            <div className="table-wrap">
              <table className="t">
                <thead>
                  <tr>
                    <th>Клиент</th>
                    {MONTHS.map((m) => <th key={m}>{m}</th>)}
                    <th>Всего</th>
                    <th>Платежей</th>
                    <th>Последний</th>
                  </tr>
                </thead>
                <tbody>
                  {c.rows.map((row, i) => (
                    <tr key={row.client_id ?? `hidden-${i}`}>
                      {/* скрытый проект приходит без номера: отбор по нему сотруднику закрыт */}
                      <td>{row.client_id ? <Link to={ledgerLink({ client_id: row.client_id, direction: "in", date_from: from, date_to: to })}>{row.client_name || "клиент без имени"}</Link> : row.client_name}</td>
                      {row.months.map((v, i) => <td key={i} className="nowrap">{v ? fmtMoney(v, c.currency) : "—"}</td>)}
                      <td className="nowrap"><strong>{fmtMoney(row.total_minor, c.currency)}</strong></td>
                      <td>{row.count}</td>
                      <td className="nowrap">{fmtDay(row.last_on)}</td>
                    </tr>
                  ))}
                  {c.unlabeled && (
                    <tr className="warn">
                      <td><Link to={ledgerLink({ client_id: "none", direction: "in", date_from: from, date_to: to })}>Без клиента</Link></td>
                      {c.unlabeled.months.map((v, i) => <td key={i} className="nowrap">{v ? fmtMoney(v, c.currency) : "—"}</td>)}
                      <td className="nowrap">{fmtMoney(c.unlabeled.total_minor, c.currency)}</td>
                      <td>{c.unlabeled.count}</td>
                      <td className="nowrap">{fmtDay(c.unlabeled.last_on)}</td>
                    </tr>
                  )}
                  <tr>
                    <th scope="row">Итого за месяц</th>
                    {c.months.map((v, i) => <td key={i} className="nowrap">{fmtMoney(v, c.currency)}</td>)}
                    <td className="nowrap"><strong>{fmtMoney(c.total_minor, c.currency)}</strong></td>
                    <td colSpan={2} />
                  </tr>
                  <tr className="muted">
                    <th scope="row">Нарастающим итогом</th>
                    {cum.map((v, i) => <td key={i} className="nowrap">{fmtMoney(v, c.currency)}</td>)}
                    <td colSpan={3} />
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        );
      })}
    </div>
  );
}

// --- операции и разметка -------------------------------------------------------------------------------------

function LabelPanel({ selected, categories, clients, onDone }: { selected: LedgerTx[]; categories: FinCategory[]; clients: { id: string; name: string }[]; onDone: (n: number) => void }) {
  const api = useApi();
  const [cat, setCat] = useState("");
  const [client, setClient] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const options = assignable(categories, new Set(selected.map((t) => t.direction)));
  async function apply() {
    const input: { category_id?: string | null; client_id?: string | null; note?: string } = {};
    if (cat) input.category_id = cat === "none" ? null : cat;
    if (client) input.client_id = client === "none" ? null : client;
    if (note) input.note = note === "-" ? "" : note;
    setBusy(true);
    setError(null);
    try {
      const n = await api.labelLedger(selected.map((t) => t.id), input);
      setCat("");
      setClient("");
      setNote("");
      onDone(n);
    } catch (e) {
      setError(ledgerErrorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="card stack" aria-label="Разметка">
      <strong>Выбрано операций: {selected.length}</strong>
      <div className="kpis">
        <div className="field">
          <label htmlFor="lbl-cat">Статья</label>
          <select id="lbl-cat" className="input" value={cat} onChange={(e) => setCat(e.target.value)}>
            <option value="">не менять</option>
            <option value="none">снять статью</option>
            {options.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </div>
        <div className="field">
          <label htmlFor="lbl-client">Клиент</label>
          <select id="lbl-client" className="input" value={client} onChange={(e) => setClient(e.target.value)}>
            <option value="">не менять</option>
            <option value="none">снять клиента</option>
            {clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </div>
        <div className="field">
          <label htmlFor="lbl-note">Заметка («-» очистить)</label>
          <input id="lbl-note" className="input" value={note} maxLength={2000} onChange={(e) => setNote(e.target.value)} />
        </div>
      </div>
      {options.length === 0 && categories.length > 0 && <span className="xs muted">Для смеси приходов и расходов подходит только «перевод между счетами».</span>}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      <span className="row">
        <button className="btn primary" disabled={busy || (!cat && !client && !note)} onClick={() => void apply()}>{busy ? "Сохраняем…" : "Применить"}</button>
      </span>
    </div>
  );
}

function Filters({ f, accounts, categories, clients, onChange, children }: { children?: ReactNode; f: LedgerFilters; accounts: FinAccount[]; categories: FinCategory[]; clients: { id: string; name: string }[]; onChange: (f: LedgerFilters) => void }) {
  const [text, setText] = useState(f.q ?? "");
  const set = (patch: LedgerFilters) => onChange({ ...f, ...patch });
  // поиск и «Без статьи» видны всегда, остальное свернуто, пока не выбрано
  const folded = Object.entries(f).filter(([k, v]) => v && k !== "q" && !(k === "category_id" && v === "none")).length;
  return (
    <>
    <div className="fin-line">
      <input id="f-q" className="input" type="search" aria-label="Поиск: контрагент, ИНН, назначение" placeholder="Поиск: от кого, ИНН, назначение" value={text} maxLength={100} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => e.key === "Enter" && set({ q: text.trim() || undefined })} onBlur={() => (text.trim() || undefined) !== f.q && set({ q: text.trim() || undefined })} />
      {children}
    </div>
    <details open={folded > 0 || undefined}>
    <summary>Фильтры{folded > 0 && `: ${folded}`}</summary>
    <div className="kpis" aria-label="Фильтры" style={{ marginTop: 12 }}>
      <div className="field">
        <label htmlFor="f-acc">Счет</label>
        <select id="f-acc" className="input" value={f.account_id ?? ""} onChange={(e) => set({ account_id: e.target.value || undefined })}>
          <option value="">все</option>
          {accounts.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select>
      </div>
      <div className="field">
        <label htmlFor="f-from">С</label>
        <input id="f-from" className="input" type="date" value={f.date_from ?? ""} onChange={(e) => set({ date_from: e.target.value || undefined })} />
      </div>
      <div className="field">
        <label htmlFor="f-to">По</label>
        <input id="f-to" className="input" type="date" value={f.date_to ?? ""} onChange={(e) => set({ date_to: e.target.value || undefined })} />
      </div>
      <div className="field">
        <label htmlFor="f-cat">Статья</label>
        <select id="f-cat" className="input" value={f.category_id ?? ""} onChange={(e) => set({ category_id: e.target.value || undefined })}>
          <option value="">все</option>
          <option value="none">без статьи</option>
          {categories.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
      </div>
      <div className="field">
        <label htmlFor="f-client">Клиент</label>
        <select id="f-client" className="input" value={f.client_id ?? ""} onChange={(e) => set({ client_id: e.target.value || undefined })}>
          <option value="">все</option>
          <option value="none">без клиента</option>
          {clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
      </div>
      <div className="field">
        <label htmlFor="f-dir">Направление</label>
        <select id="f-dir" className="input" value={f.direction ?? ""} onChange={(e) => set({ direction: e.target.value || undefined })}>
          <option value="">все</option>
          <option value="in">приходы</option>
          <option value="out">расходы</option>
        </select>
      </div>
    </div>
    </details>
    </>
  );
}

export function Transactions() {
  const api = useApi();
  const [search, setSearch] = useSearchParams();
  const filters = useMemo(() => filtersFrom(search), [search]);
  const key = filtersTo(filters).toString();
  const [page, setPage] = useState(0);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [notice, setNotice] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const q = useAsync(() => api.listLedger(filters, page * 100), [api, key, page]);
  const meta = useAsync(async () => {
    const [ov, categories, clients] = await Promise.all([api.getFinanceOverview(), api.listFinCategories(), api.listPaymentClients(0)]);
    return { accounts: ov.accounts, problem: bankReadProblem(ov.bank), waiting: ov.imports_parsed, categories, clients: clients.items.map((c) => ({ id: c.id, name: c.name })) };
  }, [api]);
  const head = <PageHead title="Разметка операций и выгрузка" />;
  if (q.status === "loading" || meta.status === "loading") return <div className="stack-lg">{head}<LoadingBlock rows={6} label="Загружаем операции" /></div>;
  if (q.status === "error") return <div className="stack-lg">{head}<Gatekeeper error={q.error} title="Не удалось загрузить операции" retry={q.retry} /></div>;
  if (meta.status === "error") return <div className="stack-lg">{head}<Gatekeeper error={meta.error} title="Не удалось загрузить справочники" retry={meta.retry} /></div>;
  const d = q.data;
  const m = meta.data;
  const many = m.accounts.length > 1;
  const selected = d.items.filter((t) => picked.has(t.id));
  const change = (f: LedgerFilters) => {
    setPage(0);
    setPicked(new Set());
    setSearch(filtersTo(f));
  };
  const toggle = (id: string) => {
    const next = new Set(picked);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setPicked(next);
  };
  async function exportCsv() {
    setExporting(true);
    try {
      saveBlob(await api.exportLedgerCsv(filters), "echo-operations.csv");
    } catch (e) {
      setNotice(ledgerErrorText(e));
    } finally {
      setExporting(false);
    }
  }
  return (
    <div className="stack-lg">
      {head}
      {m.problem && <Banner kind="warn">{m.problem} <Link to="/admin/finance/accounts">Счета</Link></Banner>}
      {m.waiting > 0 && <Banner kind="warn">Выписок ждут подтверждения: {m.waiting}. <Link to="/admin/finance/import">Открыть</Link></Banner>}
      <Filters key={key} f={filters} accounts={m.accounts} categories={m.categories} clients={m.clients} onChange={change}>
        {filters.category_id !== "none" && d.unlabeled > 0 && <button className="btn" onClick={() => change({ category_id: "none" })}>Разметить: {d.unlabeled}</button>}
        {key && <button className="btn ghost" onClick={() => change({})}>Сбросить фильтры</button>}
      </Filters>
      <div className="row">
        <span className="small muted">Найдено: {d.total}{d.sums.map((s) => `, ${s.direction === "in" ? "приходы" : "расходы"} ${fmtMoney(s.amount_minor, s.currency)}`).join("")}</span>
        <button className="btn sm ghost" disabled={exporting || d.total === 0} onClick={() => void exportCsv()}>{exporting ? "Готовим…" : "Выгрузить CSV"}</button>
      </div>
      {notice && <Banner kind="info">{notice}</Banner>}
      {m.categories.length === 0 && <Banner kind="warn">Статей ДДС нет: создайте их на экране <Link to="/admin/finance/settings">«Счета и статьи»</Link> (есть стартовый набор).</Banner>}
      {selected.length > 0 && (
        <LabelPanel selected={selected} categories={m.categories} clients={m.clients} onDone={(n) => { setNotice(`Изменено операций: ${n}.`); setPicked(new Set()); q.reload(); }} />
      )}
      {d.items.length === 0 ? (
        <EmptyState title="Нет данных">{d.total === 0 && !key ? "Операций нет: подключите банк или загрузите выписку." : d.total > 0 ? "На этой странице операций больше нет, остальные на предыдущей." : "По фильтру операций нет."}</EmptyState>
      ) : (
        <div className="table-wrap">
          <table className="t">
            <thead>
              <tr>
                <th>
                  <input type="checkbox" aria-label="Выбрать все на странице" checked={selected.length === d.items.length} onChange={(e) => setPicked(e.target.checked ? new Set(d.items.map((t) => t.id)) : new Set())} />
                </th>
                <th>Дата</th>
                <th>Сумма</th>
                <th>Контрагент, назначение</th>
                <th>Статья</th>
                <th>Клиент</th>
                {many && <th>Счет</th>}
              </tr>
            </thead>
            <tbody>
              {d.items.map((t) => (
                <tr key={t.id}>
                  <td><input type="checkbox" aria-label={`Выбрать операцию ${fmtDay(t.occurred_on)}`} checked={picked.has(t.id)} onChange={() => toggle(t.id)} /></td>
                  <td className="nowrap">{fmtDay(t.occurred_on)}</td>
                  <td className="nowrap">
                    <span className={t.direction === "in" ? "ok" : undefined}>{t.direction === "in" ? "+" : "−"}{fmtMoney(t.amount_minor, t.currency)}</span>
                    {t.account_currency && t.currency !== t.account_currency && <div className="xs warn">валюта не счета</div>}
                  </td>
                  <td>
                    {t.counterparty_name || "—"}{t.counterparty_inn && <span className="xs muted"> ИНН {t.counterparty_inn}</span>}
                    <div className="xs muted">{t.purpose}</div>
                    {t.note && <div className="xs">Заметка: {t.note}</div>}
                  </td>
                  <td>
                    {t.category_name ?? <Badge tone="warn">{STATUS_LABEL[t.status]}</Badge>}
                    {t.needs_check && <div className="xs warn">Банк исправил реквизиты: проверьте статью и сохраните ее заново</div>}
                  </td>
                  <td>
                    {t.client_name ?? "—"}
                    {t.payment_id && <div className="xs"><Link to={`/admin/finance/payments/${encodeURIComponent(t.client_id ?? "")}`}>связана с оплатой</Link></div>}
                  </td>
                  {many && <td className="xs">{t.account_name}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {(d.total > 100 || page > 0) && <div className="row">
        <button className="btn" disabled={page === 0} onClick={() => { setPage(page - 1); setPicked(new Set()); }}>Назад</button>
        <button className="btn" disabled={(page + 1) * 100 >= d.total} onClick={() => { setPage(page + 1); setPicked(new Set()); }}>Дальше</button>
      </div>}
    </div>
  );
}

// --- загрузка выписок ----------------------------------------------------------------------------------------

function Preview({ p, onDone }: { p: FinImportPreview; onDone: (text: string) => void }) {
  const api = useApi();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function run(confirm: boolean) {
    setBusy(true);
    setError(null);
    try {
      if (confirm) await api.confirmFinImport(p.id);
      else await api.rejectFinImport(p.id);
      onDone(confirm ? `Импорт подтвержден: записано операций ${p.rows_new}.` : "Импорт отменен, ничего не записано.");
    } catch (e) {
      setError(ledgerErrorText(e));
      setBusy(false);
    }
  }
  return (
    <div className="card stack" aria-label="Предпросмотр">
      <h3>Предпросмотр: {p.filename}</h3>
      <span>Период выписки: {p.period_from ? `${fmtDay(p.period_from)} – ${fmtDay(p.period_to)}` : "нет данных"}.</span>
      <span>Строк: {p.rows_total}. Новых: {p.rows_new}. Повторов (уже загружены): {p.rows_duplicate}. С ошибками: {p.rows_error}.</span>
      <span>Новые поступления: {fmtMoney(p.income_minor, "RUB")}; новые выплаты: {fmtMoney(p.expense_minor, "RUB")} (суммы в копейках файла, валюта по строкам).</span>
      {p.errors.length > 0 && (
        <Banner kind="warn">
          Строки с ошибками не будут записаны: {p.errors.map((e) => `строка ${e.line} (${rowErrorText(e.code)})`).join(", ")}
          {p.rows_error > p.errors.length ? ` и еще ${p.rows_error - p.errors.length}` : ""}. Отчеты за период такой выписки будут помечены как неполные; лучше исправить файл и загрузить заново.
        </Banner>
      )}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      <span className="row">
        <button className="btn primary" disabled={busy} onClick={() => void run(true)}>Подтвердить и записать</button>
        <button className="btn ghost" disabled={busy} onClick={() => void run(false)}>Отменить</button>
      </span>
    </div>
  );
}

export function Imports() {
  const api = useApi();
  const q = useAsync(async () => {
    const [ov, list] = await Promise.all([api.getFinanceOverview(), api.listFinImports()]);
    return { accounts: ov.accounts, imports: list };
  }, [api]);
  const [account, setAccount] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [preview, setPreview] = useState<FinImportPreview | null>(null);
  const head = <PageHead title="Загрузка выписок" sub="Для счетов, которые не подключены к банку. Сначала покажем, что в файле, запишем после подтверждения." />;
  if (q.status === "loading") return <div className="stack-lg">{head}<LoadingBlock rows={4} label="Загружаем" /></div>;
  if (q.status === "error") return <div className="stack-lg">{head}<Gatekeeper error={q.error} title="Не удалось загрузить импорты" retry={q.retry} /></div>;
  const { accounts, imports } = q.data;
  const names = new Map(accounts.map((a) => [a.id, a.name]));
  const periodBad = (from && !to) || (!from && to) || (from && to && to < from);
  async function upload() {
    if (!file || !account || periodBad) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      setPreview(await api.uploadStatement(account, file, file.name, from && to ? { from, to } : null));
      q.reload();
    } catch (e) {
      setError(ledgerErrorText(e));
    } finally {
      setBusy(false);
    }
  }
  async function reject(id: string) {
    setError(null);
    try {
      await api.rejectFinImport(id);
      setNotice("Импорт отменен: его операции помечены удаленными.");
      q.reload();
    } catch (e) {
      setError(ledgerErrorText(e));
    }
  }
  async function template() {
    try {
      saveBlob(await api.getStatementTemplate(), "echo-statement-template.csv");
    } catch (e) {
      setError(ledgerErrorText(e));
    }
  }
  return (
    <div className="stack-lg">
      {head}
      {accounts.length === 0 ? (
        <EmptyState title="Счетов нет" action={<Link className="btn primary" to="/admin/finance/settings">Добавить счет</Link>}>Выписку загружают в счет: сначала добавьте его.</EmptyState>
      ) : (
        <div className="card stack" aria-label="Загрузить выписку">
          <div className="kpis">
            <div className="field">
              <label htmlFor="imp-acc">Счет</label>
              <select id="imp-acc" className="input" value={account} onChange={(e) => setAccount(e.target.value)}>
                <option value="">выберите счет</option>
                {accounts.filter((a) => a.is_active && !a.bank).map((a) => <option key={a.id} value={a.id}>{a.name}, {a.currency}</option>)}
              </select>
            </div>
            <div className="field">
              <label htmlFor="imp-file">Файл CSV (до 10 МБ)</label>
              <input id="imp-file" className="input" type="file" accept=".csv,text/csv" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
            </div>
          </div>
          <div className="kpis">
            <div className="field">
              <label htmlFor="imp-from">Период выписки с (как в банке)</label>
              <input id="imp-from" className="input" type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="imp-to">по</label>
              <input id="imp-to" className={`input ${periodBad ? "invalid" : ""}`} type="date" value={to} onChange={(e) => setTo(e.target.value)} />
            </div>
          </div>
          <span className="xs muted">Укажите период: без него дни без операций будут считаться днями без выписки.</span>
          <ActionError error={error} onReauthDone={() => setError(null)} />
          <span className="row">
            <button className="btn primary" disabled={busy || !file || !account || Boolean(periodBad)} onClick={() => void upload()}>{busy ? "Проверяем…" : "Проверить файл"}</button>
            <button className="btn ghost" onClick={() => void template()}>Скачать шаблон CSV</button>
          </span>
        </div>
      )}
      {notice && <Banner kind="info">{notice}</Banner>}
      {preview && <Preview p={preview} onDone={(t) => { setPreview(null); setNotice(t); q.reload(); }} />}
      <h3>История загрузок</h3>
      {imports.length === 0 ? (
        <EmptyState title="Нет данных">Выписки еще не загружали.</EmptyState>
      ) : (
        <div className="table-wrap">
          <table className="t">
            <thead>
              <tr>
                <th>Файл</th>
                <th>Счет</th>
                <th>Период</th>
                <th>Строки</th>
                <th>Статус</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {imports.map((i) => (
                <tr key={i.id} className={i.status === "rejected" ? "muted" : undefined}>
                  <td>{i.filename}<div className="xs muted">{fmtDate(i.uploaded_at)}</div></td>
                  <td>{names.get(i.account_id) ?? "—"}</td>
                  <td className="nowrap">{i.period_from ? `${fmtDay(i.period_from)} – ${fmtDay(i.period_to)}` : "нет данных"}</td>
                  <td className="xs">новых {i.rows_new}, повторов {i.rows_duplicate}, ошибок {i.rows_error}</td>
                  <td>
                    {i.status === "confirmed" ? <Badge tone="ok">Подтвержден</Badge> : i.status === "parsed" ? <Badge tone="warn">Ждет подтверждения</Badge> : <Badge plain>Отменен</Badge>}
                  </td>
                  <td className="row">
                    {i.status === "confirmed" && <Link className="btn sm" to={ledgerLink({ import_id: i.id })}>Операции</Link>}
                    {i.status !== "rejected" && i.source === "file" && <button className="btn sm danger" onClick={() => void reject(i.id)}>Отменить импорт</button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// --- настройки: счета и статьи ---------------------------------------------------------------------------------

function AccountForm({ initial, onDone, onCancel }: { initial: FinAccount | null; onDone: () => void; onCancel: () => void }) {
  const api = useApi();
  const [name, setName] = useState(initial?.name ?? "");
  const [kind, setKind] = useState<FinAccountKind>(initial?.kind ?? "bank");
  const [currency, setCurrency] = useState(initial?.currency ?? "RUB");
  const [date, setDate] = useState(initial?.opening_date ?? "");
  const [balance, setBalance] = useState(initial?.opening_balance_minor !== null && initial?.opening_balance_minor !== undefined ? (initial.opening_balance_minor / 100).toFixed(2).replace(".", ",") : "0");
  const [closed, setClosed] = useState(initial?.closed_on ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const minor = parseSignedRubles(balance);
  async function save() {
    if (!name.trim() || minor === null) return;
    setBusy(true);
    setError(null);
    try {
      if (initial) await api.updateFinAccount(initial.id, { name, kind, opening_date: date || null, opening_balance_minor: minor, closed_on: closed || null });
      else await api.createFinAccount({ name, kind, currency: currency.trim().toUpperCase(), opening_date: date || null, opening_balance_minor: minor });
      onDone();
    } catch (e) {
      setError(ledgerErrorText(e));
      setBusy(false);
    }
  }
  return (
    <div className="card stack" aria-label={initial ? "Изменить счет" : "Новый счет"}>
      <div className="kpis">
        <div className="field">
          <label htmlFor="acc-name">Название</label>
          <input id="acc-name" className="input" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="acc-kind">Вид</label>
          <select id="acc-kind" className="input" value={kind} onChange={(e) => setKind(e.target.value as FinAccountKind)}>
            {Object.entries(KIND_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </div>
        <div className="field">
          <label htmlFor="acc-cur">Валюта</label>
          <input id="acc-cur" className="input" value={currency} maxLength={3} disabled={Boolean(initial)} onChange={(e) => setCurrency(e.target.value)} />
        </div>
      </div>
      <div className="kpis">
        <div className="field">
          <label htmlFor="acc-date">Начальный остаток на начало дня</label>
          <input id="acc-date" className="input" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="acc-bal">Начальный остаток, в валюте счета</label>
          <input id="acc-bal" className={`input ${minor === null ? "invalid" : ""}`} inputMode="decimal" value={balance} onChange={(e) => setBalance(e.target.value)} />
        </div>
      </div>
      <span className="xs muted">Остаток берите из выписки на начало этого дня. Без даты остатки не считаются.</span>
      {initial && (
        <div className="field">
          <label htmlFor="acc-closed">Последний день счета, если он закрыт</label>
          <input id="acc-closed" className="input" type="date" value={closed} aria-describedby="acc-closed-h" onChange={(e) => setClosed(e.target.value)} />
          <span id="acc-closed-h" className="xs muted">После этого дня отчеты не ждут выписок по счету. Очистите поле, чтобы открыть счет снова.</span>
        </div>
      )}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      <span className="row">
        <button className="btn primary" disabled={busy || !name.trim() || minor === null} onClick={() => void save()}>{busy ? "Сохраняем…" : "Сохранить счет"}</button>
        <button className="btn ghost" disabled={busy} onClick={onCancel}>Отмена</button>
      </span>
    </div>
  );
}

function CategoryForm({ initial, onDone, onCancel }: { initial: FinCategory | null; onDone: () => void; onCancel: () => void }) {
  const api = useApi();
  const [name, setName] = useState(initial?.name ?? "");
  const [direction, setDirection] = useState<FinCategoryDirection>(initial?.direction ?? "out");
  const [section, setSection] = useState(initial?.dds_section ?? "operating");
  const [sort, setSort] = useState(String(initial?.sort ?? 100));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const sortN = /^\d{1,5}$/.test(sort) && Number(sort) <= 10000 ? Number(sort) : null;
  async function save() {
    if (!name.trim() || sortN === null) return;
    setBusy(true);
    setError(null);
    try {
      if (initial) await api.updateFinCategory(initial.id, { name, dds_section: section, sort: sortN, ...(direction !== initial.direction ? { direction } : {}) });
      else await api.createFinCategory({ name, direction, dds_section: section, sort: sortN });
      onDone();
    } catch (e) {
      setError(ledgerErrorText(e));
      setBusy(false);
    }
  }
  return (
    <div className="card stack" aria-label={initial ? "Изменить статью" : "Новая статья"}>
      <div className="kpis">
        <div className="field">
          <label htmlFor="cat-name">Название</label>
          <input id="cat-name" className="input" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="cat-dir">Направление</label>
          <select id="cat-dir" className="input" value={direction} disabled={Boolean(initial && initial.used > 0)} onChange={(e) => setDirection(e.target.value as FinCategoryDirection)}>
            {Object.entries(DIRECTION_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </div>
        <div className="field">
          <label htmlFor="cat-sec">Раздел ДДС</label>
          <select id="cat-sec" className="input" value={section} onChange={(e) => setSection(e.target.value as FinCategory["dds_section"])}>
            {Object.entries(SECTION_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </div>
        <div className="field">
          <label htmlFor="cat-sort">Порядок</label>
          <input id="cat-sort" className={`input ${sortN === null ? "invalid" : ""}`} inputMode="numeric" value={sort} onChange={(e) => setSort(e.target.value)} />
        </div>
      </div>
      {initial && initial.used > 0 && <span className="xs muted">У статьи есть операции ({initial.used}): направление не меняется.</span>}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      <span className="row">
        <button className="btn primary" disabled={busy || !name.trim() || sortN === null} onClick={() => void save()}>{busy ? "Сохраняем…" : "Сохранить статью"}</button>
        <button className="btn ghost" disabled={busy} onClick={onCancel}>Отмена</button>
      </span>
    </div>
  );
}

export function FinanceSettings() {
  const api = useApi();
  const q = useAsync(async () => {
    const [ov, categories] = await Promise.all([api.getFinanceOverview(), api.listFinCategories()]);
    return { accounts: ov.accounts, categories };
  }, [api]);
  const [editAcc, setEditAcc] = useState<FinAccount | "new" | null>(null);
  const [editCat, setEditCat] = useState<FinCategory | "new" | null>(null);
  const [removing, setRemoving] = useState<FinAccount | null>(null);
  const [error, setError] = useState<string | null>(null);
  const head = <PageHead title="Настройки финансов" />;
  if (q.status === "loading") return <div className="stack-lg">{head}<LoadingBlock rows={4} label="Загружаем настройки" /></div>;
  if (q.status === "error") return <div className="stack-lg">{head}<Gatekeeper error={q.error} title="Не удалось загрузить настройки" retry={q.retry} /></div>;
  const { accounts, categories } = q.data;
  async function run(fn: () => Promise<unknown>) {
    setError(null);
    try {
      await fn();
      q.reload();
    } catch (e) {
      setError(ledgerErrorText(e));
    }
  }
  const doneAcc = () => { setEditAcc(null); q.reload(); };
  const doneCat = () => { setEditCat(null); q.reload(); };
  return (
    <div className="stack-lg">
      {head}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      <h3>Счета</h3>
      {accounts.length === 0 && <EmptyState title="Счетов нет">Добавьте расчетный счет, кассу или платежную систему.</EmptyState>}
      {accounts.length > 0 && (
        <div className="table-wrap">
          <table className="t">
            <thead>
              <tr>
                <th>Счет</th>
                <th>Вид</th>
                <th>Начальный остаток</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {accounts.map((a) => (
                <tr key={a.id} className={a.is_active ? undefined : "muted"}>
                  <td>{a.name}, {a.currency}{!a.is_active && <span className="xs muted"> (выключен)</span>}{a.closed_on && <span className="xs muted"> (закрыт {fmtDay(a.closed_on)})</span>}</td>
                  <td>{KIND_LABEL[a.kind]}</td>
                  <td className="nowrap">{a.opening_date && a.opening_balance_minor !== null ? `${fmtMoney(a.opening_balance_minor, a.currency)} на ${fmtDay(a.opening_date)}` : "нет данных"}</td>
                  <td className="row">
                    <button className="btn sm" onClick={() => setEditAcc(a)}>Изменить</button>
                    <button className="btn sm ghost" onClick={() => void run(() => api.updateFinAccount(a.id, { is_active: !a.is_active }))}>{a.is_active ? "Выключить" : "Включить"}</button>
                    {isReplaced(a.bank) && <button className="btn sm ghost" onClick={() => setRemoving(a)}>Убрать</button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {removing && (
        <Banner kind="warn">
          <b>Убрать счет «{removing.name}»?</b> Банк больше его не называет. Уберется, только если операций по нему не было.
          <span className="row" style={{ marginTop: 10 }}>
            <button className="btn danger sm" onClick={() => { setRemoving(null); void run(() => api.removeFinAccount(removing.id)); }}>Да, убрать</button>
            <button className="btn ghost sm" onClick={() => setRemoving(null)}>Оставить</button>
          </span>
        </Banner>
      )}
      {editAcc ? (
        <AccountForm key={editAcc === "new" ? "new" : editAcc.id} initial={editAcc === "new" ? null : editAcc} onDone={doneAcc} onCancel={() => setEditAcc(null)} />
      ) : (
        <span className="row"><button className="btn" onClick={() => setEditAcc("new")}>Добавить счет</button></span>
      )}
      <h3>Статьи ДДС</h3>
      {categories.length === 0 ? (
        <EmptyState title="Статей нет" action={<button className="btn primary" onClick={() => void run(() => api.seedFinCategories())}>Создать стартовый набор</button>}>
          Стартовый набор: оплата от клиента, прочие поступления, сервисы ИИ, хостинг, налоги, реклама, подрядчики, прочие расходы, перевод между счетами.
        </EmptyState>
      ) : (
        <div className="table-wrap">
          <table className="t">
            <thead>
              <tr>
                <th>Статья</th>
                <th>Направление</th>
                <th>Раздел</th>
                <th>Операций</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {categories.map((c) => (
                <tr key={c.id} className={c.is_active ? undefined : "muted"}>
                  <td>{c.name}{!c.is_active && <span className="xs muted"> (выключена)</span>}</td>
                  <td>{DIRECTION_LABEL[c.direction]}</td>
                  <td>{c.direction === "transfer" ? "в итоги не входит" : SECTION_LABEL[c.dds_section]}</td>
                  <td>{c.used}</td>
                  <td className="row">
                    <button className="btn sm" onClick={() => setEditCat(c)}>Изменить</button>
                    <button className="btn sm ghost" onClick={() => void run(() => api.updateFinCategory(c.id, { is_active: !c.is_active }))}>{c.is_active ? "Выключить" : "Включить"}</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {editCat ? (
        <CategoryForm key={editCat === "new" ? "new" : editCat.id} initial={editCat === "new" ? null : editCat} onDone={doneCat} onCancel={() => setEditCat(null)} />
      ) : (
        <span className="row"><button className="btn" onClick={() => setEditCat("new")}>Добавить статью</button></span>
      )}
    </div>
  );
}

