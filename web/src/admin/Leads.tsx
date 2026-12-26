import { useCallback, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type AuditConsent, type AuditLead, type AuditLeadPage, type LeadErase, type LeadStatus } from "../api/types";
import { Badge, Banner, EmptyState, ErrorState, LoadingBlock, PageHead } from "../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { fmtDateTime, isAdminOnly, isReauth, isSectionClosed } from "./aiKeysModel";
import { CONSENT_VERSION_RE, daysLeft, KIND_LABEL, leadErrorText, nextStatus, STATUS_LABEL, todayIso } from "./leadsModel";
import LeadsBoard, { STAGES, type LeadRow } from "./LeadsBoard";
import { saveBlob } from "./ledgerModel";
import SalesPanel, { SalesFilters, SalesSummary } from "./SalesPanel";
import type { ActiveSales, SalesQuery } from "./salesTypes";
import { needsReauth, TEAM_REAUTH_TEXT } from "./teamModel";
import { TotpReauth } from "./Totp";
import "../screens/Settings.css";

const BOARD_KEY = "echo.admin.leads.view";

function savedBoard() {
  try {
    return sessionStorage.getItem(BOARD_KEY) === "board";
  } catch {
    return false;
  }
}

function denied(error: unknown) {
  return error instanceof ApiRequestError && (error.status === 401 || error.status === 403 || error.code === "account_changed");
}

const FILTERS: { id: "" | LeadStatus; label: string }[] = [
  { id: "", label: "Все заявки" },
  ...STAGES,
];

function eraseText(r: LeadErase, limit: number): string {
  const parts = [r.erased === 0 ? "Подходящих заявок не нашли." : `Удалено заявок: ${r.erased}.`];
  if (r.unreadable > 0) parts.push(`Не удалось проверить заявок: ${r.unreadable} (контакт не расшифровался): удалите их из списка вручную.`);
  if (r.incomplete) parts.push("Поиск остановлен предохранителем: просмотрены не все заявки. Повторите поиск, пока ответ не придет без этого предупреждения.");
  parts.push(`С получения отзыва прошло рабочих дней: ${r.working_days} из ${limit}${r.overdue ? ": срок нарушен, запишите причину" : ""}.`);
  return parts.join(" ");
}

function useActivePanel() {
  const active = useRef(false);
  useLayoutEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  return active;
}

/** Сбор контактов: чего не хватает, включение для версии согласия (только суперадмин), выключение. */
function ConsentCard({ consent, onChanged, onReauth, busy, setBusy, onRejected }: {
  consent: AuditConsent; onChanged: (c: AuditConsent) => void; onReauth: () => void;
  busy: boolean; setBusy: (value: boolean) => void; onRejected: (e: unknown) => void;
}) {
  const api = useApi();
  const active = useActivePanel();
  const [version, setVersion] = useState("");
  const [checked, setChecked] = useState<string[]>([]);
  const [error, setError] = useState<unknown>(null);
  const allChecked = consent.checklist.length > 0 && consent.checklist.every((c) => checked.includes(c.key));
  const ready = consent.key_ready && consent.retention_fresh && CONSENT_VERSION_RE.test(version) && allChecked;

  async function enable(e: FormEvent) {
    e.preventDefault();
    if (busy || !consent.can_edit || !ready) return;
    setBusy(true);
    setError(null);
    try {
      const changed = await api.setAuditConsent(version, checked);
      if (!active.current) return;
      onChanged(changed);
      setChecked([]);
    } catch (err) {
      if (!active.current) return;
      onRejected(err);
      setError(err);
    } finally {
      if (active.current) setBusy(false);
    }
  }
  async function disable() {
    if (busy || !consent.can_edit || !consent.enabled) return;
    setBusy(true);
    setError(null);
    try {
      const changed = await api.disableAuditConsent();
      if (active.current) onChanged(changed);
    } catch (err) {
      if (!active.current) return;
      onRejected(err);
      setError(err);
    } finally {
      if (active.current) setBusy(false);
    }
  }

  return (
    <section className="card stack" aria-labelledby="leads-consent-h">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="leads-consent-h">Сбор контактов</h2>
        {consent.enabled ? <Badge tone="warn">Включен, версия согласия {consent.version}</Badge> : <Badge>Выключен</Badge>}
      </div>
      <p className="small faint" style={{ margin: 0 }}>
        Контакты хранятся в зашифрованном виде до {consent.retention_days} дней. Каждый показ контакта и скачивание отчета менеджером фиксируются в журнале.
      </p>
      <ul className="stack small" style={{ listStyle: "none", margin: 0, padding: 0 }}>
        <li>{consent.key_ready ? "Ключ шифрования на сервере задан." : "Ключа шифрования на сервере нет: контакты хранить нельзя."}</li>
        <li>
          {consent.retention_fresh
            ? `Очистка по сроку хранения работает: последний прогон ${fmtDateTime(consent.retention_last_run)}.`
            : `Очистка по сроку хранения не отрабатывала последние 48 часов (последний прогон: ${fmtDateTime(consent.retention_last_run)}).`}
        </li>
        <li>Версия согласия: {consent.source === "setting" ? "задана настройкой в админке" : "не задана"}.</li>
      </ul>
      {consent.env_ignored && (
        <Banner kind="info">На сервере осталась старая настройка версии согласия: она сбор не включает, включение только здесь.</Banner>
      )}
      {!consent.can_edit && <Banner kind="info">Включать и выключать сбор контактов может только суперадмин.</Banner>}
      {consent.can_edit && (
        <form className="stack" onSubmit={(e) => void enable(e)} aria-label="Включить сбор контактов">
          <div className="field" style={{ maxWidth: 320 }}>
            <label htmlFor="consent-version">Версия текста согласия (дата, как на сайте)</label>
            <input id="consent-version" className="input" inputMode="numeric" placeholder="2026-12-10" value={version} onChange={(e) => setVersion(e.target.value.trim())} />
          </div>
          <fieldset className="stack" style={{ border: 0, padding: 0, margin: 0 }}>
            <legend className="small">Подтверждаю, что выполнено:</legend>
            {consent.checklist.map((c) => (
              <label key={c.key} className="row small" style={{ alignItems: "flex-start", gap: 8 }}>
                <input
                  type="checkbox"
                  checked={checked.includes(c.key)}
                  onChange={(e) => setChecked((old) => (e.target.checked ? [...old, c.key] : old.filter((k) => k !== c.key)))}
                />
                <span>{c.text}</span>
              </label>
            ))}
          </fieldset>
          <div className="row">
            <button className="btn admin" type="submit" disabled={busy || !ready}>
              {consent.enabled ? "Сменить версию согласия" : "Включить сбор контактов"}
            </button>
            {consent.enabled && (
              <button className="btn" type="button" disabled={busy} onClick={() => void disable()}>
                Выключить сбор
              </button>
            )}
          </div>
          <p className="small faint" style={{ margin: 0 }}>
            Включение пишется в журнал действий. Выключить сбор можно в любой момент: уже собранные заявки остаются и удаляются по сроку.
          </p>
        </form>
      )}
      {error !== null &&
        (isReauth(error) || needsReauth(consent.fresh_until) ? (
          <TotpReauth text={TEAM_REAUTH_TEXT} onDone={onReauth} />
        ) : (
          <Banner kind="crit">{leadErrorText(error)}</Banner>
        ))}
    </section>
  );
}

/** Отзыв согласия: человек написал «удалите мои данные» и назвал контакт. Удаляет все его заявки. */
function RevokeCard({ limit, onDone, onRejected }: {
  limit: number; onDone: (message: string) => void; onRejected: (e: unknown) => void;
}) {
  const api = useApi();
  const active = useActivePanel();
  const [kind, setKind] = useState<"telegram" | "phone">("telegram");
  const [value, setValue] = useState("");
  const [received, setReceived] = useState(todayIso());
  const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function run() {
    setBusy(true);
    setError(null);
    try {
      const r = await api.eraseAuditLeadsByContact(kind, value, received);
      if (!active.current) return;
      setValue("");
      setAsk(false);
      onDone(eraseText(r, limit));
    } catch (err) {
      if (!active.current) return;
      onRejected(err);
      setError(err);
    } finally {
      if (active.current) setBusy(false);
    }
  }
  return (
    <section className="set set-group" aria-labelledby="leads-revoke-h">
      <details className="set-row">
        <summary className="set-head set-only">
          <span>
            <h2 id="leads-revoke-h" className="set-name">Отзыв согласия</h2>
            <span className="small muted">Человек просит удалить свои заявки. Срок: {limit} рабочих дней с получения отзыва.</span>
          </span>
        </summary>
        <div className="set-body stack">
          <p className="small faint" style={{ margin: 0 }}>
            Человек написал, что отзывает согласие. Назовите его контакт, и все его заявки будут удалены безвозвратно.
          </p>
          <form
            className="row"
            style={{ alignItems: "flex-end", flexWrap: "wrap" }}
            onSubmit={(e) => {
              e.preventDefault();
              setAsk(true);
            }}
          >
            <div className="field">
              <label htmlFor="revoke-kind">Тип контакта</label>
              <select id="revoke-kind" className="input" value={kind} onChange={(e) => setKind(e.target.value as "telegram" | "phone")}>
                <option value="telegram">Telegram</option>
                <option value="phone">Телефон</option>
              </select>
            </div>
            <div className="field">
              <label htmlFor="revoke-value">Контакт</label>
              <input id="revoke-value" className="input" value={value} placeholder={kind === "telegram" ? "@имя" : "+79990000000"} maxLength={64} onChange={(e) => setValue(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="revoke-date">Отзыв получен</label>
              <input id="revoke-date" className="input" type="date" value={received} max={todayIso()} onChange={(e) => setReceived(e.target.value)} />
            </div>
            <button className="btn" type="submit" disabled={busy || !value.trim() || !received}>
              Найти и удалить
            </button>
          </form>
          {ask && (
            <Banner kind="warn">
              Удалить все заявки с этим контактом? Это нельзя отменить.
              <span className="row" style={{ marginTop: 10 }}>
                <button className="btn danger sm" type="button" disabled={busy} onClick={() => void run()}>
                  Да, удалить
                </button>
                <button className="btn sm" type="button" disabled={busy} onClick={() => setAsk(false)}>
                  Отмена
                </button>
              </span>
            </Banner>
          )}
          {error !== null && <Banner kind="crit">{leadErrorText(error)}</Banner>}
        </div>
      </details>
    </section>
  );
}

/** siteAudit: человеку открыт и «Аудит для продаж», ссылка на него стоит у заголовка. */
export default function Leads({ siteAudit = false }: { siteAudit?: boolean }) {
  const api = useApi();
  const [board, setBoard] = useState(savedBoard);
  const [settings, setSettings] = useState(false);
  const [savingConsent, setSavingConsent] = useState(false);
  const [filter, setFilter] = useState<"" | LeadStatus>("");
  const [sales, setSales] = useState<ActiveSales | null>(null);
  const [query, setQuery] = useState<SalesQuery>({});
  const draftGuard = useRef<(() => boolean) | null>(null);
  const [selected, setSelected] = useState<AuditLead | null>(null);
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
  const loadedFor = useRef<string | null>(null);
  const status = board ? undefined : filter || undefined;
  const navigationBusy = more || savingConsent || (!!busy && busy !== "reveal");

  const resetView = useCallback(() => {
    generation.current++;
    setSavingConsent(false);
    setBusy(null);
    setShown({});
    setSelected(null);
    setAskErase(null);
    setNotice(null);
    setActionError(null);
  }, []);

  const failPage = useCallback((e: unknown) => {
    resetView();
    setMore(false);
    setItems([]);
    setPage(null);
    setSales(null);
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
      setSelected(null);
      setBusy(null);
      setShown({});
      setAskErase(null);
      setActionError(null);
      setMore(!!before);
      if (!before) setState("loading");
      try {
        const params = { status, before };
        const [index, c] = await Promise.all([
          api.getSales?.({ ...query, ...params }),
          before ? Promise.resolve(null) : api.getAuditConsent(),
        ]);
        if (generation.current !== current) return;
        const account = index?.enabled ? index.me : null;
        if (before && loadedFor.current !== account) throw new ApiRequestError("account_changed", 409);
        const p = index?.enabled ? index.page : await api.listAuditLeads(params);
        if (generation.current !== current) return;
        loadedFor.current = account;
        setSales((old) => index?.enabled
          ? { ...index, summaries: before && old ? { ...old.summaries, ...index.summaries } : index.summaries }
          : null);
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
    [api, status, query, failPage],
  );

  const onLeadRejected = useCallback((e: unknown) => {
    if (denied(e)) {
      failPage(e);
    } else if (e instanceof ApiRequestError && (e.status === 404 ||
      (e.status === 409 && (e.code === "lead_changed" || e.code === "stale_sale")))) {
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
    if (settings === next || navigationBusy || draftGuard.current?.() === false) return false;
    setSettings(next);
    // Быстрый возврат в настройки не должен показывать прежние права до ответа сервера.
    if (state !== "loading") {
      resetView();
      if (!next) void load();
    }
    return true;
  }

  function switchView(showBoard: boolean) {
    if (showBoard === board || navigationBusy || draftGuard.current?.() === false) return;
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
      saveBlob(file, `echo-ai-audit-${l.domain.replace(/[^a-z0-9.-]/gi, "_")}.pdf`);
      setNotice(`Скачивание отчета для ${l.domain} началось. Отправьте файл вручную согласованным способом.`);
    }
  }
  async function advance(l: AuditLead) {
    if (busy || more || (daysLeft(l.expires_at) ?? 1) <= 0) return;
    const step = nextStatus(l.status);
    if (!step || draftGuard.current?.() === false) return;
    const r = await act(l, (at) => api.setAuditLeadStatus(l.id, step.to, at));
    if (r) {
      // До взятия в работу посетитель еще мог заменить контакт.
      setShown({});
      setAskErase(null);
      if (board && r.status) {
        setNotice(`${r.domain}. Статус «${STATUS_LABEL[r.status]}».`);
        window.requestAnimationFrame?.(() => document.getElementById(`lead-card-${r.id}`)?.focus());
      }
      if (sales || status || !l.status || !r.status) {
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
    const canDownload = l.contact_kind === "phone" && l.consent_version && !expired &&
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
        {l.checked_at && <div className="faint small">Проверка {fmtDateTime(l.checked_at)}</div>}
        {l.claimed && <div className="faint small">Отчет в кабинете клиента</div>}
        {sales && <SalesSummary index={sales} id={l.id} />}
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
          {sales && !expired && l.contact_kind === "phone" && l.consent_version && (l.status === "in_work" || l.status === "done") && (
            <button type="button" className="btn sm" disabled={!!busy || more}
              aria-expanded={selected?.id === l.id} onClick={() => {
                if (draftGuard.current?.() === false) return;
                setShown({});
                setAskErase(null);
                setSelected(selected?.id === l.id ? null : l);
              }}>
              Переговоры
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
                  disabled={navigationBusy} onChange={(e) => {
                    if (draftGuard.current?.() !== false) setFilter(e.target.value as "" | LeadStatus);
                  }}>
                  {FILTERS.map((f) => <option key={f.id} value={f.id}>{f.label}</option>)}
                </select>
              </div>
            )}
          </div>
          {sales && <SalesFilters index={sales} query={query} change={(next) => {
            if (draftGuard.current?.() !== false) setQuery(next);
          }} disabled={navigationBusy} />}
          {sales && selected && (
            <SalesPanel key={`${selected.id}:${selected.lead_at}`} lead={selected} index={sales} close={() => setSelected(null)}
              refresh={() => void load()} onRejected={onLeadRejected} draftGuard={draftGuard} />
          )}
          {notice && <div role="status"><Banner kind="info">{notice}</Banner></div>}
          {actionError !== null && <Banner kind="crit">{leadErrorText(actionError)}</Banner>}
          {board && counts ? (
            <LeadsBoard rows={rows} counts={counts} busy={!!busy || more} onAdvance={(lead) => void advance(lead)} />
          ) : items.length === 0 ? (
            <EmptyState title="Нет данных">{(sales && (query.owner || query.due || query.result)) || (counts && counts.total > 0) ? "По этому условию заявок нет." : "Заявок пока нет: сбор контактов выключен или никто не оставил контакт."}</EmptyState>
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
              <button className="btn" disabled={!!busy || more} onClick={() => {
                if (draftGuard.current?.() !== false) void load(page.next_before ?? undefined);
              }}>
                {more ? "Загружаем…" : "Показать более старые"}
              </button>
            </div>
          )}
          {page && <RevokeCard onRejected={onRejected} limit={page.revoke_working_days} onDone={(message) => { setNotice(message); void load(); }} />}
        </section>
      )}
      {state === "ready" && settings && consent && (
        <section className="stack" role="tabpanel" id="leads-settings" aria-labelledby="leads-tab-settings">
          <div className="card stack">
            <h2>Как поступает заявка</h2>
            <ol className="stack small" style={{ margin: 0, paddingLeft: 20 }}>
              <li>Посетитель вводит адрес сайта и видит открытую треть отчета.</li>
              <li>При включенном сборе он может оставить номер телефона и дать согласие. После этого ему открывается полный отчет, а заявка появляется у менеджера.</li>
              <li>Возьмите заявку в работу, откройте телефон и позвоните. Уточните сайт и согласуйте, куда отправить полный отчет.</li>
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
