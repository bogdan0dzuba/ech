import { useId, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { useSessionOptional } from "../auth/session";
import { canEditTariffs } from "../roles";
import { ApiRequestError, type AssignPackageBody, type PackageEvent, type PackageKind, type PackageView, type PendingActivation, type ServicePlan } from "../api/types";
import { PackageMonths } from "../screens/PackageCard";
import { awaitsText, PACKAGE_ERROR_TEXT, planLabel, remainingText } from "../screens/packageText";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, plural, useAsync } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeysModel";
import ClientPayment from "./ClientPayment";
import { seesReceipts } from "./Receipts";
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

const Fold = ({ title, open, children }: { title: string; open?: boolean; children: ReactNode }) => (
  <details className="pkg-fold" open={open}>
    <summary>{title}</summary>
    <div className="stack">{children}</div>
  </details>
);

/** Тариф одного клиента (Issue #601, решение 945), одно окно для «Моих сайтов», карточки клиента и «Финансов»: сверху что
 * назначено, ниже тарифы строками и одна кнопка. Пробный период, свои цена и срок, продление, пауза и история свернуты.
 * Открывает roles.canSetPlan; назначение оплату не подтверждает, ее отмечают в этом же окне
 * по поступлению (решение __PR__). onChanged: на сервере что-то изменилось, окно остается открытым. onManualPay: форма оплаты есть на самой странице.
 * onPaid: отметили оплату, вместо onChanged. paymentsVersion: сменился, значит, оплату отметили рядом с окном. */
export default function ServicePackagePanel({ clientId, name, onClose, onChanged, onManualPay, onPaid, paymentsVersion = 0 }: { clientId: string; name: string; onClose: () => void; onChanged?: () => void; onManualPay?: () => void; onPaid?: () => void; paymentsVersion?: number }) {
  const titleId = useId();
  const api = useApi();
  // Без сеанса (отдельный показ) ничего не скрываем
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const canPay = me !== null && seesReceipts(me);
  const payHint = (now: PackageView) => now.package?.kind === "trial" || now.package?.kind === "free" ? "Оплата не нужна." : canPay ? "Оплата ниже, в этом же окне." : "Оплату отметит сотрудник с доступом к финансам.";
  // отметку «Внутренний проект» сервер разрешает только суперадмину
  const owner = me === null || me.platform_role === "super_admin";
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
  const pkg = v.package;
  // Тариф выбирает человек. Сам отмечен только действующий тариф клиента или единственный в списке
  const chosen = planId || active.find((p) => p.id === pkg?.plan_id)?.id || (active.length === 1 ? active[0].id : "");
  const plan = active.find((p) => p.id === chosen);
  const internal = v.client?.internal === true;
  const suspended = v.client?.status === "suspended";
  const k: PackageKind = kind || (internal ? "free" : "paid");
  const priceText = price ?? (plan?.price_minor ? String(plan.price_minor / 100) : "");
  const monthsText = months ?? String(plan?.term_months ?? 1);
  // срок пойдет с первой статьи: поле даты скрыто, прежде набранная дата в запрос не идет
  const fromArticle = v.starts_with_article && k === "paid" && termMode === "months";
  const from = fromArticle ? todayMsk() : start.trim();
  // сколько перенесет замена: те же правила, что у service_package.assign. Вышедшее с даты начала нового тарифа считает уже он
  const owed = pkg ? pkg.opening_balance + pkg.term_months * pkg.articles_per_month : 0;
  const rest = Math.max(0, owed - (v.totals?.published_days ?? []).filter((d) => d < from).length);
  const gift = pkg !== null && (pkg.kind === "trial" || pkg.kind === "free") && k === "paid";
  const carried = !pkg ? 0 : pkg.awaits_first_article ? pkg.opening_balance : gift ? Math.min(rest, pkg.opening_balance) : rest;
  const left = daysLeft(pkg?.ends_on ?? v.ends_on);

  async function run(fn: () => Promise<PackageView>, ok: string | ((now: PackageView) => string)) {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const out = await fn();
      setView(out);
      setDone(typeof ok === "string" ? ok : ok(out));
      onChanged?.();
      // История вторична: ее сбой не выдает сделанное за отказ
      if (history) setHistory(await api.getClientPackageChanges(clientId).catch(() => null));
      return out;
    } catch (e) {
      // Ответ потерялся: на сервере могло сохраниться. Показываем, что есть, чтобы повтор не сделал то же второй раз
      const lost = !(e instanceof ApiRequestError) || e.status === 0 || e.status >= 500;
      const now = lost ? await api.getClientPackage(clientId).catch(() => null) : null;
      if (now) setView(now);
      if (lost || (e as ApiRequestError).code === "package_appeared") onChanged?.();
      setError(packageErrorText(e) + (now ? " Ниже показано, что сохранилось." : ""));
      return null;
    } finally {
      setBusy(false);
    }
  }

  /** Тариф могли сменить в другом окне, или прошлый запрос прошел, а ответ потерялся: меняем только тот, что на экране. */
  async function checked(fn: () => Promise<PackageView>, assigning = false) {
    const now = await api.getClientPackage(clientId);
    if (now.package?.id !== pkg?.id || now.package?.ends_on !== pkg?.ends_on) {
      setView(now);
      throw new ApiRequestError("package_appeared", 409);
    }
    // цену, срок или объем тарифа поправили в справочнике: на экране прежние, назначать их молча нельзя
    const fresh = now.plans.find((p) => p.id === plan?.id);
    if (assigning && plan && (!fresh?.active || fresh.price_minor !== plan.price_minor || fresh.term_months !== plan.term_months || fresh.articles_per_month !== plan.articles_per_month)) {
      setView(now);
      setPrice(null);
      setMonths(null);
      throw new ApiRequestError("plan_changed", 409);
    }
    return fn();
  }

  function body(): AssignPackageBody | string {
    const out: AssignPackageBody = { plan_id: chosen, started_on: from, carry_over: carry, kind: k };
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
    const b = body();
    if (typeof b === "string") return setError(b);
    void run(() => checked(() => api.assignClientPackage(clientId, b), true), (now) => `Тариф назначен. ${payHint(now)}`).then((out) => {
      setAsk(null);
      if (out) setNote(""); // условия прежнего тарифа в следующий не переходят
    });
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

  const minor = toMinor(priceText);
  // Что именно назначит кнопка: условия могли поменять в свернутом блоке
  const terms = plan && [
    KIND_LABEL[k].toLowerCase(),
    k === "paid" && (minor === undefined ? "цена с ошибкой" : minor === null ? "цена не задана" : `${rub(minor)} в месяц`),
    k === "trial" || termMode === "date" ? (until ? `до ${fmtDate(until)}` : "последний день не выбран") : `${monthsText} мес.`,
    fromArticle ? "срок начнется с первой статьи" : `начало ${fmtDate(start)}`,
  ].filter(Boolean).join(", ");

  const choice = (
    <div className="stack" onChange={() => { if (ask === "replace") setAsk(null); }}>
      {active.length === 0 ? (
        <p className="small muted">Нет тарифов для выбора: добавьте тариф или верните его из архива в списке тарифов.</p>
      ) : (
        <fieldset className="pkg-plans">
          <legend>Выберите тариф</legend>
          {active.map((p) => (
            <label key={p.id} className="pkg-plan">
              <input type="radio" name={`pkg-plan-${clientId}`} checked={chosen === p.id} disabled={busy} onChange={() => { setPlanId(p.id); setPrice(null); setMonths(null); }} />
              <b>{p.title}</b>
              <span>{plural(p.articles_per_month, "статья", "статьи", "статей")} в месяц</span>
              <span>{plural(p.term_months, "месяц", "месяца", "месяцев")}</span>
              <span>{p.price_minor === null ? "цена не задана" : `${rub(p.price_minor)} в месяц`}</span>
            </label>
          ))}
        </fieldset>
      )}
      {plan && (
        <Fold title="Другие условия: цена, срок, пробный период">
          <div className="pkg-kinds" role="radiogroup" aria-label="Вид">
            {(["paid", "trial", "free"] as PackageKind[]).map((x) => (
              <label key={x} className="small">
                <input type="radio" name={`pkg-kind-${clientId}`} checked={k === x} disabled={internal && x !== "free"} onChange={() => setKind(x)} /> {KIND_LABEL[x]}
              </label>
            ))}
          </div>
          <div className="pkg-fields">
            {k === "paid" && (
              <div className="field">
                <label htmlFor={`pkg-price-${clientId}`}>Стоимость в месяц, ₽</label>
                <input id={`pkg-price-${clientId}`} className="input" inputMode="decimal" value={priceText} onChange={(e) => setPrice(e.target.value)} />
              </div>
            )}
            {!fromArticle && (
              <div className="field">
                <label htmlFor={`pkg-start-${clientId}`}>Дата начала работы</label>
                <input id={`pkg-start-${clientId}`} className="input" type="date" value={start} onChange={(e) => setStart(e.target.value)} />
              </div>
            )}
            {k !== "trial" && termMode === "months" ? (
              <div className="field">
                <label htmlFor={`pkg-months-${clientId}`}>Срок, мес.</label>
                <input id={`pkg-months-${clientId}`} className="input" inputMode="numeric" value={monthsText} maxLength={2} onChange={(e) => setMonths(e.target.value)} />
              </div>
            ) : (
              <div className="field">
                <label htmlFor={`pkg-until-${clientId}`}>Последний день</label>
                <input id={`pkg-until-${clientId}`} className="input" type="date" value={until} onChange={(e) => setUntil(e.target.value)} />
              </div>
            )}
          </div>
          {k !== "trial" && (
            <label className="small pkg-check">
              <input type="checkbox" checked={termMode === "date"} onChange={(e) => setTermMode(e.target.checked ? "date" : "months")} /> Срок до даты
            </label>
          )}
          <div className="field">
            <label htmlFor={`pkg-note-${clientId}`}>Индивидуальные условия (клиент не видит)</label>
            <input id={`pkg-note-${clientId}`} className="input" value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />
          </div>
        </Fold>
      )}
      {pkg && plan && (
        <label className="small pkg-check">
          <input type="checkbox" checked={carry} onChange={(e) => setCarry(e.target.checked)} /> Перенести остаток прежнего тарифа в новый: {plural(carried, "статья", "статьи", "статей")}
        </label>
      )}
      {terms && <p className="small muted">{pkg ? "Новые условия" : "Условия"}: {terms}.</p>}
      {ask === "replace" && <Banner kind="warn">Текущий пакет закроется как замененный{carry ? `, в новый перенесется ${plural(carried, "статья", "статьи", "статей")}` : ", остаток не переносится"}.</Banner>}
      <div className="row pkg-go">
        {/* подтверждение отдельной кнопкой: двойное нажатие на «Заменить» тариф не меняет */}
        <button type="button" className={`btn${ask === "replace" ? "" : " primary"}`} disabled={busy || !chosen || ask === "replace"} onClick={() => (pkg ? setAsk("replace") : assign())}>
          {busy ? "Сохраняем…" : pkg ? "Заменить" : "Назначить"}
        </button>
        {ask === "replace" && <button type="button" className="btn primary" disabled={busy} onClick={assign}>Да, заменить</button>}
        {ask === "replace" && <button type="button" className="btn ghost" disabled={busy} onClick={() => setAsk(null)}>Отмена</button>}
        {(me === null || canEditTariffs(me)) && <Link to="/admin/finance/tariffs">Список тарифов и цены</Link>}
      </div>
    </div>
  );

  return (
    <section className="card stack pkg" aria-labelledby={titleId}>
      <div className="panel-title">
        <h2 id={titleId}>Тариф: {name}</h2>
        {pkg ? <Badge tone="ok">{KIND_LABEL[pkg.kind ?? "paid"]}</Badge> : <Badge tone="warn">Не назначен</Badge>}
        {internal && <Badge>Внутренний проект</Badge>}
        {suspended && <Badge tone="warn">Приостановлен</Badge>}
        <button type="button" className="btn ghost sm pkg-close" onClick={onClose}>
          Закрыть
        </button>
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      {done && <Banner kind="info">{done}</Banner>}
      {pkg ? (
        <div className="stack pkg-now">
          <p>
            <b>{planLabel(pkg.title, pkg.articles_per_month, pkg.term_months)}</b> {pkg.awaits_first_article ? awaitsText(pkg.started_on) : `Начало ${fmtDate(pkg.started_on)}, срок до ${fmtDate(pkg.ends_on ?? v.ends_on)}${left === null ? "" : left >= 0 ? `, осталось дней: ${left + 1}` : ", срок прошел"}.`}
          </p>
          <p className="small muted">
            {pkg.kind === "paid" || !pkg.kind ? `Стоимость в месяц: ${rub(pkg.price_minor)}.` : "Без оплаты, в выручку не входит."} {remainingText(v)}
            {pkg.opening_balance > 0 ? ` Перенесено при назначении: ${pkg.opening_balance}.` : ""}
            {pkg.note ? ` Условия: ${pkg.note}` : ""}
          </p>
        </div>
      ) : v.pending_activation ? (
        <PendingActivationBlock p={v.pending_activation} internal={internal} busy={busy} onActivate={() => void run(() => api.activateClientPackage(clientId), (now) => `Тариф активирован с сегодняшнего дня. ${payHint(now)}`)} />
      ) : null}
      {canPay && pkg && (pkg.kind ?? "paid") === "paid" && !internal && (
        <ClientPayment clientId={clientId} version={[pkg.id, pkg.started_on, pkg.ends_on, pkg.price_minor, pkg.awaits_first_article, paymentsVersion].join()} onPaid={() => { setDone(null); (onPaid ?? onChanged)?.(); }} onManual={onManualPay} />
      )}
      {pkg ? <Fold title="Сменить тариф">{choice}</Fold> : choice}
      {pkg && (
        <Fold title="Продлить или снять" open={(left !== null && left < 14) || undefined}>
          <div className="row pkg-line">
            <div className="field">
              <label htmlFor={`pkg-ext-${clientId}`}>На месяцев</label>
              <input id={`pkg-ext-${clientId}`} className="input" inputMode="numeric" value={extMonths} maxLength={2} onChange={(e) => setExtMonths(e.target.value)} />
            </div>
            <button type="button" className="btn" disabled={busy} onClick={() => void run(() => checked(() => api.extendClientPackage(clientId, { months: Number(extMonths) })), "Срок продлен.")}>
              Продлить
            </button>
          </div>
          {ask === "end" && <Banner kind="warn">Пакет закроется, остаток никуда не перенесется.</Banner>}
          <div className="row">
            <button
              type="button"
              className="btn danger sm"
              disabled={busy || ask === "end"}
              onClick={() => setAsk("end")}
            >
              Снять тариф
            </button>
            {ask === "end" && <button type="button" className="btn danger sm" disabled={busy} onClick={() => void run(() => checked(() => api.endClientPackage(clientId)), "Тариф снят.").then(() => setAsk(null))}>Да, снять тариф</button>}
            {ask === "end" && <button type="button" className="btn ghost sm" disabled={busy} onClick={() => setAsk(null)}>Отмена</button>}
          </div>
        </Fold>
      )}
      {pkg && !pkg.awaits_first_article && v.months.length > 0 && <Fold title="Статьи по месяцам"><PackageMonths view={v} /></Fold>}
      <Fold title={owner ? "Приостановить обслуживание, внутренний проект" : "Приостановить обслуживание"}>
        <div className="row pkg-line">
          <div className="field pkg-reason">
            <label htmlFor={`pkg-reason-${clientId}`}>Причина</label>
            <input id={`pkg-reason-${clientId}`} className="input" value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
          </div>
          {suspended ? (
            <button
              type="button"
              className="btn"
              disabled={busy || !reason.trim()}
              onClick={() =>
                void run(() => api.setClientService(clientId, "resume", reason.trim()), "Обслуживание возобновлено.").then((out) => {
                  if (!out) return;
                  setReason("");
                  setPausedDays(out.paused_days ?? null);
                })
              }
            >
              Возобновить
            </button>
          ) : (
            <button type="button" className="btn" disabled={busy || !reason.trim()} onClick={() => void run(() => api.setClientService(clientId, "suspend", reason.trim()), "Обслуживание приостановлено: публикации и подготовка статей стоят.").then((out) => { if (out) setReason(""); })}>
              Приостановить
            </button>
          )}
        </div>
        {owner && (
          <label className="small pkg-check">
            <input type="checkbox" checked={internal} disabled={busy} onChange={(e) => void run(() => api.setClientInternal(clientId, e.target.checked), e.target.checked ? "Отмечен внутренним проектом." : "Отметка снята.")} /> Внутренний проект компании (не входит в выручку; меняет только суперадмин)
          </label>
        )}
      </Fold>
      {pausedDays !== null && pausedDays > 0 && pkg && (
        <div className="row">
          <span className="small">Обслуживание стояло дней: {pausedDays}. Сроки сами не сдвигаются.</span>
          <button type="button" className="btn sm" disabled={busy} onClick={() => void run(() => checked(() => api.extendClientPackage(clientId, { days: pausedDays, reason: "продление на время приостановки" })), "Срок продлен.").then((out) => { if (out) setPausedDays(null); })}>
            Продлить на {pausedDays} дн.
          </button>
        </div>
      )}
      <Fold title="История">
        {history === null ? (
          <div><button type="button" className="btn sm" disabled={busy} onClick={() => void showHistory()}>
            Показать историю
          </button></div>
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
        {v.previous.length > 0 && (
          <ul className="plain" aria-label="Прежние назначения">
            {v.previous.map((p) => (
              <li key={p.id} className="small">
                {planLabel(p.title, p.articles_per_month, p.term_months)}, начало {fmtDate(p.started_on)}, {REASON_CLOSED[p.closed_reason ?? ""] ?? "закрыт"} {fmtDate(p.closed_at)}
              </li>
            ))}
          </ul>
        )}
      </Fold>
      <p className="xs muted">{!canPay ? "Назначение не отмечает оплату. Оплату отметит сотрудник с доступом к финансам. " : !pkg && "Оплату отметите здесь же, когда назначите тариф. "}Клиент цену не видит.</p>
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
        <td data-label="Название"><input aria-label="Название тарифа" className="input" value={draft.title} maxLength={80} onChange={(e) => setDraft({ ...draft, title: e.target.value })} /></td>
        <td data-label="Статей в месяц"><input aria-label="Статей в месяц у тарифа" inputMode="numeric" value={draft.per} maxLength={2} className="input tf-num" onChange={(e) => setDraft({ ...draft, per: e.target.value })} /></td>
        <td data-label="На сколько месяцев"><input aria-label="Месяцев у тарифа" inputMode="numeric" value={draft.term} maxLength={2} className="input tf-num" onChange={(e) => setDraft({ ...draft, term: e.target.value })} /></td>
        <td data-label="Цена за месяц, ₽"><input aria-label="Цена за месяц у тарифа, ₽" inputMode="decimal" value={draft.price} maxLength={14} className="input tf-price" placeholder="не задана" onChange={(e) => setDraft({ ...draft, price: e.target.value })} /></td>
        <td><div className="tf-actions">
          <button className="btn primary sm" disabled={busy || !draft.title.trim()} onClick={() => void save(p)}>Сохранить</button>
          <button className="btn ghost sm" disabled={busy} onClick={() => setEditId(null)}>Отмена</button>
        </div></td>
      </tr>
    ) : (
      <tr key={p.id}>
        <td className="card-title" data-label="Название">{p.title}</td>
        <td data-label="Статей в месяц">{p.articles_per_month}</td>
        <td data-label="На сколько месяцев">{p.term_months}</td>
        <td data-label="Цена за месяц">
          {p.price_minor === null ? (
            <button className="btn sm" disabled={busy} onClick={() => startEdit(p)}>Цена не задана, добавьте</button>
          ) : (
            rub(p.price_minor)
          )}
        </td>
        <td><div className="tf-actions">
          <button className="btn sm" disabled={busy} onClick={() => startEdit(p)}>Изменить</button>
          {p.active ? (
            <button className="btn ghost sm" disabled={busy} title="Тариф пропадет из выбора. Назначенным клиентам копия условий остается." onClick={() => void run(() => api.updateTariff(p.id, { active: false }), `Тариф «${p.title}» в архиве. Вернуть можно в блоке «Архив» ниже.`)}>В архив</button>
          ) : (
            <button className="btn sm" disabled={busy} onClick={() => void run(() => api.updateTariff(p.id, { active: true }), `Тариф «${p.title}» снова в списке.`)}>Вернуть из архива</button>
          )}
        </div></td>
      </tr>
    );
  const table = (rows: ServicePlan[], label: string) => (
    <div className="table-wrap cards-sm">
      <table className="t t-cards tf-table" aria-label={label}>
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
      <h2 id="tariffs-h">Список тарифов</h2>
      <p className="small muted">
        Здесь меняют цену и условия. Клиенту тариф назначают в «Клиентах»: нажмите на тариф в строке сайта. У кого тариф уже назначен, у того условия не изменятся.
      </p>
      {error && <Banner kind="crit">{error}</Banner>}
      {note && <Banner kind="info">{note}</Banner>}
      {current.length === 0 ? <p className="small">{archived.length > 0 ? "Включенных тарифов нет: добавьте новый ниже или верните из архива." : "Тарифов пока нет: добавьте первый ниже."}</p> : table(current, "Тарифы")}
      <h3>Новый тариф</h3>
      <div className="tf-form">
        <div className="field">
          <label htmlFor="tariff-title">Название</label>
          <input id="tariff-title" className="input" value={title} maxLength={80} onChange={(e) => setTitle(e.target.value)} />
          <span className="xs muted">Как тариф увидят в списке выбора</span>
        </div>
        <div className="field">
          <label htmlFor="tariff-articles">Статей в месяц</label>
          <input id="tariff-articles" inputMode="numeric" value={perMonth} maxLength={2} className="input tf-num" onChange={(e) => setPerMonth(e.target.value)} />
          <span className="xs muted">От 1 до 60</span>
        </div>
        <div className="field">
          <label htmlFor="tariff-term">На сколько месяцев</label>
          <input id="tariff-term" inputMode="numeric" value={term} maxLength={2} className="input tf-num" onChange={(e) => setTerm(e.target.value)} />
          <span className="xs muted">Срок работы, от 1 до 36</span>
        </div>
        <div className="field">
          <label htmlFor="tariff-price">Цена за месяц, ₽</label>
          <input id="tariff-price" inputMode="decimal" value={priceRub} maxLength={14} className="input tf-price" onChange={(e) => setPriceRub(e.target.value)} />
          <span className="xs muted">Можно добавить позже</span>
        </div>
        <button type="button" className="btn primary" disabled={busy || !title.trim()} onClick={create}>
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
