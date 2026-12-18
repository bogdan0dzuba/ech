import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { AdminClientCard, AdminClientSource } from "../../api/types";
import { useSessionOptional } from "../../auth/session";
import { hasSection } from "../../roles";
import { Section } from "../../ui/Hint";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "../AdminOnly";
import { aiKeyErrorText, isAdminOnly, isSectionClosed } from "../aiKeys";
import ClientActions from "./ClientActions";
import { ContactsEditor, Duplicates } from "./ClientOwner";
import { PlanCell, PublishBadge, StageBadge } from "./parts";
import { useClientPayments } from "./useClientPayments";
import { ASK_EMAIL_TEXT, domainOf, loginText, nextActionText, OWNER_STATE, ownerStateOf, problemWhere, publishFixText, publishLabel, reasonText, SOURCE, STAGE, STATE } from "./view";

import "../../styles/clients.css";

const WHO = { client: "Ждем клиента", team: "За Echo AI", none: "Все в порядке" } as const;

/**
 * Карточка клиента: за несколько секунд понятно, кто клиент, как связаться, что подключено и что нет, какие данные
 * идут и когда обновлялись, где проблема и что делать дальше. Действия (вход как поддержка, пауза, срез, тариф) внизу.
 * Числа Google сюда не приходят вообще: админ видит только состояние (решение 110).
 */
export default function ClientCard({ id }: { id: string }) {
  const api = useApi();
  const session = useSessionOptional();
  const me = session && session.state.status === "ready" ? session.state.me : null;
  const payments = useClientPayments(me !== null && hasSection(me, "finance"));
  const q = useAsync(() => api.getClientOverview(id), [api, id]);
  const back = <Link to="/admin/clients" className="cl-back">← Все клиенты</Link>;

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
  // connected еще не значит «выходят сами» (публикатор, слияние: решение 911), manual ставит клиент: нейтрально
  const nextPub = c.next_publish.code === "none" ? { title: "Публикация подключена", hint: publishLabel(c.publish?.state).label } : nextActionText(c.next_publish);
  const domain = domainOf(c.site?.url ?? null);
  return (
    <div className="stack-lg">
      {back}
      <PageHead title={c.name} sub={domain ?? "Сайт не указан"}>
        <StageBadge stage={c.stage} ready={c.ready} />
        {c.row.site_off && <Badge tone="warn">Сайт отключен клиентом {fmtDate(c.row.site_off.at)}</Badge>}
        {c.row.publishing_paused && <Badge tone="warn">Публикации на паузе</Badge>}
      </PageHead>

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
        <Who c={c} payments={payments} onChanged={q.retry} />
      </Section>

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

      <Section title="Действия">
        <ClientActions row={c.row} canRename={c.can_rename_slug} onChanged={q.retry} />
      </Section>
    </div>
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

function Who({ c, payments, onChanged }: { c: AdminClientCard; payments: ReturnType<typeof useClientPayments>; onChanged: () => void }) {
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
        <dd>{fmtDate(c.created_at)}</dd>
        <dt>Последняя активность</dt>
        <dd>{o?.last_activity_at ? fmtDate(o.last_activity_at) : <span className="muted">входов не было</span>}</dd>
        <dt>Тариф и оплата</dt>
        <dd><PlanCell c={{ id: c.id, plan: c.plan }} payments={payments} /></dd>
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
  const st = STATE[s.state];
  const google = s.key === "gsc" || s.key === "ga4";
  return (
    <li className="cl-source">
      <div className="cl-source-head">
        <b>{SOURCE[s.key].label}{SOURCE[s.key].optional ? <span className="muted"> (необязательно)</span> : null}</b>
        <Badge tone={st.tone} plain={!st.tone}>{st.label}</Badge>
      </div>
      {reasonText(s.reason) && s.state !== "ok" && <p className="small muted">{reasonText(s.reason)}</p>}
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
