import { useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type AssignPackageBody, type PackageEvent, type PackageKind, type PackageView, type PendingActivation, type ServicePlan } from "../api/types";
import { PackageMonths } from "../screens/PackageCard";
import { AWAITS_ARTICLE, awaitsText, PACKAGE_ERROR_TEXT, planLabel, remainingText } from "../screens/packageText";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, plural, useAsync } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeysModel";
import "../styles/clients.css";

export function packageErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && PACKAGE_ERROR_TEXT[e.code]) return PACKAGE_ERROR_TEXT[e.code];
  return aiKeyErrorText(e);
}

const REASON_CLOSED: Record<string, string> = { replaced: "заменен другим", ended: "снят" };
const KIND_LABEL: Record<PackageKind, string> = { paid: "Платный", trial: "Пробный период", free: "Бесплатно" };
const EVENT_LABEL: Record<PackageEvent["action"], string> = {
  assign: "Назначен тариф",
  replace: "Тариф изменен",
  extend: "Продлен",
  end: "Тариф снят",
  suspend: "Обслуживание приостановлено",
  resume: "Обслуживание возобновлено",
  close: "Обслуживание завершено",
  internal_on: "Отмечен внутренним проектом",
  start: "Срок начался: вышла первая статья",
  internal_off: "Снята отметка внутреннего проекта",
};

/** Рубли из копеек: «12 300 ₽». null: «цена не задана». */
export function rub(minor: number | null | undefined): string {
  if (minor === null || minor === undefined) return "цена не задана";
  return `${(minor / 100).toLocaleString("ru-RU", { maximumFractionDigits: 2 })} ₽`;
}

/** Целые рубли из поля ввода в копейки; пусто: null; ошибка: undefined. */
function toMinor(raw: string): number | null | undefined {
  const t = raw.replace(/\s/g, "").replace(",", ".");
  if (!t) return null;
  const n = Number(t);
  if (!Number.isFinite(n) || n <= 0 || n > 1_000_000_000) return undefined;
  return Math.round(n * 100);
}

export const todayMsk = () => new Date().toLocaleDateString("sv-SE", { timeZone: "Europe/Moscow" });

/** Дней до последнего дня включительно по Москве; прошел: отрицательное. */
export function daysLeft(lastDay: string | null | undefined): number | null {
  if (!lastDay) return null;
  return Math.round((Date.parse(lastDay + "T00:00:00Z") - Date.parse(todayMsk() + "T00:00:00Z")) / 86_400_000);
}

/** Тариф из приглашения с началом «после активации» (решение 945, п. 7): условия и кнопка «Активировать». */
export function PendingActivationBlock({ p, internal = false, busy, onActivate }: { p: PendingActivation; internal?: boolean; busy: boolean; onActivate: () => void }) {
  const term = p.kind === "trial" ? (p.trial_days ? `${p.trial_days} дн.` : null) : p.term_months ? `${p.term_months} мес.` : null;
  const parts = [p.plan_title ?? "тариф удален", KIND_LABEL[p.kind].toLowerCase(), p.kind === "paid" ? `${rub(p.price_minor)} в месяц` : null, term].filter(Boolean);
  return (
    <div className="stack">
      <Banner kind="warn">
        {`Тариф ждет активации: ${parts.join(", ")}. Клиент зарегистрировался ${p.registered_at ? fmtDate(p.registered_at) : "по приглашению"}; дни не идут, пока тариф не активирован.`}
      </Banner>
      {internal && p.kind !== "free" ? (
        <p className="small muted">Клиент отмечен внутренним проектом: ему назначается только «Бесплатно». Назначьте тариф ниже.</p>
      ) : p.plan_active ? (
        <div className="row">
          <button className="btn primary sm" disabled={busy} onClick={onActivate}>Активировать с сегодняшнего дня</button>
          <span className="xs muted">Или назначьте другой тариф ниже: ожидание тогда снимется.</span>
        </div>
      ) : (
        <p className="small muted">Тариф из приглашения в архиве справочника: назначьте тариф ниже.</p>
      )}
    </div>
  );
}

/** Тариф и пакет одного клиента (Issue #601, решение 945): назначить, изменить, продлить, пробный период, приостановить
 * и возобновить обслуживание, внутренний проект, история изменений. Раздел «Финансы»; назначение оплату не подтверждает. */
export default function ServicePackagePanel({ clientId, name, onClose }: { clientId: string; name: string; onClose: () => void }) {
  const api = useApi();
  const q = useAsync(() => api.getClientPackage(clientId), [api, clientId]);
  const [view, setView] = useState<PackageView | null>(null);
  const [planId, setPlanId] = useState("");
  // сегодня по Москве: ночью по UTC это был бы вчерашний день
  const [start, setStart] = useState(todayMsk());
  const [kind, setKind] = useState<PackageKind | "">("");
  const [price, setPrice] = useState<string | null>(null);
  const [termMode, setTermMode] = useState<"months" | "date">("months");
  const [months, setMonths] = useState<string | null>(null);
  const [until, setUntil] = useState("");
  const [note, setNote] = useState("");
  const [ask, setAsk] = useState<"replace" | "end" | null>(null);
  const [carry, setCarry] = useState(true);
  const [extMonths, setExtMonths] = useState("1");
  const [reason, setReason] = useState("");
  const [pausedDays, setPausedDays] = useState<number | null>(null);
  const [history, setHistory] = useState<PackageEvent[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем тариф клиента" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить тариф" hint={packageErrorText(q.error)} onRetry={q.retry} />;
  const v = view ?? q.data;
  const active = v.plans.filter((p) => p.active);
  const chosen = planId || active[0]?.id || "";
  const plan = active.find((p) => p.id === chosen);
  const internal = v.client?.internal === true;
  const suspended = v.client?.status === "suspended";
  const k: PackageKind = kind || (internal ? "free" : "paid");
  const priceText = price ?? (plan?.price_minor ? String(plan.price_minor / 100) : "");
  const monthsText = months ?? String(plan?.term_months ?? 1);
  const pkg = v.package;
  // сколько перенесет замена: те же правила, что у service_package.assign. Вышедшее с даты начала нового тарифа считает уже он
  const owed = pkg ? pkg.opening_balance + pkg.term_months * pkg.articles_per_month : 0;
  const rest = Math.max(0, owed - (v.totals?.published_days ?? []).filter((d) => d < start.trim()).length);
  const gift = pkg !== null && (pkg.kind === "trial" || pkg.kind === "free") && k === "paid";
  const carried = !pkg ? 0 : pkg.awaits_first_article ? pkg.opening_balance : gift ? Math.min(rest, pkg.opening_balance) : rest;
  const left = daysLeft(pkg?.ends_on ?? v.ends_on);

  async function run(fn: () => Promise<PackageView>, ok: string) {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const out = await fn();
      setView(out);
      setDone(ok);
      if (history) setHistory(await api.getClientPackageChanges(clientId));
      return out;
    } catch (e) {
      setError(packageErrorText(e));
      return null;
    } finally {
      setBusy(false);
    }
  }

  function body(): AssignPackageBody | string {
    const out: AssignPackageBody = { plan_id: chosen, started_on: start.trim(), carry_over: carry, kind: k };
    if (k === "paid") {
      const m = toMinor(priceText);
      if (m === undefined) return PACKAGE_ERROR_TEXT.bad_price;
      if (m !== (plan?.price_minor ?? null)) out.price_minor = m;
    }
    if (k === "trial" || termMode === "date") {
      if (k === "trial" && !until) return PACKAGE_ERROR_TEXT.trial_needs_end;
      if (!/^\d{4}-\d{2}-\d{2}$/.test(until)) return PACKAGE_ERROR_TEXT.bad_end;
      out.ends_on = until;
    } else if (Number(monthsText) !== plan?.term_months) {
      const n = Number(monthsText);
      if (!Number.isInteger(n) || n < 1 || n > 36) return PACKAGE_ERROR_TEXT.bad_term;
      out.months = n;
    }
    if (note.trim()) out.note = note.trim();
    return out;
  }

  function assign() {
    if (pkg && ask !== "replace") return setAsk("replace");
    const b = body();
    if (typeof b === "string") return setError(b);
    void run(() => api.assignClientPackage(clientId, b), "Тариф назначен. Оплату отметьте в «Финансы» → «Оплаты клиентов».").then(() => setAsk(null));
  }

  async function showHistory() {
    setBusy(true);
    try {
      setHistory(await api.getClientPackageChanges(clientId));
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
        {pkg ? <Badge tone="ok">{KIND_LABEL[pkg.kind ?? "paid"]}</Badge> : <Badge tone="warn">Не назначен</Badge>}
        {internal && <Badge>Внутренний проект</Badge>}
        {suspended && <Badge tone="warn">Приостановлен</Badge>}
        <button className="btn ghost sm" onClick={onClose}>
          Закрыть
        </button>
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      {done && <Banner kind="info">{done}</Banner>}
      {pkg ? (
        <>
          <p className="small">
            {planLabel(pkg.title, pkg.articles_per_month, pkg.term_months)} {pkg.awaits_first_article ? awaitsText(pkg.started_on) : `Начало ${fmtDate(pkg.started_on)}, срок до ${fmtDate(pkg.ends_on ?? v.ends_on)}${left === null ? "" : left >= 0 ? `, осталось дней: ${left + 1}` : ", срок прошел"}.`} Перенесено при назначении: {pkg.opening_balance}.
          </p>
          <p className="small">
            {pkg.kind === "paid" || !pkg.kind ? `Стоимость в месяц: ${rub(pkg.price_minor)}.` : "Без оплаты, в выручку не входит."}
            {pkg.note ? ` Условия: ${pkg.note}` : ""}
          </p>
          <p>{remainingText(v)}</p>
          {!pkg.awaits_first_article && <PackageMonths view={v} />}
        </>
      ) : v.pending_activation ? (
        <PendingActivationBlock p={v.pending_activation} internal={internal} busy={busy} onActivate={() => void run(() => api.activateClientPackage(clientId), "Тариф активирован с сегодняшнего дня. Оплату отметьте в «Финансы» → «Оплаты клиентов».")} />
      ) : (
        <p className="small">Тариф не назначен. Клиент видит это в «Настройках».</p>
      )}
      <div className="stack">
        <h3>{pkg ? "Изменить тариф" : "Назначить тариф"}</h3>
        {active.length === 0 ? (
          <p className="small muted">Нет тарифов для выбора: добавьте тариф или верните его из архива на вкладке «Тарифы» раздела «Финансы».</p>
        ) : (
          <>
            <div className="row">
              <label className="small" htmlFor={`pkg-plan-${clientId}`}>Тариф</label>
              <select id={`pkg-plan-${clientId}`} value={chosen} onChange={(e) => { setPlanId(e.target.value); setPrice(null); setMonths(null); }}>
                {active.map((p) => (
                  <option key={p.id} value={p.id}>{planLabel(p.title, p.articles_per_month, p.term_months)}</option>
                ))}
              </select>
              {v.starts_with_article && k === "paid" && termMode === "months" ? <span className="small muted">{AWAITS_ARTICLE}</span> : (
                <>
                  <label className="small" htmlFor={`pkg-start-${clientId}`}>Дата начала работы</label>
                  <input id={`pkg-start-${clientId}`} type="date" value={start} onChange={(e) => setStart(e.target.value)} />
                </>
              )}
            </div>
            <div className="row" role="radiogroup" aria-label="Вид">
              {(["paid", "trial", "free"] as PackageKind[]).map((x) => (
                <label key={x} className="small">
                  <input type="radio" name={`pkg-kind-${clientId}`} checked={k === x} disabled={internal && x !== "free"} onChange={() => setKind(x)} /> {KIND_LABEL[x]}
                </label>
              ))}
            </div>
            <div className="row">
              {k === "paid" && (
                <>
                  <label className="small" htmlFor={`pkg-price-${clientId}`}>Стоимость в месяц, ₽</label>
                  <input id={`pkg-price-${clientId}`} inputMode="decimal" value={priceText} style={{ width: 110 }} onChange={(e) => setPrice(e.target.value)} />
                </>
              )}
              {k !== "trial" && (
                <label className="small">
                  <input type="checkbox" checked={termMode === "date"} onChange={(e) => setTermMode(e.target.checked ? "date" : "months")} /> Срок до даты
                </label>
              )}
              {k !== "trial" && termMode === "months" ? (
                <>
                  <label className="small" htmlFor={`pkg-months-${clientId}`}>Срок, мес.</label>
                  <input id={`pkg-months-${clientId}`} inputMode="numeric" value={monthsText} maxLength={2} style={{ width: 56 }} onChange={(e) => setMonths(e.target.value)} />
                </>
              ) : (
                <>
                  <label className="small" htmlFor={`pkg-until-${clientId}`}>Последний день</label>
                  <input id={`pkg-until-${clientId}`} type="date" value={until} onChange={(e) => setUntil(e.target.value)} />
                </>
              )}
            </div>
            <label className="small" htmlFor={`pkg-note-${clientId}`}>Индивидуальные условия (видит только раздел «Финансы»)</label>
            <input id={`pkg-note-${clientId}`} value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />
          </>
        )}
        {pkg && (
          <label className="small">
            <input type="checkbox" checked={carry} onChange={(e) => setCarry(e.target.checked)} /> Перенести остаток прежнего тарифа в новый: {plural(carried, "статья", "статьи", "статей")}
          </label>
        )}
        <div className="row">
          <button className="btn primary sm" disabled={busy || !chosen} onClick={assign}>
            {busy ? "Сохраняем…" : pkg ? (ask === "replace" ? "Да, заменить" : "Заменить") : "Назначить"}
          </button>
          {pkg && (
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
        {ask === "replace" && <Banner kind="warn">Текущий пакет закроется как замененный{carry ? `, в новый перенесется ${plural(carried, "статья", "статьи", "статей")}` : ", остаток не переносится"}. Нажмите «Да, заменить» еще раз.</Banner>}
        {ask === "end" && <Banner kind="warn">Пакет закроется, остаток никуда не перенесется. Нажмите «Да, снять тариф» еще раз.</Banner>}
        <p className="small muted">Назначение тарифа не подтверждает оплату: оплату вносят в «Финансы» → «Оплаты клиентов». Клиент тариф не выбирает и цену не видит. Правка справочника уже назначенные пакеты не меняет.</p>
      </div>
      {pkg && (
        <div className="stack">
          <h3>Продлить</h3>
          <div className="row">
            <label className="small" htmlFor={`pkg-ext-${clientId}`}>На месяцев</label>
            <input id={`pkg-ext-${clientId}`} inputMode="numeric" value={extMonths} maxLength={2} style={{ width: 56 }} onChange={(e) => setExtMonths(e.target.value)} />
            <button className="btn sm" disabled={busy} onClick={() => void run(() => api.extendClientPackage(clientId, { months: Number(extMonths) }), "Срок продлен.")}>
              Продлить
            </button>
          </div>
        </div>
      )}
      <div className="stack">
        <h3>Обслуживание</h3>
        <div className="row">
          <label className="small" htmlFor={`pkg-reason-${clientId}`}>Причина</label>
          <input id={`pkg-reason-${clientId}`} value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
          {suspended ? (
            <button
              className="btn sm"
              disabled={busy || !reason.trim()}
              onClick={() =>
                void run(() => api.setClientService(clientId, "resume", reason.trim()), "Обслуживание возобновлено.").then((out) => {
                  setReason("");
                  setPausedDays(out?.paused_days ?? null);
                })
              }
            >
              Возобновить
            </button>
          ) : (
            <button className="btn sm" disabled={busy || !reason.trim()} onClick={() => void run(() => api.setClientService(clientId, "suspend", reason.trim()), "Обслуживание приостановлено: публикации и подготовка статей стоят.").then(() => setReason(""))}>
              Приостановить
            </button>
          )}
        </div>
        {pausedDays !== null && pausedDays > 0 && pkg && (
          <div className="row">
            <span className="small">Обслуживание стояло дней: {pausedDays}. Сроки сами не сдвигаются.</span>
            <button className="btn sm" disabled={busy} onClick={() => void run(() => api.extendClientPackage(clientId, { days: pausedDays, reason: "продление на время приостановки" }), "Срок продлен.").then(() => setPausedDays(null))}>
              Продлить на {pausedDays} дн.
            </button>
          </div>
        )}
        <label className="small">
          <input type="checkbox" checked={internal} disabled={busy} onChange={(e) => void run(() => api.setClientInternal(clientId, e.target.checked), e.target.checked ? "Отмечен внутренним проектом." : "Отметка снята.")} /> Внутренний проект компании (не входит в выручку; меняет только суперадмин)
        </label>
      </div>
      <div className="stack">
        <h3>История изменений</h3>
        {history === null ? (
          <button className="btn ghost sm" disabled={busy} onClick={() => void showHistory()}>
            Показать историю
          </button>
        ) : history.length === 0 ? (
          <p className="small muted">Изменений еще не было (история ведется с 18.12.2026).</p>
        ) : (
          <ul className="plain">
            {history.map((e) => (
              <li key={e.id} className="small">
                {fmtDate(e.at)}: {EVENT_LABEL[e.action] ?? e.action}
                {e.detail.title ? `, ${e.detail.title}` : ""}
                {e.detail.kind ? `, ${KIND_LABEL[e.detail.kind].toLowerCase()}` : ""}
                {e.detail.awaits_first_article ? ", срок с первой статьи" : e.detail.ends_on ? `, до ${fmtDate(e.detail.ends_on)}` : ""}
                {e.detail.kind === "paid" ? `, ${rub(e.detail.price_minor)} в месяц` : ""}
                {e.reason ? `. Причина: ${e.reason}` : ""}
                {e.actor ? ` (${e.actor})` : ""}
              </li>
            ))}
          </ul>
        )}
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

/** Рубли из копеек для поля ввода: «12300», «12300.5»; null: пусто. */
function rubInput(minor: number | null): string {
  return minor === null ? "" : String(minor / 100);
}

type PlanDraft = { title: string; per: string; term: string; price: string };

/** Справочник тарифов (Issue #601, решение 945): название, сколько статей выходит в месяц, на сколько месяцев тариф,
 * цена одного месяца. Правка цены и условий на месте; «В архив» убирает тариф из выбора, назначенным клиентам копия
 * условий остается (удаления нет: назначенные пакеты и история на него ссылаются). */
export function Tariffs() {
  const api = useApi();
  const q = useAsync(() => api.listTariffs(), [api]);
  const [plans, setPlans] = useState<ServicePlan[] | null>(null);
  const [title, setTitle] = useState("");
  const [perMonth, setPerMonth] = useState("30");
  const [term, setTerm] = useState("1");
  const [priceRub, setPriceRub] = useState("");
  const [editId, setEditId] = useState<string | null>(null);
  const [draft, setDraft] = useState<PlanDraft>({ title: "", per: "", term: "", price: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  if (q.status === "loading") return <LoadingBlock rows={3} label="Загружаем тарифы" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить тарифы" hint={packageErrorText(q.error)} onRetry={q.retry} />;
  const list = plans ?? q.data;
  const current = list.filter((p) => p.active);
  const archived = list.filter((p) => !p.active);

  async function run(fn: () => Promise<ServicePlan[]>, ok: string | null = null): Promise<boolean> {
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      setPlans(await fn());
      setNote(ok);
      return true;
    } catch (e) {
      setError(
        e instanceof ApiRequestError && e.code === "title_taken"
          ? editId !== null
            ? "Это название уже у другого тарифа: выберите другое."
            : "Тариф с таким названием уже есть. Чтобы поменять цену или условия, нажмите «Изменить» у этого тарифа."
          : packageErrorText(e),
      );
      return false;
    } finally {
      setBusy(false);
    }
  }

  function numbers(d: { per: string; term: string; price: string }): { a: number; t: number; m: number | null } | null {
    const a = Number(d.per);
    const t = Number(d.term);
    if (!Number.isInteger(a) || a < 1 || a > 60) return void setError(PACKAGE_ERROR_TEXT.bad_articles), null;
    if (!Number.isInteger(t) || t < 1 || t > 36) return void setError(PACKAGE_ERROR_TEXT.bad_term), null;
    const m = toMinor(d.price);
    if (m === undefined) return void setError(PACKAGE_ERROR_TEXT.bad_price), null;
    return { a, t, m };
  }

  function create() {
    const n = numbers({ per: perMonth, term, price: priceRub });
    if (!n) return;
    void run(async () => {
      const out = await api.createTariff({ title, articles_per_month: n.a, term_months: n.t, ...(n.m !== null ? { price_minor: n.m } : {}) });
      setTitle("");
      setPriceRub("");
      return out;
    }, "Тариф добавлен.");
  }

  function startEdit(p: ServicePlan) {
    setEditId(p.id);
    setError(null);
    setNote(null);
    setDraft({ title: p.title, per: String(p.articles_per_month), term: String(p.term_months), price: rubInput(p.price_minor) });
  }

  async function save(p: ServicePlan) {
    const n = numbers(draft);
    if (!n) return;
    const body: Record<string, unknown> = {};
    if (draft.title.trim() !== p.title) body.title = draft.title;
    if (n.a !== p.articles_per_month) body.articles_per_month = n.a;
    if (n.t !== p.term_months) body.term_months = n.t;
    if (n.m !== p.price_minor) body.price_minor = n.m;
    if (Object.keys(body).length === 0) return setEditId(null);
    if (await run(() => api.updateTariff(p.id, body), "Тариф изменен. Уже назначенным клиентам условия не меняются: у них своя копия на день назначения.")) setEditId(null);
  }

  const editing = (p: ServicePlan) => editId === p.id;
  const row = (p: ServicePlan) =>
    editing(p) ? (
      <tr key={p.id}>
        <td data-label="Название"><input aria-label="Название тарифа" value={draft.title} maxLength={80} onChange={(e) => setDraft({ ...draft, title: e.target.value })} /></td>
        <td data-label="Статей в месяц"><input aria-label="Статей в месяц у тарифа" inputMode="numeric" value={draft.per} maxLength={2} className="tf-num" onChange={(e) => setDraft({ ...draft, per: e.target.value })} /></td>
        <td data-label="На сколько месяцев"><input aria-label="Месяцев у тарифа" inputMode="numeric" value={draft.term} maxLength={2} className="tf-num" onChange={(e) => setDraft({ ...draft, term: e.target.value })} /></td>
        <td data-label="Цена за месяц, ₽"><input aria-label="Цена за месяц у тарифа, ₽" inputMode="decimal" value={draft.price} maxLength={14} className="tf-price" placeholder="не задана" onChange={(e) => setDraft({ ...draft, price: e.target.value })} /></td>
        <td className="tf-actions">
          <button className="btn primary sm" disabled={busy || !draft.title.trim()} onClick={() => void save(p)}>Сохранить</button>
          <button className="btn ghost sm" disabled={busy} onClick={() => setEditId(null)}>Отмена</button>
        </td>
      </tr>
    ) : (
      <tr key={p.id}>
        <td data-label="Название">{p.title}</td>
        <td data-label="Статей в месяц">{p.articles_per_month}</td>
        <td data-label="На сколько месяцев">{p.term_months}</td>
        <td data-label="Цена за месяц">
          {p.price_minor === null ? (
            <button className="btn sm" disabled={busy} onClick={() => startEdit(p)}>Цена не задана, добавьте</button>
          ) : (
            rub(p.price_minor)
          )}
        </td>
        <td className="tf-actions">
          <button className="btn sm" disabled={busy} onClick={() => startEdit(p)}>Изменить</button>
          {p.active ? (
            <button className="btn ghost sm" disabled={busy} title="Тариф пропадет из выбора. Назначенным клиентам копия условий остается." onClick={() => void run(() => api.updateTariff(p.id, { active: false }), `Тариф «${p.title}» в архиве. Вернуть можно в блоке «Архив» ниже.`)}>В архив</button>
          ) : (
            <button className="btn sm" disabled={busy} onClick={() => void run(() => api.updateTariff(p.id, { active: true }), `Тариф «${p.title}» снова в списке.`)}>Вернуть из архива</button>
          )}
        </td>
      </tr>
    );
  const table = (rows: ServicePlan[], label: string) => (
    <div className="table-wrap">
      <table className="table tf-table" aria-label={label}>
        <thead>
          <tr>
            <th>Название</th>
            <th title="Сколько статей выходит у клиента каждый месяц">Статей в месяц</th>
            <th title="На сколько месяцев назначается тариф: срок оплаченной работы">На сколько месяцев</th>
            <th title="Сколько стоит один месяц работы по тарифу">Цена за месяц, ₽</th>
            <th />
          </tr>
        </thead>
        <tbody>{rows.map(row)}</tbody>
      </table>
    </div>
  );

  return (
    <section className="card stack" aria-labelledby="tariffs-h">
      <h2 id="tariffs-h">Тарифы</h2>
      <p className="small muted">
        Здесь условия, из которых выбирают тариф для клиента. Назначается тариф в разделе «Клиенты»: в строке клиента, столбец «Тариф и оплата», выберите тариф и нажмите «Назначить».
        При назначении условия копируются клиенту, поэтому правка тарифа уже назначенных клиентов не меняет. Клиент цену в кабинете не видит.
      </p>
      {error && <Banner kind="crit">{error}</Banner>}
      {note && <Banner kind="info">{note}</Banner>}
      {current.length === 0 ? <p className="small">{archived.length > 0 ? "Включенных тарифов нет: добавьте новый ниже или верните из архива." : "Тарифов пока нет: добавьте первый ниже."}</p> : table(current, "Тарифы")}
      <h3>Новый тариф</h3>
      <div className="tf-form">
        <div className="field">
          <label className="small" htmlFor="tariff-title">Название</label>
          <input id="tariff-title" value={title} maxLength={80} onChange={(e) => setTitle(e.target.value)} />
          <span className="xs muted">Как тариф увидят в списке выбора</span>
        </div>
        <div className="field">
          <label className="small" htmlFor="tariff-articles">Статей в месяц</label>
          <input id="tariff-articles" inputMode="numeric" value={perMonth} maxLength={2} className="tf-num" onChange={(e) => setPerMonth(e.target.value)} />
          <span className="xs muted">От 1 до 60</span>
        </div>
        <div className="field">
          <label className="small" htmlFor="tariff-term">На сколько месяцев</label>
          <input id="tariff-term" inputMode="numeric" value={term} maxLength={2} className="tf-num" onChange={(e) => setTerm(e.target.value)} />
          <span className="xs muted">Срок работы, от 1 до 36</span>
        </div>
        <div className="field">
          <label className="small" htmlFor="tariff-price">Цена за месяц, ₽</label>
          <input id="tariff-price" inputMode="decimal" value={priceRub} maxLength={14} className="tf-price" onChange={(e) => setPriceRub(e.target.value)} />
          <span className="xs muted">Можно добавить позже</span>
        </div>
        <button className="btn primary sm" disabled={busy || !title.trim()} onClick={create}>
          Добавить
        </button>
      </div>
      {archived.length > 0 && (
        <details>
          <summary>Архив: {archived.length}</summary>
          <p className="small muted">Тарифы не показываются при выборе. У клиентов, которым они назначены, ничего не меняется.</p>
          {table(archived, "Архив тарифов")}
        </details>
      )}
    </section>
  );
}
