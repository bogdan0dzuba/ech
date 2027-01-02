import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { useApi } from "../../api/context";
import type { AdminClientCard, AdminClientSource, ClientFactsNeed, ClientProgress, ClientProgressStep } from "../../api/types";
import { siteOverviewPath, useMe } from "../../auth/session";
import { canSetPlan, hasSection } from "../../roles";
import { StepActions } from "../../screens/SiteRow";
import { type SiteRows, useSiteRows } from "../../screens/useSiteRows";
import { withContact } from "../../ui/contact";
import { Section } from "../../ui/Hint";
import { SiteTags } from "../../ui/SiteTags";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, PageHead, plural, useAsync } from "../../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "../AdminOnly";
import { aiKeyErrorText, isAdminOnly, isSectionClosed } from "../aiKeysModel";
import BriefPublicPanel from "../BriefPublic";
import ClientActions from "./ClientActions";
import ClientLogin from "./ClientLogin";
import { ClientPlan } from "./ClientPlan";
import { ContactsEditor, Duplicates } from "./ClientOwner";
import { PublishBadge, sourceLines, StageBadge } from "./parts";
import { useClientPayments } from "./useClientPayments";
import { activityText, ARTICLE_STATUS, ASK_EMAIL_TEXT, countsText, domainOf, loginText, nextActionText, OWNER_STATE, ownerStateOf, problemWhere, PROGRESS_WHO, PUB_STATUS, publishFixText, publishLabel, reasonText, SOURCE, sourceLook, STAGE, whenText } from "./view";

import "../../styles/clients.css";
import { MoveState, moveWaits, useDomainMove } from "./DomainMove";
import { ClientPanels, ClientTodo, ClientTools, useClientFacts } from "./ClientTools";
import { CompanyProfileAdmin } from "./CompanyProfileAdmin";

const WHO = { client: "Ждем клиента", team: "За Echo AI", none: "Все в порядке" } as const;

/**
 * Карточка клиента (Issue #1671): что мешает, контакты и доступы, действия. Состояние источников, шаги и настройки в «Техническом»,
 * но сбой и незаконченный переход домена стоят сверху. Числа Google сюда не приходят вообще: админ видит только состояние (решение 110).
 */
export default function ClientCard({ id }: { id: string }) {
  const api = useApi();
  const me = useMe();
  const [planVersion, setPlanVersion] = useState(0);
  const payments = useClientPayments(hasSection(me, "finance"), planVersion);
  const q = useAsync(() => api.getClientOverview(id), [api, id]);
  const loc = useLocation();
  // Раскрытое действие остается открытым, когда карточка перечитывается. Ссылка из просьбы команде ведет сразу к санкциям Google
  const rows = useSiteRows(/\/google\/?$/.test(loc.pathname) ? { id, what: "google" } : null);
  const acted = useRef(false); // карточка перечитывается после действия: клавиатура возвращается в «Действия», а не в начало страницы
  // Вход клиента открыли или закрыли: пока карточка читается заново, стоит прежняя, начатое в ней не стирается
  const [kept, setKept] = useState<AdminClientCard | null>(null);
  const old = kept?.id === id ? kept : null;
  // «Проверить» ведет к одному делу: сведения о компании без остальной карточки
  const [closed, setClosed] = useState<string | null>(null);
  // карточка читается заново: в сведениях могли одобрить текст
  const toCard = () => { setClosed(loc.key); q.retry(); };
  const back = <Link to="/admin/clients" className="cl-back">← Клиенты</Link>;

  if (q.status === "loading" && !old) return <div className="stack-lg">{back}<LoadingBlock rows={5} label="Загружаем карточку клиента" /></div>;
  if (q.status === "error" && !old) {
    if (isAdminOnly(q.error)) return <AdminOnlyNotice />;
    if (isSectionClosed(q.error)) return <SectionClosedNotice />;
    const missing = (q.error as { code?: string }).code === "not_found";
    return (
      <div className="stack-lg">
        {back}
        <ErrorState title={missing ? "Такого клиента нет" : "Не удалось загрузить карточку"} hint={missing ? "Возможно, клиента удалили. Вернитесь к списку." : aiKeyErrorText(q.error)} onRetry={missing ? undefined : q.retry} />
      </div>
    );
  }
  const c = q.status === "ready" ? q.data : old!;
  const reread = () => { setKept(null); q.retry(); };
  const domain = domainOf(c.site?.url ?? null);
  if (loc.hash === "#brief" && closed !== loc.key) return (
    <div className="stack-lg">
      {back}
      <PageHead title={domain ?? c.name}><button type="button" className="btn sm" onClick={toCard}>Карточка клиента</button></PageHead>
      <BriefPublicPanel key={id} clientId={id} onClose={toCard} />
    </div>
  );
  const top = q.status !== "error" ? back : <>{back}<ErrorState title="Карточка не обновилась" hint="Показаны прежние сведения, они могут быть старыми." onRetry={q.retry} /></>;
  return <Card key={id} c={c} rows={rows} back={top} payments={payments} acted={acted} onChanged={reread} onLogin={() => { setKept(c); q.retry(); }} onPlan={() => { setPlanVersion((v) => v + 1); reread(); }} />;
}

/** Три вопроса сверху вниз: что мешает, как связаться и кто входит, что сделать. Остальное в «Техническом». */
function Card({ c, rows, back, payments, acted, onChanged, onLogin, onPlan }: { c: AdminClientCard; rows: SiteRows; back: ReactNode; payments: ReturnType<typeof useClientPayments>; acted: { current: boolean }; onChanged: () => void; onLogin: () => void; onPlan: () => void }) {
  const id = c.id, f = useClientFacts(c.row);
  const { me } = f;
  const [plan, setPlan] = useState(false);
  const box = useRef<HTMLDivElement>(null), panels = useRef<HTMLDivElement>(null);
  const { hash, pathname, key } = useLocation();
  // Карточка появляется после ответа сервера, поэтому к якорю переходим сами
  useEffect(() => {
    if (acted.current) box.current?.focus();
    else if (hash === "#dups") document.getElementById("dups")?.scrollIntoView?.();
    acted.current = false;
  }, [acted, hash]);
  // Ссылка из оповещения о причинах поиска (/admin/clients/<id>/search): сразу в кабинет этого сайта. Путем, а не
  // якорем: якорь теряется при входе (returnTo). «Назад» сюда не возвращает.
  // Чужой кабинет на просмотр (view) «Страниц в поиске» не показывает: остается карточка
  const navigate = useNavigate(), sent = useRef(false);
  const toSearch = pathname.replace(/\/$/, "").endsWith("/search") && f.opens && !f.view;
  useEffect(() => {
    if (!toSearch || sent.current) return;
    sent.current = true;
    void rows.choose(f.project, "", () => navigate("/analytics?tab=pages#team-tools", { replace: true }));
  });
  const shown = rows.open?.id === id ? rows.open.what : null;
  useEffect(() => { if (shown) panels.current?.scrollIntoView?.({ block: "nearest" }); }, [shown]); // раскрыть можно и сверху, из «Что мешает»
  const after = (then: () => void) => () => { acted.current = true; then(); };
  // Раскрыто одно: тариф или другое действие
  const openPlan = (open: boolean) => { if (open) rows.close(); setPlan(open); };
  const one: SiteRows = { ...rows, toggle: (x, what) => { setPlan(false); rows.toggle(x, what); } };
  // Подготовленный переход на другой домен ждет человека: стоит сверху. Источник удален: отменить можно только из новой карточки
  const orphan = c.row.domain_move === "pending" && (c.row.domain_move_source_deleted || !c.row.domain_move_source_id);
  const moveId = hasSection(me, "clients") && hasSection(me, "finance") && (orphan || !c.row.domain_move) ? (orphan && c.row.domain_move_source_id) || id : null;
  const move = useDomainMove(moveId);
  const moving = moveWaits(move);
  const moveUrl = orphan ? "" : c.site?.url ?? "";
  const domainMove = moveId !== null && <MoveState key={`${moveId}|${moveUrl}`} id={moveId} url={moveUrl} q={move} />;
  const paused = c.row.publishing_paused, problems = c.problems.filter((p) => p.where !== "paused");
  const trouble = moving || Boolean(paused) || problems.length > 0; // рядом с этим «ничего не мешает» и «Все работает» были бы неправдой
  const next = nextActionText(c.next_action);
  // connected означает подключенный канал (публикатор, слияние: решение 911), manual ставит клиент: нейтрально
  const nextPub = c.next_publish.code === "none" ? { title: "Канал публикации", hint: publishLabel(c.publish?.state).label } : nextActionText(c.next_publish);
  // Шаг ведет в эту же карточку: кнопки нет. Тариф открывается здесь же, в «Действиях»
  const step = f.step?.action && !f.step.action.plan && f.step.action.to === `/admin/clients/${encodeURIComponent(id)}` ? { ...f.step, action: undefined } : f.step;
  const stepRows: SiteRows = { ...rows, opened: (x, what) => (what === "plan" ? plan : rows.opened(x, what)), toggle: (x, what) => (what === "plan" ? openPlan(!plan) : one.toggle(x, what)) };
  const states = <>
    <NextRow id="analytics" title="Аналитика" text={next} who={c.next_action.who} />
    <NextRow id="publish" title="Публикация статей" text={nextPub} who={c.next_publish.who} />
  </>;
  return (
    <div className="stack-lg my-sites cl-card">
      {back}
      <PageHead title={f.name} sub={[f.company, c.site === null && "Сайт не указан", `Ведет: ${f.lead}`].filter(Boolean).join(" · ")}>
        <SiteTags test={c.row.test} tag={c.row.test_tag} internal={f.ours} hidden={c.row.hidden} />
        {c.row.archived && <Badge plain>В архиве</Badge>}
        {c.row.site_off && <Badge tone="warn">Сайт отключен клиентом {fmtDate(c.row.site_off.at)}</Badge>}
        {f.opens && <button type="button" className="btn" disabled={rows.busy} onClick={() => void rows.choose(f.project, siteOverviewPath(me))}>Открыть кабинет</button>}
      </PageHead>
      {rows.error && <div className="err" role="alert">{withContact(rows.error)}</div>}

      <Section title="Что мешает" aside={c.progress ? <span className="small muted">Сделано шагов: {c.progress.done} из {c.progress.total}</span> : undefined}>
        <div className="stack">
          {f.site ? <div className="cl-now">
            <ClientTodo c={c.row} f={f} rows={one} paused={null} quiet={trouble || c.progress?.steps.some((s) => s.state === "blocked")} />
            <div className="cl-go"><StepActions project={f.project} site={f.site} step={step} rows={stepRows} /></div>
          </div> : <div className="stack cl-tight">{c.row.summary === null && <p className="small muted">Сводка сайта не прочиталась. Откройте карточку позже.</p>}{states}</div>}
          {paused && <p className="small"><b>Публикации на паузе</b>: {paused.by === "client" ? "поставил клиент" : paused.by === "admin" ? "поставила команда" : "кто поставил, неизвестно"}. {paused.reason ? `Причина: ${paused.reason}` : "Причина не указана."}</p>}
          {moving && domainMove}
          {c.row.domain_move && (
            <Banner kind="warn">
              {c.row.domain_move === "cancelled" ? "Переход отменен. Доступ не выдан." : "Доступ на новый домен еще не выдан."}
              {" "}Карточка не входит в число действующих договоров.
              {c.row.domain_move_source_id && !c.row.domain_move_source_deleted &&
                <> <Link to={`/admin/clients/${encodeURIComponent(c.row.domain_move_source_id)}`}>Открыть исходную карточку</Link></>}
            </Banner>
          )}
          {problems.length > 0 && (
            <ul className="cl-problems" aria-label="Где проблема">
              {problems.map((p) => (
                <li key={`${p.where}:${p.reason}`}>
                  <b>{problemWhere(p.where)}</b>
                  {": "}
                  {(p.where === "publish" ? publishFixText(p.reason) : reasonText(p.reason)) ?? "причина не названа"}
                </li>
              ))}
            </ul>
          )}
          <Blockers p={c.progress} trouble={trouble} />
          {c.outlook_behind != null && <p className="small" data-role="outlook-behind"><b>Проверьте результат</b>: с первой статьи прошло дней: {c.outlook_behind}, а визитов из поиска по статьям и самих статей в поиске Яндекса в наших данных нет. Это отставание от обычного срока или нет чисел: проверьте подключения и индексацию. Клиенту об этом не сообщается.</p>}
          {c.facts && !c.row.site_off && <FactsNeed f={c.facts} />}
          {(c.duplicates?.length ?? 0) > 0 && <><h3>Возможный дубль</h3><Duplicates c={c} /></>}
        </div>
      </Section>

      <Section title="Контакты и доступы">
        <div className="stack">
          <Contacts c={c} onChanged={onChanged} />
          {c.login && c.login.status !== "own" && <div role="region" aria-label="Вход клиента" className="cl-part">
            <h3>Вход клиента</h3>
            <ClientLogin key={`${id}|${JSON.stringify(c.login)}`} id={id} site={f.name} first={c.login} contact={c.contacts?.email} onChanged={onLogin} />
          </div>}
        </div>
      </Section>

      <Section title="Действия">
        <div className="stack" ref={box} tabIndex={-1}>
          <ClientPlan c={c} payments={payments} canAssign={canSetPlan(me)} open={plan} setOpen={openPlan} onChanged={after(onPlan)} />
          <ClientTools c={c.row} f={f} rows={one} owner={false} />
          <div className="cl-panels" ref={panels}><ClientPanels c={c.row} f={f} rows={rows} box={box} onChanged={after(onChanged)} onInvite={() => {}} /></div>
          <ClientActions row={c.row} canRename={c.can_rename_slug} canSupport={!f.opens} canManageService={canSetPlan(me)} onChanged={onChanged} start={/\/format\/?$/.test(pathname) ? id + key : null}>
            <Part title="Ход работы">
              <Steps p={c.progress} />
              <p className="small muted"><StageBadge stage={c.stage} ready={c.ready} /> {c.row.site_off ? "Работа стоит: сайт отключен клиентом" : STAGE[c.stage].hint}.</p>
            </Part>
            {/* Две готовности раздельно (решение 926): аналитика не ждет блога, неподключенный блог не прячет проблем аналитики. */}
            {f.site && <Part title="Аналитика и публикация">{states}</Part>}
            <Part title="Что подключено" aside={<UpdatedAt sources={c.sources} />}>
              <ul className="cl-sources">
                {c.sources.map((s) => <SourceRow key={s.key} s={s} siteOff={Boolean(c.row.site_off)} />)}
                <li className="cl-source">
                  <div className="cl-source-head">
                    <b>Публикация статей</b>
                    {c.row.site_off ? <Badge plain>Остановлена</Badge> : <PublishBadge state={c.publish?.state ?? null} />}
                  </div>
                  <p className="small muted">
                    {c.row.site_off ? "Стоит вместе с сайтом." : c.publish === null
                      ? "Состояние публикации не прочиталось."
                      : publishFixText(c.publish.fix ?? c.publish.reason) ?? publishLabel(c.publish.state).label}
                  </p>
                </li>
              </ul>
            </Part>
            <Part title="Аккаунт владельца"><Account c={c} /></Part>
            {/* «О компании» с сайта (решение 935, раздел 6.6): только чтение */}
            <Part title="О компании"><CompanyProfileAdmin id={id} /></Part>
            {!moving && domainMove}
          </ClientActions>
        </div>
      </Section>
    </div>
  );
}

function Part({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return <div className="cl-part stack" role="region" aria-label={title}><div className="row-between"><h3>{title}</h3>{aside}</div>{children}</div>;
}

/** На сколько статей хватит сведений о компании и что спросить у клиента (Issue #2080). */
function FactsNeed({ f }: { f: ClientFactsNeed }) {
  const next = f.wait === "finds" ? "Сначала разберите найденное на сайте в «О компании»: там могут быть ответы."
    : f.wait === "site" ? "Сначала прочитаем сайт: там могут быть ответы."
    : f.asked_at ? `Клиента спросили ${fmtDate(f.asked_at)}, ждем ответа. Ответ впишите в «О компании».`
    : "Вопросы уйдут клиенту кнопкой «Что отправить клиенту». Ответ впишите в «О компании».";
  return (
    <details className="cl-more">
      <summary>Фактов хватит на {plural(f.enough, "статью", "статьи", "статей")} из {f.need}. Что спросить</summary>
      <ul>{f.questions.map((q) => <li key={q}>{q}</li>)}</ul>
      <p className="small muted">{next}</p>
    </details>
  );
}

/** Что мешает сейчас и кто действует (client_progress). Слова и порядок дает сервер. Первый шаг подробно, остальные раскрываются. */
function Blockers({ p, trouble }: { p: ClientProgress | null | undefined; trouble: boolean }) {
  if (!p) return <p className="small muted">Ход работы не прочитался: нет данных. Откройте карточку позже.</p>;
  const blockers = p.steps.filter((s) => s.state === "blocked");
  const [first, ...rest] = blockers;
  if (!first) return trouble ? null : <p className="small">{p.steps.every((s) => s.state === "done") ? "Все шаги пройдены." : "Сейчас ничего не мешает: следующий шаг ждет даты."}</p>;
  return (
    <>
      <ul className="cl-problems" aria-label="Что мешает сейчас"><Blocker s={first} /></ul>
      {rest.length > 0 && <details className="cl-more">
        <summary>Мешает еще: {rest.length}</summary>
        <ul className="cl-problems" aria-label="Что еще мешает">{rest.map((s) => <Blocker key={s.key} s={s} />)}</ul>
      </details>}
    </>
  );
}

function Blocker({ s }: { s: ClientProgressStep }) {
  return (
    <li data-blocker={s.key}>
      <div className="row-between">
        <b>Шаг «{s.title}»</b>
        {s.who && <Badge tone={PROGRESS_WHO[s.who].tone}>{PROGRESS_WHO[s.who].label}</Badge>}
      </div>
      <p className="small muted">{s.text}</p>
      {s.since && <p className="xs muted">Мешает с {fmtDate(s.since)}</p>}
    </li>
  );
}

/** Все шаги от сайта до вышедших статей по порядку (поручение владельца 18.12, направление 6). */
function Steps({ p }: { p: ClientProgress | null | undefined }) {
  if (!p) return <p className="small muted">Нет данных.</p>;
  return <>
    <ol className="cl-progress" aria-label="Шаги">
      {p.steps.map((s) => <StepRow key={s.key} s={s} />)}
    </ol>
    <p className="xs muted">Статьи: {countsText(p.articles, ARTICLE_STATUS)}. Публикации на сайте: {countsText(p.pubs, PUB_STATUS)}.</p>
  </>;
}

const MARK = { done: "✓", blocked: "!", wait: "…" } as const;

function StepRow({ s }: { s: ClientProgressStep }) {
  const note = s.state === "wait" ? (s.after.length ? `После шага: ${s.after.join(", ")}` : s.text || "Ждет предыдущих шагов") : s.text;
  return (
    <li className={`cl-step cl-step-${s.state}`} data-step={s.key}>
      <span aria-hidden="true" className="cl-step-mark">{MARK[s.state]}</span>
      <span>
        <span className={s.state === "wait" ? "muted" : undefined}>{s.title}</span>
        {s.state === "done" && s.at ? <span className="xs muted"> ({fmtDate(s.at)})</span> : null}
        {note ? <span className="xs muted block">{note}</span> : null}
      </span>
    </li>
  );
}

function NextRow({ id, title, text, who }: { id: string; title: string; text: { title: string; hint: string }; who: keyof typeof WHO }) {
  return (
    <div className="stack cl-tight" data-next={id}>
      <div className="row-between">
        <span>
          <span className="muted">{title}: </span>
          <b>{text.title}</b>
        </span>
        <Badge tone={who === "client" ? "warn" : who === "team" ? "accent" : "ok"}>{WHO[who]}</Badge>
      </div>
      <p className="small muted">{text.hint}</p>
    </div>
  );
}

/** Владелец кабинета, его почта и контакт для связи: то, что нужно, чтобы написать клиенту. */
function Contacts({ c, onChanged }: { c: AdminClientCard; onChanged: () => void }) {
  const { copied, copy } = useCopy();
  const o = c.owner;
  const ownerState = ownerStateOf(c);
  return (
    <div className="stack">
      {/* владелец из команды: почту просить не у кого, вход клиента показан отдельно (Issue #1778) */}
      {o && !o.is_staff && (ownerState === "no_email" || ownerState === "pending") && (
        <Banner kind="warn">
          {ownerState === "pending"
            ? "Владелец ввел почту, но еще не подтвердил ее кодом из письма."
            : `Почты владельца нет${o.login_methods.includes("yandex") ? ": он входит через Яндекс ID" : ""}. Попросите привязать ее в «Настройках» кабинета.`}
          {c.contacts?.email ? " Пока можно написать на контактную почту ниже." : ""}
        </Banner>
      )}
      {!o && <Banner kind="warn">В кабинете этого клиента нет ни одного человека: связаться не с кем.</Banner>}
      <dl className="kv">
        <dt>Владелец</dt>
        <dd>{o ? (o.name ?? <span className="muted">имя не указано</span>) : <span className="muted">владельца нет</span>}{o?.is_staff ? " (из команды Echo AI)" : ""}{o?.disabled ? ", вход отключен" : ""}</dd>
        <dt>Сайт</dt>
        <dd>{c.site ? <a href={c.site.url} target="_blank" rel="noreferrer noopener">{domainOf(c.site.url) ?? c.site.url}</a> : "не указан"}</dd>
        {/* у владельца из команды пустая почта ни о чем не просит: почта клиента стоит ниже */}
        {!(o?.is_staff && !o.email && !o.yandex_email) && <><dt>Почта владельца</dt>
        <dd>
          {o?.email ? (
            <span className="row">
              <span className="cl-email" title={o.email}>{o.email}</span>
              <button className="btn ghost sm" onClick={() => void copy("email", o.email as string)}>{copied === "email" ? "Скопировано" : "Копировать"}</button>
              <span className="xs muted">подтверждена кодом</span>
            </span>
          ) : ownerState === "yandex_only" && o?.yandex_email ? <YandexMail mail={o.yandex_email} copied={copied} copy={copy} /> : (
            <span className="muted">{OWNER_STATE[ownerState].label}</span>
          )}
        </dd></>}
        <dt>Активность в кабинете</dt>
        <dd>{activityText(o?.last_activity_at, o?.last_login_at)}</dd>
      </dl>
      <ContactsEditor c={c} onChanged={onChanged} />
      {o && !o.is_staff && !o.email && (
        <details>
          <summary className="small">Готовый текст для клиента</summary>
          <div className="stack cl-tight">
            <blockquote className="cl-quote">{ASK_EMAIL_TEXT}</blockquote>
            <div><button className="btn sm" onClick={() => void copy("ask", ASK_EMAIL_TEXT)}>{copied === "ask" ? "Скопировано" : "Скопировать текст"}</button></div>
          </div>
        </details>
      )}
    </div>
  );
}

/** Как человек входит: нужно при разборе обращения, а не каждый день. */
function Account({ c }: { c: AdminClientCard }) {
  const { copied, copy } = useCopy();
  const o = c.owner;
  return (
    <dl className="kv">
      {o?.email && o.yandex_email && o.yandex_email !== o.email && (
        <>
          <dt>Почта из Яндекс ID</dt>
          <dd><YandexMail mail={o.yandex_email} copied={copied} copy={copy} /></dd>
        </>
      )}
      <dt>Яндекс ID</dt>
      <dd>{o?.yandex_login ?? <span className="muted">не привязан</span>}</dd>
      <dt>Способ входа</dt>
      <dd>{o ? loginText(o.login_methods) : <span className="muted">нет данных</span>}</dd>
      <dt>Людей в кабинете</dt>
      <dd>{o ? o.members : <span className="muted">нет данных</span>}{o?.is_staff ? " (владелец из команды Echo AI)" : ""}</dd>
      <dt>Зарегистрирован</dt>
      <dd>{whenText(o?.registered_at ?? c.created_at) ?? fmtDate(c.created_at)}</dd>
      <dt>Последний вход</dt>
      <dd>{whenText(o?.last_login_at) ?? <span className="muted">Еще не входил</span>}</dd>
    </dl>
  );
}

/** Адрес, который отдал Яндекс ID: написать на него можно, войти нельзя. */
function YandexMail({ mail, copied, copy }: { mail: string } & ReturnType<typeof useCopy>) {
  return <>
    <span className="row">
      <span className="cl-email" title={mail}>{mail}</span>
      <button className="btn ghost sm" onClick={() => void copy("ya", mail)}>{copied === "ya" ? "Скопировано" : "Копировать"}</button>
    </span>
    <span className="xs muted">отдал Яндекс ID; кодом не подтверждена, для входа не используется</span>
  </>;
}

function useCopy() {
  const [copied, setCopied] = useState<string | null>(null);
  async function copy(what: string, text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(what);
    } catch {
      setCopied(null); // буфер недоступен: текст виден на экране, копировать можно руками
    }
  }
  return { copied, copy };
}

/** Когда последний раз пришли данные Яндекса. У Google даты нет: админ видит только состояние (решение 110). */
function UpdatedAt({ sources }: { sources: AdminClientSource[] }) {
  const dates = sources
    .filter((s) => s.key === "metrika" || s.key === "webmaster")
    .flatMap((s) => s.parts.map((p) => p.observed_at))
    .filter((d): d is string => Boolean(d))
    .sort();
  const last = dates[dates.length - 1];
  return <span className="small muted">Данные Яндекса обновлены: {last ? fmtDate(last) : "нет данных"}</span>;
}

function SourceRow({ s, siteOff }: { s: AdminClientSource; siteOff: boolean }) {
  const st = sourceLook(s.key, s.state, s);
  const l = sourceLines(s.key, s.state, s);
  const google = s.key === "gsc" || s.key === "ga4";
  return (
    <li className="cl-source" data-source={s.key} data-state={s.state}>
      <div className="cl-source-head">
        <b>{SOURCE[s.key].label}{SOURCE[s.key].optional ? <span className="muted"> (необязательно)</span> : null}</b>
        <Badge tone={st.tone} plain={!st.tone}>{st.label}</Badge>
      </div>
      {l.reason && <p className="small muted">{l.reason}</p>}
      <p className="xs muted">{l.checked}</p>
      {s.state !== "ok" && !(siteOff && s.state === "off") && <p className="small"><span className="muted">Что делать: </span>{l.advice}</p>}
      {s.parts.length > 0 && (
        <ul className="cl-parts">
          {s.parts.map((p) => (
            <li key={p.key}>
              <span>{p.title}</span>
              <span className="muted">
                {p.status === "ok" || p.status === "stale" ? `данные от ${fmtDate(p.observed_at)}` : (reasonText(p.reason) ?? p.status)}
                {p.total > 0 ? `, показателей ${p.have} из ${p.total}` : ""}
              </span>
            </li>
          ))}
        </ul>
      )}
      {google && s.state !== "off" && <p className="xs muted">Числа и даты Google видит только сам клиент.</p>}
    </li>
  );
}
