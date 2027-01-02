import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type AuditConsent, type AuditLead } from "../api/types";
import { Badge, Banner, ErrorState, LoadingBlock, PageHead } from "../ui/kit";
import AddLead, { EMPTY_LEAD } from "./AddLead";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { isAdminOnly, isReauth, isSectionClosed } from "./aiKeysModel";
import LeadContact from "./LeadContact";
import { ConsentCard, RevokeCard } from "./LeadConsent";
import Leads from "./Leads";
import LeadsBoard from "./LeadsBoard";
import { STATUS_LABEL } from "./leadsModel";
import SaleCard, { ResultBadge } from "./SaleCard";
import { dayText, filterQuery, FILTERS, hasTalks, isExpired, isWorkable, personName, salesErrorText, STAGE_TONE, whenText } from "./salesModel";
import type { ActiveSales, SiteFunnel } from "./salesTypes";
import "./Sales.css";

const BOARD_KEY = "echo.admin.leads.view";
function savedBoard() {
  try {
    return sessionStorage.getItem(BOARD_KEY) === "board";
  } catch {
    return false;
  }
}

/** Доступ пропал или вошел другой человек: на экране не остается ничего. Чужая заметка сюда не относится. */
const denied = (e: unknown) => e instanceof ApiRequestError && !isReauth(e) && e.code !== "not_your_note" &&
  (e.status === 401 || e.status === 403 || e.code === "account_changed");
const gone = (e: unknown) => e instanceof ApiRequestError && (e.code === "lead_changed" || (e.status === 404 && e.code !== "note_not_found"));

/** Следующая страница поверх прежней: строки по порядку, имена и заметки вместе. */
const joined = (old: ActiveSales, next: ActiveSales): ActiveSales => ({
  ...next, names: { ...old.names, ...next.names }, notes: { ...old.notes, ...next.notes }, summaries: { ...old.summaries, ...next.summaries },
  page: { ...next.page, items: [...old.page.items, ...next.page.items] },
});

/** «Продажи»: заявки списком или доской, карточка заявки, заявка вручную. Пока раздел выключен на сервере, открывается
 * прежний список «Заявки аудита». siteAudit: человеку открыт и «Аудит для продаж». */
export default function Sales({ siteAudit = false }: { siteAudit?: boolean }) {
  const api = useApi();
  const [params, setParams] = useSearchParams();
  const openId = params.get("lead");
  const addSite = params.get("add");
  const [board, setBoard] = useState(savedBoard);
  const [filter, setFilter] = useState("");
  const [typed, setTyped] = useState("");
  const [q, setQ] = useState("");
  const [index, setIndex] = useState<ActiveSales | null>(null);
  const [items, setItems] = useState<AuditLead[]>([]);
  const [state, setState] = useState<"loading" | "ready" | "off" | "error">("loading");
  const [error, setError] = useState<unknown>(null);
  const [actionError, setActionError] = useState<unknown>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [draft, setDraft] = useState(EMPTY_LEAD);
  const [settings, setSettings] = useState(false);
  const [busy, setBusy] = useState(false);
  const [more, setMore] = useState(false);
  const [card, setCard] = useState<AuditLead | null>(null);
  const [toResult, setToResult] = useState(false);

  const guard = useRef<(() => boolean) | null>(null);
  const generation = useRef(0);
  const me = useRef<string | null>(null);
  const shown = useRef(0); // сколько строк на экране: тихое обновление возвращает столько же
  const phase = useRef(state);
  const cardId = useRef<string | null>(null);
  const closedId = useRef<string | null>(null); // закрыли сами, адрес еще прежний: заново не открываем
  const changed = useRef(false); // в карточке что-то записали: список перечитываем
  const picked = useRef<AuditLead | null>(null); // заявка, которую открывают, даже если в списке ее нет
  const lastCard = useRef<string | null>(null);

  // setParams новая после каждого перехода: через ref, иначе карточка перечитывала бы себя при смене адреса
  const goTo = useRef(setParams);
  goTo.current = setParams;
  const setLeadParam = useCallback((id: string | null, replace = false) => {
    if (!id) closedId.current = cardId.current;
    goTo.current((old) => {
      const next = new URLSearchParams(old);
      if (id) next.set("lead", id);
      else next.delete("lead");
      return next;
    }, { replace });
  }, []);

  const failPage = useCallback((e: unknown) => {
    generation.current++;
    setItems([]);
    setIndex(null);
    setCard(null);
    setAdding(false);
    setDraft(EMPTY_LEAD);
    setSettings(false);
    setBusy(false);
    setMore(false);
    setNotice(null);
    setError(e);
    setState("error");
  }, []);

  shown.current = items.length;
  phase.current = state;
  cardId.current = card?.id ?? null;

  /** quiet: строки остаются на месте, пока не придут новые, и список не укорачивается до первой страницы. */
  const load = useCallback(async ({ before, quiet = false }: { before?: string; quiet?: boolean } = {}) => {
    const current = ++generation.current;
    setActionError(null);
    setMore(!!before);
    if (!before && !quiet) setState("loading");
    try {
      const read = (from?: string) => api.getSales({ ...filterQuery(filter, me.current), q, before: from });
      let got = await read(before);
      if (generation.current !== current) return;
      if (!got.enabled) return setState("off");
      if (before && me.current !== got.me) throw new ApiRequestError("account_changed", 409);
      me.current = got.me;
      while (quiet && got.page.next_before && got.page.items.length < shown.current) {
        const next = await read(got.page.next_before);
        if (generation.current !== current) return;
        if (!next.enabled) return setState("off");
        if (next.me !== got.me) throw new ApiRequestError("account_changed", 409);
        got = joined(got, next);
      }
      const page = got;
      setIndex((old) => (before && old ? joined(old, page) : page));
      setItems((old) => (before ? [...old, ...page.page.items] : page.page.items));
      setError(null);
      setState("ready");
    } catch (e) {
      if (generation.current !== current) return;
      if (denied(e)) failPage(e);
      else if (before || (quiet && phase.current !== "loading")) setActionError(e);
      else { // обрыв связи или лимит: форма новой заявки и открытая карточка остаются
        setItems([]);
        setError(e);
        setState("error");
      }
    } finally {
      if (generation.current === current) setMore(false);
    }
  }, [api, filter, q, failPage]);
  useEffect(() => {
    void load();
    return () => { generation.current++; };
  }, [load]);

  useEffect(() => {
    if (typed.trim() === q) return;
    const timer = window.setTimeout(() => setQ(typed.trim()), 350);
    return () => window.clearTimeout(timer);
  }, [typed, q]);

  /** Ответ на запись пришел, когда на экране уже другое (сменили отбор, закрыли карточку): список перечитываем,
   * неудачу называем. Открытую сейчас карточку не трогаем. e = null: запись прошла. mild: закрыт другой раздел, не заявки. */
  const latest = useRef(load);
  latest.current = load;
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);
  const settle = useCallback((domain: string, e: unknown, mild = false) => {
    if (!alive.current) return;
    if (denied(e) && !mild) return failPage(e);
    if (e !== null) setNotice(`${domain}: ${salesErrorText(e)}`);
    if (cardId.current) changed.current = true;
    else void latest.current({ quiet: true });
  }, [failPage]);

  /** true: разобрались здесь, повторять действие нельзя. */
  const reject = useCallback((e: unknown): boolean => {
    if (denied(e)) {
      failPage(e);
      return true;
    }
    if (!gone(e)) return false;
    // Не повторяем действие над новой заявкой, даже если у нее тот же идентификатор.
    changed.current = false;
    setCard(null);
    setLeadParam(null, true);
    setNotice("Заявка изменилась или удалена. Действие отменено, список обновлен.");
    void load();
    return true;
  }, [failPage, load, setLeadParam]);

  // Какая карточка открыта, говорит адрес: «Назад» браузера возвращает к списку. Несохраненный текст спрашивает guard.
  useEffect(() => {
    if (!openId) closedId.current = null;
    if ((card?.id ?? null) === openId || (!card && openId === closedId.current)) return;
    if (card && guard.current?.() === false) {
      setLeadParam(card.id);
      return;
    }
    const next = openId ? (picked.current?.id === openId ? picked.current : items.find((l) => l.id === openId)) : undefined;
    if (openId && !next && state !== "ready") return;
    if (openId && !next) {
      setLeadParam(null, true);
      setNotice((old) => old ?? "Этой заявки нет среди последних. Найдите ее поиском.");
    }
    picked.current = null;
    setCard(next ?? null);
    if (card && changed.current) {
      changed.current = false;
      void load({ quiet: true });
    }
  }, [openId, card, items, state, load, setLeadParam]);
  // «В заявки» из «Аудита для продаж»: форма открыта, сайт подставлен. Из адреса убираем, чтобы обновление страницы ее не открывало.
  useEffect(() => {
    if (!addSite || !index) return;
    setAdding(true);
    setDraft({ ...EMPTY_LEAD, site: addSite, given: addSite });
    goTo.current((old) => {
      const next = new URLSearchParams(old);
      next.delete("add");
      return next;
    }, { replace: true });
  }, [addSite, index]);
  // Вернулись к списку: фокус на той же заявке, браузер сам прокрутит к ней
  useLayoutEffect(() => {
    if (card) lastCard.current = card.id;
    else if (lastCard.current && state === "ready") {
      document.getElementById(`lead-open-${lastCard.current}`)?.focus();
      lastCard.current = null;
    }
  }, [card, state]);

  function open(lead: AuditLead, result = false) {
    picked.current = lead;
    setNotice(null);
    setToResult(result);
    setLeadParam(lead.id);
  }
  const patchCard = useCallback((change: Partial<AuditLead>) => {
    changed.current = true;
    setCard((old) => old && { ...old, ...change });
  }, []);

  /** Следующий этап прямо из списка. Закрыть заявку, которую ведут, можно только в карточке: там результат. */
  async function advance(lead: AuditLead) {
    if (busy || more || isExpired(lead)) return;
    if (lead.status === "in_work" && isWorkable(lead)) return open(lead, true);
    const to = lead.status === "in_work" ? "done" : "in_work";
    const current = generation.current;
    setBusy(true);
    setActionError(null);
    setNotice(null);
    try {
      if (!lead.lead_at) throw new ApiRequestError("lead_changed", 409);
      const value = await api.setAuditLeadStatus(lead.id, to, lead.lead_at);
      if (generation.current !== current) return settle(value.domain, null);
      setItems((old) => old.map((l) => (l.id === value.id ? value : l)));
      setNotice(`${value.domain}: ${to === "in_work" ? "в работе у вас" : "обработана"}.`);
      void load({ quiet: true });
    } catch (e) {
      if (generation.current !== current) return settle(lead.domain, e);
      // Пока ждали ответ, открыли другую заявку: ее карточку и набранный в ней текст не трогаем
      if (!denied(e) && cardId.current) changed.current = true;
      else if (e instanceof ApiRequestError && e.code === "bad_transition") {
        setNotice(`${lead.domain}: ${salesErrorText(e)}`);
        void load({ quiet: true });
      } else if (!reject(e)) setActionError(e);
    } finally {
      setBusy(false);
    }
  }

  function switchView(next: boolean) {
    if (next === board) return;
    setBoard(next);
    if (filter.startsWith("status:")) setFilter(""); // на доске этапы стоят колонками
    try {
      sessionStorage.setItem(BOARD_KEY, next ? "board" : "list");
    } catch {
      // При закрытом хранилище выбор действует до выхода из раздела.
    }
  }
  const reset = () => {
    setTyped("");
    setQ("");
    setFilter("");
  };

  if (state === "off") return <Leads siteAudit={siteAudit} />;
  if (state === "error" && isAdminOnly(error)) return <AdminOnlyNotice />;
  if (state === "error" && isSectionClosed(error)) return <SectionClosedNotice />;
  if (card && index) return (
    <SaleCard key={card.id} lead={card} index={index} toResult={toResult} guard={guard} onLead={patchCard} onRejected={reject} onLate={settle}
      onBack={() => setLeadParam(null)} onErased={() => {
        changed.current = false;
        setCard(null);
        setLeadParam(null, true);
        setNotice(`Заявка ${card.domain} удалена.`);
        void load();
      }} />
  );
  if (settings) return (
    <SalesSettings limit={index?.page.revoke_working_days ?? 10} onRejected={reject} onBack={() => setSettings(false)}
      onErased={() => void load({ quiet: true })} />
  );

  const counts = index?.page.counts;
  const narrowed = !!filter || !!q;
  const row = (lead: AuditLead) => ({ lead, expired: isExpired(lead) });
  const view = index && ((lead: AuditLead) => <LeadLine key={`${lead.id}:${lead.lead_at}`} lead={lead} index={index} board={board}
    busy={busy || more} onOpen={(result) => open(lead, result)} onAdvance={() => void advance(lead)} onRejected={reject} />);
  return (
    <div className="stack-lg">
      <PageHead title="Продажи">
        {siteAudit && <Link className="btn" to="/admin/site-audit">Аудит для продаж</Link>}
        {!adding && index && <button type="button" className="btn primary" onClick={() => setAdding(true)}>Добавить заявку</button>}
      </PageHead>
      {adding && <AddLead draft={draft} setDraft={setDraft} onRejected={reject} onClose={() => { setAdding(false); setDraft(EMPTY_LEAD); }}
        onAdded={(lead) => { setAdding(false); setDraft(EMPTY_LEAD); changed.current = true; open(lead); }}
        onFind={(site) => { setAdding(false); setFilter(""); setTyped(site); setQ(site); }} />}
      <section className="card stack" aria-labelledby="sales-h">
        <div className="sales-bar">
          <h2 id="sales-h">Заявки{counts && <span className="faint"> {counts.total}</span>}</h2>
          <input type="search" className="input" aria-label="Поиск заявок" placeholder="Сайт, сотрудник, заметка" maxLength={100}
            value={typed} onChange={(e) => setTyped(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") setQ(typed.trim()); }} />
          <select className="input" aria-label="Отбор заявок" value={filter} onChange={(e) => setFilter(e.target.value)}>
            {FILTERS.filter((g) => !board || !g.boardless).map((g) => {
              const list = g.items.map(([id, label]) => <option key={id} value={id} disabled={id === "owner:me" && !index}>{label}</option>);
              return g.group ? <optgroup key={g.group} label={g.group}>{list}</optgroup> : list;
            })}
            {index && index.staff.some((id) => id !== index.me) && (
              <optgroup label="Сотрудник">
                {index.staff.filter((id) => id !== index.me).map((id) => <option key={id} value={`owner:${id}`}>{personName(index, id)}</option>)}
              </optgroup>
            )}
          </select>
          <div className="seg" role="group" aria-label="Вид заявок">
            <button type="button" aria-pressed={!board} onClick={() => switchView(false)}>Список</button>
            <button type="button" aria-pressed={board} onClick={() => switchView(true)}>Доска</button>
          </div>
        </div>
        {notice && <div role="status"><Banner kind="info">{notice}</Banner></div>}
        {actionError !== null && <Banner kind="crit">{salesErrorText(actionError)}</Banner>}
        {state === "error" ? <ErrorState title="Не удалось загрузить заявки" hint={salesErrorText(error)} onRetry={() => void load()} />
          : state === "loading" || !view || !counts ? <LoadingBlock rows={4} label="Загружаем заявки" />
          : items.length === 0 ? (
            <p className="muted">
              {narrowed ? "Ничего не найдено. " : "Заявок пока нет. Кто позвонил или написал, того добавьте сами."}
              {narrowed && <button type="button" className="lead-link" onClick={reset}>Сбросить отбор</button>}
            </p>
          ) : board ? (
            <LeadsBoard rows={items.map(row)} counts={counts} busy={busy || more} onAdvance={(lead) => void advance(lead)}
              hint="Карточку можно перетащить за точки на следующий этап." card={({ lead }, grip) => <>{grip && <div className="sale-grip">{grip}</div>}{view(lead)}</>} />
          ) : <ul className="sales-list" aria-label="Заявки">{items.map((lead) => <li key={lead.id}>{view(lead)}</li>)}</ul>}
        {state === "ready" && index?.page.next_before && (
          <div><button type="button" className="btn" disabled={busy || more} onClick={() => void load({ before: index.page.next_before ?? undefined })}>
            {more ? "Загружаем…" : "Показать более старые"}
          </button></div>
        )}
      </section>
      {index?.site && <SiteChecks site={index.site} today={index.today} />}
      {index && <div><button type="button" className="lead-link" onClick={() => setSettings(true)}>Настройки и отзыв согласия</button></div>}
    </div>
  );
}

/** Воронка с формы echo-ai.tech: где люди останавливаются и чьи сайты проверили, но контакт не оставили. */
function SiteChecks({ site, today }: { site: SiteFunnel; today: string }) {
  return (
    <section className="card stack" aria-labelledby="site-checks-h">
      <h2 id="site-checks-h">Диагностика на сайте <span className="faint">за {site.days} дней</span></h2>
      {site.checked === 0 ? <p className="muted">Сайты пока не проверяли.</p> : (
        <dl className="site-funnel">
          <div><dt>Запустили проверку</dt><dd>{site.runs}</dd></div>
          <div><dt>Проверили сайтов</dt><dd>{site.checked}</dd></div>
          <div><dt>Увидели отчет</dt><dd>{site.shown}</dd></div>
          <div><dt>Оставили контакт</dt><dd>{site.leads}</dd></div>
        </dl>
      )}
      {site.without.length > 0 && (
        <details>
          <summary>Без контакта: последние {site.without.length}</summary>
          <ul className="site-checks">
            {site.without.map((s) => (
              <li key={s.domain}><b>{s.domain}</b><span className="small faint">{whenText(s.at, today)}{!s.shown && ", отчета не увидели"}{s.page && ` · ${s.page}`}</span></li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

/** Одна заявка в списке и на доске. */
function LeadLine({ lead, index, board, busy, onOpen, onAdvance, onRejected }: {
  lead: AuditLead; index: ActiveSales; board: boolean; busy: boolean;
  onOpen: (result: boolean) => void; onAdvance: () => void; onRejected: (e: unknown) => boolean;
}) {
  const talk = index.summaries[lead.id];
  const notes = index.notes[lead.id];
  const talks = hasTalks(lead);
  const late = !!talk?.next_on && talk.next_on < index.today;
  const expired = isExpired(lead);
  return (
    <div className="sale-line">
      <div className="sale-who">
        <button type="button" id={`lead-open-${lead.id}`} className="lead-link sale-site" onClick={() => onOpen(false)}>{lead.domain}</button>
        <span className="small faint nowrap">{whenText(lead.lead_at, index.today)}</span>
        {lead.page && <span className="small faint">{lead.page}</span>}
        {lead.test && <Badge>Тест</Badge>}
      </div>
      <LeadContact lead={lead} onRejected={onRejected} />
      {!board && <div>{lead.status ? <Badge tone={STAGE_TONE[lead.status]}>{STATUS_LABEL[lead.status]}</Badge> : <span className="small faint">нет данных</span>}</div>}
      <div className="sale-next">
        {lead.status === "in_work" && talk?.result && <ResultBadge result={talk.result} reason={null} />}
        {(talk?.next_on || talk?.step) && (
          <div>
            {talk.next_on && <b className={late ? "lead-late" : undefined}>{dayText(talk.next_on, index.today)}</b>}
            {talk.next_on && talk.step && " · "}{talk.step}
          </div>
        )}
        {notes?.last && <div className="small muted sale-excerpt">{notes.last}</div>}
        {talks && <button type="button" className="lead-link small" onClick={() => onOpen(false)}>{notes?.count ? `Заметки · ${notes.count}` : "Добавить заметку"}</button>}
      </div>
      <div className="sale-end">
        {isWorkable(lead) && <span className="small faint">{personName(index, talk?.owner_id ?? null)}</span>}
        {expired ? <span className="small faint">Срок хранения вышел</span>
          : lead.status === "new" || !lead.status ? <button type="button" className="btn sm" disabled={busy} onClick={onAdvance}>Взять в работу</button>
            : lead.status === "in_work" && (talks
              ? <button type="button" className="btn sm" disabled={busy} onClick={() => onOpen(true)}>Результат</button>
              : <button type="button" className="btn sm" disabled={busy} onClick={onAdvance}>Отметить обработанной</button>)}
        {lead.status === "done" && talk?.result && <ResultBadge result={talk.result} reason={null} />}
      </div>
    </div>
  );
}

function SalesSettings({ limit, onBack, onErased, onRejected }: {
  limit: number; onBack: () => void; onErased: () => void; onRejected: (e: unknown) => boolean;
}) {
  const api = useApi();
  const [consent, setConsent] = useState<AuditConsent | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => {
    setError(null);
    api.getAuditConsent().then(setConsent, (e: unknown) => { if (!onRejected(e)) setError(e); });
  }, [api, onRejected]);
  useEffect(load, [load]);
  const back = useRef<HTMLButtonElement>(null);
  useEffect(() => back.current?.focus(), []);
  return (
    <div className="stack-lg">
      <button type="button" className="lead-link lead-back" ref={back} disabled={busy} onClick={onBack}>← Все заявки</button>
      <PageHead title="Настройки продаж" />
      {notice && <div role="status"><Banner kind="info">{notice}</Banner></div>}
      <RevokeCard limit={limit} onStart={() => setNotice(null)} onRejected={onRejected} onDone={(message) => { setNotice(message); onErased(); }} />
      {error !== null ? <ErrorState title="Не удалось загрузить настройки" hint={salesErrorText(error)} onRetry={load} />
        : consent ? <ConsentCard consent={consent} onChanged={setConsent} onReauth={load} busy={busy} setBusy={setBusy} onRejected={onRejected} />
          : <LoadingBlock rows={3} label="Загружаем настройки" />}
    </div>
  );
}
