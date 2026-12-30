import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { SiteEditState } from "../api/types";
import { readableSite } from "../domain";
import { OLD_POSTS_LABEL, OLD_POSTS_TERMS, OLD_POSTS_VERSION } from "../oldPosts";
import { editErrorText } from "./siteEditModel";

/** Есть что разрешать или выключать. */
export const oldPostsShown = (s: SiteEditState): boolean => s.old.enabled || (s.available && s.old.open);

/**
 * Разрешение владельца на правку старых записей WordPress (Issue #1590): в карточке доступа к сайту.
 * Пока доступ старые записи не открывает (отметка в плагине), разрешать нечего и ничего не показываем.
 * may: этот человек вправе разрешать. Сотруднику после входа клиента остается только выключение (Issue #1671).
 */
export function OldPostsConsent({ may = true, first = null }: { may?: boolean; first?: SiteEditState | null }) {
  const api = useApi();
  const [state, setState] = useState(first);
  const [agreed, setAgreed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    if (first) return; // состояние прочитал экран
    let alive = true;
    api.getSiteEdit().then((s) => { if (alive) setState(s); }, () => undefined); // сбой чтения подключению не мешает
    return () => { alive = false; };
  }, [api, first]);
  if (!state || !oldPostsShown(state)) return null;
  const site = state.site_url;
  const agree = site !== null && agreed === site; // сайт сменился: согласие не переходит
  const change = async (on: boolean) => {
    setBusy(true); setProblem(null);
    try { setState(await api.setOldPosts(on, on ? { version: OLD_POSTS_VERSION, site } : undefined)); setAgreed(null); } catch (e) { setProblem(editErrorText(e)); }
    setBusy(false);
  };
  const { allowed, auto, text, current } = state.old;
  // чего не хватает в принятом раньше разрешении
  const more = text ? "объединять похожие старые статьи" : "переписывать и объединять слабые старые статьи";
  return (
    <div className="stack" data-role="old-posts">
      {allowed && (
        <>
          <p className="small">Правка старых записей разрешена: заголовок, краткое описание и внутренние ссылки меняет сотрудник Echo AI{text && `, он же переписывает слабые статьи${current ? " и объединяет похожие" : ""}`}{auto && ", а заголовки слабых записей мы улучшаем сами"}. <Link to="/edit">Что изменено</Link></p>
          <div><button type="button" className="btn sm" disabled={busy} onClick={() => void change(false)}>Выключить правку старых записей</button></div>
        </>
      )}
      {!current && !may && <p className="small">Разрешить {allowed ? more : "правку старых записей"} может только клиент: он вошел в кабинет и увидит просьбу в «Подключениях».</p>}
      {!current && may && (
        <details>
          <summary className="small"><b>{allowed ? `Разрешите нам ${more}, чтобы сайт чаще находили.` : "Разрешите нам улучшать старые записи сайта."}</b> Прочитать и разрешить</summary>
          <div className="stack" style={{ marginTop: 8 }}>
            <ul className="small stack" style={{ margin: 0, paddingLeft: 18 }}>{OLD_POSTS_TERMS.map((t) => <li key={t}>{t}</li>)}</ul>
            {site && <p className="small" style={{ overflowWrap: "anywhere" }}>Разрешение для сайта <b>{readableSite(site) ?? site}</b>.</p>}
            <label className="row small" style={{ gap: 8, flexWrap: "nowrap", alignItems: "flex-start" }}><input type="checkbox" checked={agree} onChange={(e) => setAgreed(e.target.checked ? site : null)} />{OLD_POSTS_LABEL}</label>
            <div><button type="button" className="btn primary" disabled={busy || !agree} onClick={() => void change(true)}>{allowed ? "Разрешить" : "Разрешить правку старых записей"}</button></div>
          </div>
        </details>
      )}
      {problem && <p className="small" role="alert">{problem}</p>}
    </div>
  );
}
