import { useState } from "react";
import { useApi } from "../../api/context";
import type { PageEditItem, PageEditState, PageTaskDone, PageTaskKind, PageWatch, StuckPlace } from "../../api/types";
import { useSessionOptional, useSiteOff } from "../../auth/session";
import { errorText } from "../../errors";
import { decides, isOwner, isTeam } from "../../roles";
import { ErrorState, fmtDate, LoadingBlock, useAsync } from "../../ui/kit";
import { PageEditOffer } from "../PageEditConsent";
import { NOT_READY, Problems } from "../PageWatch";
import { fmtValue } from "../analyticsModel";
import { ConnectLink, useSeatText } from "../ConnectLink";
import { ImprovedPages } from "./ImprovedPages";
import { LiftedPages } from "./LiftedPages";

const DONE: Record<PageTaskKind, string> = {
  title: "обновили заголовок и описание",
  links: "поставили ссылки с других страниц сайта",
  rework: "переработали текст",
  merge: "объединили с похожей страницей",
  fix: "исправили адрес для поиска",
};

export interface PageWork {
  url: string;
  done: string[];
  /** Визиты из поиска за 28 дней: на дату решения и сейчас. null: сравнить не с чем. */
  before: number | null;
  now: number | null;
}

/** Адрес без хвостовой косой: в карте сайта и в правке одна страница бывает записана по-разному. */
const pageKey = (url: string) => url.replace(/\/+$/, "");

/**
 * Что сделано со страницами: решения «сделано» и проверенные на живой странице правки, одна строка на страницу.
 * visitsTo: последний день нынешних визитов. Если после решения новых дней нет, «было» и «сейчас» это одно окно: не сравниваем.
 * Возвращенные и незаконченные правки сюда не попадают; возвращенную не засчитываем, даже если решение осталось «сделано».
 */
export function pageWorks(decided: PageTaskDone[], edits: PageEditItem[], visitsTo: string | null): PageWork[] {
  const target = (e: PageEditItem) => ({ url: e.link?.url ?? e.url, kind: (e.link ? "links" : "title") as PageTaskKind });
  const id = (url: string, kind: PageTaskKind) => `${kind} ${pageKey(url)}`;
  const own = edits.filter((e) => e.kind === "edit");
  const live = new Set(own.filter((e) => e.status === "verified").map((e) => id(target(e).url, target(e).kind)));
  const undone = new Set(own.filter((e) => e.status === "rolled_back").map((e) => id(target(e).url, target(e).kind)).filter((x) => !live.has(x)));
  const pages = new Map<string, PageWork & { base: string }>();
  const add = (url: string, kind: PageTaskKind, t?: PageTaskDone) => {
    const key = pageKey(url);
    const row = pages.get(key) ?? { url, done: [], before: null, now: null, base: "" };
    if (!row.done.includes(DONE[kind])) row.done.push(DONE[kind]);
    // у страницы с двумя работами «было» берем до первой из них
    if (t && t.base_visits !== null && t.visits !== null && t.base_to !== null && visitsTo !== null && visitsTo > t.base_to && (row.before === null || t.base_to < row.base)) {
      Object.assign(row, { before: t.base_visits, now: t.visits, base: t.base_to });
    }
    pages.set(key, row);
  };
  for (const t of decided) {
    if (t.status === "done" && !undone.has(id(t.url, t.kind))) add(t.kind === "merge" && t.target_url ? t.target_url : t.url, t.kind, t);
  }
  for (const e of own) if (e.status === "verified") add(target(e).url, target(e).kind);
  return [...pages.values()].map(({ base: _, ...row }) => row);
}

/** Сервер отдает последние 30 правок (LIST_LIMIT в app/echo_api/page_edit.py): при полном списке часть сделанного могла не попасть. */
const EDIT_LIMIT = 30;

/** Последние статьи, которых нет в Google. «Улучшаем» говорим только о статьях самого сайта: вышедшее в блоге на поддомене не правим. */
const RECENT: Record<StuckPlace | "none", string> = {
  site: "Google пока не берет больше половины последних статей, поэтому сначала улучшаем их.",
  blog: "Google пока не берет многие из последних статей блога.",
  both: "Google пока не берет больше половины последних статей сайта и блога. Те, что на самом сайте, сначала улучшаем.",
  none: "Google пока не берет больше половины последних статей.",
};

/** Почему новые статьи стоят: словами, без обещания, что пауза снимется сама, когда проверка выключена. */
function pauseText(w: PageWatch): string {
  if (!w.enabled && w.starts_itself && !w.not_ready) return "Новые статьи на паузе: стоит запрет на выпуск. Проверка страниц включится сама в ближайшие сутки, тогда решим заново.";
  if (!w.enabled) return "Новые статьи на паузе: стоит запрет на выпуск, а проверка страниц выключена, поэтому сама пауза не снимется.";
  const need = `Выпускаем, когда в Google есть не меньше ${w.gate.min_share}% страниц сайта`;
  if (w.gate.by.includes("recent")) return `Новые статьи на паузе: ${RECENT[w.gate.place ?? "none"]} ${w.gate.by.length > 1 ? `${need} и последние статьи он берет` : "Продолжим, когда Google их возьмет"}.`;
  if (w.gate.auto === "held") return `Новые статьи на паузе: Google пока не берет многие страницы сайта, поэтому сначала улучшаем их. ${need}.`;
  if (w.gate.reason === "low") return `Новые статьи на паузе. ${need}, по последней проверке меньше.`;
  // причины нет: доля была достаточной, но проверка устарела (например, Google просит подключить доступ заново)
  const why = w.gate.reason === "unchecked" ? "свежей проверки по всем страницам пока нет" : w.gate.reason === "no_data" ? "проверки еще не было" : "свежей проверки нет";
  return `Новые статьи на паузе. ${need}, а ${why}.`;
}

const path = (url: string) => { try { return decodeURI(url.replace(/^https?:\/\/[^/]+/i, "")) || "/"; } catch { return url; } };
const share = (part: number | null, total: number | null) => (part !== null && total ? `${Math.floor((part * 100) / total)}%` : null);

/** Итог по страницам сайта для клиента: сколько их в поиске, что мы сделали и что стало. Списки работы только у команды. */
export function PagesOutcome() {
  const api = useApi();
  const watch = useAsync(() => api.getPageWatch(), [api]);
  // правок у сайта может не быть вовсе: их сбой не прячет числа поиска
  const edits = useAsync(() => api.getPageEdit(), [api]);
  if (watch.status === "loading" || edits.status === "loading") return <LoadingBlock rows={2} label="Загружаем состояние страниц" />;
  if (watch.status === "error") return <ErrorState title="Не удалось загрузить состояние страниц" hint={errorText(watch.error)} onRetry={watch.retry} />;
  return <Outcome first={watch.data} edits={edits.status === "ready" ? edits.data : null} />;
}

function Outcome({ first, edits: firstEdits }: { first: PageWatch; edits: PageEditState | null }) {
  const api = useApi();
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const [w, setW] = useState(first);
  const [permission, setPermission] = useState(firstEdits);
  const edits = permission?.edits ?? null;
  const [busy, setBusy] = useState(false);
  const own = useSeatText();
  const [problem, setProblem] = useState<string | null>(null);
  const works = pageWorks(w.decided, edits ?? [], w.visits.to);
  const measured = works.filter((x) => x.before !== null && x.now !== null);
  const sum = (f: "before" | "now") => measured.reduce((n, x) => n + (x[f] ?? 0), 0);
  const active = new Set(w.decided.filter((t) => t.status === "in_work").map((t) => pageKey(t.url))).size;
  const google = w.enabled ? share(w.indexed, w.total) : null;
  // неполная проверка занижает долю: рост с нее был бы ходом проверки, а не поиска
  const full = w.checked !== null && w.checked === w.total;
  const start = full && w.history.length > 1 && w.history[0].checked === w.history[0].total ? w.history[0] : null;
  const yandex = w.enabled ? w.yandex_in_search : null;
  const paused = w.gate.hold_new && w.gate.blocked;
  // разрешения давал владелец проекта: отозвать их он может и без инструментов команды
  // сайт отключен: ничего не просим и сроков не обещаем (№1206, замечание 46)
  const off = useSiteOff();
  const ownerClient = me !== null && isOwner(me) && !isTeam(me);
  // сайт ведет сотрудник, а клиент вошел: разрешает и отзывает он же, остальное за сотрудником (Issue #1671)
  const may = me !== null && decides(me) && !isTeam(me);
  const allowed = (ownerClient && w.enabled) || (may && permission?.enabled === true);
  const asked = !off && may && permission !== null && permission.available && !permission.auto;
  // у команды те же причины в «Инструментах команды»
  const problems = off || (me !== null && isTeam(me)) ? [] : w.problems;
  if (!w.enabled && !problems.length && !paused && !works.length && !active && !allowed && !asked && !(may && edits === null)) return null;

  if (off && !google && yandex === null && !works.length && !allowed && edits !== null) return null;

  const run = async (act: () => Promise<void>) => {
    if (busy) return;
    setBusy(true); setProblem(null);
    try { await act(); } catch (e) { setProblem(errorText(e)); } finally { setBusy(false); }
  };
  return (
    <section className="stack" aria-label="Сайт в поиске" data-role="pages-outcome">
      <h2 className="an-h">Сайт в поиске</h2>
      {(google || yandex !== null) && (
        <div className="an-tiles">
          {google && (
            <div className="an-tile">
              <div className="small muted">Страниц сайта в Google</div>
              <div className="an-val">{google}</div>
              <div className="small muted">{fmtValue(w.indexed)} из {fmtValue(w.total)}{!full && w.checked !== null && `, проверено пока ${fmtValue(w.checked)}`}{start && `; ${fmtDate(start.day)} было ${fmtValue(start.indexed)} из ${fmtValue(start.total)}`}</div>
            </div>
          )}
          {yandex !== null && <div className="an-tile"><div className="small muted">Страниц сайта в Яндексе</div><div className="an-val">{fmtValue(yandex)}</div></div>}
        </div>
      )}
      {!off && w.enabled && !google && !w.not_ready && <p className="small muted">{w.total === null && w.run.at ? "Сколько страниц сайта есть в Google, пока не знаем: карту сайта прочитать не удалось. Пробуем раз в сутки." : "Сколько страниц сайта есть в Google, покажем после первой проверки."}</p>}
      {!off && w.enabled && w.not_ready && (
        <p className="small" role="status" data-role="not-ready">
          Проверка страниц стоит{google && ", числа прежние"}. {own(NOT_READY[w.not_ready] ?? "Проверка пока недоступна.")} <ConnectLink />
        </p>
      )}
      <Problems items={problems} />
      {paused && !off && (
        <p className="small" data-role="paused">
          {pauseText(w)} Оплаченные статьи не сгорают.{" "}
          {ownerClient && <button type="button" className="btn sm" disabled={busy} onClick={() => void run(async () => setW(await api.savePageWatch({ hold_new: false })))}>Возобновить выпуск</button>}
        </p>
      )}
      {problem && <p className="small" role="alert">{problem}</p>}
      {works.length > 0 && (
        <>
          <p>
            <b>Улучшили страниц: {(edits?.length ?? 0) >= EDIT_LIMIT && "не меньше "}{fmtValue(works.length)}.</b>{" "}
            {measured.length > 0
              ? <>Визиты из поиска за 28 дней{measured.length < works.length && ` (по ${fmtValue(measured.length)} из них есть данные)`}: было {fmtValue(sum("before"))}, сейчас {fmtValue(sum("now"))}.</>
              : off ? "Данных о визитах на них нет." : "Визиты на них покажем, когда накопятся данные."}
          </p>
          <details>
            <summary>Что сделали</summary>
            <ul className="small" style={{ margin: "8px 0 0", paddingLeft: 18 }}>
              {works.map((x) => (
                <li key={x.url} style={{ overflowWrap: "anywhere" }}>
                  <a href={x.url} target="_blank" rel="noopener noreferrer">{path(x.url)}</a>: {x.done.join(", ")}
                  {x.before !== null && x.now !== null && <span className="muted">; визиты из поиска: было {fmtValue(x.before)}, сейчас {fmtValue(x.now)}</span>}
                </li>
              ))}
            </ul>
            <p className="small muted" style={{ marginTop: 8 }}>Яндекс Метрика. На визиты влияют и сезон, и сам поиск: это наблюдение, а не доказанный вклад правок.</p>
          </details>
        </>
      )}
      <ImprovedPages />
      <LiftedPages />
      {active > 0 && !off && <p className="small">Сейчас улучшаем страниц: {fmtValue(active)}.</p>}
      {asked && <PageEditOffer state={permission} onState={setPermission} />}
      {allowed && (
        <details data-role="permissions">
          <summary>Ваши разрешения</summary>
          <div className="stack" style={{ marginTop: 8 }}>
            {ownerClient && w.enabled && (
              <div className="row" style={{ gap: 8 }}>
                <span className="small">Проверка страниц в Google и Яндексе. Выключите, и собранные состояния и числа по страницам сотрутся.</span>
                <button type="button" className="btn sm" disabled={busy} onClick={() => void run(async () => setW(await api.savePageWatch({ enabled: false, hold_new: w.gate.hold_new })))}>Выключить проверку</button>
              </div>
            )}
            {permission?.enabled && (
              <div className="row" style={{ gap: 8 }}>
                <span className="small">Правка заголовков, описаний и ссылок на страницах сайта{permission.auto ? ": заголовки слабых страниц меняем сами, остальное согласует сотрудник Echo AI" : permission.staff && ", каждую согласует сотрудник Echo AI"}. Выключите, и предложения и ссылки в очереди снимутся. Если прежнее нужно вернуть, напишите нам до выключения.</span>
                <button type="button" className="btn sm" disabled={busy} onClick={() => void run(async () => setPermission(await api.setPageEditPermission(false)))}>Выключить правку страниц</button>
              </div>
            )}
          </div>
        </details>
      )}
      {edits === null && <p className="small muted">Сведения о правках страниц и разрешении на них не загрузились. Обновите экран.</p>}
    </section>
  );
}
