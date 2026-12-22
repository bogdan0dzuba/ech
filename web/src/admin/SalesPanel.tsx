import { useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type AuditLead } from "../api/types";
import { Banner } from "../ui/kit";
import { fmtDateTime } from "./aiKeysModel";
import { leadErrorText } from "./leadsModel";
import Proposal, { type ProposalGuard } from "./Proposal";
import type { ActiveSales, SaleDetail, SaleEvent, SaleInput, SaleReason, SaleResult, SalesQuery } from "./salesTypes";

const RESULTS: Record<SaleResult, string> = {
  no_answer: "Не дозвонились", callback: "Просит перезвонить", interested: "Есть интерес",
  report_sent: "Отчет отправлен вручную", declined: "Отказ",
};
const REASONS: Record<SaleReason, string> = {
  budget: "Цена", timing: "Не подходит срок", no_need: "Нет потребности",
  other_supplier: "Выбран другой подрядчик", not_given: "Причину не назвали",
};
const ACTIONS: Record<SaleEvent["kind"], string> = {
  start: "Заявка взята в работу", finish: "Обработка завершена", plan: "Назначение и срок",
  contact: "Общение", link: "Проект связан", unlink: "Связь снята",
};

function employee(index: ActiveSales, id: string | null) {
  if (!id) return "Не назначен";
  if (id === index.me) return "Я";
  return index.staff.includes(id) ? `Менеджер ${id.slice(0, 8)}` : "Сотрудник недоступен";
}

function options(values: Record<string, string>) {
  return Object.entries(values).map(([id, label]) => <option key={id} value={id}>{label}</option>);
}

function staff(index: ActiveSales) {
  return index.staff.map((id) => <option key={id} value={id}>{employee(index, id)}</option>);
}

export function SalesFilters({ index, query, change, disabled }: {
  index: ActiveSales; query: SalesQuery; change: (q: SalesQuery) => void; disabled: boolean;
}) {
  return (
    <div className="row">
      <label className="field small">Ответственный
        <select className="input" disabled={disabled} value={query.owner ?? ""} onChange={(e) => change({ ...query, owner: e.target.value })}>
          <option value="">Все сотрудники</option><option value="none">Не назначен или недоступен</option>
          {staff(index)}
        </select>
      </label>
      <label className="field small">Следующий контакт
        <select className="input" disabled={disabled} value={query.due ?? ""} onChange={(e) => change({ ...query, due: e.target.value })}>
          <option value="">Любой срок</option><option value="overdue">Просрочен</option><option value="today">Сегодня</option>
          <option value="later">Позже</option><option value="none">Без даты</option>
        </select>
      </label>
      <label className="field small">Последний результат
        <select className="input" disabled={disabled} value={query.result ?? ""} onChange={(e) => change({ ...query, result: e.target.value })}>
          <option value="">Все результаты</option>{options(RESULTS)}
        </select>
      </label>
      {(query.owner || query.due || query.result) && (
        <button className="btn sm" disabled={disabled} onClick={() => change({})}>Сбросить фильтры переговоров</button>
      )}
    </div>
  );
}

export function SalesSummary({ index, id }: { index: ActiveSales; id: string }) {
  const item = index.summaries[id];
  if (!item) return null;
  return (
    <div className="small">
      <div>Ответственный · {employee(index, item.owner_id)}</div>
      {item.next_on && <div>{item.next_on < index.today ? "Просрочено" : "Связаться"} · {item.next_on}</div>}
      {item.result && <div>{RESULTS[item.result]}{item.reason && ` · ${REASONS[item.reason]}`}</div>}
    </div>
  );
}

function errorMessage(e: unknown) {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "lead_changed":
      case "stale_sale":
      case "already_linked": return "Заявка изменилась в другой вкладке. Обновите список перед продолжением.";
      case "bad_result": return "Для повторного звонка укажите дату. Для отказа выберите причину.";
      case "bad_next_date": return "Укажите дату от сегодняшнего дня до окончания хранения заявки.";
      case "bad_owner": return "Сотрудник больше не работает с заявками. Обновите список.";
      case "project_unavailable": return "Проект недоступен. Обновите список.";
      case "section_closed": return "Доступ к разделу закрыт.";
    }
  }
  return leadErrorText(e);
}

export default function SalesPanel({ lead, index, close, refresh, onRejected, draftGuard }: {
  lead: AuditLead; index: ActiveSales; close: () => void; refresh: () => void; onRejected?: (e: unknown) => void;
  draftGuard?: ProposalGuard;
}) {
  const api = useApi();
  const heading = useRef<HTMLHeadingElement>(null);
  const localGuard = useRef<(() => boolean) | null>(null);
  const guard = draftGuard ?? localGuard;
  const [detail, setDetail] = useState<SaleDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [owner, setOwner] = useState(index.me);
  const [next, setNext] = useState("");
  const [result, setResult] = useState<SaleResult | "">("");
  const [reason, setReason] = useState<SaleReason | "">("");
  const [project, setProject] = useState("");

  const generation = useRef(0);
  useLayoutEffect(() => {
    const current = ++generation.current;
    setDetail(null);
    setError(null);
    setBusy(false);
    setProject("");
    setResult("");
    setReason("");
    heading.current?.focus();
    void api.getSale(lead.id).then((value) => {
      if (generation.current !== current) return;
      if (!lead.lead_at || value.lead_at !== lead.lead_at) {
        const changed = new ApiRequestError("lead_changed", 409);
        setError(changed);
        onRejected?.(changed);
        return;
      }
      const last = value.events[0];
      setDetail(value);
      setOwner(last?.owner_id && index.staff.includes(last.owner_id) ? last.owner_id : index.me);
      setNext(last?.next_on ?? "");
    }, (e) => {
      if (generation.current !== current) return;
      setError(e);
      onRejected?.(e);
    });
    return () => { generation.current++; };
  }, [api, lead.id, lead.lead_at, index, onRejected]);

  async function save(input: SaleInput) {
    if (busy || !detail || detail.lead_at !== lead.lead_at || guard.current?.() === false) return;
    const current = generation.current;
    setBusy(true);
    try {
      await api.recordSale(lead.id, input);
      if (generation.current === current) refresh();
    } catch (e) {
      if (generation.current !== current) return;
      setDetail(null);
      onRejected?.(e);
      setError(e);
      setBusy(false);
    }
  }

  const revision = detail?.events[0]?.revision ?? null;
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!detail) return;
    const base = { expected_lead_at: detail.lead_at, owner_id: owner, next_on: result === "declined" ? null : next || null, revision };
    void save(result ? { ...base, kind: "contact", result, reason: result === "declined" ? reason || null : null }
      : { ...base, kind: "plan" });
  }

  return (
    <section className="card stack" aria-label="Переговоры">
      <div className="panel-title">
        <h3 ref={heading} tabIndex={-1}>Переговоры · {lead.domain}</h3>
        <button className="btn sm" disabled={busy} onClick={() => { if (guard.current?.() !== false) close(); }}>Закрыть переговоры</button>
      </div>
      {error !== null && <Banner kind="crit">{errorMessage(error)} <button className="btn sm" onClick={refresh}>Обновить список</button></Banner>}
      {!detail && !error && <span role="status">Загружаем историю</span>}
      {detail?.status === "in_work" && (
        <form className="stack" onSubmit={submit}>
          <div className="row">
            <label className="field small">Кто ведет заявку
              <select className="input" disabled={busy} value={owner} onChange={(e) => setOwner(e.target.value)}>{staff(index)}</select>
            </label>
            <label className="field small">Результат общения
              <select className="input" disabled={busy} value={result} onChange={(e) => setResult(e.target.value as SaleResult | "")}>
                <option value="">Только назначение и срок</option>{options(RESULTS)}
              </select>
            </label>
            {result === "declined" ? (
              <label className="field small">Причина отказа
                <select required className="input" disabled={busy} value={reason} onChange={(e) => setReason(e.target.value as SaleReason | "")}>
                  <option value="">Выберите причину</option>{options(REASONS)}
                </select>
              </label>
            ) : (
              <label className="field small">Дата звонка по Москве
                <input type="date" className="input" disabled={busy} required={result === "callback"} min={index.today}
                  value={next} onChange={(e) => setNext(e.target.value)} />
              </label>
            )}
          </div>
          <div>
            <button type="submit" className="btn admin" disabled={busy || (result === "declined" && !reason) || (result === "callback" && !next)}>
              {result === "declined" ? "Записать отказ и завершить обработку" : "Сохранить переговоры"}
            </button>
          </div>
        </form>
      )}
      {detail?.can_link && (
        <div className="stack">
          <h3>Связь с проектом</h3>
          <div className="small faint">Связь учитывается в продажах. Она не дает прав, не приглашает клиента и не открывает ему отчет.</div>
          {detail.project_id ? (
            <div className="row">
              <Link to={`/admin/clients/${encodeURIComponent(detail.project_id)}`} onClick={(event) => {
                if (!event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey && guard.current?.() === false)
                  event.preventDefault();
              }}>Открыть карточку проекта · {detail.project_id.slice(0, 8)}</Link>
              <button className="btn sm" disabled={busy} onClick={() => void save({ kind: "unlink", revision, expected_lead_at: detail.lead_at })}>Снять связь</button>
            </div>
          ) : (
            <div className="row">
              <label className="field small">Существующий проект
                <select className="input" disabled={busy} value={project} onChange={(e) => setProject(e.target.value)}>
                  <option value="">Выберите проект вручную</option>
                  {detail.projects?.map((p) => <option key={p.id} value={p.id}>{p.domain ?? "Сайт не указан"} · {p.id.slice(0, 8)}</option>)}
                </select>
              </label>
              <button className="btn sm" disabled={busy || !project} onClick={() => void save({ kind: "link", project_id: project, revision, expected_lead_at: detail.lead_at })}>
                Подтвердить связь
              </button>
            </div>
          )}
        </div>
      )}
      {detail && (
        <div>
          <h3>История переговоров</h3>
          {detail.events.length === 0 && <p className="small faint">Записей пока нет.</p>}
          <ol className="small">
            {detail.events.map((event) => (
              <li key={event.revision}>
                {fmtDateTime(event.at)} · {employee(index, event.actor_id)} · {ACTIONS[event.kind]}
                {event.kind === "contact" && event.result && ` · ${RESULTS[event.result]}`}
                {event.kind === "contact" && event.reason && ` · ${REASONS[event.reason]}`}
                {event.kind === "plan" && ` · Ведет ${employee(index, event.owner_id)}`}
                {event.next_on && ` · Звонок ${event.next_on}`}
              </li>
            ))}
          </ol>
        </div>
      )}
      {detail && lead.contact_kind === "phone" && (detail.status === "in_work" || detail.status === "done") && (
        <Proposal lead={lead} onRejected={onRejected} draftGuard={guard} />
      )}
    </section>
  );
}
