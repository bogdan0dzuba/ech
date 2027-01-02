import { useCallback, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type AuditConsent, type AuditLead, type AuditLeadPage, type LeadStatus } from "../api/types";
import { Badge, Banner, EmptyState, ErrorState, LoadingBlock, PageHead } from "../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { fmtDateTime, isAdminOnly, isReauth, isSectionClosed } from "./aiKeysModel";
import { ConsentCard, eraseText, RevokeCard } from "./LeadConsent";
import { daysLeft, KIND_LABEL, leadErrorText, MAIL_NEWS_LABEL, nextStatus, STATUS_LABEL } from "./leadsModel";
import LeadsBoard, { STAGES } from "./LeadsBoard";
import { saveBlob } from "./ledgerModel";
import { isWorkable } from "./salesModel";

const BOARD_KEY = "echo.admin.leads.view";

function savedBoard() {
  try {
    return sessionStorage.getItem(BOARD_KEY) === "board";
  } catch {
    return false;
  }
}

function denied(error: unknown) {
  return error instanceof ApiRequestError && (error.status === 401 || error.status === 403);
}

interface LeadRow {
  lead: AuditLead;
  expired: boolean;
  details: ReactNode;
  contact: ReactNode;
  expiry: ReactNode;
  actions: ReactNode;
}

const FILTERS: { id: "" | LeadStatus; label: string }[] = [
  { id: "", label: "Все заявки" },
  ...STAGES,
];

/** siteAudit: человеку открыт и «Аудит для продаж», ссылка на него стоит у заголовка. */
export default function Leads({ siteAudit = false }: { siteAudit?: boolean }) {
  const api = useApi();
  const [board, setBoard] = useState(savedBoard);
  const [settings, setSettings] = useState(false);
  const [savingConsent, setSavingConsent] = useState(false);
  const [filter, setFilter] = useState<"" | LeadStatus>("");
  const [page, setPage] = useState<AuditLeadPage | null>(null);
  const [items, setItems] = useState<AuditLead[]>([]);
  const [consent, setConsent] = useState<AuditConsent | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState<unknown>(null);
  const [actionError, setActionError] = useState<unknown>(null);
  const [shown, setShown] = useState<Record<string, string>>({});
  const [askErase, setAskErase] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [more, setMore] = useState(false);

  // При смене контекста ответ предыдущего запроса больше не относится к открытому списку.
  const generation = useRef(0);
  const status = board ? undefined : filter || undefined;
  const navigationBusy = more || savingConsent || (!!busy && busy !== "reveal");

  const resetView = useCallback(() => {
    generation.current++;
    setSavingConsent(false);
    setBusy(null);
    setShown({});
    setAskErase(null);
    setNotice(null);
    setActionError(null);
  }, []);

  const failPage = useCallback((e: unknown) => {
    resetView();
    setMore(false);
    setItems([]);
    setPage(null);
    setConsent(null);
    setError(e);
    setState("error");
  }, [resetView]);

  const onRejected = useCallback((e: unknown) => {
    if (denied(e) && !isReauth(e)) failPage(e);
  }, [failPage]);

  const load = useCallback(
    async (before?: string) => {
      const current = ++generation.current;
        setBusy(null);
      setShown({});
      setAskErase(null);
      setActionError(null);
      setMore(!!before);
      if (!before) setState("loading");
      try {
        const params = { status, before };
        const [p, c] = await Promise.all([
          api.listAuditLeads(params),
          before ? Promise.resolve(null) : api.getAuditConsent(),
        ]);
        if (generation.current !== current) return;
        setPage(p);
        setItems((old) => (before ? [...old, ...p.items] : p.items));
        if (c) setConsent(c);
        setState("ready");
        setError(null);
      } catch (e) {
        if (generation.current !== current) return;
        if (!before || denied(e)) failPage(e);
        else setActionError(e);
      } finally {
        if (generation.current === current) setMore(false);
      }
    },
    [api, status, failPage],
  );

  const onLeadRejected = useCallback((e: unknown) => {
    if (denied(e)) {
      failPage(e);
    } else if (e instanceof ApiRequestError && (e.status === 404 ||
      (e.status === 409 && e.code === "lead_changed"))) {
      // Не повторяем действие над новой заявкой, даже если у нее тот же идентификатор.
      setNotice(e.status === 404
        ? "Данные заявки недоступны. Проверьте обновленный список."
        : "Заявка изменилась. Действие отменено. Проверьте обновленный список.");
      void load();
    } else {
      return false;
    }
    return true;
  }, [failPage, load]);

  useLayoutEffect(() => {
    resetView();
    void load();
    return () => { generation.current++; };
  }, [load, resetView]);

  useLayoutEffect(() => {
    // При уходе из вкладки убираем открытые контакты, включая еще не полученные ответы.
    const hideContacts = () => {
      if (!document.hidden) return;
      setShown({});
      if (busy === "reveal") {
        generation.current++;
        setBusy(null);
      }
    };
    document.addEventListener("visibilitychange", hideContacts);
    return () => document.removeEventListener("visibilitychange", hideContacts);
  }, [busy]);

  function switchTab(next: boolean) {
    if (settings === next || navigationBusy) return false;
    setSettings(next);
    // Быстрый возврат в настройки не должен показывать прежние права до ответа сервера.
    if (state !== "loading") {
      resetView();
      if (!next) void load();
    }
    return true;
  }

  function switchView(showBoard: boolean) {
    if (showBoard === board || navigationBusy) return;
    resetView();
    setBoard(showBoard);
    try {
      sessionStorage.setItem(BOARD_KEY, showBoard ? "board" : "list");
    } catch {
      // При закрытом хранилище выбор действует до выхода из раздела.
    }
  }

  async function act<T>(lead: AuditLead, fn: (leadAt: string) => Promise<T>, busyKey = lead.id): Promise<T | null> {
    const current = generation.current;
    setBusy(busyKey);
    setActionError(null);
    setNotice(null);
    try {
      if (!lead.lead_at) {
        setNotice("Нет времени поступления заявки. Действие отменено. Проверьте обновленный список.");
        void load();
        return null;
      }
      const result = await fn(lead.lead_at);
      return generation.current === current ? result : null;
    } catch (e) {
      if (generation.current !== current) return null;
      if (!onLeadRejected(e)) {
        setShown({});
        setActionError(e);
      }
      return null;
    } finally {
      if (generation.current === current) setBusy(null);
    }
  }
  function hide(id: string) {
    setShown((old) => {
      const next = { ...old };
      delete next[id];
      return next;
    });
  }
  async function reveal(l: AuditLead) {
    const r = await act(l, (at) => api.revealAuditLead(l.id, at), "reveal");
    if (r?.id === l.id) setShown((old) => ({ ...old, [l.id]: r.value }));
  }
  async function download(l: AuditLead) {
    const file = await act(l, (at) => api.getAuditLeadPdf(l.id, at));
    if (file) {
      saveBlob(file, `echo-ai-audit-${l.domain.replace(/[^\p{L}\p{N}.-]/gu, "_")}.pdf`);
      setNotice(`Скачивание отчета для ${l.domain} началось. Отправьте файл вручную согласованным способом.`);
    }
  }
  async function advance(l: AuditLead) {
    if (busy || more || (daysLeft(l.expires_at) ?? 1) <= 0) return;
    const step = nextStatus(l.status);
    if (!step) return;
    const r = await act(l, (at) => api.setAuditLeadStatus(l.id, step.to, at));
    if (r) {
      // До взятия в работу посетитель еще мог заменить контакт.
      setShown({});
      setAskErase(null);
      if (board && r.status) {
        setNotice(`${r.domain}. Статус «${STATUS_LABEL[r.status]}».`);
        window.requestAnimationFrame?.(() => document.getElementById(`lead-card-${r.id}`)?.focus());
      }
      if (status || !l.status || !r.status) {
        void load();
      } else {
        const from = l.status, to = r.status;
        setItems((old) => old.map((x) => (x.id === l.id ? r : x)));
        setPage((p) => p && ({
          ...p,
          counts: { ...p.counts, [from]: Math.max(0, p.counts[from] - 1), [to]: p.counts[to] + 1 },
        }));
      }
    }
  }
  async function erase(l: AuditLead) {
    const r = await act(l, (at) => api.eraseAuditLead(l.id, { reason: "revocation" }, at));
    if (r) {
      setAskErase(null);
      hide(l.id);
      setNotice(`Заявка удалена. ${eraseText(r, page?.revoke_working_days ?? 10)}`);
      void load();
    }
  }

  if (state === "error") {
    if (isAdminOnly(error)) return <AdminOnlyNotice />;
    if (isSectionClosed(error)) return <SectionClosedNotice />;
  }
  const counts = page?.counts;
  const rows = items.map((l): LeadRow => {
    const left = daysLeft(l.expires_at);
    const step = nextStatus(l.status);
    const expired = left !== null && left <= 0;
    const canDownload = isWorkable(l) && !expired &&
      (l.status === "in_work" || l.status === "done") && l.report_status === "done";
    const statusButton = step && (
      <button className="btn sm" disabled={!!busy || more || expired} onClick={() => void advance(l)}>
        {step.label}
      </button>
    );
    return {
      lead: l,
      expired,
      details: <>
        {l.test && <div><Badge>Тест</Badge></div>}
        {l.page && <div className="faint small">{l.page}</div>}
        {l.checked_at && <div className="faint small">Проверка {fmtDateTime(l.checked_at)}</div>}
        {l.claimed && <div className="faint small">Отчет в кабинете клиента</div>}
        {l.mail && <div className="faint small">Почта {l.mail.masked ?? "не расшифровалась"}: {MAIL_NEWS_LABEL[l.mail.news]}</div>}
      </>,
      contact: <>
        <span className="faint small">{l.contact_kind ? KIND_LABEL[l.contact_kind] : "нет данных"}</span>{" "}
        {!expired && shown[l.id] !== undefined ? (
          <b className="mono" data-testid="contact-value">
            {shown[l.id]}
          </b>
        ) : l.contact_readable === false ? (
          <span className="faint">не расшифровался</span>
        ) : (
          <span className="mono">{l.contact_masked ?? "нет данных"}</span>
        )}
      </>,
      expiry: <>
        {l.expires_at ? fmtDateTime(l.expires_at) : "нет данных"}
        {left !== null && <span className="faint"> · {left > 0 ? `через ${left} дн.` : "срок вышел"}</span>}
      </>,
      actions: (
        <span className="row" style={{ flexWrap: "wrap", gap: 6 }}>
          {l.status === "new" && statusButton}
          {expired || shown[l.id] === undefined ? (
            <button className="btn sm" disabled={!!busy || more || expired || l.contact_readable === false} onClick={() => void reveal(l)}>
              Показать контакт
            </button>
          ) : (
            <button className="btn sm" onClick={() => hide(l.id)}>Скрыть</button>
          )}
          {canDownload && (
            <button className="btn admin sm" disabled={!!busy || more} onClick={() => void download(l)}>
              Скачать полный PDF
            </button>
          )}
          {l.status !== "new" && statusButton}
          {askErase === l.id ? (
            <>
              <button className="btn danger sm" disabled={!!busy || more} onClick={() => void erase(l)}>
                Да, удалить
              </button>
              <button className="btn sm" onClick={() => setAskErase(null)}>
                Отмена
              </button>
            </>
          ) : (
            <button className="btn sm" disabled={!!busy || more} onClick={() => setAskErase(l.id)}>
              Удалить
            </button>
          )}
        </span>
      ),
    };
  });

  return (
    <div className="stack-lg">
      <PageHead title="Заявки аудита">{siteAudit && <Link className="btn" to="/admin/site-audit">Аудит для продаж</Link>}</PageHead>
      {state === "loading" && <LoadingBlock rows={4} label="Загружаем заявки" />}
      {state === "error" && <ErrorState title="Не удалось загрузить заявки" hint={leadErrorText(error)} onRetry={() => void load()} />}
      {(state === "ready" || (state === "loading" && consent)) && (
        <div className="tabs" role="tablist" aria-label="Разделы заявок аудита">
          {(["work", "settings"] as const).map((id) => {
            const active = settings === (id === "settings");
            return (
              <button key={id} type="button" role="tab"
                id={`leads-tab-${id}`} aria-controls={`leads-${id}`} aria-selected={active} tabIndex={active ? 0 : -1}
                disabled={navigationBusy}
                onClick={() => switchTab(id === "settings")}
                onKeyDown={(e) => {
                  if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
                  e.preventDefault();
                  const next = e.key === "End" || (e.key !== "Home" && !settings);
                  if (!switchTab(next)) return;
                  document.getElementById(next ? "leads-tab-settings" : "leads-tab-work")?.focus();
                }}>
                {id === "work" ? "Заявки" : "Настройки"}
              </button>
            );
          })}
        </div>
      )}
      {state === "ready" && !settings && (
        <section className="stack" role="tabpanel" id="leads-work" aria-labelledby="leads-tab-work">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <div className="seg" role="group" aria-label="Вид заявок">
              <button type="button" aria-pressed={!board}
                disabled={navigationBusy} onClick={() => switchView(false)}>Список</button>
              <button type="button" aria-pressed={board}
                disabled={navigationBusy} onClick={() => switchView(true)}>Доска</button>
            </div>
            {counts && (
              <span className="small faint">
                Всего {counts.total}: новых {counts.new}, в работе {counts.in_work}, обработанных {counts.done}
              </span>
            )}
            {!board && (
              <div className="row">
                <label htmlFor="leads-filter">Показать</label>
                <select id="leads-filter" className="input" style={{ width: "auto" }} value={filter}
                  disabled={navigationBusy} onChange={(e) => setFilter(e.target.value as "" | LeadStatus)}>
                  {FILTERS.map((f) => <option key={f.id} value={f.id}>{f.label}</option>)}
                </select>
              </div>
            )}
          </div>
          {notice && <div role="status"><Banner kind="info">{notice}</Banner></div>}
          {actionError !== null && <Banner kind="crit">{leadErrorText(actionError)}</Banner>}
          {board && counts ? (
            <LeadsBoard rows={rows} counts={counts} busy={!!busy || more} onAdvance={(lead) => void advance(lead)}
              hint="Перетащите карточку за точки на следующий этап или смените статус кнопкой. Вернуть прежний статус нельзя."
              card={({ lead, details, contact, expiry, actions }, grip) => <>
                <div className="lead-heading">
                  <div><strong>{lead.domain}</strong><div className="small faint">{fmtDateTime(lead.lead_at)}</div></div>
                  {grip}
                </div>
                {details}
                <div className="small">{contact}</div>
                <div className="small faint">Хранится до {expiry}</div>
                {actions}
              </>} />
          ) : items.length === 0 ? (
            <EmptyState title="Нет данных">{counts && counts.total > 0 ? "По этому условию заявок нет." : "Заявок пока нет: сбор контактов выключен или никто не оставил контакт."}</EmptyState>
          ) : (
            <div className="table-wrap cards-sm">
              <table className="t t-cards">
                <thead>
                  <tr>
                    <th>Когда</th>
                    <th>Сайт</th>
                    <th>Контакт</th>
                    <th>Статус</th>
                    <th>Хранится до</th>
                    <th>Действия</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map(({ lead: l, details, contact, expiry, actions }) => (
                    <tr key={l.id}>
                      <td data-label="Когда" className="nowrap">{fmtDateTime(l.lead_at)}</td>
                      <td data-label="Сайт">{l.domain}{details}</td>
                      <td data-label="Контакт">{contact}</td>
                      <td data-label="Статус">{l.status ? <Badge tone={l.status === "new" ? "accent" : l.status === "done" ? "ok" : "warn"}>{STATUS_LABEL[l.status]}</Badge> : "нет данных"}</td>
                      <td data-label="Хранится до" className="nowrap small">{expiry}</td>
                      <td className="wide" data-label="Действия">{actions}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {page?.next_before && (
            <div>
              <button className="btn" disabled={!!busy || more} onClick={() => void load(page.next_before ?? undefined)}>
                {more ? "Загружаем…" : "Показать более старые"}
              </button>
            </div>
          )}
          {page && <RevokeCard onStart={() => setNotice(null)} onRejected={onRejected} limit={page.revoke_working_days} onDone={(message) => { setNotice(message); void load(); }} />}
        </section>
      )}
      {state === "ready" && settings && consent && (
        <section className="stack" role="tabpanel" id="leads-settings" aria-labelledby="leads-tab-settings">
          <div className="card stack">
            <h2>Как поступает заявка</h2>
            <ol className="stack small" style={{ margin: 0, paddingLeft: 20 }}>
              <li>Посетитель вводит адрес сайта и видит открытую треть отчета.</li>
              <li>При включенном сборе он может оставить телефон или имя в Telegram и дать согласие. После этого ему открывается полный отчет, а заявка появляется у менеджера.</li>
              <li>Возьмите заявку в работу, откройте контакт и свяжитесь с человеком. Уточните сайт и согласуйте, куда отправить полный отчет.</li>
              <li>Скачайте PDF и отправьте его вручную. Скачивание не меняет статус заявки.</li>
            </ol>
            {!consent.enabled && <Banner kind="info">Сбор выключен. Посетитель видит только открытую часть отчета. Ранее полученные заявки остаются доступны до отзыва или окончания срока хранения.</Banner>}
          </div>
          <ConsentCard consent={consent} onChanged={setConsent} onReauth={() => void load()}
            busy={savingConsent} setBusy={setSavingConsent} onRejected={onRejected} />
        </section>
      )}
    </div>
  );
}
