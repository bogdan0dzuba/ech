import { Fragment, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { AdminClient, AdminClientPlan, ClientSourceDetail, ClientSourceKey, ClientSourceState, ClientStage, FinClient } from "../../api/types";
import { Badge, fmtDate } from "../../ui/kit";
import { fmtDateTime } from "../aiKeysModel";
import { stateText } from "../paymentsModel";
import { packageErrorText, rub, todayMsk } from "../ServicePackage";
import type { PaymentsView } from "./useClientPayments";
import type { TariffsView } from "./useTariffs";
import { checkedText, publishLabel, READY_LABEL, reasonText, SOURCE, sourceAdvice, sourceLook, STAGE } from "./view";

/** Этап подключения аналитики плашкой. Цвет по смыслу: подключена зеленый, остальное нейтральное; клиент с проблемой помечается отдельно. */
export function StageBadge({ stage, ready = false }: { stage: ClientStage; ready?: boolean }) {
  // ready означает готовность аналитики и канала, без подтверждения выхода статей.
  if (ready) return <Badge tone="ok">{READY_LABEL}</Badge>;
  return (
    <Badge tone={stage === "analytics_connected" ? "accent" : undefined} plain={stage === "registered" || stage === "site_added"}>
      {STAGE[stage].label}
    </Badge>
  );
}

const NO_DETAIL: ClientSourceDetail = { reason: null, checked_at: null, checked: null };

/** Причина, дата последней проверки и что делать: одни и те же строки в подсказке при наведении и в окне по нажатию. */
export function sourceLines(source: ClientSourceKey, state: ClientSourceState, d: ClientSourceDetail): { title: string; reason: string | null; checked: string; advice: string } {
  return {
    title: `${SOURCE[source].label}: ${sourceLook(source, state, d).label}`,
    reason: state === "ok" ? null : reasonText(d.reason),
    checked: checkedText(d, fmtDateTime),
    advice: sourceAdvice(source, state, d),
  };
}

/** Окошко прижато к краям видимой области: над или под значком, не шире экрана (приемка PR 946, С1). */
function place(btn: HTMLElement, pop: HTMLElement): { left: number; top: number } {
  const b = btn.getBoundingClientRect();
  const vw = document.documentElement.clientWidth || window.innerWidth;
  const vh = window.innerHeight;
  const w = pop.offsetWidth;
  const h = pop.offsetHeight;
  const left = Math.max(8, Math.min(b.left, vw - w - 8));
  const below = b.bottom + 6;
  const top = below + h > vh - 8 && b.top - h - 6 >= 8 ? b.top - h - 6 : below;
  return { left, top };
}

export type SourcePart = { source: ClientSourceKey; state: ClientSourceState; detail?: ClientSourceDetail };

/** Что важнее показать на общем значке Google: сперва то, где нужно действие, потом то, что работает. */
const GOOGLE_ORDER: ClientSourceState[] = ["reauth", "problem", "error", "stale", "waiting", "no_visits", "ok", "todo", "off"];

/**
 * Источник значком: метка, короткое имя. Наведение показывает подсказку, нажатие (и с телефона) открывает окошко с
 * причиной, датой последней проверки и рекомендуемым действием (решение 946). Search Console и Analytics 4 стоят одним
 * значком «Google», в подсказке и окошке они названы оба (Issue #1206). Окошко стоит поверх страницы
 * (position: fixed от значка, прижато к краям экрана), поэтому не раздвигает таблицу и не дает ей прокрутки вбок.
 * Закрывается повторным нажатием, Esc, нажатием вне окошка и уходом фокуса; при прокрутке едет за значком.
 */
export function SourceChip({ name, parts }: { name: string; parts: SourcePart[] }) {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);
  const id = useId();
  const box = useRef<HTMLSpanElement>(null);
  const btn = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLSpanElement>(null);
  const main = [...parts].sort((a, b) => GOOGLE_ORDER.indexOf(a.state) - GOOGLE_ORDER.indexOf(b.state))[0];
  const look = sourceLook(main.source, main.state, main.detail);
  const lines = parts.map((p) => ({ source: p.source, ...sourceLines(p.source, p.state, p.detail ?? NO_DETAIL) }));
  const title = lines.map((l) => l.title).join("; ");
  useLayoutEffect(() => {
    if (!open) {
      setPos(null);
      return;
    }
    if (btn.current && pop.current) setPos(place(btn.current, pop.current));
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const away = (e: Event) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    const esc = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    // прокрутка любой рамки и смена размера: окошко едет за значком (закрывать нельзя: прокрутка от нажатия
    // приходит кадром позже и закрыла бы только что открытое окошко)
    const follow = () => {
      if (btn.current && pop.current) setPos(place(btn.current, pop.current));
    };
    document.addEventListener("pointerdown", away);
    document.addEventListener("keydown", esc);
    window.addEventListener("scroll", follow, true);
    window.addEventListener("resize", follow);
    return () => {
      document.removeEventListener("pointerdown", away);
      document.removeEventListener("keydown", esc);
      window.removeEventListener("scroll", follow, true);
      window.removeEventListener("resize", follow);
    };
  }, [open]);
  const hover = lines.map((l) => [l.title, l.reason, l.checked, `Что делать: ${l.advice}`].filter(Boolean).join("\n")).join("\n\n");
  return (
    <span
      className="cl-chip-box"
      ref={box}
      onBlur={(e) => {
        // фокус ушел за пределы значка и окошка (Tab на соседний значок): закрыть (приемка PR 946, Н1)
        if (open && !(e.relatedTarget instanceof Node && box.current?.contains(e.relatedTarget))) setOpen(false);
      }}
    >
      <button
        ref={btn}
        type="button"
        className={`cl-chip ${look.tone ?? "plain"}`}
        data-source={main.source}
        data-state={main.state}
        title={hover}
        aria-label={title}
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={() => setOpen((v) => !v)}
      >
        <span aria-hidden="true">{look.mark}</span>
        <span aria-hidden="true">{name}</span>
      </button>
      {open && (
        <span
          ref={pop}
          id={id}
          className="cl-pop"
          role="group"
          aria-label={title}
          tabIndex={-1}
          style={pos ? { left: pos.left, top: pos.top } : { left: 0, top: 0, visibility: "hidden" }}
        >
          {lines.map((l) => (
            <Fragment key={l.source}>
              <b>{l.title}</b>
              {l.reason && <span>{l.reason}</span>}
              <span className="muted">{l.checked}</span>
              <span>
                <span className="muted">Что делать: </span>
                {l.advice}
              </span>
            </Fragment>
          ))}
        </span>
      )}
    </span>
  );
}

export function Sources({ c }: { c: Pick<AdminClient, "sources"> & Partial<Pick<AdminClient, "source_details">> }) {
  const part = (source: ClientSourceKey): SourcePart => ({ source, state: c.sources[source], detail: c.source_details?.[source] });
  return (
    <span className="cl-chips" role="group" aria-label="Источники данных">
      <SourceChip name={SOURCE.metrika.short} parts={[part("metrika")]} />
      <SourceChip name={SOURCE.webmaster.short} parts={[part("webmaster")]} />
      <SourceChip name="Google" parts={[part("gsc"), part("ga4")]} />
    </span>
  );
}

export function PublishBadge({ state, noSite = false }: { state: string | null; noSite?: boolean }) {
  const p = noSite ? { label: "Нет сайта", tone: undefined } : publishLabel(state);
  return <Badge tone={p.tone} plain={!p.tone}>{p.label}</Badge>;
}

/**
 * Выбор тарифа прямо в строке списка (поручение владельца 18.12): тариф из списка, «Назначить», готово. Без подтверждений:
 * дата начала сегодня по Москве, срок и цена из тарифа, вид «Платный» (внутреннему проекту «Бесплатно»). Остальное
 * (пробный период, свой срок и цена, замена) в карточке клиента. Назначение оплату не подтверждает.
 */
function PlanAssign({ c, tariffs, onAssigned }: { c: Pick<AdminClient, "id" | "name" | "internal">; tariffs: TariffsView; onAssigned: (p: AdminClientPlan, noPrice: boolean) => void }) {
  const api = useApi();
  const [planId, setPlanId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (tariffs.status === "off") return null;
  if (tariffs.status === "loading") return <span className="xs muted">Тарифы загружаются</span>;
  if (tariffs.status === "error") return <span className="xs muted">Тарифы не загрузились: назначьте в карточке клиента</span>;
  const options = tariffs.plans;
  if (options.length === 0) return <span className="xs muted">Нет включенных тарифов: создайте в «Финансы» → «Тарифы»</span>;
  const kind = c.internal ? "free" : "paid";
  const chosen = options.find((p) => p.id === planId);
  async function assign() {
    const plan = options.find((p) => p.id === planId);
    if (!plan) return;
    setBusy(true);
    setError(null);
    try {
      // список мог устареть: тариф уже назначили в другой вкладке, в карточке или при регистрации по приглашению.
      // Назначение без подтверждения только клиенту без пакета; иначе оно молча заменило бы чужой пакет
      const now = await api.getClientPackage(c.id);
      if (now.pending_activation) {
        // клиент из приглашения с началом «после активации»: пакета еще нет, но условия приглашения есть; назначение из строки их стерло бы
        setError("Тариф из приглашения ждет активации: активируйте или измените его в карточке клиента.");
        return;
      }
      if (now.package) {
        setError(`У клиента уже есть тариф «${now.package.title}». Обновите страницу или измените его в карточке клиента.`);
        return;
      }
      const v = await api.assignClientPackage(c.id, { plan_id: plan.id, started_on: todayMsk(), carry_over: false, kind }); // у клиента без пакета переносить нечего; в гонке двух админов объем не удвоится
      const pkg = v.package;
      onAssigned({ title: pkg?.title ?? plan.title, kind: pkg?.kind ?? kind, started_on: pkg?.started_on, ends_on: pkg?.ends_on ?? v.ends_on ?? undefined, awaits_first_article: pkg?.awaits_first_article }, kind === "paid" && plan.price_minor === null);
    } catch (e) {
      setError(packageErrorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <span className="cl-assign">
      <select className="input" aria-label={`Тариф для клиента ${c.name}`} value={planId} disabled={busy} onChange={(e) => setPlanId(e.target.value)}>
        <option value="">Выберите тариф</option>
        {options.map((p) => (
          <option key={p.id} value={p.id}>
            {p.title}
          </option>
        ))}
      </select>
      {chosen && (
        <span className="xs muted cl-assign-terms">
          {chosen.articles_per_month} статей в месяц, {chosen.term_months} мес., {c.internal ? "бесплатно" : chosen.price_minor === null ? "цена не задана" : `${rub(chosen.price_minor)} в месяц`}
        </span>
      )}
      <button type="button" className="btn primary sm" disabled={busy || !planId} onClick={() => void assign()}>
        {busy ? "Назначаем…" : "Назначить"}
      </button>
      {c.internal && <span className="xs muted">Внутренний проект: назначится «Бесплатно»</span>}
      {error && <span className="xs cl-assign-err" role="alert">{error}</span>}
    </span>
  );
}

/** Тариф и оплата одной ячейкой. Оплата только у админа с разделом «ДДС и финансы»; без раздела об оплате молчим (Issue #1206).
 * Без тарифа и с разделом «ДДС и финансы» тариф выбирается здесь же (tariffs); без tariffs ячейка только показывает. */
export function PlanCell({ c, payments, tariffs }: { c: Pick<AdminClient, "id" | "plan"> & Partial<Pick<AdminClient, "name" | "internal" | "commerce">>; payments: PaymentsView; tariffs?: TariffsView }) {
  const fin: FinClient | undefined = payments.status === "ready" ? payments.byId[c.id] : undefined;
  const pay = fin ? stateText(fin.payment, fin.commerce) : null;
  // только что назначенный тариф показывается сразу, список целиком не перечитывается
  const [assigned, setAssigned] = useState<{ plan: AdminClientPlan; noPrice: boolean } | null>(null);
  const plan = c.plan ?? assigned?.plan ?? null;
  return (
    <span className="stack cl-tight">
      <span>{plan ? plan.title : <span className="muted">Тариф не назначен</span>}</span>
      {plan?.awaits_first_article ? <span className="xs muted">Срок начнется с первой статьи{plan.started_on && plan.started_on > todayMsk() ? `, не раньше ${fmtDate(plan.started_on)}` : ""}</span> : plan?.ends_on && (
        <span className="xs muted">
          {plan.kind === "trial" ? "Пробный, " : plan.kind === "free" ? "Бесплатно, " : ""}до {fmtDate(plan.ends_on)}
          {plan.days_left !== undefined && (plan.days_left > 0 ? `, осталось ${plan.days_left} дн.` : ", срок прошел")}
        </span>
      )}
      {!plan && tariffs && (c.commerce === "ended" || c.commerce === "suspended" ? (
        <span className="xs muted">
          {c.commerce === "ended" ? "Обслуживание завершено" : "Обслуживание приостановлено"}: тариф назначайте <Link to={`/admin/clients/${c.id}`}>в карточке клиента</Link>
        </span>
      ) : (
        <PlanAssign c={{ id: c.id, name: c.name ?? "", internal: c.internal }} tariffs={tariffs} onAssigned={(p, noPrice) => setAssigned({ plan: p, noPrice })} />
      ))}
      {!c.plan && assigned && (
        <span className="xs muted">
          Тариф назначен. {assigned.noPrice ? "В тарифе цена не задана: добавьте ее в «Финансы» → «Тарифы». " : ""}Оплату отметьте в «Финансы» → «Оплаты».{" "}
          <Link to={`/admin/clients/${c.id}`}>Изменить в карточке</Link>
        </span>
      )}
      {payments.status === "loading" && <span className="xs muted">Оплата загружается</span>}
      {payments.status === "error" && <span className="xs muted">Оплата не загрузилась</span>}
      {payments.status === "ready" && (pay ? <Badge tone={pay.tone} plain={!pay.tone}>{pay.label}</Badge> : <span className="xs muted">Оплата: нет данных</span>)}
    </span>
  );
}
