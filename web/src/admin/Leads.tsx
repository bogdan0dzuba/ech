import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import type { AuditConsent, AuditLead, AuditLeadPage, LeadErase, LeadStatus } from "../api/types";
import { Badge, Banner, EmptyState, ErrorState, LoadingBlock, PageHead } from "../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { fmtDateTime, isAdminOnly, isReauth, isSectionClosed } from "./aiKeys";
import { CONSENT_VERSION_RE, daysLeft, KIND_LABEL, leadErrorText, nextStatus, STATUS_LABEL, todayIso } from "./leads";
import LeadsBoard, { STAGES, type LeadRow } from "./LeadsBoard";
import { saveBlob } from "./ledger";
import SalesPanel, { SalesFilters, SalesSummary } from "./SalesPanel";
import type { ActiveSales, SalesQuery } from "./salesTypes";
import { needsReauth, TEAM_REAUTH_TEXT } from "./team";
import { TotpReauth } from "./Totp";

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

/** Сбор контактов: чего не хватает, включение для версии согласия (только суперадмин со свежим входом), выключение. */
function ConsentCard({ consent, onChanged, onReauth, busy, setBusy }: {
  consent: AuditConsent; onChanged: (c: AuditConsent) => void; onReauth: () => void;
  busy: boolean; setBusy: (value: boolean) => void;
}) {
  const api = useApi();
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
      onChanged(await api.setAuditConsent(version, checked));
      setChecked([]);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }
  async function disable() {
    if (busy || !consent.can_edit || !consent.enabled) return;
    setBusy(true);
    setError(null);
    try {
      onChanged(await api.disableAuditConsent());
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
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
        <Banner kind="info">На сервере задана переменная ECHO_AUDIT_CONSENT_VERSION: она сбор не включает, включение только здесь.</Banner>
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
function RevokeCard({ limit, onDone }: { limit: number; onDone: (message: string) => void }) {
  const api = useApi();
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
      setValue("");
      setAsk(false);
      onDone(eraseText(r, limit));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="card stack" aria-labelledby="leads-revoke-h">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="leads-revoke-h">Отзыв согласия</h2>
      </div>
      <p className="small faint" style={{ margin: 0 }}>
        Человек написал, что отзывает согласие. Назовите его контакт, и все его заявки будут удалены безвозвратно. Срок: {limit} рабочих дней с получения отзыва.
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
    </section>
  );
}

export default function Leads() {
  const api = useApi();
  const [board, setBoard] = useState(false);
  const [settings, setSettings] = useState(false);
  const [savingConsent, setSavingConsent] = useState(false);
  const [filter, setFilter] = useState<"" | LeadStatus>("");
  const [sales, setSales] = useState<ActiveSales | null>(null);
  const [query, setQuery] = useState<SalesQuery>({});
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

  const load = useCallback(
    async (before?: string) => {
      setSelected(null);
      if (before) setMore(true);
      else {
        setState("loading");
        setShown({});
        setAskErase(null);
      }
      try {
        const params = { status: filter || undefined, before };
        const [index, c] = await Promise.all([
          api.getSales?.({ ...query, ...params }),
          before ? Promise.resolve(null) : api.getAuditConsent(),
        ]);
        const p = index?.enabled ? index.page : await api.listAuditLeads(params);
        setSales((old) => index?.enabled
          ? { ...index, summaries: before && old ? { ...old.summaries, ...index.summaries } : index.summaries }
          : null);
        setPage(p);
        setItems((old) => (before ? [...old, ...p.items] : p.items));
        if (c) setConsent(c);
        setState("ready");
        setError(null);
      } catch (e) {
        setError(e);
        if (!before) setState("error");
      } finally {
        setMore(false);
      }
    },
    [api, filter, query],
  );
  useEffect(() => {
    void load();
  }, [load]);

  function resetView() {
    setShown({});
    setSelected(null);
    setAskErase(null);
    setNotice(null);
    setActionError(null);
  }

  function switchTab(next: boolean) {
    if (settings === next || busy || more || savingConsent) return;
    resetView();
    setSettings(next);
  }

  function switchView(showBoard: boolean) {
    if (showBoard === board) return;
    resetView();
    setFilter("");
    setBoard(showBoard);
  }

  async function act<T>(id: string, fn: () => Promise<T>): Promise<T | null> {
    setBusy(id);
    setActionError(null);
    setNotice(null);
    try {
      return await fn();
    } catch (e) {
      setActionError(e);
      return null;
    } finally {
      setBusy(null);
    }
  }
  function hide(id: string) {
    setShown((old) => {
      const next = { ...old };
      delete next[id];
      return next;
    });
  }
  async function reveal(id: string) {
    const r = await act(id, () => api.revealAuditLead(id));
    if (r) setShown((old) => ({ ...old, [id]: r.value }));
  }
  async function download(l: AuditLead) {
    const file = await act(l.id, () => api.getAuditLeadPdf(l.id));
    if (file) {
      saveBlob(file, `echo-ai-audit-${l.domain.replace(/[^a-z0-9.-]/gi, "_")}.pdf`);
      setNotice(`Скачивание отчета для ${l.domain} началось. Отправьте файл вручную согласованным способом.`);
    } else {
      setShown({});
    }
  }
  async function advance(l: AuditLead) {
    if (busy || (daysLeft(l.expires_at) ?? 1) <= 0) return;
    const step = nextStatus(l.status);
    if (!step) return;
    const r = await act(l.id, () => api.setAuditLeadStatus(l.id, step.to));
    if (r) {
      // До взятия в работу посетитель еще мог заменить контакт.
      setShown({});
      setAskErase(null);
      if (board && r.status) {
        setNotice(`${r.domain}. Статус «${STATUS_LABEL[r.status]}».`);
        window.requestAnimationFrame?.(() => document.getElementById(`lead-card-${r.id}`)?.focus());
      }
      if (sales || filter || !l.status || !r.status) {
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
    const r = await act(l.id, () => api.eraseAuditLead(l.id, { reason: "revocation" }));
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
      <button className="btn sm" disabled={!!busy || expired} onClick={() => void advance(l)}>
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
            <button className="btn sm" disabled={!!busy || expired || l.contact_readable === false} onClick={() => void reveal(l.id)}>
              Показать контакт
            </button>
          ) : (
            <button className="btn sm" onClick={() => hide(l.id)}>Скрыть</button>
          )}
          {canDownload && (
            <button className="btn admin sm" disabled={!!busy} onClick={() => void download(l)}>
              Скачать полный PDF
            </button>
          )}
          {sales && !expired && l.contact_kind === "phone" && l.consent_version && (l.status === "in_work" || l.status === "done") && (
            <button type="button" className="btn sm" disabled={!!busy}
              aria-expanded={selected?.id === l.id} onClick={() => {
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
              <button className="btn danger sm" disabled={!!busy} onClick={() => void erase(l)}>
                Да, удалить
              </button>
              <button className="btn sm" onClick={() => setAskErase(null)}>
                Отмена
              </button>
            </>
          ) : (
            <button className="btn sm" disabled={!!busy} onClick={() => setAskErase(l.id)}>
              Удалить
            </button>
          )}
        </span>
      ),
    };
  });

  return (
    <div className="stack-lg">
      <PageHead title="Заявки аудита" />
      {state === "loading" && <LoadingBlock rows={4} label="Загружаем заявки" />}
      {state === "error" && <ErrorState title="Не удалось загрузить заявки" hint={leadErrorText(error)} onRetry={() => void load()} />}
      {state === "ready" && (
        <div className="row" role="tablist" aria-label="Разделы заявок аудита">
          {(["work", "settings"] as const).map((id) => {
            const active = settings === (id === "settings");
            return (
              <button key={id} type="button" className={active ? "btn admin" : "btn"} role="tab"
                id={`leads-tab-${id}`} aria-controls={`leads-${id}`} aria-selected={active} tabIndex={active ? 0 : -1}
                disabled={!!busy || more || savingConsent}
                onClick={() => switchTab(id === "settings")}
                onKeyDown={(e) => {
                  if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
                  e.preventDefault();
                  const next = e.key === "End" || (e.key !== "Home" && !settings);
                  switchTab(next);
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
          <div className="panel-title" style={{ marginBottom: 0 }}>
            <h2 id="leads-list-h">Заявки</h2>
            {counts && (
              <span className="small faint">
                Всего {counts.total}: новых {counts.new}, в работе {counts.in_work}, обработанных {counts.done}
              </span>
            )}
          </div>
          <div className="row" style={{ justifyContent: "space-between" }}>
            <div className="row" role="group" aria-label="Вид заявок" style={{ gap: 6 }}>
              <button type="button" className={board ? "btn sm" : "btn sm admin"} aria-pressed={!board}
                disabled={!!busy || more} onClick={() => switchView(false)}>Список</button>
              <button type="button" className={board ? "btn sm admin" : "btn sm"} aria-pressed={board}
                disabled={!!busy || more} onClick={() => switchView(true)}>Доска</button>
            </div>
            {!board && (
              <div className="row">
                <label htmlFor="leads-filter">Показать</label>
                <select id="leads-filter" className="input" style={{ width: "auto" }} value={filter}
                  disabled={!!busy || more} onChange={(e) => setFilter(e.target.value as "" | LeadStatus)}>
                  {FILTERS.map((f) => <option key={f.id} value={f.id}>{f.label}</option>)}
                </select>
              </div>
            )}
          </div>
          {sales && <SalesFilters index={sales} query={query} change={setQuery} disabled={!!busy || more} />}
          {sales && selected && (
            <SalesPanel key={selected.id} lead={selected} index={sales} close={() => setSelected(null)} refresh={() => void load()} />
          )}
          {notice && <div role="status"><Banner kind="info">{notice}</Banner></div>}
          {actionError !== null && <Banner kind="crit">{leadErrorText(actionError)}</Banner>}
          {board && counts ? (
            <LeadsBoard rows={rows} counts={counts} busy={!!busy} onAdvance={(lead) => void advance(lead)} />
          ) : items.length === 0 ? (
            <EmptyState title="Нет данных">{(sales && (query.owner || query.due || query.result)) || (counts && counts.total > 0) ? "По этому условию заявок нет." : "Заявок пока нет: сбор контактов выключен или никто не оставил контакт."}</EmptyState>
          ) : (
            <div className="table-wrap">
              <table className="t">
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
                      <td className="nowrap">{fmtDateTime(l.lead_at)}</td>
                      <td>{l.domain}{details}</td>
                      <td>{contact}</td>
                      <td>{l.status ? <Badge tone={l.status === "new" ? "accent" : l.status === "done" ? "ok" : "warn"}>{STATUS_LABEL[l.status]}</Badge> : "нет данных"}</td>
                      <td className="nowrap small">{expiry}</td>
                      <td>{actions}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {page?.next_before && (
            <div>
              <button className="btn" disabled={more} onClick={() => void load(page.next_before ?? undefined)}>
                {more ? "Загружаем…" : "Показать более старые"}
              </button>
            </div>
          )}
          {page && <RevokeCard limit={page.revoke_working_days} onDone={(message) => { setNotice(message); void load(); }} />}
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
            busy={savingConsent} setBusy={setSavingConsent} />
        </section>
      )}
    </div>
  );
}
