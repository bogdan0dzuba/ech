import { useState, type ReactNode } from "react";
import { ConnectLink } from "./ConnectLink";
import { useApi } from "../api/context";
import { ApiRequestError, type PageTaskDone, type PageTaskKind, type PageTaskStatus, type PageTrial, type PageWatch, type PageWatchRow, type SearchProblem, type StuckArticle } from "../api/types";
import { useSessionOptional } from "../auth/session";
import { errorText } from "../errors";
import { isOwner } from "../roles";
import { Badge, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { PageCycleBlock } from "./PageCycle";
import { PageTrialBlock, TRIAL_ERROR } from "./PageTrial";
import { fmtValue } from "./analyticsModel";

const FIRST_ROWS = 10;

export const KIND_TEXT: Record<PageTaskKind, { title: string; what: string }> = {
  fix: { title: "Исправить адрес", what: "Адрес стоит в карте сайта, но в поиск попасть не может. Открыть страницу для поиска или убрать адрес из карты." },
  title: { title: "Переписать заголовок", what: "Google показывает страницу на первой странице, а кликают реже 2%. Переписать title и описание." },
  merge: { title: "Слить с похожей", what: "Поиск страницу не берет, и есть похожая сильная. Перенести полезное туда и поставить переадресацию 301. Переадресацию ставит человек." },
  rework: { title: "Переделать текст", what: "Поиск страницу не берет, а сливать ее не с чем, или на нее приходят из поиска, или о визитах нет данных. Дополнить фактами и ответами на вопрос." },
  links: { title: "Поставить ссылки", what: "Google страницу еще не читал. О качестве текста это ничего не говорит: поставить на нее ссылки с читаемых страниц." },
};
const REASON: Record<string, string> = {
  noindex: "закрыта от индексации (noindex)", redirect: "переадресует на другой адрес", not_found: "не найдена (404)", blocked: "Google не смог открыть",
  canonical: "Google выбрал главным другой адрес", low_ctr: "мало кликов", google_not_taken: "Google прочитал и не взял",
  yandex_low_quality: "Яндекс исключил: малоценная", both: "не взяли ни Google, ни Яндекс", not_crawled: "Google еще не читал",
};
const STATUS: Record<PageTaskStatus, string> = { in_work: "В работе", done: "Сделано", dismissed: "Не нужно" };
export const NOT_READY: Record<string, string> = {
  not_connected: "Google Search Console не подключен: без него не видно, какие страницы есть в поиске.",
  action_required: "Google просит подключить доступ заново.",
  no_permission: "Нет доступа к Search Console: Google нужно подключить заново и разрешить чтение.",
  no_site: "Сайт Search Console не выбран.",
};
const RUN_ERROR: Record<string, string> = {
  timeout: "не хватило времени, остальные адреса проверим завтра", daily_limit: "проверили предел Google за сутки, остальные завтра",
  rate_limited: "Google ограничил число запросов, продолжим завтра", unavailable: "Google не отвечал, продолжим завтра",
  unanswered: "на часть адресов Google не ответил, спросим еще раз завтра",
  action_required: "Google просит подключить доступ заново",
  property_partial: "выбранный сайт Search Console покрывает не все адреса карты, остальные считаем непроверенными",
  property_mismatch: "выбранный сайт Search Console не покрывает адреса карты сайта, выберите другой в «Подключениях»",
};
const GATE_REASON: Record<string, string> = {
  low: "сейчас меньше", unchecked: "проверены еще не все адреса", no_data: "проверки еще не было",
};

/** Что значит запрет: одинаково при первом включении и у кнопки, когда проверка уже идет. */
const HOLD_MEANS = "С запретом статьи стоят и тогда, когда доля неизвестна: до первой полной проверки, без доступа к Google или карте сайта. Оплаченные статьи не сгорают, переносятся на следующий месяц. Снять запрет можно в любой день.";

/** Второе правило системы (docs/PAGE-WATCH.md, раздел 3): последние статьи. Первое, доля страниц, названо рядом. */
const RECENT_RULE = "Google не взял больше половины из 10 последних статей, вышедших не меньше 14 дней назад";

const watchError = (e: unknown) => (e instanceof ApiRequestError && (e.code === "not_in_queue" ? "Этой страницы уже нет в списке. Обновите экран." : NOT_READY[e.code] ?? TRIAL_ERROR[e.code])) || errorText(e);
const runError = (code: string, known: boolean) => (code.startsWith("sitemap_") ? `карта сайта не прочиталась${known ? ", список адресов прежний" : ""}` : RUN_ERROR[code] ?? "проверка прервалась, продолжим завтра");
const path = (url: string) => { try { return decodeURI(url.replace(/^https?:\/\/[^/]+/i, "")) || "/"; } catch { return url; } };
export const sharePct = (w: Pick<PageWatch, "indexed" | "total">) => (w.indexed !== null && w.total ? Math.floor((w.indexed * 100) / w.total) : null);

function Page({ url, title }: { url: string; title: string | null }) {
  return (
    <div style={{ minWidth: 0 }}>
      {title && <div style={{ fontWeight: 500 }}>{title}</div>}
      <a href={url} target="_blank" rel="noopener noreferrer" className={title ? "small muted" : undefined} style={{ overflowWrap: "anywhere" }}>{path(url)}</a>
    </div>
  );
}

/** Последние статьи, которых Google не взял: из-за них стоит выпуск. У блога на поддомене страниц в очереди ниже нет, поэтому сказано и что с ними делать. */
function StuckArticles({ items }: { items: StuckArticle[] }) {
  if (!items.length) return null;
  return (
    <details data-role="stuck-articles">
      <summary><b>Какие статьи Google не взял</b> ({items.length})</summary>
      <div className="stack small" style={{ marginTop: 8 }}>
        {items.some((a) => a.blog) && <p className="muted">Вышедшие статьи блога на поддомене Echo AI не переписывает, и в списках ниже их нет. Помогут ссылки на них с сайта. Самые слабые статьи можно снять.</p>}
        <ul className="stack" style={{ margin: 0, paddingLeft: 18 }}>
          {items.map((a) => (
            <li key={a.url} style={{ overflowWrap: "anywhere" }}>
              <a href={a.url} target="_blank" rel="noopener noreferrer">{a.title ?? path(a.url)}</a>
              <div className="muted">{a.blog ? a.url.replace(/^https?:\/\//i, "").split("/")[0] : ""}{a.blog && ": "}{REASON[a.reason] ?? "нет данных"}</div>
            </li>
          ))}
        </ul>
      </div>
    </details>
  );
}

type OnEdit = (url: string, what: "title" | "link") => void;

function Group({ kind, count, rows, decide, onEdit, trial }: { kind: PageTaskKind; count: number; rows: PageWatchRow[]; trial?: ReactNode; decide: ((r: PageWatchRow, s: PageTaskStatus) => void) | null; onEdit?: OnEdit }) {
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, FIRST_ROWS);
  return (
    <details data-kind={kind}>
      <summary><b>{KIND_TEXT[kind].title}</b> ({count})</summary>
      <div className="stack" style={{ marginTop: 8 }}>
        <p className="small muted">{KIND_TEXT[kind].what}</p>
        {trial}
        <div className="table-wrap cards-sm">
          <table className="t t-cards">
            <thead><tr><th>Страница</th><th>Почему</th><th>Показы Google</th><th>Визиты из поиска</th>{decide && <th>Решение</th>}</tr></thead>
            <tbody>
              {shown.map((r) => (
                <tr key={r.url} data-row={path(r.url)}>
                  <td className="card-title"><Page url={r.url} title={r.title} />{r.target_url && <div className="small">Слить с: <a href={r.target_url} target="_blank" rel="noopener noreferrer" style={{ overflowWrap: "anywhere" }}>{path(r.target_url)}</a></div>}</td>
                  <td data-label="Почему">{REASON[r.reason] ?? "нет данных"}{r.trial && <div className="small muted">{r.trial === "link" ? "в проверке: нужна ссылка" : "контрольная: не трогаем"}</div>}{kind === "title" && <div className="small muted">кликов {fmtValue(r.clicks)}, позиция {fmtValue(r.position, "dec")}</div>}</td>
                  <td data-label="Показы Google">{fmtValue(r.impressions)}</td>
                  <td data-label="Визиты из поиска">{fmtValue(r.visits)}</td>
                  {decide && <td className="wide" data-label="Решение">{r.trial !== "control" && <div className="row" style={{ gap: 6 }}>{onEdit && kind === "title" && <button type="button" className="btn sm primary" onClick={() => onEdit(r.url, "title")}>Предложить текст</button>}{onEdit && kind === "links" && <button type="button" className="btn sm primary" onClick={() => onEdit(r.url, "link")}>Подобрать место</button>}{!r.trial && <><button type="button" className="btn sm" onClick={() => decide(r, "in_work")}>В работу</button><button type="button" className="btn sm" onClick={() => decide(r, "dismissed")}>Не нужно</button></>}</div>}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {rows.length > shown.length && <div><button type="button" className="btn sm" onClick={() => setAll(true)}>Показать все ({rows.length})</button></div>}
        {count > rows.length && <p className="small muted">Показаны первые {rows.length} из {count}.</p>}
      </div>
    </details>
  );
}

function Decided({ items, decide }: { items: PageTaskDone[]; decide: ((t: PageTaskDone, s: PageTaskStatus | null) => void) | null }) {
  if (!items.length) return null;
  return (
    <details data-role="decided">
      <summary><b>Решения и результат</b> ({items.length})</summary>
      <div className="stack" style={{ marginTop: 8 }}>
        <p className="small muted">Визиты из поиска по Метрике за 28 дней: на дату решения и сейчас. У слияния считаем страницу, с которой слили.</p>
        <div className="table-wrap cards-sm">
          <table className="t t-cards">
            <thead><tr><th>Страница</th><th>Что делаем</th><th>Было</th><th>Сейчас</th>{decide && <th>Решение</th>}</tr></thead>
            <tbody>
              {items.map((t) => (
                <tr key={t.kind + t.url} data-decided={path(t.url)}>
                  <td className="card-title"><Page url={t.url} title={null} />{t.target_url && <div className="small">Слить с: {path(t.target_url)}</div>}</td>
                  <td data-label="Что делаем">{KIND_TEXT[t.kind].title}<div className="small muted">{STATUS[t.status]}</div></td>
                  <td data-label="Было">{fmtValue(t.base_visits)}</td>
                  <td data-label="Сейчас">{fmtValue(t.visits)}</td>
                  {decide && <td className="wide" data-label="Решение"><div className="row" style={{ gap: 6 }}>{t.status === "in_work" && <button type="button" className="btn sm" onClick={() => decide(t, "done")}>Сделано</button>}<button type="button" className="btn sm" onClick={() => decide(t, null)}>Вернуть</button></div></td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </details>
  );
}

const ENGINES: Record<SearchProblem["engine"], string> = { google: "Google", yandex: "Яндекс", site: "Наша проверка" };

/** Причины, по которым страниц нет в поиске: то, о чем Google и Яндекс пишут письма, но найденное раньше письма. */
export function Problems({ items }: { items: SearchProblem[] }) {
  if (!items.length) return null;
  return (
    <div className="stack" data-role="search-problems">
      <h3 className="an-h">Что мешает страницам попасть в поиск</h3>
      <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
        {items.map((p) => (
          <li key={p.engine + p.code} data-problem={p.code}>
            <b>{ENGINES[p.engine]}: {p.title}</b>{p.pages !== null && `, страниц: ${fmtValue(p.pages)}`}
            <div>{p.text}</div>
            {!!p.links?.length && <details><summary>Где стоят ссылки ({fmtValue(p.links.length)})</summary><ul style={{ margin: 0, paddingLeft: 18 }}>{p.links.map((l) => <li key={l.page} style={{ overflowWrap: "anywhere" }}><a href={l.page} target="_blank" rel="noopener noreferrer">{l.page}</a> ведет на {l.to.join(", ")}</li>)}</ul></details>}
            {p.since && <div className="muted">Нашли {fmtDate(p.since)}{p.seen && fmtDate(p.seen) !== fmtDate(p.since) && `, данные на ${fmtDate(p.seen)}`}</div>}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** «Страницы в поиске» (решение 1344): доля карты сайта в индексе Google, запрет новых статей и очередь слабых страниц. */
export function PageWatchPanel({ onEdit, onLinks }: { onEdit?: OnEdit; onLinks?: (urls: string[]) => void } = {}) {
  const api = useApi();
  const q = useAsync(() => api.getPageWatch(), [api]);
  return (
    <section className="stack" aria-label="Страницы в поиске" data-role="page-watch">
      <h2 className="an-h">Страницы в поиске</h2>
      {q.status === "loading" ? <LoadingBlock rows={3} label="Загружаем состояние страниц" />
        : q.status === "error" ? <ErrorState title="Не удалось загрузить состояние страниц" hint={errorText(q.error)} onRetry={q.retry} />
        : <Body first={q.data} onEdit={onEdit} onLinks={onLinks} />}
    </section>
  );
}

function Body({ first, onEdit, onLinks }: { first: PageWatch; onEdit?: OnEdit; onLinks?: (urls: string[]) => void }) {
  const api = useApi();
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const owner = me !== null && isOwner(me) && !me.support;
  const [w, setW] = useState(first);
  const [hold, setHold] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const run = async (act: () => Promise<PageWatch>) => {
    if (busy) return;
    setBusy(true);
    setProblem(null);
    try { setW(await act()); } catch (e) { setProblem(watchError(e)); } finally { setBusy(false); }
  };
  const save = (enabled: boolean | undefined, hold_new: boolean) => run(() => api.savePageWatch({ enabled, hold_new }));
  const failure = problem && <p className="small" role="alert">{problem}</p>;

  const recent = w.gate.by.includes("recent");
  if (!w.enabled) {
    return (
      <>
        <Problems items={w.problems} />
        <p className="small">Раз в сутки спрашиваем у Google про каждый адрес карты сайта, есть ли он в поиске, и собираем список страниц, которые стоит переделать, слить или исправить.</p>
        {w.gate.hold_new && <p className="small" data-role="hold">Новые статьи не выходят: {recent ? `${RECENT_RULE}. ${w.starts_itself ? "Сейчас проверка страниц выключена: когда включится, решим заново." : "Проверка страниц выключена, поэтому сам выпуск не возобновится."}` : "проверка страниц выключена, доля в индексе неизвестна."} {owner && <button type="button" className="btn sm" disabled={busy} onClick={() => save(undefined, false)}>Снять запрет</button>}</p>}
        {w.not_ready ? (
          <p className="small">{NOT_READY[w.not_ready] ?? "Проверка пока недоступна."} <ConnectLink /></p>
        ) : w.starts_itself ? (
          <p className="small" data-role="starts-itself">Включится сама в ближайшие сутки. Будем хранить состояние, показы и клики Google по всем страницам сайта. Выключите проверку или отключите Google, и мы их сотрем. {owner && <button type="button" className="btn sm" disabled={busy} onClick={() => save(false, w.gate.hold_new)}>Не включать</button>}</p>
        ) : owner ? (
          <>
            <p className="small muted">Для этого Echo AI будет хранить состояние, показы и клики Google по всем страницам сайта. Выключите проверку или отключите Google, и мы их сотрем вместе с проверкой ссылок.</p>
            <p className="small" data-role="auto-hold">С проверкой Echo AI сам остановит новые статьи, если в индексе Google меньше {w.gate.min_share}% страниц и хотя бы 50 Google не прочитал или не взял, или если {RECENT_RULE}. Возобновит тоже сам, когда доля дойдет до {w.gate.min_share}%, а последние статьи Google возьмет. Вы можете сделать это в любой день. Галочка ниже строже.</p>
            <label className="row small" style={{ gap: 8 }}><input type="checkbox" checked={hold} onChange={(e) => setHold(e.target.checked)} />Не выпускать новые статьи, пока в индексе Google меньше {w.gate.min_share}% страниц</label>
            <p className="small muted">{HOLD_MEANS}</p>
            <div><button type="button" className="btn primary" disabled={busy} onClick={() => save(true, hold)}>Включить проверку</button></div>
          </>
        ) : <p className="small">Включить проверку может владелец проекта.</p>}
        {failure}
      </>
    );
  }

  const share = sharePct(w);
  const start = w.history[0];
  const canDecide = me !== null && !me.support;
  const decide = canDecide ? (r: PageWatchRow, kind: PageTaskKind, status: PageTaskStatus) => run(() => api.decidePage({ url: r.url, kind, status })) : null;
  const checked = w.checked ?? 0;
  const all = w.total !== null && checked >= w.total;
  const groups = w.groups.filter((g) => g.count > 0);
  const trialBlock = (t: PageTrial) => <PageTrialBlock trial={t} busy={busy} onLink={onEdit ? (url) => onEdit(url, "link") : null} onLinks={onLinks} onSet={owner ? (on) => run(() => api.setPageTrial(on)) : null} />;
  return (
    <>
      {w.not_ready && <p className="small" role="status" data-role="not-ready">Проверка стоит, числа ниже прежние. {NOT_READY[w.not_ready] ?? "Проверка пока недоступна."} <ConnectLink /></p>}
      <div className="an-tiles">
        <div className="an-tile"><div className="small muted">В индексе Google</div><div className="an-val">{share === null ? "нет данных" : `${share}%`}</div><div className="small muted">{w.total === null ? (w.run.at ? "карту сайта пока не прочитали" : "первая проверка впереди") : checked === 0 ? `адресов в карте ${fmtValue(w.total)}, проверенных пока нет` : `${fmtValue(w.indexed)} из ${fmtValue(w.total)} адресов карты${all ? "" : `, проверено ${fmtValue(checked)}`}`}</div></div>
        <div className="an-tile"><div className="small muted">В поиске Яндекса</div><div className="an-val">{fmtValue(w.yandex_in_search)}</div><div className="small muted">адресов карты</div></div>
        <div className="an-tile"><div className="small muted">Визиты из поиска, 28 дней</div><div className="an-val">{fmtValue(w.visits.search)}</div><div className="small muted">Метрика; прошлые 28 дней: {fmtValue(w.visits.previous)}</div></div>
      </div>
      <p className="small" data-role="hold">
        {w.gate.hold_new
          ? w.gate.blocked
            ? <><Badge tone="warn">Новые статьи не выходят</Badge> {!(recent && w.gate.by.length === 1) && <>Нужно {w.gate.min_share}% страниц в индексе Google: {GATE_REASON[w.gate.reason ?? ""] ?? "свежей проверки нет"}. </>}{recent && <>Echo AI остановил выпуск сам: {RECENT_RULE}{w.gate.stuck !== null && ` (сейчас не взято: ${fmtValue(w.gate.stuck)})`}. Возобновит, когда вне индекса останется не больше 4 из них. </>}{w.gate.by.includes("share") && "Echo AI остановил выпуск сам: Google не читает или не берет уже вышедшие страницы, сначала чиним их. "}Вышедшие статьи и ручная публикация не затронуты.</>
            : <><Badge tone="ok">Новые статьи выходят</Badge> В индексе Google не меньше {w.gate.min_share}% страниц. Опустится ниже: выпуск остановится сам.</>
          : w.gate.auto === "released"
            ? <>Запрет новых статей сняли вручную. Сам он вернется, только если Google сначала возьмет достаточно страниц и последних статей, а потом снова перестанет.</>
            : <>Запрета новых статей нет. Поставим его сами, если в индексе Google меньше {w.gate.min_share}% страниц и хотя бы 50 Google не прочитал или не взял, или если {RECENT_RULE}.</>}
      </p>
      {w.gate.blocked && <StuckArticles items={w.gate.articles} />}
      <Problems items={w.problems} />
      {w.cycle && <PageCycleBlock cycle={w.cycle} />}
      {groups.length > 0 ? groups.map((g) => <Group key={g.kind} kind={g.kind} count={g.count} rows={g.rows} decide={decide && ((r, s) => decide(r, g.kind, s))} onEdit={onEdit}
          trial={g.kind === "links" && w.trial ? trialBlock(w.trial) : undefined} />)
        : checked > 0 && <p className="small">{all ? "Страниц, с которыми нужно что-то делать, сейчас нет." : "Среди проверенных страниц нет тех, с которыми нужно что-то делать."}</p>}
      {w.trial && !groups.some((g) => g.kind === "links") && trialBlock(w.trial)}
      <Decided items={w.decided} decide={canDecide ? (t, status) => run(() => api.decidePage({ url: t.url, kind: t.kind, status })) : null} />
      {failure}
      <p className="small muted">
        {w.run.at ? `Проверка: ${fmtDate(w.run.at)}${w.run.error ? `, ${runError(w.run.error, w.total !== null)}` : ""}. ` : "Первая проверка пройдет в ближайшие сутки. "}
        {w.numbers && `Показы Google: ${fmtDate(w.numbers.from)} – ${fmtDate(w.numbers.to)}. `}
        {start && w.history.length > 1 && `${fmtDate(start.day)} в индексе было ${fmtValue(start.indexed)} из ${fmtValue(start.total)}. `}
        Главную страницу в список не включаем.
      </p>
      {owner && !w.gate.hold_new && <p className="small muted">{HOLD_MEANS}</p>}
      {owner && (
        <div className="row" style={{ gap: 8 }}>
          <button type="button" className="btn sm" disabled={busy} onClick={() => save(undefined, !w.gate.hold_new)}>{w.gate.hold_new ? "Снять запрет новых статей" : `Не выпускать статьи, пока в индексе меньше ${w.gate.min_share}%`}</button>
          <button type="button" className="btn sm" disabled={busy} onClick={() => save(false, w.gate.hold_new)}>Выключить проверку</button>
        </div>
      )}
    </>
  );
}
