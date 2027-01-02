import { useApi } from "../../api/context";
import type { LiftedPage } from "../../api/types";
import { errorText } from "../../errors";
import { fmtDate, plural, useAsync } from "../../ui/kit";
import { fmtValue } from "../analyticsModel";

const path = (url: string) => { try { return decodeURI(url.replace(/^https?:\/\/[^/]+/i, "")) || "/"; } catch { return url; } };
const UNKNOWN: Record<string, string> = {
  few_shows: "показов стало мало, судить не по чему",
  no_numbers: "поиск не прислал чисел, сравнить не с чем",
  link_gone: "ссылку убрали, сравнивать не стали",
  changed_too: "за это время меняли и саму страницу, что помогло, не понять",
};

/** Место сдвинулось, а сервер ссылке этого не приписал: говорить «не изменилось» нельзя. */
const shifted = (p: LiftedPage) => p.result === "same" && p.reason !== null && !!p.before && !!p.after && p.before.position !== null && p.after.position !== null && p.before.position !== p.after.position;

/** Что стало с местом страницы после ссылки: словами, без вывода, которого числа не доказывают. */
export function liftText(p: LiftedPage): string {
  const engine = p.engine === "google" ? "Google" : "Яндекс";
  if (p.result === null) return `${engine}: ссылка на сайте с ${fmtDate(p.placed_at)}${p.due_at ? `, место сравним после ${fmtDate(p.due_at)}` : ""}`;
  if (p.result === "unknown") return `${engine}: ${UNKNOWN[p.reason ?? ""] ?? "сравнить не вышло"}`;
  const was = p.before?.position ?? null, now = p.after?.position ?? null;
  const places = was !== null && now !== null ? `, среднее место было ${fmtValue(was, "dec")}, стало ${fmtValue(now, "dec")}` : "";
  if (p.result === "better") return `${engine}: ${now !== null && now <= 10 ? "вышла на первую страницу" : "стала ближе к первой странице"}${places}${p.reason === "no_control" ? ". Похожих страниц для сравнения не было, поэтому это наблюдение" : ""}`;
  if (p.result === "worse") return `${engine}: опустилась${places}`;
  if (!shifted(p)) return `${engine}: место заметно не изменилось${places}`;
  const up = now! < was!;
  const why = p.reason === "clicks" ? `но кликов стало ${up ? "меньше" : "больше"}` : "но сдвинулись и похожие страницы без ссылок";
  return `${engine}: стала ${up ? "выше" : "ниже"}${places}, ${why}, поэтому со ссылкой это не связываем`;
}

const outcome = (items: LiftedPage[]) =>
  items.some(shifted) && items.some((p) => p.result === "worse") ? "где-то место стало ниже, а где-то изменилось так, что со ссылками мы это не связываем. Подробности ниже"
    : items.some(shifted) ? "места изменились, но со ссылками мы это не связываем, причины ниже"
    : items.some((p) => p.result === "same" || p.result === "worse") ? "места заметно не выросли"
      : "сравнить места не вышло, причины ниже";

/** Страницы, которые до первой страницы поиска не дотягивали (Issue #2054): скольким помогли и что с остальными. */
export function LiftedPages() {
  const api = useApi();
  const q = useAsync(() => api.getPageLift(), [api]);
  if (q.status === "loading") return null;
  if (q.status === "error") return <p className="small muted">Что стало со страницами после ссылок, не загрузилось: {errorText(q.error)}</p>;
  const { raised, waiting, items } = q.data;
  if (!items.length) return null;
  return (
    <div className="stack" data-role="lifted">
      <p>
        {raised > 0 && <><b>Стали ближе к первой странице поиска: {plural(raised, "страница", "страницы", "страниц")}.</b>{" "}</>}
        {waiting > 0 && <>Поднимаем к первой странице поиска: {plural(waiting, "страница", "страницы", "страниц")}. Поставили на них ссылки, места сравним примерно через шесть недель.</>}
        {!raised && !waiting && `Ставили ссылки на страницы со второй и третьей страницы поиска: ${outcome(items)}.`}
      </p>
      <details>
        <summary>Что с каждой страницей</summary>
        <ul className="small" style={{ margin: "8px 0 0", paddingLeft: 18 }}>
          {items.map((p) => <li key={`${p.engine} ${p.placed_at} ${p.url}`} style={{ overflowWrap: "anywhere" }}><a href={p.url} target="_blank" rel="noopener noreferrer">{path(p.url)}</a>. {liftText(p)}.</li>)}
        </ul>
        <p className="small muted" style={{ marginTop: 8 }}>Google Search Console и Яндекс Вебмастер, среднее место за 28 дней. На места влияет и сам поиск: сравниваем с похожими страницами сайта, на которые ссылок не ставили.</p>
      </details>
    </div>
  );
}
