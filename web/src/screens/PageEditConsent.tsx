import { useCallback, useEffect, useState } from "react";
import { useApi } from "../api/context";
import { readableSite } from "../domain";
import type { PageEditState } from "../api/types";
import { PAGE_EDIT_LABEL, PAGE_EDIT_TERMS, PAGE_EDIT_VERSION, pageEditError } from "../pageEdit";

/** К чему относится разрешение. Эти же значения уходят на сервер: сменились в другом окне, он откажет (Issue #1563). */
export function PermissionPlace({ repo, site_url }: { repo: string | null; site_url: string | null }) {
  if (!repo || !site_url) return null;
  return <p className="small" data-role="permission-place" style={{ overflowWrap: "anywhere" }}>Разрешение для сайта <b>{readableSite(site_url) ?? site_url}</b> и репозитория <b>{repo}</b>.</p>;
}

/** Разрешение владельца на правку страниц: полный текст, галочка, версия прочитанного, сайт и репозиторий. Дается один раз (docs/PAGE-EDIT.md, раздел 4). */
export function PageEditConsent({ state, onState }: { state: PageEditState; onState: (s: PageEditState) => void }) {
  const api = useApi();
  const place = `${state.repo} ${state.site_url}`;
  const [agreed, setAgreed] = useState<string | null>(null);
  const agree = agreed === place; // экран обновился, а сайт или репозиторий другие: согласие не переходит
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const allow = async () => {
    setBusy(true); setProblem(null);
    try { onState(await api.setPageEditPermission(true, { version: PAGE_EDIT_VERSION, repo: state.repo, site_url: state.site_url })); } catch (e) { setProblem(pageEditError(e)); setBusy(false); }
  };
  return (
    <div className="stack" data-role="page-edit-consent">
      <ul className="small stack" style={{ margin: 0, paddingLeft: 18 }}>{PAGE_EDIT_TERMS.map((t) => <li key={t}>{t}</li>)}</ul>
      <PermissionPlace repo={state.repo} site_url={state.site_url} />
      {state.url_pattern && <p className="small muted" style={{ overflowWrap: "anywhere" }}>Раздел статей: {state.url_pattern.replace("{slug}", "...")}</p>}
      <label className="row small" style={{ gap: 8, flexWrap: "nowrap", alignItems: "flex-start" }}><input type="checkbox" checked={agree} onChange={(e) => setAgreed(e.target.checked ? place : null)} />{PAGE_EDIT_LABEL}</label>
      <div><button type="button" className="btn primary" disabled={busy || !agree} onClick={() => void allow()}>Разрешить правку страниц</button></div>
      {problem && <p className="small" role="alert">{problem}</p>}
    </div>
  );
}

/** Просьба к владельцу: видна, пока Echo AI не может улучшать слабые страницы сам (нынешний текст разрешения не принят). */
export function PageEditOffer({ state, onState }: { state: PageEditState; onState: (s: PageEditState) => void }) {
  if (!state.available || state.auto) return null;
  return (
    <div className="stack" data-role="page-edit-offer">
      <p className="small">
        <b>Разрешите нам улучшать страницы сайта.</b>{" "}
        {state.staff ? "Сейчас каждую правку согласует сотрудник Echo AI." : state.enabled ? "Сейчас без согласия владельца на каждую правку мы ничего не меняем." : "Достаточно одного раза."}{" "}
        Разрешите, и заголовки слабых страниц мы будем улучшать сами, а если по числам Google станет хуже, вернем прежние. Ссылки проверяет и согласует сотрудник Echo AI.
      </p>
      <details><summary className="small">Прочитать и разрешить</summary><div style={{ marginTop: 8 }}><PageEditConsent state={state} onState={onState} /></div></details>
    </div>
  );
}

/** То же для экрана подключения: состояние читает сам. Сбой чтения не мешает подключению, просьба есть и в «Аналитике». */
export function PageEditAsk() {
  const api = useApi();
  const [state, setState] = useState<PageEditState | null>(null);
  const [done, setDone] = useState(false);
  useEffect(() => {
    let alive = true;
    api.getPageEdit().then((s) => { if (alive) setState(s); }, () => undefined);
    return () => { alive = false; };
  }, [api]);
  const allowed = useCallback((s: PageEditState) => { setState(s); setDone(s.auto); }, []);
  if (done) return <p className="small" role="status">Правка страниц разрешена. Выключить ее можно в «Аналитике», «Страницы и статьи», «Ваши разрешения».</p>;
  return state && <PageEditOffer state={state} onState={allowed} />;
}
