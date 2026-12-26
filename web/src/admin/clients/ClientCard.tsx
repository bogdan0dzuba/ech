import { useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useApi } from "../../api/context";
import type { AdminClientCard, AdminClientSource, ClientProgress, ClientProgressStep } from "../../api/types";
import { useSessionOptional } from "../../auth/session";
import { canSetPlan, hasSection } from "../../roles";
import { Section } from "../../ui/Hint";
import { SiteTags } from "../../ui/SiteTags";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../../ui/kit";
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
import DomainMove from "./DomainMove";
import ProjectHandoff from "./ProjectHandoff";
import { CompanyProfileAdmin } from "./CompanyProfileAdmin";

const WHO = { client: "Ждем клиента", team: "За Echo AI", none: "Все в порядке" } as const;

/**
 * Карточка клиента: за несколько секунд понятно, кто клиент, как связаться, что подключено и что нет, какие данные
 * идут и когда обновлялись, где проблема и что делать дальше. Тариф сразу под шапкой, действия (вход как поддержка, пауза, срез) внизу.
 * Числа Google сюда не приходят вообще: админ видит только состояние (решение 110).
 */
export default function ClientCard({ id }: { id: string }) {
  const api = useApi();
  const session = useSessionOptional();
  const me = session && session.state.status === "ready" ? session.state.me : null;
  const [planVersion, setPlanVersion] = useState(0);
  const payments = useClientPayments(me !== null && hasSection(me, "finance"), planVersion);
  const q = useAsync(() => api.getClientOverview(id), [api, id]);
  // «Проверить» ведет к одному делу: сведения о компании без остальной карточки
  const loc = useLocation();
  const [closed, setClosed] = useState<string | null>(null);
  // карточка читается заново: в сведениях могли одобрить текст
  const toCard = () => { setClosed(loc.key); q.retry(); };
  const back = <Link to="/admin/clients" className="cl-back">← Клиенты</Link>;

  if (q.status === "loading") return <div className="stack-lg">{back}<LoadingBlock rows={5} label="Загружаем карточку клиента" /></div>;
  if (q.status === "error") {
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
  const c = q.data;
  const next = nextActionText(c.next_action);
  // connected означает подключенный канал (публикатор, слияние: решение 911), manual ставит клиент: нейтрально
  const nextPub = c.next_publish.code === "none" ? { title: "Канал публикации", hint: publishLabel(c.publish?.state).label } : nextActionText(c.next_publish);
  const domain = domainOf(c.site?.url ?? null);
  if (loc.hash === "#brief" && closed !== loc.key) return (
    <div className="stack-lg">
      {back}
      <PageHead title={domain ?? c.name}><button type="button" className="btn sm" onClick={toCard}>Карточка клиента</button></PageHead>
      <BriefPublicPanel key={id} clientId={id} onClose={toCard} />
    </div>
  );
  return (
    <div className="stack-lg">
      {back}
      <PageHead title={domain ?? c.name} sub={domain === null ? "Сайт не указан" : domainOf(c.name) === domain ? undefined : c.name}>
        <SiteTags test={c.row.test} tag={c.row.test_tag} internal={c.row.internal} hidden={c.row.hidden} />
        {c.row.archived && <Badge plain>В архиве</Badge>}
        <StageBadge stage={c.stage} ready={c.ready} />
        {c.row.site_off && <Badge tone="warn">Сайт отключен клиентом {fmtDate(c.row.site_off.at)}</Badge>}
        {c.row.publishing_paused && <Badge tone="warn">Публикации на паузе</Badge>}
      </PageHead>

      <ClientPlan c={c} payments={payments} canAssign={me !== null && canSetPlan(me)} onChanged={() => { setPlanVersion((v) => v + 1); q.retry(); }} />

      <Section title="Ход работы" aside={c.progress ? <span className="small muted">Сделано шагов: {c.progress.done} из {c.progress.total}</span> : undefined}>
        <Progress p={c.progress} />
      </Section>

      {/* Две готовности раздельно (решение 926): аналитика не ждет блога, неподключенный блог не прячет проблем аналитики. */}
      <Section title="Что дальше">
        <div className="stack cl-tight">
          <NextRow id="analytics" title="Аналитика" text={next} who={c.next_action.who} />
          <NextRow id="publish" title="Публикация статей" text={nextPub} who={c.next_publish.who} />
          {c.problems.length > 0 && (
            <ul className="cl-problems" aria-label="Где проблема">
              {c.problems.map((p) => (
                <li key={`${p.where}:${p.reason}`}>
                  <b>{problemWhere(p.where)}</b>
                  {": "}
                  {(p.where === "publish" ? publishFixText(p.reason) : reasonText(p.reason)) ?? "причина не названа"}
                </li>
              ))}
            </ul>
          )}
          <p className="xs muted">Этап аналитики: {STAGE[c.stage].label}. {STAGE[c.stage].hint}.</p>
        </div>
      </Section>

      {(c.duplicates?.length ?? 0) > 0 && (
        <Section title="Возможный дубль">
          <Duplicates c={c} />
        </Section>
      )}

      <Section title="Кто клиент и как связаться">
        <Who c={c} onChanged={q.retry} />
      </Section>

      {c.login && c.login.status !== "own" && (
        <Section title="Вход клиента">
          <ClientLogin key={`${id}|${JSON.stringify(c.login)}`} id={id} site={domain ?? c.name} first={c.login} />
        </Section>
      )}

      <Section title="Что подключено" aside={<UpdatedAt sources={c.sources} />}>
        <ul className="cl-sources">
          {c.sources.map((s) => (
            <SourceRow key={s.key} s={s} />
          ))}
          <li className="cl-source">
            <div className="cl-source-head">
              <b>Публикация статей</b>
              <PublishBadge state={c.publish?.state ?? null} />
            </div>
            <p className="small muted">
              {c.publish === null
                ? "Состояние публикации не прочиталось."
                : publishFixText(c.publish.fix ?? c.publish.reason) ?? publishLabel(c.publish.state).label}
            </p>
          </li>
        </ul>
      </Section>

      {/* «О компании» с сайта (решение 935, раздел 6.6): только чтение */}
      <Section title="О компании">
        <CompanyProfileAdmin id={id} />
      </Section>

      <Section title="Действия">
        {c.row.domain_move && (
          <Banner kind="warn">
            {c.row.domain_move === "cancelled" ? "Переход отменен. Доступ не выдан." : "Доступ на новый домен еще не выдан."}
            {" "}Карточка не входит в число действующих договоров.
            {c.row.domain_move_source_id && !c.row.domain_move_source_deleted &&
              <> <Link to={`/admin/clients/${encodeURIComponent(c.row.domain_move_source_id)}`}>Открыть исходную карточку</Link></>}
          </Banner>
        )}
        {me && hasSection(me, "clients") && hasSection(me, "finance") && (
          c.row.domain_move === "pending" && (c.row.domain_move_source_deleted || !c.row.domain_move_source_id)
            ? <DomainMove key={c.row.domain_move_source_id ?? id} id={c.row.domain_move_source_id ?? id} url="" />
            : !c.row.domain_move && <DomainMove key={id + ":" + (c.site?.url ?? "")} id={id} url={c.site?.url ?? ""} />
        )}
        {me?.platform_role === "super_admin" && c.site && !c.row.domain_move && (
          <ProjectHandoff key={id + "|" + c.site.url} id={id} url={c.site.url} onChanged={q.retry} />
        )}
        <ClientActions row={c.row} name={domain ?? c.name} canRename={c.can_rename_slug} canHide={me?.platform_role === "super_admin" && (!c.row.internal || c.row.hidden === true)} canManageService={me !== null && canSetPlan(me)} onChanged={q.retry} />
      </Section>
    </div>
  );
}

/**
 * Ход работы от сайта до вышедших статей (поручение владельца 18.12, направление 6). Сверху то, что мешает сейчас, и кто
 * действует; все шаги по порядку свернуты. Слова и порядок дает сервер (client_progress), экран только показывает.
 */
function Progress({ p }: { p: ClientProgress | null | undefined }) {
  if (!p) return <p className="small muted">Ход работы не прочитался: нет данных. Откройте карточку позже.</p>;
  const blockers = p.steps.filter((s) => s.state === "blocked");
  return (
    <div className="stack cl-tight">
      {blockers.length === 0 ? (
        <p className="small">{p.steps.every((s) => s.state === "done") ? "Все шаги пройдены." : "Сейчас ничего не мешает: следующий шаг ждет даты."}</p>
      ) : (
        <>
        <p className="small muted">Что мешает сейчас:</p>
        <ul className="cl-problems" aria-label="Что мешает сейчас">
          {blockers.map((s) => (
            <li key={s.key} data-blocker={s.key}>
              <div className="row-between">
                <b>{s.title}</b>
                {s.who && <Badge tone={PROGRESS_WHO[s.who].tone}>{PROGRESS_WHO[s.who].label}</Badge>}
              </div>
              <p className="small muted">{s.text}</p>
              {s.since && <p className="xs muted">Мешает с {fmtDate(s.since)}</p>}
            </li>
          ))}
        </ul>
        </>
      )}
      <details className="cl-steps">
        <summary>Все шаги</summary>
        <ol className="cl-progress" aria-label="Шаги">
          {p.steps.map((s) => (
            <StepRow key={s.key} s={s} />
          ))}
        </ol>
      </details>
      <p className="xs muted">
        Статьи: {countsText(p.articles, ARTICLE_STATUS)}. Публикации на сайте: {countsText(p.pubs, PUB_STATUS)}.
      </p>
    </div>
  );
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

function Who({ c, onChanged }: { c: AdminClientCard; onChanged: () => void }) {
  const [copied, setCopied] = useState<string | null>(null);
  const o = c.owner;
  const ownerState = ownerStateOf(c);
  async function copy(what: string, text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(what);
    } catch {
      setCopied(null); // буфер недоступен: текст виден на экране, копировать можно руками
    }
  }
  return (
    <div className="stack">
      {o && (ownerState === "no_email" || ownerState === "pending") && (
        <Banner kind="warn">
          {ownerState === "pending"
            ? "Владелец ввел почту в «Настройках», но еще не ввел код из письма. Адрес появится здесь после подтверждения."
            : `Почты владельца у нас нет${o.login_methods.includes("yandex") ? ": он вошел через Яндекс ID и не привязал почту" : ""}. Пусть привяжет ее в «Настройках» кабинета: она подтверждается кодом из письма и после этого появится здесь.`}
          {c.contacts?.email ? " Пока можно написать на контактную почту ниже." : ""}
        </Banner>
      )}
      {!o && <Banner kind="warn">В кабинете этого клиента нет ни одного человека: связаться не с кем.</Banner>}
      <dl className="kv">
        <dt>Компания</dt>
        <dd>{c.name}</dd>
        <dt>Владелец</dt>
        <dd>{o ? (o.name ?? <span className="muted">имя не указано</span>) : <span className="muted">владельца нет</span>}</dd>
        <dt>Сайт</dt>
        <dd>{c.site ? <a href={c.site.url} target="_blank" rel="noreferrer noopener">{domainOf(c.site.url) ?? c.site.url}</a> : "не указан"}</dd>
        <dt>Почта владельца</dt>
        <dd>
          {o?.email ? (
            <span className="row">
              <span className="cl-email" title={o.email}>{o.email}</span>
              <button className="btn ghost sm" onClick={() => void copy("email", o.email as string)}>{copied === "email" ? "Скопировано" : "Копировать"}</button>
            </span>
          ) : (
            <span className="muted">{OWNER_STATE[ownerState].label}</span>
          )}
          {o?.email && <span className="xs muted"> подтверждена кодом</span>}
        </dd>
        {o?.yandex_email && o.yandex_email !== o.email && (
          <>
            <dt>Почта из Яндекс ID</dt>
            <dd>
              <span className="row">
                <span className="cl-email" title={o.yandex_email}>{o.yandex_email}</span>
                <button className="btn ghost sm" onClick={() => void copy("ya", o.yandex_email as string)}>{copied === "ya" ? "Скопировано" : "Копировать"}</button>
              </span>
              <span className="xs muted">отдал Яндекс ID; кодом не подтверждена, для входа не используется</span>
            </dd>
          </>
        )}
        <dt>Яндекс ID</dt>
        <dd>{o?.yandex_login ?? <span className="muted">не привязан</span>}</dd>
        <dt>Способ входа</dt>
        <dd>{o ? loginText(o.login_methods) : <span className="muted">нет данных</span>}</dd>
        <dt>Людей в кабинете</dt>
        <dd>{o ? o.members : <span className="muted">нет данных</span>}{o?.is_staff ? " (владелец из команды Echo AI)" : ""}{o?.disabled ? ", вход отключен" : ""}</dd>
        <dt>Зарегистрирован</dt>
        <dd>{whenText(o?.registered_at ?? c.created_at) ?? fmtDate(c.created_at)}</dd>
        <dt>Последний вход</dt>
        <dd>{whenText(o?.last_login_at) ?? <span className="muted">Еще не входил</span>}</dd>
        <dt>Активность в кабинете</dt>
        <dd>{activityText(o?.last_activity_at, o?.last_login_at)}</dd>
      </dl>
      <ContactsEditor c={c} onChanged={onChanged} />
      {o && !o.email && (
        <div className="stack cl-tight">
          <p className="small muted">Текст для клиента, если вы связываетесь с ним другим способом:</p>
          <blockquote className="cl-quote">{ASK_EMAIL_TEXT}</blockquote>
          <div><button className="btn sm" onClick={() => void copy("ask", ASK_EMAIL_TEXT)}>{copied === "ask" ? "Скопировано" : "Скопировать текст"}</button></div>
        </div>
      )}
    </div>
  );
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

function SourceRow({ s }: { s: AdminClientSource }) {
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
      {s.state !== "ok" && <p className="small"><span className="muted">Что делать: </span>{l.advice}</p>}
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
