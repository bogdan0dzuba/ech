import { useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import { AWAITS_ARTICLE, awaitsText } from "../screens/packageText";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { aiKeyErrorText, isReauth } from "./aiKeysModel";
import { todayMsk } from "./ServicePackage";
import { TotpReauth } from "./Totp";

const SERVICE_ERRORS: Record<string, string> = {
  payment_required: "Для публикации нужна подтвержденная оплата за текущий период.",
  paid_package_required: "Нужен действующий платный тариф, у внутреннего проекта бесплатный.",
  service_hold: "Обслуживание приостановлено. Сначала возобновите его.",
  site_not_found: "Сайт у этого клиента не подключен.",
  publishing_paused: "Публикации стоят на паузе. Сначала снимите паузу.",
  package_exhausted: "Все статьи пакета опубликованы.",
  monthly_limit: "Лимит этого месяца исчерпан. Выпуск продолжится в следующем месяце пакета.",
  package_ended: "Срок тарифа закончился. Назначьте действующий пакет.",
  site_changed: "Адрес сайта изменился. Проверьте адрес, затем выключите и снова включите автопубликацию.",
  package_changed: "Тариф уже изменен другим сотрудником. Обновите карточку.",
  assignment_changed: "Тариф уже изменен другим сотрудником. Обновите карточку.",
  package_unchanged: "Этот тариф уже назначен.",
  bad_start_replace: "При замене выберите дату от начала текущего пакета до сегодняшнего дня.",
  carry_too_large: "Остаток слишком велик для переноса. Обратитесь к владельцу.",
  bad_start: "Проверьте дату начала тарифа.",
  plan_not_found: "Тариф не найден. Обновите список.",
  plan_inactive: "Тариф в архиве. Выберите действующий тариф.",
  internal_free_only: "Для внутреннего проекта доступен только бесплатный тариф.",
  not_found: "Клиент не найден. Вернитесь к списку клиентов.",
  client_decides: "Клиент вошел в кабинет: включить автопубликацию может только он, в «Статьях».",
  service_ineligible: "Условия публикации изменились. Обновите карточку.",
};

export function serviceErrorText(e: unknown): string {
  return e instanceof ApiRequestError && SERVICE_ERRORS[e.code] ? SERVICE_ERRORS[e.code] : aiKeyErrorText(e);
}

/** Тариф клиента и автоматический выпуск статей на его сайт: включен по умолчанию, сотрудник может выключить. */
export default function ServiceActivationPanel({ clientId, name, onClose }: { clientId: string; name: string; onClose: () => void }) {
  const api = useApi();
  const q = useAsync(async () => {
    const [tariff, activation] = await Promise.all([api.getServicePackage(clientId), api.getServiceActivation(clientId)]);
    return { tariff, activation };
  }, [api, clientId]);
  const [siteId, setSiteId] = useState("");
  const [planId, setPlanId] = useState("");
  const [start, setStart] = useState(todayMsk());
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [reauth, setReauth] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  async function run(fn: () => Promise<unknown>, message: string) {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      await fn();
      setDone(message);
      setConfirm(false);
      setPlanId("");
      setSiteId("");
      q.retry();
    } catch (e) {
      if (isReauth(e)) setReauth(true);
      else setError(serviceErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем обслуживание клиента" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить обслуживание" hint={serviceErrorText(q.error)} onRetry={q.retry} />;
  const { tariff, activation } = q.data;
  const pkg = tariff.package;
  const plans = tariff.plans.filter((p) => p.active);
  const selectedPlan = plans.find((p) => p.id === planId);
  const selectedSite = siteId || activation.site_id || (activation.sites.length === 1 ? activation.sites[0].id : "");
  const selectedSiteInfo = activation.sites.find((s) => s.id === selectedSite);
  const validSite = !!selectedSiteInfo;

  function assign() {
    if (!selectedPlan || !start) return;
    if (pkg && !confirm) return setConfirm(true);
    void run(() => api.setServicePackage(clientId, { expected_package_id: pkg?.id ?? null, plan_id: selectedPlan.id, started_on: start, carry_over: true }), "Тариф назначен.");
  }

  return (
    <section className="card stack" aria-labelledby="service-activation-title">
      <div className="panel-title">
        <h2 id="service-activation-title">Обслуживание: {name}</h2>
        <Badge tone={activation.enabled ? "ok" : "warn"}>{activation.enabled ? (activation.eligible ? "Автопубликация включена" : "Автопубликация ждет условий") : "Автопубликация выключена"}</Badge>
        <button className="btn ghost sm" onClick={onClose}>Закрыть</button>
      </div>
      {error && <Banner kind="crit">{error} <button className="btn ghost sm" disabled={busy} onClick={() => { setError(null); setConfirm(false); setPlanId(""); setSiteId(""); q.retry(); }}>Обновить данные</button></Banner>}
      {done && <Banner kind="info">{done}</Banner>}
      {reauth && <TotpReauth onDone={() => { setReauth(false); setError(null); }} />}
      {activation.sites.length === 1 && <p className="small">Сайт клиента: {activation.sites[0].url}</p>}
      <div className="stack">
        <h3>Тариф</h3>
        {pkg ? (
          <p className="small">{pkg.title} · {pkg.kind === "paid" ? "Платный" : pkg.kind === "trial" ? "Пробный" : "Бесплатный"}. {pkg.awaits_first_article ? awaitsText(pkg.started_on) : `С ${fmtDate(pkg.started_on)}${pkg.ends_on ? ` по ${fmtDate(pkg.ends_on)}` : ""}.`}</p>
        ) : <p className="small muted">Тариф не назначен.</p>}
        <label htmlFor="service-plan">Тариф</label>
        <select id="service-plan" value={planId} disabled={busy} onChange={(e) => { setPlanId(e.target.value); setConfirm(false); }}>
          <option value="">Выберите тариф</option>
          {plans.map((p) => <option key={p.id} value={p.id}>{p.title} · {p.articles_per_month} статей в месяц · {p.term_months} мес.</option>)}
        </select>
        {tariff.starts_with_article ? <p className="small muted">{AWAITS_ARTICLE}</p> : (
          <>
            <label htmlFor="service-start">Дата начала</label>
            <input id="service-start" type="date" value={start} disabled={busy} onChange={(e) => { setStart(e.target.value); setConfirm(false); }} />
          </>
        )}
        {pkg && !pkg.awaits_first_article && <p className="small muted">При замене остаток оплаченных статей сохранится.</p>}
        {confirm && <Banner kind="warn">Текущий пакет будет заменен. Подтвердите замену.</Banner>}
        <div className="row">
          <button className="btn primary sm" disabled={busy || !selectedPlan || !start} onClick={assign}>{confirm ? "Да, заменить тариф" : "Назначить тариф"}</button>
          {confirm && <button className="btn ghost sm" onClick={() => setConfirm(false)}>Отмена</button>}
        </div>
      </div>
      <div className="stack">
        <h3>Ежедневная публикация</h3>
        {activation.sites.length === 0 ? <p className="small muted">У клиента нет доступных сайтов.</p> : activation.sites.length === 1 ? null : (
          <>
            <label htmlFor="service-site">Сайт клиента</label>
            <select id="service-site" value={selectedSite} disabled={busy || activation.enabled} onChange={(e) => { setSiteId(e.target.value); setConfirm(false); }}>
              <option value="">Выберите сайт</option>
              {activation.sites.map((s) => <option key={s.id} value={s.id}>{s.url}</option>)}
            </select>
          </>
        )}
        <p className="small muted">До одной готовой статьи в сутки без согласования с клиентом. Включается сама, когда есть действующий тариф, оплата и сайт. Выключенная вручную обратно сама не включается. После окончания срока выйдет только остаток полностью оплаченного пакета.</p>
        {activation.client_decides && <p className="small">Статьи согласует клиент. Включить автопубликацию может только он, в «Статьях» своего кабинета.</p>}
        {!activation.enabled && activation.site_changed && <p className="small">{activation.client_decides ? "Адрес сайта изменился. Проверьте и подтвердите его: до этого клиент не сможет включить автопубликацию." : "Адрес сайта изменился. Проверьте адрес и включите автопубликацию."}</p>}
        {activation.earlier_client && !activation.site_changed && !activation.client_decides && <p className="small">Сайт переехал на новый адрес, а в прежнем проекте статьи согласовал клиент. Включить автопубликацию может он в «Статьях» или вы по его просьбе.</p>}
        {activation.confirm_address && <p className="small">Адрес сайта изменился. Проверьте и подтвердите его, не выключая автопубликацию: выключенную сможет включить только клиент.</p>}
        {!activation.eligible && activation.reason && !activation.confirm_address && <p className="small">{SERVICE_ERRORS[activation.reason] ?? "Условия публикации не выполнены. Обновите карточку."}</p>}
        {(activation.confirm_address || (activation.client_decides && activation.site_changed)) && selectedSiteInfo && pkg && (
          <button className="btn sm" disabled={busy} onClick={() => void run(() => api.setServiceActivation(clientId, { site_id: selectedSite, site_url: selectedSiteInfo.url, package_id: pkg.id, enabled: activation.enabled }), "Адрес подтвержден.")}>Подтвердить адрес сайта</button>
        )}
        {activation.enabled ? activation.site_id && activation.package_id && (
          <button className="btn danger sm" disabled={busy} onClick={() => void run(() => api.setServiceActivation(clientId, { site_id: activation.site_id!, site_url: activation.sites.find((s) => s.id === activation.site_id)?.url ?? "", package_id: activation.package_id!, enabled: false }), "Автопубликация выключена.")}>Выключить автопубликацию</button>
        ) : !activation.client_decides && (
          <button className="btn primary sm" disabled={busy || !validSite || !pkg?.id || !activation.eligible} onClick={() => pkg?.id && void run(() => api.setServiceActivation(clientId, { site_id: selectedSite, site_url: selectedSiteInfo!.url, package_id: pkg.id!, enabled: true }), "Автопубликация включена.")}>Включить автопубликацию</button>
        )}
      </div>
    </section>
  );
}
