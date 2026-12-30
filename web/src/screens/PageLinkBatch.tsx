import { useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type PageEditState } from "../api/types";
import { pageEditError } from "../pageEdit";
import { useAlive } from "../ui/useAlive";
import { fmtValue } from "./analyticsModel";

/** Страницы, на которые просят подобрать ссылки разом. n растет с каждым нажатием. */
export type LinkBatchRequest = { urls: string[]; n: number };

const PAUSE_MS = 3200; // сервер принимает подбор не чаще раза в 3 секунды
const RETRIES = 4;
/** Отказ относится к одной странице: остальные продолжаем. Любой другой останавливает подбор. */
const ONE_PAGE = new Set(["no_sources", "sources_not_in_repo", "trial_control", "bad_target", "target_not_found", "target_not_ready", "target_mismatch", "target_closed",
  "stale", "already_open", "already_linked", "no_place", "bad_place", "text_not_used", "source_not_read", "source_closed", "page_not_found", "page_not_ready", "page_mismatch"]);

const wait = (ms: number) => new Promise((done) => setTimeout(done, ms));
const path = (url: string) => { try { return decodeURI(url.replace(/^https?:\/\/[^/]+/i, "")) || "/"; } catch { return url; } };

/** Общий список ссылок (docs/PAGE-EDIT.md, раздел 3б): сервер подбирает места по одной странице, согласие одно на все показанные. */
export function LinkBatch({ state, request, served, busy, onState, onApprove, onRun }: { state: PageEditState; request: LinkBatchRequest | null; served: { current: number }; busy: boolean; onState: (s: PageEditState) => void; onApprove: (items: { id: string; preview_sha: string }[]) => void; onRun?: (now: boolean) => void }) {
  const api = useApi();
  const [at, setAt] = useState<{ done: number; total: number } | null>(null);
  const [missed, setMissed] = useState<{ url: string; why: string }[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [found, setFound] = useState<number | null>(null);
  const alive = useAlive();
  const running = useRef(false);
  const waiting = useRef<string[][]>([]); // попросили, пока идет прежний подбор: возьмем следом
  const box = useRef<HTMLDivElement>(null);
  const report = useRef(onState);
  report.current = onState;
  const ran = useRef(onRun);
  ran.current = onRun;

  useEffect(() => {
    if (!request || request.n <= served.current) return;
    served.current = request.n;
    waiting.current.push(request.urls);
    if (running.current) return;
    running.current = true;
    ran.current?.(true);
    const one = async (url: string) => {
      for (let n = 0; ; n += 1) {
        try { return await api.autoPageLink(url); } catch (e) {
          if (!(e instanceof ApiRequestError) || e.code !== "busy" || n >= RETRIES || !alive.current) throw e;
          await wait(PAUSE_MS);
        }
      }
    };
    const all = async (urls: string[]) => {
      setMissed([]); setProblem(null); setFound(null);
      setAt({ done: 0, total: urls.length });
      let ok = 0;
      for (const [n, url] of urls.entries()) {
        if (n > 0) await wait(PAUSE_MS);
        if (!alive.current) return;
        try {
          const next = await one(url);
          if (!alive.current) return;
          report.current(next);
          ok += 1;
        } catch (e) {
          if (!alive.current) return;
          const code = e instanceof ApiRequestError ? e.code : "";
          if (code !== "link_exists") {
            if (!ONE_PAGE.has(code)) { setProblem(pageEditError(e)); break; }
            setMissed((m) => [...m, { url, why: pageEditError(e) }]);
          }
        }
        setAt({ done: n + 1, total: urls.length });
      }
      setFound(ok);
      setAt(null);
    };
    const rest = async () => {
      for (let urls = waiting.current.shift(); urls && alive.current; urls = waiting.current.shift()) {
        await all(urls);
        if (waiting.current.length) await wait(PAUSE_MS);
      }
    };
    void rest().finally(() => { running.current = false; ran.current?.(false); });
  }, [request, served, api]);
  useEffect(() => { if (request && running.current) box.current?.scrollIntoView?.({ block: "center" }); }, [request]);

  const links = state.edits.filter((e) => e.link !== null && e.can_approve);
  const stuck = state.edits.some((e) => (e.status === "open" || e.status === "merged") && e.error !== null);
  const queued = state.edits.filter((e) => e.status === "queued").length;
  if (!at && !missed.length && !problem && found === null && links.length < 2 && !queued) return null;
  return (
    <div ref={box} className="card stack" data-role="link-batch">
      {at && <p className="small" role="status">Подбираем места для ссылок: {fmtValue(at.done)} из {fmtValue(at.total)}. Обычно это несколько минут, не закрывайте страницу. На сайте пока ничего не меняется.</p>}
      {!at && found === 0 && !problem && !missed.length && <p className="small" role="status">Для этих страниц ссылки уже предложены или стоят.</p>}
      {problem && <p className="small" role="alert">Подбор остановился. {problem}</p>}
      {missed.length > 0 && (
        <details open={!at && found === 0}>
          <summary className="small">Не подобрали ({fmtValue(missed.length)})</summary>
          <ul className="small stack" style={{ margin: 0, paddingLeft: 18 }}>{missed.map((m) => <li key={m.url} style={{ overflowWrap: "anywhere" }}>{path(m.url)}: {m.why}</li>)}</ul>
        </details>
      )}
      {!at && links.length > 1 && (
        <>
          <p className="small"><b>Ссылки ждут согласия: {fmtValue(links.length)}.</b> Просмотрите список ниже и отклоните неподходящие. Согласие относится ко всем остальным.</p>
          <p className="small muted">На сайт они уходят по очереди: не больше трех сразу и {fmtValue(state.limits.per_day)} в сутки. Каждую проверяем на живой странице.</p>
          <div><button type="button" className="btn primary" disabled={busy} onClick={() => onApprove(links.map((e) => ({ id: e.id, preview_sha: e.preview_sha })))}>Согласовать все ({fmtValue(links.length)}) и внести на сайт</button></div>
        </>
      )}
      {queued > 0 && <p className="small" data-role="link-queue">Согласовано и ждет очереди: {fmtValue(queued)}. {stuck ? "Сначала нужно закончить прежние правки: причина указана у них в списке ниже." : "Возьмем сами, когда закончим прежние."}</p>}
    </div>
  );
}
