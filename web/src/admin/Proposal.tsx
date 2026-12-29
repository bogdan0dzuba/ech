import { useEffect, useLayoutEffect, useRef, useState, type ChangeEvent, type FormEvent, type ReactNode } from "react";
import { useApi } from "../api/context";
import {
  ApiRequestError,
  type AuditLead,
  type AuditProposal,
  type AuditProposalContent,
  type AuditProposalList,
  type AuditProposalSource,
} from "../api/types";
import { Banner, LoadingBlock } from "../ui/kit";
import { fmtDateTime, isReauth } from "./aiKeysModel";
import { hasReport, hasTalks } from "./salesModel";
import { TotpReauth } from "./Totp";

const EMPTY: AuditProposalContent = {
  package: "", prerequisites: "", validity: "",
  conclusion: "", terms: "", duration: "", scope: "", price: "", first_month_plan: "",
};

const FIELDS = [
  { key: "conclusion", label: "Главный вывод", max: 2000, multiline: true },
  { key: "package", label: "Название услуги или пакета", max: 200, multiline: false },
  { key: "prerequisites", label: "Что потребуется от клиента", max: 1200, multiline: true },
  { key: "validity", label: "Срок действия предложения", max: 200, multiline: false },
  { key: "terms", label: "Условия работы", max: 2000, multiline: true },
  { key: "duration", label: "Срок работ", max: 200, multiline: false },
  { key: "scope", label: "Объем работ", max: 2000, multiline: true },
  { key: "price", label: "Стоимость и валюта", max: 120, multiline: false },
  { key: "first_month_plan", label: "План первого месяца", max: 3000, multiline: true },
] as const;

const STATUS: Record<string, string> = {
  ok: "В порядке", problem: "Требует внимания",
};

const PRINT_CSS = `
  @page { margin: 18mm; }
  body { margin: 20px; color: #171717; background: white; font: 11pt/1.5 system-ui, sans-serif; }
  article { margin: 0 auto; max-width: 46rem; overflow-wrap: anywhere; }
  h1, h2, h3 { line-height: 1.15; break-after: avoid; }
  h2 { font-size: 19pt; }
  h3 { font-size: 13pt; margin-top: 18pt; }
  dl { display: grid; grid-template-columns: minmax(7rem, 0.3fr) 1fr; gap: 5px 16px; }
  dt { font-weight: 600; }
  dd { margin: 0; white-space: pre-wrap; }
  li { break-inside: avoid; }
  p { orphans: 3; widows: 3; }
  @media print { body { margin: 0; } }
`;

function statusText(version: AuditProposal) {
  return version.status === "approved" ? "Утверждено" : "Черновик";
}

function errorText(error: unknown, submitted?: AuditProposalContent) {
  if (error instanceof ApiRequestError) {
    if (error.code === "invalid_request" || error.code === "bad_proposal") {
      const message = "Заполните все поля, проверьте длину текста и уберите контактные данные.";
      const schedule = /(?:^|\D)(?:[01]\d|2[0-3])\.[0-5]\d[\s‐‑‒–—−-]+(?:[01]\d|2[0-3])\.[0-5]\d(?!\d)/;
      if (!submitted || !Object.values(submitted).some((value) => schedule.test(value))) return message;
      return message + " Проверка может принять расписание за телефон. Укажите дату и время в формате «19 декабря с 10:30 до 11:45».";
    }
    if (error.code === "section_closed" || error.code === "admin_only" || error.code === "support_mode")
      return "Доступно сотрудникам с правом работы с заявками.";
    if (error.code === "not_found") return "Заявка или версия больше недоступна.";
    if (error.code === "proposal_unavailable" || error.code === "not_ready")
      return "Для предложения нужна готовая проверка и действующая заявка в работе.";
    if (error.code === "proposals_disabled") return "Сохранение коммерческих предложений выключено.";
  }
  return "Не удалось выполнить действие. Повторите попытку.";
}

const staleAccess = (error: unknown) => error instanceof ApiRequestError &&
  (error.code === "proposals_disabled" || [401, 403, 404, 409, 410].includes(error.status));
const staleMessage = "Заявка изменилась или больше недоступна. Черновик и прежние данные закрыты. Вернитесь к списку заявок и откройте актуальную заявку.";
const sameLead = (a: string | null | undefined, b: string | null | undefined) => Boolean(a && b && a === b);

function SourceDetails({ source }: { source: AuditProposalSource }) {
  const date = source.checked_at && Number.isFinite(Date.parse(source.checked_at)) ? source.checked_at : null;
  const sample = source.page_sample;
  const known = sample !== null && Number.isSafeInteger(sample) && sample >= 0;
  return (
    <>
      <dl>
        <dt>Дата проверки</dt><dd>{date ? <time dateTime={date}>{fmtDateTime(date)}</time> : "Дата не сохранена"}</dd>
        <dt>Проверено страниц</dt><dd>{known ? sample : "Размер выборки неизвестен"}</dd>
      </dl>
      {known && <p className="small">{sample === 0
        ? "В выборку не вошла ни одна страница."
        : "Выводы по этой выборке относятся только к проверенным страницам."}</p>}
      <ul className="small">{source.limits.map((limit) => <li key={limit}>{limit}</li>)}</ul>
    </>
  );
}

function Evidence({ source, area }: { source: AuditProposalSource; area: "search" | "ai" }) {
  const findings = source.findings.filter((finding) => finding.area === area);
  const observed = findings.filter((item) => item.status === "ok" || item.status === "problem");
  if (!observed.length) return <p>Нет данных технических проверок по этому разделу.</p>;
  const missing = findings.filter((item) => item.status !== "ok" && item.status !== "problem");
  return (
    <>
      <ul className="small">
        {observed.map((item) => (
          <li key={item.title}>
            <strong>{item.title}.</strong> {STATUS[item.status]}.{" "}
            {item.summary?.trim() ? `Источник — ${item.summary}.` : "Источник не указан."}
          </li>
        ))}
      </ul>
      {missing.length > 0 && <p className="small">Нет данных по проверкам «{missing.map((item) => item.title).join("», «")}».</p>}
    </>
  );
}

function Part({ heading, children }: { heading: string; children: ReactNode }) {
  return <section><h3>{heading}</h3>{children}</section>;
}

function ProposalDocument({ proposal }: { proposal: AuditProposal }) {
  const { source, content } = proposal;
  return (
    <>
      <header>
        <h2>Коммерческое предложение</h2>
        <p><strong>{source.site}</strong></p>
        <p>{content.package}</p>
        <dl>
          <dt>Срок действия предложения</dt><dd>{content.validity}</dd>
          <dt>Версия</dt><dd>{proposal.version} · {statusText(proposal)}</dd>
          <dt>Подготовлено</dt><dd>{fmtDateTime(proposal.created_at)} · {proposal.author}</dd>
          {proposal.approved_at && <><dt>Утверждено</dt><dd>{fmtDateTime(proposal.approved_at)} · {proposal.approved_by}</dd></>}
        </dl>
        <SourceDetails source={source} />
      </header>
      <Part heading="Главный вывод"><strong>Оценка специалиста</strong><p style={{ whiteSpace: "pre-wrap" }}>{content.conclusion}</p></Part>
      <Part heading="Поисковая видимость">
        <p>Проверка сайта не измеряет показы, позиции и переходы из поиска.</p>
        <Evidence source={source} area="search" />
      </Part>
      <Part heading="Нейросети">
        <p>По техническим проверкам нельзя определить, упоминают ли нейросети сайт в ответах.</p>
        <Evidence source={source} area="ai" />
      </Part>
      <Part heading="Конкуренты">
        <p>Нет данных для сравнения. Для отбора конкурентов нужны регион и список поисковых запросов.</p>
      </Part>
      <Part heading="Темы">
        <p>Нет данных о спросе. Чтобы определить приоритеты, нужно сопоставить услуги сайта с вопросами клиентов.</p>
      </Part>
      <Part heading="Кейсы и площадки">
        <p>Нет данных о подтвержденных публикациях. Для оценки нужны примеры работ и ссылки на площадки.</p>
      </Part>
      <Part heading="Первый месяц">
        <p style={{ whiteSpace: "pre-wrap" }}>{content.first_month_plan}</p>
        <dl>
          <dt>Что потребуется от клиента</dt><dd style={{ whiteSpace: "pre-wrap" }}>{content.prerequisites}</dd>
          <dt>Условия</dt><dd style={{ whiteSpace: "pre-wrap" }}>{content.terms}</dd>
          <dt>Срок</dt><dd>{content.duration}</dd>
          <dt>Объем</dt><dd style={{ whiteSpace: "pre-wrap" }}>{content.scope}</dd>
          <dt>Стоимость</dt><dd>{content.price}</dd>
        </dl>
      </Part>
    </>
  );
}

// Через границы компонентов передаем только проверку выхода. Текст остается в форме этой заявки.
export type ProposalGuard = { current: (() => boolean) | null };
type ProposalOptions = { onRejected?: (error: unknown) => void; draftGuard?: ProposalGuard };

function discardChanges() {
  return window.confirm("Несохраненные изменения предложения будут потеряны. Продолжить?");
}

function ProposalForLead({ leadId, leadAt, onRejected, draftGuard }: { leadId: string; leadAt: string | null } & ProposalOptions) {
  const api = useApi();
  const paper = useRef<HTMLElement>(null);
  const [data, setData] = useState<AuditProposalList | null>(null);
  const [versionId, setVersionId] = useState("");
  const [previewId, setPreviewId] = useState("");
  const [form, setForm] = useState<AuditProposalContent | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [reauth, setReauth] = useState(false);
  const restoreVersion = useRef<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [checkSave, setCheckSave] = useState(false);
  const base = data?.items.find((item) => item.id === versionId);
  const version = previewId ? data?.items.find((item) => item.id === previewId) : base;
  const hiddenVersions = data?.hidden_versions ?? [];
  const versionNumbers = data ? [...new Set([...data.items.map((item) => item.version), ...hiddenVersions])]
    .sort((a, b) => b - a) : [];
  const dirty = !!form && FIELDS.some(({ key }) => form[key] !== (base?.content ?? EMPTY)[key]);

  useLayoutEffect(() => {
    if (!dirty) return;
    if (draftGuard) draftGuard.current = discardChanges;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener("beforeunload", warn);
    return () => {
      if (draftGuard) draftGuard.current = null;
      window.removeEventListener("beforeunload", warn);
    };
  }, [dirty, draftGuard]);

  const mounted = useRef(false);
  const pendingPrint = useRef<Window | null>(null);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      pendingPrint.current?.close();
      pendingPrint.current = null;
    };
  }, []);

  function invalidate(failure?: unknown) {
    if (!mounted.current) return;
    if (failure instanceof ApiRequestError && [401, 403].includes(failure.status)) onRejected?.(failure);
    else onRejected?.(new ApiRequestError("lead_changed", 409));
    setData(null);
    setForm(null);
    setVersionId("");
    setCheckSave(false);
    setPreviewId("");
    restoreVersion.current = null;
    setConfirmed(false);
  }

  useEffect(() => {
    if (reauth) return;
    let active = true;
    void api.listAuditProposals(leadId).then((list) => {
      if (!active) return;
      const requested = restoreVersion.current;
      if (!sameLead(list.lead_at, leadAt) ||
          (requested && (!list.enabled || !list.items.some((item) => item.id === requested)))) {
        invalidate();
        setError(staleMessage);
        return;
      }
      setData(list);
      setCheckSave(false);
      setPreviewId("");
      setConfirmed(false);
      setVersionId(requested ?? list.items[0]?.id ?? "");
      restoreVersion.current = null;
      setForm(list.enabled && !list.items.length ? EMPTY : null);
    }).catch((failure) => {
      if (active) {
        if (staleAccess(failure)) invalidate(failure);
        setError(staleAccess(failure) ? staleMessage : errorText(failure));
      }
    });
    return () => { active = false; };
  }, [api, leadId, leadAt, attempt, reauth]);

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!form || checkSave || previewId || !data || !sameLead(data.lead_at, leadAt) || busy) return;
    setBusy(true);
    setError("");
    try {
      const saved = await api.createAuditProposal(leadId, form, data.lead_at);
      setData((current) => current && { ...current, items: [saved, ...current.items] });
      setVersionId(saved.id);
      setConfirmed(false);
      setForm(null);
    } catch (failure) {
      // При потере ответа сервер мог уже создать версию. Перед повтором перечитываем список.
      if (!staleAccess(failure) && (!(failure instanceof ApiRequestError) || !failure.status || failure.status >= 500)) {
        setCheckSave(true);
        return;
      }
      if (staleAccess(failure)) invalidate(failure);
      setError(staleAccess(failure) ? staleMessage : errorText(failure, form));
    } finally {
      setBusy(false);
    }
  }

  async function checkVersions() {
    if (!checkSave || busy || !data || !form) return;
    setBusy(true);
    setError("");
    try {
      const current = await api.listAuditProposals(leadId);
      if (!mounted.current) return;
      if (!sameLead(current.lead_at, leadAt) || !current.enabled ||
          (versionId && !current.items.some((item) => item.id === versionId))) {
        invalidate();
        setError(staleMessage);
        return;
      }
      const latest = current.items[0];
      setData(current);
      setCheckSave(false);
      if (latest && latest.id !== data.items[0]?.id) {
        setPreviewId(latest.id);
        setError("Появилась новая версия. Сверьте ее с введенным текстом перед повторным сохранением.");
      } else {
        setError("Новых версий нет. Можно повторить сохранение.");
      }
    } catch (failure) {
      if (staleAccess(failure)) invalidate(failure);
      setError(staleAccess(failure) ? staleMessage : errorText(failure));
    } finally {
      setBusy(false);
    }
  }

  async function approve() {
    if (busy || form || reauth || !confirmed || version?.status !== "draft" || !sameLead(data?.lead_at, leadAt)) return;
    setBusy(true);
    setError("");
    try {
      const saved = await api.approveAuditProposal(leadId, version.id);
      setData((current) => current && { ...current, items: current.items.map((item) => item.id === saved.id ? saved : item) });
      setConfirmed(false);
    } catch (failure) {
      if (isReauth(failure)) {
        // После подтверждения входа заново сверяем заявку и выбранную версию, без повтора утверждения.
        restoreVersion.current = version.id;
        setConfirmed(false);
        setData(null);
        setReauth(true);
        return;
      }
      if (staleAccess(failure)) invalidate(failure);
      setError(staleAccess(failure) ? staleMessage : errorText(failure));
    } finally {
      setBusy(false);
    }
  }

  async function print() {
    if (busy || version?.status !== "approved" || !paper.current) return;
    const snapshot = paper.current.cloneNode(true);
    const tab = window.open("about:blank", "_blank");
    if (!tab) {
      setError("Браузер заблокировал окно печати. Разрешите открытие окна для этого сайта.");
      return;
    }
    tab.opener = null;
    pendingPrint.current = tab;
    setBusy(true);
    setError("");
    try {
      // Перед печатью заново проверяем право, ключ заявки, отзыв согласия и срок хранения.
      const current = await api.listAuditProposals(leadId);
      if (pendingPrint.current !== tab) return;
      if (!sameLead(current.lead_at, data?.lead_at) || !current.enabled || !current.items.some((item) => item.id === version.id && item.status === "approved")) {
        tab.close();
        invalidate();
        setError(staleMessage);
        return;
      }
      if (tab.closed) return;
      const target = tab.document;
      target.documentElement.lang = "ru";
      target.title = "Коммерческое предложение";
      const viewport = target.createElement("meta");
      viewport.name = "viewport";
      viewport.content = "width=device-width, initial-scale=1";
      target.head.appendChild(viewport);
      const style = target.createElement("style");
      style.textContent = PRINT_CSS;
      target.head.appendChild(style);
      target.body.replaceChildren(target.importNode(snapshot, true));
      tab.print();
    } catch (failure) {
      if (pendingPrint.current !== tab) return;
      tab.close();
      if (staleAccess(failure)) invalidate(failure);
      setError(staleAccess(failure) ? staleMessage : errorText(failure));
    } finally {
      pendingPrint.current = null;
      setBusy(false);
    }
  }

  return (
    <section className="card stack" aria-label="Коммерческое предложение">
      <h2>Коммерческое предложение</h2>
      {error && <Banner kind="warn">{error}</Banner>}
      {reauth && (
        <TotpReauth
          text="Чтобы утвердить предложение, подтвердите вход кодом из приложения."
          hint="После этого еще раз проверьте выбранную версию и подтвердите условия."
          offText="Чтобы утвердить предложение, войдите заново и проверьте выбранную версию."
          onDone={() => setReauth(false)}
        />
      )}
      {!reauth && !data && (error ? <button className="btn" type="button" onClick={() => {
        setError("");
        setAttempt((n) => n + 1);
      }}>Загрузить снова</button> : <LoadingBlock rows={2} label="Загружаем предложения" />)}
      {data && !data.enabled && <p>Сохранение коммерческих предложений выключено.</p>}
      {data?.enabled && (
        <>
          {versionNumbers.length > 0 && (
            <label className="field">
              <span>Сохраненная версия</span>
              <select className="input" value={form ? previewId : versionId} disabled={busy} onChange={(event) => {
                if (form) setPreviewId(event.target.value);
                else setVersionId(event.target.value);
                setConfirmed(false);
                setError("");
              }}>
                {form && <option value="">Редактируемое предложение</option>}
                {versionNumbers.map((number) => {
                  const item = data.items.find((candidate) => candidate.version === number);
                  return item
                    ? <option key={item.id} value={item.id}>{`Версия ${item.version} · ${statusText(item)}`}</option>
                    : <option key={`hidden-${number}`} disabled>{`Версия ${number} · скрыта`}</option>;
                })}
              </select>
            </label>
          )}
          {hiddenVersions.length > 0 && (
            <p className="small faint">
              Проверка нашла возможные контакты. Скрытые версии открыть нельзя. Составьте предложение заново без контактов и сохраните новую версию.
            </p>
          )}
          {checkSave && (
            <Banner kind="warn">
              Нет подтверждения сохранения. Проверьте список версий, чтобы избежать дубля.{" "}
              <button type="button" className="btn sm" disabled={busy} onClick={() => void checkVersions()}>Проверить версии</button>
            </Banner>
          )}
          {dirty && !checkSave && <p role="status" className="small">Изменения не сохранены. {data.items.length
            ? "Пока заявка открыта, можно сравнить версии и вернуться к редактированию."
            : "Сохраните черновик перед выходом из заявки."}</p>}
          {form && !previewId ? (
            <form className="stack" autoComplete="off" onSubmit={(event) => void save(event)}>
              <p>Условия, срок, объем, стоимость и план заполняет сотрудник. Используйте данные проверки и согласованные условия.</p>
              <p className="small faint">В документ входят только открытые для клиента сведения. Контакты и внутренние заметки в текст не добавляйте.</p>
              {FIELDS.map(({ key, label, max, multiline }) => {
                const field = {
                  className: "input", value: form[key], maxLength: max, required: true, disabled: busy,
                  onChange: (event: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => {
                    setForm({ ...form, [key]: event.target.value });
                  },
                };
                return (
                  <label className="field" key={key}>
                    <span>{label}</span>
                    {multiline ? <textarea {...field} rows={3} /> : <input {...field} />}
                  </label>
                );
              })}
              <div className="row">
                <button className="btn admin" type="submit" disabled={busy || checkSave}>Сохранить черновик</button>
                {data.items.length > 0 && <button className="btn" type="button" disabled={busy} onClick={() => {
                  if (dirty && !discardChanges()) return;
                  if (!base) setVersionId(data.items[0].id);
                  setCheckSave(false);
                  setError("");
                  setForm(null);
                }}>Отмена</button>}
              </div>
            </form>
          ) : version && (
            <div className="stack">
              <div className="row" style={{ flexWrap: "wrap" }}>
                {form ? (
                  <button className="btn" type="button" disabled={busy} onClick={() => {
                    setPreviewId("");
                    setError("");
                  }}>Вернуться к редактированию</button>
                ) : (
                  <button className="btn" type="button" disabled={busy} onClick={() => {
                    setConfirmed(false);
                    setError("");
                    setForm({ ...version.content });
                  }}>Подготовить новую версию</button>
                )}
                {version.status === "approved" && (
                  <button className="btn admin" type="button" disabled={busy} onClick={() => void print()}>
                    Печать или сохранение в PDF
                  </button>
                )}
              </div>
              {!form && version.status === "draft" && (
                <div className="stack">
                  <label className="row">
                    <input type="checkbox" checked={confirmed} disabled={busy} onChange={(event) => setConfirmed(event.target.checked)} />
                    <span>Проверил текст и условия этой версии</span>
                  </label>
                  <button className="btn admin" type="button" disabled={!confirmed || busy} onClick={() => void approve()}>
                    Утвердить версию
                  </button>
                </div>
              )}
              <article ref={paper} aria-label="Документ для клиента" style={{ overflowWrap: "anywhere" }}>
                <ProposalDocument proposal={version} />
              </article>
            </div>
          )}
          {form && !previewId && (
            <details>
              <summary>Данные проверки для предложения · {data.source.site}</summary>
              <SourceDetails source={data.source} />
              <strong>Поиск</strong>
              <Evidence source={data.source} area="search" />
              <strong>Нейросети</strong>
              <Evidence source={data.source} area="ai" />
            </details>
          )}
        </>
      )}
    </section>
  );
}

export default function Proposal({ lead, onRejected, draftGuard }: { lead: AuditLead } & ProposalOptions) {
  if (!hasTalks(lead) || !hasReport(lead)) return null;
  return <ProposalForLead key={`${lead.id}:${lead.lead_at ?? ""}`} leadId={lead.id} leadAt={lead.lead_at} onRejected={onRejected} draftGuard={draftGuard} />;
}
