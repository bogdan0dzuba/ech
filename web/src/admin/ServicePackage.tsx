import { useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type PackageView, type ServicePlan } from "../api/types";
import { PackageMonths } from "../screens/PackageCard";
import { PACKAGE_ERROR_TEXT, planLabel, remainingText } from "../screens/packageText";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeys";

export function packageErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && PACKAGE_ERROR_TEXT[e.code]) return PACKAGE_ERROR_TEXT[e.code];
  return aiKeyErrorText(e);
}

const REASON_CLOSED: Record<string, string> = { replaced: "заменен другим", ended: "снят" };

/** Тариф и пакет одного клиента (Issue #601): назначить с даты, снять, увидеть учет по месяцам. Раздел «Финансы». */
export default function ServicePackagePanel({ clientId, name, onClose }: { clientId: string; name: string; onClose: () => void }) {
  const api = useApi();
  const q = useAsync(() => api.getClientPackage(clientId), [api, clientId]);
  const [view, setView] = useState<PackageView | null>(null);
  const [planId, setPlanId] = useState("");
  // сегодня по Москве: ночью по UTC это был бы вчерашний день
  const [start, setStart] = useState(new Date().toLocaleDateString("sv-SE", { timeZone: "Europe/Moscow" }));
  const [ask, setAsk] = useState<"replace" | "end" | null>(null);
  const [carry, setCarry] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем тариф клиента" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить тариф" hint={packageErrorText(q.error)} onRetry={q.retry} />;
  const v = view ?? q.data;
  const active = v.plans.filter((p) => p.active);
  const chosen = planId || active[0]?.id || "";

  async function run(fn: () => Promise<PackageView>, ok: string) {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      setView(await fn());
      setDone(ok);
    } catch (e) {
      setError(packageErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card stack" aria-labelledby="pkg-title">
      <div className="panel-title">
        <h2 id="pkg-title">Тариф и пакет: {name}</h2>
        {v.package ? <Badge tone="ok">Назначен</Badge> : <Badge tone="warn">Не назначен</Badge>}
        <button className="btn ghost sm" onClick={onClose}>
          Закрыть
        </button>
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      {done && <Banner kind="info">{done}</Banner>}
      {v.package ? (
        <>
          <p className="small">
            {planLabel(v.package.title, v.package.articles_per_month, v.package.term_months)}. Начало {fmtDate(v.package.started_on)}, срок до {fmtDate(v.ends_on)}. Перенесено при назначении: {v.package.opening_balance}.
          </p>
          <p>{remainingText(v)}</p>
          <PackageMonths view={v} />
        </>
      ) : (
        <p className="small">Тариф не назначен. Клиент видит это в «Настройках».</p>
      )}
      <div className="stack">
        <h3>{v.package ? "Заменить тариф" : "Назначить тариф"}</h3>
        {active.length === 0 ? (
          <p className="small muted">В справочнике нет включенных тарифов: создайте тариф на вкладке «Тарифы» раздела «Финансы».</p>
        ) : (
          <div className="row">
            <label className="small" htmlFor={`pkg-plan-${clientId}`}>Тариф</label>
            <select id={`pkg-plan-${clientId}`} value={chosen} onChange={(e) => setPlanId(e.target.value)}>
              {active.map((p) => (
                <option key={p.id} value={p.id}>{planLabel(p.title, p.articles_per_month, p.term_months)}</option>
              ))}
            </select>
            <label className="small" htmlFor={`pkg-start-${clientId}`}>Дата начала работы (ГГГГ-ММ-ДД)</label>
            <input id={`pkg-start-${clientId}`} value={start} maxLength={10} style={{ width: 110 }} onChange={(e) => setStart(e.target.value)} />
          </div>
        )}
        {v.package && (
          <label className="small">
            <input type="checkbox" checked={carry} onChange={(e) => setCarry(e.target.checked)} /> Перенести остаток прежнего тарифа в новый
          </label>
        )}
        <div className="row">
          <button
            className="btn primary sm"
            disabled={busy || !chosen}
            onClick={() => (v.package && ask !== "replace" ? setAsk("replace") : void run(() => api.assignClientPackage(clientId, { plan_id: chosen, started_on: start.trim(), carry_over: carry }), "Тариф назначен.").then(() => setAsk(null)))}
          >
            {busy ? "Сохраняем…" : v.package ? (ask === "replace" ? "Да, заменить" : "Заменить") : "Назначить"}
          </button>
          {v.package && (
            <button
              className="btn danger sm"
              disabled={busy}
              onClick={() => (ask !== "end" ? setAsk("end") : void run(() => api.endClientPackage(clientId), "Тариф снят.").then(() => setAsk(null)))}
            >
              {ask === "end" ? "Да, снять тариф" : "Снять тариф"}
            </button>
          )}
          {ask && (
            <button className="btn ghost sm" disabled={busy} onClick={() => setAsk(null)}>
              Отмена
            </button>
          )}
        </div>
        {ask === "replace" && <Banner kind="warn">Текущий пакет закроется как замененный{carry ? ", его остаток перенесется в новый" : ", остаток не переносится"}. Нажмите «Да, заменить» еще раз.</Banner>}
        {ask === "end" && <Banner kind="warn">Пакет закроется, остаток никуда не перенесется. Нажмите «Да, снять тариф» еще раз.</Banner>}
        <p className="small muted">Назначение пишется в журнал платформы. Клиент тариф не выбирает и не меняет. Правка справочника уже назначенные пакеты не меняет.</p>
      </div>
      {v.previous.length > 0 && (
        <div className="stack">
          <h3>Прежние назначения</h3>
          <ul className="plain">
            {v.previous.map((p) => (
              <li key={p.id} className="small">
                {planLabel(p.title, p.articles_per_month, p.term_months)}, начало {fmtDate(p.started_on)}, {REASON_CLOSED[p.closed_reason ?? ""] ?? "закрыт"} {fmtDate(p.closed_at)}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

/** Справочник тарифов (Issue #601): название, статей в месяц, срок в месяцах. Цен нет. */
export function Tariffs() {
  const api = useApi();
  const q = useAsync(() => api.listTariffs(), [api]);
  const [plans, setPlans] = useState<ServicePlan[] | null>(null);
  const [title, setTitle] = useState("");
  const [perMonth, setPerMonth] = useState("30");
  const [term, setTerm] = useState("3");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (q.status === "loading") return <LoadingBlock rows={3} label="Загружаем тарифы" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить тарифы" hint={packageErrorText(q.error)} onRetry={q.retry} />;
  const list = plans ?? q.data;

  async function run(fn: () => Promise<ServicePlan[]>) {
    setBusy(true);
    setError(null);
    try {
      setPlans(await fn());
    } catch (e) {
      setError(packageErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  function create() {
    const a = Number(perMonth);
    const t = Number(term);
    if (!Number.isInteger(a) || a < 1 || a > 60) return setError(PACKAGE_ERROR_TEXT.bad_articles);
    if (!Number.isInteger(t) || t < 1 || t > 36) return setError(PACKAGE_ERROR_TEXT.bad_term);
    void run(async () => {
      const out = await api.createTariff({ title, articles_per_month: a, term_months: t });
      setTitle("");
      return out;
    });
  }

  return (
    <section className="card stack" aria-labelledby="tariffs-h">
      <h2 id="tariffs-h">Тарифы</h2>
      <p className="small muted">Справочник условий: статей в месяц и срок. Цен здесь нет. Тариф назначается клиенту в списке клиентов, в пакете хранится копия условий на день назначения.</p>
      {error && <Banner kind="crit">{error}</Banner>}
      {list.length === 0 ? (
        <p className="small">Тарифов пока нет.</p>
      ) : (
        <div className="table-wrap">
          <table className="table" aria-label="Тарифы">
            <thead>
              <tr>
                <th>Название</th>
                <th>Статей в месяц</th>
                <th>Срок, мес.</th>
                <th>Состояние</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {list.map((p) => (
                <tr key={p.id}>
                  <td>{p.title}</td>
                  <td>{p.articles_per_month}</td>
                  <td>{p.term_months}</td>
                  <td>{p.active ? <Badge tone="ok">Включен</Badge> : <Badge tone="warn">Выключен</Badge>}</td>
                  <td>
                    <button className="btn sm" disabled={busy} onClick={() => void run(() => api.updateTariff(p.id, { active: !p.active }))}>
                      {p.active ? "Выключить" : "Включить"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <h3>Новый тариф</h3>
      <div className="row">
        <label className="small" htmlFor="tariff-title">Название</label>
        <input id="tariff-title" value={title} maxLength={80} onChange={(e) => setTitle(e.target.value)} />
        <label className="small" htmlFor="tariff-articles">Статей в месяц</label>
        <input id="tariff-articles" inputMode="numeric" value={perMonth} maxLength={2} style={{ width: 56 }} onChange={(e) => setPerMonth(e.target.value)} />
        <label className="small" htmlFor="tariff-term">Срок, мес.</label>
        <input id="tariff-term" inputMode="numeric" value={term} maxLength={2} style={{ width: 56 }} onChange={(e) => setTerm(e.target.value)} />
        <button className="btn primary sm" disabled={busy || !title.trim()} onClick={create}>
          Добавить
        </button>
      </div>
    </section>
  );
}
