import { useState } from "react";
import { useApi } from "../api/context";
import { SITE_URL } from "../brand";
import { useSiteOff, useTeam } from "../auth/session";
import type { AnalyticsPeriod, DateRange, PageGroup, PageNumbers, SitePageRow, SitePages } from "../api/types";
import { errorText } from "../errors";
import { EmptyState, ErrorState, fmtDate, LoadingBlock, sentence, useAsync } from "../ui/kit";
import { fmtChange, fmtValue, periodRange } from "./analyticsModel";
import { useStopWhy } from "./setupWhy";
import { needsConnectLink } from "./siteHealthModel";
import { ConnectLink, useSeatText } from "./ConnectLink";
import { collectedWeek, pagesBlocked, pageChange, pagesNotes, pagesUpdates, type GroupFilter } from "./sitePagesModel";

const FIRST_ROWS = 50;
const PLATFORM = { google: "Google", yandex: "Яндекс" } as const;
const span = (from: string, to: string) => (from === to ? fmtDate(from) : `${fmtDate(from)} – ${fmtDate(to)}`);

/** Изменение визитов из поиска к прошлому периоду: процент только при базе (решение 163), цвет по знаку. */
function ChangeCell({ r }: { r: { search: number | null; previous: PageNumbers | null } }) {
  const c = pageChange(r.search, r.previous?.search);
  const text = fmtChange(c, "int", { key: "visits", prev: r.previous?.search, cur: r.search });
  const tone = c && c.delta !== null && c.delta !== 0 && c.pct !== null ? (c.delta > 0 ? " up" : " down") : "";
  return <span className={`delta${tone}`}>{r.previous ? text : "нет сравнения"}</span>;
}

function PageCell({ r }: { r: SitePageRow }) {
  return (
    <div style={{ minWidth: 0 }}>
      {r.title && <div style={{ fontWeight: 500 }}>{r.title}</div>}
      {r.url ? (
        <a href={r.url} target="_blank" rel="noopener noreferrer" className={r.title ? "small muted" : undefined} style={{ overflowWrap: "anywhere" }}>{r.path}</a>
      ) : (
        <span style={{ overflowWrap: "anywhere" }}>{r.path}</span>
      )}
      {r.group === "echo" && r.published_on && <div className="small muted">Статья Echo AI, вышла {fmtDate(r.published_on)}</div>}
    </div>
  );
}

/** Вкладка «Страницы и статьи»: существующие страницы и статьи сайта и статьи Echo AI по данным Метрики (решение 872). */
export function SitePagesPanel({ period, range, week = false }: { period: AnalyticsPeriod; range?: DateRange | null; week?: boolean }) {
  const api = useApi();
  const r = period === "custom" && range ? range : undefined;
  const q = useAsync(async () => {
    if (!r) return api.getSitePages(period);
    const p = await api.getSitePages(period, r);
    // «7 дней» считаются до конца утреннего сбора: пока последний день не собран, берем семь дней по последний собранный
    const last = week ? collectedWeek(p, r) : null;
    return last ? api.getSitePages(period, last) : p;
  }, [api, period, r?.from, r?.to, week]);
  if (q.status === "loading") return <LoadingBlock rows={6} label="Загружаем страницы сайта" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить страницы сайта" hint={errorText(q.error)} onRetry={q.retry} />;
  return <SitePagesBody p={q.data} asked={r} />;
}

export function SitePagesBody({ p, asked }: { p: SitePages; asked?: DateRange }) {
  const team = useTeam();
  const [group, setGroup] = useState<GroupFilter>("all");
  const [all, setAll] = useState(false);
  const blocked = pagesBlocked(p);
  const lead = useStopWhy("goals", blocked ? p.reason : null);
  const off = useSiteOff();
  const own = useSeatText();
  if (blocked && off) return <EmptyState title="Нет данных о страницах сайта" />;
  if (blocked) {
    return (
      <EmptyState title="Нет данных о страницах сайта" action={lead || needsConnectLink({ status: p.status, reason: p.reason }) ? <ConnectLink lead={lead} className="btn sm" /> : undefined}>
        {own(lead ? sentence(lead.note) : blocked)}
      </EmptyState>
    );
  }
  const leads = p.leads === "ok";
  const rows = p.rows.filter((r) => group === "all" || r.group === group);
  const shown = all ? rows : rows.slice(0, FIRST_ROWS);
  const count = (g: PageGroup) => p.groups.find((x) => x.key === g)?.pages ?? 0;
  const options: { id: GroupFilter; label: string }[] = [
    { id: "all", label: `Все (${p.rows.length})` },
    ...p.groups.map((g) => ({ id: g.key as GroupFilter, label: `${g.label} (${g.pages})` })),
  ];
  const notes = pagesNotes(p, fmtDate, off);
  const updates = pagesUpdates(p);
  return (
    <div className="stack-lg" data-role="site-pages">
      <p className="small muted">
        Источник: {p.origin}, страница, с которой начался визит; визиты без роботов. Период: {p.range ? periodRange(p.range, fmtDate) : "нет данных"}
        {p.previous_range ? `; прошлый период: ${periodRange(p.previous_range, fmtDate)}` : ""}.
      </p>
      {asked && p.range && p.range.to < asked.to && <p className="small" role="note" data-role="week-late">Страницы за {fmtDate(asked.to)} еще не собраны: здесь показаны 7 дней по {fmtDate(p.range.to)}.</p>}
      <div className="an-tiles" aria-label="Итоги по группам">
        {p.groups.map((g) => (
          <div key={g.key} className="an-tile" data-group={g.key}>
            <div className="small muted">{g.label}</div>
            <div className="an-val">{fmtValue(g.search)}</div>
            <div className="small muted">из поиска; всего визитов {fmtValue(g.visits)}{leads ? `, заявок ${fmtValue(g.leads)}` : ""}; страниц {g.pages}</div>
          </div>
        ))}
      </div>
      {count("echo") === 0 && <p className="small" data-role="no-echo">{p.period === "custom" ? "За эти даты статей Echo AI на сайте нет" : "Статей Echo AI на сайте пока нет"}: ниже существующие страницы и статьи сайта.</p>}
      <div className="row an-filters">
        <div className="seg" role="group" aria-label="Группа страниц">
          {options.map((o) => (
            <button key={o.id} type="button" aria-pressed={group === o.id} onClick={() => { setGroup(o.id); setAll(false); }}>{o.label}</button>
          ))}
        </div>
      </div>
      {rows.length === 0 ? (
        <p className="small">В этой группе за период нет страниц с визитами.</p>
      ) : (
        <div className="table-wrap cards-sm">
          <table className="t an-table t-cards dense">
            <thead>
              <tr>
                <th>Страница</th>
                <th className="r">Визиты из поиска</th>
                <th className="r">Все визиты</th>
                {leads && <th className="r">Заявки</th>}
                <th>Из поиска к прошлому периоду</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((r) => (
                <tr key={r.key} data-row={r.path} data-group={r.group}>
                  <td className="card-title"><PageCell r={r} /></td>
                  <td className="r" data-label="Визиты из поиска">{fmtValue(r.search)}</td>
                  <td className="r" data-label="Все визиты">{fmtValue(r.visits)}</td>
                  {leads && <td className="r" data-label="Заявки">{fmtValue(r.leads)}</td>}
                  <td className="wide" data-label="Из поиска к прошлому периоду"><ChangeCell r={r} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {rows.length > shown.length && (
        <div><button type="button" className="btn sm" onClick={() => setAll(true)}>Показать все страницы ({rows.length})</button></div>
      )}
      <div className="stack" style={{ gap: 4 }}>
        {notes.map((n) => <p key={n} className="small muted">{n}</p>)}
        {p.notes.map((n) => <p key={n} className="small muted">{n}</p>)}
        {!leads && p.leads_text && <p className="small muted">Заявки: {off ? "нет данных" : p.leads_text}.</p>}
      </div>
      {team && updates.shown.length > 0 && (
        <div className="small" data-role="search-updates">
          <div>{p.previous_range && !p.previous_reason ? "За нынешний и прошлый периоды" : "За этот период"} вышли обновления поиска:</div>
          <ul style={{ margin: "2px 0 0", paddingLeft: 18 }}>
            {updates.shown.map((u) => <li key={u.id}>{PLATFORM[u.platform]}, {span(u.from, u.to)}: {u.title}</li>)}
          </ul>
          {updates.more > 0 && <div className="muted">И еще {updates.more} в справочнике.</div>}
          <a href={`${SITE_URL}/obnovleniya/`} target="_blank" rel="noopener noreferrer">Справочник обновлений</a>
        </div>
      )}
    </div>
  );
}
