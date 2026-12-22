import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type PageEditItem, type PageEditState, type PageLinkOptions, type PageLinkPlace, type PageLinkSource } from "../api/types";
import { pageEditError } from "../pageEdit";
import type { EditRequest, Served } from "./PageEdit";

const wrap = { overflowWrap: "anywhere" as const };

/** Абзац, каким он станет: ссылка подчеркнута. */
function Place({ place, href }: { place: Pick<PageLinkPlace, "mode" | "text" | "before" | "after">; href: string }) {
  const link = <a href={href} target="_blank" rel="noopener noreferrer"><b>{place.text}</b></a>;
  if (place.mode === "line") return <div className="small" style={wrap}><div className="muted">{place.before}</div>Читайте также: {link}</div>;
  return <div className="small" style={wrap}>{place.before}{link}{place.after}</div>;
}

export function LinkPreview({ link }: { link: NonNullable<PageEditItem["link"]> }) {
  return (
    <div className="stack" style={{ gap: 4 }}>
      <div className="small muted" style={wrap}>{link.mode === "line" ? "Новый абзац со ссылкой" : "Ссылка в тексте"} на {link.url}</div>
      <Place place={link} href={link.url} />
    </div>
  );
}

function Source({ source, target, busy, pick }: { source: PageLinkSource; target: string; busy: boolean; pick: (p: PageLinkPlace) => void }) {
  return (
    <li className="stack" data-source={source.url}>
      <div className="small">Со страницы <a href={source.url} target="_blank" rel="noopener noreferrer" style={wrap}>{source.title || source.url}</a></div>
      {source.places.map((p) => (
        <div key={`${p.mode}${p.at}`} className="card stack" data-place={p.mode}>
          <Place place={p} href={target} />
          <div><button type="button" className="btn sm" disabled={busy} onClick={() => pick(p)}>{p.mode === "line" ? "Добавить такой абзац" : "Поставить здесь"}</button></div>
        </div>
      ))}
    </li>
  );
}

/** Внутренняя ссылка (Issue #1359, этап 2): страница, которую Google не читал, и место на странице, которую он читает. */
export function LinkForm({ state, request, served, onDone }: { state: PageEditState; request: EditRequest | null; served: Served; onDone: (s: PageEditState) => void }) {
  const api = useApi();
  const [url, setUrl] = useState("");
  const [from, setFrom] = useState("");
  const [found, setFound] = useState<PageLinkOptions | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const box = useRef<HTMLFormElement>(null);

  const find = useCallback(async (target: string, source: string) => {
    setBusy(true); setProblem(null); setFound(null);
    try { setFound(await api.findPageLinks(target.trim(), source.trim() || null)); } catch (e) { setProblem(pageEditError(e)); } finally { setBusy(false); }
  }, [api]);

  useEffect(() => {
    if (request?.what !== "link" || request.n <= served.current) return;
    served.current = request.n;
    setUrl(request.url); setFrom("");
    box.current?.scrollIntoView?.({ block: "center" });
    void find(request.url, "");
  }, [request, served, find]);

  const pick = async (source: PageLinkSource, p: PageLinkPlace) => {
    if (!found) return;
    setBusy(true); setProblem(null);
    try {
      onDone(await api.proposePageLink({ url: found.url, source: source.url, file_sha: source.file_sha, mode: p.mode, at: p.at, text: p.text }));
      setFound(null); setUrl(""); setFrom("");
    } catch (e) {
      const stale = e instanceof ApiRequestError && e.code === "stale";
      if (stale) setFound(null); // места найдены в прежней версии файла
      setProblem(stale ? "Файл страницы изменился. Подберите место заново." : pageEditError(e));
    } finally { setBusy(false); }
  };
  const example = state.url_pattern?.replace("{slug}", "...") ?? "";
  return (
    <form ref={box} className="card stack" aria-label="Новая ссылка" onSubmit={(e) => { e.preventDefault(); void find(url, from); }}>
      <label className="stack small">На какую страницу поставить ссылку<input className="input" type="url" placeholder={example} value={url} disabled={busy} onChange={(e) => { setUrl(e.target.value); setFound(null); }} /></label>
      <label className="stack small">С какой страницы, можно не заполнять<input className="input" type="url" placeholder={example} value={from} disabled={busy} onChange={(e) => { setFrom(e.target.value); setFound(null); }} /></label>
      <p className="small muted">Не заполните: подберем до трех близких по теме страниц, которые Google уже держит в индексе. Для этого нужна включенная проверка «Страницы в поиске».</p>
      <div><button type="submit" className="btn" disabled={busy || !url.trim()}>{busy ? "Читаем страницы" : "Подобрать место"}</button></div>
      {found && (found.sources.length > 0 ? (
        <>
          <p className="small">Выберите одно место. На сайте пока ничего не изменится, сначала будет предпросмотр.</p>
          <ul className="stack" style={{ listStyle: "none", padding: 0, margin: 0 }}>{found.sources.map((s) => <Source key={s.url} source={s} target={found.url} busy={busy} pick={(p) => void pick(s, p)} />)}</ul>
        </>
      ) : <p className="small" role="status">Подходящей страницы сами не нашли. Укажите, с какой страницы раздела статей сослаться.</p>)}
      {problem && <p className="small" role="alert">{problem}</p>}
    </form>
  );
}
