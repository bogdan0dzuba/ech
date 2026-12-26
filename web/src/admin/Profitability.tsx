import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import { Banner, EmptyState, ErrorState, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { isAdminOnly, isReauth, isSectionClosed } from "./aiKeysModel";
import { monthFrom } from "./ledgerModel";
import { fmtDay, fmtMoney, parseRubles, paymentErrorText } from "./paymentsModel";
import type { CostEntry, CostInput, CostKind, ProfitabilityReport, ProfitOrganization, ProfitSite } from "./profitabilityTypes";
import { todayMsk } from "./ServicePackage";
import { ActionError } from "./Totp";
import { REAUTH_TEXT } from "./totpModel";

const kinds: Record<CostKind, string> = {
  generation: "Модель · генерация статей", revision: "Модель · доработка", planning: "Модель · планирование",
  work: "Другие работы", acquisition: "Привлечение клиента", claude: "Общая подписка Claude",
};
const state: Record<CostEntry["state"], string> = {
  document: "По документу", matched: "Сверено с выпиской", void: "Аннулировано",
  conflict: "Расхождение с выпиской, исключено", probe: "Подтвержденный замер",
};
/** Почему начисления нет или откуда оно. */
export const ACCRUAL_REASON: Record<ProfitSite["accrual_state"], string> = {
  changed: "Менялись условия или неполна история статуса", paused: "Обслуживание остановлено",
  internal: "Внутренний проект", no_package: "Нет действующего пакета",
  unissued: "Доступ к новому домену не выдан",
  free: "Бесплатный или пробный пакет", price_missing: "Не задана цена", estimated: "Оценка по дням тарифа",
};
const money = (value: number | null) => value === null || !Number.isSafeInteger(value) ? "нет данных" : fmtMoney(value, "RUB");
const siteLabel = (s: ProfitSite) => s.site_url ? s.name + " · " + s.site_url.replace(/^https?:\/\//, "") : s.name;

function errorText(error: unknown) {
  if (isReauth(error)) return REAUTH_TEXT;
  if (error instanceof ApiRequestError) {
    switch (error.code) {
      case "duplicate_cost": return "Этот номер документа или операция выписки уже использованы. Проверьте журнал.";
      case "cost_link_required": return "За эту дату уже внесен расход на ту же сумму. Обновите журнал и свяжите его с операцией выписки.";
      case "invalid_operation_key": return "Проверьте номер операции поставщика.";
      case "cost_mismatch": return "Операция выписки не соответствует проекту, дате или сумме. Обновите журнал.";
      case "cost_voided": return "Запись уже аннулирована. Обновите журнал.";
      case "invalid_model": return "Укажите поставщика и модель без пробелов.";
      case "invalid_month": return "Выберите прошедший или текущий месяц.";
      case "invalid_cost_date": return "Дата расхода должна быть не позже сегодняшнего дня.";
    }
  }
  return paymentErrorText(error);
}

const separateReason = {
  changed: "Привязка менялась или действовала часть периода",
  missing: "Нет подтвержденной организации",
  internal: "Внутренний проект",
};

function AmountsTable({ report, rows, companies = false }: {
  report: ProfitabilityReport; rows: (ProfitSite | ProfitOrganization)[]; companies?: boolean;
}) {
  const scenario = report.by_articles;
  const title = companies ? "Организация" : "Сайт";
  const labels = new Map((report.organizations ?? []).map((g) => [g.id, g.label]));
  const sites = new Map(report.sites.map((s) => [s.id, siteLabel(s)]));
  return (
    <div className="table-wrap cards-sm">
      <table className="t t-cards" aria-label={companies ? "По организациям" : "По сайтам"}>
        <thead><tr>
          <th>{title}</th><th>Заработали</th><th>Потратили</th><th>Прибыль</th>
          {scenario && <><th>Доля подписки</th><th>До налогов по сценарию</th></>}
        </tr></thead>
        <tbody>
          {rows.map((s) => (
            <tr key={s.id}>
              <td className="card-title" data-label={title}>
                {"site_ids" in s ? <>
                  <strong>{s.label}</strong>
                  <details>
                    <summary>Сайтов в расчете — {s.site_ids.length}</summary>
                    <ul>{s.site_ids.map((id) => <li key={id}>{sites.get(id)}</li>)}</ul>
                  </details>
                </> : <>
                  <strong>{siteLabel(s)}</strong>
                  {s.accrued_minor === null && <div className="xs muted">{ACCRUAL_REASON[s.accrual_state]}</div>}
                </>}
                <details className="xs muted">
                  <summary>Из чего сложилось</summary>
                  {!("site_ids" in s) && <div>{ACCRUAL_REASON[s.accrual_state]}</div>}
                  {!("site_ids" in s) && s.organization_state !== "internal" &&
                    <div>{s.organization_state === "linked" ? labels.get(s.organization_id ?? "") : separateReason[s.organization_state]}</div>}
                  <div>Подготовлено статей: {s.articles}</div>
                  <div>Покрыто оплатой: {money(s.covered_minor)}</div>
                  <div>Отмечено оплат: {money(s.marked_minor)}</div>
                  <div>Затраты на модели: {money(s.models_minor)}</div>
                </details>
              </td>
              <td data-label="Заработали">
                {money(s.accrued_minor)}
              </td>
              <td data-label="Потратили">
                {money(s.direct_minor)}
                {s.unknown_probes > 0 && <div className="xs crit">Замеров без точной цены — {s.unknown_probes}</div>}
                {s.conflict && <div className="xs crit">Нужна сверка с выпиской</div>}
              </td>
              <td data-label="Прибыль">
                {money(s.margin_minor)}
                {s.margin_minor !== null && s.accrued_minor !== null && s.accrued_minor > 0 &&
                  <div className="xs muted">{(s.margin_minor / s.accrued_minor).toLocaleString("ru-RU", { style: "percent", maximumFractionDigits: 1 })}</div>}
              </td>
              {scenario && <>
                <td data-label="Доля подписки">{money(s.share_minor)}</td>
                <td data-label="До налогов по сценарию">{money(s.result_minor)}</td>
              </>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Breakdown({ report, grouped }: { report: ProfitabilityReport; grouped: boolean }) {
  if (!report.sites.length) return <EmptyState title="Нет проектов" />;
  if (!grouped) return <AmountsTable report={report} rows={report.sites} />;
  const organizations = report.organizations ?? [];
  const separate = report.sites.filter((s) => !s.organization_id);
  return (
    <section className="stack" aria-label="Состав организаций за период">
      <p className="muted">Учитываем сайты, которые с начала месяца оставались в одной организации.
        {report.today.startsWith(report.month)
          ? " Состав проверен на " + new Date(report.grouping_until).toLocaleString("ru-RU", { timeZone: "Europe/Moscow" }) + " по Москве."
          : " Состав проверен за весь месяц."} Каждая сумма показана только при наличии данных по всем сайтам группы.</p>
      {organizations.length > 0
        ? <AmountsTable report={report} rows={organizations} companies />
        : <EmptyState title="Нет организаций с подтвержденным составом за весь период" />}
      {separate.length > 0 && <>
        <h3>Сайты вне группировки — {separate.length}</h3>
        <AmountsTable report={report} rows={separate} />
      </>}
    </section>
  );
}

type Saving = {
  busy: boolean;
  save: (task: () => Promise<unknown>, onConflict?: (code: string) => boolean | Promise<boolean>) => void;
};

function RecordForm({ report, busy, save, close }: Saving & { report: ProfitabilityReport; close: () => void }) {
  const api = useApi();
  const [kind, setKind] = useState<CostKind>("work");
  const [site, setSite] = useState("");
  const [tx, setTx] = useState("");
  const [day, setDay] = useState(report.through);
  const [amount, setAmount] = useState("");
  const [key, setKey] = useState("");
  const [model, setModel] = useState("");
  const [input, setInput] = useState("");
  const [output, setOutput] = useState("");
  const [similar, setSimilar] = useState(false);
  const [existingId, setExistingId] = useState("");
  const [latest, setLatest] = useState<ProfitabilityReport | null>(null);
  const shared = kind === "claude";
  const usage = ["planning", "generation", "revision"].includes(kind);
  const client = shared ? null : site;
  const options = report.transactions.filter((t) => !t.client_id || t.client_id === client);
  const bank = options.find((t) => t.id === tx);
  const matches = bank ? (latest ?? report).entries.filter((e) => e.id && e.state === "document" &&
    e.client_id === client && e.occurred_on === bank.occurred_on && e.amount_minor === bank.amount_minor) : [];
  const bankUnavailable = !!bank && !!latest && !latest.transactions.some((t) => t.id === bank.id &&
    (!t.client_id || t.client_id === client) && t.occurred_on === bank.occurred_on && t.amount_minor === bank.amount_minor);
  const selectedCost = matches.find((e) => e.id === existingId)?.id;
  const linking = matches.length > 0;
  const creating = !bankUnavailable && !linking;
  const minor = bank?.amount_minor ?? parseRubles(amount);
  const validTokens = (v: string) => !v || (/^[0-9]+$/.test(v) && Number(v) <= 2147483647);
  const valid = (shared || site) && minor && minor <= 1e12 && /^[a-zA-Z0-9][a-zA-Z0-9._:/-]{3,119}$/.test(key) &&
    (bank || (day >= report.month + "-01" && day <= report.through)) &&
    (!usage || (/^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,79}$/.test(model) && validTokens(input) && validTokens(output)));
  function submit() {
    if (busy || bankUnavailable) return;
    if (bank && linking) {
      if (selectedCost) {
        save(() => api.recordSiteCost({ existing_cost_id: selectedCost, fin_transaction_id: bank.id }));
      }
      return;
    }
    if (!valid || !minor) return;
    const body: CostInput = {
      kind, client_id: client, operation_key: key, occurred_on: bank?.occurred_on ?? day, amount_minor: minor,
      fin_transaction_id: bank?.id ?? null, model_name: usage ? model : null,
      tokens_in: usage && input ? Number(input) : null, tokens_out: usage && output ? Number(output) : null,
      ...(similar ? { confirm_similar: true } : {}),
    };
    setSimilar(false);
    save(() => api.recordSiteCost(body), async (code) => {
      if (code === "similar_cost") {
        setSimilar(true);
        return true;
      }
      if (code === "cost_link_required") {
        setLatest(await api.getProfitability(report.month, report.by_articles));
        setExistingId("");
        return true;
      }
      return false;
    });
  }
  function chooseBank(id: string) {
    setTx(id);
    setLatest(null);
    setExistingId("");
  }
  return (
    <div className="card stack">
      <h3>Подтвержденный расход</h3>
      <p className="muted">Укажите фактическую сумму из документа. Замеры нейросетей уже загружаются из журнала попыток. Вызовы, входящие в подписку, отдельно не вносите.</p>
      <fieldset className="kpis" disabled={busy} onChangeCapture={() => setSimilar(false)}
        style={{ margin: 0, border: 0, padding: 0, minWidth: 0 }}>
        <label className="field">Назначение
          <select className="input" value={kind} onChange={(e) => { setKind(e.target.value as CostKind); chooseBank(""); }}>
            {Object.entries(kinds).map(([v, title]) => <option value={v} key={v}>{title}</option>)}
          </select>
        </label>
        {!shared && <label className="field">Проект
          <select className="input" value={site} onChange={(e) => { setSite(e.target.value); chooseBank(""); }}>
            <option value="">Выберите проект</option>
            {report.sites.map((s) => <option value={s.id} key={s.id}>{siteLabel(s)}</option>)}
          </select>
        </label>}
        <label className="field">Операция для сверки
          <select className="input" value={tx} onChange={(e) => chooseBank(e.target.value)}>
            <option value="">Только документ</option>
            {options.map((t) => <option value={t.id} key={t.id}>{fmtDay(t.occurred_on)} · {money(t.amount_minor)} · {t.id.slice(0, 8)}</option>)}
          </select>
        </label>
        {!bank && <>
          <label className="field">Дата расхода
            <input className="input" type="date" min={report.month + "-01"} max={report.through} value={day} onChange={(e) => setDay(e.target.value)} />
          </label>
          <label className="field">Сумма в рублях
            <input className="input" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} />
          </label>
        </>}
        {!bankUnavailable && linking && <label className="field">Расход для связи с выпиской
          <select className="input" value={existingId} onChange={(e) => setExistingId(e.target.value)}>
            <option value="">Выберите запись</option>
            {matches.map((e) => <option key={e.id} value={e.id ?? ""}>
              {e.kind === "probe" ? "Замер нейросети" : kinds[e.kind]}
              {e.model_name ? ` · ${e.model_name}` : ""} · Запись {e.id?.slice(0, 8)}
            </option>)}
          </select>
        </label>}
        {creating && <label className="field">Номер операции поставщика
          <input className="input" value={key} maxLength={120} onChange={(e) => setKey(e.target.value.trim())} />
        </label>}
        {creating && usage && <>
          <label className="field">Поставщик и модель
            <input className="input" value={model} placeholder="поставщик/модель латиницей" maxLength={80} onChange={(e) => setModel(e.target.value)} />
          </label>
          <label className="field">Входных токенов, если известно
            <input className="input" inputMode="numeric" value={input} onChange={(e) => setInput(e.target.value)} />
          </label>
          <label className="field">Выходных токенов, если известно
            <input className="input" inputMode="numeric" value={output} onChange={(e) => setOutput(e.target.value)} />
          </label>
        </>}
      </fieldset>
      {bankUnavailable ? <Banner kind="warn">Операция выписки изменилась или уже связана. Обновите журнал или выберите другую операцию.</Banner>
        : linking ? <Banner kind="warn">За эту дату уже внесен расход на ту же сумму. Сверьте документ и выберите существующую запись. Сумма расходов останется прежней.</Banner>
        : <>
          <p className="xs muted">Для номера используйте от 4 до 120 символов латиницей, цифры и знаки . _ : / -. Не вводите контакты или ключи доступа. Сохраняется только контрольная сумма номера.</p>
          <p className="xs muted">Чтобы исправить ошибку, аннулируйте прежнюю запись и внесите исправленную с новым уникальным номером. Прежний номер остается занятым.</p>
        </>}
      {similar && !linking && !bankUnavailable && (
        <Banner kind="warn">
          Возможный повтор. {shared ? "В общих расходах" : "У этого проекта"} уже есть расход на {money(minor)}.
          {bank ? " Проверьте документы за три дня до и после списания." : " Проверьте эту дату и списания за три дня до и после нее."}
          Если даты различаются, связать записи нельзя. Подтвердите только отдельный расход.
        </Banner>
      )}
      <div className="row">
        <button className="btn primary"
          disabled={busy || bankUnavailable || (linking ? !selectedCost : !valid)} onClick={submit}>
          {linking ? "Связать с выпиской" : similar ? "Подтвердить отдельный расход" : "Записать расход"}
        </button>
        <button className="btn" disabled={busy} onClick={close}>Отмена</button>
      </div>
    </div>
  );
}

function Journal({ report, reload }: { report: ProfitabilityReport; reload: () => void }) {
  const api = useApi();
  const [adding, setAdding] = useState(false);
  const [pending, setPending] = useState<string | null>(null);
  const [matching, setMatching] = useState<string | null>(null);
  const [tx, setTx] = useState("");
  const [site, setSite] = useState("");
  const [model, setModel] = useState("");
  const [busy, setBusy] = useState(false);
  const [page, setPage] = useState(0);
  const size = 50;
  function resetPage(index = 0) {
    setPending(null);
    setMatching(null);
    setTx("");
    setPage(index);
  }
  const [error, setError] = useState<string | null>(null);
  const sites = new Map(report.sites.map((s) => [s.id, siteLabel(s)]));
  const models = Array.from(new Set(report.entries.flatMap((e) => e.model_name ? [e.model_name] : []))).sort();
  const filtered = report.entries.filter((e) => (!site || e.client_id === site) && (!model || e.model_name === model));
  const entries = filtered.slice(page * size, (page + 1) * size);
  async function save(task: () => Promise<unknown>, onConflict?: (code: string) => boolean | Promise<boolean>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await task();
      reload();
    } catch (e) {
      if (isSectionClosed(e) || isAdminOnly(e)) reload();
      else if (onConflict && e instanceof ApiRequestError && e.status === 409) {
        try {
          if (!await onConflict(e.code)) setError(errorText(e));
        } catch (refreshError) {
          if (isSectionClosed(refreshError) || isAdminOnly(refreshError)) reload();
          else setError(errorText(e));
        }
      } else setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="stack" aria-label="Журнал затрат">
      <div className="row">
        <h2>Расходы</h2>
        {!adding && <button className="btn primary" disabled={busy} onClick={() => { setAdding(true); setPending(null); setMatching(null); setError(null); }}>Внести расход</button>}
      </div>
      {adding && <RecordForm report={report} busy={busy} save={save} close={() => { setAdding(false); setError(null); }} />}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      {report.entries.length > 0 && <div className="fin-line">
        <select className="input" aria-label="Фильтр по сайту" value={site} onChange={(e) => { setSite(e.target.value); resetPage(); }}>
          <option value="">Все сайты</option>
          {Array.from(sites, ([id, title]) => <option value={id} key={id}>{title}</option>)}
        </select>
        <select className="input" aria-label="Фильтр по модели" value={model} onChange={(e) => { setModel(e.target.value); resetPage(); }}>
          <option value="">Все модели</option>
          {models.map((m) => <option key={m} value={m}>{m}</option>)}
        </select>
      </div>}
      {!entries.length ? <p className="muted">За этот месяц расходов не внесено.</p> : (
        <div className="table-wrap cards-sm">
          <table className="t t-cards">
            <thead><tr><th>Дата</th><th>Сайт</th><th>Назначение</th><th>Затраты</th><th>Источник</th><th>Действие</th></tr></thead>
            <tbody>{entries.map((e, i) => {
              const id = e.id;
              const candidates = e.state === "document" ? report.transactions.filter((t) =>
                t.amount_minor === e.amount_minor && t.occurred_on === e.occurred_on &&
                (!t.client_id || t.client_id === e.client_id)) : [];
              return (
                <tr key={id ?? "probe-" + i}>
                  <td className="card-title" data-label="Дата">{fmtDay(e.occurred_on)}</td>
                  <td data-label="Сайт">{e.client_id ? sites.get(e.client_id) : "Общий расход"}</td>
                  <td data-label="Назначение">
                    {e.kind === "probe" ? "Замер нейросети" : kinds[e.kind]}
                    {e.model_name && <div className="xs muted">{e.model_name}</div>}
                    {(e.tokens_in !== null || e.tokens_out !== null) && <div className="xs muted">Токены на входе и выходе — {e.tokens_in ?? "?"} / {e.tokens_out ?? "?"}</div>}
                  </td>
                  <td data-label="Затраты">{money(e.amount_minor)}</td>
                  <td data-label="Источник">
                    {state[e.state]}
                    {id && <div className="xs muted">Запись {id.slice(0, 8)}</div>}
                  </td>
                  <td data-label="Действие">
                    {id && candidates.length > 0 && (matching === id ? (
                      <div className="stack">
                        <select className="input" aria-label="Совпадающая операция" value={tx} onChange={(ev) => setTx(ev.target.value)}>
                          <option value="">Выберите операцию</option>
                          {candidates.map((t) => <option key={t.id} value={t.id}>{fmtDay(t.occurred_on)} · {money(t.amount_minor)} · {t.id.slice(0, 8)}</option>)}
                        </select>
                        <button className="btn sm" disabled={busy || !tx}
                          onClick={() => void save(() => api.recordSiteCost({ existing_cost_id: id, fin_transaction_id: tx }))}>
                          Подтвердить связь
                        </button>
                        <button className="btn sm" disabled={busy} onClick={() => setMatching(null)}>Отмена</button>
                      </div>
                    ) : <button className="btn sm" disabled={busy || adding || pending !== null}
                      onClick={() => { setMatching(id); setTx(""); setError(null); }}>Сверить</button>)}
                    {id && e.state !== "void" && matching === null && (pending === id ? (
                      <div className="row">
                        <span className="xs muted">Для исправленной записи потребуется новый номер операции.</span>
                        <button className="btn danger sm" disabled={busy} onClick={() => void save(() => api.voidSiteCost(id))}>Подтвердить аннулирование</button>
                        <button className="btn sm" disabled={busy} onClick={() => setPending(null)}>Отмена</button>
                      </div>
                    ) : <button className="btn sm" disabled={busy || adding} onClick={() => { setPending(id); setError(null); }}>Аннулировать</button>)}
                  </td>
                </tr>
              );
            })}</tbody>
          </table>
        </div>
      )}
      {filtered.length > size && <div className="row">
        <button className="btn sm" disabled={page === 0 || busy} onClick={() => resetPage(page - 1)}>Назад</button>
        <span className="muted">{page * size + 1}–{page * size + entries.length} из {filtered.length}</span>
        <button className="btn sm" disabled={(page + 1) * size >= filtered.length || busy} onClick={() => resetPage(page + 1)}>Дальше</button>
      </div>}
    </section>
  );
}

export default function Profitability() {
  const api = useApi();
  // с вкладки прибыли приходят с выбранным там месяцем; пусто: текущий, его назовет сервер
  const [month, setMonth] = useState(monthFrom(useSearchParams()[0], todayMsk().slice(0, 7)) ?? "");
  const [allocate, setAllocate] = useState(false);
  const [grouped, setGrouped] = useState(false);
  const q = useAsync(() => api.getProfitability(month, allocate), [api, month, allocate]);
  if (q.status === "loading") return <LoadingBlock label="Загружаем прибыльность" />;
  if (q.status === "error") {
    if (isAdminOnly(q.error)) return <AdminOnlyNotice />;
    if (isSectionClosed(q.error)) return <SectionClosedNotice />;
    if (q.error instanceof ApiRequestError && q.error.code === "not_found") return <EmptyState title="Нет данных для анализа прибыльности" />;
    return <ErrorState title="Не удалось загрузить прибыльность" hint={errorText(q.error)} onRetry={q.retry} />;
  }
  const d = q.data;
  if (!d) return <EmptyState title="Нет данных для анализа прибыльности" />;
  return (
    <div className="stack-lg">
      <PageHead title="Учет расходов" />
      <div className="fin-line">
        <input type="month" className="input" aria-label="Месяц" min="2020-01" max={d.today.slice(0, 7)} value={d.month}
          onChange={(e) => { if (e.target.validity.valid && e.target.value) setMonth(e.target.value); }} />
        <span className="small muted">Оценка до налогов по {fmtDay(d.through)}. Учтены только внесенные расходы, без них прибыль не считается.</span>
      </div>
      <Breakdown report={d} grouped={grouped} />
      <Journal report={d} reload={q.retry} />
      <details className="card" open={allocate || grouped || undefined}>
        <summary>Как считается и дополнительные расчеты</summary>
        <div className="stack" style={{ marginTop: 14 }}>
          <p>Прямые затраты за месяц: {money(d.direct_minor)}. Подписка Claude: {money(d.subscription_minor)}.</p>
          <label className="row"><input type="checkbox" checked={grouped} onChange={(e) => setGrouped(e.target.checked)} /> Сложить сайты по организациям</label>
          <label className="row"><input type="checkbox" checked={d.by_articles} onChange={(e) => setAllocate(e.target.checked)} /> Рассчитать долю подписки по подготовленным статьям</label>
          {d.by_articles && <p>{d.allocated_minor === null
            ? "Распределение недоступно. Проверьте запись подписки, сверку с выпиской и наличие статей."
            : "Распределено по сценарию: " + money(d.allocated_minor) + ". Журнал расходов и цены договоров не меняются."}</p>}
          <p>«Заработали» это стоимость дней работы по тарифу. День остановки исключаем, день возобновления учитываем по московскому времени. При замене договора в выбранном месяце начисления и прибыль не показываем. Покрытие учитывает только дни работы с оплатой, полученной к концу периода. Непокрытая сумма может еще не быть просрочена. Авансы отражаются один раз на дату отметки.</p>
          <p>«Прибыль» это заработанное за вычетом прямых затрат. В сценарии дополнительно вычитается доля подписки. Статьи считаются по дате подготовки в Москве, без снятых и отклоненных. Сценарий предполагает, что вся подписка использована для статей. Он меняется по мере их подготовки.</p>
          <p>История расходов может быть неполной: учитываем только внесенные документы и подтвержденные замеры. При спорных суммах или неполной истории договора прибыль не рассчитывается. Расходы по выписке используются только для сверки. Дополнительные возвраты, исторические паузы и изменение условий могут потребовать ручной проверки. Затраты без точной цены исключены из суммы.</p>
        </div>
      </details>
    </div>
  );
}
