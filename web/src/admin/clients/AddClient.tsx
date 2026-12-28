import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useApi } from "../../api/context";
import { emitProjectChanged } from "../../api/events";
import { ApiRequestError, type PackageKind } from "../../api/types";
import { useMe } from "../../auth/session";
import { canEditTariffs, canSetPlan, hasSection } from "../../roles";
import { watchMoves } from "../../screens/lastMove";
import { Banner, ErrorState, LoadingBlock, plural, toast } from "../../ui/kit";
import { useAlive } from "../../ui/useAlive";
import { isReauth } from "../aiKeysModel";
import { addedText, addErrorText, clientBody, expectedMinor, firstDraft, keepOpen, MAX_MONTHS, SALE_ERROR, saleOf, type ClientDraft } from "../clientAddModel";
import type { ClientForm } from "../clientAddTypes";
import { fmtDay, fmtMoney } from "../paymentsModel";
import { seesReceipts } from "../Receipts";
import { rub } from "../ServicePackage";
import { ActionError } from "../Totp";
import { REAUTH_TEXT } from "../totpModel";

/**
 * Одна форма нового клиента (Issue #1671): сайт, кто ведет, вход клиента, тариф и предоплата. Все записывается разом или не
 * записывается ничего. sale, receipt: форму открыли из заявки или из поступления.
 */
export default function AddClient({ sale, receipt, onClose }: { sale?: string; receipt?: string; onClose: () => void }) {
  const api = useApi(), me = useMe(), navigate = useNavigate(), alive = useAlive();
  const [form, setForm] = useState<ClientForm | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [draft, setDraft] = useState<ClientDraft | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [exists, setExists] = useState<string | null>(null);
  const [similar, setSimilar] = useState(false);
  const site = useRef<HTMLInputElement>(null);
  /** Адрес, о котором спросили последним: ответ о прежнем адресе не показываем. */
  const asked = useRef("");
  const check = useCallback(async (raw: string) => {
    const url = raw.trim();
    if (!url || asked.current === url) return;
    asked.current = url;
    // Это подсказка до отправки: не ответили, решит сама отправка
    const found = await api.findClientBySite(url).catch(() => null);
    if (alive.current && asked.current === url && found?.client_id) setExists(found.client_id);
  }, [api, alive]);

  const load = useCallback(async () => {
    try {
      const got = await api.getClientForm(sale);
      if (!alive.current) return;
      setForm(got);
      setDraft((d) => d ? keepOpen(d, got) : firstDraft(got, receipt));
      setFailed(null);
    } catch (e) {
      if (alive.current) setFailed(addErrorText(e));
    }
  }, [api, alive, sale, receipt]);
  useEffect(() => { void load(); }, [load]);
  // вернулись из соседней вкладки: там могли создать тариф или привязать платеж
  useEffect(() => {
    const back = () => { if (document.visibilityState === "visible") void load(); };
    document.addEventListener("visibilitychange", back);
    return () => document.removeEventListener("visibilitychange", back);
  }, [load]);
  const ready = !!form && !!draft;
  useEffect(() => {
    if (!ready) return;
    site.current?.focus();
    void check(site.current?.value ?? ""); // адрес мог прийти из заявки
  }, [ready, check]);

  if (!form || !draft) return failed ? <ErrorState title="Форма не загрузилась" hint={failed} onRetry={() => { setFailed(null); void load(); }} /> : <LoadingBlock rows={3} label="Загружаем форму" />;

  const set = (next: Partial<ClientDraft>) => {
    setError(null);
    if ("site" in next) {
      setExists(null);
      asked.current = "";
    }
    if (similar && ("site" in next || "lead" in next || "receipt" in next)) {
      setSimilar(false);
      next = { ...next, otherPayment: false };
    }
    setDraft({ ...draft, ...next });
  };
  const plan = form.plans?.find((p) => p.id === draft.plan);
  const paid = form.receipts?.find((r) => r.id === draft.receipt);
  const expected = expectedMinor(draft, form);
  const lead = saleOf(form);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy || !form || !draft) return;
    const body = clientBody(draft, form);
    if (typeof body === "string") return setError(body);
    setExists(null);
    asked.current = "";
    setError(null);
    setBusy(true);
    const movedTo = watchMoves();
    try {
      const added = await api.addClient(body);
      toast(addedText(added));
      if (movedTo() === null && alive.current) navigate(`/admin/clients/${encodeURIComponent(added.id)}`, { replace: true });
      emitProjectChanged(); // новый сайт мог достаться мне самому: список сайтов в шапке пора перечитать
    } catch (err) {
      if (!alive.current) return;
      const known = err instanceof ApiRequestError ? err : null;
      if (isReauth(err)) setError(REAUTH_TEXT);
      else if (known?.code === "client_exists") setExists(known.data.client_id ?? "");
      else {
        if (known?.code === "similar_project_payment") setSimilar(true);
        else setError(addErrorText(err));
        void check(draft.site); // отказали по другой причине, а сайт мог быть занят
        if (known) void load(); // отказ по устаревшим данным: заявка, тариф, платеж и люди нужны свежие
      }
      setBusy(false);
    }
  }

  return (
    <section className="card stack cl-add" aria-labelledby="ca-title">
      <h2 id="ca-title">Новый клиент</h2>
      {form.sale && "error" in form.sale && <Banner kind="warn">{SALE_ERROR[form.sale.error] ?? SALE_ERROR.not_found}</Banner>}
      {lead && <p className="hint">Из заявки {lead.host}. После добавления она свяжется с клиентом и перейдет в «Обработанные». Контакт из нее сам не переносится, впишите его.</p>}
      <form className="stack" aria-labelledby="ca-title" noValidate onSubmit={(e) => void submit(e)}>
        <div className="cl-add-grid">
          <div className="field">
            <label htmlFor="ca-site">Адрес сайта</label>
            <input id="ca-site" ref={site} className="input" inputMode="url" autoCapitalize="none" spellCheck={false} maxLength={300} placeholder="company.ru" disabled={busy} value={draft.site} onChange={(e) => set({ site: e.target.value })} onBlur={(e) => void check(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="ca-company">Компания (необязательно)</label>
            <input id="ca-company" className="input" maxLength={200} autoComplete="off" disabled={busy} value={draft.company} onChange={(e) => set({ company: e.target.value })} />
          </div>
          <div className="field">
            <label htmlFor="ca-lead">Кто ведет</label>
            <select id="ca-lead" className="input" disabled={busy} value={draft.lead} onChange={(e) => set({ lead: e.target.value })}>
              {!form.staff.some((s) => s.id === draft.lead) && <option value={draft.lead}>Выберите сотрудника</option>}
              {form.staff.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor="ca-email">Почта клиента (необязательно)</label>
            <input id="ca-email" className="input" type="email" maxLength={254} autoComplete="off" disabled={busy} value={draft.email} onChange={(e) => set({ email: e.target.value })} />
          </div>
        </div>
        {exists !== null && (
          <div role="status"><Banner kind="warn">Клиент с этим сайтом уже есть, второй раз добавлять не нужно. {canSetPlan(me) && (seesReceipts(me) ? "Тариф и оплату отметьте в его карточке. " : "Тариф назначьте в его карточке. ")}{exists && <Link className="btn sm" to={`/admin/clients/${encodeURIComponent(exists)}`}>Открыть карточку</Link>}</Banner></div>
        )}
        <label className="row cl-add-check"><input type="checkbox" checked={draft.invite} disabled={busy} onChange={(e) => set({ invite: e.target.checked })} /> Пригласить клиента в кабинет письмом</label>
        {draft.invite && form.signup_closed && <Banner kind="warn">Регистрация закрыта: новый адрес пригласит только суперадмин. Человеку, у которого уже есть аккаунт в Echo AI, вход откроется сразу.</Banner>}
        <details>
          <summary>Телефон, имя и кто привел клиента</summary>
          <div className="cl-add-grid">
            <div className="field">
              <label htmlFor="ca-name">Имя контактного лица</label>
              <input id="ca-name" className="input" maxLength={200} autoComplete="off" disabled={busy} value={draft.name} onChange={(e) => set({ name: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="ca-phone">Телефон</label>
              <input id="ca-phone" className="input" type="tel" maxLength={32} autoComplete="off" disabled={busy} value={draft.phone} onChange={(e) => set({ phone: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="ca-ref">Кто привел</label>
              <select id="ca-ref" className="input" disabled={busy} value={draft.referrer} onChange={(e) => set({ referrer: e.target.value })}>
                <option value="">Не указан</option>
                {draft.referrer && !form.staff.some((s) => s.id === draft.referrer) && <option value={draft.referrer}>Сотрудника нет в списке, выберите другого</option>}
                {form.staff.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
              </select>
            </div>
          </div>
        </details>

        {form.plans ? (
          <fieldset className="stack cl-add-part" disabled={busy}>
            <legend>Тариф и оплата</legend>
            <div className="cl-add-grid">
              <div className="field">
                <label htmlFor="ca-plan">Тариф</label>
                <select id="ca-plan" className="input" value={draft.plan} onChange={(e) => set({ plan: e.target.value })}>
                  <option value="">Назначить позже</option>
                  {draft.plan && !plan && <option value={draft.plan}>Тариф убрали, выберите другой</option>}
                  {form.plans.map((p) => <option key={p.id} value={p.id}>{p.title}, {rub(p.price_minor)}</option>)}
                </select>
                {plan && <span className="hint">{plural(plan.articles_per_month, "статья", "статьи", "статей")} в месяц, срок {plan.term_months} мес.</span>}
                {canEditTariffs(me) && <span className="small muted">Нет подходящего? <a href="/admin/finance/tariffs" target="_blank" rel="noopener">Создайте тариф</a> в новой вкладке, введенное здесь останется.</span>}
              </div>
              {draft.plan && (
                <div className="field">
                  <label htmlFor="ca-kind">Условия</label>
                  <select id="ca-kind" className="input" value={draft.kind} onChange={(e) => set({ kind: e.target.value as PackageKind })}>
                    <option value="paid">Платный</option>
                    <option value="trial">Пробный период</option>
                    <option value="free">Бесплатно</option>
                  </select>
                </div>
              )}
              {draft.plan && draft.kind === "paid" && (
                <div className="field">
                  <label htmlFor="ca-price">Своя цена в месяц, ₽</label>
                  <input id="ca-price" className="input" inputMode="decimal" placeholder={plan?.price_minor ? `по тарифу, ${rub(plan.price_minor)}` : "не задана"} value={draft.price} onChange={(e) => set({ price: e.target.value })} />
                </div>
              )}
              {draft.plan && draft.kind === "trial" && (
                <div className="field">
                  <label htmlFor="ca-days">Дней пробного периода</label>
                  <input id="ca-days" className="input" inputMode="numeric" maxLength={3} value={draft.trialDays} onChange={(e) => set({ trialDays: e.target.value })} />
                </div>
              )}
            </div>
            {form.receipts && (form.receipts.length > 0 || draft.receipt) && (
              <div className="cl-add-grid">
                <div className="field">
                  <label htmlFor="ca-receipt">Оплата от клиента</label>
                  <select id="ca-receipt" className="input" value={draft.receipt} onChange={(e) => set({ receipt: e.target.value })}>
                    <option value="">Без оплаты</option>
                    {draft.receipt && !paid && <option value={draft.receipt}>Платеж уже привязали или разметили</option>}
                    {form.receipts.map((r) => <option key={r.id} value={r.id}>{fmtDay(r.day)}, {fmtMoney(r.amount_minor, r.currency)}, {r.payer || "плательщик не указан"}</option>)}
                  </select>
                  {paid?.purpose && <span className="hint">{paid.purpose}</span>}
                </div>
                {draft.receipt && (
                  <div className="field">
                    <label htmlFor="ca-months">Оплачено месяцев</label>
                    <input id="ca-months" className="input" inputMode="numeric" maxLength={2} value={draft.months} onChange={(e) => set({ months: e.target.value })} aria-describedby="ca-months-h" />
                    <span id="ca-months-h" className="hint">От 1 до {MAX_MONTHS}. Срок начнется с первой публикации, предоплата его не запускает.</span>
                  </div>
                )}
              </div>
            )}
            {paid && paid.currency === "RUB" && expected !== null && expected !== paid.amount_minor && (
              <Banner kind="warn">По тарифу за этот срок {fmtMoney(expected, "RUB")}, а пришло {fmtMoney(paid.amount_minor, paid.currency)}. Проверьте число месяцев и цену.</Banner>
            )}
            {similar && (
              <Banner kind="warn">
                На другом сайте этого владельца уже отмечена такая сумма в тот же день.
                <label className="row"><input type="checkbox" checked={draft.otherPayment} onChange={(e) => set({ otherPayment: e.target.checked })} /> Это отдельный платеж</label>
              </Banner>
            )}
          </fieldset>
        ) : <p className="hint">Тариф назначит сотрудник, которому открыты тарифы.{receipt && " Платеж останется в «Поступлениях», привяжите его после этого."}</p>}
        {receipt && form.plans && !form.receipts && !hasSection(me, "receipts") && <p className="hint">Поступления вам не открыты: оплату отметит сотрудник, которому они открыты.</p>}

        <div className="row">
          <button type="submit" className="btn primary" disabled={busy || (similar && !draft.otherPayment)}>{busy ? "Добавляем…" : "Добавить клиента"}</button>
          <button type="button" className="btn ghost" disabled={busy} onClick={onClose}>Отмена</button>
        </div>
      </form>
      <ActionError error={error} onReauthDone={() => setError(null)} />
    </section>
  );
}
