import { useCallback, useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { PageEditState } from "../api/types";
import { PAGE_EDIT_LABEL, PAGE_EDIT_TERMS, PAGE_EDIT_VERSION, pageEditError } from "../pageEdit";

/** Разрешение владельца на правку страниц: полный текст, галочка и версия прочитанного. Дается один раз (docs/PAGE-EDIT.md, раздел 4). */
export function PageEditConsent({ state, onState }: { state: PageEditState; onState: (s: PageEditState) => void }) {
  const api = useApi();
  const [agree, setAgree] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const allow = async () => {
    setBusy(true); setProblem(null);
    try { onState(await api.setPageEditPermission(true, PAGE_EDIT_VERSION)); } catch (e) { setProblem(pageEditError(e)); setBusy(false); }
  };
  return (
    <div className="stack" data-role="page-edit-consent">
      <ul className="small stack" style={{ margin: 0, paddingLeft: 18 }}>{PAGE_EDIT_TERMS.map((t) => <li key={t}>{t}</li>)}</ul>
      {state.url_pattern && <p className="small muted" style={{ overflowWrap: "anywhere" }}>Раздел статей: {state.url_pattern.replace("{slug}", "...")}</p>}
      <label className="row small" style={{ gap: 8, flexWrap: "nowrap", alignItems: "flex-start" }}><input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} />{PAGE_EDIT_LABEL}</label>
      <div><button type="button" className="btn primary" disabled={busy || !agree} onClick={() => void allow()}>Разрешить правку страниц</button></div>
      {problem && <p className="small" role="alert">{problem}</p>}
    </div>
  );
}

/** Просьба к клиенту-владельцу: видна, пока сотрудник Echo AI не может согласовывать правки сам. */
export function PageEditOffer({ state, onState }: { state: PageEditState; onState: (s: PageEditState) => void }) {
  if (!state.available || state.staff) return null;
  return (
    <div className="stack" data-role="page-edit-offer">
      <p className="small">
        <b>Разрешите нам улучшать страницы сайта.</b>{" "}
        {state.enabled ? "Сейчас без согласия владельца на каждую правку мы ничего не меняем. Разрешите один раз, и правки будет проверять и согласовывать сотрудник Echo AI." : "Достаточно одного раза: дальше каждую правку проверяет и согласует сотрудник Echo AI."}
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
  const allowed = useCallback((s: PageEditState) => { setState(s); setDone(s.staff); }, []);
  if (done) return <p className="small" role="status">Правка страниц разрешена. Выключить ее можно в «Аналитике», «Страницы и статьи», «Ваши разрешения».</p>;
  return state && <PageEditOffer state={state} onState={allowed} />;
}
