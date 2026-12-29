import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import { useSessionOptional } from "../auth/session";
import { ApiRequestError } from "../api/types";
import type { Api, ClientInvite, ClientInviteList, InviteStartMode, PackageKind } from "../api/types";
import { Badge, Banner, toast } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
import { fmtDateTime, isReauth } from "./aiKeysModel";
import {
  COMPANY_HINT,
  CONTACT_HINT,
  EXPIRED_NO_MAIL,
  dayText,
  inviteInput,
  type InviteFormValues,
  NOTE_HINT,
  START_HINT,
  START_LABEL,
  termsText,
  INVITE_HINT,
  SIGNUP_CLOSED_NOTE,
  inviteCopyText,
  inviteErrorText,
  mailShort,
  mailText,
  PLAN_HINT,
  REAUTH_HINT,
  REAUTH_NEAR,
  REAUTH_OFF,
  REAUTH_TEXT,
  resendWait,
  SITE_HINT,
  splitInvites,
  STATUS,
} from "./clientInvitesModel";
import { hasSection } from "../roles";
import { rub } from "./ServicePackage";
import { TotpReauth } from "./Totp";
import { isSiteName, readableSite } from "../domain";
import { StageBadge } from "./clients/parts";

type Notice = { kind: "info" | "warn" | "crit"; text: string; copy?: ClientInvite; cardId?: string };

async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast("Текст приглашения скопирован");
  } catch {
    toast("Не удалось скопировать: выделите текст вручную");
  }
}

const EMPTY: InviteFormValues = {
  email: "", company: "", site: "", contactName: "", contactPhone: "", note: "", plan: "", kind: "paid", price: "", months: "",
  trialDays: "14", startMode: "signup", startOn: "",
};

function PrepareForm({ data, onSave }: {
  data: ClientInviteList;
  onSave: (input: Parameters<Api["prepareClient"]>[0]) => Promise<boolean>;
}) {
  const [values, set] = useState(EMPTY);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (saving) return;
    const body = inviteInput(values, data.plans);
    if (typeof body === "string") return setError(body);
    if (!body.email) return setError("Укажите почту нового клиента для проверки.");
    if (!body.company || !body.plan_id) return setError("Укажите компанию и выберите тариф.");
    if (!values.startOn) return setError("Укажите первый оплаченный день тарифа.");
    setError(null);
    setSaving(true);
    try {
      if (await onSave({ email: body.email, company: body.company, plan_id: body.plan_id, seen: body.seen, price_minor: body.price_minor,
        months: body.months, start_on: values.startOn })) set(EMPTY);
    } finally {
      setSaving(false);
    }
  }
  const plan = data.plans.find((p) => p.id === values.plan);
  return (
    <details className="card">
      <summary>Создать карточку для оплаты</summary>
      <form className="stack" onSubmit={(e) => void submit(e)}>
        <p>Только для нового клиента. Второй сайт клиент добавляет в своем кабинете, тариф для него назначают в карточке этого сайта.</p>
        <p id="prepare-email-hint">Проверим адрес, письмо пока не уйдет. В карточке он не сохранится: после записи оплаты укажите его в приглашении.</p>
        <label>Почта нового клиента
          <input className="input" type="email" aria-describedby="prepare-email-hint" required maxLength={254} autoComplete="off" value={values.email} onChange={(e) => set({ ...values, email: e.target.value })} />
        </label>
        <label>Компания
          <input className="input" required maxLength={200} value={values.company} onChange={(e) => set({ ...values, company: e.target.value })} />
        </label>
        <label>Платный тариф
          <select className="input" required value={values.plan} onChange={(e) => set({ ...values, plan: e.target.value })}>
            <option value="">Выберите тариф</option>
            {values.plan && !plan && <option value={values.plan}>Тариф убрали, выберите другой</option>}
            {data.plans.map((p) => <option key={p.id} value={p.id}>{p.title} · {p.articles_per_month} в месяц</option>)}
          </select>
        </label>
        {!data.plans.length && <p>Сначала добавьте тариф в список «Тарифы».</p>}
        <div className="row">
          <label>Цена в месяц, ₽
            <input className="input" inputMode="decimal" placeholder={plan?.price_minor ? rub(plan.price_minor) : "по тарифу"} value={values.price} onChange={(e) => set({ ...values, price: e.target.value })} />
          </label>
          <label>Срок, месяцев
            <input className="input" inputMode="numeric" placeholder={String(plan?.term_months ?? "")} value={values.months} onChange={(e) => set({ ...values, months: e.target.value })} />
          </label>
          <label>Дата начала тарифа
            <input className="input" type="date" required value={values.startOn} onChange={(e) => set({ ...values, startOn: e.target.value })} />
          </label>
        </div>
        <p className="hint">Дата начала тарифа — первый оплаченный день. Начисление начинается с этой даты, даже если оплата еще не записана. Доступ откроется только после оплаты и приглашения.</p>
        {error && <span className="error-text" role="alert">{error}</span>}
        <button className="btn" type="submit" disabled={saving || !plan}>{saving ? "Сохраняем…" : "Создать карточку без доступа"}</button>
      </form>
    </details>
  );
}

/** Форма приглашения (решение 945, п. 7). Почта обязательна, остальное по желанию; тариф, цену, срок и начало
 * обслуживания видит только тот, кто может назначать тарифы (roles.canSetPlan). */
function InviteForm({ data, busy, error, onSubmit, onCancel }: { data: ClientInviteList; busy: boolean; error: string | null; onSubmit: (v: InviteFormValues, prepared?: string) => Promise<boolean>; onCancel: () => void }) {
  const [v, setV] = useState<InviteFormValues>(EMPTY);
  const [prepared, setPrepared] = useState(() => {
    const id = new URLSearchParams(window.location.search).get("invite");
    return data.prepared?.find((c) => c.id === id)?.id ?? "";
  });
  const [local, setLocal] = useState<string | null>(null);
  const set = <K extends keyof InviteFormValues>(key: K, value: InviteFormValues[K]) => {
    setV((x) => ({ ...x, [key]: value }));
    setLocal(null);
  };
  const shown = local ?? error;
  const plan = data.plans.find((p) => p.id === v.plan);
  const card = data.paid_only ? data.prepared?.find((c) => c.id === prepared) : undefined;
  const submit = async (ev: FormEvent) => {
    ev.preventDefault();
    if (!v.email.trim()) {
      setLocal("Введите адрес электронной почты клиента.");
      return;
    }
    // по карточке компания и тариф уже заданы, их полей на экране нет: набранное до смены режима не отправляем
    const sent = data.paid_only ? { ...v, company: "", plan: "" } : v;
    const body = inviteInput(sent, data.plans);
    if (typeof body === "string") {
      setLocal(body);
      return;
    }
    setLocal(null);
    if (data.paid_only && !card) return setLocal("Выберите карточку клиента.");
    if (await onSubmit(sent, card?.id)) setV(EMPTY);
  };
  return (
    <form className="card stack" onSubmit={(e) => void submit(e)} noValidate aria-label="Пригласить без сайта">
      <h2>Пригласить без сайта</h2>
      <p className="muted">{data.paid_only ? "Выберите карточку клиента. Если первый день тарифа уже оплачен, пригласить клиента можно до старта работ. Перед отправкой проверим почту и оплату. Код для входа клиент запросит сам." : INVITE_HINT}</p>
      {data.signup_closed && <p className="hint">{SIGNUP_CLOSED_NOTE}</p>}
      <div className="field">
        <label htmlFor="ci-email">Электронная почта клиента</label>
        <input id="ci-email" type="email" className={`input ${shown ? "invalid" : ""}`} value={v.email} maxLength={254} autoComplete="off" spellCheck={false} placeholder="name@company.ru" onChange={(e) => set("email", e.target.value)} aria-invalid={shown ? true : undefined} aria-describedby={shown ? "ci-email-err" : undefined} />
      </div>
      {data.paid_only && (
        <div className="field">
          <label htmlFor="ci-card">Карточка клиента</label>
          <select id="ci-card" className="input" value={card?.id ?? ""} onChange={(e) => { setPrepared(e.target.value); setLocal(null); }}>
            <option value="">Выберите карточку</option>
            {data.prepared?.map((c) => <option key={c.id} value={c.id}>{c.name} · {c.slug}</option>)}
          </select>
          {!data.prepared?.length && <span className="hint">Нет свободных карточек. Создайте карточку для оплаты.</span>}
        </div>
      )}
      {/* впереди почта: остальное клиент заполнит сам или его добавят позже */}
      <details>
        <summary>Добавить сведения о компании</summary>
        <div className="stack">
          {!data.paid_only && <div className="field">
            <label htmlFor="ci-company">Компания (необязательно)</label>
            <input id="ci-company" className="input" value={v.company} maxLength={200} onChange={(e) => set("company", e.target.value)} aria-describedby="ci-company-h" />
            <span id="ci-company-h" className="hint">{COMPANY_HINT}</span>
          </div>}
          <div className="row">
            <div className="field">
              <label htmlFor="ci-contact">Контактное лицо (необязательно)</label>
              <input id="ci-contact" className="input" value={v.contactName} maxLength={200} autoComplete="off" onChange={(e) => set("contactName", e.target.value)} aria-describedby="ci-contact-h" />
            </div>
            <div className="field">
              <label htmlFor="ci-phone">Телефон (необязательно)</label>
              <input id="ci-phone" type="tel" className="input" value={v.contactPhone} maxLength={32} autoComplete="off" placeholder="+7 999 123-45-67" onChange={(e) => set("contactPhone", e.target.value)} aria-describedby="ci-contact-h" />
            </div>
          </div>
          <span id="ci-contact-h" className="hint">{CONTACT_HINT}</span>
          <div className="field">
            <label htmlFor="ci-site">Сайт (необязательно)</label>
            <input id="ci-site" className="input" value={v.site} maxLength={300} placeholder="company.ru" spellCheck={false} onChange={(e) => set("site", e.target.value)} aria-describedby="ci-site-h" />
            <span id="ci-site-h" className="hint">{SITE_HINT}</span>
          </div>
        </div>
      </details>
      {!data.paid_only && ((data.can_set_plan && data.plans.length > 0) || v.plan) && (
        <fieldset className="stack">
          <legend>Тариф и начало обслуживания</legend>
          <div className="field">
            <label htmlFor="ci-plan">Тариф (необязательно)</label>
            <select id="ci-plan" className="input" value={v.plan} onChange={(e) => set("plan", e.target.value)} aria-describedby="ci-plan-h">
              <option value="">Без тарифа</option>
              {v.plan && !plan && <option value={v.plan}>Тариф убрали, выберите другой</option>}
              {data.plans.map((p) => (
                <option key={p.id} value={p.id}>{`${p.title}: ${p.articles_per_month} в месяц, ${p.term_months} мес.`}</option>
              ))}
            </select>
            <span id="ci-plan-h" className="hint">{PLAN_HINT}</span>
          </div>
          {plan && (
            <>
              <div className="row">
                <div className="field">
                  <label htmlFor="ci-kind">Вид</label>
                  <select id="ci-kind" className="input" value={v.kind} onChange={(e) => set("kind", e.target.value as PackageKind)}>
                    <option value="paid">Платный</option>
                    <option value="trial">Пробный период</option>
                    <option value="free">Бесплатно</option>
                  </select>
                </div>
                {v.kind === "paid" && (
                  <div className="field">
                    <label htmlFor="ci-price">Цена в месяц, ₽</label>
                    <input id="ci-price" className="input" inputMode="decimal" value={v.price} placeholder={plan.price_minor ? String(plan.price_minor / 100) : "не задана"} onChange={(e) => set("price", e.target.value)} aria-describedby="ci-price-h" />
                    <span id="ci-price-h" className="hint">{plan.price_minor ? `Пусто: по тарифу, ${rub(plan.price_minor)}.` : "У тарифа цены нет: укажите или оставьте пустым."}</span>
                  </div>
                )}
                {v.kind === "trial" ? (
                  <div className="field">
                    <label htmlFor="ci-trial">Дней пробного периода</label>
                    <input id="ci-trial" className="input" inputMode="numeric" value={v.trialDays} onChange={(e) => set("trialDays", e.target.value)} />
                  </div>
                ) : (
                  <div className="field">
                    <label htmlFor="ci-months">Срок, месяцев</label>
                    <input id="ci-months" className="input" inputMode="numeric" value={v.months} placeholder={String(plan.term_months)} onChange={(e) => set("months", e.target.value)} />
                  </div>
                )}
              </div>
              <div className="row">
                <div className="field">
                  <label htmlFor="ci-start">Начало обслуживания</label>
                  <select id="ci-start" className="input" value={v.startMode} onChange={(e) => set("startMode", e.target.value as InviteStartMode)} aria-describedby="ci-start-h">
                    {(["signup", "admin", "date"] as const).map((m) => (
                      <option key={m} value={m}>{START_LABEL[m]}</option>
                    ))}
                  </select>
                </div>
                {v.startMode === "date" && (
                  <div className="field">
                    <label htmlFor="ci-start-on">Дата начала</label>
                    <input id="ci-start-on" type="date" className="input" value={v.startOn} onChange={(e) => set("startOn", e.target.value)} />
                  </div>
                )}
              </div>
              <span id="ci-start-h" className="hint">{START_HINT[v.startMode]}</span>
            </>
          )}
        </fieldset>
      )}
      <div className="field">
        <label htmlFor="ci-note">Внутренний комментарий (необязательно)</label>
        <textarea id="ci-note" className="input" rows={2} value={v.note} maxLength={500} onChange={(e) => set("note", e.target.value)} aria-describedby="ci-note-h" />
        <span id="ci-note-h" className="hint">{NOTE_HINT}</span>
      </div>
      {shown && <span id="ci-email-err" className="error-text" role="alert">{shown}</span>}
      <div className="row">
        <button type="submit" className="btn primary" disabled={busy}>{busy ? "Отправляем…" : "Отправить приглашение"}</button>
        <button type="button" className="btn ghost" disabled={busy} onClick={onCancel}>Отмена</button>
      </div>
    </form>
  );
}

function InviteRow({ inv, busy, onResend, onCancel }: { inv: ClientInvite; busy: boolean; onResend: () => void; onCancel: () => void }) {
  const [asking, setAsking] = useState(false);
  const st = STATUS[inv.status];
  const ms = mailShort(inv.mail_status);
  const wait = resendWait(inv);
  return (
    <tr>
      <td className="card-title" data-label="Почта">
        <span className="stack">
          <span>{inv.email}</span>
          {inv.company && !isSiteName(inv.company, inv.site_url) && <span className="xs muted">{readableSite(inv.company)}</span>}
          {(inv.contact_name || inv.contact_phone) && <span className="xs muted">{[inv.contact_name, inv.contact_phone].filter(Boolean).join(", ")}</span>}
          {inv.note && <span className="xs muted">{`Комментарий: ${inv.note}`}</span>}
        </span>
      </td>
      <td data-label="Сайт и тариф">
        <span className="stack">
          <span>{readableSite(inv.site_url) ?? "сайт не указан"}</span>
          <span className="xs muted">{termsText(inv, rub)}</span>
        </span>
      </td>
      <td data-label="Статус">
        <span className="stack">
          {inv.stage ? <StageBadge stage={inv.stage === "ready" ? "analytics_connected" : inv.stage} ready={inv.stage === "ready"} />
            : <Badge tone={st.tone} plain={!st.tone}>{inv.needs_payment_link ? "Нет связи с оплатой" : st.label}</Badge>}
          <span className="xs muted">
            {inv.status === "registered"
              ? `${dayText(inv.registered_at)}${inv.client_name ? `, клиент «${inv.client_name}»` : ", аккаунта уже нет"}`
              : inv.status === "expired"
                ? `истек ${dayText(inv.expires_at)}`
                : `до ${dayText(inv.expires_at)}`}
          </span>
        </span>
      </td>
      <td data-label="Письмо">
        <span className="stack">
          <Badge tone={ms.tone} plain={!ms.tone}>{ms.label}</Badge>
          {inv.mail_sent_at && <span className="xs muted">{`${fmtDateTime(inv.mail_sent_at)}, писем: ${inv.mail_count}`}</span>}
        </span>
      </td>
      <td data-label="Действия">
        {inv.status === "registered" ? (
          <span className="xs muted">Клиент вошел в кабинет</span>
        ) : asking ? (
          <span className="stack">
            <span className="xs">Отменить приглашение? Регистрация для этого адреса закроется.</span>
            <span className="row">
              <button className="btn danger sm" disabled={busy} onClick={() => { setAsking(false); onCancel(); }}>Да, отменить</button>
              <button className="btn ghost sm" disabled={busy} onClick={() => setAsking(false)}>Нет</button>
            </span>
          </span>
        ) : (
          <span className="row">
            {inv.needs_payment_link ? <span className="xs muted">Доступ закрыт. Отмените старое приглашение и выдайте новое на оплаченную карточку.</span> : <>
            <button className="btn sm" disabled={busy || !inv.can_resend || wait !== null} onClick={onResend} title={wait ?? undefined}>
              {busy ? "Отправляем…" : "Отправить заново"}
            </button>
            {inv.status !== "expired" && <button className="btn ghost sm" disabled={busy} onClick={() => void copy(inviteCopyText(inv))}>Скопировать текст</button>}
            </>}
            <button className="btn ghost sm" disabled={busy} onClick={() => setAsking(true)}>Отменить</button>
            {wait && <span className="xs muted">{wait}</span>}
            {!inv.can_resend && <span className="xs muted">{inv.status === "expired" ? EXPIRED_NO_MAIL : "Писем больше не отправляем: передайте текст сами"}</span>}
          </span>
        )}
      </td>
    </tr>
  );
}

function InviteTable({ items, busyId, onResend, onCancel }: { items: ClientInvite[]; busyId: string | null; onResend: (i: ClientInvite) => void; onCancel: (i: ClientInvite) => void }) {
  return (
    <div className="table-wrap cards">
      <table className="t t-cards">
        <thead>
          <tr>
            <th>Почта</th>
            <th>Сайт и тариф</th>
            <th>Статус</th>
            <th>Письмо</th>
            <th>Действия</th>
          </tr>
        </thead>
        <tbody>
          {items.map((inv) => (
            <InviteRow key={inv.id} inv={inv} busy={busyId === inv.id} onResend={() => onResend(inv)} onCancel={() => onCancel(inv)} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Кнопка «Пригласить без сайта» (сайт клиент добавит сам) и список приглашений (раздел «Клиенты»). Ошибка загрузки списка не прячет кнопку. */
export default function ClientInvites() {
  const api = useApi();
  // Без сеанса (отдельный показ) ничего не скрываем
  const session = useSessionOptional();
  const finance = session?.state.status !== "ready" || hasSection(session.state.me, "finance");
  const [data, setData] = useState<ClientInviteList | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [open, setOpen] = useState(() => new URLSearchParams(window.location.search).has("invite"));
  const [busy, setBusy] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [reauth, setReauth] = useState(false);
  const [showRegistered, setShowRegistered] = useState(false);
  const [showPending, setShowPending] = useState<boolean | null>(null);
  const alive = useAlive();

  const load = useCallback(async () => {
    try {
      const d = await api.listClientInvites();
      if (!alive.current) return;
      setData(d);
      setLoadError(null);
    } catch (e) {
      if (alive.current) setLoadError(inviteErrorText(e));
    }
  }, [api]);
  useEffect(() => {
    void load();
  }, [load]);

  const failure = (e: unknown): string => {
    if (isReauth(e)) {
      setReauth(true);
      return REAUTH_NEAR;
    }
    if (e instanceof ApiRequestError && ["plan_changed", "plan_inactive", "plan_not_found", "prepared_client_required", "mode_changed"].includes(e.code)) void load(); // тариф или режим сменили при открытой форме
    return inviteErrorText(e);
  };

  async function prepare(input: Parameters<Api["prepareClient"]>[0]) {
    setNotice(null);
    try {
      const card = await api.prepareClient(input);
      if (!alive.current) return false;
      setReauth(false);
      setNotice({ kind: "info", cardId: card.id, text: "Карточка «" + card.name + "» (" + card.slug + ") создана без доступа. Запишите полученную оплату и вернитесь к приглашению." });
      await load();
      return true;
    } catch (e) {
      if (alive.current) setNotice({ kind: "crit", text: failure(e) });
      return false;
    }
  }

  async function create(v: InviteFormValues, prepared?: string): Promise<boolean> {
    const body = inviteInput(v, data?.plans ?? []);
    if (typeof body === "string") {
      setFormError(body);
      return false;
    }
    setBusy(true);
    setFormError(null);
    setNotice(null);
    try {
      const inv = await api.createClientInvite(prepared ? { ...body, prepared_client_id: prepared } : body);
      if (!alive.current) return false;
      setReauth(false);
      setOpen(false);
      setNotice({ kind: inv.mail_status === "accepted" ? "info" : "warn", text: `Приглашение для ${inv.email} создано. ${mailText(inv.mail_status)}`, copy: inv.mail_status === "accepted" ? undefined : inv });
      void load();
      return true;
    } catch (e) {
      if (alive.current) setFormError(failure(e));
      return false;
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function resend(inv: ClientInvite) {
    setBusyId(inv.id);
    setNotice(null);
    try {
      const next = await api.resendClientInvite(inv.id);
      if (!alive.current) return;
      setReauth(false);
      setNotice({ kind: next.mail_status === "accepted" ? "info" : "warn", text: `${inv.email}: ${mailText(next.mail_status, next.status === "expired")}`, copy: next.mail_status === "accepted" || next.status === "expired" ? undefined : next });
      void load();
    } catch (e) {
      if (alive.current) {
        setNotice({ kind: "crit", text: failure(e) });
        void load();
      }
    } finally {
      if (alive.current) setBusyId(null);
    }
  }

  async function cancel(inv: ClientInvite) {
    setBusyId(inv.id);
    setNotice(null);
    try {
      await api.cancelClientInvite(inv.id);
      if (!alive.current) return;
      setReauth(false);
      toast("Приглашение отменено");
      void load();
    } catch (e) {
      if (alive.current) {
        setNotice({ kind: "crit", text: failure(e) });
        void load();
      }
    } finally {
      if (alive.current) setBusyId(null);
    }
  }

  const { open: pending, registered } = splitInvites(data?.items ?? []);
  // Приглашение, с которым нужно что-то сделать, видно сразу: письмо не ушло, срок истек или нет связи с оплатой.
  const pendingOpen = showPending ?? pending.some((i) => i.needs_payment_link || i.status !== "invited" || i.mail_status !== "accepted");
  return (
    <section className="stack" aria-label="Приглашения клиентов">
      {data?.paid_only && !data.can_set_plan && <p>Приглашение после оплаты выдает администратор с доступом к клиентам и тарифам.</p>}
      {data?.paid_only && data.can_set_plan && data.signup_closed && <p>Сейчас приглашения выдает только суперадмин.</p>}
      {data?.paid_only && data.can_set_plan && !data.signup_closed && <PrepareForm data={data} onSave={prepare} />}
      {data?.paid_only && data.can_set_plan && !!data.prepared?.length && <section aria-label="Подготовленные карточки">
        <h3>Подготовлено, клиент еще не вошел</h3>
        <ul>{data.prepared.map((card) => <li key={card.id}>{card.name} · {card.slug}</li>)}</ul>
      </section>}
      <div className="row">
        {!open && (!data?.paid_only || (data.can_set_plan && !data.signup_closed)) && (
          <button className="btn" disabled={!data} onClick={() => { setOpen(true); setFormError(null); setNotice(null); }}>
            Пригласить без сайта
          </button>
        )}
        {pending.length > 0 && (
          <button className="btn ghost sm" aria-expanded={pendingOpen} onClick={() => setShowPending(!pendingOpen)}>
            {pendingOpen ? "Скрыть приглашения" : `Приглашения без регистрации: ${pending.length}`}
          </button>
        )}
        {registered.length > 0 && (
          <button className="btn ghost sm" aria-expanded={showRegistered} onClick={() => setShowRegistered((x) => !x)}>
            {showRegistered ? "Скрыть зарегистрированных по приглашению" : `Зарегистрированы по приглашению: ${registered.length}`}
          </button>
        )}
      </div>
      {loadError && (
        <Banner kind="warn">
          {`Приглашения не загрузились: ${loadError}`}{" "}
          <button className="btn ghost sm" onClick={() => void load()}>Повторить</button>
        </Banner>
      )}
      {reauth && <TotpReauth text={REAUTH_TEXT} hint={REAUTH_HINT} offText={REAUTH_OFF} onDone={() => setReauth(false)} />}
      {notice && (
        <Banner kind={notice.kind}>
          {notice.text}
          {notice.cardId && (finance
            ? <div className="row"><a className="btn sm" href={`/admin/finance/payments/${encodeURIComponent(notice.cardId)}?from=invite`}>Внести оплату</a></div>
            : " Оплату отметит сотрудник с доступом к финансам.")}
          {notice.copy && (
            <div className="row" style={{ marginTop: 8 }}>
              <button className="btn sm" onClick={() => void copy(inviteCopyText(notice.copy!))}>Скопировать текст приглашения</button>
            </div>
          )}
        </Banner>
      )}
      {open && data && (!data.paid_only || (data.can_set_plan && !data.signup_closed)) && <InviteForm data={data} busy={busy} error={formError} onSubmit={create} onCancel={() => setOpen(false)} />}
      {pending.length > 0 && pendingOpen && (
        <>
          <h2>Приглашения</h2>
          <InviteTable items={pending} busyId={busyId} onResend={(i) => void resend(i)} onCancel={(i) => void cancel(i)} />
        </>
      )}
      {registered.length > 0 && showRegistered && <InviteTable items={registered} busyId={busyId} onResend={() => {}} onCancel={() => {}} />}
    </section>
  );
}
